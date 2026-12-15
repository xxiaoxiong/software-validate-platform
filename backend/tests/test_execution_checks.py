"""P5-05 容器状态/重启次数检查器测试。"""
from __future__ import annotations

from types import SimpleNamespace

from app.execution.checks import _run_single


class FakeConnector:
    def __init__(self, stdout: str = "", exit_code: int = 0) -> None:
        self.stdout = stdout
        self.exit_code = exit_code
        self.commands: list[str] = []

    def exec(self, command: str, timeout: int = 30) -> SimpleNamespace:  # noqa: ARG002
        self.commands.append(command)
        return SimpleNamespace(exit_code=self.exit_code, stdout=self.stdout, stderr="")


def test_container_running_without_restart_passes():
    connector = FakeConnector("running|0|2026-12-15T10:00:00Z")
    result = _run_single(connector, {"type": "container", "container": "vvp_demo-1"})
    assert result["status"] == "PASS"
    assert result["actual"]["restarts"] == 0
    assert "docker inspect" in connector.commands[0]


def test_container_restart_count_exceeded_fails():
    connector = FakeConnector("running|2|2026-12-15T10:00:00Z")
    result = _run_single(connector, {"type": "container", "container": "vvp-demo", "max_restarts": 1})
    assert result["status"] == "FAIL"


def test_container_missing_fails():
    connector = FakeConnector("", exit_code=1)
    result = _run_single(connector, {"type": "container", "container": "missing"})
    assert result["status"] == "FAIL"


def test_container_name_injection_rejected():
    connector = FakeConnector("running|0|x")
    result = _run_single(connector, {"type": "container", "container": "vvp; rm -rf /"})
    assert result["status"] == "FAIL"
    assert connector.commands == []
