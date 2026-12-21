"""Verify a registered base image by booting and collecting a disposable Guest."""
from __future__ import annotations

import datetime as dt
from pathlib import PurePosixPath

from sqlalchemy import select

from app.audit import record_audit
from app.compatibility.cpu import normalize_arch
from app.db import SessionLocal
from app.errors import ApiError
from app.execution.runner import guard_job
from app.jobs.queue import append_event
from app.models import EnvironmentFact, EnvironmentSnapshot, ExecutionNode, Job, OSImage, Sandbox, SandboxTemplate, User, utcnow
from app.sandbox.agent_client import HostAgentClient
from app.sandbox.service import allocate_relay_port, create_sandbox, delete_sandbox


def supports_image_probe(node: ExecutionNode, image: OSImage) -> bool:
    if not node.enabled or node.status != "ONLINE":
        return False
    caps = node.capabilities or {}
    arch = normalize_arch(image.arch)
    if image.backend == "kvm":
        return bool(caps.get("kvm") and normalize_arch(node.arch) == arch)
    return (image.backend == "tcg" and arch == "aarch64" and caps.get("tcg_isolated") is True
            and arch in {normalize_arch(value) for value in caps.get("tcg_arches", [])})


def invalidate_image_probe(job: Job, image_id: int, proof: dict, reason: str, observed: dict) -> None:
    if proof.get("method") != "agent_boot" or proof.get("node_id") != job.payload["node_id"]:
        return
    with SessionLocal() as session:
        guard_job(session, job)
        image = session.get(OSImage, image_id, with_for_update=True)
        if not image or image.verification != proof:
            return
        invalidation = {"method": "invalidated_agent_boot", "reason": reason, "job_id": job.id,
                        "node_id": proof["node_id"], "invalidated_at": utcnow().isoformat(),
                        "observed": observed, "previous_proof": proof}
        image.verified = False
        image.verification = invalidation
        record_audit(session, action="os_image.invalidate", user=session.get(User, job.created_by),
                     project_id=job.project_id, object_type="os_image", object_id=image_id, detail=invalidation)
        session.commit()


def probe_image(payload: dict, job: Job) -> dict:
    def record_stage(stage: str, message: str, progress: int) -> None:
        with SessionLocal() as session:
            current = guard_job(session, job)
            current.stage = stage
            current.progress = progress
            append_event(session, current, "image_probe_stage", message, {"stage": stage, "image_id": payload["image_id"]})
            session.commit()

    with SessionLocal() as session:
        guard_job(session, job)
        image = session.get(OSImage, payload["image_id"])
        node = session.get(ExecutionNode, payload["node_id"])
        user = session.get(User, job.created_by)
        if (not image or image.project_id not in (job.project_id, None) or not user or user.role != "admin"
                or not user.is_active or not node or not supports_image_probe(node, image)):
            raise ApiError("IMAGE_PROBE_DENIED", "镜像、操作人或授权节点不可用", status_code=409)
        digest, name, image_format = image.sha256, PurePosixPath(image.path).name, image.format
        proof = image.verification or {}
        arch = normalize_arch(image.arch)
        backend = image.backend
    record_stage("image_identifying", "读取所选节点登记的镜像与格式", 10)
    agent = HostAgentClient(node)
    metadata = next((row for row in agent.images().get("images", []) if row["name"] == name), None)
    if not metadata or metadata.get("format") != image_format:
        invalidate_image_probe(job, payload["image_id"], proof, "IMAGE_FORMAT_MISMATCH",
                               {"registered": metadata is not None, "format": (metadata or {}).get("format")})
        raise ApiError("IMAGE_FORMAT_MISMATCH", "指定节点上没有匹配格式的登记镜像", status_code=409)
    record_stage("image_hashing", "计算节点基础镜像的 SHA-256", 20)
    verified_bytes = agent.verify_image(name, digest)
    if verified_bytes.get("match") is not True or verified_bytes.get("actual_sha256") != digest:
        invalidate_image_probe(job, payload["image_id"], proof, "IMAGE_DIGEST_MISMATCH",
                               {"actual_sha256": verified_bytes.get("actual_sha256")})
        raise ApiError("IMAGE_DIGEST_MISMATCH", "节点文件 SHA-256 与登记摘要不一致", status_code=409)

    with SessionLocal() as session:
        guard_job(session, job)
        resources = {"vcpu": 2, "memory_mb": 2048, "disk_gb": max(20, metadata.get("virtual_gib", 0))}
        template = SandboxTemplate(project_id=None, name=f"image-probe-{job.id}", os_image_id=payload["image_id"],
                                   backend=backend, network={"mode": "isolated"}, tags=["internal-image-probe"], **resources)
        session.add(template)
        session.flush()
        guest = Sandbox(
            project_id=job.project_id, template_id=template.id, name=f"image-probe-{job.id}", backend=backend, resources=resources,
            state="CREATING", ssh_port=allocate_relay_port(session), expires_at=utcnow() + dt.timedelta(hours=1),
            created_by=job.created_by, cpu_config={"mode": "baseline"}, network_config={"mode": "isolated"},
        )
        session.add(guest)
        session.flush()
        guest_id = guest.id
        session.commit()
    try:
        create_sandbox(guest_id, job_id=job.id, image_probe_node_id=payload["node_id"],
                       report_stage=lambda stage, text, progress: record_stage(stage, text, 20 + progress * 7 // 10))
        with SessionLocal() as session:
            guard_job(session, job)
            guest = session.get(Sandbox, guest_id)
            snapshot_id = (guest.detail or {}).get("guest_snapshot_id")
            snapshot = session.get(EnvironmentSnapshot, snapshot_id) if snapshot_id else None
            details = {}
            if snapshot and snapshot.sandbox_id == guest.id:
                facts = session.scalars(select(EnvironmentFact).where(
                    EnvironmentFact.snapshot_id == snapshot.id, EnvironmentFact.scope == "host",
                    EnvironmentFact.status == "COLLECTED",
                    EnvironmentFact.fact_key.in_(("cpu.arch", "os.id", "os.version_id", "os.kernel_release")),
                ))
                details = {fact.fact_key: fact.value for fact in facts}
            if (normalize_arch(str(details.get("cpu.arch", ""))) != arch
                    or not all(details.get(key) for key in ("os.id", "os.version_id", "os.kernel_release"))):
                raise ApiError("IMAGE_GUEST_MISMATCH", "Guest 未取得匹配的架构、系统版本及内核事实", status_code=409)
            node_id = guest.node_id
            if node_id != payload["node_id"]:
                raise ApiError("IMAGE_PROBE_NODE_MISMATCH", "实际启动节点与请求不一致", status_code=409)
            created = guest.detail.get("agent_create") or {}
            cpu = {key: created[name] for key, name in (("model", "cpu_model"), ("baseline", "cpu_baseline"))
                   if created.get(name)}
            config = {"resources": guest.resources, "cpu": cpu, "network": guest.network_config}
            snapshot_sha256 = snapshot.raw_sha256
            collector_version = snapshot.tool_version
    finally:
        delete_sandbox(guest_id)
    evidence = {
        "method": "agent_boot", "job_id": job.id, "sandbox_id": guest_id, "node_id": node_id,
        "guest_snapshot_id": snapshot_id, "actual_sha256": digest, "format": image_format, "guest_facts": details,
        "guest_snapshot_sha256": snapshot_sha256, "collector_version": collector_version,
        "backend": backend, "scope": "diagnostic" if backend == "tcg" else "same_arch",
        "image_name": name, "config": config,
        "checks": {"boot": True, "ssh": True, "collector": True, "cleanup": True}, "verified_at": utcnow().isoformat(),
    }
    with SessionLocal() as session:
        current = guard_job(session, job)
        image = session.get(OSImage, payload["image_id"], with_for_update=True)
        if (not image or image.sha256 != digest or PurePosixPath(image.path).name != name
                or image.format != image_format or image.backend != backend or normalize_arch(image.arch) != arch):
            raise ApiError("IMAGE_CHANGED", "镜像登记变更，验证结果未发布", status_code=409)
        image.verified = True
        image.verification = evidence
        current.stage = "image_archiving"
        current.progress = 97
        append_event(session, current, "image_probe_stage", "临时 Guest 已清理，归档镜像实测证据",
                     {"stage": current.stage, "image_id": image.id, "guest_snapshot_id": snapshot_id})
        user = session.get(User, job.created_by)
        record_audit(session, action="os_image.probe", user=user, project_id=job.project_id,
                     object_type="os_image", object_id=image.id, detail=evidence)
        session.commit()
    return evidence
