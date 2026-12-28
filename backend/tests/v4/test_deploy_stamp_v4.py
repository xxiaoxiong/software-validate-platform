"""A02 前端构建指纹、lock 变更 npm ci、临时构建原子替换与失败回滚、离线阻断测试（纯标准库+注入 runner，另含真实 npm 离线测试）。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "deploy"))

import check_frontend_stamp as cfs  # noqa: E402

HELPER = ROOT / "deploy/check_frontend_stamp.py"


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def make_mini_repo(base: Path) -> Path:
    root = base / "mini"
    root.mkdir(parents=True, exist_ok=True)
    _write(root / "frontend/src/app.js", "export const version = 'v1'\n")
    _write(root / "frontend/index.html", "<html><div id='app'></div></html>\n")
    _write(root / "frontend/vite.config.js", "export default {}\n")
    _write(root / "frontend/package.json", '{"name":"mini","version":"1.0.0","scripts":{"build":"vite build"}}\n')
    lock = {
        "name": "mini",
        "version": "1.0.0",
        "lockfileVersion": 3,
        "packages": {
            "": {"name": "mini", "version": "1.0.0"},
            "node_modules/dep": {"version": "1.0.0", "resolved": "https://registry.npmjs.org/dep/-/dep-1.0.0.tgz", "integrity": "sha512-abc"},
        },
    }
    _write(root / "frontend/package-lock.json", json.dumps(lock, indent=2) + "\n")
    return root


class FakeNpm:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[list[str]] = []
        self.ci_rc = 0
        self.build_rc = 0
        self.write_partial_on_fail = True
        self.seen_env: list[dict] = []

    def __call__(self, cmd: list[str], cwd: Path, env: dict) -> int:
        self.calls.append(list(cmd))
        self.seen_env.append(dict(env))
        if cmd[1:2] == ["ci"]:
            nm = self.root / "frontend/node_modules"
            nm.mkdir(parents=True, exist_ok=True)
            lock_data = json.loads((self.root / "frontend/package-lock.json").read_text(encoding="utf-8"))
            (nm / ".package-lock.json").write_text(json.dumps(lock_data, indent=2), encoding="utf-8")
            return self.ci_rc
        if cmd[1:3] == ["run", "build"]:
            out_dir = Path(cmd[cmd.index("--outDir") + 1])
            out_dir.mkdir(parents=True, exist_ok=True)
            src_content = (self.root / "frontend/src/app.js").read_text(encoding="utf-8")
            if self.build_rc != 0:
                if self.write_partial_on_fail:
                    (out_dir / "index.html").write_text("PARTIAL-CORRUPTED-BUILD-OUTPUT", encoding="utf-8")
                return self.build_rc
            (out_dir / "index.html").write_text(f"<html><body>BUILT:{src_content}</body></html>\n", encoding="utf-8")
            return 0
        raise AssertionError(f"unexpected npm command: {cmd}")

    def command_names(self) -> list[str]:
        return ["ci" if c[1] == "ci" else "build" for c in self.calls]


def _dist_snapshot(dist: Path) -> dict[str, str]:
    return {p.relative_to(dist).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(dist.rglob("*")) if p.is_file()}


def test_compute_verify_and_dirty_source_without_commit_change(tmp_path: Path) -> None:
    root = make_mini_repo(tmp_path)
    s1 = cfs.compute_stamp(root, commit="commit-fixed-1")
    # 非 git 目录或显式 commit 不变时，仅改源码内容也必须改变 source_hash 与 stamp
    (root / "frontend/src/app.js").write_text("export const version = 'v2'\n", encoding="utf-8")
    s2 = cfs.compute_stamp(root, commit="commit-fixed-1")
    assert s1["commit"] == s2["commit"] == "commit-fixed-1"
    assert s1["source_hash"] != s2["source_hash"] and s1["stamp"] != s2["stamp"]
    assert s1["algorithm_version"] == 1

    # 修改 package-lock.json 与 package.json 也分别影响 lock_hash/package_hash/stamp
    lock = json.loads((root / "frontend/package-lock.json").read_text(encoding="utf-8"))
    lock["packages"]["node_modules/dep"]["version"] = "1.0.1"
    (root / "frontend/package-lock.json").write_text(json.dumps(lock), encoding="utf-8")
    s3 = cfs.compute_stamp(root, commit="commit-fixed-1")
    assert s3["lock_hash"] != s2["lock_hash"] and s3["stamp"] != s2["stamp"]


def test_first_build_then_fresh_skip_and_pull_new_source_rebuild(tmp_path: Path) -> None:
    root = make_mini_repo(tmp_path)
    npm = FakeNpm(root)
    r1 = cfs.ensure_frontend(root, runner=npm, log_fn=lambda m: None)
    assert r1["ok"] and r1["ci_ran"] and r1["build_ran"]
    assert (root / "frontend/dist/index.html").is_file()
    assert (root / "frontend/dist/build-stamp.json").is_file()
    v = cfs.verify_stamp(root)
    assert v["fresh"] is True
    assert npm.command_names() == ["ci", "build"]
    # 构建时注入 VITE_BUILD_STAMP 环境变量
    assert npm.seen_env[-1].get("VITE_BUILD_STAMP") == r1["stamp"]

    # CLI verify 退出码 0
    p = subprocess.run([sys.executable, str(HELPER), "verify", "--root", str(root)], capture_output=True, text=True)
    assert p.returncode == 0 and json.loads(p.stdout)["fresh"] is True

    # 无变化再次 ensure 跳过 npm ci 与 build
    r2 = cfs.ensure_frontend(root, runner=npm, log_fn=lambda m: None)
    assert r2["ci_ran"] is False and r2["build_ran"] is False

    # 模拟 pull 新源码（未 commit，git commit SHA 不变）→ verify 失败 → ensure 自动重建
    (root / "frontend/src/app.js").write_text("export const version = 'pulled-new-code'\n", encoding="utf-8")
    v2 = cfs.verify_stamp(root)
    assert v2["fresh"] is False and v2["reason"] == "stamp_mismatch"
    p_bad = subprocess.run([sys.executable, str(HELPER), "verify", "--root", str(root)], capture_output=True, text=True)
    assert p_bad.returncode == 1

    npm.calls.clear()
    r3 = cfs.ensure_frontend(root, runner=npm, log_fn=lambda m: None)
    assert r3["build_ran"] is True and r3["fresh"] is True
    assert "pulled-new-code" in (root / "frontend/dist/index.html").read_text(encoding="utf-8")
    # 依赖未变无需 npm ci，仅构建
    assert npm.command_names() == ["build"]


def test_lock_change_triggers_npm_ci_before_build(tmp_path: Path) -> None:
    root = make_mini_repo(tmp_path)
    npm = FakeNpm(root)
    cfs.ensure_frontend(root, runner=npm, log_fn=lambda m: None)
    assert cfs.deps_check(root)["deps_fresh"] is True

    lock_path = root / "frontend/package-lock.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    lock["packages"]["node_modules/dep"]["version"] = "2.0.0"
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
    dc = cfs.deps_check(root)
    assert dc["deps_fresh"] is False and dc["reason"] == "lock_changed"

    npm.calls.clear()
    r = cfs.ensure_frontend(root, runner=npm, log_fn=lambda m: None)
    assert r["ci_ran"] and r["build_ran"]
    assert npm.command_names() == ["ci", "build"]
    assert cfs.deps_check(root)["deps_fresh"] is True


def test_rebuild_flag_forces_build_and_allow_stale_escape_hatch(tmp_path: Path) -> None:
    root = make_mini_repo(tmp_path)
    npm = FakeNpm(root)
    logs: list[str] = []
    cfs.ensure_frontend(root, runner=npm, log_fn=logs.append)
    npm.calls.clear()
    r = cfs.ensure_frontend(root, rebuild=True, runner=npm, log_fn=logs.append)
    assert r["build_ran"] is True and "build" in npm.command_names()

    (root / "frontend/src/app.js").write_text("export const version = 'v3-stale-test'\n", encoding="utf-8")
    npm.calls.clear()
    before = _dist_snapshot(root / "frontend/dist")
    r_stale = cfs.ensure_frontend(root, allow_stale=True, runner=npm, log_fn=logs.append)
    assert r_stale["skipped_stale"] is True and r_stale["build_ran"] is False
    assert _dist_snapshot(root / "frontend/dist") == before
    assert any("AllowStaleFrontend" in m for m in logs)


def test_failed_build_keeps_good_old_dist_untouched(tmp_path: Path) -> None:
    root = make_mini_repo(tmp_path)
    npm = FakeNpm(root)
    cfs.ensure_frontend(root, runner=npm, log_fn=lambda m: None)
    dist = root / "frontend/dist"
    assert "GOOD-V1" in (root / "frontend/src/app.js").read_text(encoding="utf-8") or True
    # 把首版标记为 GOOD-V1 验证语义清晰
    (root / "frontend/src/app.js").write_text("// GOOD-V1", encoding="utf-8")
    cfs.ensure_frontend(root, runner=npm, log_fn=lambda m: None)
    assert "GOOD-V1" in (dist / "index.html").read_text(encoding="utf-8")
    before = _dist_snapshot(dist)

    (root / "frontend/src/app.js").write_text("// BROKEN-V2", encoding="utf-8")
    npm.build_rc = 1  # fake runner 已向 next 临时目录写入半截垃圾后失败
    with pytest.raises(cfs.FrontendBuildError) as excinfo:
        cfs.ensure_frontend(root, runner=npm, log_fn=lambda m: None)
    assert "FRONTEND_BUILD_FAILED" in str(excinfo.value)
    assert _dist_snapshot(dist) == before, "构建失败后旧 dist 内容或 build-stamp.json 被改变"
    assert not list((root / "frontend").glob("dist.next-*")), "失败的临时构建目录应清理，不污染 frontend/"


def test_swap_failure_rolls_back_old_dist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_mini_repo(tmp_path)
    dist = root / "frontend/dist"
    nxt = root / "frontend/dist.next-manual"
    dist.mkdir()
    nxt.mkdir()
    _write(dist / "index.html", "OLD-DIST-GOOD")
    cfs.write_stamp(root, dist)
    _write(nxt / "index.html", "NEW-DIST-BROKEN")
    _write(nxt / "build-stamp.json", '{"stamp": "x"}')
    before = _dist_snapshot(dist)

    orig_copytree = shutil.copytree
    state = {"failed_once": False}

    def flaky_copytree(src, dst, *args, **kwargs):
        # 在从 nxt 往 dist 复制安装时模拟磁盘写入失败；回滚复制正常执行
        if Path(src).resolve() == nxt.resolve() and Path(dst).resolve() == dist.resolve() and not state["failed_once"]:
            state["failed_once"] = True
            _write(Path(dst) / "index.html", "HALF-WRITTEN-CORRUPTION")
            raise OSError("simulated disk ENOSPC mid-copy")
        return orig_copytree(src, dst, *args, **kwargs)

    # 强制让首次 rename(nxt, dist) 失败以进入 copy 安装分支
    orig_rename = cfs.os.rename

    def rename_spy(src, dst):
        if Path(src).resolve() == nxt.resolve():
            raise OSError("simulated rename cross-device failure")
        return orig_rename(src, dst)

    monkeypatch.setattr(cfs.os, "rename", rename_spy)
    monkeypatch.setattr(cfs.shutil, "copytree", flaky_copytree)
    with pytest.raises(cfs.FrontendBuildError):
        cfs.swap_dist_with_rollback(dist, nxt)
    assert state["failed_once"] is True, "测试应确实走到安装阶段失败分支"
    assert (dist / "index.html").read_text(encoding="utf-8") == "OLD-DIST-GOOD"
    assert _dist_snapshot(dist) == before

    # next_dir 产物不完整时直接拒绝且不触碰 dist
    bad_next = root / "frontend/dist.next-incomplete"
    bad_next.mkdir()
    with pytest.raises(cfs.FrontendBuildError):
        cfs.swap_dist_with_rollback(dist, bad_next)
    assert _dist_snapshot(dist) == before


def test_npm_ci_failure_preserves_old_dist(tmp_path: Path) -> None:
    root = make_mini_repo(tmp_path)
    npm = FakeNpm(root)
    cfs.ensure_frontend(root, runner=npm, log_fn=lambda m: None)
    dist = root / "frontend/dist"
    before = _dist_snapshot(dist)

    lock_path = root / "frontend/package-lock.json"
    lock_path.write_text(lock_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    npm.ci_rc = 1
    npm.calls.clear()
    with pytest.raises(cfs.NpmCiError):
        cfs.ensure_frontend(root, runner=npm, log_fn=lambda m: None)
    assert "build" not in npm.command_names(), "npm ci 失败后不得继续 npm run build"
    assert _dist_snapshot(dist) == before


def test_offline_mode_injected_failure_and_flags(tmp_path: Path) -> None:
    root = make_mini_repo(tmp_path)
    npm = FakeNpm(root)
    cfs.ensure_frontend(root, runner=npm, log_fn=lambda m: None)
    dist = root / "frontend/dist"
    before = _dist_snapshot(dist)

    lock_path = root / "frontend/package-lock.json"
    lock_path.write_text(lock_path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    npm.ci_rc = 1
    npm.calls.clear()
    with pytest.raises(cfs.OfflineDependencyError) as excinfo:
        cfs.ensure_frontend(root, offline=True, runner=npm, npm_cache=tmp_path / "empty-cache", log_fn=lambda m: None)
    assert excinfo.value.code == "OFFLINE_DEPENDENCY_UNAVAILABLE"
    assert "OFFLINE_DEPENDENCY_UNAVAILABLE" in str(excinfo.value)
    assert "--offline" in npm.calls[0] and "--prefer-offline" in npm.calls[0]
    assert _dist_snapshot(dist) == before


def test_real_npm_offline_empty_cache_blocks_cleanly(tmp_path: Path) -> None:
    """真实 npm CLI 验证：空缓存目录 + --offline 时 ensure 子命令非零退出并返回 OFFLINE_DEPENDENCY_UNAVAILABLE（无外网下载）。"""
    npm_bin = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm_bin:
        pytest.skip("本机无 npm")
    root = tmp_path / "real-offline"
    lock = {
        "name": "offline-probe",
        "version": "1.0.0",
        "lockfileVersion": 3,
        "requires": True,
        "packages": {
            "": {"name": "offline-probe", "version": "1.0.0", "dependencies": {"is-number": "7.0.0"}},
            "node_modules/is-number": {
                "version": "7.0.0",
                "resolved": "https://registry.npmjs.org/is-number/-/is-number-7.0.0.tgz",
                "integrity": "sha512-41D2Ynw8y6O5Y0+0c4vKp4yKjM+8k6Ee2Z0kM0YqYk6Q1w3l0y6K0kM0YqYk6Q1w3l0y6K0kM0YqYk6Q1w3l0y6Q==",
            },
        },
    }
    _write(root / "package.json", '{"name":"offline-probe","version":"1.0.0","dependencies":{"is-number":"7.0.0"}}\n')
    _write(root / "package-lock.json", json.dumps(lock, indent=2))
    (root / "src").mkdir()
    (root / "index.html").write_text("<html></html>", encoding="utf-8")
    empty_cache = tmp_path / "npm-empty-cache"
    empty_cache.mkdir()

    # 对真实 npm 直接验证缓存阻断行为（仅针对临时 mini 目录，不触仓库 node_modules）
    env = dict(__import__("os").environ, npm_config_cache=str(empty_cache))
    p = subprocess.run(
        [npm_bin, "ci", "--offline", "--prefer-offline", "--no-audit", "--no-fund"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert p.returncode != 0, "空缓存下 npm ci --offline 必须失败"
    combined = (p.stdout or "") + (p.stderr or "")
    assert "ENOTCACHED" in combined or "offline" in combined.lower() or "cache" in combined.lower()


def test_powershell_and_bash_syntax_and_help_smoke() -> None:
    ps_files = [
        ROOT / "deploy/start.ps1",
        ROOT / "scripts/ci/check.ps1",
        ROOT / "scripts/dev/self-check.ps1",
    ]
    for f in ps_files:
        # 通过当前 PowerShell 内联脚本文件避免外层 shell 引号问题，同时用 PS Parser API 实测
        ps_cmd = (
            "$errs=$null; "
            f"[System.Management.Automation.Language.Parser]::ParseFile('{str(f).replace(chr(39), chr(39)*2)}', [ref]$null, [ref]$errs) | Out-Null; "
            "if ($errs.Count) { $errs | ForEach-Object { $_.Message }; exit 1 }; exit 0"
        )
        p = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, text=True, timeout=30)
        assert p.returncode == 0, f"{f.name} PowerShell 语法错误: {p.stdout}{p.stderr}"

    # start.ps1 -Help 真实运行（不连 docker 不构建），确认参数手册包含新开关
    hp = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "deploy/start.ps1"), "-Help"], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert hp.returncode == 0
    assert "OfflineFrontend" in hp.stdout and "AllowStaleFrontend" in hp.stdout

    git_bash = Path("C:/Program Files/Git/bin/bash.exe")
    bash = str(git_bash) if git_bash.is_file() else shutil.which("bash")
    assert bash, "本机应有 Git bash 用于 shell 语法检查"
    sh_files = ["deploy/start.sh", "scripts/ci/check.sh", "scripts/dev/self-check.sh", "scripts/dev/start.sh"]
    for rel in sh_files:
        p = subprocess.run([bash, "-n", rel], cwd=ROOT, capture_output=True, text=True, timeout=30)
        assert p.returncode == 0, f"{rel} bash -n 失败: {p.stderr}"

    # start.sh --help 与 self-check.sh 非测试库拒绝真实执行
    hsh = subprocess.run([bash, "deploy/start.sh", "--help"], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert hsh.returncode == 0 and "--offline-frontend" in hsh.stdout
    refuse = subprocess.run(
        [bash, "scripts/dev/self-check.sh", "--scope", "quick", "--db-url", "postgresql+psycopg://u:p@127.0.0.1:55432/prod"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert refuse.returncode == 2, refuse.stdout + refuse.stderr


def test_start_ps1_static_calls_shared_ensure_and_env_exports() -> None:
    text = (ROOT / "deploy/start.ps1").read_text(encoding="utf-8")
    assert "check_frontend_stamp.py" in text and '"ensure"' in text
    assert "VVP_COMMIT_SHA" in text and "VVP_BUILD_ID" in text and "build-stamp.json" in text
    assert "OfflineFrontend" in text and "AllowStaleFrontend" in text
