"""验证报告生成（P6-10/P6-11）。

报告内容固定写盘（内容 + 版本 + 哈希），后续模板变化不影响历史报告。
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import Any

from jinja2 import Environment, select_autoescape
from sqlalchemy import select

from app.acceptance import acceptance_coverage, checklist_out, latest_acceptance
from app.config import get_settings
from app.db import SessionLocal
from app.errors import ApiError
from app.models import (
    AcceptanceChecklist,
    ApplicationEndpoint,
    Artifact,
    CheckRun,
    DeliveryBundle,
    DeploymentContractVersion,
    DeploymentRecipe,
    DeploymentRun,
    DeploymentStep,
    EnvironmentSnapshot,
    OSImage,
    Product,
    ProductVersion,
    Report,
    ReproductionPlan,
    Sandbox,
    SandboxTemplate,
    utcnow,
)
from app.storage.local import storage

TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>{{ title }}</title>
<style>
 body{font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;margin:32px;color:#1f2933;line-height:1.6}
 h1{font-size:24px;border-bottom:2px solid #2563eb;padding-bottom:8px}
 h2{font-size:18px;margin-top:28px;color:#1e40af}
 table{border-collapse:collapse;width:100%;margin:8px 0 16px}
 th,td{border:1px solid #d6dae1;padding:6px 10px;text-align:left;font-size:13px;vertical-align:top;overflow-wrap:anywhere}
 th{background:#f1f5f9}
 .verdict{display:inline-block;padding:4px 12px;border-radius:4px;font-weight:600;color:#fff}
 .PASS_IN_SCOPE{background:#15803d}.CONDITIONAL{background:#b45309}.FAILED{background:#b91c1c}.INCOMPLETE{background:#475569}
 .muted{color:#64748b;font-size:12px}
 code{background:#f8fafc;padding:1px 4px;border-radius:3px}
 @page{size:A4;margin:15mm}
 @media print{
  body{margin:0;color:#111;line-height:1.4}
  h1,h2{break-after:avoid-page}
  tr{break-inside:avoid-page}
  th,td{padding:4px 6px}
  .verdict{border:1px solid #475569;color:#111;background:none}
 }
</style></head><body>
<h1>{{ title }}</h1>
<p class="muted">报告版本 {{ version }} · 生成时间 {{ generated_at }} · 内容哈希 {{ content_hash }}</p>
<p>最终结论：<span class="verdict {{ report.verdict }}">{{ report.verdict }}</span></p>
{% if report.verdict_reason %}<p class="muted">{{ report.verdict_reason }}</p>{% endif %}

<h2>1. 结论拆分</h2>
<table><tr><th>环节</th><th>结论</th><th>说明</th></tr>
{% for row in report.conclusions %}<tr><td>{{ row.stage }}</td><td>{{ row.result }}</td><td>{{ row.note }}</td></tr>{% endfor %}
</table>

<h2>2. 客户环境与 Guest 实测</h2>
<table><tr><th>对象</th><th>值</th></tr>
{% for key, value in report.environment.items() %}<tr><td>{{ key }}</td><td><code>{{ value }}</code></td></tr>{% endfor %}
</table>

<h2>3. 产品与制品</h2>
<table><tr><th>对象</th><th>值</th></tr>
{% for key, value in report.product.items() %}<tr><td>{{ key }}</td><td><code>{{ value }}</code></td></tr>{% endfor %}
</table>
{% if report.bundle %}
<h3>交付集合（多文件）</h3>
<p class="muted">交付包 #{{ report.bundle.id }} {{ report.bundle.name }} v{{ report.bundle.version }} · manifest SHA-256 <code>{{ report.bundle.manifest_sha256 }}</code> · 共 {{ report.bundle.files|length }} 个文件</p>
<table><tr><th>相对路径</th><th>角色</th><th>类型</th><th>大小(字节)</th><th>SHA-256</th></tr>
{% for f in report.bundle.files %}<tr><td><code>{{ f.logical_path }}</code></td><td>{{ f.role }}</td><td>{{ f.kind }}</td><td>{{ f.size_bytes }}</td><td><code>{{ f.sha256 }}</code></td></tr>{% endfor %}
</table>
{% endif %}

<h2>4. 虚拟化后端与 CPU 能力</h2>
<table><tr><th>项</th><th>值</th></tr>
{% for key, value in report.backend.items() %}<tr><td>{{ key }}</td><td>{{ value }}</td></tr>{% endfor %}
</table>
{% if report.probes %}<h2>5. 指令探针与可见能力</h2>
<table><tr><th>能力</th><th>可见</th><th>探针结果</th><th>说明</th></tr>
{% for probe in report.probes %}<tr><td>{{ probe.name }}</td><td>{{ probe.advertised }}</td><td>{{ probe.probe }}</td><td>{{ probe.note }}</td></tr>{% endfor %}
</table>{% endif %}

<h2>6. 复现差异</h2>
{% if report.reproduction.differences %}
<table><tr><th>事实</th><th>目标</th><th>Guest</th><th>级别</th><th>结论</th></tr>
{% for d in report.reproduction.differences %}<tr><td>{{ d.fact_key }}</td><td>{{ d.target }}</td><td>{{ d.guest }}</td><td>{{ d.fidelity }}</td><td>{{ d.status }}</td></tr>{% endfor %}
</table>
{% else %}<p>无差异记录或未绑定目标快照。</p>{% endif %}

<h2>7. 部署步骤</h2>
<table><tr><th>#</th><th>步骤</th><th>退出码</th><th>状态</th><th>耗时(s)</th><th>日志与摘要</th></tr>
{% for s in report.steps %}<tr><td>{{ s.seq }}</td><td>{{ s.name }}{% if s.run_as == 'root' %}<br>Guest root{% endif %}</td>
<td>{{ s.exit_code }}{% if s.expected_exit_code is not none %}<br>预期 {{ s.expected_exit_code }}{% endif %}</td>
<td>{{ s.status }}</td><td>{{ s.duration }}</td><td>{{ s.log }}<br>{{ s.sha256 }}</td></tr>{% endfor %}
</table>

<h2>8. 自动检查</h2>
<table><tr><th>检查项</th><th>状态</th><th>期望</th><th>实际</th></tr>
{% for c in report.checks %}<tr><td>{{ c.name }}</td><td>{{ c.status }}</td><td>{{ c.expected }}</td><td>{{ c.actual }}</td></tr>{% endfor %}
</table>

<h2>9. 应用入口与访问范围</h2>
{% if report.endpoints %}
<table><tr><th>入口</th><th>协议/端口/路径</th><th>来源</th><th>探测结论</th><th>访问范围</th></tr>
{% for e in report.endpoints %}<tr><td>{{ e.name }}</td><td>{{ e.protocol }}://127.0.0.1:{{ e.port }}{{ e.path }}</td><td>{{ e.source }}</td><td>{{ e.probe_status }}</td><td>{{ e.access_scope }}</td></tr>{% endfor %}
</table>
{% else %}<p>本次验证未登记应用入口。</p>{% endif %}
<p class="muted">访问仅限本次验证运行与授权期限；报告不包含任何访问令牌或业务凭据。</p>

<h2>10. 人工验收</h2>
{% if report.checklist %}
<p>清单 v{{ report.checklist.version }} · SHA-256 {{ report.checklist.content_sha256 }} ·
必测覆盖 {{ report.acceptance_coverage.completed_count }}/{{ report.acceptance_coverage.required_count }} ·
签验时间 {{ report.acceptance_signed_at or '尚未签验' }}</p>
{% else %}<p>历史部署未绑定固定验收清单。</p>{% endif %}
{% if report.acceptance %}
<table><tr><th>检查项</th><th>结果</th><th>验收人</th><th>备注</th><th>证据</th></tr>
{% for a in report.acceptance %}<tr><td>{{ a.item }}</td><td>{{ a.status }}</td><td>{{ a.reviewer }}</td><td>{{ a.note }} · {{ a.at }}</td>
<td>{% if a.evidence_artifact_id %}制品 #{{ a.evidence_artifact_id }} · SHA-256 {{ a.evidence_sha256 }}{% endif %} {{ a.attachment }}</td></tr>{% endfor %}
</table>
{% else %}<p>尚未完成人工验收，最终结论不得为无条件通过。</p>{% endif %}

<h2>11. 环境漂移</h2>
<p>状态：{{ report.drift.status }}；共 {{ report.drift.changes|length }} 项变化。</p>
{% if report.drift.changes %}<table><tr><th>事实</th><th>部署前</th><th>部署后</th><th>分类</th></tr>
{% for d in report.drift.changes %}<tr><td>{{ d.fact_key }}</td><td>{{ d.before }}</td><td>{{ d.after }}</td><td>{{ '预期变化' if d.expected else '非预期变化' }}</td></tr>{% endfor %}</table>{% endif %}

<h2>12. 未验证范围与建议</h2>
<ul>{% for item in report.limitations %}<li>{{ item }}</li>{% endfor %}</ul>
<p class="muted">本报告由平台自动生成，证据文件与哈希保存在平台制品存储中；TCG 场景不构成性能或硬件认证结论。</p>
</body></html>
"""


def build_content(session, run: DeploymentRun) -> dict[str, Any]:
    sandbox = session.get(Sandbox, run.sandbox_id)
    artifact = session.get(Artifact, run.artifact_id)
    version = session.get(ProductVersion, run.product_version_id)
    product = session.get(Product, version.product_id) if version else None
    recipe = session.get(DeploymentRecipe, run.recipe_id)
    contract = session.get(DeploymentContractVersion, run.contract_version_id) if run.contract_version_id else None
    plan = session.get(ReproductionPlan, run.plan_id) if run.plan_id else None
    customer_snapshot = session.get(EnvironmentSnapshot, run.snapshot_id) if run.snapshot_id else None
    template = session.get(SandboxTemplate, sandbox.template_id) if sandbox and sandbox.template_id else None
    image = session.get(OSImage, template.os_image_id) if template else None
    bound = run.result or {}
    guest_snapshot_id = bound.get("guest_snapshot_id")
    repro_status = bound.get("repro_status", "UNVERIFIED")
    guest_snapshot = session.get(EnvironmentSnapshot, guest_snapshot_id) if guest_snapshot_id else None
    current_generation = run.check_generation or 1
    latest_checks = session.scalar(
        select(CheckRun)
        .where(CheckRun.deployment_run_id == run.id, CheckRun.generation == current_generation)
        .order_by(CheckRun.id.desc())
        .limit(1)
    )
    records = latest_acceptance(session, run)
    acceptance = list(records.values())
    checklist = session.get(AcceptanceChecklist, run.checklist_id) if run.checklist_id else None
    steps = session.scalars(
        select(DeploymentStep).where(DeploymentStep.run_id == run.id).order_by(DeploymentStep.seq)
    ).all()
    bundle = session.get(DeliveryBundle, run.bundle_id) if run.bundle_id else None
    endpoints = list(session.scalars(select(ApplicationEndpoint).where(
        ApplicationEndpoint.sandbox_id == run.sandbox_id,
        ApplicationEndpoint.project_id == run.project_id,
    ).order_by(ApplicationEndpoint.id)))

    repro = bound.get("reproduction", {})
    checks_summary = (latest_checks.summary if latest_checks else {}) or {}
    drift = run.drift or {"status": "UNKNOWN", "changes": [], "unexpected": []}

    coverage = acceptance_coverage(checklist, records)
    signoff_valid = bool(
        run.acceptance_signed_at is not None
        and run.signoff_state != "NEEDS_REVIEW"
        and (run.signed_check_generation is None or run.signed_check_generation == current_generation)
    )
    acceptance_done = bool(checklist and signoff_valid and not coverage["missing"] and not coverage["blocked"])
    acceptance_all_pass = acceptance_done and not coverage["failed"]
    manual_failed = any(a.status == "FAIL" for a in acceptance)
    checks_failed = any(i.status in {"FAIL", "ERROR"} for i in latest_checks.items) if latest_checks else False
    expected_checks = [
        (check.get("name") or f"{check.get('type')}-{index}", check)
        for index, check in enumerate((recipe.spec or {}).get("checks", []) if recipe else [])
    ]
    expected_names = Counter(name for name, _ in expected_checks)
    optional_paths = {name: check["when_path_exists"] for name, check in expected_checks
                      if check.get("required") is False and check.get("when_path_exists")}
    checks_ok = bool(
        latest_checks and latest_checks.state == "SUCCEEDED"
        and Counter(item.name for item in latest_checks.items) == expected_names
        and any(item.status == "PASS" for item in latest_checks.items)
        and all(
            item.status == "PASS" or (
                item.status == "SKIP" and item.name in optional_paths
                and (item.evidence or {}).get("condition") == {"when_path_exists": optional_paths[item.name], "state": "ABSENT"}
            )
            for item in latest_checks.items
        )
    )
    precheck = "UNKNOWN"
    if plan and plan.run_id:
        from app.models import CompatibilityRun

        compat = session.get(CompatibilityRun, plan.run_id)
        precheck = (compat.summary or {}).get("conclusion", "UNKNOWN") if compat else "UNKNOWN"

    conclusions = [
        {"stage": "L1 静态预检", "result": precheck, "note": "静态通过仅代表预检，不等于部署通过"},
        {"stage": "环境复现", "result": repro_status, "note": "Guest 实测与客户目标比对结果"},
        {"stage": "部署执行", "result": run.state, "note": "真实步骤与退出码见部署步骤"},
        {"stage": "自动检查", "result": "PASS" if checks_ok else ("FAIL" if checks_failed else "INCOMPLETE"), "note": str(checks_summary)},
        {"stage": "人工验收", "result": "FAIL" if manual_failed else ("PASS" if acceptance_all_pass else "INCOMPLETE"),
         "note": f"完成 {coverage['completed_count']}/{coverage['required_count']} 项必测；"
                 + ("已签验" if signoff_valid else ("待复核（复检后签验已失效）" if run.signoff_state == "NEEDS_REVIEW" else "未签验"))},
    ]

    if run.state not in {"SUCCEEDED"}:
        verdict = "FAILED" if run.state in {"FAILED", "CHECKS_FAILED"} else "INCOMPLETE"
        reason = f"部署执行状态为 {run.state}"
    elif precheck == "BLOCKED":
        verdict = "FAILED"
        reason = "静态预检存在 BLOCKER 失败"
    elif checks_failed or checks_summary.get("failed", 0):
        verdict = "FAILED"
        reason = "自动检查存在失败项"
    elif repro_status == "BLOCKED" or bound.get("guest_conclusion") == "BLOCKED":
        verdict = "FAILED"
        reason = "复现门禁被关键差异阻断"
    elif manual_failed:
        verdict, reason = "FAILED", "人工验收失败"
    elif bound.get("diagnostic_mode") or (sandbox and sandbox.backend == "tcg"):
        verdict, reason = "INCOMPLETE", "诊断任务不得签发目标合格结论"
    elif not checks_ok or not customer_snapshot or not guest_snapshot or not contract or not plan:
        verdict, reason = "INCOMPLETE", "客户、Guest、契约、计划或自动检查证据不完整"
    elif (bound.get("image_verification") or {}).get("method") != "agent_boot":
        verdict, reason = "INCOMPLETE", "缺少创建本次 Guest 所绑定的镜像系统实测证据"
    elif (precheck not in {"PASS", "PASS_WITH_RISK"} or bound.get("guest_conclusion") not in {"PASS", "PASS_WITH_RISK"}
          or repro_status not in {"VERIFIED", "DEGRADED"} or drift["status"] == "UNKNOWN"
          or (plan.plan or {}).get("blocking_reasons")):
        verdict, reason = "INCOMPLETE", "关键事实未复核或计划仍存在阻断"
    elif not acceptance_done:
        verdict = "INCOMPLETE"
        reason = "人工验收未完成，不能签发无条件通过"
    elif not acceptance_all_pass:
        verdict = "FAILED"
        reason = "人工验收存在失败项"
    elif repro_status != "VERIFIED" or precheck != "PASS" or bound.get("guest_conclusion") != "PASS" or drift.get("status") != "STABLE" or drift.get("unexpected"):
        verdict = "CONDITIONAL"
        reason = "存在受控差异/静态风险/环境漂移，需人工复核"
    else:
        verdict = "PASS_IN_SCOPE"
        reason = "关键检查、自动检查与人工验收均通过（范围见未验证项）"

    if verdict in {"PASS_IN_SCOPE", "CONDITIONAL"} and not signoff_valid:
        verdict = "INCOMPLETE"
        reason = "当前证据代次尚未完成有效签验或复检后待复核"
        for conclusion in conclusions:
            if conclusion["stage"] == "人工验收":
                conclusion["result"] = "INCOMPLETE"
                conclusion["note"] = conclusion["note"] + "；未有效签验/代次已变更待复核"

    limitations = [
        "仅覆盖本次登记制品与目标环境组合，不构成全部客户环境结论",
        "CPU 可见能力与指令探测分别记录；隐藏 flag 不代表指令必然被禁止",
        "GPU/NPU、物理设备、固件与真实性能未验证",
        "客户正式制品与人工验收缺失时不得视为正式交付验收",
    ]
    if sandbox and sandbox.backend == "tcg":
        limitations.append("TCG 为跨架构功能性模拟，不用于性能与硬件认证结论")
    if plan and plan.plan:
        limitations.extend(plan.plan.get("excluded", [])[:5])

    probes = _extract_probes(guest_snapshot)

    return {
        "verdict": verdict,
        "verdict_reason": reason,
        "conclusions": conclusions,
        "checklist": checklist_out(checklist) if checklist else None,
        "acceptance_coverage": coverage,
        "acceptance_signed_at": run.acceptance_signed_at.isoformat() if run.acceptance_signed_at else None,
        "acceptance_signed_by": run.acceptance_signed_by,
        "check_generation": current_generation,
        "signoff_state": run.signoff_state or ("SIGNED" if run.acceptance_signed_at else "UNSIGNED"),
        "evidence_fingerprint": run.evidence_fingerprint or "",
        "signoff": {
            "valid": signoff_valid,
            "signed_at": run.acceptance_signed_at.isoformat() if run.acceptance_signed_at else None,
            "signed_generation": run.signed_check_generation,
        },
        "environment": {
            "客户快照": f"{customer_snapshot.anonymous_host_alias} @ {customer_snapshot.collected_at.isoformat()}" if customer_snapshot else "未绑定",
            "复现计划": run.plan_id,
            "部署前 Guest 快照哈希": guest_snapshot.raw_sha256 if guest_snapshot else "",
            "Guest 契约复核": bound.get("guest_conclusion", "UNKNOWN"),
            "客户报告哈希": customer_snapshot.raw_sha256 if customer_snapshot else "",
            "Guest 快照": f"#{guest_snapshot.id} {guest_snapshot.anonymous_host_alias}" if guest_snapshot else "未采集",
            "Guest OS": (guest_snapshot.summary or {}).get("key_facts", {}).get("os.id", {}).get("value", "") if guest_snapshot else "",
            "Guest 内核": (guest_snapshot.summary or {}).get("key_facts", {}).get("os.kernel_release", {}).get("value", "") if guest_snapshot else "",
            "复现门禁": repro_status,
        },
        "product": {
            "产品": f"{product.name} {version.version}" if product and version else "",
            "主文件": f"{artifact.name} ({artifact.kind})" if artifact else "",
            "主文件 SHA-256": run.artifact_sha256,
            "制品架构": artifact.arch if artifact else "",
            "部署方式": run.mode,
            "安装策略": (recipe.spec or {}).get("install_strategy", "legacy") if recipe else "",
            "交付包摘要": run.bundle_manifest_sha256 if run.bundle_id else "历史单文件部署",
            "配方": f"{recipe.name} v{recipe.version}" if recipe else "",
            "契约": f"v{contract.version} sha256={contract.content_sha256[:16]}…" if contract and contract.content_sha256 else ("v%s" % contract.version if contract else "未关联"),
        },
        "bundle": (
            {
                "id": bundle.id, "name": bundle.name, "version": bundle.version,
                "manifest_sha256": bundle.manifest_sha256,
                "files": [
                    {"logical_path": f.get("logical_path"), "role": f.get("role"), "kind": f.get("kind"),
                     "size_bytes": f.get("size_bytes"), "sha256": f.get("sha256")}
                    for f in (bundle.files or [])
                ],
            }
            if bundle else None
        ),
        "endpoints": [
            {
                "name": e.name, "protocol": e.protocol, "port": e.port, "path": e.path, "source": e.source,
                "probe_status": e.probe_status,
                "access_scope": ("独立站点域授权短期访问（仅本次运行与授权人，不携带平台凭据）"
                                 if get_settings().app_access_domain.strip()
                                 else "路径预览范围（轻量诊断，Cookie 限制见支持矩阵）"),
            }
            for e in endpoints
        ],
        "backend": {
            "后端": sandbox.backend if sandbox else "",
            "虚拟化": "libvirt + QEMU",
            "系统镜像": image.name if image else "",
            "镜像来源/许可": f"{image.source} / {image.license}" if image else "",
            "CPU 配置": json.dumps(sandbox.cpu_config if sandbox else {}, ensure_ascii=False),
            "资源": json.dumps(sandbox.resources if sandbox else {}, ensure_ascii=False),
            "SSH relay 端口": str(sandbox.ssh_port if sandbox else ""),
        },
        "probes": probes,
        "reproduction": {
            "status": repro_status,
            "differences": repro.get("differences", []),
            "blocked": repro.get("blocked_facts", []),
            "unverified": repro.get("unverified_facts", []),
        },
        "steps": [
            {
                "seq": s.seq,
                "log": s.log_path,
                "sha256": (s.detail or {}).get("log_sha256", ""),
                "name": s.name,
                "exit_code": s.exit_code,
                "expected_exit_code": (s.detail or {}).get("expected_exit_code"),
                "run_as": (s.detail or {}).get("run_as"),
                "status": s.status,
                "duration": (s.detail or {}).get("duration_seconds", ""),
            }
            for s in steps
        ],
        "checks": [
            {"name": c.name, "status": c.status, "expected": c.expected, "actual": c.actual}
            for c in (latest_checks.items if latest_checks else [])
        ],
        "acceptance": [
            {"item": a.item, "status": a.status, "reviewer": a.reviewer_name or a.reviewer_id, "note": a.note,
             "at": a.updated_at.isoformat(), "attachment": a.attachment_ref, "evidence_artifact_id": a.evidence_artifact_id,
             "evidence_sha256": a.evidence_sha256}
            for a in acceptance
        ],
        "drift": drift,
        "limitations": limitations,
    }


def _extract_probes(snapshot: EnvironmentSnapshot | None) -> list[dict[str, Any]]:
    if snapshot is None:
        return []

    probes = []
    for fact in snapshot.facts:
        if fact.fact_key.startswith("cpu.instruction_probe.") and isinstance(fact.value, dict):
            probes.append({"name": fact.fact_key.split(".")[-1], "advertised": fact.value.get("advertised"),
                           "probe": fact.value.get("executed"), "note": fact.value.get("signal") or fact.value.get("instruction")})
    return probes


def generate_report(deployment_run_id: int, *, created_by: int | None = None) -> dict[str, Any]:
    with SessionLocal() as session:
        run = session.get(DeploymentRun, deployment_run_id, with_for_update=True)
        if run is None:
            raise ApiError("NOT_FOUND", "部署运行不存在", status_code=404)
        content = build_content(session, run)
        latest = session.scalar(
            select(Report).where(Report.deployment_run_id == run.id).order_by(Report.version.desc())
        )
        version = (latest.version + 1) if latest else 1
        title = f"验证报告 #{run.id} v{version}"
        content_hash = hashlib.sha256(
            json.dumps(content, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        env = Environment(autoescape=select_autoescape(["html"]))
        html = env.from_string(TEMPLATE).render(
            title=title,
            version=version,
            generated_at=utcnow().isoformat(),
            content_hash=content_hash,
            report=content,
        )
        relative = f"reports/p{run.project_id}/run-{run.id}-v{version}.html"
        _, sha = storage.write_text(relative, html)
        report = Report(
            project_id=run.project_id,
            deployment_run_id=run.id,
            version=version,
            title=title,
            verdict=content["verdict"],
            path=relative,
            sha256=sha,
            content={**content, "content_hash": content_hash},
            created_by=created_by,
        )
        session.add(report)
        session.flush()
        session.commit()
        return {"report_id": report.id, "version": version, "verdict": report.verdict, "path": relative, "sha256": sha}
