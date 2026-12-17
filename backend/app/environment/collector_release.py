"""Expose only packaged collector binaries whose bytes match the build manifest."""
import hashlib
import json
import re
from pathlib import Path

from app.config import get_settings


COLLECTOR_ARCHITECTURES = {"amd64": 62, "arm64": 183}


def release_manifest(root: Path) -> dict:
    try:
        manifest = json.loads((root / "collector-release.json").read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {}
    return manifest if isinstance(manifest, dict) else {}


def inspect_collector(root: Path, architecture: str, metadata: object) -> dict:
    name = f"vvp-collector-linux-{architecture}"
    unavailable = {"architecture": architecture, "name": name, "available": False}
    if not isinstance(metadata, dict) or metadata.get("name") != name:
        return unavailable
    version = metadata.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        return unavailable
    path = root / name
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size != metadata.get("bytes"):
            return unavailable
        with path.open("rb") as executable:
            header = executable.read(20)
            if header[:6] != b"\x7fELF\x02\x01" or int.from_bytes(header[18:20], "little") != COLLECTOR_ARCHITECTURES[architecture]:
                return unavailable
            executable.seek(0)
            digest = hashlib.file_digest(executable, "sha256").hexdigest()
    except OSError:
        return unavailable
    if digest != metadata.get("sha256"):
        return unavailable
    return {**unavailable, "available": True, "version": version, "bytes": metadata["bytes"], "sha256": digest}


def collector_release(architecture: str | None = None) -> list[dict]:
    root = Path(get_settings().runtime_assets_dir)
    manifest = release_manifest(root)
    architectures = (architecture,) if architecture else COLLECTOR_ARCHITECTURES
    return [inspect_collector(root, name, manifest.get(name)) for name in architectures]
