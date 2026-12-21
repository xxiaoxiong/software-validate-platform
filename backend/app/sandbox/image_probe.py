"""Verify a registered base image by actually booting and collecting a disposable KVM Guest."""
from __future__ import annotations

import datetime as dt
from pathlib import PurePosixPath

from sqlalchemy import select

from app.audit import record_audit
from app.compatibility.cpu import normalize_arch
from app.db import SessionLocal
from app.errors import ApiError
from app.execution.runner import guard_job
from app.models import EnvironmentFact, EnvironmentSnapshot, ExecutionNode, Job, OSImage, Sandbox, SandboxTemplate, User, utcnow
from app.sandbox.agent_client import HostAgentClient
from app.sandbox.service import allocate_relay_port, create_sandbox, delete_sandbox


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
    with SessionLocal() as session:
        guard_job(session, job)
        image = session.get(OSImage, payload["image_id"])
        node = session.get(ExecutionNode, payload["node_id"])
        user = session.get(User, job.created_by)
        if (not image or image.project_id not in (job.project_id, None) or not user or user.role != "admin"
                or not user.is_active or not node or not node.enabled or node.status != "ONLINE"):
            raise ApiError("IMAGE_PROBE_DENIED", "镜像、操作人或授权节点不可用", status_code=409)
        digest, name, image_format = image.sha256, PurePosixPath(image.path).name, image.format
        proof = image.verification or {}
        arch = normalize_arch(image.arch)
        if image.backend != "kvm":
            raise ApiError("IMAGE_PROBE_BACKEND", "当前自动验证仅使用同架构 KVM", status_code=409)
    agent = HostAgentClient(node)
    metadata = next((row for row in agent.images().get("images", []) if row["name"] == name), None)
    if not metadata or metadata.get("format") != image_format:
        invalidate_image_probe(job, payload["image_id"], proof, "IMAGE_FORMAT_MISMATCH",
                               {"registered": metadata is not None, "format": (metadata or {}).get("format")})
        raise ApiError("IMAGE_FORMAT_MISMATCH", "指定节点上没有匹配格式的登记镜像", status_code=409)
    verified_bytes = agent.verify_image(name, digest)
    if verified_bytes.get("match") is not True or verified_bytes.get("actual_sha256") != digest:
        invalidate_image_probe(job, payload["image_id"], proof, "IMAGE_DIGEST_MISMATCH",
                               {"actual_sha256": verified_bytes.get("actual_sha256")})
        raise ApiError("IMAGE_DIGEST_MISMATCH", "节点文件 SHA-256 与登记摘要不一致", status_code=409)

    with SessionLocal() as session:
        guard_job(session, job)
        template = SandboxTemplate(project_id=None, name=f"image-probe-{job.id}", os_image_id=payload["image_id"],
                                   backend="kvm", vcpu=2, memory_mb=2048, disk_gb=max(20, metadata.get("virtual_gib", 0)),
                                   network={"mode": "isolated"}, tags=["internal-image-probe"])
        session.add(template)
        session.flush()
        guest = Sandbox(
            project_id=job.project_id, template_id=template.id, name=f"image-probe-{job.id}", backend="kvm",
            state="CREATING", ssh_port=allocate_relay_port(session), expires_at=utcnow() + dt.timedelta(hours=1),
            created_by=job.created_by, cpu_config={"mode": "baseline"}, network_config={"mode": "isolated"},
        )
        session.add(guest)
        session.flush()
        guest_id = guest.id
        session.commit()
    try:
        create_sandbox(guest_id, job_id=job.id, image_probe_node_id=payload["node_id"])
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
            if normalize_arch(str(details.get("cpu.arch", ""))) != arch or not details.get("os.kernel_release"):
                raise ApiError("IMAGE_GUEST_MISMATCH", "Guest 未取得匹配的架构及内核事实", status_code=409)
            node_id = guest.node_id
            if node_id != payload["node_id"]:
                raise ApiError("IMAGE_PROBE_NODE_MISMATCH", "实际启动节点与请求不一致", status_code=409)
    finally:
        delete_sandbox(guest_id)
    evidence = {
        "method": "agent_boot", "job_id": job.id, "sandbox_id": guest_id, "node_id": node_id,
        "guest_snapshot_id": snapshot_id, "actual_sha256": digest, "format": image_format, "guest_facts": details,
        "checks": {"boot": True, "ssh": True, "collector": True, "cleanup": True}, "verified_at": utcnow().isoformat(),
    }
    with SessionLocal() as session:
        guard_job(session, job)
        image = session.get(OSImage, payload["image_id"], with_for_update=True)
        if not image or image.sha256 != digest or PurePosixPath(image.path).name != name:
            raise ApiError("IMAGE_CHANGED", "镜像登记变更，验证结果未发布", status_code=409)
        image.verified = True
        image.verification = evidence
        user = session.get(User, job.created_by)
        record_audit(session, action="os_image.probe", user=user, project_id=job.project_id,
                     object_type="os_image", object_id=image.id, detail=evidence)
        session.commit()
    return evidence
