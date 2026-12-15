"""Linux 侧一致性检查：在平台生产镜像（Linux）+ PostgreSQL 上跑后端测试与 lint。

用途：开发机是 Windows、交付目标是 Linux 服务器，用同一个镜像内的 Python 运行时验证
`pytest`/`ruff` 结果一致，避免“开发机绿、服务器不可复现”。

用法（仓库根目录，Docker 可用、PostgreSQL 已监听 55432）：
  python scripts/ci/linux_check.py            # 自动准备 wheel 并运行
  python scripts/ci/linux_check.py --no-lint  # 仅跑 pytest

依赖：Docker、网络（首次下载 wheel）；证据写入 artifacts/test-evidence/linux-ci-parity/。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EVID = ROOT / "artifacts/test-evidence/linux-ci-parity"
IMAGE = os.environ.get("VVP_CHECK_IMAGE", "vvp/platform-backend:1.0.0")
TEST_DB = os.environ.get(
    "VVP_TEST_DATABASE_URL", "postgresql+psycopg://vvp:vvp@host.docker.internal:55432/vvp_test"
)
PYTEST_PKGS = ["pytest==9.2.0", "pytest-asyncio==1.5.0", "pytest-timeout==2.4.0"]
RUFF_PKG = ["ruff==0.8.4"]
WHEEL_FILTERS = ("pytest", "pluggy", "iniconfig", "packaging", "pygments", "colorama", "typing_extensions", "ruff")


def ensure_wheels(wheels: Path) -> None:
    wheels.mkdir(parents=True, exist_ok=True)
    have = {p.name.split("-")[0].lower() for p in wheels.glob("*.whl")}
    needed = [p for p in PYTEST_PKGS + RUFF_PKG if p.split("==")[0].lower().replace("-", "_") not in have]
    if not needed:
        return
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "download",
        "--only-binary=:all:",
        "--platform",
        "manylinux2014_x86_64",
        "--python-version",
        "3.12",
        "-d",
        str(wheels),
        *needed,
    ]
    print("==> pip download", " ".join(needed))
    subprocess.run(cmd, check=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-lint", action="store_true")
    parser.add_argument("--wheels", default=str(ROOT / "artifacts/work/vvp-wheels"))
    args = parser.parse_args()

    if not TEST_DB.split("?", 1)[0].endswith("/vvp_test"):
        raise ValueError("requires dedicated vvp_test")
    wheels = Path(args.wheels)
    ensure_wheels(wheels)
    EVID.mkdir(parents=True, exist_ok=True)

    install = "pip install --no-index --find-links=/wheels --target=/tmp/testdeps " + " ".join(PYTEST_PKGS)
    if not args.no_lint:
        install += " " + " ".join(RUFF_PKG)
    steps = [
        "set -eo pipefail",
        "uname -a > /evidence/env.txt",
        "python -V >> /evidence/env.txt",
        f"{install} >> /evidence/env.txt 2>&1",
        "PYTHONPATH=/tmp/testdeps python -m pytest -q -p no:cacheprovider 2>&1 | tee /evidence/pytest.log",
    ]
    if not args.no_lint:
        steps.append(
            "PYTHONPATH=/tmp/testdeps python -m ruff check --no-cache app tests ../scripts "
            "2>&1 | tee /evidence/ruff.log"
        )
    cmd = [
        "docker",
        "run",
        "--rm",
        "--entrypoint",
        "bash",
        "--add-host=host.docker.internal:host-gateway",
        "--network", os.getenv("VVP_CHECK_NETWORK", "bridge"),
        "-v",
        f"{ROOT}:/repo:ro",
        "-v",
        f"{EVID}:/evidence",
        "-v",
        f"{wheels}:/wheels:ro",
        "-w",
        "/repo/backend",
        "-e",
        "VVP_TEST_DATABASE_URL",
        IMAGE,
        "-lc",
        "; ".join(steps),
    ]
    print("==> Linux 容器内运行 pytest" + ("" if args.no_lint else " + ruff"))
    result = subprocess.run(cmd, env={**os.environ, "VVP_TEST_DATABASE_URL": TEST_DB}, check=False)
    print(f"==> 证据已写入 {EVID}")
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
