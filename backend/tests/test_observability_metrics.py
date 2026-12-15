"""P7-04 磁盘告警指标测试：低水位必须显式暴露，未知状态不得当作健康。"""
from __future__ import annotations

from app.config import get_settings


def _metric(text: str, name: str) -> float | None:
    for line in text.splitlines():
        if line.startswith(name + " "):
            return float(line.split(" ", 1)[1])
    return None


def test_storage_alert_metric_and_low_space_flag(client):
    settings = get_settings()
    original = settings.disk_alert_free_bytes
    try:
        text = client.get("/metrics").text
        assert _metric(text, "vvp_storage_alert_threshold_bytes") == float(original)
        assert _metric(text, "vvp_storage_low_space") == 0.0
        assert _metric(text, "vvp_storage_free_ratio") is not None
        assert _metric(text, "vvp_storage_free_ratio") >= 0

        # 阈值调到远大于剩余空间，必须立即告警（未知/低水位都不能当作健康）
        settings.disk_alert_free_bytes = 10**18
        alerted = client.get("/metrics").text
        assert _metric(alerted, "vvp_storage_low_space") == 1.0
    finally:
        settings.disk_alert_free_bytes = original
