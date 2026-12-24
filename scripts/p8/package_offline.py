"""Produce the AMD64 control plane bundle from an explicit release file allowlist."""
import argparse
import hashlib
import shutil
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts/offline"
ASSETS = ("docker-27.5.1.tgz", "docker-compose-linux-x86_64",
          "vvp-host-agent-linux-amd64", "vvp-collector-linux-amd64", "vvp-collector-linux-arm64", "collector-release.json")
IMAGES = ("vvp/platform-backend:1.0.0", "postgres:16-alpine", "nginx:1.27-alpine")


def main(out, frontend):
    out.mkdir(exist_ok=True, parents=True)
    images = out / "platform-images.tar"
    bundle = out / "platform-bundle.tar.gz"
    installer = out / "offline-deploy.sh"
    for name in IMAGES:
        arch = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", name], text=True)
        if arch.strip() != "linux/amd64":
            raise RuntimeError(f"{name} {arch}")
    subprocess.run(["docker", "image", "save", "-o", str(images), *IMAGES], check=True)
    names = ["docker/docker-compose.yml", "backend/.env.example", "backend/requirements.txt", "backend/requirements-build.txt",
             "backend/requirements-container.lock", "frontend/package-lock.json", "docker/nginx/workbench.conf", "README.md",
             *("artifacts/bin/" + name for name in ASSETS)]
    files = {name: ROOT / name for name in names}
    for name in ("DEPLOY.md", "USER_GUIDE.md"):
        current = ROOT / "docs" / name
        files[f"docs/{name}"] = current if current.is_file() else ROOT / "docs/history" / name
    for pattern in ("docs/v2/*.md", "deploy/host/*.sh", "deploy/systemd/*.service", "shared/schemas/*.json"):
        files.update((path.relative_to(ROOT).as_posix(), path) for path in sorted(ROOT.glob(pattern)))
    files["frontend/dist/index.html"] = frontend / "index.html"
    files.update((f"frontend/dist/assets/{path.name}", path) for path in sorted((frontend / "assets").glob("*")))
    with tarfile.open(bundle, "w:gz") as tar:
        for name, path in files.items():
            if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(ROOT):
                raise ValueError(name)
            data = tar.gettarinfo(str(path), arcname=name)
            executable = name.endswith(".sh") or (name.startswith("artifacts/bin/") and not name.endswith(".json"))
            data.mode = 0o755 if executable else 0o644
            with path.open("rb") as source:
                tar.addfile(data, source)
    shutil.copyfile(ROOT / "deploy/host/offline-deploy.sh", installer)
    with (out / "SHA256SUMS").open("w", encoding="ascii", newline="\n") as manifest:
        for path in (images, bundle, installer):
            with path.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            manifest.write(f"{digest}  {path.name}\n")
            print(path.name, path.stat().st_size, digest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUT)
    parser.add_argument("--frontend", type=Path, default=ROOT / "frontend/dist")
    args = parser.parse_args()
    main(args.output, args.frontend)
