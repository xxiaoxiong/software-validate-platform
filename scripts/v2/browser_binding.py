"""Change snapshot, delivery artifact and contract using the actual workspace and check stale requests."""
import json
import os
import re
import time
from urllib.parse import parse_qs, urlsplit

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, ROOT, login, screenshot


def main():
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    scope = f"projects/{PROJECT}/"
    samples = ROOT / "artifacts/test-evidence/p5-deployment"
    native = json.loads((samples / "native-after-fix-run.json").read_text(encoding="utf8"))
    docker = json.loads((samples / "docker-ok-run.json").read_text(encoding="utf8"))
    version = native["product_version_id"]
    assert docker["product_version_id"] == version
    changed_snapshot = 43
    assert changed_snapshot != native["snapshot_id"]
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=30, trust_env=False) as client:
        token = client.post("auth/login", json={"username": "admin", "password": secret}).raise_for_status().json()["access_token"]
        client.headers["Authorization"] = "Bearer " + token
        product = next(row["id"] for row in client.get(scope + "products").raise_for_status().json() if any(
            version == item["id"] for item in client.get(f"{scope}products/{row['id']}").raise_for_status().json()["versions"]))
        contracts_url = f"{scope}product-versions/{version}/contracts"
        contracts = client.get(contracts_url).raise_for_status().json()
        original = next(row for row in contracts if row["id"] == native["contract_version_id"])
        alternate = next((row for row in contracts if row["state"] == "published" and row["id"] != original["id"]), None)
        if not alternate:
            alternate = client.post(contracts_url, json={"rules": original["rules"]}).raise_for_status().json()
            client.post(f"{scope}contracts/{alternate['id']}/publish", json={}).raise_for_status()
        evidence = {}
        with sync_playwright() as automation:
            browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            login(page, secret, "1440x900")
            page.goto(f"{BASE}/{scope}wizard?snapshot={native['snapshot_id']}")
            title = f"V2 资产变更实测 {time.time_ns() // 1_000_000}"
            dialog = page.get_by_role("dialog", name="新建验证任务")
            dialog.get_by_label("任务名称").fill(title)
            with page.expect_response(re.compile(r"/validation-tasks$")) as request:
                dialog.get_by_role("button", name="创建并准备资产").click()
            assert request.value.status == 201
            task = request.value.json()["id"]
            task_url = f"{scope}validation-tasks/{task}"
            steps = page.get_by_role("navigation", name="验证操作步骤")

            def analyze(choose, contract):
                page.get_by_role("button", name="加载快照事实").click()
                expect(page.get_by_role("heading", name="关键事实")).to_be_visible()
                page.get_by_role("button", name="下一步：产品与制品").click()
                if choose is native:
                    page.get_by_label("产品", exact=True).select_option(str(product))
                    page.get_by_label("产品版本").select_option(str(version))
                term = f"#{choose['artifact_id']}"
                page.get_by_label("查找软件制品").fill(term)
                with page.expect_response(lambda response: urlsplit(response.url).path.endswith("/artifacts")
                                          and parse_qs(urlsplit(response.url).query).get("q") == [term]) as filtered:
                    page.get_by_role("button", name="搜索制品").click()
                assert filtered.value.status == 200
                matches = filtered.value.json()["items"]
                assert len(matches) == 1 and matches[0]["id"] == choose["artifact_id"] and matches[0]["product_version_id"] == version
                page.get_by_label("软件制品", exact=True).select_option(str(choose["artifact_id"]))
                page.get_by_label("部署配方").select_option(str(choose["recipe_id"]))
                page.get_by_label("已发布契约").select_option(str(contract))
                page.get_by_role("button", name="下一步：兼容性预检").click()
                expect(page.get_by_text("尚未执行预检。", exact=True)).to_be_visible()
                with page.expect_response(re.compile(r"/compatibility-runs$")) as precheck:
                    page.get_by_role("button", name="执行兼容性预检").click()
                assert precheck.value.status == 201

            analyze(native, original["id"])
            page.get_by_role("button", name="下一步：生成复现计划").click()
            with page.expect_response(re.compile(r"/reproduction-plans$")) as planned:
                page.get_by_role("button", name="生成复现计划", exact=True).click()
            assert planned.value.status == 201
            old_plan = planned.value.json()["id"]
            old = client.get(task_url).raise_for_status().json()["current_attempt"]
            assert old["plan_id"] == old_plan
            steps.get_by_role("button", name="选择客户快照").click()
            page.get_by_label("查找客户快照").fill(f"#{changed_snapshot}")
            with page.expect_response(re.compile(r"/environment-snapshots\?")) as searched:
                page.get_by_role("button", name="搜索快照").click()
            assert searched.value.status == 200
            assert [row["id"] for row in searched.value.json()["items"]] == [changed_snapshot]
            page.get_by_label("客户环境快照").select_option(str(changed_snapshot))
            analyze(docker, alternate["id"])
            latest = client.get(task_url).raise_for_status().json()
            active = latest["current_attempt"]
            assert active["revision"] == 2 and active["plan_id"] is None and active["sandbox_id"] is None
            assert latest["attempts"][1]["plan_id"] == old_plan
            assert active["binding"]["snapshot_id"] == changed_snapshot and active["binding"]["artifact_id"] == docker["artifact_id"]
            assert active["binding"]["contract_version_id"] == alternate["id"]
            steps.get_by_role("button", name=re.compile(r"复现计划$")).click()
            expect(page.get_by_text(re.compile(rf"^计划 #{old_plan}\b"))).to_have_count(0)
            evidence["screenshot"] = screenshot(page, "1440x900", "validation-bindings-changed")
            browser.close()

        old_rejected = client.post(scope + "reproduction-plans", json={"run_id": old["compatibility_run_id"],
                                                                      "validation_attempt_id": old["id"]})
        wrong_snapshot = client.post(scope + "compatibility-runs", json={
            "product_version_id": version, "artifact_id": docker["artifact_id"], "contract_version_id": alternate["id"],
            "snapshot_id": native["snapshot_id"], "validation_attempt_id": active["id"],
        })
        assert old_rejected.status_code == wrong_snapshot.status_code == 409
        assert old_rejected.json()["error_code"] == "STALE_ATTEMPT"
        assert wrong_snapshot.json()["error_code"] == "ATTEMPT_BINDING_MISMATCH"
        evidence.update(task=task, initial={"attempt": old["id"], "plan": old_plan, "snapshot": native["snapshot_id"]},
                        next={"attempt": active["id"], "plan": active["plan_id"], "snapshot": changed_snapshot,
                              "artifact": docker["artifact_id"], "contract": alternate["id"]},
                        stale_request=old_rejected.json()["error_code"], wrong_snapshot=wrong_snapshot.json()["error_code"])
    (EVIDENCE / "browser-binding.json").write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print(f"Task {task}: snapshot, artifact and contract changes discard the old plan while preserving its historical revision")


if __name__ == "__main__":
    main()
