"""Versioned, project-scoped Ubuntu DEB dependencies for isolated Guests."""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models import Artifact, OSImage
from app.product.analysis import normalize_arch
from app.sandbox.guest import GuestConnector
from app.storage.local import storage

_PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]{0,127}")
_VERSION = re.compile(r"[0-9][A-Za-z0-9.+:~\-]{0,159}")
_STAGING_DIRECTORY = re.compile(r"/tmp/vvp-offline\.[A-Za-z0-9]{8}")


class OfflineDebAsset(BaseModel):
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
    ubuntu_release: str = Field(pattern=r"^(22\.04|24\.04)$")
    packages: list[OfflineDebAsset] = Field(min_length=1, max_length=20)


@dataclass(frozen=True)
class BoundDeb:
    asset: OfflineDebAsset
    package: str
    package_version: str
    architecture: str
    dependencies: tuple[str, ...]
    file: Path
    size: int

    def evidence(self) -> dict:
        return {**self.asset.model_dump(), "package": self.package, "version": self.package_version,
                "architecture": self.architecture, "dependencies": list(self.dependencies)}


def bind_offline_packages(session: Session, project_id: int, image: OSImage, profile: OfflinePackageProfile) -> list[BoundDeb]:
    proof = image.verification or {}
    facts = proof.get("guest_facts") or {}
    if (not image.verified or image.backend != "kvm" or proof.get("method") != "agent_boot"
            or proof.get("actual_sha256") != image.sha256 or not proof.get("node_id")
            or facts.get("os.id") != "ubuntu" or facts.get("os.version_id") != profile.ubuntu_release):
        raise ApiError("OFFLINE_IMAGE_PROOF_REQUIRED", "离线包需要同版本 Ubuntu KVM 基础镜像的实际启动验证", status_code=409)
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
        if artifact.kind != "deb" or analysis.get("status") != "OK":
            raise ApiError("OFFLINE_ASSET_UNVERIFIED", "环境依赖须为分析成功的 DEB 制品", status_code=409)
        fields = analysis.get("details") or {}
        name, version, architecture = fields.get("package", ""), fields.get("version", ""), fields.get("architecture", "")
        if not _PACKAGE.fullmatch(name) or not _VERSION.fullmatch(version) or name in seen:
            raise ApiError("OFFLINE_PACKAGE_METADATA", "依赖包名和版本必须有效，包名不可重复", status_code=409)
        if architecture != "all" and normalize_arch(architecture) != image_arch:
            raise ApiError("OFFLINE_PACKAGE_ARCH_MISMATCH", "依赖包架构与目标镜像不一致", status_code=409)
        file = storage.object_path(artifact.storage_path)
        if not file.is_file() or file.stat().st_size != artifact.size_bytes:
            raise ApiError("OFFLINE_ASSET_FILE_MISSING", "依赖制品文件缺失或长度不符", status_code=409)
        dependencies = tuple((fields.get("pre_depends") or []) + (fields.get("depends") or []))
        packages.append(BoundDeb(asset, name, version, architecture, dependencies, file, artifact.size_bytes))
        seen.add(name)
    return packages


def _query_package(connector: GuestConnector, package: BoundDeb) -> dict:
    command = shlex.join(["dpkg-query", "-W", "-f=${db:Status-Status}\t${Version}", "--", package.package])
    result = connector.exec(command, timeout=20)
    state, _, version = result.stdout.strip().partition("\t")
    return {"state": state, "version": version, "command": command, "exit_code": result.exit_code}


def measure_offline_packages(connector: GuestConnector, packages: list[BoundDeb]) -> list[dict]:
    rows = []
    for package in packages:
        value = _query_package(connector, package)
        matched = value["state"] == "installed" and value["version"] == package.package_version
        rows.append({"key": f"runtime.package.{package.package}", "enforced": True, "requested": package.evidence(),
                     "measured": {"state": value["state"], "version": value["version"]}, "status": "MATCH" if matched else "MISMATCH",
                     "command": value["command"], "exit_code": value["exit_code"]})
    return rows


def apply_offline_packages(connector: GuestConnector, release: str, packages: list[BoundDeb]) -> dict:
    platform = connector.exec(". /etc/os-release && printf '%s\\n%s\\n' \"$ID\" \"$VERSION_ID\" && dpkg --print-architecture", timeout=20)
    identity = platform.stdout.splitlines()
    if (platform.exit_code != 0 or identity[:2] != ["ubuntu", release] or len(identity) != 3
            or any(package.architecture not in {"all", identity[2]} for package in packages)):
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
    files = []
    actions = []
    try:
        for package in missing:
            remote = f"{folder}/{package.asset.artifact_id}.deb"
            files.append(remote)
            with package.file.open("rb") as handle:
                connector.publish_file(handle, remote, package.size, package.asset.sha256, overwrite=False)
        for arguments in (["--no-act", "--install"], ["--install"]):
            command = shlex.join(["sudo", "-n", "unshare", "--net", "--", "env", "DEBIAN_FRONTEND=noninteractive",
                                  "dpkg", *arguments, *files])
            result = connector.exec(command, timeout=180)
            actions.append({"command": command, "exit_code": result.exit_code,
                            "stdout": result.stdout[-1200:], "stderr": result.stderr[-1200:]})
            if result.exit_code != 0:
                break
    finally:
        if files:
            connector.exec(shlex.join(["rm", "-f", "--", *files]), timeout=20)
        cleaned = connector.exec(shlex.join(["rmdir", "--", folder]), timeout=20).exit_code == 0
    after = measure_offline_packages(connector, packages)
    successful = cleaned and all(action["exit_code"] == 0 for action in actions) and all(row["status"] == "MATCH" for row in after)
    return {"status": "APPLIED" if successful else "FAILED", "identity": identity, "before": before, "actions": actions,
            "after": after, "staging_cleaned": cleaned}
