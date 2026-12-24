"""环境报告校验与标准化（P2-01/P2-02/P2-05）。

原则：
- 报告中的 facts 是权威数据，人类可读域结构仅为辅助。
- 值类型、单位、敏感级别来自 fact 字典；未知键不丢弃，标记 UNKNOWN_FACT 警告。
- 缺失状态与“值为空”必须区分，NOT_COLLECTED 不等于相同。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.errors import ApiError

SCHEMA_VERSION = "1.0"

SENSITIVE_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\bpassword\s*[:=]\s*\S+"),
    re.compile(r"(?i)\bsecret\s*[:=]\s*\S+"),
    re.compile(r"(?i)\bapi[_-]?key\s*[:=]\s*\S+"),
    re.compile(r"(?i)\btoken\s*[:=]\s*[A-Za-z0-9._\-]{16,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
]

CRITICAL_FACTS = [
    "cpu.arch",
    "os.id",
    "os.kernel_release",
    "lib.glibc",
    "os.cgroup_mode",
    "container.docker.version",
]

STATUSES = {
    "COLLECTED",
    "NOT_PRESENT",
    "NOT_SUPPORTED",
    "NO_PERMISSION",
    "ERROR",
    "NOT_APPLICABLE",
    "NOT_COLLECTED",
}


def schemas_dir() -> Path:
    from os import environ

    env_dir = environ.get("VVP_SCHEMAS_DIR")
    if env_dir:
        return Path(env_dir).resolve()

    configured = get_settings().schemas_dir
    if configured:
        return Path(configured).resolve()
    # backend/app/environment/normalize.py -> 仓库根 shared/schemas/
    return Path(__file__).resolve().parents[3] / "shared/schemas"


@lru_cache
def load_schema() -> dict:
    path = schemas_dir() / "environment-report.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache
def load_dictionary() -> dict:
    path = schemas_dir() / "fact-dictionary.json"
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache
def _compiled_dictionary() -> list[tuple[re.Pattern[str], dict]]:
    entries: list[tuple[re.Pattern[str], dict]] = []
    for key, spec in load_dictionary()["facts"].items():
        # <...> 允许匹配包含点号的标识（如 sysctl 键名、host:port、路径），后缀锚定保证歧义可控
        escaped = re.escape(key).replace(r"\<", "<").replace(r"\>", ">")
        pattern = "^" + re.sub(r"<[^>]+>", r".+?", escaped) + "$"
        entries.append((re.compile(pattern), {**spec, "template": key}))
    # 具体键优先于模板键，避免模板过度匹配
    entries.sort(key=lambda item: 1 if "<" in item[1]["template"] else 0)
    return entries


def lookup_fact_spec(fact_key: str) -> dict | None:
    for pattern, spec in _compiled_dictionary():
        if pattern.match(fact_key):
            return spec
    return None


def domain_of(fact_key: str) -> str:
    spec = lookup_fact_spec(fact_key)
    if spec:
        return spec["domain"]
    return fact_key.split(".", 1)[0]


def _scan_sensitive(raw: str, path: str) -> list[str]:
    findings: list[str] = []
    for pattern in SENSITIVE_PATTERNS:
        match = pattern.search(raw)
        if match:
            findings.append(f"{path}: 命中敏感模式 {pattern.pattern[:32]}")
            if len(findings) >= 5:
                break
    return findings


@dataclass
class NormalizedFact:
    fact_key: str
    scope: str = "host"
    subject_id: str = ""
    value: Any = None
    value_type: str = "string"
    unit: str = ""
    status: str = "COLLECTED"
    source: str = ""
    collected_at: datetime | None = None
    evidence_ref: str = ""
    sensitivity: str = "internal"
    note: str = ""


@dataclass
class NormalizedReport:
    report_id: str
    schema_version: str
    tool_version: str
    collected_at: datetime
    collected_by: str
    mode: str
    anonymous_host_alias: str
    host_fingerprint: str
    arch: str
    kernel_release: str
    os_name: str
    os_version: str
    authorization: dict
    facts: list[NormalizedFact] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    checksum_state: str = "UNAVAILABLE"


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _coerce(value: Any, value_type: str) -> Any:
    if value is None:
        return None
    if value_type == "integer":
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, (int, float)):
            return int(value)
        if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
            return int(value.strip())
        raise ValueError("期望整数")
    if value_type == "number":
        if isinstance(value, bool):
            return float(value)
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            return float(value.strip())
        raise ValueError("期望数值")
    if value_type == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
            return value.strip().lower() == "true"
        raise ValueError("期望布尔")
    if value_type == "array":
        if isinstance(value, list):
            return value
        raise ValueError("期望数组")
    if value_type == "object":
        if isinstance(value, dict):
            return value
        raise ValueError("期望对象")
    if value_type in {"string", "version"}:
        if isinstance(value, (str, int, float)):
            return str(value)
        raise ValueError("期望字符串")
    if value_type == "bytes":
        if isinstance(value, (int, float)):
            return int(value)
        raise ValueError("期望字节数")
    return value


def validate_report_structure(report: dict) -> list[str]:
    errors: list[str] = []
    try:
        import jsonschema
    except ImportError:  # 缺少库时退化为关键字段检查，但绝不跳过基本约束
        report_keys = {"schema_version", "report_id", "tool", "collected_at", "host", "authorization", "facts"}
        missing = report_keys - set(report)
        if missing:
            errors.append(f"缺少必填字段: {sorted(missing)}")
        if not isinstance(report.get("facts"), list):
            errors.append("facts 必须为数组")
        return errors
    validator = jsonschema.Draft7Validator(load_schema())
    for error in sorted(validator.iter_errors(report), key=lambda e: list(e.path)):
        location = "/".join(str(p) for p in error.path) or "<root>"
        errors.append(f"{location}: {error.message}")
    return errors


def normalize_report(report: dict) -> NormalizedReport:
    errors = validate_report_structure(report)
    if errors:
        raise ApiError(
            "INVALID_REPORT",
            "环境报告不符合 Schema",
            status_code=422,
            details={"errors": errors[:50], "schema_version": SCHEMA_VERSION},
        )

    raw_text = json.dumps(report, ensure_ascii=False)
    findings = _scan_sensitive(raw_text, "report")
    if findings:
        raise ApiError(
            "SENSITIVE_CONTENT",
            "报告疑似包含凭据/私钥，拒绝导入；请先脱敏",
            status_code=422,
            details={"findings": findings},
        )

    host = report["host"]
    collected_at = _parse_dt(report["collected_at"])
    if collected_at is None:
        raise ApiError("INVALID_REPORT", "collected_at 非 ISO8601 时间", status_code=422)

    normalized = NormalizedReport(
        report_id=str(report["report_id"]),
        schema_version=report["schema_version"],
        tool_version=str(report["tool"].get("version", "")),
        collected_at=collected_at,
        collected_by=host.get("collected_by", ""),
        mode=report.get("mode", "basic"),
        anonymous_host_alias=host["anonymous_alias"],
        host_fingerprint=host.get("host_fingerprint", ""),
        arch=host.get("arch", ""),
        kernel_release=host.get("kernel_release", ""),
        os_name=host.get("os_name", ""),
        os_version=host.get("os_version", ""),
        authorization=report.get("authorization", {}),
        warnings=list(report.get("warnings", [])),
    )

    seen: dict[tuple[str, str, str], NormalizedFact] = {}
    for index, raw_fact in enumerate(report["facts"]):
        fact_key = str(raw_fact["fact_key"]).strip()
        if not fact_key or fact_key.startswith("."):
            raise ApiError("INVALID_REPORT", f"facts[{index}].fact_key 非法", status_code=422)
        status = raw_fact.get("status", "COLLECTED")
        if status not in STATUSES:
            raise ApiError("INVALID_REPORT", f"facts[{index}].status 非法: {status}", status_code=422)
        spec = lookup_fact_spec(fact_key)
        if spec is None:
            normalized.warnings.append(f"未知事实键 {fact_key}，按默认策略处理")
        value_type = raw_fact.get("value_type") or (spec["value_type"] if spec else "string")
        if spec and raw_fact.get("value_type") and raw_fact["value_type"] != spec["value_type"]:
            normalized.warnings.append(
                f"{fact_key} 声明类型 {raw_fact['value_type']} 与字典 {spec['value_type']} 不一致，采用字典"
            )
            value_type = spec["value_type"]
        value = raw_fact.get("value")
        if status != "COLLECTED":
            value = None
        else:
            try:
                value = _coerce(value, value_type)
            except (ValueError, TypeError) as exc:
                raise ApiError(
                    "INVALID_REPORT",
                    f"facts[{index}] {fact_key} 值类型错误: {exc}",
                    status_code=422,
                ) from exc
            if value is None:
                # COLLECTED 但无值 → 视为未采集，避免“空值等于相同”
                status = "NOT_COLLECTED"
        scope = raw_fact.get("scope", "host")
        subject_id = str(raw_fact.get("subject_id", ""))[:128]
        key = (scope, subject_id, fact_key)
        fact = NormalizedFact(
            fact_key=fact_key,
            scope=scope,
            subject_id=subject_id,
            value=value,
            value_type=value_type,
            unit=raw_fact.get("unit") or (spec["unit"] if spec else ""),
            status=status,
            source=raw_fact.get("source", ""),
            collected_at=_parse_dt(raw_fact.get("collected_at")) or collected_at,
            evidence_ref=raw_fact.get("evidence_ref", ""),
            sensitivity=raw_fact.get("sensitivity") or (spec["sensitivity"] if spec else "internal"),
            note=raw_fact.get("note", ""),
        )
        if key in seen:
            previous = seen[key]
            if previous.value != fact.value or previous.status != fact.status:
                raise ApiError(
                    "AMBIGUOUS_FACT",
                    f"同一 scope/subject/fact_key 出现冲突值: {key}",
                    status_code=422,
                )
            continue
        seen[key] = fact
        normalized.facts.append(fact)

    present_keys = {f.fact_key for f in normalized.facts}
    for critical in CRITICAL_FACTS:
        if critical not in present_keys:
            normalized.warnings.append(f"关键事实未采集: {critical}（兼容性判定将标记 UNVERIFIED）")

    checksum = report.get("checksum") or {}
    if checksum.get("value"):
        canonical = json.dumps(
            [
                {
                    "fact_key": f.fact_key,
                    "scope": f.scope,
                    "subject_id": f.subject_id,
                    "value": f.value,
                    "status": f.status,
                }
                for f in normalized.facts
            ],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        import hashlib

        computed = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if computed == checksum["value"]:
            normalized.checksum_state = "MATCH"
        else:
            normalized.checksum_state = "MISMATCH"
            normalized.warnings.append("报告校验值与标准化后事实不一致（SHA-256 仅作完整性提示，非数字签名）")

    normalized.summary = build_summary(normalized)
    return normalized


def build_summary(report: NormalizedReport) -> dict:
    domain_stats: dict[str, dict[str, int]] = {}
    status_stats: dict[str, int] = {}
    for fact in report.facts:
        domain = domain_of(fact.fact_key)
        bucket = domain_stats.setdefault(domain, {"collected": 0, "missing": 0})
        if fact.status == "COLLECTED":
            bucket["collected"] += 1
        else:
            bucket["missing"] += 1
        status_stats[fact.status] = status_stats.get(fact.status, 0) + 1
    key_facts = {
        f.fact_key: {"value": f.value, "status": f.status, "unit": f.unit}
        for f in report.facts
        if f.fact_key in CRITICAL_FACTS
    }
    return {
        "fact_count": len(report.facts),
        "domains": domain_stats,
        "status_stats": status_stats,
        "key_facts": key_facts,
        "checksum_state": report.checksum_state,
        "mode": report.mode,
        "warnings": len(report.warnings),
    }


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
