"""构建 V3 工程样例交付集合（镜像归档与目录布局），产物只保存在本地 artifacts/v3/fixtures。

不将 GB 级二进制提交到 Git。运行前确保 Docker 可用且本地已有 nginx:1.27-alpine、postgres:16-alpine
与 vvp/platform-backend:v3-workbench 镜像（由 docker compose build backend 生成）。
用法：
  python scripts/v3/build_fixtures.py                 # 构建小样、脚本自管、原生、失败样例
  python scripts/v3/build_fixtures.py --with-large    # 额外生成真实 1 GiB 与 5 GiB 数据集变体（约 6.7 GiB 本地磁盘）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts" / "v3" / "fixtures"
DOCKER_SRC = ROOT / "fixtures" / "v3" / "docker"
DOCKER_SCRIPT_SRC = ROOT / "fixtures" / "v3" / "docker-script"
NATIVE_SRC = ROOT / "fixtures" / "v3" / "native"
NATIVE_FAIL_SRC = ROOT / "fixtures" / "v3" / "native-fail"
MIB = 1024 * 1024
GIB = 1024 * MIB


def run(*args: str) -> None:
    print("+", " ".join(args))
    subprocess.run(args, cwd=ROOT, check=True)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(8 * MIB), b""):
            digest.update(block)
    return digest.hexdigest()


def write_random_file(path: Path, size_bytes: int) -> None:
    """生成真实随机二进制资料数据（由样例应用启动后读取并计算 SHA-256）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    remaining = size_bytes
    print(f"generating {path.name}: {size_bytes / GIB:.3f} GiB")
    with path.open("wb") as handle:
        while remaining > 0:
            chunk = os.urandom(min(4 * MIB, remaining))
            handle.write(chunk)
            remaining -= len(chunk)


def summarize(delivery: Path) -> dict:
    files = []
    for path in sorted(p for p in delivery.rglob("*") if p.is_file()):
        files.append({
            "path": str(path.relative_to(delivery)).replace("\\", "/"),
            "bytes": path.stat().st_size,
            "sha256": sha256(path),
        })
    return {"delivery": str(delivery), "files": files, "total_bytes": sum(item["bytes"] for item in files)}


def _ignore_cache(_dir, names):
    return [name for name in names if name == "__pycache__" or name.endswith(".pyc")]


def fresh_dir(path: Path) -> Path:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return path


def copy_docker_base(destination: Path, images: Path, *, script_mode: bool = False) -> None:
    for name in ("compose.yaml", ".env.example"):
        shutil.copy2(DOCKER_SRC / name, destination / name)
    shutil.copy2((DOCKER_SCRIPT_SRC if script_mode else DOCKER_SRC) / "README.md", destination / "README.md")
    for folder in ("config", "web"):
        shutil.copytree(DOCKER_SRC / folder, destination / folder)
    shutil.copytree(images, destination / "images")
    if script_mode:
        shutil.copy2(DOCKER_SCRIPT_SRC / "install.sh", destination / "install.sh")


def build_images() -> Path:
    images = OUT / "images"
    images.mkdir(parents=True, exist_ok=True)
    context = fresh_dir(OUT / "api-build")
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
    return images


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--with-large", action="store_true", help="额外生成真实 1 GiB 与 5 GiB 数据集变体（Docker）")
    parser.add_argument("--native-large", action="store_true", help="仅追加生成原生 1 GiB 与 5 GiB 数据集变体并合并 manifest")
    args = parser.parse_args()
    if args.native_large:
        manifest_path = OUT / "manifest.json"
        summary = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
        one = fresh_dir(OUT / "delivery-native-v1.0-1g")
        shutil.rmtree(one)
        shutil.copytree(NATIVE_SRC, one, ignore=_ignore_cache)
        write_random_file(one / "data" / "library" / "part-001.bin", 1 * GIB)
        summary["native_1g"] = summarize(one)
        five = fresh_dir(OUT / "delivery-native-v1.0-5g")
        shutil.rmtree(five)
        shutil.copytree(NATIVE_SRC, five, ignore=_ignore_cache)
        for index in range(1, 6):
            write_random_file(five / "data" / "library" / f"part-{index:03d}.bin", 1 * GIB)
        summary["native_5g"] = summarize(five)
        manifest_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        for name in ("native_1g", "native_5g"):
            item = summary[name]
            print(f"{name}: total_bytes={item['total_bytes']} ({item['total_bytes'] / GIB:.3f} GiB) files={len(item['files'])}")
        return 0
    OUT.mkdir(parents=True, exist_ok=True)
    images = build_images()
    summary: dict[str, dict] = {}

    base = fresh_dir(OUT / "delivery-v2.1")
    copy_docker_base(base, images)
    summary["docker"] = summarize(base)

    scripted = fresh_dir(OUT / "delivery-docker-script-v2.1")
    copy_docker_base(scripted, images, script_mode=True)
    summary["docker_script"] = summarize(scripted)

    native = fresh_dir(OUT / "delivery-native-v1.0")
    shutil.rmtree(native)
    shutil.copytree(NATIVE_SRC, native, ignore=_ignore_cache)
    summary["native"] = summarize(native)

    native_fail = fresh_dir(OUT / "delivery-native-fail")
    shutil.rmtree(native_fail)
    shutil.copytree(NATIVE_FAIL_SRC, native_fail, ignore=_ignore_cache)
    summary["native_fail"] = summarize(native_fail)

    if args.with_large:
        one = fresh_dir(OUT / "delivery-v2.1-1g")
        copy_docker_base(one, images)
        write_random_file(one / "data" / "library" / "part-001.bin", 480 * MIB)
        summary["docker_1g"] = summarize(one)
        five = fresh_dir(OUT / "delivery-v2.1-5g")
        copy_docker_base(five, images)
        for index in range(1, 6):
            write_random_file(five / "data" / "library" / f"part-{index:03d}.bin", 1 * GIB)
        summary["docker_5g"] = summarize(five)

    (OUT / "manifest.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    for name, item in summary.items():
        print(f"{name}: total_bytes={item['total_bytes']} ({item['total_bytes'] / GIB:.3f} GiB) files={len(item['files'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
