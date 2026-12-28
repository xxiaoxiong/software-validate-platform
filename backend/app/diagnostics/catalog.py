"""事件目录与动作归类字典（G01 / G.3）。

权威内存字典：`EVENT_CATALOG: dict[str, dict]`，每项均为可直接 JSON 序列化的字典。
覆盖契约第 3 节全部事件与代码库现有全部 `record_audit(action=...)` 字面量动作；
未显式登记的新动作由 `normalize_event_spec` 按受控前缀归类兜底，绝不抛错阻断诊断读取。
"""
from __future__ import annotations

import ast
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

DOMAINS: dict[str, str] = {
    "identity": "身份与安全",
    "env": "环境与匹配",
    "delivery": "交付与存储",
    "orchestration": "任务编排",
    "node": "节点与 Guest",
    "deploy": "部署与检查",
    "access": "访问与验收",
    "interaction": "交互与平台",
    "platform": "平台运行与自诊断",
}

_TERMINAL_OUTCOMES = {"SUCCEEDED", "FAILED", "CANCELLED", "BLOCKED", "DENIED"}


@dataclass(frozen=True)
class EventSpec:
    event_type: str
    title: str
    domain: str
    default_severity: str = "INFO"
    category: str = "timeline"
    auditable: bool = False
    sampleable: bool = False
    required_context: list[str] = field(default_factory=list)
    description: str = ""
    default_outcome: str = "UNKNOWN"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _build(
    event_type: str,
    title: str,
    domain: str,
    *,
    category: str = "timeline",
    severity: str = "INFO",
    outcome: str = "UNKNOWN",
    auditable: bool | None = None,
    sampleable: bool | None = None,
    required: list[str] | None = None,
    description: str = "",
) -> dict[str, Any]:
    if domain not in DOMAINS:
        domain = "platform"
    if auditable is None:
        auditable = category == "audit"
    if sampleable is None:
        # 安全审计与终态事件一律禁止采样丢弃；默认保守不采样
        is_security = event_type.startswith(("auth.", "security.", "access.session"))
        is_terminal = event_type.endswith((".delete", ".remove", ".signed", ".finished", ".completed")) or outcome in _TERMINAL_OUTCOMES
        sampleable = (not auditable) and (not is_security) and (not is_terminal) and category != "audit"
    req = list(required or [])
    return {
        "event_type": event_type,
        "action": event_type if auditable else "",
        "title": title,
        "domain": domain,
        "domain_title": DOMAINS[domain],
        "default_severity": severity,
        "default_outcome": outcome,
        "category": category,
        "auditable": bool(auditable),
        "sampleable": bool(sampleable),
        "required_context": req,
        "description": description or f"{DOMAINS[domain]}事件：{title}",
    }


EVENT_CATALOG: dict[str, dict[str, Any]] = {}


def _register_many(items: Iterable[tuple[Any, ...]]) -> None:
    for item in items:
        et, title, domain = item[0], item[1], item[2]
        kw = item[3] if len(item) > 3 and isinstance(item[3], dict) else {}
        EVENT_CATALOG[et] = _build(et, title, domain, **kw)


# ---------------------------------------------------------------------------
# 1. 契约第 3 节显式目录（身份安全 / 环境 / 交付 / 编排 / 节点 Guest / 部署 / 访问 / 交互平台）
# ---------------------------------------------------------------------------
_register_many([
    # 身份与安全（全部 audit、禁止采样）
    ("auth.login", "登录成功", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("auth.login_failed", "登录失败", "identity", {"category": "audit", "severity": "WARNING", "outcome": "DENIED", "description": "用户名或密码错误被拒绝的登录尝试（不含密码明文）"}),
    ("auth.account_disabled", "禁用账号登录被拒", "identity", {"category": "audit", "severity": "WARNING", "outcome": "DENIED"}),
    ("auth.logout", "退出登录", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("auth.password_change", "修改密码成功", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("auth.password_change_failed", "修改密码失败", "identity", {"category": "audit", "severity": "WARNING", "outcome": "DENIED"}),
    ("auth.password_reset", "重置密码", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("security.access_denied", "权限拒绝", "identity", {"category": "audit", "severity": "WARNING", "outcome": "DENIED"}),
    ("project.member_change", "项目成员变更", "identity", {"category": "audit", "outcome": "SUCCEEDED", "required": ["project"]}),
    ("project.member_add", "新增项目成员", "identity", {"category": "audit", "outcome": "SUCCEEDED", "required": ["project"]}),
    ("project.member_role", "项目成员角色调整", "identity", {"category": "audit", "outcome": "SUCCEEDED", "required": ["project"]}),
    ("project.member_remove", "移除项目成员", "identity", {"category": "audit", "outcome": "SUCCEEDED", "required": ["project"]}),
    ("user.create", "创建用户账号", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("user.update", "更新用户账号", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("user.role_change", "用户角色变更", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("endpoint.access_issue", "签发应用访问授权", "identity", {"category": "audit", "outcome": "SUCCEEDED", "required": ["project", "endpoint"]}),
    ("endpoint.access_revoke", "撤销应用访问授权", "identity", {"category": "audit", "outcome": "SUCCEEDED", "required": ["project", "endpoint"]}),
    ("endpoint.share_create", "创建应用分享链接", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("endpoint.share_revoke", "撤销应用分享链接", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("access.session_create", "创建应用访问会话", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("access.session_revoke", "撤销应用访问会话", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("diagnostic.view", "查看诊断详情", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("diagnostic.log_view", "读取受控日志段", "identity", {"category": "audit", "outcome": "SUCCEEDED", "required": ["project"]}),
    ("diagnostic.access_denied", "诊断资源访问被拒", "identity", {"category": "audit", "severity": "WARNING", "outcome": "DENIED"}),
    ("diagnostic.export_create", "创建诊断导出", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("diagnostic.export_completed", "诊断导出完成", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("diagnostic.export_download", "下载诊断导出包", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("diagnostic.export_download_denied", "下载诊断包被拒", "identity", {"category": "audit", "severity": "WARNING", "outcome": "DENIED"}),
    ("diagnostic.export_cancel", "取消诊断导出", "identity", {"category": "audit", "outcome": "CANCELLED"}),
    ("diagnostic.export_failed", "诊断导出失败", "identity", {"category": "audit", "severity": "ERROR", "outcome": "FAILED"}),
    ("diagnostic.export_denied", "诊断导出权限失效被拒", "identity", {"category": "audit", "severity": "WARNING", "outcome": "DENIED"}),
    ("retention.policy_change", "修改审计保留策略", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("retention.cleanup", "执行受控审计保留清理", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("retention.exports_expired", "过期导出包保留清理", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    # 环境与匹配
    ("environment.import", "导入客户环境采集报告", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("environment.import.duplicate", "重复导入环境报告（幂等）", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("environment.snapshot_import", "导入环境快照", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("environment.snapshot_delete", "删除环境快照", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("environment.profile_delete", "删除环境画像", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("environment.delete", "删除环境数据", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("environment.raw_read", "查看环境原始报告", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("environment.diff", "环境差异比对", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("customer.create", "新建客户档案", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("customer.delete", "删除客户档案", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("template.recommend", "推荐复现模板", "env", {"category": "timeline", "outcome": "SUCCEEDED", "sampleable": True}),
    ("compatibility.run", "执行兼容性匹配", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("compatibility.run_create", "创建兼容性匹配任务", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("contract.create", "新建部署契约", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("contract.update", "更新部署契约草稿", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("contract.publish", "发布部署契约版本", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("plan.create", "生成复现计划", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("plan.confirm", "确认复现计划", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("plan.revise", "修订复现计划", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("risk.acknowledged", "确认兼容风险", "env", {"category": "audit", "outcome": "SUCCEEDED"}),
    # 交付与存储
    ("artifact.upload_init", "初始化制品上传会话", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("artifact.upload_abort", "取消制品上传会话", "delivery", {"category": "audit", "outcome": "CANCELLED"}),
    ("artifact.upload_finalizing", "制品进入后台校验阶段", "delivery", {"category": "timeline", "outcome": "STARTED"}),
    ("artifact.upload_complete", "制品上传完成", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("artifact.finalize_failed", "制品后台校验失败", "delivery", {"category": "audit", "severity": "ERROR", "outcome": "FAILED"}),
    ("artifact.analyze", "分析制品内容", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("artifact.download", "下载交付制品", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("artifact.delete", "删除交付制品", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("bundle.create", "创建交付集合", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("bundle.update", "更新交付集合", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("bundle.revise", "修订交付集合", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("bundle.publish", "发布交付集合", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("bundle.freeze", "冻结交付集合", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("bundle.delete", "删除交付集合", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("capacity.estimate", "估算存储容量", "delivery", {"category": "timeline", "outcome": "SUCCEEDED"}),
    ("capacity.enospc", "存储空间不足告警", "delivery", {"category": "timeline", "severity": "ERROR", "outcome": "FAILED"}),
    ("product.create", "新建产品", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("product.update", "更新产品信息", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("product.version_create", "新建产品版本", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("recipe.create", "创建部署配方", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("recipe.update", "更新部署配方", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("recipe.draft_create", "创建配方草稿", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("recipe.draft_save", "保存配方草稿", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("recipe.publish", "发布部署配方", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    # 任务编排
    ("validation.create", "创建验证任务", "orchestration", {"category": "audit", "outcome": "SUCCEEDED", "required": ["project", "task"]}),
    ("validation.delete", "删除验证任务", "orchestration", {"category": "audit", "outcome": "SUCCEEDED", "required": ["project", "task"]}),
    ("validation.bind", "绑定验证任务环境", "orchestration", {"category": "audit", "outcome": "SUCCEEDED", "required": ["project", "task"]}),
    ("validation.draft_save", "保存任务草稿关键变更", "orchestration", {"category": "audit", "outcome": "SUCCEEDED", "required": ["task"]}),
    ("validation.orchestrate", "启动任务编排", "orchestration", {"category": "audit", "outcome": "STARTED", "required": ["task"]}),
    ("validation.orchestrate_resume", "恢复任务编排", "orchestration", {"category": "audit", "outcome": "STARTED", "required": ["task"]}),
    ("task.action", "执行任务动作", "orchestration", {"category": "timeline", "outcome": "STARTED", "required": ["task"]}),
    ("attempt.created", "创建验证尝试", "orchestration", {"category": "timeline", "outcome": "SUCCEEDED", "required": ["task", "attempt"]}),
    ("stage.transition", "阶段状态迁移", "orchestration", {"category": "timeline", "outcome": "UNKNOWN", "required": ["task", "attempt"], "sampleable": False}),
    ("job.queued", "任务入队", "orchestration", {"category": "timeline", "outcome": "STARTED", "required": ["job"]}),
    ("job.claimed", "Worker 领取任务", "orchestration", {"category": "timeline", "outcome": "STARTED", "required": ["job"]}),
    ("job.heartbeat_lost", "Job 心跳丢失", "orchestration", {"category": "timeline", "severity": "WARNING", "outcome": "UNKNOWN", "required": ["job"]}),
    ("job.retry", "Job 失败后重试", "orchestration", {"category": "timeline", "severity": "WARNING", "outcome": "STARTED", "required": ["job"]}),
    ("job.timeout", "Job 执行超时", "orchestration", {"category": "timeline", "severity": "ERROR", "outcome": "FAILED", "required": ["job"]}),
    ("job.timeout_finished", "Job 超时终止", "orchestration", {"category": "timeline", "severity": "ERROR", "outcome": "FAILED", "required": ["job"]}),
    ("job.cancel", "取消后台 Job", "orchestration", {"category": "audit", "outcome": "CANCELLED", "required": ["job"]}),
    ("job.cancelled", "Job 已取消", "orchestration", {"category": "timeline", "severity": "WARNING", "outcome": "CANCELLED", "required": ["job"]}),
    ("job.succeeded", "Job 执行成功", "orchestration", {"category": "timeline", "outcome": "SUCCEEDED", "required": ["job"], "sampleable": False}),
    ("job.failed", "Job 执行失败", "orchestration", {"category": "timeline", "severity": "ERROR", "outcome": "FAILED", "required": ["job"], "sampleable": False}),
    ("job.lease_recovered", "过期租约恢复", "orchestration", {"category": "timeline", "severity": "WARNING", "outcome": "UNKNOWN", "required": ["job"]}),
    ("worker.recovery", "Worker 重启恢复", "orchestration", {"category": "timeline", "outcome": "SUCCEEDED"}),
    ("worker.started", "Worker 进程启动", "orchestration", {"category": "timeline", "outcome": "SUCCEEDED"}),
    ("lock.conflict", "并发锁冲突", "orchestration", {"category": "timeline", "severity": "WARNING", "outcome": "BLOCKED", "sampleable": True}),
    ("idempotency.replay", "幂等键重放命中", "orchestration", {"category": "timeline", "outcome": "SKIPPED", "sampleable": True}),
    # 节点与 Guest
    ("node.create", "登记执行节点", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("node.register", "执行节点注册", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("node.sync", "同步执行节点信息", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("node.admission", "调整节点准入状态", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("node.selfcheck", "节点自检", "node", {"category": "timeline", "outcome": "SUCCEEDED"}),
    ("image.verify", "镜像哈希核验", "node", {"category": "timeline", "outcome": "SUCCEEDED"}),
    ("image.validate", "镜像可用性验证", "node", {"category": "timeline", "outcome": "SUCCEEDED"}),
    ("os_image.create", "登记 OS 镜像", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("os_image.verify", "核验 OS 镜像", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("os_image.probe", "探测 OS 镜像内容", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("os_image.invalidate", "作废 OS 镜像", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("sandbox_template.create", "创建沙箱模板", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("sandbox_template.duplicate", "复制沙箱模板", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("sandbox.create", "申请创建沙箱", "node", {"category": "audit", "outcome": "STARTED"}),
    ("sandbox.create.started", "开始创建虚拟机", "node", {"category": "timeline", "outcome": "STARTED"}),
    ("sandbox.create.finished", "虚拟机创建完成", "node", {"category": "timeline", "outcome": "SUCCEEDED", "sampleable": False}),
    ("sandbox.create.failed", "虚拟机创建失败", "node", {"category": "timeline", "severity": "ERROR", "outcome": "FAILED", "sampleable": False}),
    ("sandbox.start", "启动沙箱", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("sandbox.stop", "停止沙箱", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("sandbox.reset", "重置沙箱", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("sandbox.delete", "删除沙箱", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("sandbox.extend", "延长沙箱租期", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("sandbox.egress_revoke", "撤销沙箱出站网络", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("sandbox.state.changed", "沙箱状态变化", "node", {"category": "timeline", "outcome": "UNKNOWN", "sampleable": False}),
    ("sandbox.qemu_mode", "QEMU 虚拟化模式确认", "node", {"category": "timeline", "outcome": "SUCCEEDED"}),
    ("sandbox.reap", "自动回收过期沙箱", "node", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("transfer.file", "Guest 文件传输摘要", "node", {"category": "timeline", "outcome": "SUCCEEDED", "sampleable": True}),
    ("disk.watermark", "磁盘水位告警", "node", {"category": "timeline", "severity": "WARNING", "outcome": "UNKNOWN"}),
    ("network.failed", "网络连接失败", "node", {"category": "timeline", "severity": "ERROR", "outcome": "FAILED"}),
    # 部署与检查
    ("deployment.create", "创建部署运行", "deploy", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("deployment.step.started", "部署步骤开始", "deploy", {"category": "timeline", "outcome": "STARTED", "required": ["attempt"]}),
    ("deployment.step.finished", "部署步骤结束", "deploy", {"category": "timeline", "outcome": "UNKNOWN", "required": ["attempt"], "sampleable": False}),
    ("deployment.finished", "部署运行结束", "deploy", {"category": "timeline", "outcome": "UNKNOWN", "sampleable": False}),
    ("checks.rerun_started", "开始重新检查", "deploy", {"category": "timeline", "outcome": "STARTED"}),
    ("checks.rerun", "发起检查复检", "deploy", {"category": "audit", "outcome": "STARTED"}),
    ("checks.rerun_queued", "检查复检已入队", "deploy", {"category": "audit", "outcome": "STARTED"}),
    ("product.resolve", "解析产品交付信息", "delivery", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("checks.rerun_finished", "重新检查完成", "deploy", {"category": "timeline", "outcome": "UNKNOWN", "sampleable": False}),
    ("manual.session_start", "开启手工安装会话", "deploy", {"category": "audit", "outcome": "STARTED"}),
    ("manual.session_verify", "手工安装会话验证", "deploy", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("manual.session_convert", "手工会话转为正式配方", "deploy", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("manual.session_update", "更新手工安装步骤记录", "deploy", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("drift.detected", "检测到配置漂移", "deploy", {"category": "timeline", "severity": "WARNING", "outcome": "BLOCKED"}),
    # 访问与验收
    ("endpoint.declare", "声明应用入口", "access", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("endpoint.update", "更新应用入口", "access", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("endpoint.delete", "删除应用入口", "access", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("endpoint.probe", "手动触发入口探测", "access", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("endpoint.probe.finished", "入口探测完成", "access", {"category": "timeline", "outcome": "UNKNOWN"}),
    ("gateway.request", "网关请求摘要", "access", {"category": "runtime", "outcome": "UNKNOWN", "sampleable": True}),
    ("acceptance.checklist_publish", "发布验收检查清单", "access", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("acceptance.submit", "提交业务验收结果", "access", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("acceptance.signed", "完成验收签验", "access", {"category": "audit", "outcome": "SUCCEEDED", "sampleable": False}),
    ("acceptance.signoff_invalidated", "签验因复检/入口变更失效", "access", {"category": "audit", "severity": "WARNING", "outcome": "SUCCEEDED", "sampleable": False}),
    ("report.generate", "生成验证报告", "access", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("report.download", "下载验证报告", "access", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("report.delete", "删除历史验证报告", "access", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("preview.create", "创建应用预览", "access", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("preview.revoke", "撤销应用预览", "access", {"category": "audit", "outcome": "SUCCEEDED"}),
    # 交互与平台
    ("terminal.open", "打开终端会话", "interaction", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("terminal.connect", "连接终端会话", "interaction", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("terminal.close", "显式关闭终端会话", "interaction", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("terminal.exit", "终端会话结束（自然退出/断开）", "interaction", {"category": "audit", "outcome": "SUCCEEDED", "sampleable": False}),
    ("sandbox.file_write", "Guest 写入文件元数据", "interaction", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("sandbox.file_upload_init", "初始化 Guest 文件上传", "interaction", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("sandbox.file_upload", "上传文件到 Guest", "interaction", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("sandbox.file_download", "从 Guest 下载文件", "interaction", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("sandbox.artifact_copy", "制品复制到 Guest", "interaction", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("read_ticket.revoke", "撤销一次性读取票据", "identity", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("api.error", "API 请求异常", "platform", {"category": "runtime", "severity": "ERROR", "outcome": "FAILED"}),
    ("service.started", "服务进程启动", "platform", {"category": "runtime", "outcome": "SUCCEEDED", "sampleable": False}),
    ("service.error", "服务运行异常", "platform", {"category": "runtime", "severity": "ERROR", "outcome": "FAILED"}),
    ("audit.spool_replayed", "审计 spool 重放完成", "platform", {"category": "runtime", "outcome": "SUCCEEDED"}),
    ("audit.spool_gap", "审计 spool 缺口告警", "platform", {"category": "runtime", "severity": "CRITICAL", "outcome": "FAILED"}),
    ("diagnostics.dropped", "诊断索引队列丢弃计数", "platform", {"category": "runtime", "severity": "WARNING", "outcome": "UNKNOWN"}),
    ("knowledge.create", "新建知识库条目", "platform", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("knowledge.update", "更新知识库条目", "platform", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("knowledge.delete", "删除知识库条目", "platform", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("project.create", "创建项目", "platform", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("project.update", "更新项目信息", "platform", {"category": "audit", "outcome": "SUCCEEDED"}),
    ("project.sandbox_quota", "调整项目沙箱配额", "platform", {"category": "audit", "outcome": "SUCCEEDED"}),
])

# 前缀规则用于兜底分类（按特异性从高到低匹配）
_PREFIX_RULES: list[tuple[str, str, str]] = [
    ("auth.", "identity", "audit"), ("security.", "identity", "audit"),
    ("project.member", "identity", "audit"), ("user.", "identity", "audit"),
    ("access.", "identity", "audit"), ("retention.", "identity", "audit"),
    ("diagnostic.", "identity", "audit"), ("read_ticket.", "identity", "audit"),
    ("endpoint.access", "identity", "audit"), ("endpoint.share", "identity", "audit"),
    ("environment.", "env", "audit"), ("customer.", "env", "audit"),
    ("compatibility.", "env", "audit"), ("contract.", "env", "audit"), ("plan.", "env", "audit"),
    ("risk.", "env", "audit"), ("template.recommend", "env", "timeline"),
    ("artifact.", "delivery", "audit"), ("upload.", "delivery", "audit"),
    ("bundle.", "delivery", "audit"), ("product.", "delivery", "audit"),
    ("recipe.", "delivery", "audit"), ("capacity.", "delivery", "timeline"),
    ("validation.", "orchestration", "audit"), ("task.", "orchestration", "timeline"),
    ("attempt.", "orchestration", "timeline"), ("stage.", "orchestration", "timeline"),
    ("job.", "orchestration", "timeline"), ("worker.", "orchestration", "timeline"),
    ("lock.", "orchestration", "timeline"), ("idempotency.", "orchestration", "timeline"),
    ("sandbox.file", "interaction", "audit"), ("terminal.", "interaction", "audit"),
    ("node.", "node", "audit"), ("os_image.", "node", "audit"), ("image.", "node", "timeline"),
    ("sandbox_template.", "node", "audit"), ("sandbox.", "node", "audit"),
    ("transfer.", "node", "timeline"), ("disk.", "node", "timeline"), ("network.", "node", "timeline"),
    ("deployment.", "deploy", "audit"), ("checks.", "deploy", "timeline"),
    ("manual.", "deploy", "audit"), ("drift.", "deploy", "timeline"),
    ("endpoint.", "access", "audit"), ("gateway.", "access", "runtime"),
    ("acceptance.", "access", "audit"), ("report.", "access", "audit"), ("preview.", "access", "audit"),
    ("api.", "platform", "runtime"), ("service.", "platform", "runtime"),
    ("audit.", "platform", "runtime"), ("diagnostics.", "platform", "runtime"),
    ("project.", "platform", "audit"), ("knowledge.", "platform", "audit"),
]

_ACTION_NOUN_TITLES = {
    "create": "创建", "update": "更新", "delete": "删除", "remove": "移除", "add": "新增",
    "publish": "发布", "verify": "核验", "start": "启动", "stop": "停止", "reset": "重置",
    "open": "打开", "close": "关闭", "connect": "连接", "download": "下载", "upload": "上传",
    "import": "导入", "export": "导出", "run": "执行", "cancel": "取消", "login": "登录",
    "logout": "登出", "failed": "失败", "revoke": "撤销", "confirm": "确认", "sync": "同步",
}


def normalize_event_spec(action_or_type: str | None) -> dict[str, Any]:
    """返回精确目录项副本，或按受控前缀推导的兜底规格（带 exact_match 标记）。"""
    key = str(action_or_type or "").strip()[:96] or "unknown.event"
    if key in EVENT_CATALOG:
        out = dict(EVENT_CATALOG[key])
        out["exact_match"] = True
        return out
    domain, category = "platform", ("audit" if not key.startswith(("api.", "service.", "gateway.", "audit.spool", "diagnostics.")) else "runtime")
    prefix_hit = ""
    for prefix, d, cat in _PREFIX_RULES:
        if key.startswith(prefix) and len(prefix) > len(prefix_hit):
            domain, category, prefix_hit = d, cat, prefix
    tokens = [t for t in key.replace("_", ".").split(".") if t]
    last = tokens[-1] if tokens else key
    verb = _ACTION_NOUN_TITLES.get(last.lower(), "")
    suffix = " · ".join(tokens[-2:]) if len(tokens) >= 2 else key
    title = f"{DOMAINS[domain]}·{suffix}" if not verb else f"{DOMAINS[domain]}·{suffix}（{verb}）"
    outcome = "UNKNOWN"
    sev = "INFO"
    if "failed" in key or key.endswith(".error"):
        outcome, sev = "FAILED", "ERROR"
    elif "denied" in key or "forbidden" in key:
        outcome, sev = "DENIED", "WARNING"
    elif key.endswith((".delete", ".create", ".publish", ".login")):
        outcome = "SUCCEEDED"
    spec = _build(
        key, title[:120], domain, category=category, severity=sev, outcome=outcome,
        auditable=(category == "audit"), sampleable=False,
        description=f"未在显式字典登记的 {DOMAINS[domain]} 动作，由前缀规则 {prefix_hit or 'default'} 兜底归类",
    )
    spec["exact_match"] = False
    return spec


def title_for(event_type: str | None) -> str:
    """中文人话事件名；未登记事件给可读兜底，不返回空串。"""
    key = str(event_type or "").strip()
    if not key:
        return "未知事件"
    if key in EVENT_CATALOG:
        return str(EVENT_CATALOG[key]["title"])
    return str(normalize_event_spec(key)["title"])


def catalog_list() -> list[dict[str, Any]]:
    return [dict(item) for item in sorted(EVENT_CATALOG.values(), key=lambda x: (x["domain"], x["event_type"]))]


def scan_record_audit_actions(app_dir: Path | None = None) -> dict[str, Any]:
    """用 AST 扫描 `record_audit(action=...)` 调用点，统计精确目录覆盖与兜底映射情况。"""
    base = app_dir or Path(__file__).resolve().parents[1]
    literal_actions: set[str] = set()
    call_sites = 0
    dynamic_sites: list[str] = []
    for path in sorted(base.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            fname = func.id if isinstance(func, ast.Name) else (func.attr if isinstance(func, ast.Attribute) else "")
            if fname != "record_audit":
                continue
            call_sites += 1
            found = False
            for kw in node.keywords:
                if kw.arg != "action":
                    continue
                if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    if re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[A-Za-z0-9_]+)+", kw.value.value):
                        literal_actions.add(kw.value.value)
                        found = True
                else:
                    strs = [
                        sub.value for sub in ast.walk(kw.value)
                        if isinstance(sub, ast.Constant) and isinstance(sub.value, str)
                        and re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[A-Za-z0-9_]+)+", sub.value)
                    ]
                    # 拼接形式 "environment.import" + ".duplicate" 同时补全拼接后的完整动作名
                    if isinstance(kw.value, ast.BinOp) and isinstance(kw.value.left, ast.Constant):
                        concat_base = str(kw.value.left.value or "")
                        for sub in ast.walk(kw.value.right):
                            if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and sub.value.startswith("."):
                                literal_actions.add(concat_base + sub.value)
                    if strs:
                        literal_actions.update(strs)
                        found = True
            if not found:
                dynamic_sites.append(f"{path.relative_to(base).as_posix()}:{node.lineno}")
    exact = sorted(a for a in literal_actions if a in EVENT_CATALOG)
    fallback = sorted(a for a in literal_actions if a not in EVENT_CATALOG)
    total = len(literal_actions)
    return {
        "record_audit_call_sites": call_sites,
        "distinct_literal_actions": total,
        "exact_matched_count": len(exact),
        "fallback_mapped_count": len(fallback),
        "exact_match_ratio": (len(exact) / total) if total else 1.0,
        "missing_from_catalog": fallback,
        "dynamic_action_call_sites": dynamic_sites,
        "fallback_titles": {a: normalize_event_spec(a)["title"] for a in fallback},
        "catalog_total_entries": len(EVENT_CATALOG),
        "domains": sorted({v["domain"] for v in EVENT_CATALOG.values()}),
    }
