"""复现门禁（P4-07）判定规则单元测试。

门禁必须区分“实测确认不存在/不适用”（NOT_PRESENT / NOT_APPLICABLE）与“未采集成功”：
前者是确定结论，参与比较；后者只能得到 UNVERIFIED，不能被当作相同。
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from app.db import SessionLocal
from app.models import EnvironmentSnapshot
from app.sandbox.service import evaluate_reproduction

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "fixtures" / "environment" / "customer-a-ubuntu2204.json"

RULES = [
    {
        "id": "R-GLIBC",
        "title": "glibc 最低版本",
        "fact_key": "lib.glibc",
        "operator": "version_gte",
        "expected": "2.31",
        "scheme": "deb",
        "severity": "blocker",
        "fidelity": "EXACT",
    }
]


def _report(report_id: str, overrides: dict[str, dict] | None = None) -> bytes:
    report = json.loads(FIXTURE.read_text(encoding="utf-8"))
    report["report_id"] = report_id
    for fact in report["facts"]:
        patch = (overrides or {}).get(fact["fact_key"])
        if patch:
            fact.update(patch)
    return json.dumps(report, ensure_ascii=False).encode("utf-8")


def _import(client, auth, project_id, content: bytes, alias: str) -> int:
    resp = client.post(
        f"/api/v1/projects/{project_id}/environment-reports/import",
        files={"file": (alias + ".json", content, "application/json")},
        data={"host_alias": alias},
        headers=auth,
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["id"]


def _evaluate(guest_snapshot_id: int, target_snapshot_id: int) -> dict:
    with SessionLocal() as session:
        guest = session.get(EnvironmentSnapshot, guest_snapshot_id)
        assert guest is not None
        return evaluate_reproduction(
            session,
            sandbox=None,  # type: ignore[arg-type] 门禁判定不依赖 VM 实例字段
            guest_snapshot=guest,
            target_snapshot_id=target_snapshot_id,
        )


def test_gate_verified_when_key_facts_match(client, auth, project_id):
    target = _import(client, auth, project_id, _report("gate-target-same"), "gate-same-target")
    guest = _import(client, auth, project_id, _report("gate-guest-same"), "gate-same-guest")
    result = _evaluate(guest, target)
    assert result["status"] == "VERIFIED", result
    assert result["differences"] == []


def test_gate_degraded_on_kernel_and_measured_absent(client, auth, project_id):
    target = _import(client, auth, project_id, _report("gate-target-deg"), "gate-deg-target")
    guest = _import(
        client,
        auth,
        project_id,
        _report(
            "gate-guest-deg",
            {
                "os.kernel_release": {"value": "5.15.0-208-generic"},
                "container.docker.version": {"value": None, "status": "NOT_PRESENT"},
            },
        ),
        "gate-deg-guest",
    )
    result = _evaluate(guest, target)
    assert result["status"] == "DEGRADED", result
    assert set(result["degraded_facts"]) == {"os.kernel_release", "container.docker.version"}
    docker = next(d for d in result["differences"] if d["fact_key"] == "container.docker.version")
    assert docker["guest_status"] == "NOT_PRESENT"
    assert docker["status"] == "DIFFERENT"
    assert "不存在" in docker["reason"]


def test_gate_blocked_on_critical_os_and_arch(client, auth, project_id):
    guest = _import(client, auth, project_id, _report("gate-guest-blk"), "gate-blk-guest")

    os_target = _import(
        client, auth, project_id, _report("gate-target-centos", {"os.id": {"value": "centos"}}), "gate-centos-target"
    )
    result = _evaluate(guest, os_target)
    assert result["status"] == "BLOCKED", result
    assert result["blocked_facts"] == ["os.id"]
    entry = next(d for d in result["differences"] if d["fact_key"] == "os.id")
    assert entry["fidelity"] == "EXACT"
    assert entry["target"] == "centos"

    arm_target = _import(
        client, auth, project_id, _report("gate-target-arm", {"cpu.arch": {"value": "aarch64"}}), "gate-arm-target"
    )
    result = _evaluate(guest, arm_target)
    assert result["status"] == "BLOCKED", result
    assert "cpu.arch" in result["blocked_facts"]


def test_gate_unverified_when_fact_not_collected(client, auth, project_id):
    target = _import(client, auth, project_id, _report("gate-target-unv"), "gate-unv-target")
    guest = _import(
        client,
        auth,
        project_id,
        _report("gate-guest-unv", {"container.docker.version": {"value": None, "status": "NOT_COLLECTED"}}),
        "gate-unv-guest",
    )
    result = _evaluate(guest, target)
    assert result["status"] == "UNVERIFIED", result
    assert result["unverified_facts"] == ["container.docker.version"]
    entry = next(d for d in result["differences"] if d["fact_key"] == "container.docker.version")
    assert entry["status"] == "UNVERIFIED"


def test_cpu_flag_aliases_use_host_names():
    """真实 /proc/cpuinfo 用 pni 表示 SSE3，检测基线前必须归一，否则 v3 机器被误判。"""
    from app.compatibility.cpu import detect_baseline

    host_flags = [
        "sse2", "pni", "ssse3", "sse4_1", "sse4_2", "popcnt", "cx16", "lahf_lm",
        "avx", "avx2", "bmi1", "bmi2", "f16c", "fma", "movbe", "xsave", "abm",
    ]
    assert detect_baseline("x86_64", host_flags) == "x86-64-v3"
    assert detect_baseline("x86_64", host_flags[:-1]) == "x86-64-v2"
    assert detect_baseline("x86_64", [flag for flag in host_flags if flag != "lahf_lm"]) == "x86-64-v1"
    assert detect_baseline("x86_64", ["sse2", "pni"]) == "x86-64-v1"


def test_gate_degrades_when_plan_cpu_baseline_not_exact(client, auth, project_id):
    """计划已声明 CPU 基线无法精确复现时，门禁不得给 VERIFIED。"""
    target = _import(client, auth, project_id, _report("gate-target-cpu"), "gate-cpu-target")
    guest = _import(client, auth, project_id, _report("gate-guest-cpu"), "gate-cpu-guest")
    with SessionLocal() as session:
        guest_obj = session.get(EnvironmentSnapshot, guest)
        assert guest_obj is not None
        result = evaluate_reproduction(
            session,
            sandbox=None,
            guest_snapshot=guest_obj,
            target_snapshot_id=target,
            plan_payload={"cpu": {"baseline_exact": False, "baseline_required": "x86-64-v4", "baseline_selected": "x86-64-v3"}},
        )
    assert result["status"] == "DEGRADED", result
    assert "cpu.baseline" in result["degraded_facts"]


def _setup_run(client, auth, project_id, snapshot_id: int) -> dict:
    stamp = time.time_ns()
    product = client.post(
        f"/api/v1/projects/{project_id}/products", json={"name": f"门禁产品-{stamp}"}, headers=auth
    ).json()
    version = client.post(
        f"/api/v1/projects/{project_id}/products/{product['id']}/versions", json={"version": "1.0.0"}, headers=auth
    ).json()
    contract = client.post(
        f"/api/v1/projects/{project_id}/product-versions/{version['id']}/contracts",
        json={"rules": RULES},
        headers=auth,
    ).json()
    published = client.post(f"/api/v1/projects/{project_id}/contracts/{contract['id']}/publish", headers=auth)
    assert published.status_code == 200, published.text

    content = (ROOT / "scripts" / "p0" / "preflight_linux.sh").read_bytes()
    upload = client.post(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions",
        json={"filename": "preflight_linux.sh", "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()},
        headers=auth,
    ).json()
    client.put(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{upload['id']}/chunks/0",
        content=content,
        headers={**auth, "Content-Type": "application/octet-stream"},
    )
    artifact = client.post(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{upload['id']}/complete",
        json={"kind": "script", "product_version_id": version["id"], "deployment_mode": "native"},
        headers=auth,
    )
    assert artifact.status_code == 201, artifact.text

    run = client.post(
        f"/api/v1/projects/{project_id}/compatibility-runs",
        json={
            "snapshot_id": snapshot_id,
            "contract_version_id": contract["id"],
            "product_version_id": version["id"],
            "artifact_id": artifact.json()["id"],
        },
        headers=auth,
    )
    assert run.status_code == 201, run.text
    return run.json()


def test_plan_blocks_when_image_os_mismatch(client, auth, project_id):
    """目标为 CentOS 但只登记了 Ubuntu 镜像时，计划必须阻断，且确认需显式说明。"""
    target = _import(
        client,
        auth,
        project_id,
        _report("gate-target-centos-plan", {"os.id": {"value": "centos"}, "os.name": {"value": "CentOS"}}),
        "gate-centos-plan",
    )
    with SessionLocal() as session:
        from app.models import OSImage

        if session.query(OSImage).filter_by(name="gate-ubuntu-2204").first() is None:
            session.add(
                OSImage(
                    project_id=project_id,
                    name="gate-ubuntu-2204",
                    arch="x86_64",
                    os_version="22.04",
                    path="/var/lib/libvirt/images/ubuntu-gate.img",
                    verified=True,
                )
            )
            session.commit()
    run = _setup_run(client, auth, project_id, target)
    plan_resp = client.post(
        f"/api/v1/projects/{project_id}/reproduction-plans", json={"run_id": run["id"]}, headers=auth
    )
    assert plan_resp.status_code == 201, plan_resp.text
    plan = plan_resp.json()
    assert "OS_IMAGE_OS_MISMATCH" in plan["plan"]["blocking_reasons"], plan["plan"]["blocking_reasons"]
    assert plan["plan"]["image"]["os_match"] is False
    assert plan["state"] == "DRAFT_MANUAL_REVIEW"

    blocked = client.post(
        f"/api/v1/projects/{project_id}/reproduction-plans/{plan['id']}/confirm", json={"note": ""}, headers=auth
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["error_code"] == "PLAN_BLOCKING_REQUIRES_ACK"

    confirmed = client.post(
        f"/api/v1/projects/{project_id}/reproduction-plans/{plan['id']}/confirm",
        json={"note": "诊断用：确认差异后可创建沙箱，门禁仍将阻断合格结论"},
        headers=auth,
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["state"] == "CONFIRMED"
