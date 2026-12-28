#!/usr/bin/env python3
"""C10：构建来源（provenance）与 GNU sha256sum 兼容校验和清单生成器。

输出：
- SHA256SUMS：每行 `<sha256hex>  <path>`（两个空格，可用 sha256sum -c 在清单所在目录校验）
- provenance.json：build_id/commit/dirty/builder/invocation/materials/subjects
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import time
import uuid


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def git_info(root: Path) -> tuple[str, bool]:
    commit = "unknown"
    dirty = False
    try:
        p = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(root), capture_output=True, text=True, timeout=15)
        if p.returncode == 0:
            commit = p.stdout.strip()
        s = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=str(root), capture_output=True, text=True, timeout=15)
        dirty = bool(s.stdout.strip()) if s.returncode == 0 else False
    except Exception:
        pass
    return commit, dirty


def digest_path(target: Path) -> tuple[str, int]:
    target = target.resolve()
    if target.is_file():
        return sha256_file(target), target.stat().st_size
    if target.is_dir():
        items: list[str] = []
        total = 0
        for p in sorted(target.rglob("*"), key=lambda x: x.as_posix()):
            if p.is_file() and not p.is_symlink():
                rel = p.relative_to(target).as_posix()
                fh = sha256_file(p)
                items.append(f"{rel}:{fh}")
                total += p.stat().st_size
        return hashlib.sha256("\n".join(items).encode("utf-8")).hexdigest(), total
    raise FileNotFoundError(f"构建产物不存在: {target}")


def build_provenance(
    root: Path,
    subjects: list[Path],
    sums_path: Path,
    provenance_path: Path,
    invocation: list[str] | None = None,
    started_at: str | None = None,
    build_id: str | None = None,
) -> dict:
    root = Path(root).resolve()
    sums_path = sums_path.resolve()
    provenance_path = provenance_path.resolve()
    sums_path.parent.mkdir(parents=True, exist_ok=True)
    provenance_path.parent.mkdir(parents=True, exist_ok=True)

    commit, dirty = git_info(root)
    t_start = started_at or utcnow()
    subject_entries = []
    sums_lines = []
    for s in subjects:
        s_res = Path(s).resolve()
        digest, size = digest_path(s_res)
        try:
            rel_label = s_res.relative_to(root).as_posix()
            sums_label = os.path.relpath(s_res, start=sums_path.parent).replace("\\", "/")
        except ValueError:
            rel_label = str(s)
            sums_label = str(s_res).replace("\\", "/")
        subject_entries.append({"path": rel_label, "sha256": digest, "size_bytes": size})
        sums_lines.append(f"{digest}  {sums_label}\n")

    atomic_write(sums_path, "".join(sums_lines))

    materials = []
    for rel in (
        "backend/requirements.txt",
        "backend/requirements-container.lock",
        "frontend/package-lock.json",
        "agents/collector/go.mod",
        "agents/host-agent/go.mod",
    ):
        p = root / rel
        if p.is_file():
            materials.append({"path": rel, "sha256": sha256_file(p)})
    for src_dir in ("backend/app", "frontend/src"):
        p = root / src_dir
        if p.is_dir():
            d, _ = digest_path(p)
            materials.append({"path": src_dir, "sha256": d, "kind": "directory-tree"})

    finished = utcnow()
    if not build_id:
        seed = json.dumps({"commit": commit, "subjects": subject_entries}, sort_keys=True)
        build_id = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]

    prov = {
        "build_id": build_id,
        "commit": commit,
        "dirty": dirty,
        "builder": {
            "hostname": socket.gethostname(),
            "platform": platform.platform(),
            "python": platform.python_version(),
            "machine": platform.machine(),
            "runner_type": os.environ.get("GITHUB_RUNNER_NAME", "local"),
        },
        "started_at": t_start,
        "finished_at": finished,
        "invocation": invocation if invocation is not None else [os.path.basename(sys_argv0()), *os.sys.argv[1:]],
        "materials": materials,
        "subjects": subject_entries,
        "checksums_file": os.path.relpath(sums_path, start=provenance_path.parent).replace("\\", "/"),
    }
    atomic_write(provenance_path, json.dumps(prov, ensure_ascii=False, indent=2) + "\n")
    return prov


def sys_argv0() -> str:
    import sys

    return sys.argv[0] if sys.argv else "build_provenance.py"


def atomic_write(path: Path, content: str) -> None:
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:6]}")
    try:
        tmp.write_text(content, encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def main(argv: list[str] | None = None) -> int:
    t0 = time.monotonic()
    root_default = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description="生成 SHA256SUMS 与 provenance.json（C10）")
    ap.add_argument("paths", nargs="+", type=Path, help="构建产物文件或目录")
    ap.add_argument("--root", type=Path, default=root_default)
    ap.add_argument("--out-dir", type=Path, default=None, help="SHA256SUMS 与 provenance.json 输出目录")
    ap.add_argument("--sha256sums", type=Path, default=None)
    ap.add_argument("--provenance", type=Path, default=None)
    ap.add_argument("--command", action="append", default=[], help="构建调用命令（可重复，作为 invocation 记录）")
    ap.add_argument("--build-id", default=None)
    args = ap.parse_args(argv)

    out_dir = (args.out_dir or (args.root / "artifacts/release")).resolve()
    sums_path = args.sha256sums or (out_dir / "SHA256SUMS")
    prov_path = args.provenance or (out_dir / "provenance.json")
    invocation = args.command or [sys_argv0(), *(argv if argv is not None else os.sys.argv[1:])]
    prov = build_provenance(args.root, args.paths, sums_path, prov_path, invocation=invocation, build_id=args.build_id)
    print(f"[provenance] build_id={prov['build_id']} subjects={len(prov['subjects'])} elapsed={time.monotonic()-t0:.2f}s sums={sums_path} provenance={prov_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
