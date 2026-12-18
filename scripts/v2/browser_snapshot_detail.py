"""Check the workbench snapshot summary, fact domains and authorized raw bytes."""
import hashlib
import json
import os
import re

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, no_overflow, screenshot
from managed_deployment import post


def main():
    source = json.loads((EVIDENCE / "browser-collector-release.json").read_text(encoding="utf8"))
    sid = source["snapshot"]
    path = f"projects/{PROJECT}/environment-snapshots/{sid}"
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    result = {"snapshot": sid, "screenshots": []}
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=35, trust_env=False) as client:
        assert client.get(path + "/raw").status_code == 401
        credential = post(client, "auth/login", username="admin", password=secret)
        client.headers["Authorization"] = "Bearer " + credential["access_token"]
        archived = client.get(path).raise_for_status().json()
        assert archived["id"] == sid
        raw_path = f"/api/v1/{path}/raw"
        with sync_playwright() as automation:
            for channel, size in (("chrome", (1280, 720)), ("msedge", (1440, 900))):
                browser = automation.chromium.launch(channel=channel)
                viewport = {"width": size[0], "height": size[1]}
                page = browser.new_page(viewport=viewport, accept_downloads=True)
                viewport_name = f"{size[0]}x{size[1]}"
                page_errors = []
                page.on("pageerror", lambda error: page_errors.append(type(error).__name__))
                login(page, secret, viewport_name)
                page.goto(f"{BASE}/{path.replace('environment-snapshots', 'environments')}")
                expect(page.get_by_role("heading", name=f"环境快照 #{sid}", exact=True)).to_be_visible()
                summary = page.get_by_role("region", name="关键环境信息")
                expect(summary).to_contain_text("x86_64")
                expect(summary).to_contain_text("根文件系统")
                expect(summary).to_contain_text("网络探测")
                sections = page.get_by_role("navigation", name="事实领域")
                for label in ("CPU 与内存", "操作系统", "运行库", "容器运行时", "存储", "网络", "安全", "系统参数", "外部依赖"):
                    expect(sections.get_by_role("button", name=re.compile(rf"^{label} \d+$"))).to_be_visible()
                expect(sections.get_by_role("button", name=re.compile("CPU 与内存"))).to_have_attribute("aria-pressed", "true")
                table = page.get_by_role("region", name="环境事实")
                arch = table.get_by_role("row").filter(has=page.get_by_role("rowheader", name="cpu.arch", exact=True))
                arch.get_by_text("来源与时间", exact=True).click()
                expect(arch).to_contain_text("采集时间")
                arch_source = next(fact["source"] for fact in archived["facts"] if fact["fact_key"] == "cpu.arch")
                assert arch_source
                expect(arch).to_contain_text(arch_source)
                flags = table.get_by_role("row").filter(has=page.get_by_role("rowheader", name="cpu.flags", exact=True))
                flags.get_by_text(re.compile(r"^查看 \d+ 项$")).click()
                expect(flags.locator("pre")).to_contain_text('"sse2"')
                flags.get_by_text(re.compile(r"^查看 \d+ 项$")).click()
                no_overflow(page)
                result["screenshots"].append(screenshot(page, viewport_name, f"snapshot-fact-source-{channel}"))
                page.evaluate("window.scrollTo(0, 0)")
                result["screenshots"].append(screenshot(page, viewport_name, f"snapshot-summary-{channel}"))
                sections.get_by_role("button", name=re.compile("容器运行时")).click()
                page.get_by_label("搜索事实").fill("container.docker.version")
                expect(table.get_by_role("row").filter(has_text="container.docker.version")).to_contain_text("未检测到")
                sections.get_by_role("button", name=re.compile(r"^网络")).click()
                page.get_by_label("搜索事实").fill("network.proxy")
                expect(table.get_by_role("row").filter(has_text="network.proxy")).to_contain_text("已隐藏敏感值")
                page.get_by_label("搜索事实").fill("absent-fact-for-ui-empty-state")
                expect(page.get_by_text("没有匹配的事实", exact=True)).to_be_visible()
                no_overflow(page)
                page.get_by_role("button", name="查看原始报告", exact=True).click()
                expect(page.get_by_label("原始报告预览")).to_contain_text(archived["report_id"])
                page.get_by_role("button", name="关闭原始报告", exact=True).click()
                with page.expect_request(lambda request: request.url.endswith(raw_path)) as scoped:
                    with page.expect_download() as event:
                        page.get_by_role("button", name="下载报告 JSON", exact=True).click()
                assert scoped.value.all_headers().get("x-vvp-read-ticket")
                archived_bytes = event.value.path().read_bytes()
                assert hashlib.sha256(archived_bytes).hexdigest() == archived["raw_sha256"]
                assert event.value.suggested_filename == f"environment-snapshot-{sid}.json"
                assert not page_errors
                result[channel] = {"version": browser.version, "raw_sha256": archived["raw_sha256"],
                                   "domains": 9, "sensitive_value_hidden": True, "download_header_ticket": True}
                browser.close()
        other = json.loads((EVIDENCE / "offline-deb-provisioning.json").read_text(encoding="utf8"))["project"]
        crossed = client.post(f"projects/{other}/read-tickets", json={"purpose": "snapshot.raw", "object_id": sid})
        assert crossed.status_code == 404
        logs = client.get(f"projects/{PROJECT}/audit-logs", params={"action": "environment.raw_read"}).raise_for_status().json()
        matching = [row["id"] for row in logs["items"] if row["object_id"] == str(sid) and row["username"] == "admin"]
        assert len(matching) >= 4
        result.update(raw_without_auth=401, wrong_project_ticket=404, audit_records=matching[:4])
    (EVIDENCE / "browser-snapshot-detail.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
