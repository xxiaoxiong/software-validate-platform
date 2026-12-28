"""D35/D36/D37/D38/D39/D40 异步诊断导出 ZIP/JSONL/CSV/MD、高水位、manifest、配额与离线验证测试。"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import secrets
import subprocess
import sys
import uuid
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

import app.diagnostics.export as export_mod
from app.audit import record_audit
from app.db import SessionLocal
from app.diagnostics.emit import emit_event
from app.diagnostics.export import handle_diagnostic_export
from app.errors import ApiError
from app.models import (
    AcceptanceRecord, Artifact, AuditLog, CheckItem, CheckRun, DeploymentRecipe, DeploymentRun,
    DeploymentStep, DiagnosticExport, Job, Product, ProductVersion, Project, ProjectMember,
    OSImage, Report, ResourceSetting, Sandbox, SandboxTemplate, StageOperation, User, ValidationAttempt, ValidationTask, utcnow,
)
from app.security import create_access_token

UTC = dt.timezone.utc
ROOT = Path(__file__).resolve().parents[3]
VERIFIER = ROOT / "scripts" / "ci" / "verify_diagnostic_export.py"


class ExportFixture(dict):
    pass


@pytest.fixture()
def exp_env() -> dict:
    with SessionLocal() as s:
        # 清理此前测试遗留的活动 QUEUED/RUNNING 导出，保证配额测试确定性
        s.execute(update(DiagnosticExport).where(DiagnosticExport.state.in_(("QUEUED", "RUNNING"))).values(state="CANCELLED", cancel_requested=True))

        p1 = Project(key=f"ex1-{uuid.uuid4().hex[:8]}", name="导出项目一")
        p2 = Project(key=f"ex2-{uuid.uuid4().hex[:8]}", name="导出项目二")
        s.add_all([p1, p2])
        s.flush()

        u_eng = User(username=f"eng-{uuid.uuid4().hex[:8]}", role="engineer", password_hash="x" * 60)
        u_del = User(username=f"del-{uuid.uuid4().hex[:8]}", role="delivery", password_hash="x" * 60)
        u_adm = User(username=f"adm-{uuid.uuid4().hex[:8]}", role="admin", password_hash="x" * 60)
        s.add_all([u_eng, u_del, u_adm])
        s.flush()
        s.add_all([
            ProjectMember(project_id=p1.id, user_id=u_eng.id, role="engineer"),
            ProjectMember(project_id=p1.id, user_id=u_del.id, role="delivery"),
            ProjectMember(project_id=p2.id, user_id=u_eng.id, role="engineer"),
        ])

        prod = Product(project_id=p1.id, name="示例产品")
        s.add(prod)
        s.flush()
        pv = ProductVersion(product_id=prod.id, version="2.3.4")
        s.add(pv)
        s.flush()
        art = Artifact(project_id=p1.id, name="app.tar.gz", kind="docker-archive", sha256="a" * 64, product_version_id=pv.id)
        rec = DeploymentRecipe(project_id=p1.id, product_version_id=pv.id, name="标准配方", mode="docker", version=3, state="published",
                               spec={"steps": ["run"], "variables": {"password": "RecipeSecretPass999", "port": 8080}})
        os_img = OSImage(project_id=p1.id, name="kylin-v10-x86", arch="x86_64", os_version="V10", path="images/kylin.qcow2", sha256="d" * 64, verified=True)
        s.add(os_img)
        s.flush()
        tmpl = SandboxTemplate(project_id=p1.id, os_image_id=os_img.id, name="kylin-tmpl", version=1)
        s.add(tmpl)
        s.flush()
        sb1 = Sandbox(project_id=p1.id, name="sb-a1", state="ERROR", backend="kvm", repro_status="VERIFIED", os_description="Kylin V10", cpu_config={"model": "x86-64"}, template_id=tmpl.id)
        s.add_all([art, rec, sb1])
        s.flush()

        t1 = ValidationTask(project_id=p1.id, created_by=u_eng.id, title="核心业务交付验证", request_key=uuid.uuid4().hex[:16], revision=2, draft={"variables": {"password": "RecipeSecretPass999", "keep": "public"}}, mode="standard")
        t_other = ValidationTask(project_id=p1.id, created_by=u_eng.id, title="同项目无关任务", request_key=uuid.uuid4().hex[:16], revision=1, draft={})
        t_p2 = ValidationTask(project_id=p2.id, created_by=u_eng.id, title="他项目任务", request_key=uuid.uuid4().hex[:16], revision=1, draft={})
        s.add_all([t1, t_other, t_p2])
        s.flush()

        a1 = ValidationAttempt(task_id=t1.id, revision=1, request_key=uuid.uuid4().hex[:16],
                               binding={"artifact_id": art.id, "recipe_id": rec.id, "variables": {"password": "RecipeSecretPass999"}},
                               aggregate_state="FAILED", current_stage="deploy", sandbox_id=sb1.id)
        a2 = ValidationAttempt(task_id=t1.id, revision=2, request_key=uuid.uuid4().hex[:16],
                               binding={"artifact_id": art.id, "recipe_id": rec.id}, aggregate_state="SUCCEEDED", current_stage="endpoints")
        s.add_all([a1, a2])
        s.flush()

        j1 = Job(project_id=p1.id, type="deployment.execute", status="FAILED", context={"task_id": t1.id, "attempt_id": a1.id})
        j_other = Job(project_id=p1.id, type="deployment.execute", status="SUCCEEDED", context={"task_id": t_other.id})
        s.add_all([j1, j_other])
        s.flush()
        a1.deployment_job_id = j1.id
        a1.deployment_run_id = None

        run = DeploymentRun(
            project_id=p1.id, sandbox_id=sb1.id, product_version_id=pv.id, artifact_id=art.id,
            recipe_id=rec.id, mode="docker", state="FAILED", artifact_sha256="b" * 64,
            job_id=j1.id, check_generation=2, signoff_state="UNSIGNED", result={"checks_summary": {"failed": 1}},
            started_at=utcnow() - dt.timedelta(minutes=20), finished_at=utcnow() - dt.timedelta(minutes=15),
        )
        s.add(run)
        s.flush()
        a1.deployment_run_id = run.id

        # 步骤日志文件（含密码 canary 与真实失败行）
        step1_rel = f"logs/p{p1.id}/deployment/r{run.id}-step1.log"
        step2_rel = f"logs/p{p1.id}/deployment/r{run.id}-step2.log"
        storage_bytes_1 = b"prepare ok exit_code=0\n"
        storage_bytes_2 = (
            "install begin\npassword=SuperCmdSecret999 Authorization: Bearer SuperBearerToken1234567890abcdef\n"
            + ("normal line padding 普通日志行\n" * 200)
            + "ERROR root cause EARLY_DEP_FAIL failed to start service\n"
        ).encode("utf-8")
        from app.storage.local import storage

        storage.write_bytes(step1_rel, storage_bytes_1)
        _, sha2 = storage.write_bytes(step2_rel, storage_bytes_2)

        s1 = DeploymentStep(run_id=run.id, seq=1, name="prepare", status="SUCCEEDED", exit_code=0, log_path=step1_rel,
                            command="echo ok", started_at=utcnow() - dt.timedelta(minutes=19), finished_at=utcnow() - dt.timedelta(minutes=19, seconds=-20))
        s2 = DeploymentStep(run_id=run.id, seq=2, name="install_service", status="FAILED", exit_code=17, log_path=step2_rel,
                            command="install --password=SuperCmdSecret999",
                            detail={"duration_seconds": 65}, started_at=utcnow() - dt.timedelta(minutes=18), finished_at=utcnow() - dt.timedelta(minutes=17))
        s.add_all([s1, s2])

        # 阶段状态：deploy 最早失败，checks 后续阻断候选
        base_stage = utcnow() - dt.timedelta(minutes=25)
        stages = [
            StageOperation(project_id=p1.id, attempt_id=a1.id, stage="precheck", state="SUCCEEDED", progress=100, started_at=base_stage, finished_at=base_stage + dt.timedelta(seconds=20)),
            StageOperation(project_id=p1.id, attempt_id=a1.id, stage="plan", state="SUCCEEDED", progress=100, started_at=base_stage + dt.timedelta(seconds=25), finished_at=base_stage + dt.timedelta(seconds=40)),
            StageOperation(project_id=p1.id, attempt_id=a1.id, stage="deploy", state="FAILED", progress=40, job_id=j1.id,
                           error={"error_code": "EARLY_DEP_FAIL", "message": "部署步骤 install_service 失败"},
                           recovery_hint="检查步骤日志", started_at=base_stage + dt.timedelta(seconds=60), finished_at=base_stage + dt.timedelta(seconds=180)),
            StageOperation(project_id=p1.id, attempt_id=a1.id, stage="checks", state="BLOCKED", progress=0,
                           error={"error_code": "CASCADE_CHECKS_BLOCKED", "message": "因部署失败跳过/阻断检查"},
                           started_at=base_stage + dt.timedelta(seconds=190), finished_at=base_stage + dt.timedelta(seconds=195)),
            StageOperation(project_id=p1.id, attempt_id=a2.id, stage="deploy", state="SUCCEEDED", progress=100,
                           counters={"mark": "ATTEMPT2_STAGE_UNIQUE_MARK"}, started_at=base_stage + dt.timedelta(minutes=8), finished_at=base_stage + dt.timedelta(minutes=12)),
        ]
        s.add_all(stages)

        # 检查与复检（两个 generation）
        cr1 = CheckRun(project_id=p1.id, deployment_run_id=run.id, generation=1, kind="auto", state="FAILED")
        cr2 = CheckRun(project_id=p1.id, deployment_run_id=run.id, generation=2, kind="auto", state="SUCCEEDED")
        s.add_all([cr1, cr2])
        s.flush()
        s.add_all([
            CheckItem(check_run_id=cr1.id, name="svc_health", status="FAIL", expected="200", actual="500", detail="服务未就绪"),
            CheckItem(check_run_id=cr2.id, name="svc_health", status="PASS", expected="200", actual="200", detail="恢复"),
        ])

        s.add(AcceptanceRecord(project_id=p1.id, deployment_run_id=run.id, item="核心功能", status="FAIL", note="未通过", reviewer_id=u_eng.id, reviewer_name=u_eng.username))
        s.add(Report(project_id=p1.id, deployment_run_id=run.id, version=1, verdict="FAILED", title="验证报告v1", sha256="c" * 64, content={"verdict_reason": "安装失败，验收未通过", "check_generation": 1}))
        s.flush()

        # 事件与审计：att1、att2、仅 job 关联事件、无关 Job 事件、无关 task、他项目、共享 sandbox 干扰
        emit_event("deployment.step.finished", "ATT1_DEPLOY_FAIL_EVENT_MARK", session=s, project_id=p1.id, task_id=t1.id, attempt_id=a1.id,
                   job_id=j1.id, stage="deploy", category="timeline", outcome="FAILED", severity="ERROR", error_code="EARLY_DEP_FAIL",
                   occurred_at=base_stage + dt.timedelta(seconds=120), duration_ms=65000, evidence_refs=[f"step:{s2.id}"])
        emit_event("deployment.step.started", "ATT1_CONTEXT_BEFORE_MARK", session=s, project_id=p1.id, task_id=t1.id, attempt_id=a1.id,
                   stage="deploy", category="timeline", outcome="STARTED", occurred_at=base_stage + dt.timedelta(seconds=60))
        emit_event("deployment.step.finished", "JOB_LINKED_INCLUDED_MARK", session=s, project_id=p1.id, job_id=j1.id,
                   category="timeline", outcome="FAILED", severity="ERROR", error_code="JOB_LINKED_ERR", occurred_at=base_stage + dt.timedelta(seconds=121))
        emit_event("deployment.step.finished", "ATTEMPT2_EXCLUSIVE_MESSAGE_CANARY", session=s, project_id=p1.id, task_id=t1.id, attempt_id=a2.id,
                   stage="deploy", category="timeline", outcome="SUCCEEDED", occurred_at=base_stage + dt.timedelta(minutes=10))
        emit_event("deployment.step.finished", "UNRELATED_JOB_SECRET_MARK", session=s, project_id=p1.id, job_id=j_other.id,
                   category="timeline", outcome="SUCCEEDED", occurred_at=base_stage + dt.timedelta(minutes=5))
        emit_event("validation.draft_save", "OTHER_TASK_SECRET_MARKER", session=s, project_id=p1.id, task_id=t_other.id,
                   category="timeline", outcome="SUCCEEDED", occurred_at=base_stage + dt.timedelta(minutes=5))
        emit_event("deployment.step.finished", "PROJECT2_SECRET_MARKER", session=s, project_id=p2.id, task_id=t_p2.id,
                   category="timeline", outcome="FAILED", occurred_at=base_stage + dt.timedelta(minutes=5))

        token_canary = secrets.token_urlsafe(32)
        au1 = record_audit(s, action="deployment.create", user=u_eng, project_id=p1.id, task_id=t1.id, attempt_id=a1.id,
                           object_type="deployment_run", object_id=str(run.id),
                           detail={
                               "msg": "正常失败审计 password=SuperSecretPass999", "secret_token": token_canary,
                               "formula_eq": "=HYPERLINK(\"http://evil\",\"x\")", "formula_at": "@SUM(1)",
                               "note_pad": "详细中文审计说明" * 40,
                           }, outcome="SUCCEEDED")
        record_audit(s, action="deployment.create", user=u_eng, project_id=p1.id, task_id=t1.id, attempt_id=a2.id,
                     detail={"mark": "AUDIT_A2_ONLY_MARK"}, outcome="SUCCEEDED")
        # object_id 属于 CSV 固定 16 列之一，以公式字符开头验证 csv_safe_cell 前缀防护
        record_audit(s, action="validation.bind", user=u_eng, project_id=p1.id, task_id=t1.id, attempt_id=a1.id,
                     object_type="formula_test", object_id="=SUM(1+1)", detail={"note": "CSV 公式注入测试行"})
        record_audit(s, action="auth.login", user=u_adm, project_id=None, scope="system", detail={"sys_audit_only": True})
        record_audit(s, action="validation.create", user=u_eng, project_id=p1.id, task_id=t_other.id, detail={"mark": "OTHER_TASK_AUDIT_MARK"})

        # runtime 分类事件（本项目的 api / worker / gateway）
        emit_event("api.error", "API_RUNTIME_MARK", session=s, project_id=p1.id, task_id=t1.id, category="runtime", source="api", severity="WARNING", outcome="UNKNOWN")
        emit_event("worker.job", "WORKER_RUNTIME_MARK", session=s, project_id=p1.id, task_id=t1.id, category="runtime", source="worker", severity="ERROR", outcome="FAILED")
        emit_event("gateway.request", "GATEWAY_RUNTIME_MARK", session=s, project_id=p1.id, category="runtime", source="gateway", severity="INFO", outcome="UNKNOWN")

        s.commit()

        def hdr(u):
            return {"Authorization": f"Bearer {create_access_token(user_id=u.id, username=u.username, role=u.role)}"}

        return {
            "p1": p1.id, "p2": p2.id, "t1": t1.id, "t_other": t_other.id, "t_p2": t_p2.id,
            "a1": a1.id, "a2": a2.id, "run": run.id, "j1": j1.id, "s2": s2.id,
            "u_eng_id": u_eng.id, "u_del_id": u_del.id, "u_adm_id": u_adm.id,
            "eng_h": hdr(u_eng), "del_h": hdr(u_del), "adm_h": hdr(u_adm),
            "au1_id": au1.id, "au1_eid": au1.event_id, "token_canary": token_canary,
            "step2_rel": step2_rel,
        }


def _run_handler(export_id: str, job_id: int) -> dict:
    with SessionLocal() as s:
        job_obj = s.get(Job, job_id)
    return handle_diagnostic_export({"export_id": export_id}, job_obj)


def _zip_from_export(export_id: str) -> tuple[Path, bytes]:
    with SessionLocal() as s:
        row = s.get(DiagnosticExport, export_id)
        assert row is not None and row.state == "SUCCEEDED", (row.state if row else None, row.error if row else None)
        assert row.file_path.startswith("diagnostics/exports/")
        from app.storage.local import storage

        p = storage.object_path(row.file_path)
        data = p.read_bytes()
        assert hashlib.sha256(data).hexdigest() == row.file_sha256
        return p, data


def _verify_offline(zip_path: Path, zip_sha: str = "") -> dict:
    cmd = [sys.executable, str(VERIFIER), str(zip_path)]
    if zip_sha:
        cmd.extend(["--expect-sha256", zip_sha])
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), timeout=120)
    assert proc.returncode == 0, f"离线验证失败:\n{proc.stdout}\n{proc.stderr}"
    report = json.loads(proc.stdout)
    assert report["ok"] is True
    return report


def _read_zip_entries(data: bytes) -> tuple[dict, dict[str, bytes]]:
    zf = zipfile.ZipFile(io.BytesIO(data))
    manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    contents = {name: zf.read(name) for name in zf.namelist() if not name.endswith("/")}
    return manifest, contents


def _jsonl(contents: dict[str, bytes], rel: str) -> list[dict]:
    raw = contents.get(rel, b"")
    return [json.loads(ln) for ln in raw.decode("utf-8").splitlines() if ln.strip()]


def test_d35_task_export_high_watermark_isolation_and_verifier(client, exp_env):
    e = exp_env
    base = f"/api/v1/projects/{e['p1']}"
    body_req = {"mode": "task", "task_id": e["t1"], "attempt_ids": [e["a1"]], "timezone": "Asia/Shanghai", "idempotency_key": "task-export-a1-key-001"}

    # 导出前插入一个时间窗附近但本 task 无关的正常审计（验证高水位 + 关联双保险）
    r = client.post(f"{base}/diagnostics/exports", json=body_req, headers=e["eng_h"])
    assert r.status_code == 202, r.text
    created = r.json()
    exp_id, job_id = created["export_id"], created["job_id"]
    assert created["state"] == "QUEUED" and created["scope"] == "project" and created["mode"] == "task"
    assert created["high_watermark"]["diag_max_id"] > 0 and created["high_watermark"]["audit_max_id"] > 0

    # 幂等键重复提交 → 200 duplicate 返回原 export_id，且即使并发满也能命中幂等
    dup = client.post(f"{base}/diagnostics/exports", json=body_req, headers=e["eng_h"])
    assert dup.status_code == 200 and dup.json()["duplicate"] is True and dup.json()["export_id"] == exp_id

    # 冻结之后立刻写入本任务的新审计与新时间线事件（含“未来事件”标记）——不得进入本包！
    with SessionLocal() as s:
        late_a = record_audit(s, action="validation.bind", project_id=e["p1"], task_id=e["t1"], attempt_id=e["a1"],
                              detail={"late_marker": "POST_EXPORT_CREATE_AUDIT_LATE"})
        emit_event("deployment.step.finished", "POST_EXPORT_CREATE_TIMELINE_LATE", session=s, project_id=e["p1"], task_id=e["t1"], attempt_id=e["a1"], outcome="SUCCEEDED")
        s.commit()
        late_audit_id = late_a.id

    res = _run_handler(exp_id, job_id)
    assert res["state"] == "SUCCEEDED"

    zip_path, zip_bytes = _zip_from_export(exp_id)
    report = _verify_offline(zip_path, hashlib.sha256(zip_bytes).hexdigest())
    assert report["files_declared"] == report["files_checked"]

    manifest, contents = _read_zip_entries(zip_bytes)
    assert manifest["export_id"] == exp_id and manifest["mode"] == "task" and manifest["scope"] == "project"
    assert manifest["task_ids"] == [e["t1"]] and manifest["attempt_ids"] == [e["a1"]]
    assert manifest["timezone"] == "Asia/Shanghai"
    assert manifest["high_watermark"]["audit_max_id"] < late_audit_id
    assert manifest["integrity_status"] == "VERIFIED" and manifest["truncated"] is False
    assert manifest["consistency_note"] and "cutoffs" in manifest and "per_source_coverage" in manifest
    assert "manifest.json" not in {m["path"] for m in manifest["files"]}
    for m in manifest["files"]:
        assert m["path"] in contents
        assert hashlib.sha256(contents[m["path"]]).hexdigest() == m["sha256"]
        assert len(contents[m["path"]]) == m["size_bytes"]

    all_text = "\n".join(b.decode("utf-8", errors="replace") for b in contents.values())
    forbidden_markers = [
        "ATTEMPT2_EXCLUSIVE_MESSAGE_CANARY", "ATTEMPT2_STAGE_UNIQUE_MARK", "AUDIT_A2_ONLY_MARK",
        "OTHER_TASK_SECRET_MARKER", "OTHER_TASK_AUDIT_MARK", "PROJECT2_SECRET_MARKER", "UNRELATED_JOB_SECRET_MARK",
        "POST_EXPORT_CREATE_AUDIT_LATE", "POST_EXPORT_CREATE_TIMELINE_LATE",
        "SuperSecretPass999", "RecipeSecretPass999", "SuperCmdSecret999", "SuperBearerToken1234567890abcdef", e["token_canary"],
    ]
    for marker in forbidden_markers:
        assert marker not in all_text, f"导出包泄露了不应包含的标记/秘密: {marker}"

    for must in ("ATT1_DEPLOY_FAIL_EVENT_MARK", "JOB_LINKED_INCLUDED_MARK", "EARLY_DEP_FAIL"):
        assert must in all_text, f"导出包缺少应有证据 {must}"

    # 高水位内的审计不包含完成审计本身且全部 <= H_audit
    audit_rows = _jsonl(contents, "events/audit.jsonl")
    assert audit_rows, "audit.jsonl 应非空"
    assert all(r["audit_id"] <= manifest["high_watermark"]["audit_max_id"] for r in audit_rows)
    assert not any(r.get("action") == "diagnostic.export_completed" for r in audit_rows)

    tl_rows = _jsonl(contents, "events/timeline.jsonl")
    assert all(r.get("attempt_id") != e["a2"] for r in tl_rows)
    assert all(r["id"] <= manifest["high_watermark"]["diag_max_id"] for r in tl_rows)
    # JSON Schema 逐事件校验
    import jsonschema

    ev_schema = json.loads((ROOT / "shared" / "schemas" / "diagnostic-event.schema.json").read_text(encoding="utf-8"))
    for row in audit_rows + tl_rows:
        jsonschema.validate(instance=row, schema=ev_schema)

    # CSV BOM + 公式注入防护
    csv_raw = contents["events/audit.csv"]
    assert csv_raw.startswith(b"\xef\xbb\xbf")
    csv_rows = list(csv.reader(io.StringIO(csv_raw.decode("utf-8-sig"))))
    assert len(csv_rows) - 1 == len(audit_rows)
    csv_text = csv_raw.decode("utf-8-sig")
    assert "'=" in csv_text and "'=SUM(1+1)" in csv_text and ",=" not in csv_text, csv_text[:500]
    # CSV 行数与 audit.jsonl 非空行数一致（manifest.files record_count 已由 verifier 校验）
    for m in manifest["files"]:
        if m["path"] == "events/audit.csv":
            assert m["record_count"] == len(audit_rows)

    # context / results / summary / guide
    assert "context/task.json" in contents and "context/environment.json" in contents and "context/plan.json" in contents and "context/versions.json" in contents
    tctx = json.loads(contents["context/task.json"])
    assert [a["id"] for a in tctx["attempts"]] == [e["a1"]]
    assert tctx["task"]["draft"]["variables"]["password"] == "<redacted>"
    plan_ctx = json.loads(contents["context/plan.json"])
    assert plan_ctx["recipes"] and plan_ctx["recipes"][0]["spec"]["variables"]["password"] == "<redacted>"
    env_ctx = json.loads(contents["context/environment.json"])
    assert all("raw_path" not in s and "ssh_credential_ref" not in s for s in env_ctx["snapshots"])
    assert all("ssh_credential_ref" not in sb for sb in env_ctx["guest_reproduction"])
    ver_ctx = json.loads(contents["context/versions.json"])
    assert ver_ctx["app_version"] and "alembic_revision" in ver_ctx and ver_ctx["images"]

    res_checks = json.loads(contents["results/checks.json"])
    assert len(res_checks["items"]) == 2
    assert json.loads(contents["results/acceptance.json"])["signoffs"] == []  # 无签验不伪造

    summary_md = contents["summary.md"].decode("utf-8")
    assert "最早失败" in summary_md and "后续失败" in summary_md and "deploy" in summary_md and "EARLY_DEP_FAIL" in summary_md
    assert "UNKNOWN" in summary_md  # gateway 计数=1 但无签验，或显式 UNKNOWN 段落标题在
    assert "不可信" in contents["analysis/ai-diagnosis-guide.md"].decode("utf-8")

    # summary 中引用的代表性 event_id 能在 JSONL 中找到
    rep_ev_ids = [ln.split("`event_id=")[1].split("`")[0] for ln in summary_md.splitlines() if "`event_id=" in ln]
    assert rep_ev_ids, f"summary 缺少 event_id 引用:\n{summary_md}"
    all_event_ids = {r["event_id"] for r in audit_rows + tl_rows + _jsonl(contents, "events/errors.jsonl")}
    for eid in rep_ev_ids:
        assert eid in all_event_ids

    # summary 结构化结果存库供后续页面读取
    with SessionLocal() as s:
        row = s.get(DiagnosticExport, exp_id)
        ds = row.coverage.get("deterministic_summary")
        assert ds and ds["earliest_failure"]["stage"] == "deploy"
        assert ds["failed_step"] is not None and ds["failed_step"]["exit_code"] == 17
        assert ds["recheck_comparison"]["deltas"], "两个 check_generation 应有复检前后差异"
        assert row.manifest["files"] == manifest["files"]

    # 完成审计在 DB 中（高水位之后），但不在包内
    with SessionLocal() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "diagnostic.export_completed", AuditLog.object_id == exp_id)) == 1

    # HTTP 下载：响应哈希头、安全文件名、审计与离线验证
    dl = client.get(f"{base}/diagnostics/exports/{exp_id}/download", headers=e["eng_h"])
    assert dl.status_code == 200
    assert hashlib.sha256(dl.content).hexdigest() == dl.headers["x-export-sha256"]
    assert "attachment" in dl.headers["content-disposition"]
    assert dl.content == zip_bytes
    with SessionLocal() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "diagnostic.export_download", AuditLog.object_id == exp_id)) == 1


def test_d35_default_all_attempts_and_compact_keeps_key_errors(client, exp_env):
    e = exp_env
    base = f"/api/v1/projects/{e['p1']}"

    # 默认全部冻结尝试：包含 a2
    r_all = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["t1"]}, headers=e["eng_h"])
    assert r_all.status_code == 202, r_all.text
    exp_all = r_all.json()["export_id"]
    with SessionLocal() as s:
        att_ids = list(s.get(DiagnosticExport, exp_all).attempt_ids)
    assert set(att_ids) == {e["a1"], e["a2"]}
    _run_handler(exp_all, r_all.json()["job_id"])
    _, b_all = _zip_from_export(exp_all)
    m_all, c_all = _read_zip_entries(b_all)
    _verify_offline(zipfile_path_from_bytes(exp_all))
    txt_all = "\n".join(v.decode("utf-8", errors="replace") for k, v in c_all.items() if k != "manifest.json")
    assert "ATTEMPT2_EXCLUSIVE_MESSAGE_CANARY" in txt_all and "ATT1_DEPLOY_FAIL_EVENT_MARK" in txt_all

    # compact：在关键错误周围插入 100 条普通 INFO 噪声，关键错误绝不丢且仍通过离线验证
    with SessionLocal() as s:
        for i in range(100):
            emit_event("stage.transition", f"NOISE_INFO_{i}", session=s, project_id=e["p1"], task_id=e["t1"], attempt_id=e["a1"], severity="INFO", outcome="UNKNOWN")
        emit_event("deployment.step.finished", "COMPACT_KEY_ERROR_ANCHOR", session=s, project_id=e["p1"], task_id=e["t1"], attempt_id=e["a1"], severity="ERROR", outcome="FAILED", error_code="COMPACT_ERR")
        s.commit()
    r_comp = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["t1"], "detail": "compact"}, headers=e["eng_h"])
    assert r_comp.status_code == 202, r_comp.text
    exp_c = r_comp.json()["export_id"]
    _run_handler(exp_c, r_comp.json()["job_id"])
    zp_c, b_c = _zip_from_export(exp_c)
    _verify_offline(zp_c)
    m_c, c_c = _read_zip_entries(b_c)
    tl_c = _jsonl(c_c, "events/timeline.jsonl")
    txt_tl = json.dumps(tl_c, ensure_ascii=False)
    assert "COMPACT_KEY_ERROR_ANCHOR" in txt_tl and "ATT1_DEPLOY_FAIL_EVENT_MARK" in txt_tl
    # compact 压缩了大量 INFO 噪声（前后 ±30 上下文窗口，不等于保留全部 102 条）
    assert len(tl_c) < 90 and len(tl_c) >= 20


def zipfile_path_from_bytes(export_id: str) -> Path:
    with SessionLocal() as s:
        row = s.get(DiagnosticExport, export_id)
        from app.storage.local import storage

        return storage.object_path(row.file_path)


def test_d36_time_export_preview_expiry_and_task_deleted_policy(client, exp_env):
    e = exp_env
    base = f"/api/v1/projects/{e['p1']}"
    now = utcnow()

    # 显式过去时间窗（远早于 observed_cutoff 2 秒余量）
    t_from = now - dt.timedelta(hours=3)
    t_to = now - dt.timedelta(hours=2)
    in_id = f"time-in-{uuid.uuid4().hex[:8]}"
    out_id = f"time-out-{uuid.uuid4().hex[:8]}"
    with SessionLocal() as s:
        emit_event("stage.transition", "TIME_WIN_INSIDE_P1", session=s, project_id=e["p1"], event_id=in_id, occurred_at=t_from + dt.timedelta(minutes=30), outcome="SUCCEEDED")
        emit_event("stage.transition", "TIME_WIN_OUTSIDE_P1", session=s, project_id=e["p1"], event_id=out_id, occurred_at=t_from - dt.timedelta(minutes=10), outcome="SUCCEEDED")
        emit_event("stage.transition", "TIME_WIN_INSIDE_P2_OTHER_PROJ", session=s, project_id=e["p2"], event_id=str(uuid.uuid4()), occurred_at=t_from + dt.timedelta(minutes=30), outcome="SUCCEEDED")
        s.commit()

    body_time = {"mode": "time", "from": t_from.isoformat(), "to": t_to.isoformat(), "timezone": "Asia/Shanghai"}
    prev = client.post(f"{base}/diagnostics/exports/preview", json=body_time, headers=e["eng_h"])
    assert prev.status_code == 200 and prev.json()["estimate"] is True and prev.json()["estimated_records"] >= 1
    assert isinstance(prev.json()["within_limit"], bool)

    r = client.post(f"{base}/diagnostics/exports", json=body_time, headers=e["eng_h"])
    assert r.status_code == 202, r.text
    exp_t = r.json()["export_id"]
    _run_handler(exp_t, r.json()["job_id"])
    zp, b = _zip_from_export(exp_t)
    _verify_offline(zp)
    m, c = _read_zip_entries(b)
    assert m["mode"] == "time" and "context/task.json" not in contents_keys(c) and "context/query.json" in c
    tl = _jsonl(c, "events/timeline.jsonl")
    ids = {r["event_id"] for r in tl}
    assert in_id in ids and out_id not in ids
    assert not any("TIME_WIN_INSIDE_P2_OTHER_PROJ" in json.dumps(x) for x in tl)

    # 时间窗超 30 天 / from>=to / 非法时区 / 非法 categories → 422
    assert client.post(f"{base}/diagnostics/exports", json={"mode": "time", "from": t_from.isoformat(), "to": t_to.isoformat(), "timezone": "Mars/Nowhere"}, headers=e["eng_h"]).status_code == 422
    assert client.post(f"{base}/diagnostics/exports", json={"mode": "time", "from": t_to.isoformat(), "to": t_from.isoformat()}, headers=e["eng_h"]).status_code == 422
    assert client.post(f"{base}/diagnostics/exports", json={"mode": "time", "from": "2026-10-01T00:00:00Z", "to": "2026-12-01T00:00:00Z"}, headers=e["eng_h"]).status_code == 422
    assert client.post(f"{base}/diagnostics/exports", json={"mode": "weird"}, headers=e["eng_h"]).status_code == 422

    # 过期下载 → 410 EXPORT_EXPIRED，文件被清理
    with SessionLocal() as s:
        row = s.get(DiagnosticExport, exp_t)
        row.expires_at = utcnow() - dt.timedelta(seconds=5)
        s.commit()
    dl_exp = client.get(f"{base}/diagnostics/exports/{exp_t}/download", headers=e["eng_h"])
    assert dl_exp.status_code == 410 and dl_exp.json()["error_code"] == "EXPORT_EXPIRED"
    with SessionLocal() as s:
        assert s.get(DiagnosticExport, exp_t).state == "EXPIRED"
    assert not zp.exists()

    # 生成完成后删除源任务 → 下载拒绝（410 EVIDENCE_INCOMPLETE + 审计）
    r_task = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["t_other"]}, headers=e["eng_h"])
    exp_t2, job_t2 = r_task.json()["export_id"], r_task.json()["job_id"]
    _run_handler(exp_t2, job_t2)
    with SessionLocal() as s:
        t_del = s.get(ValidationTask, e["t_other"])
        s.delete(t_del)
        s.commit()
    dl_del = client.get(f"{base}/diagnostics/exports/{exp_t2}/download", headers=e["eng_h"])
    assert dl_del.status_code == 410 and dl_del.json()["error_code"] == "EVIDENCE_INCOMPLETE"
    with SessionLocal() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "diagnostic.export_download_denied", AuditLog.object_id == exp_t2)) >= 1

    # 后台运行前任务已删除 → 不生成空包，标记 FAILED EVIDENCE_INCOMPLETE（独立新建任务不影响其他用例）
    with SessionLocal() as s:
        tmp_task = ValidationTask(project_id=e["p1"], created_by=e["u_eng_id"], title="将被删除的任务", request_key=uuid.uuid4().hex[:16], draft={})
        s.add(tmp_task)
        s.commit()
        tmp_tid = tmp_task.id
    r_t4 = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": tmp_tid}, headers=e["eng_h"])
    exp_t4, job_t4 = r_t4.json()["export_id"], r_t4.json()["job_id"]
    with SessionLocal() as s:
        s.delete(s.get(ValidationTask, tmp_tid))
        s.commit()
    with pytest.raises(ApiError) as exc_t4:
        _run_handler(exp_t4, job_t4)
    assert exc_t4.value.error_code == "EVIDENCE_INCOMPLETE"
    with SessionLocal() as s:
        row = s.get(DiagnosticExport, exp_t4)
        assert row.state == "FAILED" and row.error["error_code"] == "EVIDENCE_INCOMPLETE" and not row.file_path


def contents_keys(c: dict[str, bytes]) -> set[str]:
    return set(c.keys())


def test_d37_missing_and_truncated_step_logs_and_delivery_subset(client, exp_env):
    e = exp_env
    base = f"/api/v1/projects/{e['p1']}"

    # 添加一个缺失日志步骤 + 一个超过 256KB 的超大步骤日志（尾部含错误锚点，头部含旧 canary）
    big_rel = f"logs/p{e['p1']}/deployment/big-{uuid.uuid4().hex[:6]}.log"
    big_raw = ("HEADER_OLD_CANARY=SuperOldHeadSecret123456\n" + "x" * 20 + ("填充行 padding line\n" * 16000) + "\nTAIL_REAL_ERROR_MARK exit=9\n").encode("utf-8")
    from app.storage.local import storage

    storage.write_bytes(big_rel, big_raw)
    with SessionLocal() as s:
        s.add(DeploymentStep(run_id=e["run"], seq=90, name="missing_step", status="FAILED", exit_code=2, log_path=f"logs/p{e['p1']}/deployment/nonexistent-{uuid.uuid4().hex[:6]}.log"))
        big_step = DeploymentStep(run_id=e["run"], seq=91, name="big_step", status="FAILED", exit_code=9, log_path=big_rel)
        s.add(big_step)
        s.commit()

    r = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["t1"], "attempt_ids": [e["a1"]], "detail": "standard"}, headers=e["eng_h"])
    assert r.status_code == 202, r.text
    exp_id, job_id = r.json()["export_id"], r.json()["job_id"]
    _run_handler(exp_id, job_id)
    zp, b = _zip_from_export(exp_id)
    _verify_offline(zp)
    m, c = _read_zip_entries(b)

    assert m["integrity_status"] == "DEGRADED"
    assert m["truncated"] is True  # big_step 尾部局部截断已显式声明
    reasons = {x["reason"] for x in m["missing_ranges"]}
    assert "log_file_missing" in reasons and "byte_budget_tail_kept" in reasons

    # 找到 big_step 的 .log 路径验证只保留尾部且脱敏/错误锚点保留
    big_logs = [p for p in c if p.startswith("logs/deployment/") and "-step91-s" in p]
    assert len(big_logs) == 1
    big_txt = c[big_logs[0]].decode("utf-8")
    assert "TAIL_REAL_ERROR_MARK" in big_txt and "retained last" in big_txt

    # delivery 导出不含 auth.* 安全审计
    r_d = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["t1"]}, headers=e["del_h"])
    assert r_d.status_code == 202, r_d.text
    exp_d, job_d = r_d.json()["export_id"], r_d.json()["job_id"]
    _run_handler(exp_d, job_d)
    zp_d, _ = _zip_from_export(exp_d)
    _verify_offline(zp_d)
    with zipfile.ZipFile(zp_d) as zf:
        rows = [json.loads(ln) for ln in zf.read("events/audit.jsonl").decode("utf-8").splitlines() if ln.strip()]
    assert all(not row["event_type"].startswith(("auth.", "security.", "project.member")) for row in rows)


def test_d40_export_budget_block_cancel_idempotency_and_quotas(client, exp_env, monkeypatch):
    e = exp_env
    base = f"/api/v1/projects/{e['p1']}"

    # 1. 压缩字节预算超限 → 明确 FAILED EXPORT_TOO_LARGE（不静默截断），临时目录与成品均清理
    with SessionLocal() as s:
        rs = s.scalar(select(ResourceSetting).where(ResourceSetting.scope == "audit_policy", ResourceSetting.name == "global"))
        if rs is None:
            rs = ResourceSetting(scope="audit_policy", name="global", value={})
            s.add(rs)
        orig_val = dict(rs.value or {})
        rs.value = {**orig_val, "export_max_bytes": 300}  # 压缩后任何非空 ZIP 都超过 300 字节
        s.commit()
    try:
        r = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["t1"]}, headers=e["eng_h"])
        assert r.status_code == 202, r.text
        exp_id, job_id = r.json()["export_id"], r.json()["job_id"]
        with pytest.raises(ApiError) as exc_info:
            _run_handler(exp_id, job_id)
        assert exc_info.value.error_code == "EXPORT_TOO_LARGE"
        with SessionLocal() as s:
            row = s.get(DiagnosticExport, exp_id)
            assert row.state == "FAILED" and row.error["error_code"] == "EXPORT_TOO_LARGE"
            assert not row.file_path
        assert not export_mod._tmp_dir_for(exp_id).exists()
        assert list(export_mod._final_dir_for(exp_id).glob("*.zip")) == []
    finally:
        with SessionLocal() as s:
            rs = s.scalar(select(ResourceSetting).where(ResourceSetting.scope == "audit_policy", ResourceSetting.name == "global"))
            rs.value = orig_val
            s.commit()

    # 2. 记录数预算超限 → EXPORT_TOO_LARGE
    with SessionLocal() as s:
        rs = s.scalar(select(ResourceSetting).where(ResourceSetting.scope == "audit_policy", ResourceSetting.name == "global"))
        orig_val2 = dict(rs.value or {})
        rs.value = {**orig_val2, "export_max_records": 5}
        s.commit()
    try:
        r2 = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["t1"]}, headers=e["eng_h"])
        exp2, job2 = r2.json()["export_id"], r2.json()["job_id"]
        with pytest.raises(ApiError) as exc2:
            _run_handler(exp2, job2)
        assert exc2.value.error_code == "EXPORT_TOO_LARGE"
    finally:
        with SessionLocal() as s:
            rs = s.scalar(select(ResourceSetting).where(ResourceSetting.scope == "audit_policy", ResourceSetting.name == "global"))
            rs.value = orig_val2
            s.commit()

    # 3. 取消：QUEUED 导出取消后 Job 同步取消，后台 handler 不会覆盖为 SUCCEEDED
    r3 = client.post(f"{base}/diagnostics/exports", json={"mode": "time", "idempotency_key": "cancel-test-key-1"}, headers=e["eng_h"])
    assert r3.status_code == 202
    exp3, job3 = r3.json()["export_id"], r3.json()["job_id"]
    c_res = client.post(f"{base}/diagnostics/exports/{exp3}/cancel", headers=e["eng_h"])
    assert c_res.status_code == 200 and c_res.json()["state"] == "CANCELLED"
    with SessionLocal() as s:
        jb = s.get(Job, job3)
        assert jb.cancel_requested is True and jb.status == "CANCELLED"
    with pytest.raises(ApiError) as exc_c:
        _run_handler(exp3, job3)
    assert exc_c.value.error_code == "CANCELLED"
    with SessionLocal() as s:
        assert s.get(DiagnosticExport, exp3).state == "CANCELLED"

    # 4. 并发配额与幂等优先：设 export_max_concurrent=1，先跑完/清掉遗留活动导出
    with SessionLocal() as s:
        s.execute(update(DiagnosticExport).where(DiagnosticExport.state.in_(("QUEUED", "RUNNING"))).values(state="CANCELLED", cancel_requested=True))
        s.commit()
    put = client.put("/api/v1/system/audit-policy", json={"export_max_concurrent": 1}, headers=e["adm_h"])
    assert put.status_code == 200, put.text
    try:
        k1 = {"mode": "time", "idempotency_key": "conc-key-aaa"}
        ra = client.post(f"{base}/diagnostics/exports", json=k1, headers=e["eng_h"])
        assert ra.status_code == 202, ra.text
        # 并发满时同 idempotency_key 重复提交仍命中原导出（不新增并发）
        ra_dup = client.post(f"{base}/diagnostics/exports", json=k1, headers=e["eng_h"])
        assert ra_dup.status_code == 200 and ra_dup.json()["duplicate"] is True and ra_dup.json()["export_id"] == ra.json()["export_id"]
        # 新键 → 429 EXPORT_QUOTA_EXCEEDED
        rb = client.post(f"{base}/diagnostics/exports", json={"mode": "time", "idempotency_key": "conc-key-bbb"}, headers=e["eng_h"])
        assert rb.status_code == 429 and rb.json()["error_code"] == "EXPORT_QUOTA_EXCEEDED"
        assert rb.json()["details"]["limit"] == 1
        client.post(f"{base}/diagnostics/exports/{ra.json()['export_id']}/cancel", headers=e["eng_h"])
    finally:
        client.put("/api/v1/system/audit-policy", json={"export_max_concurrent": 2}, headers=e["adm_h"])

    # 5. 磁盘低水位 → 507 INSUFFICIENT_STORAGE
    from collections import namedtuple

    Usage = namedtuple("Usage", ["total", "used", "free"])
    monkeypatch.setattr(export_mod.shutil, "disk_usage", lambda p: Usage(100 * 1024**3, 99 * 1024**3, 1024))
    r_disk = client.post(f"{base}/diagnostics/exports", json={"mode": "time"}, headers=e["eng_h"])
    assert r_disk.status_code == 507 and r_disk.json()["error_code"] == "INSUFFICIENT_STORAGE"

    # 6. 导出列表分页与状态过滤（项目与系统严格分开）
    lst = client.get(f"{base}/diagnostics/exports", params={"page": 1, "page_size": 5}, headers=e["eng_h"])
    assert lst.status_code == 200 and lst.json()["page"] == 1 and len(lst.json()["items"]) <= 5
    assert all(it["scope"] == "project" and it["project_id"] == e["p1"] for it in lst.json()["items"])
