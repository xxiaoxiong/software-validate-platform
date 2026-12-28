"""P0-1（A03/A04/A05/A06/A09）状态契约、幂等动作、并发互斥与卡住状态收敛 L1 PG 测试。"""
from __future__ import annotations

import datetime as dt
import hashlib
import tempfile
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.errors import ApiError
from app.models import (
    Artifact,
    AuditLog,
    DeploymentRecipe,
    DeploymentRun,
    ExecutionNode,
    Job,
    Product,
    ProductVersion,
    Report,
    Sandbox,
    SandboxTemplate,
    StageOperation,
    TaskActionRecord,
    User,
    ValidationAttempt,
    ValidationTask,
    utcnow,
)
from app.product.analysis import analyze_file
from app.storage.local import storage
from app.workbench import state_contract as sc

STAGE_NAMES = ["precheck", "plan", "sandbox", "repro", "deploy", "checks", "endpoints"]


@pytest.fixture(autouse=True)
def _cleanup_global_nodes():
    created_node_ids: list[int] = []
    yield created_node_ids
    if created_node_ids:
        with SessionLocal() as session:
            for node in session.scalars(select(ExecutionNode).where(ExecutionNode.id.in_(created_node_ids))):
                node.enabled = False
                node.status = "OFFLINE"
            session.commit()


def _admin_id() -> int:
    with SessionLocal() as session:
        return session.scalar(select(User.id).where(User.username == "admin"))


def _seed_platform(project_id: int, node_ids: list[int]) -> dict:
    suffix = uuid.uuid4().hex[:8]
    sha = hashlib.sha256(f"image-{suffix}".encode()).hexdigest()
    from app.models import OSImage

    with SessionLocal() as session:
        node = ExecutionNode(
            name=f"p01-node-{suffix}", kind="host-agent", endpoint=f"tcp://127.0.0.1:{22000 + (hash(suffix) % 1000)}",
            arch="x86_64", status="ONLINE", enabled=True,
            capabilities={
                "arch": "amd64", "kvm": True, "libvirt": True, "tcg_isolated": False, "tcg_arches": [],
                "allowed_images": [f"ubuntu-22.04-{suffix}.img"], "allowed_cpu_baselines": ["x86-64-v3", "x86-64-v2"],
                "allowed_cpu_models": [], "max_domains": 8,
                "limits": {"max_vcpu": 16, "max_memory_mb": 32768, "max_disk_gb": 200},
                "logical_cpus": 16, "mem_available_mib": 32768,
                "capabilities_synced_at": utcnow().isoformat(),
            },
        )
        session.add(node)
        session.flush()
        node_ids.append(node.id)
        image = OSImage(
            project_id=project_id, name=f"ubuntu-22.04-{suffix}", arch="x86_64", os_version="22.04",
            source="test", license="test", path=f"ubuntu-22.04-{suffix}.img", format="qcow2", sha256=sha,
            backend="kvm", verified=True,
            verification={"method": "agent_boot", "actual_sha256": sha, "node_id": node.id,
                          "guest_facts": {"os.id": "ubuntu", "os.version_id": "22.04",
                                          "os.kernel_release": "5.15.0-91-generic"}},
        )
        session.add(image)
        session.flush()
        template = SandboxTemplate(
            project_id=project_id, name=f"p01-tpl-{suffix}", os_image_id=image.id, backend="kvm",
            vcpu=2, memory_mb=2048, disk_gb=20, cpu_features={"arch": "x86_64"}, network={"mode": "isolated"},
        )
        session.add(template)
        session.commit()
        return {"node_id": node.id, "image_id": image.id, "template_id": template.id}


def _seed_domain_objects(project_id: int) -> dict:
    """直接通过 ORM 构造最小部署域对象（含产品版本/制品/配方/沙箱/任务/尝试/7 阶段）。"""
    suffix = uuid.uuid4().hex[:10]
    admin_id = _admin_id()
    with SessionLocal() as session:
        sbx = Sandbox(
            project_id=project_id, name=f"p01-sbx-{suffix}", backend="kvm", state="RUNNING", repro_status="VERIFIED",
            domain_name=f"vvp-p01-{suffix}", detail={}, network_config={"mode": "isolated"},
            expires_at=utcnow() + dt.timedelta(hours=6),
        )
        session.add(sbx)
        prod = Product(project_id=project_id, name=f"P01产品-{suffix}")
        session.add(prod)
        session.flush()
        ver = ProductVersion(product_id=prod.id, version="1.0.0")
        session.add(ver)
        session.flush()
        content = b"#!/usr/bin/env bash\necho ok\n"
        rel = f"p01/{suffix}-install.sh"
        storage.write_bytes(rel, content)
        art = Artifact(
            project_id=project_id, product_version_id=ver.id, name=f"install-{suffix}.sh", kind="script",
            deployment_mode="native", size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest(),
            storage_path=rel, state="READY",
            analysis={"status": "OK", "architecture": "x86_64", "architectures": ["x86_64"], "safety": {"safe_to_deploy": True}},
        )
        session.add(art)
        session.flush()
        recipe = DeploymentRecipe(
            project_id=project_id, product_version_id=ver.id, name=f"rec-{suffix}", mode="native", version=1,
            state="published", created_by=admin_id,
            spec={"install_strategy": "commands", "steps": [{"name": "echo", "command": "echo ok", "timeout_seconds": 30}],
                  "checks": [{"name": "disk", "type": "disk", "min_free_mb": 64, "required": True}]},
        )
        session.add(recipe)
        session.flush()
        task = ValidationTask(
            project_id=project_id, created_by=admin_id, title=f"P01 任务 {suffix}",
            request_key=f"tsk-{suffix}", revision=1, mode="standard",
            draft={"deploy_mode": "commands", "non_web": False, "endpoint_policy": "required",
                   "commands": [{"name": "echo", "command": "echo ok", "timeout_seconds": 30}], "entrypoints": [{"port": 8080, "path": "/", "protocol": "http"}]},
            draft_revision=1,
        )
        session.add(task)
        session.flush()
        run = DeploymentRun(
            project_id=project_id, sandbox_id=sbx.id, product_version_id=ver.id, artifact_id=art.id,
            recipe_id=recipe.id, mode="native", state="SUCCEEDED", artifact_sha256=art.sha256,
            check_generation=1, signoff_state="UNSIGNED", entry_config_revision=1, created_by=admin_id,
            result={"checks_summary": {"passed": 1, "failed": 0}, "diagnostic_mode": False},
            started_at=utcnow() - dt.timedelta(minutes=5), finished_at=utcnow() - dt.timedelta(minutes=4),
        )
        session.add(run)
        session.flush()
        attempt = ValidationAttempt(
            task_id=task.id, revision=1, request_key=f"att-{suffix}", sandbox_id=sbx.id,
            deployment_run_id=run.id, binding={"deploy_mode": "commands", "product_version_id": ver.id,
                                               "artifact_id": art.id, "artifact_sha256": art.sha256,
                                               "recipe_id": recipe.id, "endpoints": [{"port": 8080, "path": "/"}],
                                               "endpoint_policy": "required"},
            state_revision=10, run_generation=1, aggregate_state="WAITING_ACCEPTANCE", current_stage="endpoints",
        )
        session.add(attempt)
        session.flush()
        for st in STAGE_NAMES:
            state = "SUCCEEDED" if st != "checks" else "SUCCEEDED"
            session.add(StageOperation(
                project_id=project_id, attempt_id=attempt.id, stage=st, state=state, progress=100,
                counters={}, error={}, started_at=utcnow() - dt.timedelta(minutes=6), finished_at=utcnow() - dt.timedelta(minutes=4),
            ))
        session.commit()
        return {"task_id": task.id, "attempt_id": attempt.id, "sandbox_id": sbx.id, "run_id": run.id,
                "version_id": ver.id, "artifact_id": art.id, "recipe_id": recipe.id, "product_id": prod.id}


def _add_member(project_id: int, role: str) -> tuple[int, str]:
    from app.models import ProjectMember
    from app.security import hash_password

    username = f"p01-{role}-{uuid.uuid4().hex[:8]}"
    password = "MemberPass-12345"
    with SessionLocal() as session:
        u = User(username=username, display_name=username, role=role, password_hash=hash_password(password))
        session.add(u)
        session.flush()
        session.add(ProjectMember(project_id=project_id, user_id=u.id, role=role))
        session.commit()
        return u.id, username


def _login(client, username: str, password: str = "MemberPass-12345") -> dict:
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def test_stage_transitions_contract_table_enforced():
    assert sc.STAGE_TRANSITIONS["CANCELLED"] == set()
    assert sc.can_transition_stage("PENDING", "RUNNING") is True
    assert sc.can_transition_stage("PENDING", "SUCCEEDED") is False
    assert sc.can_transition_stage("CANCELLED", "RUNNING") is False
    assert sc.can_transition_stage("FAILED", "RUNNING") is True
    assert sc.can_transition_stage("NEEDS_MANUAL_RECOVERY", "RUNNING") is True
    assert sc.can_transition_stage("SUCCEEDED", "RUNNING", stage="checks", allow_recheck=True) is True
    assert sc.can_transition_stage("SUCCEEDED", "RUNNING", stage="endpoints", allow_recheck=True) is True
    assert sc.can_transition_stage("SUCCEEDED", "RUNNING", stage="deploy", allow_recheck=True) is False


def test_state_endpoint_and_workspace_share_single_contract(client, auth, project_id):
    ids = _seed_domain_objects(project_id)
    with SessionLocal() as session:
        from app.models import ApplicationEndpoint

        ep = ApplicationEndpoint(
            project_id=project_id, attempt_id=ids["attempt_id"], sandbox_id=ids["sandbox_id"],
            deployment_run_id=ids["run_id"], name="web", port=8080, path="/", protocol="http",
            probe_status="HTTP_UNHEALTHY", access_state="active",
            probe_detail={"http_status": 500, "health": {"state": "FAIL", "http_status": 500}, "layers": []},
        )
        session.add(ep)
        ep_stage = session.scalar(select(StageOperation).where(
            StageOperation.attempt_id == ids["attempt_id"], StageOperation.stage == "endpoints"))
        ep_stage.state = "FAILED"
        ep_stage.error = {"error_code": "ENDPOINT_NOT_READY", "message": "入口 HTTP 500 未就绪"}
        session.commit()
    r = client.get(f"/api/v1/projects/{project_id}/validation-tasks/{ids['task_id']}/state", headers=auth)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["schema_version"] == "1.0" and body["state_contract_version"] == 1
    assert body["state_revision"] == 10 and body["task_id"] == ids["task_id"] and body["attempt_id"] == ids["attempt_id"]
    # endpoints 探测 HTTP 500 未就绪时不得报告可交付通过或直接可访问
    assert body["aggregate_state"] == "FAILED"
    assert body["endpoint_summary"]["can_access"] is False
    assert body["primary_action"]["id"] not in {"open-application", "open_application"}
    assert body["failure"] and body["failure"]["error_code"] == "ENDPOINT_NOT_READY"
    ws = client.get(f"/api/v1/projects/{project_id}/validation-tasks/{ids['task_id']}/workspace", headers=auth).json()
    assert ws["state"]["aggregate_state"] == "FAILED" and ws["state"]["state_revision"] == body["state_revision"]
    assert ws["available_actions"] == ws["state"]["allowed_actions"]


def test_endpoints_stage_aggregation_rules():
    # 非 Web：允许 SUCCEEDED 但绝不 can_access，不显示打开应用
    st, counters, err, _ = sc.aggregate_endpoint_stage([], policy="none", non_web=True, probe_summaries=[])
    assert st in {"SUCCEEDED", "SKIPPED"} and counters.get("can_access") is False and err == {}
    # 0 个入口但 policy=required -> BLOCKED ENDPOINT_REQUIRED
    st2, c2, e2, _ = sc.aggregate_endpoint_stage([], policy="required", non_web=False, probe_summaries=[])
    assert st2 == "BLOCKED" and e2.get("error_code") == "ENDPOINT_REQUIRED" and c2.get("can_access") is False
    # HTTP 500 / 404 / 未探测 / issue_access 失败均不能 SUCCEEDED
    for ps, access_ready in (
        ({"probe_status": "HTTP_UNHEALTHY", "required": True}, False),
        ({"probe_status": "REACHABLE", "required": True}, False),
        ({"probe_status": "UNKNOWN", "required": True}, False),
        ({"probe_status": "UNREACHABLE", "required": True}, True),
    ):
        st3, c3, e3, _ = sc.aggregate_endpoint_stage(
            [ps], policy="required", non_web=False,
            probe_summaries=[{**ps, "endpoint_id": 1, "access_ready": access_ready}],
        )
        assert st3 == "FAILED" and c3.get("can_access") is False and e3.get("error_code") in {"ENDPOINT_NOT_READY", "ACCESS_ISSUE_FAILED"}
    # 必选全就绪 + 可选失败 -> SUCCEEDED 且 degraded_optional 记录
    summ = [{"endpoint_id": 1, "probe_status": "REACHABLE", "required": True, "access_ready": True},
            {"endpoint_id": 2, "probe_status": "HTTP_UNHEALTHY", "required": False, "access_ready": False}]
    st4, c4, _, _ = sc.aggregate_endpoint_stage(summ, policy="required", non_web=False, probe_summaries=summ)
    assert st4 == "SUCCEEDED" and c4.get("degraded_optional", 0) >= 1


def test_non_web_state_never_promises_direct_access(client, auth, project_id):
    ids = _seed_domain_objects(project_id)
    with SessionLocal() as session:
        task = session.get(ValidationTask, ids["task_id"])
        task.draft = {**(task.draft or {}), "non_web": True, "endpoint_policy": "none", "entrypoints": []}
        att = session.get(ValidationAttempt, ids["attempt_id"])
        att.binding = {**(att.binding or {}), "non_web": True, "endpoint_policy": "none", "endpoints": []}
        ep_row = session.scalar(select(StageOperation).where(
            StageOperation.attempt_id == att.id, StageOperation.stage == "endpoints"))
        ep_row.state = "SUCCEEDED"
        ep_row.counters = {"endpoint_outcome": "NOT_APPLICABLE", "can_access": False}
        session.commit()
    state = client.get(f"/api/v1/projects/{project_id}/validation-tasks/{ids['task_id']}/state", headers=auth).json()
    es = state["endpoint_summary"]
    assert es["no_web"] is True and es["can_access"] is False
    assert state["primary_action"]["id"] not in {"open-application", "open_application"}
    text_blob = str(state["primary_action"]) + str(state["state_label"])
    assert "可直接访问" not in text_blob


def test_unsigned_or_needs_review_never_shows_pass(client, auth, project_id):
    ids = _seed_domain_objects(project_id)
    for sstate in ("UNSIGNED", "NEEDS_REVIEW"):
        with SessionLocal() as session:
            run = session.get(DeploymentRun, ids["run_id"])
            run.signoff_state = sstate
            run.acceptance_signed_at = None
            session.commit()
        state = client.get(f"/api/v1/projects/{project_id}/validation-tasks/{ids['task_id']}/state", headers=auth).json()
        assert state["signoff"]["state"] == sstate
        assert state["business_outcome"] != "PASS"
        assert state["aggregate_state"] in {"WAITING_ACCEPTANCE", "NEEDS_REVIEW"}


def test_actions_acl_idempotency_and_error_codes(client, auth, project_id):
    ids = _seed_domain_objects(project_id)
    url = f"/api/v1/projects/{project_id}/validation-tasks/{ids['task_id']}/actions"

    # 跨项目非成员 -> 404 NOT_FOUND + 拒绝审计
    from app.models import ProjectMember
    from app.security import hash_password

    other_project = client.post("/api/v1/projects", headers=auth,
                                json={"key": f"p01-x-{uuid.uuid4().hex[:8]}", "name": "P01 外部项目"}).json()
    with SessionLocal() as session:
        u = User(username=f"p01-outsider-{uuid.uuid4().hex[:6]}", display_name="外部成员", role="engineer",
                 password_hash=hash_password("MemberPass-12345"))
        session.add(u)
        session.flush()
        session.add(ProjectMember(project_id=other_project["id"], user_id=u.id, role="engineer"))
        session.commit()
        uname = u.username
    outh = _login(client, uname)
    cross = client.post(url, headers=outh, json={"action": "resume", "request_key": "cross-key-123456"})
    assert cross.status_code == 404 and cross.json()["error_code"] == "NOT_FOUND"

    # 项目内 viewer 能力不足 -> 403
    vid, vname = _add_member(project_id, "viewer")
    vh = _login(client, vname)
    forbidden = client.post(url, headers=vh, json={"action": "retry-check", "request_key": "viewer-key-123456"})
    assert forbidden.status_code == 403

    # 非法 request_key -> 422
    bad_key = client.post(url, headers=auth, json={"action": "resume", "request_key": "ab"})
    assert bad_key.status_code == 422

    # 未知 action -> 422 或 400（参数校验拒绝）
    unknown = client.post(url, headers=auth, json={"action": "destroy-everything", "request_key": "valid-key-123456"})
    assert unknown.status_code in {400, 422}

    # 已签验 run 上 retry-check 使 signoff 进入 NEEDS_REVIEW 且同 request_key 幂等
    with SessionLocal() as session:
        run = session.get(DeploymentRun, ids["run_id"])
        run.signoff_state = "SIGNED"
        run.signed_check_generation = 1
        run.acceptance_signed_at = utcnow()
        session.commit()
    r1 = client.post(url, headers=auth, json={"action": "retry-check", "request_key": "recheck-key-0001"})
    assert r1.status_code == 200, r1.text
    j1 = r1.json()
    assert j1["job_id"] and j1.get("duplicate") is False
    r2 = client.post(url, headers=auth, json={"action": "retry-check", "request_key": "recheck-key-0001"})
    assert r2.status_code == 200 and r2.json()["duplicate"] is True and r2.json()["job_id"] == j1["job_id"]
    # 不同 request_key 在活动检查 Job 存在时不得产生第二个活动 Job
    r3 = client.post(url, headers=auth, json={"action": "retry-check", "request_key": "recheck-key-0002"})
    assert r3.status_code == 409 and r3.json()["error_code"] == "ATTEMPT_RUNNING"
    with SessionLocal() as session:
        run = session.get(DeploymentRun, ids["run_id"])
        assert run.check_generation == 2 and run.signoff_state == "NEEDS_REVIEW"
        jobs = session.scalars(select(Job).where(
            Job.project_id == project_id, Job.type == "deployment.checks",
            Job.payload["deployment_run_id"].as_integer() == ids["run_id"],
            Job.status.in_(("QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED")))).all()
        assert len(jobs) == 1
        records = session.scalars(select(TaskActionRecord).where(TaskActionRecord.task_id == ids["task_id"])).all()
        assert len(records) == 1
        audit_denied = session.scalar(select(AuditLog).where(
            AuditLog.action == "security.access_denied", AuditLog.outcome == "DENIED").limit(1))
        assert audit_denied is not None

    # 已安装环境 rerun-install -> 409 RERUN_INSTALL_REQUIRES_NEW_ATTEMPT
    rerun = client.post(url, headers=auth, json={"action": "rerun-install", "request_key": "rerun-key-000001"})
    assert rerun.status_code == 409 and rerun.json()["error_code"] == "RERUN_INSTALL_REQUIRES_NEW_ATTEMPT"

    # expected_state_revision 不符 -> 409 GENERATION_MISMATCH
    stale = client.post(url, headers=auth, json={
        "action": "retry-endpoint", "request_key": "ep-key-00000001", "expected_state_revision": 1})
    assert stale.status_code == 409 and stale.json()["error_code"] == "GENERATION_MISMATCH"


def test_resume_and_cancel_and_manual_recovery_ack(client, auth, project_id):
    ids = _seed_domain_objects(project_id)
    base = f"/api/v1/projects/{project_id}/validation-tasks/{ids['task_id']}"

    # 全部阶段成功且已可验收 -> resume 拒绝 NOTHING_TO_RESUME
    nothing = client.post(f"{base}/actions", headers=auth, json={"action": "resume", "request_key": "resume-key-00001"})
    assert nothing.status_code == 409 and nothing.json()["error_code"] == "NOTHING_TO_RESUME"

    # 注入 NEEDS_MANUAL_RECOVERY -> 未确认拒绝 ACKNOWLEDGE_RECOVERY_REQUIRED，确认后可恢复
    with SessionLocal() as session:
        row = session.scalar(select(StageOperation).where(
            StageOperation.attempt_id == ids["attempt_id"], StageOperation.stage == "deploy"))
        row.state = "NEEDS_MANUAL_RECOVERY"
        row.error = {"error_code": "DEPLOYMENT_RECOVERY_REQUIRED", "message": "部署租约中断，现场未知"}
        att = session.get(ValidationAttempt, ids["attempt_id"])
        att.aggregate_state = "NEEDS_MANUAL_RECOVERY"
        session.commit()
    need_ack = client.post(f"{base}/actions", headers=auth, json={"action": "resume", "request_key": "resume-key-00002"})
    assert need_ack.status_code == 409 and need_ack.json()["error_code"] == "ACKNOWLEDGE_RECOVERY_REQUIRED"
    resumed = client.post(f"{base}/actions", headers=auth, json={
        "action": "resume", "request_key": "resume-key-00002", "acknowledge_recovery": True})
    assert resumed.status_code == 200, resumed.text
    rj = resumed.json()
    assert rj["job_id"] and rj.get("attempt_id") == ids["attempt_id"]
    with SessionLocal() as session:
        stage = session.scalar(select(StageOperation).where(
            StageOperation.attempt_id == ids["attempt_id"], StageOperation.stage == "deploy"))
        assert stage.state in {"RUNNING", "PENDING"}
        assert not (stage.state == "SUCCEEDED")

    # 取消当前动作 -> 活动 Job 收到取消或立即取消，阶段进入 CANCELLED，aggregate_state 为 CANCELLED
    cancelled = client.post(f"{base}/actions", headers=auth, json={"action": "cancel", "request_key": "cancel-key-000001"})
    assert cancelled.status_code == 200, cancelled.text
    st = client.get(f"{base}/state", headers=auth).json()
    assert st["aggregate_state"] == "CANCELLED"
    with SessionLocal() as session:
        job = session.get(Job, rj["job_id"])
        assert job.status in {"CANCELLED", "CANCEL_REQUESTED"} or job.cancel_requested is True


def test_concurrent_new_attempt_distinct_keys_creates_only_one_attempt(client, auth, project_id, _cleanup_global_nodes):
    platform = _seed_platform(project_id, _cleanup_global_nodes)
    # 构造可通过预检的真实 docker_compose 草稿（复用 V3 已验证的最小包结构）
    from app.models import Customer, EnvironmentFact, EnvironmentProfile, EnvironmentSnapshot

    suffix = uuid.uuid4().hex[:8]
    facts = [
        ("cpu.arch", "x86_64", "string"), ("os.id", "ubuntu", "string"), ("os.version_id", "22.04", "version"),
        ("os.kernel_release", "5.15.0-91-generic", "string"), ("lib.glibc", "2.35", "version"),
        ("container.docker.present", True, "boolean"), ("container.docker.version", "24.0.7", "version"),
        ("container.docker.cgroup_driver", "systemd", "string"), ("os.package_manager", "dpkg/apt", "string"),
        ("os.cgroup_mode", "v2", "string"), ("os.cgroup_driver", "systemd", "string"),
        ("security.selinux", "not-installed", "string"), ("security.apparmor", "enabled", "string"),
        ("security.sudo_available", True, "boolean"), ("param.timezone", "Asia/Shanghai", "string"),
    ]
    with SessionLocal() as session:
        cust = Customer(project_id=project_id, name=f"客户-{suffix}")
        session.add(cust)
        session.flush()
        prof = EnvironmentProfile(project_id=project_id, customer_id=cust.id, host_alias=f"h-{suffix}")
        session.add(prof)
        session.flush()
        snap = EnvironmentSnapshot(
            project_id=project_id, profile_id=prof.id, report_id=f"p01-{suffix}", collected_at=utcnow(),
            source="collector", origin="customer", anonymous_host_alias=f"h-{suffix}",
            raw_sha256=hashlib.sha256(suffix.encode()).hexdigest(), summary={}, warnings=[], facts=[],
        )
        session.add(snap)
        session.flush()
        for k, v, kind in facts:
            session.add(EnvironmentFact(project_id=project_id, snapshot_id=snap.id, fact_key=k, value=v,
                                        value_type=kind, status="COLLECTED", scope="host", subject_id="", source="test"))
        compose = b'services:\n  web:\n    image: demo/web:2.1\n    ports:\n      - "8080:8080"\n'
        c_rel = f"p01/{suffix}-compose.yaml"
        storage.write_bytes(c_rel, compose)
        with tempfile.NamedTemporaryFile(suffix=".yaml", delete=False) as tf:
            tf.write(compose)
            c_tmp = tf.name
        try:
            c_analysis = analyze_file(c_tmp, "compose", "compose.yaml")
        finally:
            Path(c_tmp).unlink(missing_ok=True)
        c_art = Artifact(project_id=project_id, name="compose.yaml", kind="compose", deployment_mode="docker",
                         size_bytes=len(compose), sha256=hashlib.sha256(compose).hexdigest(), storage_path=c_rel,
                         state="READY", analysis=c_analysis)
        session.add(c_art)
        img_analysis = {"status": "OK", "architecture": "x86_64", "architectures": ["x86_64"], "os": "linux",
                        "details": {"format": "docker-archive"}, "errors": [], "warnings": [],
                        "safety": {"safe_to_deploy": True, "violations": [], "entries": 1, "expanded_bytes": 10}}
        i_content = f"fake-img-{suffix}".encode()
        i_rel = f"p01/{suffix}-web.tar"
        storage.write_bytes(i_rel, i_content)
        i_art = Artifact(project_id=project_id, name="web.tar", kind="docker-archive", deployment_mode="docker",
                         size_bytes=len(i_content), sha256=hashlib.sha256(i_content).hexdigest(), storage_path=i_rel,
                         state="READY", analysis=img_analysis)
        session.add_all([c_art, i_art])
        session.flush()
        session.commit()
        c_id, i_id, snap_id = c_art.id, i_art.id, snap.id

    b_resp = client.post(f"/api/v1/projects/{project_id}/delivery-bundles", headers=auth, json={
        "name": f"p01-bundle-{suffix}", "product_name": f"P01并发产品-{suffix}", "version_name": "2.1",
        "files": [{"artifact_id": c_id}, {"artifact_id": i_id}],
    })
    assert b_resp.status_code == 201, b_resp.text
    bundle_id = b_resp.json()["id"]
    draft = {"snapshot_id": snap_id, "bundle_id": bundle_id, "deploy_mode": "docker_compose",
             "compose_file": "compose.yaml", "template_id": platform["template_id"], "node_id": platform["node_id"],
             "entrypoints": [{"name": "web", "port": 8080, "protocol": "http", "path": "/", "required": True}]}
    t_resp = client.post(f"/api/v1/projects/{project_id}/validation-tasks", headers=auth, json={
        "title": f"P01 并发新建尝试 {suffix}", "request_key": f"conc-{suffix}", "mode": "standard", "draft": draft})
    assert t_resp.status_code == 201, t_resp.text
    task_id = t_resp.json()["id"]
    pf = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{task_id}/preflight", headers=auth, json={}).json()
    assert pf["ready"] is True, pf.get("blockers")

    # 同键并发/串行 new-attempt：只产生一个 attempt 与一个编排 Job
    rk = f"newatt-{uuid.uuid4().hex[:12]}"
    first = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{task_id}/actions", headers=auth,
                        json={"action": "new-attempt", "request_key": rk, "draft_revision": t_resp.json()["draft_revision"]})
    assert first.status_code == 200, first.text
    second = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{task_id}/actions", headers=auth,
                         json={"action": "new-attempt", "request_key": rk, "draft_revision": t_resp.json()["draft_revision"]})
    assert second.status_code == 200 and second.json()["duplicate"] is True
    assert second.json()["attempt_id"] == first.json()["attempt_id"]
    assert second.json()["job_id"] == first.json()["job_id"]

    # 上一个 attempt 活动 Job 未结束时，8 个不同 request_key 并发 new-attempt 全部被拒（不产生新尝试）
    outcomes: list[tuple[int, str]] = []
    lock = threading.Lock()
    base_url = f"/api/v1/projects/{project_id}/validation-tasks/{task_id}/actions"

    def worker_call(idx: int) -> None:
        from fastapi.testclient import TestClient
        from app.main import app

        with TestClient(app) as local_client:
            r = local_client.post(base_url, headers=auth, json={
                "action": "new-attempt", "request_key": f"race-key-{uuid.uuid4().hex[:16]}-{idx}"})
            with lock:
                outcomes.append((r.status_code, r.json().get("error_code", "")))

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker_call, range(8)))
    assert all(code == 409 and ec == "ATTEMPT_RUNNING" for code, ec in outcomes), outcomes

    with SessionLocal() as session:
        attempts = session.scalars(select(ValidationAttempt).where(ValidationAttempt.task_id == task_id)).all()
        assert len(attempts) == 1, f"并发重复动作产生了多个尝试: {len(attempts)}"
        active_jobs = session.scalars(select(Job).where(
            Job.type == "validation.orchestrate", Job.project_id == project_id,
            Job.status.in_(("QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED")))).all()
        orch_for_task = [j for j in active_jobs if (j.payload or {}).get("attempt_id") == attempts[0].id]
        assert len(orch_for_task) == 1


def test_service_level_row_lock_serializes_concurrent_actions(client, auth, project_id):
    """直接服务层多线程独立 Session 并发 retry-check：行锁下仅 1 个成功入队，其余 409，无重复 Job 与代次膨胀。"""
    from app.workbench import actions as action_svc

    ids = _seed_domain_objects(project_id)
    barrier = threading.Barrier(6)

    def run_one(idx: int) -> tuple[bool, str]:
        barrier.wait(timeout=10)
        with SessionLocal() as session:
            user = session.get(User, _admin_id())
            try:
                action_svc.execute_task_action(
                    session, project_id, ids["task_id"], user,
                    {"action": "retry-check", "request_key": f"svc-rc-key-{uuid.uuid4().hex[:12]}-{idx}"},
                )
                session.commit()
                return True, ""
            except ApiError as exc:
                session.rollback()
                return False, f"{exc.status_code}:{exc.error_code}"

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(run_one, range(6)))
    ok_count = sum(1 for ok, _ in results if ok)
    assert ok_count == 1, f"并发 retry-check 应恰好 1 个成功: {results}"
    for ok, err in results:
        if not ok:
            assert err.startswith("409:"), err
    with SessionLocal() as session:
        active_jobs = session.scalars(select(Job).where(
            Job.project_id == project_id, Job.type == "deployment.checks",
            Job.payload["deployment_run_id"].as_integer() == ids["run_id"],
            Job.status.in_(("QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED")))).all()
        assert len(active_jobs) == 1
        recs = session.query(TaskActionRecord).filter_by(task_id=ids["task_id"], action="retry-check").all()
        assert len(recs) == 1
        run = session.get(DeploymentRun, ids["run_id"])
        assert run.check_generation == 2


def test_retry_endpoint_only_reprobes_without_reinstall(client, auth, project_id, monkeypatch):
    ids = _seed_domain_objects(project_id)
    with SessionLocal() as session:
        from app.models import ApplicationEndpoint

        ep = ApplicationEndpoint(
            project_id=project_id, attempt_id=ids["attempt_id"], sandbox_id=ids["sandbox_id"],
            name="web", port=8080, path="/", protocol="http", probe_status="HTTP_UNHEALTHY", access_state="pending",
        )
        session.add(ep)
        ep_stage = session.scalar(select(StageOperation).where(
            StageOperation.attempt_id == ids["attempt_id"], StageOperation.stage == "endpoints"))
        ep_stage.state = "FAILED"
        ep_stage.error = {"error_code": "ENDPOINT_NOT_READY", "message": "入口未就绪"}
        session.commit()
        ep_id = ep.id

    from app.workbench import endpoints as ep_svc

    def fake_probe(session, endpoint):
        endpoint.probe_status = "REACHABLE"
        endpoint.probe_detail = {"http_status": 200, "health": {"state": "PASS", "http_status": 200},
                                 "layers": [{"layer": "guest_http", "status": "PASS", "http_status": 200}]}
        return endpoint.probe_detail

    with SessionLocal() as session:
        deploy_jobs_before = session.query(Job).filter_by(project_id=project_id, type="deployment.execute").count()
    monkeypatch.setattr(ep_svc, "probe_endpoint", fake_probe)
    monkeypatch.setattr(ep_svc, "issue_access", lambda session, endpoint, user, **kw: {"url": "http://stable.local/", "mode": "origin"})
    url = f"/api/v1/projects/{project_id}/validation-tasks/{ids['task_id']}/actions"
    r = client.post(url, headers=auth, json={"action": "retry-endpoint", "request_key": "ep-retry-key-0001"})
    assert r.status_code == 200, r.text
    with SessionLocal() as session:
        ep_stage = session.scalar(select(StageOperation).where(
            StageOperation.attempt_id == ids["attempt_id"], StageOperation.stage == "endpoints"))
        assert ep_stage.state == "SUCCEEDED"
        runs_count = session.query(DeploymentRun).filter_by(id=ids["run_id"]).count()
        assert runs_count == 1
        deploy_jobs_after = session.query(Job).filter_by(project_id=project_id, type="deployment.execute").count()
        assert deploy_jobs_after == deploy_jobs_before, "retry-endpoint 不得新建部署 Job"
        assert session.get(__import__("app.models", fromlist=["ApplicationEndpoint"]).ApplicationEndpoint, ep_id).probe_status == "REACHABLE"


def test_reconcile_stuck_attempt_states_worker_hook(client, auth, project_id):
    ids = _seed_domain_objects(project_id)
    with SessionLocal() as session:
        job = Job(project_id=project_id, type="validation.orchestrate", status="FAILED", payload={}, result={}, error={},
                  created_by=_admin_id(), finished_at=utcnow() - dt.timedelta(minutes=10),
                  started_at=utcnow() - dt.timedelta(minutes=11))
        session.add(job)
        session.flush()
        att = session.get(ValidationAttempt, ids["attempt_id"])
        att.sandbox_job_id = job.id
        att.aggregate_state = "RUNNING"
        att.state_revision = 50
        stage = session.scalar(select(StageOperation).where(
            StageOperation.attempt_id == att.id, StageOperation.stage == "deploy"))
        stage.state = "RUNNING"
        stage.job_id = job.id
        stage.started_at = utcnow() - dt.timedelta(minutes=10)
        session.commit()

    with SessionLocal() as session:
        before_jobs = session.query(Job).filter_by(project_id=project_id, type="validation.orchestrate").count()
    # worker.py 无参调用形式
    summary = sc.reconcile_stuck_attempt_states()
    assert summary.get("reconciled", 0) >= 1
    with SessionLocal() as session:
        stage = session.scalar(select(StageOperation).where(
            StageOperation.attempt_id == ids["attempt_id"], StageOperation.stage == "deploy"))
        assert stage.state == "NEEDS_MANUAL_RECOVERY", stage.state
        att = session.get(ValidationAttempt, ids["attempt_id"])
        assert att.aggregate_state == "NEEDS_MANUAL_RECOVERY" and att.state_revision > 50
        after_jobs = session.query(Job).filter_by(project_id=project_id, type="validation.orchestrate").count()
        assert after_jobs == before_jobs, "reconcile 不得新建编排 Job"


def test_report_rows_immutable_on_recheck_action(client, auth, project_id):
    ids = _seed_domain_objects(project_id)
    with SessionLocal() as session:
        rep = Report(project_id=project_id, deployment_run_id=ids["run_id"], version=1, title="历史报告",
                     verdict="PASS_IN_SCOPE", path="", sha256="a" * 64, content={"check_generation": 1}, created_by=_admin_id())
        session.add(rep)
        run = session.get(DeploymentRun, ids["run_id"])
        run.signoff_state = "SIGNED"
        run.signed_check_generation = 1
        run.acceptance_signed_at = utcnow()
        session.commit()
        rep_id = rep.id
    r = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{ids['task_id']}/actions", headers=auth,
                    json={"action": "retry-check", "request_key": "hist-check-key-01"})
    assert r.status_code == 200, r.text
    with SessionLocal() as session:
        rep = session.get(Report, rep_id)
        assert rep.verdict == "PASS_IN_SCOPE" and rep.content == {"check_generation": 1} and rep.version == 1
        state = sc.compute_workspace_state(session, project_id, session.get(ValidationTask, ids["task_id"]))
        assert state["business_outcome"] != "PASS"
