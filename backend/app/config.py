from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """平台运行配置。生产环境必须显式提供密钥，禁止使用默认弱密钥。"""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="VVP_", extra="ignore")

    env: str = "dev"
    app_name: str = "软件交付环境仿真与兼容性验证平台"

    database_url: str = "postgresql+psycopg://vvp:vvp@127.0.0.1:5432/vvp"

    jwt_secret: str = ""
    jwt_algorithm: str = "HS256"
    access_token_ttl_seconds: int = 8 * 3600

    # 本地制品存储
    storage_root: str = "var/storage"
    max_upload_bytes: int = 20 * 1024**3
    project_upload_pending_bytes: int = Field(default=0, ge=0)  # 0 disables the project limit.
    chunk_size: int = 8 * 1024 * 1024
    upload_session_ttl_seconds: int = 24 * 3600
    # 磁盘告警阈值：剩余空间低于该值（字节）时 /metrics 输出 low_space=1 并写告警日志
    disk_alert_free_bytes: int = 5 * 1024**3

    # Job 队列
    job_lease_seconds: int = 60
    job_heartbeat_seconds: int = 15
    job_poll_seconds: float = 1.0
    job_max_attempts: int = 3
    job_log_max_bytes: int = 32 * 1024 * 1024

    # 预览网关
    preview_token_ttl_seconds: int = 3600
    preview_public_base: str = "http://127.0.0.1:8089"
    # 独立站点域应用访问（V3）：留空表示未配置，端点访问回退到路径预览并声明 Cookie 限制。
    # 生产环境应配置与控制面不同的可注册域（如 verify-apps.example），并配置泛域名 DNS 与 TLS。
    app_access_domain: str = ""
    app_access_public_base: str = ""  # 例如 https://verify-apps.example；主机为 <label>.<app_access_domain>
    app_access_ttl_seconds: int = 3600
    # 控制面 Web 入口（无会话访问 HTML 页面时 302 跳回 /app-auth 完成本人票据授权）
    web_public_base: str = ""
    # Admin API 访问沙箱 SSH relay 的地址（relay 由 Host Agent 暴露）
    sandbox_ssh_host: str = "127.0.0.1"
    preview_backend_host: str = "127.0.0.1"

    # 离线部署资产目录（Docker 静态包、离线镜像等）；只允许从这里取文件上传到 Guest
    runtime_assets_dir: str = "../artifacts/bin"
    # Worker-only mount containing operator-provisioned test credentials by project ID.
    recipe_credentials_dir: str = ""
    # 采集器二进制与 Schema 目录：允许通过 .env 指定（pydantic 不会把 .env 写回进程环境变量）
    collector_bin: str = ""
    schemas_dir: str = ""

    # Host Agent 通信
    tcg_trusted_sha256: str = ""
    agent_timeout_seconds: float = 30.0
    # 创建/启动/重置 Guest 属于长操作：TCG 下 arm64 首次 DHCP 约 90–300s，不能用 30s 默认超时。
    agent_create_timeout_seconds: float = 1800.0
    # Worker 周期回收（到期沙箱 + 清理失败/创建失败待清理），多 Worker 用 advisory lock 串行化。
    reap_interval_seconds: float = 300.0
    node_reconcile_interval_seconds: int = 300

    # 密码策略
    min_password_length: int = 10

    # 构建与版本指纹（由构建/启动脚本注入环境变量）
    app_version: str = "4.1.0"
    build_commit: str = ""
    build_id: str = ""
    service_name: str = "api"

    # 应用 HTTPS 上游验证（默认强制证书链校验，不静默跳过）
    app_upstream_ca_bundle: str = ""

    # 审计、诊断、脱敏与导出策略（运行期策略可在 /system/audit-policy 受控调整并落 ResourceSetting）
    audit_fail_closed: bool = True
    audit_spool_max_bytes: int = 128 * 1024 * 1024
    audit_retention_days: int = 180
    timeline_retention_days: int = 90
    runtime_retention_days: int = 30
    debug_retention_days: int = 14
    export_ttl_days: int = 7
    export_max_bytes: int = 512 * 1024 * 1024
    export_max_uncompressed_bytes: int = 2 * 1024**3
    export_max_concurrent: int = 2
    export_project_daily_quota_bytes: int = 10 * 1024**3
    diag_index_queue_maxsize: int = 10000
    runtime_log_max_bytes: int = 32 * 1024 * 1024
    runtime_log_backup_count: int = 8

    def require_tcg_trust(self, digest: str) -> None:
        from app.errors import ApiError
        import re
        if not re.fullmatch("[a-f0-9]{64}", digest) or digest not in self.tcg_trusted_sha256.split(","):
            raise ApiError("TCG_ARTIFACT_DENIED", "制品摘要未获隔离节点授权", status_code=403)

    def validated_secret(self) -> str:
        if self.env not in {"dev", "test"}:
            if len(self.jwt_secret.encode()) < 32:
                raise RuntimeError("生产环境 VVP_JWT_SECRET 必须至少 32 字节")
            if "://vvp:vvp@" in self.database_url:
                raise RuntimeError("生产环境必须配置独立的数据库凭据")
        if self.jwt_secret:
            return self.jwt_secret
        if self.env in {"dev", "test"}:
            # 仅开发/测试回退：进程内随机，重启后令牌失效，不构成生产弱密钥
            self.jwt_secret = secrets.token_urlsafe(48)
            return self.jwt_secret
        raise RuntimeError("VVP_JWT_SECRET 未配置：生产环境禁止使用默认密钥")

    @property
    def storage_path(self) -> Path:
        p = Path(self.storage_root).resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p


@lru_cache
def get_settings() -> Settings:
    return Settings()
