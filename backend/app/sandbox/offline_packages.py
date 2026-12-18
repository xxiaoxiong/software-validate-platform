"""Versioned, project-scoped package dependencies for isolated Guests."""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models import Artifact, OSImage
from app.product.analysis import normalize_arch
from app.sandbox.guest import GuestConnector
from app.storage.local import storage

_PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9+._-]{0,127}")
_VERSION = re.compile(r"[0-9][A-Za-z0-9.+:~^_\-]{0,159}")
_ROCKY_RELEASE = re.compile(r"[A-Za-z0-9._+]*\.el9(?:[._][A-Za-z0-9._+]+)?")
_STAGING_DIRECTORY = re.compile(r"/tmp/vvp-offline\.[A-Za-z0-9]{8}")
_PRIVATE_DIRECTORY = re.compile(r"/var/tmp/vvp-offline\.[A-Za-z0-9]{8}")
_ROCKY_SIGNING_KEY = "/etc/pki/rpm-gpg/RPM-GPG-KEY-Rocky-9"
# Rocky Linux 9 release key fingerprint 21CB256AE16FC54C6E652949702D426D350D275D.
_ROCKY_SIGNING_KEY_SHA256 = "3a66e521e7a4abac9768d889c7cd60a8250f59512b275cf576c8a10ff34624c1"


class OfflinePackageAsset(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    artifact_id: int = Field(gt=0, le=2**31 - 1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source: str = Field(min_length=10, max_length=350)
    license: str = Field(pattern=r"^[A-Za-z0-9.+() \-]{2,80}$")

    @field_validator("source")
    @classmethod
    def validate_source(cls, value: str) -> str:
        url = urlsplit(value)
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("登记无需凭据的 HTTPS 来源")
        return value


class OfflinePackageProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(default=1, ge=1, le=1)
    ubuntu_release: str | None = Field(default=None, pattern=r"^(22\.04|24\.04)$")
    rocky_release: str | None = Field(default=None, pattern=r"^9\.[0-9]{1,2}$")
    packages: list[OfflinePackageAsset] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def single_platform(self):
        if bool(self.ubuntu_release) == bool(self.rocky_release):
            raise ValueError("请选择一个离线依赖清单的发行版版本")
        return self

    @property
    def platform(self) -> tuple[str, str, str]:
        if self.rocky_release:
            return "rocky", self.rocky_release, "rpm"
        return "ubuntu", self.ubuntu_release or "", "deb"


@dataclass(frozen=True)
class BoundPackage:
    asset: OfflinePackageAsset
    package: str
    package_version: str
    architecture: str
    dependencies: tuple[str, ...]
    file: Path
    size: int
    kind: str

    def evidence(self) -> dict:
        return {**self.asset.model_dump(), "package": self.package, "version": self.package_version,
                "architecture": self.architecture, "dependencies": list(self.dependencies)}


def bind_offline_packages(session: Session, project_id: int, image: OSImage, profile: OfflinePackageProfile) -> list[BoundPackage]:
    distribution, release, kind = profile.platform
    proof = image.verification or {}
    facts = proof.get("guest_facts") or {}
    if (not image.verified or image.backend != "kvm" or proof.get("method") != "agent_boot"
            or proof.get("actual_sha256") != image.sha256 or not proof.get("node_id")
            or facts.get("os.id") != distribution or facts.get("os.version_id") != release):
        raise ApiError("OFFLINE_IMAGE_PROOF_REQUIRED", f"离线包需要 {distribution} {release} KVM 基础镜像的实际启动验证", status_code=409)
    image_arch = normalize_arch(image.arch)
    packages = []
    seen = set()
    for asset in profile.packages:
        artifact = session.get(Artifact, asset.artifact_id)
        if artifact is None or artifact.project_id != project_id or artifact.product_version_id is not None:
            raise ApiError("OFFLINE_ASSET_MISSING", "请选择当前项目中未绑定产品版本的环境依赖制品", status_code=404)
        if artifact.sha256 != asset.sha256:
            raise ApiError("OFFLINE_ASSET_HASH_MISMATCH", "环境依赖制品与登记摘要不匹配", status_code=409)
        analysis = artifact.analysis or {}
        if artifact.kind != kind or analysis.get("status") != "OK":
            raise ApiError("OFFLINE_ASSET_UNVERIFIED", f"环境依赖须为分析成功的 {kind.upper()} 制品", status_code=409)
        fields = analysis.get("details") or {}
        if kind == "rpm":
            name, architecture = fields.get("name", ""), fields.get("arch", "")
            package_release = fields.get("release", "")
            if not _ROCKY_RELEASE.fullmatch(package_release):
                raise ApiError("OFFLINE_PACKAGE_METADATA", "RPM 需要有效的 EL9 发行标识", status_code=409)
            epoch = (fields.get("epoch") or [0])[0]
            version = f"{epoch}:" if epoch else ""
            version += f"{fields.get('version', '')}-{package_release}"
            dependencies = tuple(fields.get("requires") or [])
        else:
            name, version, architecture = fields.get("package", ""), fields.get("version", ""), fields.get("architecture", "")
            dependencies = tuple((fields.get("pre_depends") or []) + (fields.get("depends") or []))
        if not _PACKAGE.fullmatch(name) or not _VERSION.fullmatch(version) or name in seen:
            raise ApiError("OFFLINE_PACKAGE_METADATA", "依赖包名和版本必须有效，包名不可重复", status_code=409)
        if architecture != ("noarch" if kind == "rpm" else "all") and normalize_arch(architecture) != image_arch:
            raise ApiError("OFFLINE_PACKAGE_ARCH_MISMATCH", "依赖包架构与目标镜像不一致", status_code=409)
        file = storage.object_path(artifact.storage_path)
        if not file.is_file() or file.stat().st_size != artifact.size_bytes:
            raise ApiError("OFFLINE_ASSET_FILE_MISSING", "依赖制品文件缺失或长度不符", status_code=409)
        packages.append(BoundPackage(asset, name, version, architecture, dependencies, file, artifact.size_bytes, kind))
        seen.add(name)
    return packages


def _query_package(connector: GuestConnector, package: BoundPackage) -> dict:
    if package.kind == "rpm":
        command = shlex.join(["rpm", "-q", "--qf", "%{EVR}\t%{ARCH}\n", "--", package.package])
        result = connector.exec(command, timeout=20)
        version, _, arch = result.stdout.strip().partition("\t")
        state = "installed" if result.exit_code == 0 and arch == package.architecture else ""
        return {"state": state, "version": version if result.exit_code == 0 else "", "command": command, "exit_code": result.exit_code}
    command = shlex.join(["dpkg-query", "-W", "-f=${db:Status-Status}\t${Version}", "--", package.package])
    result = connector.exec(command, timeout=20)
    state, _, version = result.stdout.strip().partition("\t")
    return {"state": state, "version": version, "command": command, "exit_code": result.exit_code}


def measure_offline_packages(connector: GuestConnector, packages: list[BoundPackage]) -> list[dict]:
    rows = []
    for package in packages:
        value = _query_package(connector, package)
        matched = value["state"] == "installed" and value["version"] == package.package_version
        rows.append({"key": f"runtime.package.{package.package}", "enforced": True, "requested": package.evidence(),
                     "measured": {"state": value["state"], "version": value["version"]}, "status": "MATCH" if matched else "MISMATCH",
                     "command": value["command"], "exit_code": value["exit_code"]})
    return rows


def apply_offline_packages(connector: GuestConnector, profile: OfflinePackageProfile, packages: list[BoundPackage]) -> dict:
    distribution, release, kind = profile.platform
    architecture = "rpm --eval '%{_arch}'" if kind == "rpm" else "dpkg --print-architecture"
    independent = "noarch" if kind == "rpm" else "all"
    actual = connector.exec(f'. /etc/os-release && printf \'%s\\n%s\\n\' "$ID" "$VERSION_ID" && {architecture}', timeout=20)
    identity = actual.stdout.splitlines()
    if (actual.exit_code != 0 or identity[:2] != [distribution, release] or len(identity) != 3
            or any(package.architecture not in {independent, identity[2]} for package in packages)):
        raise ApiError("OFFLINE_GUEST_OS_MISMATCH", "Guest 实际系统版本或架构与离线包登记不一致", status_code=409)
    before = measure_offline_packages(connector, packages)
    if any(row["status"] != "MATCH" and row["measured"]["version"] for row in before):
        return {"status": "FAILED", "identity": identity, "before": before, "after": before,
                "error": "Guest 已安装不同版本或有未完成的包事务，需先准备匹配的基础镜像"}
    missing = [package for package, row in zip(packages, before, strict=True) if row["status"] != "MATCH"]
    if not missing:
        return {"status": "APPLIED", "identity": identity, "before": before, "after": before, "actions": []}

    staged = connector.exec("mktemp -d /tmp/vvp-offline.XXXXXXXX", timeout=20)
    folder = staged.stdout.strip()
    if staged.exit_code != 0 or not _STAGING_DIRECTORY.fullmatch(folder):
        raise ApiError("OFFLINE_STAGE_FAILED", "无法在 Guest 创建独立离线依赖暂存目录", status_code=409)
    uploads = []
    files = []
    actions = []
    private = ""
    try:
        protected = connector.exec("sudo -n mktemp -d /var/tmp/vvp-offline.XXXXXXXX", timeout=20)
        if protected.exit_code != 0 or not _PRIVATE_DIRECTORY.fullmatch(protected.stdout.strip()):
            raise ApiError("OFFLINE_STAGE_FAILED", "无法创建仅 root 可写的离线依赖暂存目录", status_code=409)
        private = protected.stdout.strip()
        for package in missing:
            filename = f"{package.asset.artifact_id}.{kind}"
            remote, protected_file = f"{folder}/{filename}", f"{private}/{filename}"
            uploads.append(remote)
            files.append(protected_file)
            with package.file.open("rb") as handle:
                connector.publish_file(handle, remote, package.size, package.asset.sha256, overwrite=False)
            copy = shlex.join(["sudo", "-n", "install", "-m", "0600", "--", remote, protected_file])
            digest = shlex.join(["sudo", "-n", "sha256sum", "--", protected_file])
            staged_copy = connector.exec(f"{copy} && {digest}", timeout=180)
            if staged_copy.exit_code != 0 or staged_copy.stdout.split(maxsplit=1)[0:1] != [package.asset.sha256]:
                raise ApiError("OFFLINE_STAGE_HASH_MISMATCH", "Guest 私有暂存的依赖摘要校验失败", status_code=409)
        commands = _install_commands(kind, private, files, missing)
        for stage, command in commands:
            result = connector.exec(command, timeout=180)
            actions.append({"stage": stage, "command": command, "exit_code": result.exit_code,
                            "stdout": result.stdout[-1200:], "stderr": result.stderr[-1200:]})
            if result.exit_code != 0:
                break
    finally:
        if uploads:
            connector.exec(shlex.join(["rm", "-f", "--", *uploads]), timeout=20)
        upload_cleaned = connector.exec(shlex.join(["rmdir", "--", folder]), timeout=20).exit_code == 0
        private_cleaned = not private or connector.exec(shlex.join(["sudo", "-n", "rm", "-rf", "--", private]), timeout=20).exit_code == 0
        cleaned = upload_cleaned and private_cleaned
    after = measure_offline_packages(connector, packages)
    successful = (cleaned and len(actions) == len(commands) and all(action["exit_code"] == 0 for action in actions)
                  and all(row["status"] == "MATCH" for row in after))
    return {"status": "APPLIED" if successful else "FAILED", "identity": identity, "before": before, "actions": actions,
            "after": after, "staging_cleaned": cleaned}


def _install_commands(kind: str, private: str, files: list[str], missing: list[BoundPackage]) -> list[tuple[str, str]]:
    offline = ["sudo", "-n", "unshare", "--net", "--", "env", "LC_ALL=C"]
    if kind == "deb":
        return [(stage, shlex.join([*offline, "DEBIAN_FRONTEND=noninteractive", "dpkg", *args, *files]))
                for stage, args in (("transaction_check", ["--no-act", "--install"]), ("install", ["--install"]))]
    expected_key = shlex.quote(f"{_ROCKY_SIGNING_KEY_SHA256}  {_ROCKY_SIGNING_KEY}")
    check_key = shlex.join([*offline, "sha256sum", "--check", "--strict", "-"])
    import_private = shlex.join([*offline, "rpmkeys", "--dbpath", private, "--import", _ROCKY_SIGNING_KEY])
    commands = [("release_key_check", f"printf '%s\\n' {expected_key} | {check_key} && {import_private}")]
    strict_verification = ["--define", "_pkgverify_level all"]
    for file, package in zip(files, missing, strict=True):
        check = shlex.join([*offline, "rpmkeys", "--dbpath", private, *strict_verification, "--checksig", "--verbose", "--", file])
        metadata = shlex.join([*offline, "rpm", "--dbpath", private, "-qp", "--qf", "%{NAME}\t%{EVR}\t%{ARCH}", "--", file])
        expected = shlex.quote(f"{package.package}\t{package.package_version}\t{package.architecture}")
        # rpmkeys can succeed for an unsigned RPM if its digests alone match.
        signature = "grep -Eq 'Signature, key ID [0-9a-f]+: OK$'"
        commands.append(("signature_check", f'proof=$({check}); status=$?; printf \'%s\\n\' "$proof"; '
                         f'test "$status" -eq 0 && printf \'%s\\n\' "$proof" | {signature} && '
                         f'actual=$({metadata}) && printf \'%s\\n\' "$actual" && test "$actual" = {expected}'))
    commands.append(("release_key_import", shlex.join([*offline, "rpmkeys", "--import", _ROCKY_SIGNING_KEY])))
    commands.extend((stage, shlex.join([*offline, "rpm", *strict_verification, "--upgrade", *args, "--", *files]))
                    for stage, args in (("transaction_check", ["--test"]), ("install", [])))
    return commands
