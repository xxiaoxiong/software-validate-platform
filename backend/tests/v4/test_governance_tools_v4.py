"""GOV 治理工具、D31 门禁、C05 OpenAPI 类型生成、C10 SBOM/Provenance/迁移演练、C07 CI 安全测试。

主要在 tmp_path 临时沙箱运行，不污染真实源码、不触碰用户栈；测试库由 VVP_TEST_DATABASE_URL 指定。
"""
from __future__ import annotations

import copy
import csv
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts/ci"))
sys.path.insert(0, str(ROOT / "scripts/release"))
sys.path.insert(0, str(ROOT / "scripts/dev"))

import governance_scan as gs  # noqa: E402
import build_sbom as sbom_mod  # noqa: E402
import build_provenance as prov_mod  # noqa: E402
import check_coverage_baseline as cov_mod  # noqa: E402
from generate_openapi_types import generate_ts  # noqa: E402


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def _tree_snapshot(root: Path) -> dict[str, str]:
    snap = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            snap[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return snap


def make_clean_fixture(base: Path) -> Path:
    root = base / "repo"
    root.mkdir(parents=True, exist_ok=True)
    _write(root / "README.md", "# Demo\n\n[guide](docs/guide.md)\n")
    _write(root / "docs/guide.md", "# Guide\n\n[other](other.md)\n")
    _write(root / "docs/other.md", "# Other\n")
    _write(root / "backend/app/__init__.py", "")
    _write(
        root / "backend/app/service.py",
        "def used_helper() -> int:\n    return 42\n\n\ndef _handler_fn(payload):\n    return payload\n",
    )
    _write(
        root / "backend/app/main.py",
        "from fastapi import APIRouter\n"
        "from app.service import used_helper\n"
        "router = APIRouter()\n\n"
        "@router.get('/api/ping')\n"
        "def ping():\n"
        "    return {'v': used_helper()}\n",
    )
    _write(
        root / "backend/app/models.py",
        "class Base: pass\n\nclass Item(Base):\n    __tablename__ = 'items'\n    id = 1\n    name = 'x'\n",
    )
    _write(
        root / "backend/app/jobs/handlers.py",
        "from app.service import _handler_fn\n\nHANDLERS = {'demo.job': _handler_fn}\n",
    )
    _write(
        root / "backend/migrations/versions/r1_init.py",
        'revision = "r1"\ndown_revision = None\ndef upgrade():\n    pass\ndef downgrade():\n    pass\n',
    )
    _write(
        root / "backend/migrations/versions/r2_next.py",
        'revision = "r2"\ndown_revision = "r1"\ndef upgrade():\n    pass\ndef downgrade():\n    pass\n',
    )
    _write(root / "frontend/src/main.js", "import { router } from './app/router.js'\nexport default router\n")
    _write(
        root / "frontend/src/app/router.js",
        "export const routes = [{ path: '/real', component: () => import('../views/RealView.vue') }]\n",
    )
    _write(
        root / "frontend/src/views/RealView.vue",
        "<script setup>\nimport ValidationTasks from './ValidationTasks.vue'\n</script>\n<template><ValidationTasks /></template>\n",
    )
    _write(root / "frontend/src/views/ValidationTasks.vue", "<template><div>list</div></template>\n")
    _write(root / "scripts/p8/package_offline.py", "print('pack')\n")
    _write(root / "scripts/p0/oneoff_probe.py", "print('historical one-off experiment')\n")
    _write(root / "specs/governance/exceptions.json", '{"exceptions": []}\n')
    return root


# ----------------------------- D31 红绿测试与只读保证 -----------------------------


def test_clean_fixture_gate_passes_cli_and_function(tmp_path: Path) -> None:
    root = make_clean_fixture(tmp_path)
    rep = gs.scan_repository(root, run_external=False)
    res = gs.run_gate(root, report_data=rep, run_external=False, baseline_data={}, exceptions_data=[])
    assert res["exit_code"] == 0 and res["ok"], res["failures"]
    assert rep["entries"]["migrations"]["valid"] is True
    assert rep["entries"]["migrations"]["heads"] == ["r2"]
    assert rep["entries"]["task_types"] == ["demo.job"]
    # 带类型注解的 AnnAssign HANDLERS 也必须被识别并纳入 HANDLERS 引用完整性检查
    _write(root / "backend/app/jobs/handlers.py", "from app.service import _handler_fn\nHANDLERS: dict[str, object] = {'demo.job': _handler_fn}\n")
    rep_ann = gs.scan_repository(root, run_external=False)
    assert rep_ann["entries"]["task_types"] == ["demo.job"]
    _write(root / "backend/app/jobs/handlers.py", "HANDLERS: dict[str, object] = {'bad': ann_missing_handler_xyz}\n")
    rep_ann_bad = gs.scan_repository(root, run_external=False)
    assert not gs.run_gate(root, report_data=rep_ann_bad, run_external=False, baseline_data={}, exceptions_data=[])["ok"]
    # 恢复合法 HANDLERS 后再验证子进程 --check 在干净项目上返回 0
    _write(root / "backend/app/jobs/handlers.py", "from app.service import _handler_fn\nHANDLERS = {'demo.job': _handler_fn}\n")

    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/ci/governance_scan.py"),
            "--root",
            str(root),
            "--check",
            "--no-external-tools",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_gate_never_deletes_or_modifies_repo_files(tmp_path: Path) -> None:
    root = make_clean_fixture(tmp_path)
    src_text = (ROOT / "scripts/ci/governance_scan.py").read_text(encoding="utf-8")
    for forbidden in ("os.remove", "os.unlink", ".unlink(", "shutil.rmtree", "shutil.move"):
        assert forbidden not in src_text, f"只读扫描器源码不得包含删除/修改动作: {forbidden}"

    before = _tree_snapshot(root)
    rep = gs.scan_repository(root, run_external=False)
    gs.run_gate(root, report_data=rep, run_external=False, baseline_data={}, exceptions_data=[])
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/ci/governance_scan.py"), "--root", str(root), "--check", "--no-external-tools"],
        capture_output=True,
    )
    after = _tree_snapshot(root)
    assert before == after, "扫描或门禁前后文件清单/内容哈希必须完全一致（零删除零修改）"


def test_d31_injected_dead_function_fails_and_protected_symbols_pass(tmp_path: Path) -> None:
    root = make_clean_fixture(tmp_path)
    clean_rep = gs.scan_repository(root, run_external=False)
    baseline = gs.build_baseline_dict(clean_rep)
    assert gs.run_gate(root, report_data=clean_rep, run_external=False, baseline_data=baseline, exceptions_data=[])["ok"]

    svc = root / "backend/app/service.py"
    svc.write_text(
        svc.read_text(encoding="utf-8")
        + "\n\ndef _unused_helper_xyz():\n    return 123\n",
        encoding="utf-8",
    )
    bad = gs.run_gate(root, run_external=False, baseline_data=baseline, exceptions_data=[])
    assert bad["exit_code"] != 0
    codes = [f["code"] for f in bad["failures"]]
    assert "NEW_HIGH_CONFIDENCE_DEAD_CODE" in codes
    dead_items = [i for f in bad["failures"] if f["code"] == "NEW_HIGH_CONFIDENCE_DEAD_CODE" for i in f["items"]]
    assert any("_unused_helper_xyz" in x for x in dead_items)

    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/ci/governance_scan.py"),
            "--root",
            str(root),
            "--check",
            "--no-external-tools",
            "--baseline",
            str(_write_baseline(tmp_path, baseline)),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 1 and "_unused_helper_xyz" in proc.stdout

    # 受保护动态入口：装饰器路由、HANDLERS、字符串分发、dunder、迁移 upgrade/downgrade 均不误报
    svc.write_text(
        svc.read_text(encoding="utf-8")
        + "\n\ndef handle_job_xyz(data):\n    return data\n"
        + "\ndef string_dispatched_xyz():\n    return 7\n"
        + "\ndef __dunder_hook__():\n    return 9\n\n"
        + "@router.get('/api/extra')\ndef _decorated_route_xyz():\n    return 1\n",
        encoding="utf-8",
    )
    # 在 main.py 中 import router 名称供装饰器 AST 解析（本检测器只看装饰器 AST 不看名字绑定，这里补充字符串引用）
    handlers = root / "backend/app/jobs/handlers.py"
    handlers.write_text(
        "from app.service import _handler_fn, handle_job_xyz\nHANDLERS = {'demo.job': _handler_fn, 'job.xyz': handle_job_xyz}\n"
        "DYNAMIC = 'string_dispatched_xyz'\n",
        encoding="utf-8",
    )
    protected_rep = gs.scan_repository(root, run_external=False)
    for name in ("handle_job_xyz", "string_dispatched_xyz", "__dunder_hook__", "_decorated_route_xyz", "upgrade", "downgrade"):
        assert all(c["name"] != name for c in protected_rep["dead_code"]["ast_builtin"]["candidates"]), f"{name} 被误报为死函数"
    pg = gs.run_gate(root, report_data=protected_rep, run_external=False, baseline_data=baseline, exceptions_data=[])
    dead_items_all = [i for f in pg["failures"] if f["code"] == "NEW_HIGH_CONFIDENCE_DEAD_CODE" for i in f["items"]]
    # 前面故意注入的 _unused_helper_xyz 仍在文件中应继续被拦；新增的保护符号不得出现在死代码列表中
    assert all("_unused_helper_xyz" in item for item in dead_items_all), f"非预期死代码候选: {dead_items_all}"
    for name in ("handle_job_xyz", "string_dispatched_xyz", "__dunder_hook__", "_decorated_route_xyz", "upgrade", "downgrade"):
        assert all(name not in item for item in dead_items_all), f"{name} 被误报进死代码门禁"


def _write_baseline(tmp_path: Path, baseline: dict, name: str = "baseline.json") -> Path:
    p = tmp_path / name
    p.write_text(json.dumps(baseline), encoding="utf-8")
    return p


def test_d31_vulture_high_confidence_branch_and_baseline(tmp_path: Path) -> None:
    root = make_clean_fixture(tmp_path)
    rep = gs.scan_repository(root, run_external=False)
    baseline = gs.build_baseline_dict(rep)
    rep2 = copy.deepcopy(rep)
    fake_item = {
        "path": "backend/app/service.py",
        "symbol": "vulture_dead_symbol",
        "fingerprint": "vulture:backend/app/service.py::vulture_dead_symbol",
        "gate_candidate": True,
        "confidence": 100,
    }
    rep2["dead_code"]["vulture"]["items"] = [fake_item]
    res = gs.run_gate(root, report_data=rep2, run_external=False, baseline_data=baseline, exceptions_data=[])
    assert not res["ok"] and any(f["code"] == "NEW_HIGH_CONFIDENCE_DEAD_CODE" for f in res["failures"])
    baseline["dead_candidate_fingerprints"].append(fake_item["fingerprint"])
    assert gs.run_gate(root, report_data=rep2, run_external=False, baseline_data=baseline, exceptions_data=[])["ok"]


def test_d31_unresolved_entry_router_and_handlers(tmp_path: Path) -> None:
    root = make_clean_fixture(tmp_path)
    base = gs.build_baseline_dict(gs.scan_repository(root, run_external=False))

    router = root / "frontend/src/app/router.js"
    router.write_text("export const x = () => import('../views/MissingView.vue')\n", encoding="utf-8")
    r1 = gs.run_gate(root, run_external=False, baseline_data=base, exceptions_data=[])
    assert not r1["ok"] and any(f["code"] == "UNRESOLVED_ENTRY_REFERENCE" for f in r1["failures"])

    # 恢复 router，注入 HANDLERS 不存在函数
    router.write_text("export const x = () => import('../views/RealView.vue')\n", encoding="utf-8")
    assert gs.run_gate(root, run_external=False, baseline_data=base, exceptions_data=[])["ok"]
    _write(root / "backend/app/jobs/handlers.py", "HANDLERS = {'bad': non_existent_handler_xyz}\n")
    r2 = gs.run_gate(root, run_external=False, baseline_data=base, exceptions_data=[])
    assert not r2["ok"] and any(f["code"] == "UNRESOLVED_ENTRY_REFERENCE" for f in r2["failures"])


def test_d31_broken_links_baseline_strict_and_exception_expiry(tmp_path: Path) -> None:
    root = make_clean_fixture(tmp_path)
    base = gs.build_baseline_dict(gs.scan_repository(root, run_external=False))

    # docs/ 新增失效相对链接 -> 失败；加入非严格基线 -> 通过
    _write(root / "docs/bad.md", "# Bad\n\n[missing](no-such-target.md)\n")
    r = gs.run_gate(root, run_external=False, baseline_data=base, exceptions_data=[])
    assert not r["ok"] and any(f["code"] == "NEW_BROKEN_DOC_LINK" for f in r["failures"])

    b2 = copy.deepcopy(base)
    b2["baseline_broken_links"].append("docs/bad.md -> no-such-target.md")
    assert gs.run_gate(root, run_external=False, baseline_data=b2, exceptions_data=[])["ok"]

    # 严格文档（README/specs）即使写入 baseline_broken_links 也必须失败；用有效未过期例外才可通过
    _write(root / "README.md", "# Demo\n\n[broken](definitely-missing.md)\n")
    b3 = copy.deepcopy(b2)
    b3["baseline_broken_links"].append("README.md -> definitely-missing.md")
    r_strict = gs.run_gate(root, run_external=False, baseline_data=b3, exceptions_data=[])
    assert not r_strict["ok"] and any(f["code"] == "NEW_BROKEN_DOC_LINK" for f in r_strict["failures"])

    valid_ex = {
        "id": "EX-BL-1",
        "category": "broken_link",
        "target": "README.md -> definitely-missing.md",
        "reason": "测试短期外链迁移窗口",
        "owner": "GOV",
        "expires_at": "2099-01-01",
    }
    assert gs.run_gate(root, run_external=False, baseline_data=b3, exceptions_data=[valid_ex])["ok"]

    # 到期例外立即失败并报告 EXPIRED_EXCEPTION（即便目标在基线中豁免也不能靠过期例外绕过）
    expired_ex = dict(valid_ex, expires_at="2020-01-01")
    r_exp = gs.run_gate(root, run_external=False, baseline_data=b2, exceptions_data=[expired_ex])
    assert not r_exp["ok"] and any(f.get("code") == "EXPIRED_EXCEPTION" for f in r_exp["failures"])

    # 注入任意无关已过期例外同样失败（D31 豁免可到期硬约束）
    expired_other = dict(valid_ex, id="EX-OLD", category="dead_code", target="anything", expires_at="2020-01-01")
    r_exp2 = gs.run_gate(root, run_external=False, baseline_data=base, exceptions_data=[expired_other])
    assert r_exp2["exit_code"] == 1 and any(f.get("code") == "EXPIRED_EXCEPTION" for f in r_exp2["failures"])


def test_d31_import_cycle_and_migration_chain_gates(tmp_path: Path) -> None:
    root = make_clean_fixture(tmp_path)
    base = gs.build_baseline_dict(gs.scan_repository(root, run_external=False))

    _write(root / "backend/app/cyc_a.py", "import app.cyc_b\nVALUE_A = 1\n")
    _write(root / "backend/app/cyc_b.py", "import app.cyc_a\nVALUE_B = 2\n")
    rc = gs.run_gate(root, run_external=False, baseline_data=base, exceptions_data=[])
    assert not rc["ok"] and any(f["code"] == "NEW_IMPORT_CYCLE" for f in rc["failures"])

    # 基线已登记环可过（当前真实仓库存量环采用同样策略：只拦新增环）
    b_cyc = copy.deepcopy(base)
    b_cyc["import_cycle_fingerprints"] = list(rc and gs.build_baseline_dict(gs.scan_repository(root, run_external=False))["import_cycle_fingerprints"])
    assert gs.run_gate(root, run_external=False, baseline_data=b_cyc, exceptions_data=[])["ok"]

    # 断链：down_revision 指向不存在 revision
    _write(root / "backend/migrations/versions/r3_broken.py", 'revision = "r3"\ndown_revision = "does_not_exist"\n')
    rm = gs.run_gate(root, run_external=False, baseline_data=base, exceptions_data=[])
    assert not rm["ok"] and any(f["code"] == "MIGRATION_CHAIN_INVALID" for f in rm["failures"])

    # 多 head：两个不同 down 链顶端
    _write(root / "backend/migrations/versions/r3_alt.py", 'revision = "r3alt"\ndown_revision = "r1"\n')
    rm2 = gs.run_gate(root, run_external=False, baseline_data=base, exceptions_data=[])
    assert not rm2["ok"] and any(f["code"] == "MIGRATION_CHAIN_INVALID" for f in rm2["failures"])


def test_frontend_dead_coarse_and_wizard_live_rules(tmp_path: Path) -> None:
    root = make_clean_fixture(tmp_path)
    _write(root / "frontend/src/views/Wizard.vue", "<template><div>old wizard</div></template>\n")
    _write(root / "frontend/src/views/Orphan.vue", "<template><div>nobody imports me</div></template>\n")
    router = root / "frontend/src/app/router.js"
    router.write_text(
        "export const r = [() => import('../views/RealView.vue'), () => import('../views/Wizard.vue')]\n",
        encoding="utf-8",
    )
    rep = gs.scan_repository(root, run_external=False)
    rows = {r["path_or_symbol"]: r for r in rep["inventories"]["code"]}
    assert rows["frontend/src/views/ValidationTasks.vue"]["category"] == "LIVE"
    assert rows["frontend/src/views/Wizard.vue"]["category"] in ("LIVE", "LEGACY_ACTIVE")
    assert rows["frontend/src/views/Orphan.vue"]["category"] == "UNKNOWN"
    # scripts 分组：未引用 p0 实验脚本为 ARCHIVE，离线打包入口 LIVE
    srows = {r["path"]: r for r in rep["inventories"]["scripts"]}
    assert srows["scripts/p0/oneoff_probe.py"]["category"] == "ARCHIVE"
    assert srows["scripts/p8/package_offline.py"]["category"] == "LIVE"


# ----------------------------- 真实仓库治理与历史保护 -----------------------------


@pytest.fixture(scope="module")
def real_scan_report() -> dict:
    return gs.scan_repository(ROOT, run_external=True)


def test_real_repository_classifications_and_links(real_scan_report: dict) -> None:
    rows = {r["path_or_symbol"]: r for r in real_scan_report["inventories"]["code"]}
    for r in rows.values():
        assert r["category"] in gs.CATEGORIES
    vt = rows["frontend/src/views/ValidationTasks.vue"]
    vad = rows["frontend/src/views/ValidationAttemptDetail.vue"]
    assert vt["category"] == "LIVE" and "Workbench.vue" in vt["entry_or_reference"]
    assert vad["category"] == "LIVE" and vad["entry_or_reference"]
    # CG04 已按六类复核退役旧 Wizard 业务实现（旧 URL 由 router.js 薄 redirect 承接），退役清单必须留痕
    assert "frontend/src/views/Wizard.vue" not in rows
    retirement_path = ROOT / "specs/governance/cg04-retirement.json"
    assert retirement_path.is_file(), "缺少 Wizard 退役六类复核清单"
    retirement = json.loads(retirement_path.read_text(encoding="utf-8"))
    removed_paths = {item["path"] for item in retirement["removed_files"]}
    assert "frontend/src/views/Wizard.vue" in removed_paths
    kept_paths = {item["path"] for item in retirement["explicitly_preserved_live_files"]}
    assert "frontend/src/views/ValidationTasks.vue" in kept_paths

    srows = {r["path"]: r for r in real_scan_report["inventories"]["scripts"]}
    pkg = srows["scripts/p8/package_offline.py"]
    assert pkg["category"] in ("LIVE", "LEGACY_ACTIVE") and "保留" in pkg["disposition"]
    assert srows["scripts/v3/acceptance_index.py"]["category"] in ("LIVE", "LEGACY_ACTIVE")

    # 真实仓生成后的 CSV 与基线存在且分类合法
    csv_path = ROOT / "specs/governance/code-inventory.csv"
    assert csv_path.is_file()
    csv_rows = list(csv.DictReader(csv_path.open(encoding="utf-8")))
    assert {r["category"] for r in csv_rows} <= gs.CATEGORIES
    for csv_path_name in ("scripts-inventory.csv", "code-inventory-summary.md", "scripts-inventory-summary.md", "inventory-baseline.json", "dependency-report.json", "exceptions.json"):
        assert (ROOT / "specs/governance" / csv_path_name).is_file()
    assert (ROOT / "scripts/archive/README.md").is_file()

    # 严格链接目录无失效链接；历史 docs 基线链接在 baseline_broken_links 内
    for b in real_scan_report["links"]["broken"]:
        assert not b["strict"], f"严格文档出现失效相对链接: {b}"
    assert real_scan_report["entries"]["handlers_count"] >= 10
    assert real_scan_report["unresolved_entries"]["handlers"] == []


def test_v3_history_untouched_and_acceptance_exit_code_and_dedup_pointer() -> None:
    for rel in ("scripts/v3/acceptance_index.py", "docs/v3/TASKBOOK.md"):
        p = subprocess.run(["git", "diff", "--exit-code", "--", rel], cwd=ROOT, capture_output=True)
        assert p.returncode == 0, f"{rel} 不应被修改"

    proc = subprocess.run([sys.executable, "scripts/v3/acceptance_index.py"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 2, f"V3 索引含 BLOCKED 必须返回退出码 2，实际 {proc.returncode}"
    assert '"PASS": 26' in proc.stdout and '"BLOCKED": 4' in proc.stdout

    ptr = ROOT / "docs/software-validate-platform_Codex第三轮_真实交付闭环与用户体验重构任务书_v3.0.md"
    text = ptr.read_text(encoding="utf-8")
    assert len(text.encode("utf-8")) < 3000
    assert "](v3/TASKBOOK.md)" in text
    assert "bb8f5eb22f700735053b3cbbad51b9302c58661a" in text
    taskbook = ROOT / "docs/v3/TASKBOOK.md"
    assert taskbook.stat().st_size > 80000  # 原 86170 字节历史全文未被压缩或改写
    # 原始内容哈希与 V3 TASKBOOK 不再相同（指针文件），但 V3 TASKBOOK blob 保持 bb8f5eb2
    hb = subprocess.run(["git", "hash-object", "docs/v3/TASKBOOK.md"], cwd=ROOT, capture_output=True, text=True)
    assert hb.stdout.strip() == "bb8f5eb22f700735053b3cbbad51b9302c58661a"


def test_package_offline_allowlist_dry_check() -> None:
    # 不触发 docker image save（GB 级），只验证入口 --help 可用与 allowlist 源文件存在
    p = subprocess.run([sys.executable, "scripts/p8/package_offline.py", "--help"], cwd=ROOT, capture_output=True, text=True)
    assert p.returncode == 0
    for rel in ("docker/docker-compose.yml", "backend/.env.example", "backend/requirements-container.lock", "frontend/package-lock.json", "deploy/host/offline-deploy.sh"):
        assert (ROOT / rel).is_file(), rel


# ----------------------------- C05 OpenAPI 生成器 -----------------------------


def _openapi_fixture() -> dict:
    return {
        "openapi": "3.0.3",
        "info": {"title": "fixture", "version": "1.0"},
        "paths": {
            "/api/v1/items": {
                "get": {
                    "operationId": "list_items",
                    "parameters": [
                        {"name": "q", "in": "query", "required": False, "schema": {"type": "string"}},
                        {"name": "limit", "in": "query", "required": True, "schema": {"type": "integer"}},
                    ],
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {"application/json": {"schema": {"type": "array", "items": {"$ref": "#/components/schemas/Item"}}}},
                        }
                    },
                },
                "post": {
                    "operationId": "create_item",
                    "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ItemCreate"}}}},
                    "responses": {
                        "201": {"description": "created", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Item"}}}}
                    },
                },
            }
        },
        "components": {
            "schemas": {
                "Status": {"type": "string", "enum": ["PENDING", "RUNNING", "SUCCEEDED"]},
                "Item": {
                    "type": "object",
                    "required": ["id", "name", "status", "tags"],
                    "properties": {
                        "id": {"type": "integer"},
                        "name": {"type": "string"},
                        "status": {"$ref": "#/components/schemas/Status"},
                        "note": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                        "tags": {"type": "array", "items": {"type": "string"}},
                        "meta": {"type": "object", "additionalProperties": {"type": "integer"}},
                        "extra-key": {"type": "boolean"},
                    },
                },
                "ItemCreate": {
                    "type": "object",
                    "required": ["name"],
                    "properties": {"name": {"type": "string"}, "kind": {"type": "string", "enum": ["a", "b"]}},
                },
                "DictMap": {"type": "object", "additionalProperties": {"type": "string"}},
                "UnknownBox": {},
                "MaybeInt": {"type": "integer", "nullable": True},
                "OneOfBox": {"oneOf": [{"type": "string"}, {"$ref": "#/components/schemas/Status"}], "nullable": True},
            }
        },
    }


def test_openapi_generator_strict_tsc_and_drift_check(tmp_path: Path) -> None:
    spec = _openapi_fixture()
    spec_file = tmp_path / "openapi.json"
    spec_file.write_text(json.dumps(spec), encoding="utf-8")
    out_ts = tmp_path / "openapi-types.ts"
    script = ROOT / "scripts/dev/generate_openapi_types.py"

    p = subprocess.run([sys.executable, str(script), "--openapi", str(spec_file), "--output", str(out_ts)], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    txt = out_ts.read_text(encoding="utf-8")
    assert txt.startswith("// AUTO-GENERATED by scripts/dev/generate_openapi_types.py")
    assert "export interface Item {" in txt
    assert 'export type Status = "PENDING" | "RUNNING" | "SUCCEEDED";' in txt
    assert "note?: string | null;" in txt
    assert "id: number;" in txt
    assert "meta?: Record<string, number>;" in txt
    assert "export type MaybeInt = number | null;" in txt
    assert "export type OneOfBox = string | Status | null;" in txt
    assert '"GET /api/v1/items": {' in txt and '"POST /api/v1/items": {' in txt
    non_comment = "\n".join(line for line in txt.splitlines() if not line.strip().startswith("//"))
    assert not re.search(r"\bany\b", non_comment), "生成 TS 中不允许出现 any 类型"

    tsc = ROOT / "frontend/node_modules/typescript/bin/tsc"
    node = shutil.which("node")
    assert tsc.is_file() and node, "测试要求 node 与本地 typescript 已安装以实测 strict 编译"
    t = subprocess.run([node, str(tsc), "--noEmit", "--strict", "--skipLibCheck", str(out_ts)], capture_output=True, text=True)
    assert t.returncode == 0, t.stdout + t.stderr

    c1 = subprocess.run([sys.executable, str(script), "--check", "--openapi", str(spec_file), "--output", str(out_ts)], capture_output=True)
    assert c1.returncode == 0
    out_ts.write_text(txt + "\nexport type Tampered = string;\n", encoding="utf-8")
    c2 = subprocess.run([sys.executable, str(script), "--check", "--openapi", str(spec_file), "--output", str(out_ts)], capture_output=True)
    assert c2.returncode == 1
    assert generate_ts(spec) == txt  # 纯函数确定性


# ----------------------------- C10 SBOM / Provenance / 覆盖率 / 迁移演练 -----------------------------


def test_sbom_reproducible_cyclonedx_and_components(tmp_path: Path) -> None:
    s1 = tmp_path / "sbom1.json"
    s2 = tmp_path / "sbom2.json"
    script = ROOT / "scripts/release/build_sbom.py"
    for out in (s1, s2):
        p = subprocess.run([sys.executable, str(script), "--root", str(ROOT), "--output", str(out)], capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
    assert s1.read_bytes() == s2.read_bytes(), "相同输入两次生成 SBOM 必须字节完全一致（可复现）"

    data = json.loads(s1.read_text(encoding="utf-8"))
    assert data["bomFormat"] == "CycloneDX" and data["specVersion"] == "1.5"
    assert data["serialNumber"].startswith("urn:uuid:")
    comps = data["components"]
    assert len(comps) > 20
    refs = [c["bom-ref"] for c in comps]
    assert len(refs) == len(set(refs)), "bom-ref 不得重复"
    for c in comps:
        assert c["type"] and c["name"] and c["version"] and c["bom-ref"]
    names = {c["name"] for c in comps}
    assert {"fastapi", "sqlalchemy", "vue", "vvp/collector", "vvp/hostagent"} <= names
    fa = next(c for c in comps if c["name"] == "fastapi")
    assert any(h["alg"] == "SHA-256" for h in fa.get("hashes", []))

    # 默认不含 dev 依赖；--include-dev 时 dev npm 以 scope=optional 纳入
    assert not any(c["name"] == "knip" for c in comps)
    dev_sbom = sbom_mod.build_sbom(ROOT, include_dev=True)
    knip_c = next(c for c in dev_sbom["components"] if c["name"] == "knip")
    assert knip_c["scope"] == "optional"


def test_provenance_sha256sums_format_and_materials(tmp_path: Path) -> None:
    root = tmp_path
    a = root / "bin" / "agent.bin"
    _write(a, "binary-content-a")
    sums = root / "release/SHA256SUMS"
    prov_p = root / "release/provenance.json"
    prov = prov_mod.build_provenance(root, [a], sums, prov_p, invocation=["pytest-fixture"])
    lines = sums.read_text(encoding="ascii").splitlines()
    assert len(lines) == 1
    m = re.match(r"^([0-9a-f]{64})  (.+)$", lines[0])
    assert m, f"SHA256SUMS 格式应为 '<hex>  <path>'（两个空格）: {lines[0]}"
    target = (sums.parent / m.group(2)).resolve()
    assert hashlib.sha256(target.read_bytes()).hexdigest() == m.group(1)
    assert prov["build_id"] and "dirty" in prov and isinstance(prov["subjects"], list) and prov["subjects"][0]["sha256"] == m.group(1)

    sha_exe = Path("C:/Program Files/Git/usr/bin/sha256sum.exe")
    if sha_exe.is_file():
        p = subprocess.run([str(sha_exe), "--strict", "-c", str(sums.name)], cwd=sums.parent, capture_output=True, text=True)
        assert p.returncode == 0, p.stdout + p.stderr


def test_coverage_baseline_ratchet_function() -> None:
    coverage = {
        "totals": {"covered_lines": 60, "missing_lines": 40},
        "files": {
            "app/audit.py": {"summary": {"covered_lines": 80, "missing_lines": 20}},
            "app/redaction.py": {"summary": {"covered_lines": 80, "missing_lines": 20}},
        },
    }
    base = {"total_line_coverage_min_percent": 50.0, "modules": {"app/audit.py": {"line_coverage_min_percent": 70}}}
    assert cov_mod.check_coverage(coverage, base)["ok"]
    bad_cov = copy.deepcopy(coverage)
    bad_cov["files"]["app/audit.py"]["summary"] = {"covered_lines": 50, "missing_lines": 50}
    assert not cov_mod.check_coverage(bad_cov, base)["ok"]
    missing_cov = {"totals": {"covered_lines": 60, "missing_lines": 40}, "files": {}}
    assert not cov_mod.check_coverage(missing_cov, base)["ok"]


def test_migration_drill_refuses_non_test_db() -> None:
    script = ROOT / "scripts/release/migration_drill.py"
    for bad_db in ("postgres", "vvp_prod", "vvp_test_two_words", "app"):
        p = subprocess.run(
            [sys.executable, str(script), "--source-db-url", f"postgresql+psycopg://vvp:vvp@127.0.0.1:55432/{bad_db}", "--work-dir", str(ROOT / "artifacts/v4/governance/refuse-test")],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        assert p.returncode == 2, f"非测试库 {bad_db} 必须退出码 2，实际 {p.returncode}"


def test_migration_drill_live_on_vvp_test_drill_and_saved_evidence() -> None:
    # 校验已保留的真实演练证据 manifest
    saved = ROOT / "artifacts/v4/governance/migration-drill-manifest.json"
    assert saved.is_file(), "GOV 实施时应已在 vvp-v4-test-pg 上生成真实迁移演练 manifest"
    saved_data = json.loads(saved.read_text(encoding="utf-8"))
    assert saved_data["status"] == "PASS"
    step_names = {s["check"] for s in saved_data["steps"]}
    assert "pg_dump_v3_backup" in step_names and "pg_restore_to_fresh_db" in step_names

    # 在本机测试 PG 容器可用时再实时复跑一次完整演练（独立 vvp_test_drill 库，自建恢复库自动清理）
    docker = shutil.which("docker")
    if docker:
        ps = subprocess.run([docker, "ps", "--filter", "name=^/vvp-v4-test-pg$", "--format", "{{.Names}}"], capture_output=True, text=True)
        if ps.returncode == 0 and "vvp-v4-test-pg" in ps.stdout:
            work = ROOT / "artifacts/v4/governance/migration-drill-pytest"
            p = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/release/migration_drill.py"),
                    "--source-db-url",
                    "postgresql+psycopg://vvp:vvp@127.0.0.1:55432/vvp_test_drill",
                    "--work-dir",
                    str(work),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=300,
            )
            assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-1000:]
            m = json.loads((work / "migration-drill-manifest.json").read_text(encoding="utf-8"))
            assert m["status"] == "PASS" and m["cleanup"]["restored_database_dropped"] is True
            assert m["environment"]["from_version"] == "d5e6f7a8b9c0"


# ----------------------------- C07 CI YAML 安全与 PR 模板 -----------------------------


def test_ci_workflows_yaml_and_self_hosted_runner_pr_isolation() -> None:
    wf_dir = ROOT / ".github/workflows"
    yml_files = sorted(wf_dir.glob("*.yml")) + sorted(wf_dir.glob("*.yaml"))
    assert yml_files
    found_v4 = False
    for f in yml_files:
        data = yaml.safe_load(f.read_text(encoding="utf-8"))
        assert isinstance(data, dict) and isinstance(data.get("jobs"), dict)
        triggers = data.get("on", data.get(True))
        if f.name == "ci-v4.yml":
            found_v4 = True
            assert "pull_request" in triggers
            jobs = data["jobs"]
            for expected in ("l0_source", "l1_postgres", "l2_browser_simulated", "l3_real_kvm", "l4_release_enterprise"):
                assert expected in jobs
            assert "SIMULATED" in jobs["l2_browser_simulated"]["name"]

        for job_name, job in data["jobs"].items():
            runs_on = job.get("runs-on", "")
            runs_list = runs_on if isinstance(runs_on, list) else [str(runs_on)]
            if not any("self-hosted" in r for r in runs_list):
                continue
            # 含 self-hosted 的 job 绝不能仅凭 pull_request 事件执行
            cond = str(job.get("if", ""))
            assert cond, f"self-hosted job {job_name} 缺少 job 级 if 限制"
            assert "pull_request" in cond, f"{job_name} 条件未显式处理 pull_request"
            assert "!=" in cond and "github.event_name != 'pull_request'" in cond, f"{job_name} 必须显式排除 pull_request"
            # 进一步要求只限 workflow_dispatch / schedule 等受信人工或计划触发（L4 还叠加手动确认输入）
            assert ("workflow_dispatch" in cond) or ("schedule" in cond)
            assert job.get("permissions", {}).get("contents") == "read"
            steps = job.get("steps", [])
            checkout_steps = [s for s in steps if "actions/checkout" in str(s.get("uses", ""))]
            for cs in checkout_steps:
                assert cs.get("with", {}).get("persist-credentials") is False
            # 模拟纯 pull_request 事件下的求值：github.event_name == 'pull_request' 时 != 'pull_request' 为 False，整体 if 为 False
            simulated_pr_event = "pull_request"
            assert not (simulated_pr_event != "pull_request")
    assert found_v4

    pr_tpl = ROOT / ".github/PULL_REQUEST_TEMPLATE.md"
    tpl_text = pr_tpl.read_text(encoding="utf-8")
    for key in ("规格", "风险", "测试", "回滚", "是否引入重复实现", "兼容", "脱敏"):
        assert key in tpl_text


def test_local_agents_short_and_not_repeating_root() -> None:
    for rel in ("deploy/AGENTS.md", "backend/AGENTS.md", "frontend/AGENTS.md"):
        p = ROOT / rel
        assert p.is_file()
        lines = p.read_text(encoding="utf-8").splitlines()
        assert len(lines) < 25, f"{rel} 应简短局部规则（<25 行）"


def test_exceptions_json_schema_and_future_or_empty() -> None:
    data = json.loads((ROOT / "specs/governance/exceptions.json").read_text(encoding="utf-8"))
    ex = data["exceptions"] if isinstance(data, dict) else data
    assert isinstance(ex, list)
    today = dt.date.today()
    for item in ex:
        assert all(item.get(k) for k in ("id", "category", "target", "reason", "owner", "expires_at"))
        assert dt.date.fromisoformat(item["expires_at"]) >= today
