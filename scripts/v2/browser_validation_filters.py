"""Exercise server-side workflow filters and pagination using persisted records."""
import json
import os
import re
from datetime import datetime, timedelta
from time import time_ns
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, no_overflow, screenshot
from managed_deployment import post


def main():
    reference = json.loads((EVIDENCE / "browser-validation.json").read_text(encoding="utf8"))
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    evidence = {"sample_task": reference["task_id"], "checks": {}}
    checks = evidence["checks"]
    url = f"{BASE}/projects/{PROJECT}/wizard"
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=30, trust_env=False) as client:
        auth = post(client, "auth/login", username="admin", password=secret)
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        task = client.get(f"projects/{PROJECT}/validation-tasks/{reference['task_id']}").raise_for_status().json()
        assert task["current_attempt"]["report_verdict"] == "PASS_IN_SCOPE"
        binding = task["current_attempt"]["binding"]
        created = datetime.fromisoformat(task["created_at"]).astimezone().date()
        date_value = created.isoformat()
        title = task["title"] + f" #{task['id']}"
        project = post(client, "projects", name="验证任务分页实测", key=f"workflow-pagination-{time_ns() // 1_000_000}")
        scope = f"projects/{project['id']}/"
        try:
            drafts = [post(client, scope + "validation-tasks", title=f"分页草稿 {index + 1:02d}", request_key=uuid4().hex)
                      for index in range(21)]
            evidence["pagination_project"] = project["id"]
            with sync_playwright() as automation:
                browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
                page = browser.new_page(viewport={"width": 1280, "height": 720})
                login(page, secret, "1280x720")
                page.goto(url)
                table = page.get_by_role("region", name="验证任务列表")
                expect(table).to_be_visible()
                page.get_by_text("更多筛选", exact=True).click()
                page.get_by_label("查找任务").fill(task["title"])
                page.get_by_label("客户或主机").fill(binding["snapshot_alias"])
                page.get_by_label("产品", exact=True).fill(binding["product_name"])
                page.get_by_label("阶段", exact=True).select_option("report")
                page.get_by_label("状态", exact=True).select_option("PASS_IN_SCOPE")
                page.get_by_label("开始日期").fill(date_value)
                page.get_by_label("结束日期").fill(date_value)
                endpoint = re.compile(rf"/api/v1/projects/{PROJECT}/validation-tasks\?")
                with page.expect_response(endpoint) as matched:
                    page.get_by_role("button", name="搜索", exact=True).click()
                assert matched.value.status == 200
                payload = matched.value.json()
                assert payload["total"] == 1 and payload["items"][0]["id"] == task["id"]
                assert payload["items"][0]["phase"] == "report" and payload["items"][0]["status"] == "PASS_IN_SCOPE"
                query = parse_qs(urlparse(matched.value.url).query)
                assert set(query).issuperset({"customer", "product", "phase", "status", "created_from", "created_before"})
                expect(table.get_by_role("link", name=title, exact=True)).to_be_visible()
                no_overflow(page)
                evidence["filtered"] = screenshot(page, "1280x720", "validation-filters")
                checks["combined_filters_match_one_real_report"] = True

                page.reload()
                expect(page.get_by_label("状态", exact=True)).to_have_value("PASS_IN_SCOPE")
                expect(page.get_by_label("客户或主机")).to_have_value(binding["snapshot_alias"])
                table.get_by_role("link", name=title, exact=True).click()
                expect(page.get_by_role("heading", name=task["title"], exact=True)).to_be_visible()
                page.go_back()
                expect(table.get_by_role("link", name=title, exact=True)).to_be_visible()
                checks["reload_and_detail_back_restore_filters"] = True

                page.get_by_label("状态", exact=True).select_option("FAILED")
                with page.expect_response(endpoint) as missing:
                    page.get_by_role("button", name="搜索", exact=True).click()
                assert missing.value.status == 200 and missing.value.json()["total"] == 0
                expect(page.get_by_text("暂无匹配任务", exact=True)).to_be_visible()
                checks["older_failed_revision_does_not_change_latest_report_filter"] = True

                page.get_by_label("结束日期").fill((created - timedelta(days=1)).isoformat())
                page.get_by_role("button", name="搜索", exact=True).click()
                expect(page.get_by_role("alert")).to_contain_text("结束日期不能早于开始日期")
                checks["inverted_dates_have_visible_feedback"] = True
                page.get_by_role("button", name="清除筛选", exact=True).click()
                expect(table).to_be_visible()
                assert not parse_qs(urlparse(page.url).query)

                page.goto(f"{BASE}/projects/{project['id']}/wizard")
                expect(page.get_by_text("共 21 条 · 第 1 页", exact=True)).to_be_visible()
                expect(table.get_by_role("link", name=f"分页草稿 21 #{drafts[-1]['id']}")).to_be_visible()
                page.get_by_role("button", name="下一页", exact=True).click()
                expect(page.get_by_text("共 21 条 · 第 2 页", exact=True)).to_be_visible()
                expect(table.get_by_role("link", name=f"分页草稿 01 #{drafts[0]['id']}")).to_be_visible()
                expect(table.get_by_role("link", name=re.compile("分页草稿"))).to_have_count(1)
                page.reload()
                expect(page.get_by_text("共 21 条 · 第 2 页", exact=True)).to_be_visible()
                expect(table.get_by_role("link", name=f"分页草稿 01 #{drafts[0]['id']}")).to_be_visible()
                assert task["title"] not in table.inner_text()
                checks["pagination_and_project_scope_hold_after_reload"] = True
                browser.close()
        finally:
            archived = client.patch(f"projects/{project['id']}", json={"archived": True}).raise_for_status().json()
            assert archived["archived"] is True
            evidence["temporary_project_archived"] = True
    (EVIDENCE / "browser-validation-filters.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print("Chrome validated combined filters, report revision scope, persistent paging and date handling")


if __name__ == "__main__":
    main()
