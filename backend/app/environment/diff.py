"""快照差异比较（P2-06）。

按 (scope, subject_id, fact_key) 对齐；状态不可比时标记 UNKNOWN，不得当作相同。
数值/数组/对象使用结构化比较，字符串版本号不做隐式语义比较。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.environment.normalize import CRITICAL_FACTS
from app.models import EnvironmentFact, EnvironmentSnapshot

COMPARABLE_STATUS = {"COLLECTED"}


def _key(fact: EnvironmentFact) -> tuple[str, str, str]:
    return (fact.scope, fact.subject_id, fact.fact_key)


def _values_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) and isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return float(a) == float(b)
    if isinstance(a, list) and isinstance(b, list):
        if all(isinstance(x, (str, int, float, bool)) for x in a + b):
            return sorted(map(str, a)) == sorted(map(str, b))
        return a == b
    return a == b


def compare_snapshots(
    session: Session, base: EnvironmentSnapshot, target: EnvironmentSnapshot
) -> dict[str, Any]:
    base_facts = {_key(f): f for f in session.scalars(select(EnvironmentFact).where(EnvironmentFact.snapshot_id == base.id))}
    target_facts = {
        _key(f): f for f in session.scalars(select(EnvironmentFact).where(EnvironmentFact.snapshot_id == target.id))
    }

    added: list[dict] = []
    removed: list[dict] = []
    changed: list[dict] = []
    unknown: list[dict] = []
    unchanged_critical: list[dict] = []
    unchanged = 0

    for key in sorted(set(base_facts) | set(target_facts)):
        b = base_facts.get(key)
        t = target_facts.get(key)
        if b is None and t is not None:
            added.append({**_entry(t), **_context(None, t)})
            continue
        if t is None and b is not None:
            removed.append({**_entry(b), **_context(b, None)})
            continue
        assert b is not None and t is not None
        if b.status not in COMPARABLE_STATUS or t.status not in COMPARABLE_STATUS or b.value is None or t.value is None:
            unknown.append(_unverified(b, t, "至少一侧缺少实测值，无法判定是否相同"))
            continue
        if b.value_type != t.value_type:
            unknown.append(_unverified(b, t, f"值类型不同: {b.value_type} vs {t.value_type}"))
            continue
        if _values_equal(b.value, t.value):
            unchanged += 1
            if t.fact_key in CRITICAL_FACTS:
                unchanged_critical.append({**_entry(t), **_context(b, t), "base_value": b.value, "base_status": b.status})
        else:
            changed.append(
                {
                    **_entry(t),
                    **_context(b, t),
                    "base_value": b.value,
                    "base_status": b.status,
                    "unit": t.unit or b.unit,
                    "value_type": t.value_type,
                }
            )

    return {
        "base_snapshot_id": base.id,
        "target_snapshot_id": target.id,
        "base_collected_at": base.collected_at.isoformat(),
        "target_collected_at": target.collected_at.isoformat(),
        "summary": {
            "added": len(added),
            "removed": len(removed),
            "changed": len(changed),
            "unknown": len(unknown),
            "unchanged": unchanged,
            "total_base": len(base_facts),
            "total_target": len(target_facts),
        },
        "added": added,
        "removed": removed,
        "changed": changed,
        "unknown": unknown,
        "unchanged_critical": unchanged_critical,
    }


def _context(base: EnvironmentFact | None, target: EnvironmentFact | None) -> dict:
    fact = target or base
    assert fact is not None
    return {"critical": fact.fact_key in CRITICAL_FACTS, "base_evidence": _source(base), "target_evidence": _source(target)}


def _source(fact: EnvironmentFact | None) -> dict | None:
    if fact is None:
        return None
    return {"status": fact.status, "source": fact.source, "reference": fact.evidence_ref, "value_type": fact.value_type}


def _unverified(base: EnvironmentFact, target: EnvironmentFact, reason: str) -> dict:
    return {**_entry(target), **_context(base, target), "reason": reason,
            "base_status": base.status, "target_status": target.status,
            "base_value": base.value if base.status in COMPARABLE_STATUS else None,
            "value": target.value if target.status in COMPARABLE_STATUS else None}


def _entry(fact: EnvironmentFact) -> dict[str, Any]:
    return {
        "scope": fact.scope,
        "subject_id": fact.subject_id,
        "fact_key": fact.fact_key,
        "value": fact.value,
        "status": fact.status,
        "value_type": fact.value_type,
        "unit": fact.unit,
        "source": fact.source,
        "sensitivity": fact.sensitivity,
    }
