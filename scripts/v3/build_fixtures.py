"""构建 V3 工程样例交付集合（镜像归档与目录布局），产物只保存在本地 artifacts/v3/fixtures。

不将 GB 级二进制提交到 Git。运行前确保 Docker 可用且本地已有 nginx:1.27-alpine、postgres:16-alpine
与 vvp/platform-backend:v3-workbench 镜像（由 docker compose build backend 生成）。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts" / "v3" / "fixtures"
DOCKER_SRC = ROOT / "fixtures" / "v3" / "docker"
NATIVE_SRC = ROOT / "fixtures" / "v3" / "native"


def run(*args: str) -> None:
    print("+", " ".join(args))
    subprocess.run(args, cwd=ROOT, check=True)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def build_docker_delivery() -> dict:
    images = OUT / "images"
    images.mkdir(parents=True, exist_ok=True)
    context = OUT / "api-build"
    if context.exists():
        shutil.rmtree(context)
    context.mkdir(parents=True)
    shutil.copy2(DOCKER_SRC / "api" / "api.py", context / "api.py")
    (context / "Dockerfile").write_text(
        "FROM vvp/platform-backend:v3-workbench\n"
        "USER root\n"
        "RUN mkdir -p /srv/app\n"
        "COPY api.py /srv/app/api.py\n"
        "WORKDIR /srv/app\n"
        'CMD ["python", "api.py"]\n',
        encoding="utf-8",
    )
    run("docker", "build", "-t", "demo/api:2.1", str(context))
    run("docker", "save", "-o", str(images / "api.tar"), "demo/api:2.1")
    run("docker", "save", "-o", str(images / "web.tar"), "nginx:1.27-alpine")
    run("docker", "save", "-o", str(images / "db.tar"), "postgres:16-alpine")

    delivery = OUT / "delivery-v2.1"
    if delivery.exists():
        shutil.rmtree(delivery)
    delivery.mkdir(parents=True)
    for name in ("compose.yaml", ".env.example", "README.md"):
        shutil.copy2(DOCKER_SRC / name, delivery / name)
    for folder in ("config", "web"):
        shutil.copytree(DOCKER_SRC / folder, delivery / folder)
    shutil.copytree(images, delivery / "images")
    files = []
    for path in sorted(p for p in delivery.rglob("*") if p.is_file()):
        files.append({
            "path": str(path.relative_to(delivery)).replace("\\", "/"),
            "bytes": path.stat().st_size,
            "sha256": sha256(path),
        })
    return {"delivery": str(delivery), "files": files, "total_bytes": sum(item["bytes"] for item in files)}


def build_native_delivery() -> dict:
    delivery = OUT / "delivery-native-v1.0"
    if delivery.exists():
        shutil.rmtree(delivery)
    shutil.copytree(NATIVE_SRC, delivery)
    files = []
    for path in sorted(p for p in delivery.rglob("*") if p.is_file()):
        files.append({
            "path": str(path.relative_to(delivery)).replace("\\", "/"),
            "bytes": path.stat().st_size,
            "sha256": sha256(path),
        })
    return {"delivery": str(delivery), "files": files, "total_bytes": sum(item["bytes"] for item in files)}


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    docker_result = build_docker_delivery()
    native_result = build_native_delivery()
    summary = {"docker": docker_result, "native": native_result}
    (OUT / "manifest.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("docker delivery total bytes:", docker_result["total_bytes"], "files:", len(docker_result["files"]))
    print("native delivery total bytes:", native_result["total_bytes"], "files:", len(native_result["files"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
