"""兼容性组合规则知识库（P3-08）。

规则以版本化 JSON 存放（`shared/schemas/compatibility-rules.json`），引擎只负责求值，
新增规则/升级知识库版本无需改代码；缺失事实按 `missing_policy` 处理，绝不默认通过。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PATH = ROOT / "shared/schemas/compatibility-rules.json"
# 规则 schema 版本：规则字段变化时必须递增，并保留旧版本文件以便历史运行可复现
RULES_SCHEMA_VERSION = "1.0"
ALLOWED_KINDS = {
    "docker-archive",
    "oci-image",
    "compose",
    "rpm",
    "deb",
    "tar",
    "binary",
    "script",
    "config",
    "offline-bundle",
}
ALLOWED_MISSING_POLICY = {"UNVERIFIED", "FAIL", "NOT_APPLICABLE"}


class KnowledgeError(ValueError):
    pass


def _path() -> Path:
    override = os.environ.get("VVP_RULES_FILE", "")
    if override:
        return Path(override)
    schemas_dir = os.environ.get("VVP_SCHEMAS_DIR", "")
    if schemas_dir:
        candidate = Path(schemas_dir) / "compatibility-rules.json"
        if candidate.is_file():
            return candidate
    return DEFAULT_PATH


_cache: dict[str, Any] = {}


def load() -> dict[str, Any]:
    path = _path()
    key = str(path)
    if key in _cache:
        return _cache[key]
    if not path.is_file():
        raise KnowledgeError(f"组合规则知识库缺失: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != RULES_SCHEMA_VERSION:
        raise KnowledgeError(f"知识库 schema_version 不支持: {data.get('schema_version')}")
    if not data.get("kb_version"):
        raise KnowledgeError("知识库缺少 kb_version")
    rules = data.get("rules") or []
    seen: set[str] = set()
    for rule in rules:
        rule_id = rule.get("id")
        if not rule_id or rule_id in seen:
            raise KnowledgeError(f"规则 id 缺失或重复: {rule_id}")
        seen.add(rule_id)
        if not rule.get("fact_keys"):
            raise KnowledgeError(f"{rule_id} 缺少 fact_keys")
        if not rule.get("operator"):
            raise KnowledgeError(f"{rule_id} 缺少 operator")
        if rule.get("severity", "warn") not in {"blocker", "warn", "info"}:
            raise KnowledgeError(f"{rule_id} severity 非法")
        if rule.get("missing_policy", "UNVERIFIED") not in ALLOWED_MISSING_POLICY:
            raise KnowledgeError(f"{rule_id} missing_policy 非法")
        for kind in rule.get("applies_to_kinds") or []:
            if kind not in ALLOWED_KINDS:
                raise KnowledgeError(f"{rule_id} 引用未知制品类型 {kind}")
    _cache[key] = data
    return data


def kb_version() -> str:
    return str(load()["kb_version"])


def rules_for(artifact_kind: str | None) -> list[dict[str, Any]]:
    """返回适用于该制品类型的规则；制品类型无关的规则（applies_to_kinds 为空）总是返回。"""
    rules = load().get("rules") or []
    if artifact_kind is None:
        # 未关联制品时只保留显式声明为通用（不限制类型）的规则
        return [rule for rule in rules if not rule.get("applies_to_kinds")]
    return [
        rule
        for rule in rules
        if not rule.get("applies_to_kinds") or artifact_kind in rule["applies_to_kinds"]
    ]
