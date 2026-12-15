"""P3-03/P3-07：契约与复现计划 JSON Schema 与真实证据一致性测试。"""
from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

from app.compatibility.engine import validate_rules

ROOT = Path(__file__).resolve().parents[2]
EVID = ROOT / "artifacts/test-evidence/p5-deployment"


def _load(path: Path) -> dict:
    if not path.is_file():
        pytest.skip(f"缺少证据文件 {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def test_contract_schema_accepts_real_published_contract() -> None:
    contract = _load(EVID / "contract-published.json")
    schema = _load(ROOT / "schemas/deployment-contract.schema.json")
    jsonschema.Draft7Validator(schema).validate({"rules": contract["rules"]})


def test_plan_schema_accepts_real_generated_plan() -> None:
    plan = _load(EVID / "native-plan.json")
    schema = _load(ROOT / "schemas/reproduction-plan.schema.json")
    jsonschema.Draft7Validator(schema).validate(plan["plan"])


def test_validate_rules_enforces_schema() -> None:
    errors = validate_rules(
        [{"id": "R-BAD", "fact_key": "cpu.arch", "operator": "eq", "expected": "x86_64", "severity": "fatal"}]
    )
    assert any("severity" in item or "Schema" in item for item in errors)


def test_validate_rules_accepts_valid_contract_rule() -> None:
    rules = [
        {
            "id": "R-OK",
            "fact_key": "cpu.arch",
            "operator": "eq",
            "expected": "x86_64",
            "severity": "blocker",
            "fidelity": "EXACT",
            "missing_policy": "UNVERIFIED",
        }
    ]
    assert validate_rules(rules) == []
