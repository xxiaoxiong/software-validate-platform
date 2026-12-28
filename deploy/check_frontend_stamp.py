#!/usr/bin/env python3
"""A02 前端构建指纹、依赖新鲜度、原子替换回滚与统一 ensure 编排（跨平台纯标准库，Python 3.9+）。

子命令：
  compute      计算 commit + source_hash + lock_hash + package_hash 聚合 stamp
  verify       校验 dist/index.html 与 dist/build-stamp.json 是否匹配当前源码
  deps-check   校验 node_modules 依赖是否与 package-lock.json 一致
  mark-deps    npm ci 成功后记录 package-lock.json SHA256 标记
  write-stamp  原子写入 dist/build-stamp.json
  swap         带备份回滚地把构建好的 next 目录替换到 dist
  ensure       统一编排 deps-check → npm ci → 安全构建到临时目录 → 回滚保护替换 → stamp（供 start.ps1 与 start.sh 共用）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid


class FrontendStampError(RuntimeError):
    code = "FRONTEND_STAMP_ERROR"


class OfflineDependencyError(FrontendStampError):
    code = "OFFLINE_DEPENDENCY_UNAVAILABLE"


class NpmCiError(FrontendStampError):
    code = "NPM_CI_FAILED"


class FrontendBuildError(FrontendStampError):
    code = "FRONTEND_BUILD_FAILED"


def utcnow() -> str:
    import datetime as dt

    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:6]}")
    try:
        tmp.write_text(content, encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                os.replace(tmp, path)
            except OSError:
                pass


def git_stdout(root: Path, args: list[str]) -> str | None:
    try:
        p = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout if p.returncode == 0 else None


FRONTEND_WATCH_PATHS = [
    "frontend/src",
    "frontend/package.json",
    "frontend/package-lock.json",
    "frontend/index.html",
    "frontend/vite.config.js",
    "frontend/tsconfig.json",
]


def compute_stamp(root: Path | str, commit: str | None = None) -> dict:
    root = Path(root).resolve()
    if commit is None:
        out = git_stdout(root, ["rev-parse", "HEAD"])
        commit = (out or "").strip() or "unknown"
    status_out = git_stdout(root, ["status", "--porcelain", "--", *FRONTEND_WATCH_PATHS])
    dirty = bool(status_out and status_out.strip())

    source_files: list[tuple[str, Path]] = []
    src_dir = root / "frontend/src"
    if src_dir.is_dir():
        for dirpath, dirnames, filenames in os.walk(src_dir):
            dirnames[:] = sorted(d for d in dirnames if d not in {"node_modules", "dist", "__pycache__"})
            for name in sorted(filenames):
                p = Path(dirpath) / name
                if p.is_file():
                    source_files.append((p.relative_to(root).as_posix(), p))
    for extra in ("frontend/index.html", "frontend/vite.config.js", "frontend/tsconfig.json"):
        p = root / extra
        if p.is_file():
            source_files.append((extra, p))

    source_files.sort(key=lambda x: x[0])
    lines = [f"{rel}:{sha256_file(p)}" for rel, p in source_files]
    source_hash = sha256_bytes("\n".join(lines).encode("utf-8"))

    lock_path = root / "frontend/package-lock.json"
    pkg_path = root / "frontend/package.json"
    lock_hash = sha256_file(lock_path) if lock_path.is_file() else sha256_bytes(b"")
    package_hash = sha256_file(pkg_path) if pkg_path.is_file() else sha256_bytes(b"")
    stamp = sha256_bytes(f"{commit}|{source_hash}|{lock_hash}|{package_hash}".encode("utf-8"))[:32]
    return {
        "algorithm_version": 1,
        "commit": commit,
        "dirty": dirty,
        "source_hash": source_hash,
        "lock_hash": lock_hash,
        "package_hash": package_hash,
        "stamp": stamp,
    }


def write_stamp(root: Path | str, dist_dir: Path | str | None = None, commit: str | None = None) -> dict:
    root = Path(root).resolve()
    dist = Path(dist_dir).resolve() if dist_dir else root / "frontend/dist"
    payload = compute_stamp(root, commit=commit)
    payload["built_at"] = utcnow()
    atomic_write_text(dist / "build-stamp.json", json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return payload


def verify_stamp(root: Path | str, dist_dir: Path | str | None = None, offline_ok: bool = False) -> dict:
    root = Path(root).resolve()
    dist = Path(dist_dir).resolve() if dist_dir else root / "frontend/dist"
    current = compute_stamp(root)
    base = {
        "expected_stamp": current["stamp"],
        "commit": current["commit"],
        "source_hash": current["source_hash"],
        "lock_hash": current["lock_hash"],
        "package_hash": current["package_hash"],
        "dist_dir": str(dist),
        "offline_ok": offline_ok,
    }
    index_file = dist / "index.html"
    stamp_file = dist / "build-stamp.json"
    if not index_file.is_file() or index_file.stat().st_size == 0 or not stamp_file.is_file() or stamp_file.stat().st_size == 0:
        return {**base, "fresh": False, "reason": "missing_dist_or_stamp", "actual_stamp": None}
    try:
        stored = json.loads(stamp_file.read_text(encoding="utf-8"))
    except Exception:
        return {**base, "fresh": False, "reason": "invalid_stamp_json", "actual_stamp": None}
    actual_stamp = stored.get("stamp")
    base["actual_stamp"] = actual_stamp
    base["actual_commit"] = stored.get("commit")
    if stored.get("algorithm_version", 1) != current["algorithm_version"] or actual_stamp != current["stamp"]:
        return {**base, "fresh": False, "reason": "stamp_mismatch"}
    return {**base, "fresh": True, "reason": "ok"}


def _packages_signature(lock_data: dict) -> dict:
    out = {}
    for k, info in (lock_data.get("packages") or {}).items():
        if k == "" or not isinstance(info, dict):
            continue
        out[k] = (info.get("version"), info.get("resolved"), info.get("integrity"))
    return out


def deps_check(root: Path | str) -> dict:
    root = Path(root).resolve()
    frontend = root / "frontend"
    nm = frontend / "node_modules"
    lock = frontend / "package-lock.json"
    if not lock.is_file():
        return {"deps_fresh": False, "reason": "missing_package_lock"}
    lock_sha = sha256_file(lock)
    if not nm.is_dir():
        return {"deps_fresh": False, "reason": "missing_node_modules_or_marker", "lock_hash": lock_sha}

    marker = nm / ".vvp-install-lock-sha256"
    if marker.is_file():
        recorded = marker.read_text(encoding="utf-8", errors="replace").strip()
        if recorded == lock_sha:
            return {"deps_fresh": True, "reason": "ok_marker", "lock_hash": lock_sha}
        return {"deps_fresh": False, "reason": "lock_changed", "lock_hash": lock_sha, "detail": "package-lock.json 自上次 npm ci 后已变更"}

    hidden = nm / ".package-lock.json"
    if not hidden.is_file():
        return {"deps_fresh": False, "reason": "missing_node_modules_or_marker", "lock_hash": lock_sha}
    try:
        root_lock = json.loads(lock.read_text(encoding="utf-8"))
        hid_lock = json.loads(hidden.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"deps_fresh": False, "reason": "invalid_lock_json", "detail": str(exc)}
    if root_lock.get("lockfileVersion") != hid_lock.get("lockfileVersion"):
        return {"deps_fresh": False, "reason": "lock_changed", "detail": "lockfileVersion 不一致"}
    if _packages_signature(root_lock) != _packages_signature(hid_lock):
        return {"deps_fresh": False, "reason": "lock_changed", "detail": "node_modules/.package-lock.json 包版本与根 lock 不一致"}
    return {"deps_fresh": True, "reason": "ok_hidden_lock", "lock_hash": lock_sha}


def mark_deps(root: Path | str) -> dict:
    root = Path(root).resolve()
    nm = root / "frontend/node_modules"
    nm.mkdir(parents=True, exist_ok=True)
    lock_sha = sha256_file(root / "frontend/package-lock.json")
    atomic_write_text(nm / ".vvp-install-lock-sha256", lock_sha + "\n")
    return {"marked": True, "lock_hash": lock_sha}


def swap_dist_with_rollback(dist_dir: Path | str, next_dir: Path | str) -> dict:
    """安全替换 dist：构建产物先在 next_dir 独立就绪并校验，替换失败完整恢复旧 dist。

    - 优先目录原子 rename（旧 dist → 备份，next → dist）；
    - 若目录被 bind-mount 占用导致 rename 失败，自动降级为文件级覆盖并备份恢复；
    - 成功后旧版本保留为同级 `dist.prev`（或同级唯一备份目录），供人工回滚。
    """
    dist = Path(dist_dir).resolve()
    nxt = Path(next_dir).resolve()
    for required in ("index.html", "build-stamp.json"):
        rf = nxt / required
        if not rf.is_file() or rf.stat().st_size == 0:
            raise FrontendBuildError(f"NEXT_DIST_INVALID: 新构建目录缺少非空 {required}（旧 dist 未触碰）")
    if dist == nxt:
        raise FrontendStampError("dist 与 next_dir 不能是同一目录")

    dist.parent.mkdir(parents=True, exist_ok=True)
    work_backup = dist.parent / f".dist-backup-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    prev_keep = dist.parent / "dist.prev"
    old_existed = dist.is_dir()
    moved_old = False

    if old_existed:
        try:
            os.rename(dist, work_backup)
            moved_old = True
        except OSError:
            shutil.copytree(dist, work_backup)
            moved_old = False

    method = "rename" if moved_old or not old_existed else "copy"
    try:
        if method == "rename":
            try:
                os.rename(nxt, dist)
            except OSError:
                # 跨卷或瞬时占用时降级复制（nxt 在 rename 成功后已移走，仅在 copy 分支刷新）
                method = "copy"
        if method == "copy":
            shutil.copytree(nxt, dist, dirs_exist_ok=True)
            # 文件级覆盖分支最后显式刷新入口与指纹文件
            for entry in ("index.html", "build-stamp.json"):
                shutil.copyfile(nxt / entry, dist / entry)
    except Exception as exc:
        # 回滚恢复旧版本
        try:
            if old_existed and work_backup.is_dir():
                if dist.exists() and not dist.is_dir():
                    os.replace(dist, work_backup / ".corrupt-file")
                shutil.copytree(work_backup, dist, dirs_exist_ok=True)
                for entry in ("index.html", "build-stamp.json"):
                    if (work_backup / entry).is_file():
                        shutil.copyfile(work_backup / entry, dist / entry)
            elif not old_existed and dist.exists():
                shutil.rmtree(dist, ignore_errors=True)
        except Exception as rollback_exc:
            raise FrontendBuildError(
                f"FRONTEND_SWAP_ROLLBACK_FAILED: 替换失败且自动恢复异常（备份保留于 {work_backup}）：{rollback_exc}"
            ) from exc
        raise FrontendBuildError(f"FRONTEND_SWAP_ROLLED_BACK: 替换 dist 失败，旧版本已恢复：{exc}") from exc

    backup_kept: str | None = None
    if work_backup.is_dir():
        try:
            if prev_keep.exists():
                shutil.rmtree(prev_keep, ignore_errors=True)
            if prev_keep.exists():
                # 目录被占用删不掉时换个时间戳目录保留
                prev_keep = dist.parent / f"dist.prev-{int(time.time())}"
            os.rename(work_backup, prev_keep)
            backup_kept = str(prev_keep)
        except OSError:
            backup_kept = str(work_backup)

    return {"swapped": True, "method": method, "backup_dir": backup_kept, "dist_dir": str(dist)}


def default_npm_runner(cmd: list[str], cwd: Path, env: dict) -> int:
    npm_exe = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm_exe:
        raise FrontendStampError("未找到 npm 可执行程序，请安装 Node.js 22")
    real_cmd = [npm_exe] + cmd[1:]
    proc = subprocess.run(real_cmd, cwd=str(cwd), env=env)
    return proc.returncode


def _default_log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def ensure_frontend(
    root: Path | str,
    rebuild: bool = False,
    offline: bool = False,
    allow_stale: bool = False,
    dist_dir: Path | str | None = None,
    runner=None,
    npm_cache: Path | str | None = None,
    log_fn=None,
) -> dict:
    """统一前端依赖/构建编排（PowerShell、Bash 与测试共用同一实现，杜绝逻辑漂移）。"""
    root = Path(root).resolve()
    log = log_fn or _default_log
    run = runner or default_npm_runner
    frontend = root / "frontend"
    dist = Path(dist_dir).resolve() if dist_dir else frontend / "dist"

    deps_before = deps_check(root)
    ci_ran = False
    build_ran = False
    skipped_stale = False

    if not deps_before["deps_fresh"] or rebuild:
        log(f"[frontend-ensure] 依赖检查：deps_fresh={deps_before['deps_fresh']} reason={deps_before.get('reason')} rebuild={rebuild} -> 执行 npm ci")
        ci_cmd = ["npm", "ci", "--no-audit", "--no-fund"]
        if offline:
            ci_cmd += ["--offline", "--prefer-offline"]
        ci_env = os.environ.copy()
        if npm_cache:
            ci_env["npm_config_cache"] = str(Path(npm_cache).resolve())
        rc = run(ci_cmd, frontend, ci_env)
        if rc != 0:
            if offline:
                raise OfflineDependencyError(
                    f"OFFLINE_DEPENDENCY_UNAVAILABLE: 离线模式 npm ci --offline 失败（退出码 {rc}），本地 npm 缓存缺少锁定依赖。"
                    f"请先在联网环境执行 npm ci 预热缓存或使用离线 node_modules 包；旧 dist 未被改动。"
                )
            raise NpmCiError(f"NPM_CI_FAILED: npm ci 失败退出码 {rc}；旧 dist 保持原样未修改")
        mark_deps(root)
        ci_ran = True
    else:
        log(f"[frontend-ensure] 依赖指纹匹配（{deps_before.get('reason')}），跳过 npm ci")

    ver = verify_stamp(root, dist)
    needs_build = rebuild or not ver["fresh"]
    info = compute_stamp(root)
    swap_info = None

    if needs_build:
        if allow_stale and (dist / "index.html").is_file() and not rebuild:
            skipped_stale = True
            log("!" * 72)
            log("WARNING: -AllowStaleFrontend 已显式开启！dist 与当前源码指纹不一致仍跳过前端重建。")
            log("风险：浏览器页面可能不是当前 commit/源码对应版本；仅限调试逃生门。")
            log("!" * 72)
        else:
            log(f"[frontend-ensure] 前端需要构建：rebuild={rebuild} verify_reason={ver['reason']} stamp={info['stamp']}")
            next_dir = dist.parent / f"{dist.name}.next-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
            next_dir.mkdir(parents=True, exist_ok=False)
            try:
                build_env = os.environ.copy()
                build_env["VITE_BUILD_STAMP"] = info["stamp"]
                build_env["VITE_COMMIT_SHA"] = info["commit"]
                build_env["VITE_BUILD_ID"] = info["stamp"][:16]
                if npm_cache:
                    build_env["npm_config_cache"] = str(Path(npm_cache).resolve())
                build_cmd = ["npm", "run", "build", "--", "--outDir", str(next_dir), "--emptyOutDir"]
                rc = run(build_cmd, frontend, build_env)
                if rc != 0:
                    raise FrontendBuildError(
                        f"FRONTEND_BUILD_FAILED: npm run build 失败退出码 {rc}；构建在临时目录隔离进行，"
                        f"旧 dist 完整保留（回滚保护未受影响），临时目录已清理。"
                    )
                write_stamp(root, next_dir, commit=info["commit"])
                for required in ("index.html", "build-stamp.json"):
                    rf = next_dir / required
                    if not rf.is_file() or rf.stat().st_size == 0:
                        raise FrontendBuildError(f"构建产物校验失败：{rf} 不存在或为空，取消替换并保留旧 dist")
                swap_info = swap_dist_with_rollback(dist, next_dir)
                build_ran = True
                log(f"[frontend-ensure] 前端构建与替换完成 method={swap_info['method']} backup={swap_info.get('backup_dir')}")
            finally:
                if next_dir.exists():
                    shutil.rmtree(next_dir, ignore_errors=True)

    final_ver = verify_stamp(root, dist)
    if not skipped_stale and not final_ver["fresh"]:
        raise FrontendBuildError(f"构建后 stamp 校验仍不通过（reason={final_ver['reason']}），拒绝启动旧前端")

    final_stamp = info["stamp"]
    app_version = os.environ.get("VVP_APP_VERSION") or "4.1.0"
    env_map = {
        "VVP_COMMIT_SHA": info["commit"],
        "VVP_BUILD_ID": final_stamp[:16],
        "VVP_APP_VERSION": app_version,
        "VVP_BUILD_STAMP": final_stamp,
        "VITE_BUILD_STAMP": final_stamp,
        "VITE_COMMIT_SHA": info["commit"],
    }
    return {
        "ok": True,
        "commit": info["commit"],
        "build_id": final_stamp[:16],
        "stamp": final_stamp,
        "source_hash": info["source_hash"],
        "lock_hash": info["lock_hash"],
        "package_hash": info["package_hash"],
        "ci_ran": ci_ran,
        "build_ran": build_ran,
        "skipped_stale": skipped_stale,
        "fresh": final_ver["fresh"],
        "dist_dir": str(dist),
        "deps_before": deps_before,
        "swap": swap_info,
        "env": env_map,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A02 前端构建指纹与防旧 dist 工具（跨平台纯标准库）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_compute = sub.add_parser("compute")
    p_compute.add_argument("--root", type=Path, required=True)
    p_compute.add_argument("--commit", default=None)

    p_verify = sub.add_parser("verify")
    p_verify.add_argument("--root", type=Path, required=True)
    p_verify.add_argument("--dist-dir", type=Path, default=None)
    p_verify.add_argument("--offline-ok", action="store_true")

    p_deps = sub.add_parser("deps-check")
    p_deps.add_argument("--root", type=Path, required=True)

    p_mark = sub.add_parser("mark-deps")
    p_mark.add_argument("--root", type=Path, required=True)

    p_write = sub.add_parser("write-stamp")
    p_write.add_argument("--root", type=Path, required=True)
    p_write.add_argument("--dist-dir", type=Path, default=None)
    p_write.add_argument("--commit", default=None)

    p_swap = sub.add_parser("swap")
    p_swap.add_argument("--dist-dir", type=Path, required=True)
    p_swap.add_argument("--next-dir", type=Path, required=True)

    p_ensure = sub.add_parser("ensure")
    p_ensure.add_argument("--root", type=Path, required=True)
    p_ensure.add_argument("--rebuild", action="store_true")
    p_ensure.add_argument("--offline", action="store_true")
    p_ensure.add_argument("--allow-stale", action="store_true")
    p_ensure.add_argument("--dist-dir", type=Path, default=None)
    p_ensure.add_argument("--npm-cache", type=Path, default=None)

    args = ap.parse_args(argv)
    root = getattr(args, "root", None)
    try:
        if args.cmd == "compute":
            print(json.dumps(compute_stamp(root, commit=args.commit), ensure_ascii=False))
            return 0
        if args.cmd == "verify":
            res = verify_stamp(root, dist_dir=args.dist_dir, offline_ok=args.offline_ok)
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res["fresh"] else 1
        if args.cmd == "deps-check":
            res = deps_check(root)
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res["deps_fresh"] else 1
        if args.cmd == "mark-deps":
            print(json.dumps(mark_deps(root), ensure_ascii=False))
            return 0
        if args.cmd == "write-stamp":
            print(json.dumps(write_stamp(root, dist_dir=args.dist_dir, commit=args.commit), ensure_ascii=False))
            return 0
        if args.cmd == "swap":
            res = swap_dist_with_rollback(args.dist_dir, args.next_dir)
            print(json.dumps(res, ensure_ascii=False))
            return 0
        if args.cmd == "ensure":
            res = ensure_frontend(
                root,
                rebuild=args.rebuild,
                offline=args.offline,
                allow_stale=args.allow_stale,
                dist_dir=args.dist_dir,
                npm_cache=args.npm_cache,
            )
            print(json.dumps(res, ensure_ascii=False))
            return 0
    except FrontendStampError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "error": str(exc)}, ensure_ascii=False))
        print(f"[check_frontend_stamp] ERROR {exc.code}: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, OfflineDependencyError) else 1
    except Exception as exc:
        print(json.dumps({"ok": False, "code": "UNEXPECTED_ERROR", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        print(f"[check_frontend_stamp] UNEXPECTED {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
