"""制品辅助分析（P3-02）。

只做静态解析，绝不执行制品内程序、安装脚本或不可信 ldd。
解析失败时返回 UNVERIFIED 结构，不猜测成功。
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import lzma
import os
import re
import stat
import struct
import tarfile
import zipfile
from typing import Any, BinaryIO

import zstandard

MAX_ENTRIES = 20000
MAX_ARCHIVE_ENTRIES = 100000
MAX_EXPANDED_BYTES = 256 * 1024**3
MAX_COMPRESSION_RATIO_HARD = 500
NESTED_ARCHIVE_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.zst", ".gz", ".xz", ".zst", ".zip", ".deb", ".rpm")
MAX_MEMBER_BYTES = 64 * 1024 * 1024
MAX_CONFIG_BYTES = 4 * 1024 * 1024
MAX_IMAGE_DESCRIPTORS = 64
OCI_INDEX_TYPES = {"application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json"}
OCI_MANIFEST_TYPES = {"application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json"}
OCI_CONFIG_TYPES = {"application/vnd.oci.image.config.v1+json", "application/vnd.docker.container.image.v1+json"}

ELF_MACHINES = {
    3: "i386",
    8: "mips",
    20: "ppc",
    21: "ppc64",
    40: "arm",
    62: "x86_64",
    183: "aarch64",
    243: "riscv64",
    258: "loongarch64",
}

ARCH_ALIASES = {
    "x86_64": "x86_64",
    "amd64": "x86_64",
    "x86-64": "x86_64",
    "aarch64": "aarch64",
    "arm64": "aarch64",
    "loongarch64": "loongarch64",
    "loong64": "loongarch64",
    "sw_64": "sw64",
    "mips64": "mips64",
    "ppc64le": "ppc64le",
    "s390x": "s390x",
    "i386": "i386",
    "386": "i386",
}


def normalize_arch(value: str | None) -> str:
    if not value:
        return ""
    return ARCH_ALIASES.get(str(value).strip().lower(), str(value).strip().lower())


def _result(kind: str, filename: str) -> dict[str, Any]:
    return {
        "analyzer_version": "1.1",
        "kind": kind,
        "filename": filename,
        "status": "OK",
        "architecture": "",
        "os": "",
        "errors": [],
        "warnings": [],
        "details": {},
    }


def analyze_file(path: str, kind: str, filename: str) -> dict[str, Any]:
    result = _result(kind, filename)
    try:
        if kind == "zip" or (kind in {"binary", "tar", "offline-bundle", "config"} and zipfile.is_zipfile(path)):
            _analyze_zip(path, result)
        elif kind in {"docker-archive", "oci-image"}:
            _analyze_image_tar(path, result)
        elif kind == "compose":
            _analyze_compose(path, result)
        elif kind in {"binary", "script"}:
            _analyze_executable(path, result)
        elif kind == "rpm":
            _analyze_rpm(path, result)
        elif kind == "deb":
            _analyze_deb(path, result)
        elif kind in {"tar", "offline-bundle", "config"}:
            _analyze_tar_or_plain(path, result)
        else:
            result["warnings"].append(f"未识别的制品类型 {kind}，仅记录大小与哈希")
    except Exception as exc:  # 解析失败不影响上传，但必须如实标记
        result["status"] = "UNVERIFIED"
        result["errors"].append(f"解析失败: {type(exc).__name__}: {exc}")
    return result


# --- 容器镜像 --------------------------------------------------------------
def _member_violations(member: tarfile.TarInfo) -> list[str]:
    """归档成员安全检查：路径穿越、绝对路径、符号/硬链接越界、特殊设备文件。"""
    problems: list[str] = []
    name = member.name or ""
    parts = [part for part in name.split("/") if part not in {"", "."}]
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        problems.append(f"包含绝对路径成员：{name[:160]}")
    if ".." in parts:
        problems.append(f"包含路径穿越成员：{name[:160]}")
    if "\x00" in name:
        problems.append("成员名称包含非法字符")
    if member.ischr() or member.isblk() or member.isfifo():
        problems.append(f"包含特殊设备或管道文件：{name[:160]}")
    if member.issym() or member.islnk():
        target = member.linkname or ""
        target_parts = [part for part in target.split("/") if part not in {"", "."}]
        if not target or target.startswith("/") or ".." in target_parts or "\x00" in target:
            problems.append(f"符号/硬链接目标越界：{name[:120]} -> {target[:120]}")
    return problems


def _scan_tar_safety(tar: tarfile.TarFile, archive_path: str, result: dict[str, Any], *, nested_check: bool = False) -> int:
    """流式枚举归档条目并执行资源与安全上限；返回条目数量。"""
    try:
        archive_size = os.path.getsize(archive_path)
    except OSError:
        archive_size = 0
    expanded_limit = min(MAX_EXPANDED_BYTES, max(2 * 1024**3, archive_size * 200)) if archive_size else MAX_EXPANDED_BYTES
    violations: list[str] = []
    count = 0
    expanded = 0
    nested = 0
    for member in tar:
        count += 1
        if count > MAX_ARCHIVE_ENTRIES:
            violations.append(f"归档条目数超过上限 {MAX_ARCHIVE_ENTRIES}")
            break
        for problem in _member_violations(member):
            if problem not in violations or len(violations) < 8:
                violations.append(problem)
        if member.isfile():
            expanded += max(0, member.size)
            lower = (member.name or "").lower()
            if nested_check and lower.endswith(NESTED_ARCHIVE_SUFFIXES):
                nested += 1
                if nested > 500:
                    violations.append("归档内嵌套压缩包数量超过上限")
            if expanded > expanded_limit:
                violations.append(f"归档展开体积超过限制（>{expanded_limit // (1024**3)} GiB）")
                break
            if archive_size > 0 and expanded > 256 * 1024 * 1024 and expanded > archive_size * MAX_COMPRESSION_RATIO_HARD:
                violations.append("归档压缩比超过安全上限，疑似压缩炸弹")
                break
    safety = {"safe_to_deploy": not violations, "violations": list(dict.fromkeys(violations))[:10],
              "entries": count, "expanded_bytes": expanded}
    result["safety"] = safety
    if violations:
        result["status"] = "UNVERIFIED"
        result["errors"].extend(safety["violations"])
    return count


def _load_json_member(tar: tarfile.TarFile, name: str) -> Any:
    try:
        member = tar.getmember(name)
        if not member.isfile() or member.size > MAX_CONFIG_BYTES:
            return None
        fh = tar.extractfile(member)
        if fh is None:
            return None
        return json.loads(fh.read(MAX_CONFIG_BYTES).decode("utf-8"))
    except (KeyError, ValueError, json.JSONDecodeError):
        return None


def _read_oci_descriptor(tar: tarfile.TarFile, descriptor: dict) -> dict:
    digest = descriptor.get("digest", "")
    size = descriptor.get("size")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise ValueError("OCI 描述符缺少受支持的 SHA-256")
    if type(size) is not int or not 0 < size <= MAX_CONFIG_BYTES:
        raise ValueError(f"OCI 描述符大小无效（{digest}）")
    try:
        member = tar.getmember("blobs/sha256/" + digest[7:])
    except KeyError:
        raise ValueError(f"OCI 归档缺少描述符对象（{digest}）") from None
    if not member.isfile() or member.size != size:
        raise ValueError(f"OCI 描述符对象大小不符（{digest}）")
    with tar.extractfile(member) as source:
        content = source.read(size + 1)
    if hashlib.sha256(content).hexdigest() != digest[7:]:
        raise ValueError(f"OCI 描述符对象摘要不符（{digest}）")
    document = json.loads(content)
    if not isinstance(document, dict):
        raise ValueError("OCI 描述符对象需要 JSON 映射")
    return document


def _oci_images(tar: tarfile.TarFile, index: dict, result: dict) -> list[dict]:
    images = []
    remaining = MAX_IMAGE_DESCRIPTORS

    def visit(document: dict, depth: int) -> None:
        nonlocal remaining
        manifests = document.get("manifests")
        if not isinstance(manifests, list) or depth > 5:
            raise ValueError("OCI 镜像索引格式无效或嵌套过深")
        for entry in manifests:
            if not remaining:
                raise ValueError("OCI 索引超过分析条目上限")
            remaining -= 1
            try:
                if not isinstance(entry, dict):
                    raise ValueError("OCI 镜像描述符需要 JSON 映射")
                media_type = entry.get("mediaType")
                if not isinstance(media_type, str):
                    raise ValueError("OCI 描述符缺少媒体类型")
                if media_type in OCI_INDEX_TYPES:
                    visit(_read_oci_descriptor(tar, entry), depth + 1)
                    continue
                if media_type not in OCI_MANIFEST_TYPES:
                    raise ValueError("OCI 索引包含未识别的媒体类型")
                manifest = _read_oci_descriptor(tar, entry)
                config = manifest.get("config")
                annotations = entry.get("annotations")
                attestation = isinstance(annotations, dict) and annotations.get("vnd.docker.reference.type") == "attestation-manifest"
                if manifest.get("artifactType") or attestation:
                    continue
                if not isinstance(config, dict) or config.get("mediaType") not in OCI_CONFIG_TYPES:
                    raise ValueError("OCI 镜像缺少可读的镜像配置")
                measured = _read_oci_descriptor(tar, config)
                architecture = measured.get("architecture")
                arch = normalize_arch(architecture) if isinstance(architecture, str) else ""
                system = measured.get("os")
                declared = entry.get("platform") or {}
                if not arch or arch == "unknown" or not isinstance(system, str) or not system or system == "unknown":
                    raise ValueError("OCI 镜像配置缺少可确认的操作系统或架构")
                if not isinstance(declared, dict) or (normalize_arch(declared.get("architecture")) not in {"", arch}
                                                      or declared.get("os") not in {None, "", system}):
                    raise ValueError(f"OCI 平台声明与镜像配置不符（{entry['digest']}）")
                layers = manifest.get("layers")
                if not isinstance(layers, list):
                    raise ValueError("OCI 镜像清单缺少层列表")
                images.append({"digest": entry["digest"], "media_type": media_type, "config": config["digest"],
                               "architecture": arch, "os": system, "variant": measured.get("variant") or declared.get("variant", ""),
                               "layers": len(layers)})
            except (TypeError, ValueError) as failure:
                result["errors"].append(str(failure))

    visit(index, 0)
    if not images:
        result["errors"].append("OCI 归档中没有可确认平台的镜像配置")
    return images


def _analyze_image_tar(path: str, result: dict[str, Any]) -> None:
    result["architectures"] = []
    with tarfile.open(path, "r:*") as tar:
        count = _scan_tar_safety(tar, path, result)
        if result.get("safety", {}).get("safe_to_deploy") is False:
            return
        if count > MAX_ENTRIES:
            result["warnings"].append("归档条目过多，仅解析清单")
        details: dict[str, Any] = result["details"]
        manifest = _load_json_member(tar, "manifest.json")
        index = _load_json_member(tar, "index.json")
        config_doc: dict | None = None
        images: list[dict] = []

        if isinstance(index, dict) and (result["kind"] == "oci-image" or not manifest):
            details["format"] = "oci-image"
            layout = _load_json_member(tar, "oci-layout")
            details["oci_layout"] = isinstance(layout, dict) and layout.get("imageLayoutVersion") == "1.0.0"
            if not details["oci_layout"]:
                result["errors"].append("OCI 归档缺少有效的 oci-layout 1.0.0")
            images = _oci_images(tar, index, result)
        elif isinstance(manifest, list) and manifest:
            details["format"] = "docker-archive"
            if len(manifest) > MAX_IMAGE_DESCRIPTORS:
                result["errors"].append("Docker 归档超过分析条目上限")
            for entry in manifest[:MAX_IMAGE_DESCRIPTORS]:
                cfg_name = entry.get("Config", "")
                cfg = _load_json_member(tar, cfg_name) if cfg_name else None
                if isinstance(cfg, dict):
                    config_doc = cfg
                else:
                    cfg = {}
                if not cfg.get("architecture") or not cfg.get("os"):
                    result["errors"].append("Docker 归档缺少可确认的镜像配置")
                images.append(
                    {
                        "tags": entry.get("RepoTags") or [],
                        "config": cfg_name,
                        "layers": len(entry.get("Layers") or []),
                        "architecture": (cfg or {}).get("architecture", ""),
                        "os": (cfg or {}).get("os", ""),
                    }
                )
        else:
            result["status"] = "UNVERIFIED"
            result["errors"].append("未找到 manifest.json 或 index.json，无法确认镜像架构")
            return

        if config_doc and len(images) == 1:
            container_config = config_doc.get("config") or {}
            env = container_config.get("Env") or []
            details["image_config"] = {
                "architecture": config_doc.get("architecture", ""),
                "os": config_doc.get("os", ""),
                "created": config_doc.get("created", ""),
                "entrypoint": container_config.get("Entrypoint") or [],
                "cmd": container_config.get("Cmd") or [],
                "user": container_config.get("User", ""),
                "exposed_ports": sorted((container_config.get("ExposedPorts") or {}).keys()),
                "volumes": sorted((container_config.get("Volumes") or {}).keys()),
                "working_dir": container_config.get("WorkingDir", ""),
                # 环境变量只保留键名，避免泄漏密钥
                "env_keys": sorted({item.split("=", 1)[0] for item in env})[:80],
                "labels": sorted((container_config.get("Labels") or {}).keys())[:40],
            }
        architectures = sorted({normalize_arch(image.get("architecture")) for image in images if image.get("architecture")})
        systems = sorted({image["os"] for image in images if image.get("os")})
        result["architectures"] = architectures
        result["architecture"] = architectures[0] if len(architectures) == 1 and not result["errors"] else ""
        result["os"] = systems[0] if len(systems) == 1 and not result["errors"] else ""
        if result["errors"]:
            result["status"] = "UNVERIFIED"
        details["images"] = images


# --- Compose ---------------------------------------------------------------
def _analyze_compose(path: str, result: dict[str, Any]) -> None:
    import yaml

    with open(path, "rb") as fh:
        raw = fh.read(MAX_CONFIG_BYTES)
    doc = yaml.safe_load(raw)
    if not isinstance(doc, dict):
        result["status"] = "UNVERIFIED"
        result["errors"].append("compose 文件根节点不是映射")
        return
    services = doc.get("services") or {}
    if not isinstance(services, dict) or not services:
        result["status"] = "UNVERIFIED"
        result["errors"].append("compose 文件缺少 services")
        return
    summary: dict[str, Any] = {}
    ports: list[str] = []
    volumes: list[str] = []
    privileged: list[str] = []
    host_network: list[str] = []
    for name, svc in list(services.items())[:120]:
        if not isinstance(svc, dict):
            continue
        item = {
            "image": svc.get("image", ""),
            "build": bool(svc.get("build")),
            "restart": svc.get("restart", ""),
            "depends_on": svc.get("depends_on") or [],
            "network_mode": svc.get("network_mode", ""),
            "privileged": bool(svc.get("privileged")),
            "user": svc.get("user", ""),
            "cap_add": svc.get("cap_add") or [],
            "read_only": bool(svc.get("read_only")),
        }
        for port in svc.get("ports") or []:
            ports.append(f"{name}:{port}")
        for vol in svc.get("volumes") or []:
            text = vol if isinstance(vol, str) else json.dumps(vol, ensure_ascii=False)
            volumes.append(f"{name}:{text}")
        if item["privileged"]:
            privileged.append(name)
        if item["network_mode"] == "host":
            host_network.append(name)
        summary[name] = item
    result["details"] = {
        "version": doc.get("version", ""),
        "services": summary,
        "ports": ports,
        "volumes": volumes,
        "privileged_services": privileged,
        "host_network_services": host_network,
        "networks": sorted((doc.get("networks") or {}).keys()),
        "volumes_declared": sorted((doc.get("volumes") or {}).keys()),
    }
    if privileged:
        result["warnings"].append(f"存在 privileged 服务: {privileged}")


# --- ELF / 脚本 ------------------------------------------------------------
def _analyze_executable(path: str, result: dict[str, Any]) -> None:
    with open(path, "rb") as fh:
        head = fh.read(4)
        fh.seek(0)
        if head == b"\x7fELF":
            elf = parse_elf(fh)
            result["details"] = elf
            result["architecture"] = normalize_arch(elf.get("machine"))
            result["os"] = "linux"
            if elf.get("interpreter"):
                result["details"]["needs_interpreter"] = elf["interpreter"]
        else:
            fh.seek(0)
            text = fh.read(4096)
            if b"\x00" in text:
                result["status"] = "UNVERIFIED"
                result["details"] = {"looks_text": False}
                result["warnings"].append("未知二进制格式，未记录内容预览")
                return
            try:
                first_line = text.decode("utf-8", "replace").splitlines()[0]
            except IndexError:
                first_line = ""
            result["details"] = {
                "shebang": first_line if first_line.startswith("#!") else "",
                "looks_text": True,
                "preview_lines": [line for line in text.decode("utf-8", "replace").splitlines()[:20] if not line.startswith("#!")][:10],
            }
            result["warnings"].append("非 ELF 文件：仅记录脚本头部，不执行")


def parse_elf(fh: BinaryIO) -> dict[str, Any]:
    ident = fh.read(16)
    if ident[:4] != b"\x7fELF":
        raise ValueError("不是 ELF 文件")
    elf_class = ident[4]
    endian = "<" if ident[5] == 1 else ">"
    is64 = elf_class == 2
    if is64:
        header = struct.unpack(endian + "HHIQQQIHHHHHH", fh.read(64 - 16))
        e_type, e_machine, _, _, phoff, shoff, _, _, phentsize, phnum, shentsize, shnum, shstrndx = header
    else:
        header = struct.unpack(endian + "HHIIIIIHHHHHH", fh.read(52 - 16))
        e_type, e_machine, _, _, phoff, shoff, _, _, phentsize, phnum, shentsize, shnum, shstrndx = header

    program_headers = []
    for i in range(min(phnum, 256)):
        fh.seek(phoff + i * phentsize)
        if is64:
            p_type, p_flags, p_offset, p_vaddr, _, p_filesz, p_memsz, p_align = struct.unpack(
                endian + "IIQQQQQQ", fh.read(56)
            )
        else:
            p_type, p_offset, p_vaddr, _, p_filesz, p_memsz, p_flags, p_align = struct.unpack(
                endian + "IIIIIIII", fh.read(32)
            )
        program_headers.append(
            {"type": p_type, "offset": p_offset, "filesz": p_filesz, "memsz": p_memsz, "flags": p_flags}
        )

    interpreter = ""
    dynamic: dict[str, Any] = {"needed": [], "rpath": [], "runpath": [], "soname": ""}
    for ph in program_headers:
        if ph["type"] == 3:  # PT_INTERP
            fh.seek(ph["offset"])
            interpreter = fh.read(min(ph["filesz"], 512)).split(b"\x00")[0].decode("utf-8", "replace")
        elif ph["type"] == 2:  # PT_DYNAMIC
            dynamic = _parse_dynamic(fh, ph["offset"], ph["filesz"], is64, endian)

    sections = _parse_section_headers(fh, shoff, shentsize, shnum, is64, endian)
    versions = _parse_gnu_versions(fh, sections, is64, endian)

    return {
        "class": "ELF64" if is64 else "ELF32",
        "endianness": "little" if endian == "<" else "big",
        "machine": ELF_MACHINES.get(e_machine, f"machine-{e_machine}"),
        "type": {2: "executable", 3: "shared-object", 1: "relocatable", 4: "core"}.get(e_type, str(e_type)),
        "interpreter": interpreter,
        "needed": dynamic["needed"],
        "soname": dynamic["soname"],
        "rpath": dynamic["rpath"],
        "runpath": dynamic["runpath"],
        "symbol_versions": versions,
        "program_headers": len(program_headers),
    }


def _parse_dynamic(fh: BinaryIO, offset: int, size: int, is64: bool, endian: str) -> dict[str, Any]:
    entry_size = 16 if is64 else 8
    fmt = endian + ("qQ" if is64 else "iI")
    entries: list[tuple[int, int]] = []
    count = min(size // entry_size, 4096)
    for i in range(count):
        fh.seek(offset + i * entry_size)
        tag, val = struct.unpack(fmt, fh.read(entry_size))
        if tag == 0:
            break
        entries.append((tag, val))
    strtab_offset = next((val for tag, val in entries if tag == 5), None)
    strtab_size = next((val for tag, val in entries if tag == 10), None)

    def read_str(relative: int) -> str:
        if strtab_offset is None:
            return ""
        fh.seek(strtab_offset + relative)
        chunk = fh.read(512)
        return chunk.split(b"\x00")[0].decode("utf-8", "replace")

    needed = [read_str(val) for tag, val in entries if tag == 1][:64]
    soname = next((read_str(val) for tag, val in entries if tag == 14), "")
    rpath = [read_str(val) for tag, val in entries if tag == 15]
    runpath = [read_str(val) for tag, val in entries if tag == 29]
    return {
        "needed": needed,
        "soname": soname,
        "rpath": [p for item in rpath for p in item.split(":") if p],
        "runpath": [p for item in runpath for p in item.split(":") if p],
        "strtab_size": strtab_size,
    }


def _parse_section_headers(
    fh: BinaryIO, shoff: int, shentsize: int, shnum: int, is64: bool, endian: str
) -> list[dict[str, Any]]:
    sections = []
    for i in range(min(shnum, 512)):
        fh.seek(shoff + i * shentsize)
        if is64:
            name, s_type, flags, addr, offset, size, link, info, align, entsize = struct.unpack(
                endian + "IIQQQQIIQQ", fh.read(64)
            )
        else:
            name, s_type, flags, addr, offset, size, link, info, align, entsize = struct.unpack(
                endian + "IIIIIIIIII", fh.read(40)
            )
        sections.append(
            {
                "name_offset": name,
                "type": s_type,
                "offset": offset,
                "size": size,
                "link": link,
                "info": info,
                "entsize": entsize,
            }
        )
    return sections


def _parse_gnu_versions(
    fh: BinaryIO, sections: list[dict[str, Any]], is64: bool, endian: str
) -> dict[str, list[str]]:
    """解析 .gnu.version_r（Verneed）得到所需符号版本，如 GLIBC_2.34。"""
    SHT_GNU_VERNEED = 0x6FFFFFFE
    result: dict[str, list[str]] = {}
    for sec in sections:
        if sec["type"] != SHT_GNU_VERNEED or sec["size"] > MAX_MEMBER_BYTES:
            continue
        strtab = sections[sec["link"]] if 0 <= sec["link"] < len(sections) else None
        if strtab is None:
            continue

        def read_str(relative: int) -> str:
            fh.seek(strtab["offset"] + relative)
            return fh.read(256).split(b"\x00")[0].decode("utf-8", "replace")

        offset = sec["offset"]
        guard = 0
        while guard < 256:
            guard += 1
            fh.seek(offset)
            chunk = fh.read(16)
            if len(chunk) < 16:
                break
            _, vn_cnt, vn_file, vn_aux, vn_next = struct.unpack(endian + "HHIII", chunk)
            lib = read_str(vn_file)
            versions: list[str] = []
            aux_offset = offset + vn_aux
            for _ in range(min(vn_cnt, 256)):
                fh.seek(aux_offset)
                aux = fh.read(16)
                if len(aux) < 16:
                    break
                _, _, _, vna_name, vna_next = struct.unpack(endian + "IHHII", aux)
                versions.append(read_str(vna_name))
                if vna_next == 0:
                    break
                aux_offset += vna_next
            if lib:
                result.setdefault(lib, sorted(set(versions)))
            if vn_next == 0:
                break
            offset += vn_next
    return result


# --- RPM ------------------------------------------------------------------
RPM_TAGS = {
    1000: "name",
    1001: "version",
    1002: "release",
    1003: "epoch",
    1004: "summary",
    1014: "license",
    1022: "arch",
    1044: "sourcerpm",
    1049: "requires",
    1050: "require_versions",
}


def _analyze_rpm(path: str, result: dict[str, Any]) -> None:
    with open(path, "rb") as fh:
        lead = fh.read(96)
        if lead[:4] != b"\xed\xab\xee\xdb":
            result["status"] = "UNVERIFIED"
            result["errors"].append("RPM lead 魔数不匹配")
            return
        _sig_magic = fh.read(8)
        sig_count, sig_size = struct.unpack(">II", fh.read(8))
        fh.seek(sig_count * 16 + sig_size, 1)
        pad = (8 - (sig_count * 16 + sig_size) % 8) % 8
        fh.seek(pad, 1)
        magic = fh.read(8)
        if magic[:4] != b"\x8e\xad\xe8\x01":
            result["status"] = "UNVERIFIED"
            result["errors"].append("RPM header 魔数不匹配")
            return
        index_count, data_size = struct.unpack(">II", fh.read(8))
        if index_count > 10000 or data_size > MAX_MEMBER_BYTES:
            result["status"] = "UNVERIFIED"
            result["errors"].append("RPM header 规模异常")
            return
        index = [struct.unpack(">IIII", fh.read(16)) for _ in range(index_count)]
        data = fh.read(data_size)

    def read_value(tag: int, value_type: int, offset: int, count: int) -> Any:
        if value_type == 6:  # STRING
            return data[offset : data.find(b"\x00", offset)].decode("utf-8", "replace")
        if value_type == 8:  # STRING_ARRAY
            items = []
            pos = offset
            for _ in range(min(count, 500)):
                end = data.find(b"\x00", pos)
                if end < 0:
                    break
                items.append(data[pos:end].decode("utf-8", "replace"))
                pos = end + 1
            return items
        if value_type == 4:  # INT32
            return list(struct.unpack(f">{count}i", data[offset : offset + 4 * count]))
        return None

    fields: dict[str, Any] = {}
    for tag, value_type, offset, count in index:
        name = RPM_TAGS.get(tag)
        if not name:
            continue
        try:
            fields[name] = read_value(tag, value_type, offset, count)
        except Exception:
            continue
    result["details"] = fields
    result["architecture"] = normalize_arch(fields.get("arch"))
    result["os"] = "linux"


# --- DEB ------------------------------------------------------------------
def _analyze_deb(path: str, result: dict[str, Any]) -> None:
    with open(path, "rb") as fh:
        if fh.read(8) != b"!<arch>\n":
            raise ValueError("不是 ar 归档（deb）")
        end = os.fstat(fh.fileno()).st_size
        control: tuple[str, bytes] | None = None
        format_version = ""
        for _ in range(MAX_ENTRIES):
            if fh.tell() == end:
                break
            header = fh.read(60)
            if len(header) != 60 or header[58:] != b"`\n":
                raise ValueError("deb 成员头不完整")
            name = header[:16].decode("utf-8", "replace").strip().rstrip("/")
            size = int(header[48:58])
            next_member = fh.tell() + size + size % 2
            if size < 0 or next_member > end:
                raise ValueError("deb 成员长度无效")
            if name == "debian-binary" and size <= 32:
                format_version = fh.read(size).decode("ascii").strip()
            elif name.startswith("control.tar"):
                if control is not None or size > MAX_CONFIG_BYTES:
                    raise ValueError("deb control 成员重复或超过大小限制")
                control = (name, fh.read(size))
            fh.seek(next_member)
        if fh.tell() != end:
            raise ValueError("deb 成员数超过限制")
    if format_version != "2.0" or control is None:
        raise ValueError("deb 格式不支持或缺少 control 成员")
    name, packed = control
    expanded_limit = MAX_CONFIG_BYTES + 1
    if name == "control.tar.gz":
        with gzip.GzipFile(fileobj=io.BytesIO(packed)) as stream:
            tar_bytes = stream.read(expanded_limit)
    elif name == "control.tar.xz":
        decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=32 * 1024 * 1024)
        tar_bytes = decoder.decompress(packed, max_length=expanded_limit)
        if not decoder.eof:
            raise ValueError("deb control 压缩内容不完整或超过限制")
    elif name == "control.tar.zst":
        window_limit = 32 * 1024 * 1024
        if zstandard.get_frame_parameters(packed).window_size > window_limit:
            raise ValueError("deb control 解压窗口超过限制")
        with zstandard.ZstdDecompressor(max_window_size=window_limit).stream_reader(packed, read_across_frames=False) as stream:
            tar_bytes = stream.read(expanded_limit)
    elif name == "control.tar":
        tar_bytes = packed
    else:
        raise ValueError(f"不支持的 control 格式: {name}")
    if len(tar_bytes) >= expanded_limit:
        raise ValueError("deb control 解压数据超过限制")
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tar:
        metadata = [member for member in tar if member.name in {"control", "./control"}]
        if len(metadata) != 1 or not metadata[0].isfile():
            raise ValueError("deb control 文件缺失或类型异常")
        with tar.extractfile(metadata[0]) as text_file:
            text = text_file.read(MAX_CONFIG_BYTES).decode("utf-8", "replace")
    fields: dict[str, Any] = {}
    current_key = ""
    for line in text.splitlines():
        if line.startswith(" ") and current_key:
            fields[current_key] += " " + line.strip()
            continue
        if ":" in line:
            key, value = line.split(":", 1)
            current_key = key.strip()
            fields[current_key] = value.strip()
    details = {
        "format_version": format_version,
        "package": fields.get("Package", ""),
        "version": fields.get("Version", ""),
        "architecture": fields.get("Architecture", ""),
        "depends": [d.strip() for d in fields.get("Depends", "").split(",") if d.strip()],
        "pre_depends": [d.strip() for d in fields.get("Pre-Depends", "").split(",") if d.strip()],
        "recommends": [d.strip() for d in fields.get("Recommends", "").split(",") if d.strip()],
        "maintainer": fields.get("Maintainer", ""),
        "description": fields.get("Description", "")[:400],
        "installed_size": fields.get("Installed-Size", ""),
    }
    if not all(details[key] for key in ("package", "version", "architecture")):
        raise ValueError("deb 缺少包名、版本或架构")
    result["details"] = details
    result["architecture"] = normalize_arch(details["architecture"])
    result["os"] = "linux"


# --- ZIP 归档（只读元数据，绝不解压落盘） --------------------------------------
def _analyze_zip(path: str, result: dict[str, Any]) -> None:
    try:
        archive_size = os.path.getsize(path)
        zf = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        result["status"] = "UNVERIFIED"
        result["errors"].append(f"ZIP 归档不可读: {type(exc).__name__}")
        result["safety"] = {"safe_to_deploy": False, "violations": ["ZIP 归档结构损坏或不可读"], "entries": 0, "expanded_bytes": 0}
        return
    expanded_limit = min(MAX_EXPANDED_BYTES, max(2 * 1024**3, archive_size * 200)) if archive_size else MAX_EXPANDED_BYTES
    violations: list[str] = []
    names: list[str] = []
    count = 0
    expanded = 0
    nested = 0
    with zf:
        for info in zf.infolist():
            count += 1
            if count > MAX_ARCHIVE_ENTRIES:
                violations.append(f"归档条目数超过上限 {MAX_ARCHIVE_ENTRIES}")
                break
            name = info.filename or ""
            norm_name = name.replace("\\", "/")
            if len(names) < 5000 and name:
                names.append(name)
            parts = [part for part in norm_name.split("/") if part not in {"", "."}]
            if name.startswith("/") or norm_name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                violations.append(f"包含绝对路径成员：{name[:160]}")
            if ".." in parts:
                violations.append(f"包含路径穿越成员：{name[:160]}")
            if "\x00" in name:
                violations.append("成员名称包含非法字符")
            mode = (info.external_attr >> 16) & 0xFFFF
            file_type = stat.S_IFMT(mode)
            if file_type == stat.S_IFLNK:
                violations.append(f"包含符号链接成员（ZIP 拒绝链接项）：{name[:160]}")
            elif stat.S_ISCHR(mode) or stat.S_ISBLK(mode) or stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode):
                violations.append(f"包含特殊设备或管道文件：{name[:160]}")
            if not info.is_dir() and not norm_name.endswith("/"):
                expanded += max(0, int(info.file_size))
                lower = norm_name.lower()
                if lower.endswith(NESTED_ARCHIVE_SUFFIXES):
                    nested += 1
                    if nested > 500:
                        violations.append("归档内嵌套压缩包数量超过上限")
                if expanded > expanded_limit:
                    violations.append(f"归档展开体积超过限制（>{expanded_limit // (1024**3)} GiB）")
                    break
                if archive_size > 0 and expanded > 256 * 1024 * 1024 and expanded > archive_size * MAX_COMPRESSION_RATIO_HARD:
                    violations.append("归档压缩比超过安全上限，疑似压缩炸弹")
                    break
    unique_violations = list(dict.fromkeys(violations))[:10]
    result["safety"] = {
        "safe_to_deploy": not unique_violations,
        "violations": unique_violations,
        "entries": count,
        "expanded_bytes": expanded,
    }
    result["details"] = {
        "format": "zip",
        "entries": count,
        "top_level": sorted({n.replace("\\", "/").split("/")[0] for n in names if n})[:80],
        "has_install_script": any(re.search(r"(install|setup|deploy)\.(sh|py)$", n, re.IGNORECASE) for n in names),
        "has_compose": any(n.endswith(("docker-compose.yml", "docker-compose.yaml", "compose.yaml")) for n in names),
        "has_rpm_or_deb": any(n.endswith((".rpm", ".deb")) for n in names),
    }
    if unique_violations:
        result["status"] = "UNVERIFIED"
        result["errors"].extend(unique_violations)


# --- 通用归档 --------------------------------------------------------------
def _analyze_tar_or_plain(path: str, result: dict[str, Any]) -> None:
    if tarfile.is_tarfile(path):
        names: list[str] = []
        with tarfile.open(path, "r:*") as names_tar:
            max_names = 5000
            for member in names_tar:
                if len(names) < max_names:
                    names.append(member.name)
        with tarfile.open(path, "r:*") as safety_tar:
            count = _scan_tar_safety(safety_tar, path, result, nested_check=True)
        if result.get("safety", {}).get("safe_to_deploy") is False:
            result["details"] = {"entries": count, "top_level": sorted({n.split("/")[0] for n in names if n})[:80]}
            return
        result["details"] = {
            "entries": count,
            "top_level": sorted({n.split("/")[0] for n in names if n})[:80],
            "has_install_script": any(re.search(r"(install|setup|deploy)\.(sh|py)$", n) for n in names),
            "has_compose": any(n.endswith(("docker-compose.yml", "docker-compose.yaml", "compose.yaml")) for n in names),
            "has_rpm_or_deb": any(n.endswith((".rpm", ".deb")) for n in names),
        }
    else:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            head = fh.read(2048)
        result["details"] = {"size_bytes": size, "looks_text": b"\x00" not in head}
        result["safety"] = {"safe_to_deploy": True, "violations": [], "entries": 0, "expanded_bytes": size}
        result["warnings"].append("非归档文件，仅记录元数据")
