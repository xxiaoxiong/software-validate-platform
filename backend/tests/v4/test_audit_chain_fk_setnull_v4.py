"""项目删除触发 audit_logs FK ON DELETE SET NULL 后哈希链仍可验证（G02 / D42）。"""
from __future__ import annotations


from app.audit import record_audit, record_audit_independent, audit_writer
from app.db import SessionLocal
from app.models import AuditLog, Project


def test_audit_chain_remains_intact_after_project_deletion_fk_setnull():
    with SessionLocal() as s:
        p = Project(key="chain-fk-proj", name="哈希链 FK 置空验证项目")
        s.add(p)
        s.commit()
        pid = p.id
        r1 = record_audit(s, action="project.create", project_id=pid, object_type="project", object_id=str(pid), detail={"name": p.name})
        s.commit()
        orig_rh = r1.row_hash

    record_audit_independent(action="security.access_denied", project_id=pid, scope="project", detail={"probe": "independent-link"}, object_type="project", object_id=str(pid))

    with SessionLocal() as s:
        # 中间再写一条会话审计，确保中间行也有 FK project_id
        record_audit(s, action="project.update", project_id=pid, object_type="project", object_id=str(pid), detail={"k": "v"})
        s.commit()

    before = audit_writer.verify_chain(limit=10000)
    assert before["intact"] is True, f"删除项目前链就应完整: {before}"

    # 删除项目：触发器允许 FK ON DELETE SET NULL（project_id -> NULL，scope 与 project_scope_key 不变）
    with SessionLocal() as s:
        proj = s.get(Project, pid)
        s.delete(proj)
        s.commit()

    with SessionLocal() as s:
        row1 = s.get(AuditLog, r1.id)
        assert row1.project_id is None and row1.row_hash == orig_rh and row1.scope == "project"
        assert row1.project_scope_key.startswith(f"project:{pid}:")

    after = audit_writer.verify_chain(limit=10000)
    assert after["intact"] is True, f"项目删除 FK SET NULL 后哈希链断裂（哈希包含了可变 FK project_id）: {after}"
