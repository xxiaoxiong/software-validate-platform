"""任务统一幂等动作服务（A04/A05/A06/A09）：SELECT FOR UPDATE 任务行锁 + task_action_records 幂等。

所有动作串行在任务行锁内判定：
- 相同 (task_id, action, request_key) 直接重放原响应（duplicate=True），不新建 Job、不递增代次；
- 不同 request_key 但已有活动 Job -> 409 ATTEMPT_RUNNING；
- expected_state_revision 落后 -> 409 GENERATION_MISMATCH；
- Job 幂等键绑定服务端 run_generation / check_generation，与用户 request_key 解耦。
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record_access_denied, record_audit
from app.deps import ensure_project_access, ensure_project_capability
from app.diagnostics.emit import emit_event
from app.errors import ApiError
from app.execution.recheck import enqueue_checks_recheck
from app.jobs.queue import append_event
from app.models import (
    ApplicationEndpoint,
    DeploymentRecipe,
    DeploymentRun,
    Job,
    ManualInstallationSession,
    StageOperation,
    TaskActionRecord,
    User,
    ValidationAttempt,
    ValidationTask,
    utcnow,
)
from app.workbench import endpoints as endpoint_service
from app.workbench import orchestrator as orch_service
from app.workbench.state_contract import (
    active_jobs_for_attempt,
    aggregate_endpoint_stage,
    refresh_attempt_aggregate,
    transition_stage_row,
)

ACTION_NAMES = frozenset({
    "orchestrate", "resume", "retry-check", "retry-endpoint", "rerun-install", "new-attempt", "cancel",
})
_REQUEST_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def _current_attempt(session: Session, task: ValidationTask) -> ValidationAttempt | None:
    if not task.revision:
        return None
    return session.scalar(select(ValidationAttempt).where(
        ValidationAttempt.task_id == task.id, ValidationAttempt.revision == task.revision))


def _run_action_dispatch(
    session: Session,
    project_id: int,
    task: ValidationTask,
    user: User,
    action: str,
    request_key: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    attempt = _current_attempt(session, task)

    # rerun-install 非幂等防线优先判定（即使当前已有复检 Job 在跑，也必须明确指引新建干净尝试）
    if action == "rerun-install":
        deploy_row = None
        if attempt is not None:
            deploy_row = session.scalar(select(StageOperation).where(
                StageOperation.attempt_id == attempt.id, StageOperation.stage == "deploy"))
        installed_or_started = bool(
            (attempt is not None and attempt.deployment_run_id is not None)
            or (deploy_row is not None and deploy_row.state in {"RUNNING", "SUCCEEDED", "FAILED", "BLOCKED", "WAITING_MANUAL", "NEEDS_MANUAL_RECOVERY"})
        )
        if installed_or_started:
            raise ApiError(
                "RERUN_INSTALL_REQUIRES_NEW_ATTEMPT",
                "当前环境已进入或完成非幂等安装，禁止在脏环境盲目重跑安装；请使用 new-attempt 新建干净 Guest 重放",
                status_code=409,
                details={"suggested_action": "new-attempt", "attempt_id": attempt.id if attempt else None},
            )

    # 活动 Job 检查（除 cancel 外）：不同 request_key 并发到达只允许一个活动执行
    if action != "cancel":
        active = active_jobs_for_attempt(session, attempt) if attempt is not None else []
        if action == "resume" and attempt is not None:
            # resume 自身的幂等重放已在上方 TaskActionRecord 命中；这里拦截其他未结束活动 Job
            pass
        if active:
            ids = [int(j.id) for j in active]
            raise ApiError(
                "ATTEMPT_RUNNING",
                "当前尝试仍有后台任务正在执行，请勿重复提交或等待完成/取消后再操作",
                status_code=409,
                details={"job_ids": ids, "active_job_ids": ids},
            )

    if action == "orchestrate":
        orch_payload = {
            k: payload.get(k) for k in ("draft_revision", "template_id", "node_id", "ttl_hours", "diagnostic", "confirm_note")
            if payload.get(k) is not None
        }
        orch_payload["request_key"] = request_key
        orch_payload["acknowledge_risks"] = bool(payload.get("acknowledge_risks", False))
        res = orch_service.orchestrate_task(session, project_id, task, user, orch_payload, commit=False)
        new_attempt = session.get(ValidationAttempt, int(res["attempt_id"]))
        if new_attempt is not None:
            new_attempt.aggregate_state = "QUEUED"
            new_attempt.current_stage = new_attempt.current_stage or "precheck"
            new_attempt.state_revision = int(new_attempt.state_revision or 1) + 1
            new_attempt.last_transition_at = utcnow()
            session.flush()
        return {
            "action": action,
            "attempt_id": int(res["attempt_id"]),
            "revision": int(res["revision"]),
            "job_id": int(res["job_id"]) if res.get("job_id") else None,
            "run_generation": int(new_attempt.run_generation or 1) if new_attempt else 1,
            "duplicate": bool(res.get("duplicate", False)),
        }

    if action == "new-attempt":
        draft = dict(task.draft or {})
        explicit_recipe_id = payload.get("recipe_id")
        chosen_recipe = None
        if explicit_recipe_id:
            chosen_recipe = session.get(DeploymentRecipe, int(explicit_recipe_id))
            if chosen_recipe is None or chosen_recipe.project_id != project_id:
                raise ApiError("NOT_FOUND", "所选部署配方不存在", status_code=404)
            if chosen_recipe.state != "published":
                raise ApiError("RECIPE_NOT_PUBLISHED", "所选部署配方尚未发布", status_code=409)
        else:
            converted = session.scalar(
                select(ManualInstallationSession)
                .where(
                    ManualInstallationSession.attempt_id.in_(
                        select(ValidationAttempt.id).where(ValidationAttempt.task_id == task.id)
                    ),
                    ManualInstallationSession.state == "CONVERTED",
                )
                .order_by(ManualInstallationSession.id.desc())
                .limit(1)
            )
            conv_recipe_id = (converted.conclusion or {}).get("recipe_id") if converted else None
            if conv_recipe_id:
                cand = session.get(DeploymentRecipe, int(conv_recipe_id))
                if cand is not None and cand.project_id == project_id and cand.state == "published":
                    chosen_recipe = cand

        if chosen_recipe is not None and (explicit_recipe_id or draft.get("deploy_mode") == "manual" or task.mode == "explore"):
            strategy = str((chosen_recipe.spec or {}).get("install_strategy") or "")
            derived_mode = "docker_compose" if chosen_recipe.mode == "docker" else ("script" if strategy == "script" else "commands")
            draft["recipe_id"] = chosen_recipe.id
            draft["deploy_mode"] = derived_mode
            draft["diagnostic"] = False
            if task.mode == "explore":
                task.mode = "standard"

        for field in ("template_id", "node_id", "ttl_hours", "snapshot_id", "entrypoints", "commands", "checks", "deploy_mode"):
            if payload.get(field) is not None:
                if field == "deploy_mode" and chosen_recipe is not None and not payload.get("deploy_mode"):
                    continue
                draft[field] = payload[field]
        if chosen_recipe is not None and draft.get("deploy_mode") != "manual" and not explicit_recipe_id and "deploy_mode" not in payload:
            draft["diagnostic"] = False

        if draft != (task.draft or {}):
            task.draft = draft
            task.draft_revision = int(task.draft_revision or 0) + 1
            task.draft_updated_at = utcnow()
            session.flush()

        internal_attempt_key = hashlib.sha256(f"new-attempt:{task.id}:{request_key}".encode()).hexdigest()
        orch_payload: dict[str, Any] = {
            "request_key": internal_attempt_key,
            "draft_revision": task.draft_revision,
            "confirm_note": str(payload.get("confirm_note") or "新建独立尝试在干净 Guest 重放")[:2000],
            "acknowledge_risks": bool(payload.get("acknowledge_risks", True)),
        }
        for field in ("template_id", "node_id", "ttl_hours", "diagnostic"):
            if payload.get(field) is not None and field != "diagnostic":
                orch_payload[field] = payload[field]
        res = orch_service.orchestrate_task(session, project_id, task, user, orch_payload, commit=False)
        new_attempt = session.get(ValidationAttempt, int(res["attempt_id"]))
        if new_attempt is not None:
            new_attempt.aggregate_state = "QUEUED"
            new_attempt.current_stage = new_attempt.current_stage or "precheck"
            new_attempt.state_revision = int(new_attempt.state_revision or 1) + 1
            new_attempt.last_transition_at = utcnow()
            session.flush()
        return {
            "action": action,
            "attempt_id": int(res["attempt_id"]),
            "revision": int(res["revision"]),
            "job_id": int(res["job_id"]) if res.get("job_id") else None,
            "run_generation": int(new_attempt.run_generation or 1) if new_attempt else 1,
            "duplicate": bool(res.get("duplicate", False)),
        }

    if action == "resume":
        res = orch_service.enqueue_resume_orchestration(
            session, project_id, task, user, request_key,
            acknowledge_recovery=bool(payload.get("acknowledge_recovery", False)),
            commit=False,
        )
        return {**res, "action": "resume", "duplicate": False}

    if action == "retry-check":
        if attempt is None or not attempt.deployment_run_id:
            raise ApiError("NOT_READY", "当前尝试尚未产生部署运行，无法执行检查复检", status_code=409)
        run = session.get(DeploymentRun, attempt.deployment_run_id, with_for_update=True)
        if run is None or run.project_id != project_id:
            raise ApiError("NOT_FOUND", "部署运行不存在", status_code=404)
        res = enqueue_checks_recheck(session, project_id, run, user, request_key)
        next_gen = int(res["generation"])
        job_id = int(res["job_id"])
        linked_attempts = session.scalars(
            select(ValidationAttempt).join(ValidationTask, ValidationTask.id == ValidationAttempt.task_id)
            .where(ValidationAttempt.deployment_run_id == run.id, ValidationTask.project_id == project_id)
        ).all()
        for att_row in linked_attempts:
            st_row = session.scalar(select(StageOperation).where(
                StageOperation.attempt_id == att_row.id, StageOperation.stage == "checks").with_for_update())
            if st_row is None:
                continue
            st_row.job_id = job_id
            transition_stage_row(
                session, st_row, "RUNNING",
                message=f"已按新检查代次 g{next_gen} 入队复检（不重新安装部署）",
                progress=10, error={}, allow_recheck=True, task_id=att_row.task_id,
                counters={"generation": next_gen, "queued_check_generation": next_gen, "recheck": True},
                hint="正在执行新代次自动检查；完成后同步当前代次签验状态",
            )
            att_row.state_revision = int(att_row.state_revision or 1) + 1
            att_row.last_transition_at = utcnow()
            if att_row.aggregate_state not in {"CANCELLED"}:
                att_row.aggregate_state = "RUNNING"
        session.flush()
        run_row = session.get(DeploymentRun, run.id, populate_existing=True)
        return {
            "action": action,
            "attempt_id": attempt.id,
            "run_id": run.id,
            "job_id": job_id,
            "generation": next_gen,
            "check_generation": run_row.check_generation if run_row else next_gen,
            "signoff_state": (run_row.signoff_state if run_row else None) or "UNSIGNED",
            "duplicate": False,
        }

    if action == "retry-endpoint":
        if attempt is None:
            raise ApiError("NO_ATTEMPT", "当前任务尚无验证尝试", status_code=409)
        cond = ApplicationEndpoint.attempt_id == attempt.id
        if attempt.sandbox_id:
            cond = cond | (ApplicationEndpoint.sandbox_id == attempt.sandbox_id)
        q = select(ApplicationEndpoint).where(cond, ApplicationEndpoint.project_id == project_id).order_by(ApplicationEndpoint.id)
        target_id = payload.get("endpoint_id")
        if target_id:
            q = q.where(ApplicationEndpoint.id == int(target_id))
        eps = list(session.scalars(q).all())
        if target_id and not eps:
            raise ApiError("NOT_FOUND", "指定应用入口不存在或不属于当前尝试", status_code=404)
        non_web = bool((attempt.binding or {}).get("non_web", (task.draft or {}).get("non_web", False)))
        policy = (attempt.binding or {}).get("endpoint_policy") or (task.draft or {}).get("endpoint_policy") or "required"
        if non_web:
            policy = "none"
        ep_stage_row = session.scalar(select(StageOperation).where(
            StageOperation.attempt_id == attempt.id, StageOperation.stage == "endpoints").with_for_update())
        if ep_stage_row is not None and ep_stage_row.state != "RUNNING" and ep_stage_row.state != "CANCELLED":
            transition_stage_row(session, ep_stage_row, "RUNNING", allow_recheck=True, message="正在重新探测应用入口", task_id=task.id)

        summaries: list[dict[str, Any]] = []
        for ep in eps:
            endpoint_service.probe_endpoint(session, ep)
            access_ready = False
            access_err = ""
            if policy != "none" and ep.entry_kind != "non_web" and ep.probe_status == "REACHABLE":
                try:
                    endpoint_service.issue_access(session, ep, user, commit=False)
                    access_ready = True
                except ApiError as exc:
                    access_err = exc.message[:300]
                    ep.probe_detail = {**(ep.probe_detail or {}), "access_error": access_err}
            summaries.append({
                "endpoint_id": ep.id, "name": ep.name, "port": ep.port, "path": ep.path,
                "probe_status": ep.probe_status, "required": bool(ep.required),
                "access_ready": access_ready, "access_error": access_err,
                "entry_ready": ep.probe_status == "REACHABLE" and not access_err,
            })
        stage_state, counters, error, hint = aggregate_endpoint_stage(
            eps, policy=policy, non_web=non_web or policy == "none", probe_summaries=summaries,
        )
        if ep_stage_row is not None:
            transition_stage_row(
                session, ep_stage_row, stage_state, allow_recheck=True,
                progress=100 if stage_state in {"SUCCEEDED", "FAILED", "BLOCKED"} else ep_stage_row.progress,
                counters=counters, error=error, hint=hint, task_id=task.id,
            )
        refreshed = refresh_attempt_aggregate(session, attempt, force_bump=True)
        emit_event(
            "endpoint.probe.finished", f"入口重新探测完成：{stage_state}",
            session=session, category="timeline", source="api", origin="domain",
            outcome="SUCCEEDED" if stage_state == "SUCCEEDED" else ("BLOCKED" if stage_state == "BLOCKED" else "FAILED"),
            error_code=str(error.get("error_code") or ""), project_id=project_id, task_id=task.id,
            attempt_id=attempt.id, stage="endpoints",
            dedupe_key=f"retry-endpoint:{attempt.id}:{attempt.state_revision}:{utcnow().timestamp():.6f}",
            attributes={"endpoint_stage": stage_state, "total": len(summaries)},
        )
        session.flush()
        return {
            "action": action,
            "attempt_id": attempt.id,
            "job_id": None,
            "endpoints": summaries,
            "endpoint_stage": stage_state,
            "endpoint_summary": refreshed.get("endpoint_summary", {}),
            "state_revision": refreshed.get("state_revision", attempt.state_revision),
            "duplicate": False,
        }

    if action == "cancel":
        active = active_jobs_for_attempt(session, attempt) if attempt is not None else []
        cancelled_ids: list[int] = []
        now = utcnow()
        for job in active:
            jrow = session.get(Job, job.id, with_for_update=True) or job
            if jrow.status not in {"QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED"}:
                continue
            jrow.cancel_requested = True
            if jrow.status == "QUEUED":
                jrow.status = "CANCELLED"
                jrow.finished_at = now
                jrow.lease_expires_at = None
            else:
                jrow.status = "CANCEL_REQUESTED"
            append_event(session, jrow, "cancel", "用户通过统一任务动作请求取消执行")
            cancelled_ids.append(int(jrow.id))
        if attempt is not None:
            rows = session.scalars(select(StageOperation).where(
                StageOperation.attempt_id == attempt.id,
                StageOperation.state.in_(("PENDING", "RUNNING")),
            )).all()
            for st_row in rows:
                transition_stage_row(
                    session, st_row, "CANCELLED", message="用户取消验证，后续阶段不再执行",
                    error={"error_code": "CANCELLED", "message": "用户取消"},
                    hint="需要继续验证时请新建尝试（new-attempt），历史尝试记录与证据保留",
                    task_id=task.id,
                )
            attempt.aggregate_state = "CANCELLED"
            attempt.state_revision = int(attempt.state_revision or 1) + 1
            attempt.last_transition_at = now
            session.flush()
        return {
            "action": action,
            "attempt_id": attempt.id if attempt else None,
            "job_id": cancelled_ids[0] if cancelled_ids else None,
            "job_ids": cancelled_ids,
            "cancelled_jobs": cancelled_ids,
            "state": "CANCELLED" if attempt else "DRAFT",
            "duplicate": False,
        }

    raise ApiError("INVALID_REQUEST", f"不支持的验证动作: {action}", status_code=422)


def execute_task_action(
    session: Session,
    project_id: int,
    task_id: int,
    user: User,
    payload: dict[str, Any],
    *,
    ip: str = "",
) -> dict[str, Any]:
    action = str((payload or {}).get("action") or "").strip()
    if action not in ACTION_NAMES:
        raise ApiError("INVALID_REQUEST", f"不支持的验证动作: {action or '(空)'}", status_code=422,
                       details={"allowed": sorted(ACTION_NAMES)})
    request_key = str((payload or {}).get("request_key") or (payload or {}).get("idempotency_key") or "").strip()
    if not _REQUEST_KEY_RE.fullmatch(request_key):
        raise ApiError("INVALID_REQUEST", "request_key 必须为 8–64 位字母、数字、下划线或连字符", status_code=422)

    ensure_project_access(session, user, project_id)
    ensure_project_capability(session, user, project_id, "validation.run")

    try:
        task = session.get(ValidationTask, task_id, with_for_update=True, populate_existing=True)
        if task is None or task.project_id != project_id:
            record_access_denied(project_id=project_id, user=user, resource="validation_task_action", cross_project=True)
            raise ApiError("NOT_FOUND", "验证任务不存在", status_code=404)

        # 任务行锁后读取动作幂等记录（READ COMMITTED 下可看到前一持锁者刚提交的记录）
        existing = session.scalar(select(TaskActionRecord).where(
            TaskActionRecord.task_id == task.id,
            TaskActionRecord.action == action,
            TaskActionRecord.request_key == request_key,
        ))
        if existing is not None:
            resp = {**(existing.response or {}), "duplicate": True, "idempotent_replay": True}
            emit_event(
                "idempotency.replay", f"任务动作 {action} 命中幂等记录，返回原执行结果",
                session=session, category="timeline", source="api", origin="domain", outcome="SUCCEEDED",
                project_id=project_id, task_id=task.id, attempt_id=existing.attempt_id, job_id=existing.job_id,
                action=action, dedupe_key=f"action-replay:{existing.id}:{utcnow().timestamp():.6f}",
                attributes={"action": action, "task_action_record_id": int(existing.id)},
            )
            session.commit()
            return resp

        if payload.get("expected_state_revision") is not None:
            cur_attempt = _current_attempt(session, task)
            cur_rev = int(cur_attempt.state_revision or 1) if cur_attempt else 0
            exp_rev = int(payload["expected_state_revision"])
            if exp_rev != cur_rev:
                raise ApiError(
                    "GENERATION_MISMATCH", f"任务状态已变化（当前版本 {cur_rev}，期望 {exp_rev}），请刷新后重试",
                    status_code=409,
                    details={"expected_state_revision": exp_rev, "state_revision": cur_rev},
                )

        if action == "resume" and (task.draft or {}).get("deploy_mode") == "manual":
            # 手工安装中的复检由 manual-sessions/verify 驱动；仅允许恢复非手工等待的异常中断
            pass

        resp = _run_action_dispatch(session, project_id, task, user, action, request_key, payload)
        rec = TaskActionRecord(
            project_id=project_id, task_id=task.id,
            attempt_id=resp.get("attempt_id") if isinstance(resp.get("attempt_id"), int) else None,
            action=action, request_key=request_key,
            run_generation=int(resp.get("run_generation") or 1),
            job_id=int(resp["job_id"]) if resp.get("job_id") else None,
            response=dict(resp),
        )
        session.add(rec)
        session.flush()
        record_audit(
            session, action="task.action", user=user, project_id=project_id,
            object_type="validation_task", object_id=task.id,
            task_id=task.id, attempt_id=rec.attempt_id, job_id=rec.job_id, stage="orchestrate",
            detail={"action": action, "request_key": request_key, "duplicate": False},
        )
        emit_event(
            "task.action", f"已受理任务动作 {action}",
            session=session, category="timeline", source="api", origin="domain", outcome="SUCCEEDED",
            project_id=project_id, task_id=task.id, attempt_id=rec.attempt_id, job_id=rec.job_id, action=action,
            object_type="validation_task", object_id=str(task.id),
            dedupe_key=f"task-action-record:{rec.id}",
            attributes={"action": action, "request_key": request_key, "run_generation": rec.run_generation},
        )
        session.commit()
        return dict(resp)
    except IntegrityError as exc:
        session.rollback()
        raise ApiError("ATTEMPT_RUNNING", "并发请求已产生执行记录，请刷新状态后查看", status_code=409) from exc
    except ApiError:
        session.rollback()
        raise
