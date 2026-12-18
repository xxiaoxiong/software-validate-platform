"""Exercise versioned contract editing, comparison and JSON exchange in Chrome."""
import json
import os
import re
import uuid

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, no_overflow, screenshot
from managed_deployment import post


def create_in_browser(page, first, second):
    dialog = page.get_by_role("dialog", name="创建契约草稿")
    page.get_by_role("button", name="新建草稿").click()
    rule = dialog.get_by_role("group", name="规则 1")
    rule.get_by_label("规则标识").fill(first["id"])
    rule.get_by_label("环境领域").select_option("cpu")
    rule.get_by_label("事实键", exact=True).fill(first["fact_key"])
    rule.get_by_label("期望值").fill(first["expected"])
    expect(rule.locator("small").filter(has_text="uname -m 归一化后的架构")).to_be_visible()
    dialog.get_by_role("button", name="添加规则").click()
    rule = dialog.get_by_role("group", name="规则 2")
    rule.get_by_label("规则标识").fill(second["id"])
    rule.get_by_label("环境领域").select_option("os")
    rule.get_by_label("事实键", exact=True).fill(second["fact_key"])
    rule.get_by_label("比较方式").select_option("exists")
    with page.expect_response(re.compile(r"/product-versions/\d+/contracts$")) as saved:
        dialog.get_by_role("button", name="保存草稿").click()
    assert saved.value.status == 201, saved.value.json()
    return saved.value.json()


def publish(page, draft):
    row = page.get_by_role("row").filter(has=page.get_by_role("cell", name=f"v{draft['version']}", exact=True))
    row.get_by_role("button", name="发布", exact=True).click()
    confirm = page.get_by_role("dialog", name=f"发布契约 v{draft['version']}")
    with page.expect_response(re.compile(rf"/contracts/{draft['id']}/publish$")) as receipt:
        confirm.get_by_role("button", name="发布契约", exact=True).click()
    assert receipt.value.status == 200
    expect(row).to_contain_text("已发布")
    return receipt.value.json()


def check_comparators(client, scope, version, source_snapshot, measured):
    raw = client.get(f"projects/{PROJECT}/environment-snapshots/{source_snapshot}/raw").raise_for_status().content
    uploaded = client.post(scope + "environment-reports/import",
                           files={"file": ("comparator-source.json", raw, "application/json")},
                           data={"host_alias": "comparator-measured-target"}).raise_for_status().json()
    memory = measured["mem.total_kb"]
    release = measured["lib.glibc"]
    assert measured["container.docker.present"] is False and "sse2" in measured["cpu.flags"]
    specs = [
        ("exists", "cpu.arch", None), ("absent", "container.docker.version", None), ("not_exists", "container.docker.version", None),
        ("eq", "container.docker.present", False), ("ne", "cpu.arch", "aarch64"), ("in", "cpu.arch", ["x86_64"]),
        ("not_in", "cpu.arch", ["aarch64"]), ("contains_all", "cpu.flags", ["sse2"]), ("contains_any", "cpu.flags", ["sse2"]),
        ("regex", "cpu.arch", r"^x86_64$"), ("gt", "mem.total_kb", memory - 1), ("gte", "mem.total_kb", memory),
        ("lt", "mem.total_kb", memory + 1), ("lte", "mem.total_kb", memory), ("range", "mem.total_kb", [memory, memory + 1]),
        ("version_eq", "lib.glibc", release), ("version_ne", "lib.glibc", "0"), ("version_gt", "lib.glibc", "0"),
        ("version_gte", "lib.glibc", release), ("version_lt", "lib.glibc", "999"), ("version_lte", "lib.glibc", release),
    ]
    rules = [{"id": op, "operator": op, "fact_key": key, "expected": value, "severity": "warn"} for op, key, value in specs]
    rules.extend([
        {"id": "boolean-type", "operator": "eq", "fact_key": "cpu.arch", "expected": True},
        {"id": "unmeasured-version", "operator": "version_eq", "fact_key": "container.docker.version", "expected": "27.5.1"},
        {"id": "architecture-mismatch", "operator": "eq", "fact_key": "cpu.arch", "expected": "aarch64"},
        {"id": "conditional", "operator": "exists", "fact_key": "os.id",
         "condition": {"fact_key": "cpu.arch", "operator": "eq", "expected": "aarch64"}},
    ])
    draft = post(client, f"{scope}product-versions/{version}/contracts", rules=rules)
    published = post(client, f"{scope}contracts/{draft['id']}/publish")
    run = post(client, scope + "compatibility-runs", snapshot_id=uploaded["id"], contract_version_id=published["id"],
               product_version_id=version)
    actual = {item["rule_id"]: item for item in run["items"]}
    expected = dict.fromkeys((op for op, _, _ in specs), "PASS")
    expected.update({"boolean-type": "UNVERIFIED", "unmeasured-version": "UNVERIFIED",
                     "architecture-mismatch": "FAIL", "conditional": "NOT_APPLICABLE"})
    assert {key: actual[key]["result"] for key in expected} == expected
    return {"run": run["id"], "contract": published["id"], "snapshot": uploaded["id"],
            "results": expected, "comparator_version": actual["boolean-type"]["comparator_version"]}


def main():
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    diff = json.loads((EVIDENCE / "browser-snapshot-diff.json").read_text(encoding="utf8"))["cross_architecture"]
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=35, trust_env=False) as client:
        token = post(client, "auth/login", username="admin", password=secret)
        client.headers["Authorization"] = "Bearer " + token["access_token"]
        facts = {}
        for snapshot in (diff["base"], diff["target"]):
            actual = client.get(f"projects/{PROJECT}/environment-snapshots/{snapshot}").raise_for_status().json()
            facts[snapshot] = {row["fact_key"]: row["value"] for row in actual["facts"] if row["status"] == "COLLECTED"}
        x86, arm = facts[diff["target"]], facts[diff["base"]]
        assert x86["cpu.arch"] == "x86_64" and arm["cpu.arch"] == "aarch64"
        project = post(client, "projects", key=f"contract-review-{uuid.uuid4().hex[:9]}", name="契约版本浏览器验证")
        scope = f"projects/{project['id']}/"
        product = post(client, scope + "products", name="实际环境契约对比")
        version = post(client, f"{scope}products/{product['id']}/versions", version="1.0")
        architecture = {"id": "architecture", "fact_key": "cpu.arch", "expected": x86["cpu.arch"]}
        kernel = {"id": "kernel", "fact_key": "os.kernel_release"}
        evidence = {"project": project["id"], "measured_snapshots": [diff["target"], diff["base"]]}
        try:
            with sync_playwright() as automation:
                browser = automation.chromium.launch(channel="chrome")
                page = browser.new_page(viewport={"width": 1280, "height": 720}, accept_downloads=True)
                login(page, secret, "1280x720")
                page.goto(f"{BASE}/{scope}products/{product['id']}")
                page.get_by_role("navigation", name="产品版本资产").get_by_role("button", name="部署契约", exact=True).click()
                baseline = publish(page, create_in_browser(page, architecture, kernel))
                assert baseline["product_version_id"] == version["id"] and len(baseline["rules"]) == 2
                with page.expect_download() as shipment:
                    page.get_by_role("button", name="下载规则 JSON", exact=True).click()
                assert shipment.value.suggested_filename == f"contract-{baseline['id']}-v{baseline['version']}.json"
                payload = json.loads(shipment.value.path().read_text(encoding="utf8"))
                assert payload["rules"] == baseline["rules"]
                payload["rules"] = [
                    {**payload["rules"][0], "expected": arm["cpu.arch"]},
                    {"id": "system", "fact_key": "os.id", "operator": "eq", "expected": arm["os.id"], "severity": "warn"},
                ]
                page.get_by_role("button", name="新建草稿").click()
                editor = page.get_by_role("dialog", name="创建契约草稿")
                editor.get_by_role("button", name="高级 JSON").click()
                picker = editor.get_by_label("导入规则文件")
                picker.set_input_files({"name": "invalid.json", "mimeType": "application/json", "buffer": b'{"rules":false}'})
                expect(editor.get_by_role("alert")).to_contain_text("非空规则列表")
                picker.set_input_files({"name": "measured-contract.json", "mimeType": "application/json",
                                        "buffer": json.dumps(payload).encode("utf8")})
                expect(editor.get_by_role("alert")).to_have_count(0)
                editor.get_by_role("button", name="返回可视化编辑").click()
                expect(editor.get_by_role("group", name="规则 1").get_by_label("期望值")).to_have_value("aarch64")
                with page.expect_response(re.compile(r"/product-versions/\d+/contracts$")) as saved:
                    editor.get_by_role("button", name="保存草稿").click()
                assert saved.value.status == 201
                target = publish(page, saved.value.json())
                compare = page.get_by_role("button", name="比较契约版本")
                compare.click()
                comparison = page.get_by_role("dialog", name="契约版本差异")
                table = comparison.get_by_role("region", name="契约规则版本差异")
                for word in ("architecture", "kernel", "system", "x86_64", "aarch64", "新增", "移除", "变更"):
                    expect(table).to_contain_text(word)
                no_overflow(page)
                evidence["capture"] = screenshot(page, "1280x720", "contract-version-differences")
                comparison.get_by_label("基准版本").select_option(str(target["id"]))
                expect(comparison.get_by_text("请选择两个不同版本", exact=True)).to_be_visible()
                comparison.press("Escape")
                expect(compare).to_be_focused()
                browser.close()
                unchanged = client.get(f"{scope}contracts/{baseline['id']}").raise_for_status().json()
                assert unchanged["rules"] == baseline["rules"] and unchanged["content_sha256"] == baseline["content_sha256"]
                evidence.update(base=baseline["id"], target=target["id"], preserved_base_sha256=unchanged["content_sha256"],
                                json_roundtrip=True, compared=["added", "removed", "changed"])
            evidence["comparators"] = check_comparators(client, scope, version["id"], diff["target"], x86)
        finally:
            archived = client.patch(f"projects/{project['id']}", json={"archived": True}).raise_for_status().json()
            evidence["archived"] = archived["archived"]
            (EVIDENCE / "browser-contract-versions.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
