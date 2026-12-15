"""Produce the AMD64 control plane bundle from an explicit release file allowlist."""
import hashlib
import shutil
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts/offline"
ASSETS = ("docker-27.5.1.tgz", "docker-compose-linux-x86_64",
          "vvp-host-agent-linux-amd64", "vvp-collector-linux-amd64", "vvp-collector-linux-arm64")
IMAGES = ("vvp/platform-backend:1.0.0", "postgres:16-alpine", "nginx:1.27-alpine")


def main():
    OUT.mkdir(exist_ok=True)
    images = OUT / "platform-images.tar"
    bundle = OUT / "platform-bundle.tar.gz"
    installer = OUT / "offline-deploy.sh"
    for name in IMAGES:
        arch = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", name], text=True)
        if arch.strip() != "linux/amd64":
            raise RuntimeError(f"{name} {arch}")
    subprocess.run(["docker", "image", "save", "-o", str(images), *IMAGES], check=True)
    files = ["docker-compose.yml", "backend/.env.example", "backend/requirements.txt",
             "infra/nginx/workbench.conf", "docs/DEPLOY.md", "docs/USER_GUIDE.md", "README.md",
             "frontend/dist/index.html", *("artifacts/bin/" + name for name in ASSETS)]
    for pattern in ("frontend/dist/assets/*", "infra/host/*.sh", "infra/host-agent/*.service", "schemas/*.json"):
        files.extend(path.relative_to(ROOT).as_posix() for path in sorted(ROOT.glob(pattern)))
    with tarfile.open(bundle, "w:gz") as tar:
        for name in files:
            path = ROOT / name
            if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(ROOT):
                raise ValueError(name)
            data = tar.gettarinfo(str(path), arcname=name)
            data.mode = 0o755 if name.endswith(".sh") or name.startswith("artifacts/bin/") else 0o644
            with path.open("rb") as source:
                tar.addfile(data, source)
    shutil.copyfile(ROOT / "infra/host/offline-deploy.sh", installer)
    with (OUT / "SHA256SUMS").open("w", encoding="ascii", newline="\n") as manifest:
        for path in (images, bundle, installer):
            with path.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            manifest.write(f"{digest}  {path.name}\n")
            print(path.name, path.stat().st_size, digest)


if __name__ == "__main__":
    main()
