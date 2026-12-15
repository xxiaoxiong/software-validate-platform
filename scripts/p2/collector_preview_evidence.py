"""P2-02 采集器脱敏预览实机证据。

在真实 Linux 节点上运行新版采集器：
  1) `--preview` 只输出事实键/状态/类型，不输出事实值；
  2) 输出 `sensitive_markers=0`（无私钥/密码标记）；
  3) 预览不落盘（目录中不产生报告文件）；
  4) 同一二进制普通采集仍能生成可导入报告。

用法：后端目录下
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p2\\collector_preview_evidence.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p2-02-preview")
EVID.mkdir(parents=True, exist_ok=True)
CONTAINER = os.environ.get("VVP_NODE_CONTAINER", "vvp-lab-node")
BIN = ROOT / "artifacts/bin/vvp-collector-linux-amd64"
TIMELINE = EVID / "timeline.log"
CHECKS: dict[str, bool] = {}


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data: Any) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    (EVID / name).write_text(text, encoding="utf-8")


def check(name: str, ok: bool, note: str = "") -> bool:
    CHECKS[name] = bool(ok)
    log(f"{'PASS' if ok else 'FAIL'} {name} {note}")
    return bool(ok)


def run(cmd: list[str], timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def main() -> int:
    log(f"P2-02 开始，证据目录={EVID}")
    if not BIN.is_file():
        raise RuntimeError(f"缺少采集器二进制: {BIN}")
    cp = run(["docker", "cp", str(BIN), f"{CONTAINER}:/tmp/vvp-collector-preview"])
    if cp.returncode != 0:
        raise RuntimeError(cp.stderr[:300])
    run(["docker", "exec", CONTAINER, "chmod", "0755", "/tmp/vvp-collector-preview"])
    run(["docker", "exec", CONTAINER, "bash", "-lc", "rm -f /tmp/environment-report.json"])

    basic = run(
        [
            "docker",
            "exec",
            CONTAINER,
            "/tmp/vvp-collector-preview",
            "--preview",
            "--alias",
            "p2-preview",
            "--authorized-by",
            "evidence",
        ]
    )
    save("preview-basic.txt", basic.stdout + basic.stderr)
    check("preview_exit_0", basic.returncode == 0, f"exit={basic.returncode}")
    kernel = run(["docker", "exec", CONTAINER, "uname", "-r"]).stdout.strip()
    check(
        "preview_hides_values",
        "os.kernel_release" in basic.stdout
        and "脱敏预览" in basic.stdout
        and bool(kernel)
        and kernel not in basic.stdout,
        f"kernel={kernel} 未出现在预览中",
    )
    check("preview_no_sensitive_markers", "sensitive_markers=0" in basic.stdout, "sensitive_markers=0")
    saved = run(["docker", "exec", CONTAINER, "bash", "-lc", "test -f /tmp/environment-report.json && echo yes || echo no"])
    check("preview_writes_no_file", "no" in saved.stdout, saved.stdout.strip())

    deep = run(
        [
            "docker",
            "exec",
            CONTAINER,
            "/tmp/vvp-collector-preview",
            "--preview",
            "--mode",
            "deep",
            "--alias",
            "p2-preview-deep",
            "--authorized-by",
            "evidence",
        ]
    )
    save("preview-deep.txt", deep.stdout + deep.stderr)
    check("deep_preview_ok", deep.returncode == 0 and "sensitive_markers=0" in deep.stdout, f"exit={deep.returncode}")

    normal = run(
        [
            "docker",
            "exec",
            CONTAINER,
            "/tmp/vvp-collector-preview",
            "--offline",
            "--output",
            "/tmp/p2-preview-normal.json",
            "--alias",
            "p2-preview-normal",
            "--authorized-by",
            "evidence",
        ]
    )
    report = run(["docker", "exec", CONTAINER, "cat", "/tmp/p2-preview-normal.json"])
    data = json.loads(report.stdout) if report.returncode == 0 and report.stdout.strip() else {}
    save("normal-report.json", data)
    check(
        "normal_collection_unaffected",
        normal.returncode == 0 and len(data.get("facts") or []) >= 50,
        f"facts={len(data.get('facts') or [])}",
    )
    run(["docker", "exec", CONTAINER, "bash", "-lc", "rm -f /tmp/environment-report.json /tmp/p2-preview-normal.json"])

    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P2-02",
        "scope": "采集器脱敏预览",
        "status": "PASS" if passed == total else "FAIL",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "collector_sha256": "",
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "artifacts": sorted(p.name for p in EVID.iterdir() if p.is_file()),
    }
    save("result.json", result)
    log(f"P2-02 完成：{passed}/{total} 通过，状态 {result['status']}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
