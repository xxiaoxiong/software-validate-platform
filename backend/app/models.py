"""平台数据模型。

约束要点：
- 环境事实、已发布契约版本、报告内容一经写入不可原位修改（服务层校验 + 版本化）。
- 任务状态与事件同事务写入；VM 生命周期、复现门禁、业务验收状态彼此独立。
- 所有业务实体带 project_id，API 层强制校验归属。
"""
from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class TimestampMixin:
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now(), nullable=False
    )


class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), default="")
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    # admin / engineer / delivery / viewer
    role: Mapped[str] = mapped_column(String(16), default="viewer", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_login_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class Project(Base, TimestampMixin):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    sandbox_quota: Mapped[dict[str, int]] = mapped_column(JSONB, default=dict, nullable=False)


class ProjectMember(Base, TimestampMixin):
    __tablename__ = "project_members"
    __table_args__ = (UniqueConstraint("project_id", "user_id", name="uq_project_member"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    role: Mapped[str] = mapped_column(String(16), default="viewer", nullable=False)


class Customer(Base, TimestampMixin):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    code: Mapped[str] = mapped_column(String(64), default="")


class EnvironmentProfile(Base, TimestampMixin):
    __tablename__ = "environment_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), nullable=False)
    host_alias: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")


class EnvironmentSnapshot(Base, TimestampMixin):
    __tablename__ = "environment_snapshots"
    __table_args__ = (Index("ix_env_snapshot_profile", "profile_id", "collected_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    profile_id: Mapped[int] = mapped_column(ForeignKey("environment_profiles.id", ondelete="CASCADE"), nullable=False)
    report_id: Mapped[str] = mapped_column(String(128), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(32), default="1.0")
    tool_version: Mapped[str] = mapped_column(String(64), default="")
    collected_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    collected_by: Mapped[str] = mapped_column(String(128), default="")
    source: Mapped[str] = mapped_column(String(32), default="collector")
    anonymous_host_alias: Mapped[str] = mapped_column(String(128), default="")
    raw_path: Mapped[str] = mapped_column(String(512), default="")
    raw_sha256: Mapped[str] = mapped_column(String(64), default="")
    report_sha256: Mapped[str] = mapped_column(String(64), default="")
    host_fingerprint: Mapped[str] = mapped_column(String(128), default="")
    deep_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    # customer：客户现场采集；guest：平台沙箱内实测（不可用计划配置代替）
    origin: Mapped[str] = mapped_column(String(16), default="customer", nullable=False)
    # 使用 use_alter 打断 environment_snapshots ↔ sandboxes 的循环外键，便于迁移按序建表
    sandbox_id: Mapped[int | None] = mapped_column(
        ForeignKey("sandboxes.id", use_alter=True, name="fk_env_snapshot_sandbox")
    )
    warnings: Mapped[list] = mapped_column(JSONB, default=list)
    # 标准化后的词典型事实摘要（仅索引用途，真实事实在 environment_facts）
    summary: Mapped[dict] = mapped_column(JSONB, default=dict)

    facts: Mapped[list["EnvironmentFact"]] = relationship(
        back_populates="snapshot", cascade="all, delete-orphan", lazy="selectin"
    )


class EnvironmentFact(Base):
    __tablename__ = "environment_facts"
    __table_args__ = (
        Index("ix_env_fact_snapshot_key", "snapshot_id", "scope", "subject_id", "fact_key"),
        Index("ix_env_fact_project_key", "project_id", "fact_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("environment_snapshots.id", ondelete="CASCADE"), nullable=False
    )
    fact_key: Mapped[str] = mapped_column(String(160), nullable=False)
    # host / guest / container / process / external / mount
    scope: Mapped[str] = mapped_column(String(24), default="host", nullable=False)
    subject_id: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    value: Mapped[Any | None] = mapped_column(JSONB)
    value_type: Mapped[str] = mapped_column(String(24), default="string")
    unit: Mapped[str] = mapped_column(String(32), default="")
    # COLLECTED / NOT_PRESENT / NOT_SUPPORTED / NO_PERMISSION / ERROR / NOT_APPLICABLE / NOT_COLLECTED
    status: Mapped[str] = mapped_column(String(24), default="COLLECTED", nullable=False)
    source: Mapped[str] = mapped_column(String(64), default="")
    collected_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    evidence_ref: Mapped[str] = mapped_column(String(256), default="")
    # public / internal / sensitive
    sensitivity: Mapped[str] = mapped_column(String(16), default="internal", nullable=False)
    note: Mapped[str] = mapped_column(Text, default="")

    snapshot: Mapped[EnvironmentSnapshot] = relationship(back_populates="facts")


class Product(Base, TimestampMixin):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")


class ProductVersion(Base, TimestampMixin):
    __tablename__ = "product_versions"
    __table_args__ = (UniqueConstraint("product_id", "version", name="uq_product_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), nullable=False)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="")


class Artifact(Base, TimestampMixin):
    __tablename__ = "artifacts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    product_version_id: Mapped[int | None] = mapped_column(ForeignKey("product_versions.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    # docker-archive / oci-image / compose / rpm / deb / tar / binary / script / config / offline-bundle
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    arch: Mapped[str] = mapped_column(String(32), default="")
    os_family: Mapped[str] = mapped_column(String(32), default="")
    deployment_mode: Mapped[str] = mapped_column(String(16), default="")
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    storage_path: Mapped[str] = mapped_column(String(512), default="")
    state: Mapped[str] = mapped_column(String(24), default="UPLOADED")
    analysis: Mapped[dict] = mapped_column(JSONB, default=dict)
    uploaded_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    finalize_job_id: Mapped[int | None] = mapped_column(BigInteger)
    finalize_error: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)


class UploadSession(Base, TimestampMixin):
    __tablename__ = "upload_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    filename: Mapped[str] = mapped_column(String(256), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256_declared: Mapped[str] = mapped_column(String(64), default="")
    chunk_size: Mapped[int] = mapped_column(Integer, nullable=False)
    received_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    received_chunks: Mapped[list] = mapped_column(JSONB, default=list)
    # INIT / UPLOADING / COMPLETED / ABORTED / EXPIRED
    state: Mapped[str] = mapped_column(String(16), default="INIT", nullable=False)
    temp_path: Mapped[str] = mapped_column(String(512), default="")
    artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifacts.id"))
    guest_target: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    guest_receipt: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    # FINALIZING 异步 finalize 状态与进度阶段
    finalize_job_id: Mapped[int | None] = mapped_column(BigInteger)
    sha256_actual: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    phases: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    finalize_error: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    finalization_generation: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class DeploymentRecipe(Base, TimestampMixin):
    __tablename__ = "deployment_recipes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    product_version_id: Mapped[int] = mapped_column(
        ForeignKey("product_versions.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)  # docker / native
    version: Mapped[int] = mapped_column(Integer, default=1)
    state: Mapped[str] = mapped_column(String(16), default="draft")
    spec: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class DeploymentContractVersion(Base, TimestampMixin):
    __tablename__ = "contract_versions"
    __table_args__ = (UniqueConstraint("product_version_id", "version", name="uq_contract_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    product_version_id: Mapped[int] = mapped_column(
        ForeignKey("product_versions.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(16), default="draft")
    rules: Mapped[list] = mapped_column(JSONB, default=list)
    content_sha256: Mapped[str] = mapped_column(String(64), default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class CompatibilityRun(Base, TimestampMixin):
    __tablename__ = "compatibility_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("environment_snapshots.id", ondelete="CASCADE"), nullable=False
    )
    contract_version_id: Mapped[int] = mapped_column(
        ForeignKey("contract_versions.id", ondelete="CASCADE"), nullable=False
    )
    product_version_id: Mapped[int] = mapped_column(
        ForeignKey("product_versions.id", ondelete="CASCADE"), nullable=False
    )
    artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifacts.id"))
    engine_version: Mapped[str] = mapped_column(String(32), default="1.0")
    state: Mapped[str] = mapped_column(String(16), default="SUCCEEDED")
    summary: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    items: Mapped[list["CompatibilityItem"]] = relationship(
        back_populates="run", cascade="all, delete-orphan", lazy="selectin"
    )


class CompatibilityItem(Base):
    __tablename__ = "compatibility_items"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("compatibility_runs.id", ondelete="CASCADE"), nullable=False)
    rule_id: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(256), default="")
    result: Mapped[str] = mapped_column(String(16), nullable=False)  # PASS/FAIL/RISK/UNVERIFIED/NOT_APPLICABLE
    severity: Mapped[str] = mapped_column(String(16), default="warn")
    actual: Mapped[Any | None] = mapped_column(JSONB)
    expected: Mapped[Any | None] = mapped_column(JSONB)
    comparator: Mapped[str] = mapped_column(String(32), default="")
    comparator_version: Mapped[str] = mapped_column(String(16), default="1.0")
    evidence: Mapped[dict] = mapped_column(JSONB, default=dict)
    remediation: Mapped[str] = mapped_column(Text, default="")
    reason: Mapped[str] = mapped_column(Text, default="")

    run: Mapped[CompatibilityRun] = relationship(back_populates="items")


class ReproductionPlan(Base, TimestampMixin):
    __tablename__ = "reproduction_plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    run_id: Mapped[int] = mapped_column(ForeignKey("compatibility_runs.id", ondelete="CASCADE"), nullable=False)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("environment_snapshots.id"), nullable=False)
    product_version_id: Mapped[int] = mapped_column(ForeignKey("product_versions.id"), nullable=False)
    os_image_id: Mapped[int | None] = mapped_column(ForeignKey("os_images.id"))
    route: Mapped[str] = mapped_column(String(8), default="L2")  # L1/L2/L3/L4
    state: Mapped[str] = mapped_column(String(32), default="DRAFT")
    plan: Mapped[dict] = mapped_column(JSONB, default=dict)
    items: Mapped[list] = mapped_column(JSONB, default=list)
    confirm_note: Mapped[str] = mapped_column(Text, default="")
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    confirmed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class OSImage(Base, TimestampMixin):
    __tablename__ = "os_images"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    arch: Mapped[str] = mapped_column(String(32), nullable=False)
    os_version: Mapped[str] = mapped_column(String(64), default="")
    source: Mapped[str] = mapped_column(String(256), default="")
    license: Mapped[str] = mapped_column(String(128), default="")
    path: Mapped[str] = mapped_column(String(512), nullable=False)
    format: Mapped[str] = mapped_column(String(16), default="qcow2")
    sha256: Mapped[str] = mapped_column(String(64), default="")
    boot_mode: Mapped[str] = mapped_column(String(16), default="bios")
    machine: Mapped[str] = mapped_column(String(32), default="q35")
    firmware: Mapped[str] = mapped_column(String(128), default="")
    init_method: Mapped[str] = mapped_column(String(32), default="cloud-init")
    backend: Mapped[str] = mapped_column(String(16), default="kvm")  # kvm / tcg
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    verification: Mapped[dict] = mapped_column(JSONB, default=dict)


class SandboxTemplate(Base, TimestampMixin):
    __tablename__ = "sandbox_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1)
    os_image_id: Mapped[int] = mapped_column(ForeignKey("os_images.id"), nullable=False)
    backend: Mapped[str] = mapped_column(String(16), default="kvm")
    vcpu: Mapped[int] = mapped_column(Integer, default=2)
    memory_mb: Mapped[int] = mapped_column(Integer, default=2048)
    disk_gb: Mapped[int] = mapped_column(Integer, default=20)
    cpu_model: Mapped[str] = mapped_column(String(64), default="")
    cpu_features: Mapped[dict] = mapped_column(JSONB, default=dict)
    network: Mapped[dict] = mapped_column(JSONB, default=dict)
    init: Mapped[dict] = mapped_column(JSONB, default=dict)
    tags: Mapped[list] = mapped_column(JSONB, default=list)


class ExecutionNode(Base, TimestampMixin):
    __tablename__ = "execution_nodes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), default="host-agent")
    endpoint: Mapped[str] = mapped_column(String(256), nullable=False)
    arch: Mapped[str] = mapped_column(String(32), default="")
    token_hash: Mapped[str] = mapped_column(String(128), default="")
    capabilities: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="UNKNOWN")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_seen_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str] = mapped_column(Text, default="")


class Reservation(Base, TimestampMixin):
    __tablename__ = "reservations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    node_id: Mapped[int | None] = mapped_column(ForeignKey("execution_nodes.id"))
    sandbox_id: Mapped[int | None] = mapped_column(ForeignKey("sandboxes.id"))
    vcpu: Mapped[int] = mapped_column(Integer, default=0)
    memory_mb: Mapped[int] = mapped_column(Integer, default=0)
    disk_gb: Mapped[int] = mapped_column(Integer, default=0)
    backend: Mapped[str] = mapped_column(String(16), default="")
    arch: Mapped[str] = mapped_column(String(32), default="")
    network: Mapped[str] = mapped_column(String(64), default="")
    state: Mapped[str] = mapped_column(String(16), default="RESERVED")
    expires_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class Sandbox(Base, TimestampMixin):
    __tablename__ = "sandboxes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    template_id: Mapped[int | None] = mapped_column(ForeignKey("sandbox_templates.id"))
    plan_id: Mapped[int | None] = mapped_column(ForeignKey("reproduction_plans.id"))
    node_id: Mapped[int | None] = mapped_column(ForeignKey("execution_nodes.id"))
    backend: Mapped[str] = mapped_column(String(16), default="kvm")
    domain_name: Mapped[str] = mapped_column(String(128), default="")
    domain_uuid: Mapped[str] = mapped_column(String(64), default="")
    # CREATING / RUNNING / STOPPED / ERROR / DELETING / DELETED
    state: Mapped[str] = mapped_column(String(16), default="CREATING")
    repro_status: Mapped[str] = mapped_column(String(16), default="UNVERIFIED")
    ip_address: Mapped[str] = mapped_column(String(64), default="")
    ssh_port: Mapped[int] = mapped_column(Integer, default=22)
    ssh_user: Mapped[str] = mapped_column(String(64), default="vvp")
    ssh_credential_ref: Mapped[str] = mapped_column(String(256), default="")
    os_description: Mapped[str] = mapped_column(String(256), default="")
    cpu_config: Mapped[dict] = mapped_column(JSONB, default=dict)
    resources: Mapped[dict] = mapped_column(JSONB, default=dict)
    network_config: Mapped[dict] = mapped_column(JSONB, default=dict)
    gateway_config: Mapped[dict] = mapped_column(JSONB, default=dict)
    detail: Mapped[dict] = mapped_column(JSONB, default=dict)
    cleanup_status: Mapped[str] = mapped_column(String(16), default="NONE")
    cleanup_attempts: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class SandboxOperation(Base, TimestampMixin):
    __tablename__ = "sandbox_operations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sandbox_id: Mapped[int] = mapped_column(ForeignKey("sandboxes.id", ondelete="CASCADE"), nullable=False)
    operation_id: Mapped[str] = mapped_column(String(36), default=lambda: str(uuid.uuid4()), unique=True)
    op_type: Mapped[str] = mapped_column(String(32), nullable=False)
    state: Mapped[str] = mapped_column(String(16), default="PENDING")
    params: Mapped[dict] = mapped_column(JSONB, default=dict)
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class Job(Base, TimestampMixin):
    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_queue", "status", "priority", "created_at"),
        UniqueConstraint("idempotency_key", name="uq_job_idempotency"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    # QUEUED/CLAIMED/RUNNING/WAITING_USER/CANCEL_REQUESTED/SUCCEEDED/FAILED/TIMED_OUT/CANCELLED/NEEDS_MANUAL_RECOVERY
    status: Mapped[str] = mapped_column(String(24), default="QUEUED", nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(128))
    priority: Mapped[int] = mapped_column(Integer, default=100)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=3600)
    lease_expires_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    lease_owner: Mapped[str] = mapped_column(String(64), default="")
    fencing_token: Mapped[int] = mapped_column(Integer, default=0)
    heartbeat_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    stage: Mapped[str] = mapped_column(String(64), default="")
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    error: Mapped[dict] = mapped_column(JSONB, default=dict)
    event_seq: Mapped[int] = mapped_column(Integer, default=0)
    context: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class JobAttempt(Base):
    __tablename__ = "job_attempts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    worker_id: Mapped[str] = mapped_column(String(64), default="")
    fencing_token: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(24), default="RUNNING")
    started_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[dict] = mapped_column(JSONB, default=dict)


class JobEvent(Base):
    __tablename__ = "job_events"
    __table_args__ = (UniqueConstraint("job_id", "seq", name="uq_job_event_seq"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(32), default="progress")
    message: Mapped[str] = mapped_column(Text, default="")
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    event_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    severity: Mapped[str] = mapped_column(String(16), default="INFO", nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), default="UNKNOWN", nullable=False)
    error_code: Mapped[str] = mapped_column(String(96), default="", nullable=False)
    occurred_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class LogFile(Base):
    __tablename__ = "log_files"
    __table_args__ = (
        Index("ix_log_file_project_created", "project_id", "created_at", "id"),
        Index("ix_log_file_attempt", "project_id", "attempt_id"),
        Index("ix_log_file_path", "path"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)
    # 日志归档生命周期独立于 Job/Sandbox/Project 行删除：外键置空而非级联删索引
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    sandbox_id: Mapped[int | None] = mapped_column(ForeignKey("sandboxes.id", ondelete="SET NULL"))
    task_id: Mapped[int | None] = mapped_column(Integer)
    attempt_id: Mapped[int | None] = mapped_column(Integer)
    deployment_run_id: Mapped[int | None] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(32), default="deployment", nullable=False)
    source: Mapped[str] = mapped_column(String(32), default="backend", nullable=False)
    segment_seq: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    byte_end: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    name: Mapped[str] = mapped_column(String(256), default="")
    path: Mapped[str] = mapped_column(String(512), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    redaction_version: Mapped[str] = mapped_column(String(16), default="1", nullable=False)
    retention_class: Mapped[str] = mapped_column(String(24), default="evidence", nullable=False)
    protected: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    state: Mapped[str] = mapped_column(String(16), default="AVAILABLE", nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AcceptanceChecklist(Base, TimestampMixin):
    __tablename__ = "acceptance_checklists"
    __table_args__ = (UniqueConstraint("product_version_id", "version", name="uq_acceptance_checklist_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    product_version_id: Mapped[int] = mapped_column(ForeignKey("product_versions.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    items: Mapped[list] = mapped_column(JSONB, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)


class DeliveryBundle(Base, TimestampMixin):
    """版本化交付集合：多个真实交付文件 + 角色/相对路径，发布后冻结 manifest 摘要。"""

    __tablename__ = "delivery_bundles"
    __table_args__ = (Index("ix_delivery_bundle_project_version", "project_id", "product_version_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    product_version_id: Mapped[int | None] = mapped_column(ForeignKey("product_versions.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    state: Mapped[str] = mapped_column(String(16), default="draft", nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # [{artifact_id, role, logical_path, sha256, size_bytes, kind, name}]
    files: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    published_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class DeploymentRun(Base, TimestampMixin):
    __tablename__ = "deployment_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    sandbox_id: Mapped[int] = mapped_column(ForeignKey("sandboxes.id"), nullable=False)
    product_version_id: Mapped[int] = mapped_column(ForeignKey("product_versions.id"), nullable=False)
    artifact_id: Mapped[int] = mapped_column(ForeignKey("artifacts.id"), nullable=False)
    recipe_id: Mapped[int] = mapped_column(ForeignKey("deployment_recipes.id"), nullable=False)
    bundle_id: Mapped[int | None] = mapped_column(ForeignKey("delivery_bundles.id"))
    bundle_manifest_sha256: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    contract_version_id: Mapped[int | None] = mapped_column(ForeignKey("contract_versions.id"))
    plan_id: Mapped[int | None] = mapped_column(ForeignKey("reproduction_plans.id"))
    snapshot_id: Mapped[int | None] = mapped_column(ForeignKey("environment_snapshots.id"))
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(24), default="CREATED")
    artifact_sha256: Mapped[str] = mapped_column(String(64), default="")
    checklist_id: Mapped[int | None] = mapped_column(ForeignKey("acceptance_checklists.id"))
    acceptance_signed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    acceptance_signed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    drift: Mapped[dict] = mapped_column(JSONB, default=dict)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    check_generation: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    signed_check_generation: Mapped[int | None] = mapped_column(Integer)
    signoff_state: Mapped[str] = mapped_column(String(24), default="UNSIGNED", nullable=False)
    entry_config_revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    evidence_fingerprint: Mapped[str] = mapped_column(String(64), default="", nullable=False)

    steps: Mapped[list["DeploymentStep"]] = relationship(
        back_populates="run", cascade="all, delete-orphan", lazy="selectin", order_by="DeploymentStep.seq"
    )


class ValidationTask(Base, TimestampMixin):
    __tablename__ = "validation_tasks"
    __table_args__ = (UniqueConstraint("project_id", "created_by", "request_key", name="uq_validation_task_request"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    request_key: Mapped[str] = mapped_column(String(64), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # standard / explore / reverify
    mode: Mapped[str] = mapped_column(String(16), default="standard", nullable=False)
    draft: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    draft_revision: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    draft_updated_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class ValidationAttempt(Base, TimestampMixin):
    __tablename__ = "validation_attempts"
    __table_args__ = (
        UniqueConstraint("task_id", "revision", name="uq_validation_attempt_revision"),
        UniqueConstraint("task_id", "request_key", name="uq_validation_attempt_request"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("validation_tasks.id", ondelete="CASCADE"), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    request_key: Mapped[str] = mapped_column(String(64), nullable=False)
    binding: Mapped[dict] = mapped_column(JSONB, nullable=False)
    compatibility_run_id: Mapped[int | None] = mapped_column(ForeignKey("compatibility_runs.id"), unique=True)
    plan_id: Mapped[int | None] = mapped_column(ForeignKey("reproduction_plans.id"), unique=True)
    sandbox_id: Mapped[int | None] = mapped_column(ForeignKey("sandboxes.id"), unique=True)
    sandbox_job_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("jobs.id"))
    deployment_run_id: Mapped[int | None] = mapped_column(ForeignKey("deployment_runs.id"), unique=True)
    deployment_job_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("jobs.id"))
    state_revision: Mapped[int] = mapped_column(BigInteger, default=1, nullable=False)
    run_generation: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    aggregate_state: Mapped[str] = mapped_column(String(32), default="PENDING", nullable=False)
    current_stage: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    last_transition_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class DeploymentStep(Base):
    __tablename__ = "deployment_steps"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("deployment_runs.id", ondelete="CASCADE"), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), default="shell")
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    command: Mapped[str] = mapped_column(Text, default="")
    exit_code: Mapped[int | None] = mapped_column(Integer)
    log_path: Mapped[str] = mapped_column(String(512), default="")
    detail: Mapped[dict] = mapped_column(JSONB, default=dict)
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))

    run: Mapped[DeploymentRun] = relationship(back_populates="steps")


class CheckRun(Base, TimestampMixin):
    __tablename__ = "check_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    deployment_run_id: Mapped[int] = mapped_column(
        ForeignKey("deployment_runs.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), default="auto")  # auto / manual
    generation: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    state: Mapped[str] = mapped_column(String(16), default="RUNNING")
    summary: Mapped[dict] = mapped_column(JSONB, default=dict)
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))

    items: Mapped[list["CheckItem"]] = relationship(
        back_populates="check_run", cascade="all, delete-orphan", lazy="selectin", order_by="CheckItem.id"
    )


class CheckItem(Base):
    __tablename__ = "check_items"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    check_run_id: Mapped[int] = mapped_column(ForeignKey("check_runs.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")  # PASS/FAIL/SKIP/ERROR/UNKNOWN
    expected: Mapped[Any | None] = mapped_column(JSONB)
    actual: Mapped[Any | None] = mapped_column(JSONB)
    detail: Mapped[str] = mapped_column(Text, default="")
    evidence: Mapped[dict] = mapped_column(JSONB, default=dict)

    check_run: Mapped[CheckRun] = relationship(back_populates="items")


class AcceptanceRecord(Base, TimestampMixin):
    __tablename__ = "acceptance_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    deployment_run_id: Mapped[int] = mapped_column(
        ForeignKey("deployment_runs.id", ondelete="CASCADE"), nullable=False
    )
    item: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # PASS/FAIL/BLOCKED/NOT_TESTED
    note: Mapped[str] = mapped_column(Text, default="")
    attachment_ref: Mapped[str] = mapped_column(String(512), default="")
    evidence_artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifacts.id"))
    evidence_sha256: Mapped[str | None] = mapped_column(String(64))
    reviewer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    reviewer_name: Mapped[str] = mapped_column(String(128), default="")


class Report(Base, TimestampMixin):
    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    deployment_run_id: Mapped[int | None] = mapped_column(ForeignKey("deployment_runs.id"))
    version: Mapped[int] = mapped_column(Integer, default=1)
    title: Mapped[str] = mapped_column(String(256), default="验证报告")
    verdict: Mapped[str] = mapped_column(String(16), default="INCOMPLETE")
    path: Mapped[str] = mapped_column(String(512), default="")
    sha256: Mapped[str] = mapped_column(String(64), default="")
    content: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class KnowledgeNote(Base, TimestampMixin):
    """常见问题与修复方案（P6-12）：结构化标签 + 检索 + 报告/部署运行关联。"""

    __tablename__ = "knowledge_notes"
    __table_args__ = (Index("ix_knowledge_notes_project", "project_id"), Index("ix_knowledge_notes_report", "report_id"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    symptom: Mapped[str] = mapped_column(Text, default="")
    cause: Mapped[str] = mapped_column(Text, default="")
    remediation: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list] = mapped_column(JSONB, default=list)
    report_id: Mapped[int | None] = mapped_column(ForeignKey("reports.id", ondelete="SET NULL"))
    deployment_run_id: Mapped[int | None] = mapped_column(ForeignKey("deployment_runs.id", ondelete="SET NULL"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class PreviewSession(Base, TimestampMixin):
    __tablename__ = "preview_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    sandbox_id: Mapped[int] = mapped_column(ForeignKey("sandboxes.id", ondelete="CASCADE"), nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    relay_port: Mapped[int] = mapped_column(Integer, default=0)
    scheme: Mapped[str] = mapped_column(String(8), default="http")
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    # 加密保存令牌明文，用于列表/详情接口展示固定访问地址；显式撤销或过期后清空。
    token_sealed: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    state: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    allow_websocket: Mapped[bool] = mapped_column(Boolean, default=True)
    # path: /p/<token>/ 轻量诊断预览；origin: 独立站点域 Host 路由应用访问
    access_mode: Mapped[str] = mapped_column(String(16), default="path", nullable=False)
    endpoint_id: Mapped[int | None] = mapped_column(ForeignKey("application_endpoints.id", ondelete="SET NULL"))
    # origin 模式下的完整 Host（<origin_key>.<app_access_domain>[:port]），用于 Host 路由匹配
    app_host: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    origin_key: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    expires_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    last_access_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class StageOperation(Base, TimestampMixin):
    """一次确认后的后台编排阶段：单一权威状态、进度与错误建议。"""

    __tablename__ = "stage_operations"
    __table_args__ = (UniqueConstraint("attempt_id", "stage", name="uq_stage_operation_attempt_stage"),
                      Index("ix_stage_operation_attempt", "attempt_id", "id"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    attempt_id: Mapped[int] = mapped_column(ForeignKey("validation_attempts.id", ondelete="CASCADE"), nullable=False)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    # PENDING / RUNNING / SUCCEEDED / FAILED / BLOCKED / WAITING_MANUAL / SKIPPED
    state: Mapped[str] = mapped_column(String(24), default="PENDING", nullable=False)
    revision: Mapped[int] = mapped_column(BigInteger, default=1, nullable=False)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"))
    progress: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    counters: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    error: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    recovery_hint: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class ApplicationEndpoint(Base, TimestampMixin):
    """尝试绑定的应用入口：端口/协议/路径 + 真实探测结论 + 访问授权状态。"""

    __tablename__ = "application_endpoints"
    __table_args__ = (Index("ix_application_endpoint_attempt", "attempt_id", "id"),
                      Index("ix_application_endpoint_sandbox", "sandbox_id", "id"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    attempt_id: Mapped[int | None] = mapped_column(ForeignKey("validation_attempts.id", ondelete="CASCADE"))
    sandbox_id: Mapped[int | None] = mapped_column(ForeignKey("sandboxes.id", ondelete="CASCADE"))
    deployment_run_id: Mapped[int | None] = mapped_column(ForeignKey("deployment_runs.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    protocol: Mapped[str] = mapped_column(String(8), default="http", nullable=False)
    guest_host: Mapped[str] = mapped_column(String(64), default="127.0.0.1", nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    path: Mapped[str] = mapped_column(String(256), default="/", nullable=False)
    # declared（用户声明）/ compose（Compose 端口解析）/ discovered（Guest 监听发现）
    source: Mapped[str] = mapped_column(String(16), default="declared", nullable=False)
    # UNKNOWN / REACHABLE / UNREACHABLE / HTTP_UNHEALTHY / AUTH_OR_REDIRECT / LISTEN_LOCAL_ONLY / NOT_LISTENING / GATEWAY_ERROR / SANDBOX_NOT_RUNNING
    probe_status: Mapped[str] = mapped_column(String(32), default="UNKNOWN", nullable=False)
    probe_detail: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    # pending（未授权暴露）/ active / revoked
    access_state: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    # 稳定非秘密 origin 路由键（绝不含 bearer token）
    origin_key: Mapped[str | None] = mapped_column(String(32), unique=True)
    entry_kind: Mapped[str] = mapped_column(String(16), default="web", nullable=False)
    required: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    expect_status: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    health_path: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    tls_server_name: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    last_probe_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    entry_revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class ManualInstallationSession(Base, TimestampMixin):
    """手工探索/安装会话：真实终端/文件操作为主，显式记录可重放步骤。"""

    __tablename__ = "manual_installation_sessions"
    __table_args__ = (Index("ix_manual_session_attempt", "attempt_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    attempt_id: Mapped[int | None] = mapped_column(ForeignKey("validation_attempts.id", ondelete="CASCADE"))
    sandbox_id: Mapped[int] = mapped_column(ForeignKey("sandboxes.id", ondelete="CASCADE"), nullable=False)
    operator_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    operator_name: Mapped[str] = mapped_column(String(128), default="")
    environment_fingerprint: Mapped[str] = mapped_column(String(160), default="")
    # ACTIVE / VERIFIED / CHECK_FAILED / CLOSED / CONVERTED
    state: Mapped[str] = mapped_column(String(20), default="ACTIVE", nullable=False)
    # [{seq, name, command, at, note, result}]
    steps: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="")
    conclusion: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class ReadTicket(Base):
    __tablename__ = "read_tickets"
    __table_args__ = (Index("ix_read_tickets_expires_at", "expires_at"), Index("ix_read_tickets_user_id", "user_id"))

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    object_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    target_path: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class TerminalSession(Base, TimestampMixin):
    __tablename__ = "terminal_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    sandbox_id: Mapped[int] = mapped_column(ForeignKey("sandboxes.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    state: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    closed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_project_time", "project_id", "created_at"),
        Index("ix_audit_project_task_time", "project_id", "task_id", "created_at"),
        Index("ix_audit_project_attempt_time", "project_id", "attempt_id", "created_at"),
        Index("ix_audit_scope_created", "scope", "created_at"),
        Index("ix_audit_trace", "trace_id", postgresql_where=text("trace_id <> ''")),
        Index("ix_audit_error_code", "error_code", postgresql_where=text("error_code <> ''")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    username: Mapped[str] = mapped_column(String(64), default="")
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    object_type: Mapped[str] = mapped_column(String(64), default="")
    object_id: Mapped[str] = mapped_column(String(64), default="")
    detail: Mapped[dict] = mapped_column(JSONB, default=dict)
    ip: Mapped[str] = mapped_column(String(64), default="")
    request_id: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    event_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    schema_version: Mapped[str] = mapped_column(String(16), default="1.0", nullable=False)
    scope: Mapped[str] = mapped_column(String(24), default="project", nullable=False)
    project_scope_key: Mapped[str] = mapped_column(String(96), default="", nullable=False)
    source: Mapped[str] = mapped_column(String(32), default="api", nullable=False)
    severity: Mapped[str] = mapped_column(String(16), default="INFO", nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), default="SUCCEEDED", nullable=False)
    error_code: Mapped[str] = mapped_column(String(96), default="", nullable=False)
    trace_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    task_id: Mapped[int | None] = mapped_column(Integer)
    attempt_id: Mapped[int | None] = mapped_column(Integer)
    job_id: Mapped[int | None] = mapped_column(BigInteger)
    stage: Mapped[str] = mapped_column(String(48), default="", nullable=False)
    actor_type: Mapped[str] = mapped_column(String(16), default="user", nullable=False)
    initiator_user_id: Mapped[int | None] = mapped_column(Integer)
    user_agent: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    attributes: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    redaction_version: Mapped[str] = mapped_column(String(16), default="1", nullable=False)
    integrity_status: Mapped[str] = mapped_column(String(24), default="VERIFIED", nullable=False)
    prev_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    row_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False)


class TaskActionRecord(Base):
    """任务动作幂等记录：与任务行锁配合保证同键重放、异键并发仅一个活动操作。"""

    __tablename__ = "task_action_records"
    __table_args__ = (
        UniqueConstraint("task_id", "action", "request_key", name="uq_task_action_request"),
        Index("ix_task_action_task_created", "task_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    task_id: Mapped[int] = mapped_column(ForeignKey("validation_tasks.id", ondelete="CASCADE"), nullable=False)
    attempt_id: Mapped[int | None] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    request_key: Mapped[str] = mapped_column(String(64), nullable=False)
    run_generation: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    job_id: Mapped[int | None] = mapped_column(BigInteger)
    response: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class DiagnosticEvent(Base):
    """统一诊断读模型投影（可重建）：category=audit/timeline/runtime，事实仍在源表。"""

    __tablename__ = "diagnostic_events"
    __table_args__ = (
        Index("ix_diag_proj_time_ev", "project_id", "occurred_at", "event_id"),
        Index("ix_diag_proj_cat_time", "project_id", "category", "occurred_at", "event_id"),
        Index("ix_diag_proj_task_time", "project_id", "task_id", "occurred_at", "event_id"),
        Index("ix_diag_proj_attempt_time", "project_id", "attempt_id", "occurred_at", "event_id"),
        Index("ix_diag_scope_time", "scope", "occurred_at", "event_id"),
        Index("ix_diag_trace_time", "trace_id", "occurred_at", postgresql_where=text("trace_id <> ''")),
        Index("ix_diag_error_time", "project_id", "error_code", "occurred_at", postgresql_where=text("error_code <> ''")),
        Index("ix_diag_job_time", "job_id", "occurred_at", postgresql_where=text("job_id IS NOT NULL")),
        Index("ix_diag_request_id", "request_id", postgresql_where=text("request_id <> ''")),
        Index("ix_diag_operation_id", "operation_id", postgresql_where=text("operation_id <> ''")),
        Index("ix_diag_observed_id", "observed_at", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    schema_version: Mapped[str] = mapped_column(String(16), default="1.0", nullable=False)
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    origin: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    source: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    source_seq: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    occurred_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    observed_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    project_id: Mapped[int | None] = mapped_column(Integer)
    project_scope_key: Mapped[str] = mapped_column(String(96), default="", nullable=False)
    scope: Mapped[str] = mapped_column(String(24), default="project", nullable=False)
    actor_type: Mapped[str] = mapped_column(String(16), default="service", nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    initiator_user_id: Mapped[int | None] = mapped_column(Integer)
    username: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    task_id: Mapped[int | None] = mapped_column(Integer)
    attempt_id: Mapped[int | None] = mapped_column(Integer)
    job_id: Mapped[int | None] = mapped_column(BigInteger)
    job_attempt_no: Mapped[int | None] = mapped_column(Integer)
    sandbox_id: Mapped[int | None] = mapped_column(Integer)
    deployment_run_id: Mapped[int | None] = mapped_column(Integer)
    check_run_id: Mapped[int | None] = mapped_column(Integer)
    endpoint_id: Mapped[int | None] = mapped_column(Integer)
    node_id: Mapped[int | None] = mapped_column(Integer)
    trace_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    request_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    span_id: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    operation_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    stage: Mapped[str] = mapped_column(String(48), default="", nullable=False)
    event_type: Mapped[str] = mapped_column(String(96), nullable=False)
    action: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    severity: Mapped[str] = mapped_column(String(16), default="INFO", nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), default="UNKNOWN", nullable=False)
    error_code: Mapped[str] = mapped_column(String(96), default="", nullable=False)
    message: Mapped[str] = mapped_column(Text, default="", nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(BigInteger)
    object_type: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    object_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    attributes: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    evidence_refs: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    redaction_version: Mapped[str] = mapped_column(String(16), default="1", nullable=False)
    integrity_status: Mapped[str] = mapped_column(String(24), default="VERIFIED", nullable=False)
    audit_id: Mapped[int | None] = mapped_column(BigInteger)
    job_event_id: Mapped[int | None] = mapped_column(BigInteger)


class DiagnosticExport(Base):
    __tablename__ = "diagnostic_exports"
    __table_args__ = (
        Index("ix_export_project_created", "project_id", "created_at", "id"),
        Index("ix_export_state_created", "state", "created_at"),
        Index("ix_export_expires", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id: Mapped[int | None] = mapped_column(Integer)
    project_scope_key: Mapped[str] = mapped_column(String(96), default="", nullable=False)
    scope: Mapped[str] = mapped_column(String(16), default="project", nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    task_id: Mapped[int | None] = mapped_column(Integer)
    attempt_ids: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", nullable=False)
    from_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    to_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    requested_from: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    requested_to: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    categories: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    formats: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    detail: Mapped[str] = mapped_column(String(16), default="standard", nullable=False)
    filters: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    high_watermark: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    state: Mapped[str] = mapped_column(String(24), default="QUEUED", nullable=False)
    progress: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    estimated_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    file_path: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    file_name: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    file_size: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    manifest: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    coverage: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    error: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    job_id: Mapped[int | None] = mapped_column(BigInteger)
    requested_by: Mapped[int | None] = mapped_column(Integer)
    requester_name: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AcceptanceSignoff(Base):
    """不可变签验代次记录：重检/入口变更只追加 invalidated_at，不删除或覆盖历史。"""

    __tablename__ = "acceptance_signoffs"
    __table_args__ = (
        UniqueConstraint("deployment_run_id", "generation", name="uq_signoff_run_generation"),
        Index("ix_signoff_project_time", "project_id", "signed_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    deployment_run_id: Mapped[int] = mapped_column(ForeignKey("deployment_runs.id", ondelete="CASCADE"), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    check_run_id: Mapped[int | None] = mapped_column(Integer)
    entry_config_revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    binding_fingerprint: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    verdict: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    signed_by: Mapped[int | None] = mapped_column(Integer)
    signed_by_name: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    signed_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    invalidated_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    invalidation_reason: Mapped[str] = mapped_column(String(128), default="", nullable=False)


class AccessTicket(Base):
    """一次性 bootstrap 票据与显式时间限制分享票据（只存 hash）。"""

    __tablename__ = "access_tickets"
    __table_args__ = (
        Index("ix_access_ticket_endpoint_kind", "endpoint_id", "kind"),
        Index("ix_access_ticket_expires", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    endpoint_id: Mapped[int] = mapped_column(ForeignKey("application_endpoints.id", ondelete="CASCADE"), nullable=False)
    sandbox_id: Mapped[int] = mapped_column(ForeignKey("sandboxes.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16), default="bootstrap", nullable=False)
    label: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    created_by: Mapped[int | None] = mapped_column(Integer)
    max_uses: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    used_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AccessSession(Base):
    """独立源短期 HttpOnly 会话（Cookie 为 <id>.<secret>，库中只存 hash）。"""

    __tablename__ = "access_sessions"
    __table_args__ = (
        Index("ix_access_session_endpoint_user", "endpoint_id", "user_id"),
        Index("ix_access_session_user", "user_id"),
        Index("ix_access_session_expires", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    endpoint_id: Mapped[int] = mapped_column(ForeignKey("application_endpoints.id", ondelete="CASCADE"), nullable=False)
    sandbox_id: Mapped[int] = mapped_column(ForeignKey("sandboxes.id", ondelete="CASCADE"), nullable=False)
    preview_id: Mapped[str] = mapped_column(ForeignKey("preview_sessions.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    ticket_id: Mapped[str | None] = mapped_column(ForeignKey("access_tickets.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(16), default="user", nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_ip: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ResourceSetting(Base, TimestampMixin):
    """节点/全局资源配额与限制。"""

    __tablename__ = "resource_settings"
    __table_args__ = (UniqueConstraint("scope", "name", name="uq_resource_setting"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scope: Mapped[str] = mapped_column(String(32), default="global")
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    value: Mapped[dict] = mapped_column(JSONB, default=dict)


class WorkerHeartbeat(Base):
    """Worker 心跳（P7-05）：/metrics 据此判断 Worker 存活，空闲时也持续更新。"""

    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_seen_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    current_job_id: Mapped[int | None] = mapped_column(Integer)
    current_stage: Mapped[str] = mapped_column(String(64), default="")
    pid: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


from app.audit_immutable import install_audit_model_guards  # noqa: E402

install_audit_model_guards(AuditLog, Base)

