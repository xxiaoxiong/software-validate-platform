"""Record the version and digest of both freshly built collector executables."""
import hashlib
import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ARCHITECTURES = {"amd64": 62, "arm64": 183}


def main():
    directory = ROOT / "artifacts/bin"
    version = (ROOT / "agents/collector/VERSION").read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Collector VERSION must identify the build")
    entries = {}
    for architecture, machine in ARCHITECTURES.items():
        name = f"vvp-collector-linux-{architecture}"
        path = directory / name
        with path.open("rb") as executable:
            header = executable.read(20)
            if header[:6] != b"\x7fELF\x02\x01" or int.from_bytes(header[18:20], "little") != machine:
                raise ValueError(f"{name} is not the expected Linux ELF")
            executable.seek(0)
            digest = hashlib.file_digest(executable, "sha256").hexdigest()
        entries[architecture] = {"name": name, "version": version, "bytes": path.stat().st_size, "sha256": digest}
    temporary = directory / "collector-release.json.part"
    temporary.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf8")
    temporary.replace(directory / "collector-release.json")


if __name__ == "__main__":
    main()
