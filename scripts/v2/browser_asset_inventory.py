"""Exercise catalog and artifact pages using the project's existing release assets."""

import hashlib
import json
import os
import re

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, no_overflow, screenshot


def release_assets(password):
    with httpx.Client(base_url=f"{BASE}/api/v1/", trust_env=False, timeout=30) as client:
        auth = client.post("auth/login", json={"username": "admin", "password": password}).raise_for_status().json()
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        scope = f"projects/{PROJECT}"
        catalog = client.get(scope + "/products").raise_for_status().json()
        paged = client.get(scope + "/products", params={"page": 2, "page_size": 5, "sort": "newest"}).raise_for_status().json()
        assert paged["items"] == catalog[::-1][5:10] and paged["total"] == len(catalog) > 5
        full = client.get(scope + "/artifacts", params={"page_size": 100, "sort": "oldest"}).raise_for_status().json()
        assets = full["items"]
        assert len(assets) == full["total"] > 5
        target = min((row for row in assets if row["product_version_id"] and row["deployment_mode"] and row["analysis"].get("status") == "OK"),
                     key=lambda row: row["size_bytes"])
        query = {"q": f"#{target['id']}", "deployment_mode": target["deployment_mode"], "summary": "true"}
        summary = client.get(scope + "/artifacts", params=query).raise_for_status().json()["items"]
        assert len(summary) == 1 and summary[0]["id"] == target["id"]
        assert set(summary[0]["analysis"]) == {"architectures", "architecture"} and summary[0]["product_name"]
        assert len(json.dumps(summary[0])) < len(json.dumps(target))
        product = client.get(f"{scope}/products/{summary[0]['product_id']}").raise_for_status().json()
        bounded = client.get(f"{scope}/products/{product['id']}", params={
            "include_artifacts": "false", "include_asset_summary": "true",
        }).raise_for_status().json()
        assert bounded["artifacts"] == []
        for version in bounded["versions"]:
            bound = [row for row in product["artifacts"] if row["product_version_id"] == version["id"]]
            assert version["artifact_count"] == len(bound)
            assert version["deployment_modes"] == sorted({row["deployment_mode"] for row in bound if row["deployment_mode"]})
        foreign = next(row["id"] for row in client.get("projects").raise_for_status().json() if row["id"] != PROJECT)
        assert client.get(f"projects/{foreign}/artifacts", params=query).raise_for_status().json()["total"] == 0
        assert client.get(f"projects/{foreign}/artifacts/{target['id']}").status_code == 404
        assert client.get(f"projects/{foreign}/products/{product['id']}").status_code == 404
        return catalog, assets, {**target, **{key: summary[0][key] for key in ("product_id", "product_name", "product_version")}}, foreign


def main():
    password = os.environ["VVP_ADMIN_PASSWORD"]
    channel = os.environ.get("VVP_BROWSER", "chrome")
    products, assets, target, foreign = release_assets(password)
    url = f"{BASE}/projects/{PROJECT}/products"
    evidence = {"project": PROJECT, "browser": channel, "products": len(products), "artifacts": len(assets), "screenshots": {}}
    with sync_playwright() as automation, automation.chromium.launch(channel=channel) as browser:
        context = browser.new_context(viewport={"width": 1440, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
        page = context.new_page()
        errors, asset_requests = [], []
        page.on("pageerror", lambda error: errors.append(type(error).__name__))
        page.on("request", lambda request: asset_requests.append(request.url) if "/api/v1/" in request.url and "/artifacts" in request.url else None)
        login(page, password, "1440x900", project_id=PROJECT)
        asset_requests.clear()
        page.goto(url)
        page.wait_for_load_state("networkidle")
        assert not asset_requests
        size = page.get_by_label("每页条数", exact=True)
        order = page.get_by_label("创建顺序", exact=True)
        size.select_option("5")
        order.select_option("newest")
        catalog = page.get_by_role("region", name="产品及最近版本", exact=True)
        expect(catalog.locator("tbody tr")).to_have_count(5)
        page.get_by_role("button", name="下一页", exact=True).click()
        earlier = products[::-1][5]
        row = catalog.locator("tbody tr").first
        product_copy = row.get_by_role("button", name=f"复制产品编号 {earlier['id']}", exact=True)
        product_copy.click()
        expect(page.get_by_role("status").filter(has_text="已复制产品编号")).to_be_visible()
        assert page.evaluate("navigator.clipboard.readText()") == str(earlier["id"])
        link = row.get_by_role("link", name="管理产品", exact=True)
        link.focus()
        page.keyboard.press("Enter")
        expect(page.get_by_role("heading", level=1, name=earlier["name"], exact=True)).to_be_visible()
        page.get_by_role("link", name="返回产品列表", exact=True).click()
        expect(link).to_be_focused()
        expect(page.get_by_role("navigation", name="产品分页")).to_contain_text("第 2 页")
        page.reload()
        expect(product_copy).to_be_visible()
        search_product = page.get_by_label("查找产品", exact=True)
        search_product.fill(f"#{earlier['id']}")
        search_product.press("Enter")
        expect(catalog.locator("tbody tr")).to_have_count(1)
        expect(product_copy).to_be_visible()
        evidence["screenshots"]["product"] = screenshot(page, "1440x900", "product-inventory")

        page.get_by_role("button", name="项目制品", exact=True).click()
        table = page.get_by_role("region", name="制品列表", exact=True)
        size.select_option("5")
        order.select_option("oldest")
        expect(table.locator("tbody tr")).to_have_count(5)
        page.get_by_role("button", name="下一页", exact=True).click()
        expect(table.locator("tbody tr").first.get_by_role("button", name=f"复制制品编号 {assets[5]['id']}", exact=True)).to_be_visible()
        field = page.get_by_label("查找制品", exact=True)
        field.fill(f"#{target['id']}")
        mode = page.get_by_label("筛选部署方式", exact=True)
        mode.select_option(target["deployment_mode"])
        expect(page).to_have_url(re.compile("artifact_mode="))
        expect(field).to_have_value(f"#{target['id']}")
        field.press("Enter")
        expect(table.locator("tbody tr")).to_have_count(1)
        article = table.locator("tbody tr").first
        copy = article.get_by_role("button", name=f"复制制品编号 {target['id']}", exact=True)
        copy.click()
        expect(page.get_by_role("status").filter(has_text="已复制制品编号")).to_be_visible()
        assert page.evaluate("navigator.clipboard.readText()") == str(target["id"])
        expect(article).to_contain_text(target["sha256"])
        assert not any(re.search(r"/artifacts/\d+$", request) for request in asset_requests)
        action = article.get_by_role("button", name="查看分析", exact=True)
        with page.expect_response(re.compile(rf"/artifacts/{target['id']}$")) as opened:
            action.click()
        assert opened.value.status == 200 and opened.value.json()["analysis"] == target["analysis"]
        detail = page.get_by_role("region", name=re.compile(rf"制品分析 · #{target['id']} "))
        expect(detail).to_be_focused()
        detail.get_by_role("button", name="关闭分析", exact=True).click()
        expect(action).to_be_focused()
        with page.expect_download() as saved:
            article.get_by_role("button", name="下载", exact=True).click()
        with saved.value.path().open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == target["sha256"]

        article.get_by_role("link", name=f"{target['product_name']} · {target['product_version']}", exact=True).click()
        page.get_by_role("navigation", name="产品版本资产").get_by_role("button", name="制品", exact=True).click()
        expect(copy).to_be_visible()
        expect(table.locator("tbody tr")).to_have_count(1)
        page.get_by_role("link", name="返回项目制品", exact=True).click()
        expect(copy).to_be_visible()
        page.reload()
        expect(copy).to_be_visible()
        expect(mode).to_have_value(target["deployment_mode"])
        for width, height in ((1280, 720), (1440, 900), (1920, 1080), (412, 892)):
            page.set_viewport_size({"width": width, "height": height})
            no_overflow(page)
            if width == 412:
                table.focus()
                page.keyboard.press("ArrowRight")
                page.wait_for_function("document.activeElement.scrollLeft > 0")
            label = f"{width}x{height}"
            evidence["screenshots"][label] = screenshot(page, label, "artifact-inventory")
        context.set_offline(True)
        page.get_by_role("button", name="刷新", exact=True).click()
        expect(page.get_by_role("alert").filter(has_text="制品列表加载失败")).to_be_visible()
        expect(table).to_have_count(0)
        context.set_offline(False)
        page.get_by_role("button", name="重试", exact=True).click()
        expect(copy).to_be_visible()
        cdp = context.new_cdp_session(page)
        try:
            cdp.send("Network.emulateNetworkConditions", {
                "offline": False, "latency": 900, "downloadThroughput": -1, "uploadThroughput": -1,
            })
            previous = re.compile(rf"/projects/{PROJECT}/artifacts\?.*sort=newest")
            with page.expect_request(previous):
                order.select_option("newest")
            with page.expect_event("requestfailed", predicate=lambda request: bool(previous.search(request.url))) as stopped:
                page.get_by_label("切换项目", exact=True).select_option(str(foreign))
            assert stopped.value.failure == "net::ERR_ABORTED"
            expect(page).to_have_url(re.compile(rf"/projects/{foreign}/products$"))
            page.get_by_role("button", name="项目制品", exact=True).click()
            expect(page.get_by_label("查找制品", exact=True)).to_have_value("")
            expect(copy).to_have_count(0)
            evidence["switch_project_aborts_old_query"] = True
        finally:
            cdp.detach()
        assert not errors, errors
    evidence.update(status="PASS", artifact=target["id"], downloaded_sha256=target["sha256"], list_has_no_full_analysis=True,
                    foreign_product_status=404, foreign_artifact_status=404, errors=errors)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / f"browser-asset-inventory-{channel}.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(f"PASS {len(products)} products and {len(assets)} artifacts in {channel}")


if __name__ == "__main__":
    main()
