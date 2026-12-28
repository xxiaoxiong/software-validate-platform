from __future__ import annotations

import copy
import datetime as dt
import types
import uuid

from sqlalchemy import select

from app.db import SessionLocal
from app.execution.runner import _record_logs, rerun_checks
from app.models import (
    AcceptanceSignoff,
    Artifact,
    CheckRun,
    CheckItem,
    CompatibilityRun,
    Customer,
    DeploymentContractVersion,
    DeploymentRun,
    DeploymentStep,
    EnvironmentProfile,
    EnvironmentSnapshot,
    Job,
    LogFile,
    Report,
    ReproductionPlan,
    Sandbox,
    StageOperation,
    User,
    ValidationAttempt,
    ValidationTask,
    utcnow,
)
from app.execution.recheck import compute_evidence_fingerprint, enqueue_checks_recheck
from app.reports.render import build_content
from app.storage.local import storage
from tests.upload_finalize_helper import run_job_inline


class _FakePortConnector:
    def __init__(self, listening: bool = True):
        self.listening = listening

    def wait_ready(self, timeout=60):
        return None

    def exec(self, command, timeout=30, **kwargs):
        if "ss -lnt" in command or "netstat" in command:
            out = "0.0.0.0:8080\n" if self.listening else ""
            return types.SimpleNamespace(exit_code=0 if self.listening else 1, stdout=out, stderr="")
        if "</dev/tcp/" in command:
            return types.SimpleNamespace(exit_code=0, stdout="OPEN\n" if self.listening else "CLOSED\n", stderr="")
        return types.SimpleNamespace(exit_code=0, stdout="", stderr="")

    def close(self):
        return None


def _seed_rich_run(client, auth, project_id: int) -> dict:
    suffix = uuid.uuid4().hex[:10]
    base = f"/api/v1/projects/{project_id}"
    product = client.post(f"{base}/products", json={"name": f"SignProd-{suffix}"}, headers=auth).json()
    version = client.post(f"{base}/products/{product['id']}/versions", json={"version": "1.0.0"}, headers=auth).json()
    checklist = client.post(
        f"{base}/product-versions/{version['id']}/acceptance-checklists",
        json={"items": [{"id": "biz", "title": "业务验收", "procedure": "执行业务操作并核对", "expected": "业务结果符合预期"}]},
        headers=auth,
    ).json()
    recipe = client.post(
        f"{base}/product-versions/{version['id']}/recipes",
        headers=auth,
        json={
            "name": f"sign-recipe-{suffix}", "mode": "native",
            "spec": {
                "steps": [{"name": "noop", "command": "true"}],
                "checks": [{"name": "web-port", "type": "port", "port": 8080}],
                "observe_seconds": 0, "ready_timeout_seconds": 0, "settle_seconds": 0, "offline_only": False,
            },
        },
    )
    assert recipe.status_code == 201, recipe.text
    recipe_id = recipe.json()["id"]

    with SessionLocal() as session:
        admin = session.scalar(select(User).where(User.username == "admin"))
        customer = Customer(project_id=project_id, name=f"scust-{suffix}")
        session.add(customer)
        session.flush()
        profile = EnvironmentProfile(project_id=project_id, customer_id=customer.id, host_alias=f"shost-{suffix}")
        session.add(profile)
        session.flush()
        customer_snap = EnvironmentSnapshot(
            project_id=project_id, profile_id=profile.id, report_id=f"snap-{suffix}", collected_at=utcnow(),
            source="collector", origin="customer", anonymous_host_alias="cust", raw_sha256="1" * 64,
        )
        session.add(customer_snap)
        session.flush()
        artifact = Artifact(
            project_id=project_id, product_version_id=version["id"], name=f"sign-app-{suffix}.bin", kind="binary",
            arch="x86_64", size_bytes=64, sha256="2" * 64, storage_path=f"test/sign-{suffix}.bin",
            state="READY", analysis={"status": "OK"},
        )
        session.add(artifact)
        contract = DeploymentContractVersion(
            project_id=project_id, product_version_id=version["id"], version=1, state="published",
            rules=[{"id": "r1", "fact_key": "os.id", "operator": "eq", "expected": "ubuntu"}],
            content_sha256="3" * 64, created_by=admin.id,
        )
        session.add(contract)
        session.flush()
        compat = CompatibilityRun(
            project_id=project_id, snapshot_id=customer_snap.id, contract_version_id=contract.id,
            product_version_id=version["id"], artifact_id=artifact.id, state="SUCCEEDED",
            summary={"conclusion": "PASS", "counts": {}}, created_by=admin.id,
        )
        session.add(compat)
        session.flush()
        plan = ReproductionPlan(
            project_id=project_id, run_id=compat.id, snapshot_id=customer_snap.id, product_version_id=version["id"],
            route="L2", state="CONFIRMED", plan={"blocking_reasons": []}, items=[], created_by=admin.id,
        )
        session.add(plan)
        session.flush()
        sandbox = Sandbox(
            project_id=project_id, name=f"ssbx-{suffix}", state="RUNNING", backend="kvm",
            repro_status="VERIFIED", plan_id=plan.id, created_by=admin.id,
        )
        session.add(sandbox)
        session.flush()
        guest_snap = EnvironmentSnapshot(
            project_id=project_id, profile_id=profile.id, report_id=f"gsnap-{suffix}", collected_at=utcnow(),
            source="collector", origin="guest", sandbox_id=sandbox.id, anonymous_host_alias="guest",
            raw_sha256="4" * 64,
        )
        session.add(guest_snap)
        session.flush()
        run = DeploymentRun(
            project_id=project_id, sandbox_id=sandbox.id, product_version_id=version["id"], artifact_id=artifact.id,
            recipe_id=recipe_id, contract_version_id=contract.id, plan_id=plan.id, snapshot_id=customer_snap.id,
            checklist_id=checklist["id"], mode="native", state="SUCCEEDED", artifact_sha256=artifact.sha256,
            result={
                "diagnostic_mode": False, "guest_snapshot_id": guest_snap.id, "repro_status": "VERIFIED",
                "guest_conclusion": "PASS", "image_verification": {"method": "agent_boot"},
                "checks_summary": {"passed": 1, "failed": 0, "skipped": 0, "unknown": 0, "total": 1},
            },
            drift={"status": "STABLE", "changes": [], "unexpected": []}, created_by=admin.id,
        )
        session.add(run)
        session.flush()
        task = ValidationTask(
            project_id=project_id, created_by=admin.id, title=f"sign-task-{suffix}",
            request_key=f"t-{suffix}", mode="standard", draft={},
        )
        session.add(task)
        session.flush()
        attempt = ValidationAttempt(
            task_id=task.id, revision=1, request_key=f"at-{suffix}", binding={}, deployment_run_id=run.id,
            state_revision=4, aggregate_state="SUCCEEDED",
        )
        session.add(attempt)
        session.flush()
        stage = StageOperation(
            project_id=project_id, attempt_id=attempt.id, stage="checks", state="SUCCEEDED",
            progress=100, counters={}, error={}, revision=2,
        )
        session.add(stage)
        cr1 = CheckRun(
            project_id=project_id, deployment_run_id=run.id, kind="auto", generation=1, state="SUCCEEDED",
            summary={"passed": 1, "failed": 0, "skipped": 0, "unknown": 0, "total": 1},
            started_at=utcnow(), finished_at=utcnow(),
            items=[CheckItem(name="web-port", status="PASS", expected="listen :8080", actual="0.0.0.0:8080")],
        )
        session.add(cr1)
        log_rel = f"logs/p{project_id}/deployment/sign-{suffix}.log"
        storage.write_text(log_rel, "pre-sign deployment evidence log\n")
        pre_log = LogFile(
            project_id=project_id, deployment_run_id=run.id, sandbox_id=sandbox.id, name="pre-sign-log",
            path=log_rel, kind="deployment", source="guest", size_bytes=34, protected=False, state="AVAILABLE",
        )
        session.add(pre_log)
        session.commit()
        return {
            "run_id": run.id, "task_id": task.id, "attempt_id": attempt.id, "stage_id": stage.id,
            "sandbox_id": sandbox.id, "artifact_id": artifact.id, "cr1_id": cr1.id, "pre_log_id": pre_log.id,
            "checklist_id": checklist["id"],
        }


def test_signoff_recheck_generation_sync_and_immutable_reports(client, auth, project_id, monkeypatch):
    ids = _seed_rich_run(client, auth, project_id)
    base = f"/api/v1/projects/{project_id}/deployment-runs/{ids['run_id']}"

    with SessionLocal() as session:
        run = session.get(DeploymentRun, ids["run_id"])
        assert run.check_generation == 1 and run.signoff_state == "UNSIGNED"
        unsigned_content = build_content(session, run)
        assert unsigned_content["verdict"] != "PASS_IN_SCOPE"
        assert unsigned_content["signoff"]["valid"] is False

    # 仅人工记录 PASS 但未签 → 报告仍不能 PASS_IN_SCOPE
    manual = client.post(base + "/acceptance", json={"items": [{"item": "biz", "status": "PASS"}]}, headers=auth)
    assert manual.status_code == 201 and manual.json()["signed_at"] is None
    with SessionLocal() as session:
        content_manual_only = build_content(session, session.get(DeploymentRun, ids["run_id"]))
        assert content_manual_only["verdict"] != "PASS_IN_SCOPE"
        assert content_manual_only["verdict"] == "INCOMPLETE"

    # 代次 1 签验成功并落不可变 AcceptanceSignoff
    signed1 = client.post(base + "/acceptance", json={"items": [], "sign": True}, headers=auth)
    assert signed1.status_code == 201, signed1.text
    assert signed1.json()["generation"] == 1 and signed1.json()["signoff_state"] == "SIGNED"

    run_detail = client.get(base, headers=auth).json()
    for key in ("check_generation", "signed_check_generation", "signoff_state", "entry_config_revision", "evidence_fingerprint"):
        assert key in run_detail
    assert run_detail["check_generation"] == 1 and run_detail["signed_check_generation"] == 1
    assert run_detail["signoff_state"] == "SIGNED" and len(run_detail["evidence_fingerprint"]) == 64

    signed_again = client.post(base + "/acceptance", json={"items": [], "sign": True}, headers=auth)
    assert signed_again.status_code == 409 and signed_again.json()["error_code"] == "ACCEPTANCE_SIGNED"

    # 签验保护日志 + _record_logs 幂等字段完整
    log_rel = f"logs/p{project_id}/deployment/run-{ids['run_id']}-step1.log"
    _, log_sha = storage.write_text(log_rel, "$ true\n--- stdout ---\nok\n--- stderr ---\n\nexit=0\n")
    with SessionLocal() as session:
        pre_log = session.get(LogFile, ids["pre_log_id"])
        assert pre_log.protected is True
        run = session.get(DeploymentRun, ids["run_id"])
        artifact = session.get(Artifact, ids["artifact_id"])
        session.add(DeploymentStep(
            run_id=run.id, seq=99, name="evidence-step", kind="shell", status="SUCCEEDED", command="true",
            exit_code=0, log_path=log_rel, detail={"log_sha256": log_sha}, started_at=utcnow(), finished_at=utcnow(),
        ))
        session.flush()
        _record_logs(session, run, artifact)
        _record_logs(session, run, artifact)
        session.commit()
        rows = session.scalars(select(LogFile).where(LogFile.path == log_rel)).all()
        assert len(rows) == 1
        lr = rows[0]
        assert lr.deployment_run_id == ids["run_id"] and lr.sandbox_id == ids["sandbox_id"]
        assert lr.task_id == ids["task_id"] and lr.attempt_id == ids["attempt_id"]
        assert lr.kind == "deployment" and lr.source == "guest" and lr.retention_class == "evidence"
        assert lr.state == "AVAILABLE" and lr.protected is True

    r1_resp = client.post(base + "/reports", headers=auth)
    assert r1_resp.status_code == 201, r1_resp.text
    r1_id = r1_resp.json()["report_id"]
    assert r1_resp.json()["version"] == 1 and r1_resp.json()["verdict"] == "PASS_IN_SCOPE"
    with SessionLocal() as session:
        r1 = session.get(Report, r1_id)
        r1_content_snapshot = copy.deepcopy(r1.content)
        r1_sha_snapshot = r1.sha256
        r1_html_bytes = storage.object_path(r1.path).read_bytes()
        assert r1.content["check_generation"] == 1 and r1.content["signoff"]["valid"] is True
        assert r1.content["evidence_fingerprint"] == run_detail["evidence_fingerprint"]

    # 请求复检 → 代次 2、NEEDS_REVIEW、旧签验失效留痕
    trig = client.post(base + "/checks?request_key=req-key-0001", headers=auth)
    assert trig.status_code == 202, trig.text
    tdata = trig.json()
    assert tdata["generation"] == 2 and tdata["duplicate"] is False and tdata["job_id"]
    check_job_id = tdata["job_id"]

    dup_trig = client.post(base + "/checks", headers=auth)
    assert dup_trig.status_code == 202
    assert dup_trig.json()["duplicate"] is True and dup_trig.json()["job_id"] == check_job_id

    with SessionLocal() as session:
        run = session.get(DeploymentRun, ids["run_id"])
        assert run.check_generation == 2 and run.signoff_state == "NEEDS_REVIEW"
        assert run.acceptance_signed_at is None and run.signed_check_generation == 1
        s1_row = session.scalar(select(AcceptanceSignoff).where(
            AcceptanceSignoff.deployment_run_id == run.id, AcceptanceSignoff.generation == 1
        ))
        assert s1_row is not None and s1_row.invalidated_at is not None
        assert s1_row.invalidation_reason == "check_rerun_requested"
        assert s1_row.binding_fingerprint == r1_content_snapshot["evidence_fingerprint"]
        s1_after_invalidation = {c.name: getattr(s1_row, c.name) for c in s1_row.__table__.columns}
        stage_before = session.get(StageOperation, ids["stage_id"])
        attempt_before = session.get(ValidationAttempt, ids["attempt_id"])
        stage_rev_before = stage_before.revision
        attempt_rev_before = attempt_before.state_revision

    early_sign = client.post(base + "/acceptance", json={"items": [], "sign": True}, headers=auth)
    assert early_sign.status_code == 409 and early_sign.json()["error_code"] in {"GENERATION_MISMATCH", "SIGNOFF_NEEDS_REVIEW"}
    with SessionLocal() as session:
        pending_report = build_content(session, session.get(DeploymentRun, ids["run_id"]))
        assert pending_report["verdict"] != "PASS_IN_SCOPE" and pending_report["signoff"]["valid"] is False

    # 真实跑 worker.process_job → rerun_checks 同步 StageOperation 与 CheckRun
    monkeypatch.setattr("app.execution.runner._ssh_connector", lambda session, sandbox: _FakePortConnector(True))
    run_job_inline(check_job_id)
    with SessionLocal() as session:
        job = session.get(Job, check_job_id)
        assert job.status == "SUCCEEDED", job.error
        run = session.get(DeploymentRun, ids["run_id"])
        assert run.state == "SUCCEEDED" and run.check_generation == 2
        assert run.result["checks_summary"]["failed"] == 0 and run.result["check_generation"] == 2
        assert run.evidence_fingerprint and run.evidence_fingerprint != r1_content_snapshot["evidence_fingerprint"]
        cr2 = session.scalar(select(CheckRun).where(
            CheckRun.deployment_run_id == run.id, CheckRun.generation == 2
        ))
        assert cr2 is not None and cr2.state == "SUCCEEDED"
        assert set(cr2.summary) == {"passed", "failed", "skipped", "unknown", "total"}
        stage = session.get(StageOperation, ids["stage_id"])
        assert stage.state == "SUCCEEDED" and stage.progress == 100 and stage.error == {}
        assert stage.counters["check_run_id"] == cr2.id and stage.counters["generation"] == 2
        assert stage.counters["recheck"] is True and stage.revision > stage_rev_before
        attempt = session.get(ValidationAttempt, ids["attempt_id"])
        assert attempt.state_revision > attempt_rev_before
        after_recheck = build_content(session, run)
        assert after_recheck["conclusions"][3]["result"] == "PASS"  # 自动检查读取当前代次结果
        assert after_recheck["verdict"] != "PASS_IN_SCOPE" and after_recheck["signoff"]["valid"] is False

    # 重新签验产生代次 2 新行，不改代次 1 行
    signed2 = client.post(base + "/acceptance", json={"items": [], "sign": True}, headers=auth)
    assert signed2.status_code == 201, signed2.text
    assert signed2.json()["generation"] == 2 and signed2.json()["signoff_state"] == "SIGNED"
    with SessionLocal() as session:
        signoffs = session.scalars(select(AcceptanceSignoff).where(
            AcceptanceSignoff.deployment_run_id == ids["run_id"]
        )).all()
        assert len(signoffs) == 2
        for row in signoffs:
            if row.generation == 1:
                assert {c.name: getattr(row, c.name) for c in row.__table__.columns} == s1_after_invalidation
            elif row.generation == 2:
                assert row.invalidated_at is None and row.generation == 2
                assert row.check_run_id is not None and row.binding_fingerprint

    r2_resp = client.post(base + "/reports", headers=auth)
    assert r2_resp.status_code == 201
    assert r2_resp.json()["version"] == 2 and r2_resp.json()["verdict"] == "PASS_IN_SCOPE"
    with SessionLocal() as session:
        r2 = session.get(Report, r2_resp.json()["report_id"])
        assert r2.content["check_generation"] == 2 and r2.content["signoff"]["valid"] is True
        assert r2.content["signoff"]["signed_generation"] == 2
        r1_fresh = session.get(Report, r1_id, populate_existing=True)
        assert r1_fresh.content == r1_content_snapshot and r1_fresh.sha256 == r1_sha_snapshot
        assert storage.object_path(r1_fresh.path).read_bytes() == r1_html_bytes


def test_failed_recheck_needs_review_and_blocks_sign(client, auth, project_id, monkeypatch):
    ids = _seed_rich_run(client, auth, project_id)
    base = f"/api/v1/projects/{project_id}/deployment-runs/{ids['run_id']}"
    client.post(base + "/acceptance", json={"items": [{"item": "biz", "status": "PASS"}], "sign": True}, headers=auth)
    trig = client.post(base + "/checks", headers=auth).json()
    monkeypatch.setattr("app.execution.runner._ssh_connector", lambda session, sandbox: _FakePortConnector(False))
    run_job_inline(trig["job_id"])

    with SessionLocal() as session:
        run = session.get(DeploymentRun, ids["run_id"])
        assert run.state == "CHECKS_FAILED" and run.check_generation == 2
        assert run.signoff_state == "NEEDS_REVIEW" and run.acceptance_signed_at is None
        cr2 = session.scalar(select(CheckRun).where(CheckRun.deployment_run_id == run.id, CheckRun.generation == 2))
        assert cr2.state == "FAILED"
        stage = session.get(StageOperation, ids["stage_id"])
        assert stage.state == "FAILED" and stage.error["error_code"] == "CHECKS_FAILED"
        content = build_content(session, run)
        assert content["verdict"] == "FAILED" and content["verdict"] != "PASS_IN_SCOPE"
    failed_sign = client.post(base + "/acceptance", json={"items": [], "sign": True}, headers=auth)
    assert failed_sign.status_code == 409


def test_superseded_check_run_does_not_overwrite_newer_generation(client, auth, project_id, monkeypatch):
    ids = _seed_rich_run(client, auth, project_id)
    with SessionLocal() as session:
        run = session.get(DeploymentRun, ids["run_id"])
        run.check_generation = 3
        run.result = {**(run.result or {}), "checks_summary": {"sentinel": True, "failed": 0}, "check_generation": 3}
        job = Job(
            project_id=project_id, type="deployment.checks", status="RUNNING",
            payload={"deployment_run_id": run.id, "generation": 2}, fencing_token=7, attempts=1,
            lease_expires_at=utcnow() + dt.timedelta(minutes=10),
        )
        session.add(job)
        session.commit()
        job_id = job.id

    monkeypatch.setattr("app.execution.runner._ssh_connector", lambda session, sandbox: _FakePortConnector(True))
    with SessionLocal() as session:
        job = session.get(Job, job_id)
        res = rerun_checks(ids["run_id"], job)
    assert res.get("superseded") is True and res["generation"] == 2
    with SessionLocal() as session:
        run = session.get(DeploymentRun, ids["run_id"])
        assert run.check_generation == 3
        assert run.result["checks_summary"] == {"sentinel": True, "failed": 0}
        assert res["check_run_id"] in run.result["superseded_check_runs"]
        cr = session.get(CheckRun, res["check_run_id"])
        assert cr.generation == 2


def test_enqueue_checks_recheck_does_not_commit_and_rolls_back_cleanly(client, auth, project_id):
    ids = _seed_rich_run(client, auth, project_id)
    with SessionLocal() as session:
        run = session.get(DeploymentRun, ids["run_id"])
        admin = session.scalar(select(User).where(User.username == "admin"))
        out = enqueue_checks_recheck(session, project_id, run, admin, "rollback-test")
        assert out["generation"] == 2 and out["duplicate"] is False
        session.rollback()
    with SessionLocal() as session:
        run = session.get(DeploymentRun, ids["run_id"])
        assert run.check_generation == 1
        assert compute_evidence_fingerprint(session, run) == compute_evidence_fingerprint(session, run)
