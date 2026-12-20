"""Verify every matrix filter and both page axes using recorded deployment evidence."""
import json
import os
from urllib.parse import parse_qs, urlsplit

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, no_overflow, screenshot


def grid_request(response, key, value):
    parts = urlsplit(response.url)
    return parts.path.endswith("/compatibility-matrix/grid") and parse_qs(parts.query).get(key) == [str(value)]


def main():
    scope = f"projects/{PROJECT}/"
    sample = json.loads((EVIDENCE / "browser-docker.json").read_text(encoding="utf8"))
    password = os.environ["VVP_ADMIN_PASSWORD"]
    evidence = {}
    with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=30, trust_env=False) as client:
        auth = client.post("auth/login", json={"username": "admin", "password": password}).raise_for_status().json()
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        attempt = client.get(f"{scope}validation-tasks/{sample['task_id']}").raise_for_status().json()["current_attempt"]
        asset = attempt["binding"]
        snapshot = client.get(f"{scope}environment-snapshots/{asset['snapshot_id']}",
                              params={"include_facts": False}).raise_for_status().json()
        facts = snapshot["summary"]["key_facts"]
        chosen = {"os_id": facts["os.id"]["value"], "arch": facts["cpu.arch"]["value"],
                  "backend": "kvm", "version_id": asset["product_version_id"]}
        overall = client.get(scope + "compatibility-matrix/grid").raise_for_status().json()
        assert overall["snapshot_total"] > overall["snapshot_size"] and overall["asset_total"] > overall["asset_size"]
        with sync_playwright() as automation:
            browser = automation.chromium.launch(channel="chrome")
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            login(page, password, "1440x900", project_id=PROJECT)
            page.goto(f"{BASE}/{scope}compatibility")
            table = page.get_by_role("region", name="环境与制品兼容性矩阵")
            expect(table.get_by_role("columnheader")).to_have_count(overall["asset_size"] + 1)
            with page.expect_response(lambda reply: grid_request(reply, "asset_page", 2)) as next_assets:
                page.get_by_role("button", name="下页制品").click()
            assert next_assets.value.ok
            assert {row["id"] for row in overall["assets"]}.isdisjoint(row["id"] for row in next_assets.value.json()["assets"])
            with page.expect_response(lambda reply: grid_request(reply, "snapshot_page", 2)) as next_environments:
                page.get_by_role("button", name="下页环境").click()
            assert next_environments.value.ok
            assert {row["id"] for row in overall["snapshots"]}.isdisjoint(row["id"] for row in next_environments.value.json()["snapshots"])
            assert parse_qs(urlsplit(next_environments.value.url).query)["asset_page"] == ["2"]
            page.set_viewport_size({"width": 412, "height": 892})
            expect(table).to_be_visible()
            no_overflow(page)
            viewport = table.evaluate("(el) => [el.clientWidth, el.scrollWidth]")
            assert viewport[0] < viewport[1]
            evidence["mobile"] = screenshot(page, "412x892", "compatibility-matrix-scrolled-region")
            page.set_viewport_size({"width": 1440, "height": 900})
            for key, label in (("os_id", "目标系统"), ("arch", "目标架构"), ("backend", "复现后端"), ("version_id", "产品版本")):
                with page.expect_response(lambda reply: grid_request(reply, key, chosen[key])) as filtered:
                    page.get_by_label(label).select_option(str(chosen[key]))
                assert filtered.value.ok
            assert parse_qs(urlsplit(filtered.value.url).query) == {
                **{key: [str(value)] for key, value in chosen.items()}, "snapshot_page": ["1"], "asset_page": ["1"],
            }
            grid = filtered.value.json()
            assert all(item["os"] == chosen["os_id"] and item["arch"] == chosen["arch"] for item in grid["snapshots"])
            assert all(item["version_id"] == chosen["version_id"] for item in grid["assets"])
            cell = page.get_by_role("button", name=f"查看快照 {asset['snapshot_id']} 与制品 {asset['artifact_id']} 的证据", exact=True)
            for _ in range((grid["snapshot_total"] + grid["snapshot_size"] - 1) // grid["snapshot_size"]):
                expect(table).to_be_visible()
                if cell.is_visible():
                    break
                page.get_by_role("button", name="下页环境").click()
            expect(cell).to_be_visible()
            cell.click()
            dialog = page.get_by_role("dialog", name="单元格证据")
            for phase in ("兼容性预检", "环境复现", "部署执行", "人工验收", "报告结论"):
                expect(dialog.get_by_text(phase, exact=True).first).to_be_visible()
            expect(dialog.get_by_role("link", name=f"报告 #{attempt['report_id']}", exact=True).first).to_be_visible()
            evidence["cell"] = screenshot(page, "1440x900", "compatibility-matrix-validated-cell")
            dialog.get_by_role("button", name="关闭", exact=True).click()
            page.get_by_label("复现后端").select_option("tcg")
            for _ in range((grid["snapshot_total"] + grid["snapshot_size"] - 1) // grid["snapshot_size"]):
                expect(table).to_be_visible()
                if cell.is_visible():
                    break
                page.get_by_role("button", name="下页环境").click()
            cell.click()
            expect(dialog.get_by_text("尚未验证", exact=True)).to_be_visible()
            expect(dialog.get_by_role("link", name="报告", exact=False)).to_have_count(0)
            browser.close()
        evidence.update(status="PASS", filters=chosen, snapshots=overall["snapshot_total"], artifacts=overall["asset_total"],
                        report=attempt["report_id"], missing_backend_unverified=True, mobile_widths=viewport)
    (EVIDENCE / "browser-matrix-filters.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("PASS four matrix filters, both page axes, historical outcome and contained horizontal scroll")


if __name__ == "__main__":
    main()
