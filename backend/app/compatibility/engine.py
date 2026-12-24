"""兼容性判定引擎（P3-06/P3-08）。

结论规则：
- BLOCKER 失败 → BLOCKED；关键未知 → UNVERIFIED；
- 建议项失败不因其他通过项而消失，整体记 RISK；
- 静态通过只代表 L1 预检结论，不等于部署通过。
"""
from __future__ import annotations

import json
from functools import lru_cache
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.compatibility.comparators import COMPARATOR_VERSION, evaluate_fact
from app.compatibility.cpu import detect_baseline, normalize_arch
from app.compatibility import knowledge
from app.models import (
    Artifact,
    CompatibilityItem,
    CompatibilityRun,
    DeploymentContractVersion,
    EnvironmentFact,
    EnvironmentSnapshot,
    ProductVersion,
)

ENGINE_VERSION = "1.0"
SEVERITIES = {"blocker", "warn", "info"}
RESULT_ORDER = {"FAIL": 0, "UNVERIFIED": 1, "RISK": 2, "PASS": 3, "NOT_APPLICABLE": 4}
ARCH_INDEPENDENT_KINDS = {"script", "config", "compose"}


class ContractRuleError(ValueError):
    pass


@lru_cache
def _contract_schema() -> dict | None:
    """部署契约 JSON Schema（P3-03）：与 shared/schemas/deployment-contract.schema.json 同源。"""
    try:
        from app.environment.normalize import schemas_dir

        path = schemas_dir() / "deployment-contract.schema.json"
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def validate_rules(rules: list[dict]) -> list[str]:
    errors: list[str] = []
    if not isinstance(rules, list) or not rules:
        return ["契约必须是非空规则数组"]
    seen: set[str] = set()
    for i, rule in enumerate(rules):
        if not isinstance(rule, dict):
            errors.append(f"rules[{i}] 不是对象")
            continue
        rule_id = rule.get("id")
        if not rule_id or not isinstance(rule_id, str):
            errors.append(f"rules[{i}] 缺少字符串 id")
        elif rule_id in seen:
            errors.append(f"规则 id 重复: {rule_id}")
        else:
            seen.add(rule_id)
        if not rule.get("fact_key") and not rule.get("builtin"):
            errors.append(f"rules[{i}] 缺少 fact_key")
        if not rule.get("operator"):
            errors.append(f"rules[{i}] 缺少 operator")
        if rule.get("severity", "warn") not in SEVERITIES:
            errors.append(f"rules[{i}] severity 非法: {rule.get('severity')}")
        if rule.get("fidelity") and rule["fidelity"] not in {"EXACT", "EQUIVALENT", "CONTROLLED", "EXCLUDED"}:
            errors.append(f"rules[{i}] fidelity 非法")
    schema = _contract_schema()
    if schema is not None:
        try:
            import jsonschema
        except ImportError:  # 缺库时保留上面的显式关键字段校验，不静默跳过
            pass
        else:
            try:
                jsonschema.Draft7Validator(schema).validate({"rules": rules})
            except jsonschema.ValidationError as exc:
                location = "/".join(str(p) for p in exc.absolute_path) or "<root>"
                errors.append(f"契约 Schema 校验失败 {location}: {exc.message}")
    return errors


def _fact_index(snapshot: EnvironmentSnapshot, facts: list[EnvironmentFact]) -> dict[tuple[str, str, str], EnvironmentFact]:
    return {(f.scope, f.subject_id, f.fact_key): f for f in facts}


def _condition_matches(condition: dict | None, index: dict[tuple[str, str, str], EnvironmentFact]) -> bool:
    if not condition:
        return True
    key = (condition.get("scope", "host"), condition.get("subject_id", ""), condition.get("fact_key", ""))
    fact = index.get(key)
    if fact is None:
        return False
    outcome = evaluate_fact(
        operator=condition.get("operator", "eq"),
        actual=fact.value,
        expected=condition.get("expected"),
        scheme=condition.get("scheme", "generic"),
        actual_status=fact.status,
    )
    return outcome.result == "PASS"


def _builtin_rules(snapshot: EnvironmentSnapshot, artifact: Artifact | None, facts: list[EnvironmentFact]) -> list[dict]:
    rules: list[dict] = []
    target_arch = ""
    for fact in facts:
        if fact.fact_key == "cpu.arch" and fact.status == "COLLECTED":
            target_arch = normalize_arch(str(fact.value))
    if artifact is not None:
        rules.append(
            {
                "id": "BUILTIN-ARCH",
                "title": "制品架构与目标主机架构一致性",
                "builtin": "arch_match",
                "operator": "eq",
                "severity": "blocker",
                "fidelity": "EXACT",
                "expected": (artifact.analysis or {}).get("architectures") or artifact.arch or "unknown",
                "actual": target_arch,
                "rationale": "不同架构的可执行文件/镜像无法在目标 CPU 上直接运行",
                "remediation": "提供目标架构制品，或改用跨架构模拟做功能性验证（不等同实机认证）",
            }
        )
        kind = artifact.kind
        package_manager = next(
            (str(f.value) for f in facts if f.fact_key == "os.package_manager" and f.status == "COLLECTED"), ""
        )
        rules.append(
            {
                "id": "BUILTIN-PKG",
                "title": "包格式与目标包管理器一致性",
                "builtin": "package_manager",
                "operator": "eq",
                "severity": "blocker",
                "fidelity": "EXACT",
                "expected": kind,
                "actual": package_manager,
                "rationale": "rpm 与 deb 包格式互不兼容",
                "remediation": "提供目标发行版可安装的包格式",
            }
        )
        free_bytes = next(
            (
                f.value
                for f in facts
                if f.fact_key.startswith("storage.path.") and f.fact_key.endswith(".free_bytes") and f.status == "COLLECTED"
            ),
            None,
        )
        if isinstance(free_bytes, (int, float)):
            rules.append(
                {
                    "id": "BUILTIN-DISK",
                    "title": "目标磁盘剩余空间是否满足制品与运行余量",
                    "builtin": "disk_space",
                    "operator": "gte",
                    "severity": "warn",
                    "fidelity": "CONTROLLED",
                    "expected": int(artifact.size_bytes * 3),
                    "actual": int(free_bytes),
                    "rationale": "制品解压、镜像层与运行数据需要约 3 倍空间余量",
                    "remediation": "清理目标磁盘或调整部署路径",
                }
            )
    rules.append(
        {
            "id": "BUILTIN-BASELINE",
            "title": "CPU 可见能力基线识别",
            "builtin": "cpu_baseline",
            "operator": "exists",
            "severity": "info",
            "fidelity": "EXACT",
            "expected": "可识别的 x86-64 基线（仅记录，不代表指令被禁止）",
            "actual": "",
            "rationale": "基线由已验证规则推导，需 Guest 内探针验证实际指令行为",
            "remediation": "在 Guest 内运行指令探针并记录执行结果",
        }
    )
    rules.append(
        {
            "id": "KB-EXTERNAL-API",
            "title": "外部依赖 API 可达性",
            "builtin": "external_api",
            "operator": "eq",
            "severity": "warn",
            "fidelity": "CONTROLLED",
            "rationale": "报告声明了外部依赖时，目标必须能解析并连通对应端点；未声明则不适用",
            "remediation": "开通目标到外部端点的网络策略，或改为离线依赖",
        }
    )
    return rules


def _knowledge_rules(facts: list[EnvironmentFact], artifact: Artifact | None) -> list[dict]:
    """把版本化知识库规则展开成引擎可求值的规则（选择报告中真实存在的首选事实键）。"""
    present_keys = {fact.fact_key for fact in facts}
    expanded: list[dict] = []
    kb = knowledge.kb_version()
    for rule in knowledge.rules_for(artifact.kind if artifact else None):
        keys = rule["fact_keys"]
        selected = next((key for key in keys if key in present_keys), keys[0])
        expanded.append(
            {
                "id": rule["id"],
                "title": rule.get("title", ""),
                "fact_key": selected,
                "operator": rule["operator"],
                "expected": rule.get("expected"),
                "scheme": rule.get("scheme", "generic"),
                "severity": rule.get("severity", "warn"),
                "fidelity": rule.get("fidelity", "CONTROLLED"),
                "missing_policy": rule.get("missing_policy", "UNVERIFIED"),
                "rationale": rule.get("rationale", ""),
                "remediation": rule.get("remediation", ""),
                "_source": "knowledge",
                "_kb_version": kb,
            }
        )
    return expanded


def _evaluate_builtin(
    rule: dict,
    *,
    snapshot: EnvironmentSnapshot,
    artifact: Artifact | None,
    facts: list[EnvironmentFact],
) -> tuple[str, Any, str, str, dict]:
    builtin = rule["builtin"]
    if builtin == "arch_match":
        if artifact is None:
            return "UNVERIFIED", None, "未关联制品", "", {}
        if artifact.kind in ARCH_INDEPENDENT_KINDS:
            return "NOT_APPLICABLE", artifact.kind, "脚本/配置/Compose 与架构无关", "需目标运行时兼容", {"artifact_kind": artifact.kind}
        actual = next(
            (f.value for f in facts if f.fact_key == "cpu.arch" and f.status == "COLLECTED"),
            None,
        )
        analysis = artifact.analysis or {}
        architectures = analysis.get("architectures")
        if architectures is not None:
            if analysis.get("status") != "OK" or not architectures:
                return "UNVERIFIED", actual, "容器制品架构未完整确认", "修复镜像归档或重新分析制品", {}
        elif artifact.arch:
            architectures = [normalize_arch(artifact.arch)]
        else:
            return "UNVERIFIED", actual, "制品架构未识别（分析未给出 architecture）", "补充制品元数据或提供带架构信息的制品", {}
        if actual is None:
            return "UNVERIFIED", None, "目标架构事实缺失或未采集", "重新采集 cpu.arch", {}
        target_arch = normalize_arch(str(actual))
        declared = architectures[0] if len(architectures) == 1 else architectures
        same = target_arch in architectures
        return (
            "PASS" if same else "FAIL",
            {"artifact": declared, "target": target_arch},
            "" if same else f"制品架构支持 {', '.join(architectures)}，与目标 {actual} 不一致",
            "提供目标架构制品；跨架构模拟仅用于功能验证",
            {"artifact_arch": declared, "target_arch": target_arch},
        )
    if builtin == "package_manager":
        if artifact is None or artifact.kind not in {"rpm", "deb"}:
            return "NOT_APPLICABLE", artifact.kind if artifact else None, "非 RPM/DEB 制品", "", {}
        pm = next((str(f.value) for f in facts if f.fact_key == "os.package_manager" and f.status == "COLLECTED"), None)
        if pm is None:
            return "UNVERIFIED", None, "目标包管理器未采集", "重新采集 os.package_manager", {}
        need = "rpm" if "rpm" in pm or "dnf" in pm or "yum" in pm else "deb" if "dpkg" in pm or "apt" in pm else pm
        ok = need == artifact.kind
        return (
            "PASS" if ok else "FAIL",
            {"artifact": artifact.kind, "target": pm},
            "" if ok else f"{artifact.kind} 包无法在 {pm} 目标上直接安装",
            "提供目标发行版包格式",
            {"package_manager": pm},
        )
    if builtin == "disk_space":
        actual = rule.get("actual")
        expected = rule.get("expected")
        if actual is None:
            return "UNVERIFIED", None, "磁盘剩余空间未采集", "采集部署路径所在文件系统剩余空间", {}
        ok = float(actual) >= float(expected or 0)
        return (
            "PASS" if ok else "FAIL",
            {"free_bytes": actual, "required_bytes": expected},
            "" if ok else "剩余空间不足制品解压与运行余量",
            "清理磁盘或改用更大分区",
            {"free_bytes": actual},
        )
    if builtin == "external_api":
        targets: list[tuple[str, str]] = []
        for fact in facts:
            if fact.fact_key.startswith("external.") and fact.status == "COLLECTED" and isinstance(fact.value, dict):
                target = fact.value.get("url") or fact.value.get("endpoint") or fact.value.get("host")
                if target:
                    targets.append((fact.fact_key, str(target)))
        if not targets:
            return "NOT_APPLICABLE", None, "报告未声明外部依赖", "", {}
        connectivity: dict[str, bool] = {}
        for fact in facts:
            if (
                fact.fact_key.startswith("network.connectivity.")
                and fact.status == "COLLECTED"
                and isinstance(fact.value, dict)
            ):
                connectivity[fact.fact_key[len("network.connectivity.") :]] = bool(fact.value.get("reachable"))
        details: dict[str, Any] = {}
        unknown: list[str] = []
        unreachable: list[str] = []
        for fact_key, target in targets:
            raw = target if "://" in target else f"//{target}"
            parts = urlsplit(raw)
            host = parts.hostname or target
            port = parts.port or (443 if parts.scheme == "https" else 80)
            probe_key = f"{host}:{port}"
            if probe_key in connectivity:
                reachable = connectivity[probe_key]
            elif host in connectivity:
                reachable = connectivity[host]
            else:
                unknown.append(fact_key)
                details[fact_key] = {"target": target, "probe": probe_key, "reachable": None}
                continue
            details[fact_key] = {"target": target, "probe": probe_key, "reachable": reachable}
            if not reachable:
                unreachable.append(fact_key)
        if unreachable:
            return (
                "FAIL",
                details,
                f"外部依赖不可达: {', '.join(unreachable)}",
                "开通目标到外部端点的网络策略，或改为离线依赖",
                {"unreachable": unreachable},
            )
        if unknown:
            return (
                "UNVERIFIED",
                details,
                f"缺少外部依赖连通性探测: {', '.join(unknown)}",
                "补充 network.connectivity.<host>:<port> 探测后再判定",
                {"unknown": unknown},
            )
        return "PASS", details, "", "", {"targets": len(targets)}
    if builtin == "cpu_baseline":
        arch = next((str(f.value) for f in facts if f.fact_key == "cpu.arch" and f.status == "COLLECTED"), "")
        flags = next((f.value for f in facts if f.fact_key == "cpu.flags" and f.status == "COLLECTED"), [])
        flags = flags if isinstance(flags, list) else []
        baseline = detect_baseline(arch, flags)
        return (
            "PASS" if baseline else "UNVERIFIED",
            {"arch": normalize_arch(arch), "baseline": baseline, "visible_feature_count": len(flags)},
            "" if baseline else "无法从可见 flags 推导已知基线（可能为 ARM64 或采集不完整）",
            "按 CPU 能力字典补充基线规则",
            {"visible_flags": len(flags)},
        )
    return "UNVERIFIED", None, f"未知内置规则 {builtin}", "", {}


def run_compatibility(
    session: Session,
    *,
    project_id: int,
    snapshot: EnvironmentSnapshot,
    contract: DeploymentContractVersion | None,
    artifact: Artifact | None,
    product_version: ProductVersion,
    created_by: int | None,
) -> CompatibilityRun:
    facts = list(session.scalars(select(EnvironmentFact).where(EnvironmentFact.snapshot_id == snapshot.id)).all())
    index = _fact_index(snapshot, facts)
    rules = _builtin_rules(snapshot, artifact, facts)
    rules += _knowledge_rules(facts, artifact)
    contract_rules = (contract.rules if contract else []) or []
    rules = rules + [dict(rule, _source="contract") for rule in contract_rules]

    run = CompatibilityRun(
        project_id=project_id,
        snapshot_id=snapshot.id,
        contract_version_id=contract.id if contract else 0,
        product_version_id=product_version.id,
        artifact_id=artifact.id if artifact else None,
        engine_version=ENGINE_VERSION,
        state="SUCCEEDED",
        created_by=created_by,
    )
    session.add(run)
    session.flush()

    items: list[CompatibilityItem] = []
    for rule in rules:
        if rule.get("builtin"):
            result, actual, reason, remediation, evidence = _evaluate_builtin(
                rule, snapshot=snapshot, artifact=artifact, facts=facts
            )
            item = CompatibilityItem(
                run_id=run.id,
                rule_id=rule["id"],
                title=rule["title"],
                result=result,
                severity=rule["severity"],
                actual=actual,
                expected=rule.get("expected"),
                comparator="builtin:" + rule["builtin"],
                comparator_version=COMPARATOR_VERSION,
                evidence={**evidence, "builtin": rule["builtin"]},
                remediation=remediation,
                reason=reason,
            )
            session.add(item)
            items.append(item)
            continue

        if not _condition_matches(rule.get("condition"), index):
            item = CompatibilityItem(
                run_id=run.id,
                rule_id=str(rule["id"]),
                title=rule.get("title", ""),
                result="NOT_APPLICABLE",
                severity=rule.get("severity", "warn"),
                actual=None,
                expected=rule.get("expected"),
                comparator=rule.get("operator", ""),
                comparator_version=COMPARATOR_VERSION,
                evidence={"condition": rule.get("condition")},
                remediation=rule.get("remediation", ""),
                reason="条件不满足，规则不适用",
            )
            session.add(item)
            items.append(item)
            continue

        key = (rule.get("scope", "host"), rule.get("subject_id", ""), rule.get("fact_key", ""))
        fact = index.get(key)
        severity = rule.get("severity", "warn")
        missing_policy = rule.get("missing_policy", "UNVERIFIED")
        if fact is None:
            if missing_policy == "NOT_APPLICABLE":
                result, reason = "NOT_APPLICABLE", "事实缺失，规则显式声明不适用（不代表通过）"
            else:
                result = "FAIL" if missing_policy == "FAIL" else "UNVERIFIED"
                reason = f"快照中不存在事实 {rule.get('fact_key')}（unspecified ≠ same）"
            item = CompatibilityItem(
                run_id=run.id,
                rule_id=str(rule["id"]),
                title=rule.get("title", ""),
                result=result,
                severity=severity,
                actual=None,
                expected=rule.get("expected"),
                comparator=rule.get("operator", ""),
                comparator_version=COMPARATOR_VERSION,
                evidence={
                    "missing": True,
                    "fact_key": rule.get("fact_key"),
                    "fidelity": rule.get("fidelity", "EXACT"),
                    "source": rule.get("_source", "builtin"),
                    "kb_version": rule.get("_kb_version"),
                },
                remediation=rule.get("remediation", ""),
                reason=reason,
            )
            session.add(item)
            items.append(item)
            continue

        outcome = evaluate_fact(
            operator=rule.get("operator", "eq"),
            actual=fact.value,
            expected=rule.get("expected"),
            scheme=rule.get("scheme", "generic"),
            actual_status=fact.status,
        )
        result = outcome.result
        if rule.get("_source") == "knowledge" and fact.status != "COLLECTED":
            # 知识库规则：事实存在但未采集成功时，按 missing_policy 处理，不能把“未知”当“存在”
            if missing_policy == "NOT_APPLICABLE":
                result = "NOT_APPLICABLE"
            elif missing_policy == "FAIL":
                result = "FAIL"
            else:
                result = "UNVERIFIED"
        if result == "FAIL" and severity != "blocker":
            result = "FAIL"
        item = CompatibilityItem(
            run_id=run.id,
            rule_id=str(rule["id"]),
            title=rule.get("title", ""),
            result=result,
            severity=severity,
            actual=fact.value if outcome.actual is None else outcome.actual,
            expected=rule.get("expected"),
            comparator=rule.get("operator", ""),
            comparator_version=COMPARATOR_VERSION,
            evidence={
                "fact_key": rule.get("fact_key"),
                "scope": fact.scope,
                "subject_id": fact.subject_id,
                "status": fact.status,
                "source": fact.source,
                "fidelity": rule.get("fidelity", "EXACT"),
                "rationale": rule.get("rationale", ""),
                "probe_ref": rule.get("probe_ref", ""),
                "fact_collected_at": fact.collected_at.isoformat() if fact.collected_at else None,
                "manual_confirmed": rule.get("manual_confirmed", False),
                "rule_source": rule.get("_source", "builtin"),
                "kb_version": rule.get("_kb_version"),
            },
            remediation=rule.get("remediation", ""),
            reason=outcome.reason,
        )
        session.add(item)
        items.append(item)

    summary = summarize(items)
    summary["knowledge_version"] = knowledge.kb_version()
    run.summary = summary
    session.flush()
    return run


def summarize(items: list[CompatibilityItem]) -> dict[str, Any]:
    counts = {key: 0 for key in ("PASS", "FAIL", "RISK", "UNVERIFIED", "NOT_APPLICABLE")}
    for item in items:
        counts[item.result] = counts.get(item.result, 0) + 1
    blockers = [i for i in items if i.severity == "blocker"]
    blocker_fail = [i.rule_id for i in blockers if i.result == "FAIL"]
    blocker_unknown = [i.rule_id for i in blockers if i.result == "UNVERIFIED"]
    warn_fail = [i.rule_id for i in items if i.severity != "blocker" and i.result == "FAIL"]

    if blocker_fail:
        conclusion = "BLOCKED"
    elif blocker_unknown:
        conclusion = "UNVERIFIED"
    elif warn_fail:
        conclusion = "PASS_WITH_RISK"
    else:
        conclusion = "PASS"

    return {
        "counts": counts,
        "total": len(items),
        "conclusion": conclusion,
        "blocker_failed": blocker_fail,
        "blocker_unverified": blocker_unknown,
        "warnings_failed": warn_fail,
        "engine_version": ENGINE_VERSION,
        "comparator_version": COMPARATOR_VERSION,
        "note": "L1 静态预检结论，不等于部署通过；关键未知必须人工复核",
    }
