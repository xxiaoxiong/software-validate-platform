"""Exercise durable recipe drafts and execute a verified published revision in KVM."""
import json

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, ROOT, login, no_overflow, screenshot
from guest_profile import wait_job
from managed_deployment import LAUNCH, STAGE, artifact, create_assets, post


def open_recipes(page, url):
    page.goto(url)
    page.get_by_role("navigation", name="产品版本资产").get_by_role("button", name="部署配方", exact=True).click()


def recipe_card(page, recipe):
    return page.locator('h4').filter(has_text=f"配方 #{recipe['id']} · {recipe['name']}").locator("..")


def save_recipe(page, editor, button, method, expected):
    with page.expect_response(lambda reply: reply.request.method == method and "/recipes" in reply.url) as saved:
        editor.get_by_role("button", name=button, exact=True).click()
    assert saved.value.status == expected, saved.value.json()
    return saved.value.json()


def edit_draft(page, recipe):
    recipe_card(page, recipe).get_by_role("button", name="编辑草稿", exact=True).click()
    return page.get_by_role("dialog", name="编辑配方草稿", exact=True)


def run_browser(page, second, client, scope, version, guest_id, deployed, evidence):
    product = client.get(scope + "products").raise_for_status().json()[0]["id"]
    product_url = f"{BASE}/{scope}products/{product}"
    recipes_url = f"{scope}product-versions/{version}/recipes"
    open_recipes(page, product_url)
    page.get_by_role("button", name="新建配方", exact=True).click()
    editor = page.get_by_role("dialog", name="新建部署配方", exact=True)
    editor.get_by_label("配方名称", exact=True).fill("实际 Guest 配方草稿")
    editor.get_by_role("group", name="步骤 1", exact=True).get_by_label("步骤名称").fill("启动真实 HTTP 应用")
    draft = save_recipe(page, editor, "保存草稿", "POST", 201)
    assert draft["state"] == "draft" and draft["version"] == 1
    draft_url = f"{scope}recipes/{draft['id']}"
    assert client.get(recipes_url).raise_for_status().json() == []
    assert client.get(recipes_url, params={"include_drafts": True}).raise_for_status().json() == [draft]
    blocked = client.post(scope + "deployment-runs", json={**deployed, "sandbox_id": guest_id, "recipe_id": draft["id"]})
    assert blocked.status_code == 409 and blocked.json()["error_code"] == "RECIPE_NOT_PUBLISHED"
    invalid = client.put(draft_url, json={"name": draft["name"], "mode": draft["mode"], "spec": draft["spec"],
                                        "expected_updated_at": draft["updated_at"]})
    assert invalid.status_code == 422 and invalid.json()["error_code"] == "INVALID_RECIPE"
    assert client.get(draft_url).raise_for_status().json() == draft
    evidence.update(draft=draft["id"], blocked_deployment_http=409, incomplete_publish_http=422)

    open_recipes(page, product_url)
    expect(recipe_card(page, draft).get_by_text("草稿", exact=True)).to_be_visible()
    open_recipes(second, product_url)
    old_editor = edit_draft(second, draft)
    editor = edit_draft(page, draft)
    editor.get_by_label("Guest 命令", exact=True).fill(LAUNCH)
    editor.get_by_role("button", name="添加检查", exact=True).click()
    check = editor.get_by_role("group", name="检查 1", exact=True)
    check.get_by_label("检查名称").fill("实际 HTTP")
    check.get_by_label("Guest 可访问 URL").fill("http://127.0.0.1:18080/")
    evidence["draft_editor"] = screenshot(page, "1440x900", "recipe-draft-editor")
    modified = save_recipe(page, editor, "保存草稿", "PUT", 200)
    assert modified["state"] == "draft" and modified["id"] == draft["id"] and modified["updated_at"] != draft["updated_at"]
    old_editor.get_by_label("配方名称", exact=True).fill("来自旧编辑器的改动")
    rejected = save_recipe(second, old_editor, "保存草稿", "PUT", 409)
    assert rejected["error_code"] == "RECIPE_DRAFT_CHANGED"
    expect(old_editor.get_by_role("alert").filter(has_text="草稿已有更新")).to_be_visible()
    assert client.get(draft_url).raise_for_status().json() == modified
    evidence["stale_http"] = 409
    evidence["conflict"] = screenshot(second, "1440x900", "recipe-draft-stale")
    second.close()

    editor = edit_draft(page, modified)
    first = save_recipe(page, editor, "发布配方", "PUT", 200)
    assert first["id"] == draft["id"] and first["state"] == "published"
    assert client.get(recipes_url).raise_for_status().json() == [first]
    evidence["first_published"] = first["id"]

    recipe_card(page, first).get_by_role("button", name="复制配方", exact=True).click()
    editor = page.get_by_role("dialog", name="新建部署配方", exact=True)
    duplicated = save_recipe(page, editor, "保存草稿", "POST", 201)
    assert duplicated["state"] == "draft" and duplicated["id"] != first["id"] and duplicated["spec"] == first["spec"]
    recipe_card(page, first).get_by_role("button", name="编辑为新版本", exact=True).click()
    editor = page.get_by_role("dialog", name="发布配方新版本", exact=True)
    editor.get_by_label("配方名称", exact=True).fill("实际 Guest 配方修订")
    revision = save_recipe(page, editor, "保存草稿", "PUT", 200)
    assert revision["state"] == "draft" and revision["id"] != first["id"] and revision["version"] == 2
    saved = save_recipe(page, edit_draft(page, revision), "发布配方", "PUT", 200)
    assert saved["state"] == "published" and saved["id"] == revision["id"]
    assert client.get(draft_url).raise_for_status().json() == first
    assert [recipe["id"] for recipe in client.get(recipes_url).raise_for_status().json()] == [first["id"], saved["id"]]
    evidence.update(copied_draft=duplicated["id"], published_revision=saved["id"], prior_revision_unchanged=True)
    no_overflow(page)
    evidence["history"] = screenshot(page, "1440x900", "recipe-draft-version-history")
    return first


def verify_check_definitions(client, scope, version, spec):
    invalid = {
        "http": {"url": "relative-route"},
        "port": {"port": 65536},
        "external": {"host": "invalid host", "port": 443},
        "disk": {"min_free_mb": 0},
        "container": {"container": "name with spaces"},
        "systemd": {"service": ""},
        "file": {"path": "relative/path"},
        "process": {"pattern": ""},
        "log": {"contains": ["invalid-type"]},
    }
    url = f"{scope}product-versions/{version}/recipes"
    statuses = {}
    for kind, fields in invalid.items():
        check = {"name": kind, "type": kind, **fields}
        reply = client.post(url, json={"name": "Debug " + kind, "mode": "native", "spec": {**spec, "checks": [check]}})
        assert reply.status_code == 422 and reply.json()["error_code"] == "INVALID_RECIPE"
        statuses[kind] = reply.status_code
    return statuses


def main():
    assert BASE == "http://127.0.0.1:18188"
    settings = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=120, trust_env=False) as client:
            auth = post(client, "auth/login", username="admin", password=settings["admin"])
            client.headers["Authorization"] = "Bearer " + auth["access_token"]
            scope, template, snapshot, version, contract, probe = create_assets(client, settings)
            evidence.update(project=scope, probe=probe)
            guest_id = None
            try:
                delivery = artifact(client, scope, version, "script", "native", ROOT / "fixtures/smoke/app.py")
                compatibility = post(client, scope + "compatibility-runs", snapshot_id=snapshot, product_version_id=version,
                                     contract_version_id=contract, artifact_id=delivery)
                plan = post(client, scope + "reproduction-plans", run_id=compatibility["id"])
                post(client, f"{scope}reproduction-plans/{plan['id']}/confirm", note="配方草稿实机复验")
                deploy_input = {"artifact_id": delivery, "plan_id": plan["id"], "contract_version_id": contract}
                created = post(client, scope + "sandboxes", name="recipe-drafts", template_id=template, plan_id=plan["id"], ttl_hours=1)
                guest_id = created["sandbox"]["id"]
                evidence["guest"] = guest_id
                assert wait_job(client, created["job_id"], timeout=240)["status"] == "SUCCEEDED"
                with sync_playwright() as automation:
                    browser = automation.chromium.launch(channel="chrome")
                    context = browser.new_context(viewport={"width": 1440, "height": 900})
                    page = context.new_page()
                    login(page, settings["admin"], "1440x900", project_id=int(scope.split("/")[1]))
                    first = run_browser(page, context.new_page(), client, scope, version, guest_id, deploy_input, evidence)
                    browser.close()
                launched = post(client, scope + "deployment-runs", sandbox_id=guest_id, recipe_id=first["id"], **deploy_input)
                assert wait_job(client, launched["job_id"], timeout=240)["status"] == "SUCCEEDED"
                run_id = launched["deployment_run"]["id"]
                actual = client.get(f"{scope}deployment-runs/{run_id}").raise_for_status().json()
                assert actual["state"] == "SUCCEEDED" and actual["recipe_id"] == first["id"]
                assert actual["check_runs"][0]["items"][0]["status"] == "PASS"
                audit = client.get(scope + "audit-logs").raise_for_status().json()["items"]
                sources = {int(row["object_id"]): row["detail"]["source_recipe_id"] for row in audit
                           if row["action"] == "recipe.draft_create" and "source_recipe_id" in row["detail"]}
                assert sources[evidence["copied_draft"]] == sources[evidence["published_revision"]] == first["id"]
                evidence.update(verified_run=run_id, audit_sources=sources)
                evidence["schema_rejections"] = verify_check_definitions(client, scope, version, first["spec"])
            finally:
                if guest_id:
                    removed = client.delete(f"{scope}sandboxes/{guest_id}").raise_for_status().json()
                    evidence["cleanup"] = wait_job(client, removed["job_id"], timeout=210)["status"]
                    assert evidence["cleanup"] == "SUCCEEDED"
                client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
        evidence["status"] = "PASS"
        print(f"{evidence['status']} Guest {evidence['guest']}, cleanup {evidence['cleanup']}")
    finally:
        (EVIDENCE / "browser-recipe-drafts.json").write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
