"""自动检查器（P5-05）与部署后漂移复核（P5-06）。"""
from __future__ import annotations

import posixpath
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from app.sandbox.guest import GuestConnector

CHECK_TYPES = {"process", "systemd", "port", "http", "file", "disk", "log", "external", "container"}
_CHECK_NUMBERS = {
    "port": {"port": (None, 1, 65535)},
    "external": {"port": (None, 1, 65535)},
    "http": {"status": (200, 100, 599), "timeout_seconds": (10, 1, 60)},
    "disk": {"min_free_mb": (1024, 1, 104857600)},
    "container": {"max_restarts": (0, 0, 100000)},
}
_CHECK_TEXT = {
    "process": {"pattern": True},
    "systemd": {"service": True},
    "http": {"url": True},
    "file": {"path": True, "contains": False},
    "log": {"command": False, "contains": False, "not_contains": False},
    "external": {"host": True},
}
_EXTERNAL_HOST = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}")
_CONTAINER_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")


def validate_check_definition(spec: dict) -> None:
    """Validate saved recipes without reporting results for checks that have not run."""
    kind = spec["type"]
    for field, (default, minimum, maximum) in _CHECK_NUMBERS.get(kind, {}).items():
        value = spec.get(field, default)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"{field} 需要 {minimum}–{maximum} 的整数")
    for field, required in _CHECK_TEXT.get(kind, {}).items():
        value = spec.get(field, "")
        if (not isinstance(value, str) or len(value) > 4096 or "\x00" in value or
                (required and not value.strip())):
            raise ValueError(f"{field} 需要有效的 Guest 检查内容")
    if kind == "http":
        target = spec["url"]
        url = urlsplit(target)
        if (any(character.isspace() for character in target) or url.scheme not in {"http", "https"}
                or not url.hostname or url.username is not None or url.port == 0):
            raise ValueError("url 需要有效的 Guest HTTP(S) 地址")
    elif kind == "external" and not _EXTERNAL_HOST.fullmatch(spec["host"]):
        raise ValueError("host 需要有效的主机地址")
    elif kind == "file" and (not spec["path"].startswith("/") or posixpath.normpath(spec["path"]) != spec["path"]):
        raise ValueError("path 需要规范的 Guest 绝对路径")
    elif kind == "systemd" and not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:@\\-]{0,255}", spec["service"]):
        raise ValueError("service 需要合法的 systemd 单元名称")
    elif kind == "container":
        name = spec.get("name_pattern") or spec.get("container")
        if not isinstance(name, str) or not _CONTAINER_NAME.fullmatch(name):
            raise ValueError("container 需要合法的容器名")


def check_name(spec: dict, index: int) -> str:
    return spec.get("name") or f"{spec.get('type')}-{index}"


def _evaluate_condition(connector: GuestConnector, check: dict) -> dict[str, Any] | None:
    path = check.get("when_path_exists")
    if not path or check.get("required", True):
        return None
    result = connector.exec(f"LC_ALL=C stat -L --format='%F' -- {_q(path)}", timeout=15)
    if result.exit_code == 0:
        return None
    expected = f"Guest 路径存在：{path}"
    if result.stderr.rstrip().endswith(": No such file or directory"):
        return {"status": "SKIP", "expected": expected, "actual": "路径不存在",
                "detail": "Guest 实测前置路径不存在，本轮检查不适用。",
                "condition": {"when_path_exists": path, "state": "ABSENT"}}
    return {"status": "UNKNOWN", "expected": expected, "actual": "无法确认路径状态",
            "detail": (result.stderr.strip() or f"stat 退出码 {result.exit_code}")[:500]}


LIVENESS_CHECK_TYPES = {"process", "systemd", "port", "http", "external", "container"}


def _evaluate_check(connector: GuestConnector, check: dict, index: int) -> dict[str, Any]:
    kind = check.get("type")
    result: dict[str, Any]
    if kind not in CHECK_TYPES:
        result = {"status": "ERROR", "detail": f"未知检查类型 {kind}"}
    else:
        try:
            result = _evaluate_condition(connector, check) or _run_single(connector, check)
        except Exception as exc:
            result = {"status": "UNKNOWN", "detail": str(exc)[:500]}
    result["name"] = check_name(check, index)
    result["type"] = kind
    result["required"] = check.get("required", True)
    return result


def run_checks(connector: GuestConnector, checks: list[dict], *, observe_seconds: int = 5,
               ready_timeout_seconds: int = 0, check_interval_seconds: float = 2,
               checkpoint: Callable[[], None] | None = None,
               on_result: Callable[[str, str], None] | None = None) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for index, check in enumerate(checks):
        if checkpoint:
            checkpoint()
        results.append(_evaluate_check(connector, check, index))
    if ready_timeout_seconds > 0 and checks:
        # 启动耗时不确定：在总时限内按间隔（带退避）重试未通过的存活类检查，
        # 成功后再进入观察窗口复查；超时则保留最后一次真实失败状态。
        started = time.monotonic()
        deadline = started + ready_timeout_seconds
        initial_failed = [index for index, result in enumerate(results)
                          if result["type"] in LIVENESS_CHECK_TYPES and result["status"] == "FAIL"]
        attempts = {index: 1 for index in initial_failed}
        pending = list(initial_failed)
        delay = max(0.05, min(5.0, float(check_interval_seconds)))
        while pending and time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(delay, remaining))
            if checkpoint:
                checkpoint()
            for index in list(pending):
                fresh = _evaluate_check(connector, checks[index], index)
                attempts[index] += 1
                results[index] = fresh
                if fresh["status"] != "FAIL":
                    pending.remove(index)
            delay = min(5.0, delay * 1.5)
        waited = round(time.monotonic() - started, 2)
        for index in initial_failed:
            result = results[index]
            result["readiness"] = {
                "attempts": attempts[index], "waited_seconds": waited if result["status"] == "PASS" else round(min(waited, ready_timeout_seconds), 2),
                "timeout_seconds": ready_timeout_seconds, "ready": result["status"] == "PASS",
            }
    if on_result:
        for result in results:
            on_result(result["name"], result["status"])
    if observe_seconds:
        deadline = time.monotonic() + observe_seconds
        while (remaining := deadline - time.monotonic()) > 0:
            if checkpoint:
                checkpoint()
            time.sleep(min(1, remaining) if checkpoint else remaining)
        # 观察窗口后再验证关键存活（避免“启动后立即退出”被误判为通过）
        for check, result in zip(checks, results):
            if check.get("type") in {"process", "systemd", "port", "container", "http"} and result.get("status") == "PASS":
                if checkpoint:
                    checkpoint()
                try:
                    recheck = _evaluate_condition(connector, check) or _run_single(connector, check)
                except Exception as exc:
                    recheck = {"status": "UNKNOWN", "detail": str(exc)[:500]}
                if recheck.get("status") != "PASS":
                    # A prerequisite that disappeared after a passed check does not qualify for a skip.
                    status = "FAIL" if recheck.get("status") == "SKIP" else recheck["status"]
                    result.update(status=status, actual=recheck.get("actual"),
                                  detail=f"观察窗口后的复查：{recheck.get('detail', '')}"[:500])
                result["observed_seconds"] = observe_seconds
                if on_result:
                    on_result(result["name"] + "（复查）", result["status"])
    return results


def _run_single(connector: GuestConnector, check: dict) -> dict[str, Any]:
    kind = check["type"]
    if kind == "process":
        pattern = str(check.get("pattern", ""))
        res = connector.exec(f"pgrep -af {_q(pattern)} | head -5", timeout=30)
        ok = res.exit_code == 0 and res.stdout.strip()
        return {"status": "PASS" if ok else "FAIL", "actual": res.stdout.strip()[:1000], "expected": f"process {pattern}"}
    if kind == "systemd":
        service = str(check.get("service", ""))
        res = connector.exec(f"systemctl is-active {_q(service)}", timeout=30)
        ok = res.stdout.strip() == "active"
        return {"status": "PASS" if ok else "FAIL", "actual": res.stdout.strip(), "expected": "active"}
    if kind == "port":
        port = int(check.get("port", 0))
        res = connector.exec(f"(ss -lnt 2>/dev/null || netstat -lnt 2>/dev/null) | awk '{{print $4}}' | grep -E ':{port}$' | head -3", timeout=30)
        ok = bool(res.stdout.strip())
        if not ok:
            probe = connector.exec(f"timeout 3 bash -c '</dev/tcp/127.0.0.1/{port}' && echo OPEN || echo CLOSED", timeout=15)
            ok = "OPEN" in probe.stdout
        return {"status": "PASS" if ok else "FAIL", "actual": res.stdout.strip()[:500], "expected": f"listen :{port}"}
    if kind == "http":
        url = str(check.get("url", ""))
        expect = int(check.get("status", 200))
        if not url.startswith(("http://", "https://")):
            return {"status": "ERROR", "detail": "仅支持 HTTP(S) 检查"}
        res = connector.exec(
            f"curl -s -o /dev/null -w '%{{http_code}}' --max-time {int(check.get('timeout_seconds', 10))} {_q(url)}",
            timeout=60,
        )
        code = res.stdout.strip()[-3:]
        ok = res.exit_code == 0 and code.isdigit() and int(code) == expect
        return {"status": "PASS" if ok else "FAIL", "actual": code, "expected": expect}
    if kind == "file":
        path = str(check.get("path", ""))
        res = connector.exec(f"test -e {_q(path)} && echo EXISTS || echo MISSING", timeout=30)
        exists = "EXISTS" in res.stdout
        contains = check.get("contains")
        if exists and contains:
            read = connector.exec(f"sudo grep -c {_q(str(contains))} {_q(path)} 2>/dev/null || echo 0", timeout=30)
            exists = read.stdout.strip().isdigit() and int(read.stdout.strip()) > 0
        return {"status": "PASS" if exists else "FAIL", "actual": res.stdout.strip(), "expected": path}
    if kind == "disk":
        min_mb = int(check.get("min_free_mb", 1024))
        res = connector.exec("df -Pm / | awk 'NR==2{print $4}'", timeout=30)
        free = int(res.stdout.strip() or 0)
        return {"status": "PASS" if free >= min_mb else "FAIL", "actual": free, "expected": f">={min_mb}MiB"}
    if kind == "log":
        command = str(check.get("command", "sudo docker ps --format '{{.Names}}'"))
        pattern = check.get("contains")
        forbidden = check.get("not_contains")
        res = connector.exec(command, timeout=120)
        text = res.stdout + res.stderr
        ok = res.exit_code == 0
        if pattern:
            ok = ok and str(pattern) in text
        if forbidden:
            ok = ok and str(forbidden) not in text
        return {"status": "PASS" if ok else "FAIL", "actual": text[-1000:], "expected": f"log contains={pattern} not={forbidden}"}
    if kind == "container":
        # 容器状态与重启次数：仅允许 [A-Za-z0-9_.-] 的容器名，避免命令注入
        name = str(check.get("name_pattern") or check.get("container") or "")
        if not name or not all(ch.isalnum() or ch in "_.-" for ch in name):
            return {"status": "FAIL", "actual": name, "expected": "合法容器名 [A-Za-z0-9_.-]"}
        max_restarts = int(check.get("max_restarts", 0))
        fmt = "{{.State.Status}}|{{.RestartCount}}|{{.State.StartedAt}}"
        res = connector.exec(f"sudo docker inspect -f '{fmt}' {_q(name)} 2>/dev/null", timeout=30)
        raw = res.stdout.strip()
        if res.exit_code != 0 or not raw or "|" not in raw:
            return {"status": "FAIL", "actual": raw[-300:], "expected": f"container {name} 存在且可 inspect"}
        status, restarts, started_at = (raw.split("|") + ["", "", ""])[:3]
        try:
            count = int(restarts)
        except ValueError:
            return {"status": "FAIL", "actual": raw[:300], "expected": "RestartCount 为整数"}
        ok = status == "running" and count <= max_restarts
        return {
            "status": "PASS" if ok else "FAIL",
            "actual": {"status": status, "restarts": count, "started_at": started_at},
            "expected": f"running 且重启次数<={max_restarts}",
        }
    if kind == "external":
        host = str(check.get("host", ""))
        port = int(check.get("port", 0))
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", host) or not 1 <= port <= 65535:
            return {"status": "ERROR", "detail": "无效外部检查目标"}
        res = connector.exec(f"timeout 5 bash -c '</dev/tcp/{host}/{port}' && echo OPEN || echo CLOSED", timeout=15)
        ok = "OPEN" in res.stdout
        return {"status": "PASS" if ok else "FAIL", "actual": res.stdout.strip(), "expected": f"{host}:{port} reachable"}
    return {"status": "SKIP", "detail": "unsupported"}


KEY_DRIFT_FACTS = [
    "os.kernel_release",
    "lib.glibc",
    "lib.libstdcpp",
    "container.docker.version",
    "container.docker.storage_driver",
    "os.cgroup_mode",
    "security.selinux",
    "param.timezone",
]


def collect_key_facts(connector: GuestConnector, collector_path: str = "/tmp/vvp-collector-drift") -> dict[str, Any]:
    result = connector.exec(f"{collector_path} --offline --output /tmp/drift-report.json --alias drift-probe", timeout=180)
    if result.exit_code != 0:
        return {"error": result.stderr[-500:] or f"exit {result.exit_code}"}
    import json

    report = json.loads(connector.download_bytes("/tmp/drift-report.json").decode("utf-8"))
    return {fact["fact_key"]: fact for fact in report.get("facts", [])
            if fact.get("scope", "host") == "host" and not fact.get("subject_id")}


def compare_drift(before: dict[str, Any], after: dict[str, Any], expected_changes: list[str]) -> dict[str, Any]:
    if not before or not after or "error" in before or "error" in after:
        return {"status": "UNKNOWN", "changes": [], "unexpected": [], "reason": "部署前后至少一次采集失败"}
    changes: list[dict[str, Any]] = []
    unexpected: list[dict[str, Any]] = []
    for key in KEY_DRIFT_FACTS:
        b = before.get(key)
        a = after.get(key)
        if b is None and a is None:
            continue
        bv = (b or {}).get("value")
        av = (a or {}).get("value")
        if bv == av and (b or {}).get("status") == (a or {}).get("status"):
            continue
        entry = {"fact_key": key, "before": bv, "after": av, "expected": key in expected_changes}
        changes.append(entry)
        if key not in expected_changes:
            unexpected.append(entry)
    return {
        "changes": changes,
        "unexpected": unexpected,
        "expected_changes": expected_changes,
        "status": "DRIFT_DETECTED" if unexpected else "STABLE",
    }


def _q(value: str) -> str:
    return "'" + value.replace("'", "'\"'\"'") + "'"
