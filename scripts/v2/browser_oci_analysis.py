"""Verify real multi-platform OCI analysis and precheck in the isolated workbench."""
import hashlib
import io
import json
import re
import tarfile
import uuid

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_assets import ARM_REPORT, ENV_REPORT
from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from guest_profile import ROOT
from managed_deployment import STAGE, post

ARCHIVE = ROOT / "artifacts/v2/multiarch-oci/vvp-collector-multiarch.oci.tar"
INVALID = ARCHIVE.with_name("invalid-config-digest.oci.tar")


def create_invalid_copy():
    """Change one byte of a real config while keeping the index and all other blobs intact."""
    def path(digest):
        return "blobs/sha256/" + digest.split(":", 1)[1]

    with tarfile.open(ARCHIVE) as archive:
        def read(name):
            return json.load(archive.extractfile(name))

        root_index = read("index.json")
        image_index = read(path(root_index["manifests"][0]["digest"]))
        amd64 = next(entry for entry in image_index["manifests"] if entry["platform"]["architecture"] == "amd64")
        target = path(read(path(amd64["digest"]))["config"]["digest"])
        with tarfile.open(INVALID, "w") as output:
            for member in archive:
                if member.name == target:
                    data = archive.extractfile(member).read()
                    output.addfile(member, io.BytesIO(b" " + data[1:]))
                else:
                    output.addfile(member, archive.extractfile(member) if member.isfile() else None)


def upload(page, version, path):
    form = page.locator(".card").filter(has=page.get_by_role("heading", name="上传制品", exact=True))
    form.get_by_label("选择制品文件").set_input_files(path)
    form.locator("select").nth(0).select_option("oci-image")
    form.locator("select").nth(1).select_option("docker")
    form.locator("select").nth(2).select_option(str(version))
    with page.expect_response(re.compile(r"/upload-sessions/.+/complete$"), timeout=90_000) as result:
        form.get_by_role("button", name="上传", exact=True).click()
    assert result.value.status == 201, result.value.json()
    data = result.value.json()
    with path.open("rb") as source:
        assert data["sha256"] == hashlib.file_digest(source, "sha256").hexdigest()
    name = page.get_by_role("rowheader", name=path.name, exact=True).or_(page.get_by_role("cell", name=path.name, exact=True))
    expect(page.get_by_role("row").filter(has=name)).to_be_visible()
    return data


def open_analysis(page, artifact):
    name = page.get_by_role("rowheader", name=artifact["name"], exact=True).or_(page.get_by_role("cell", name=artifact["name"], exact=True))
    row = page.get_by_role("row").filter(has=name)
    row.get_by_role("button", name="查看分析", exact=True).click()
    section = page.get_by_role("region", name=re.compile(rf"制品分析 · #{artifact['id']}\b"))
    expect(section).to_be_visible()
    return section


def precheck(client, scope, snapshot, version, contract, artifact):
    run = post(client, scope + "compatibility-runs", snapshot_id=snapshot, product_version_id=version,
               contract_version_id=contract, artifact_id=artifact)
    outcome = next(item for item in run["items"] if item["rule_id"] == "BUILTIN-ARCH")
    return {"id": run["id"], "result": outcome["result"], "actual": outcome["actual"], "expected": outcome["expected"]}


def verify(client, password, evidence):
    project = post(client, "projects", name="多架构制品实测", key="oci-evidence-" + uuid.uuid4().hex[:9])
    scope = f"projects/{project['id']}/"
    evidence["project"] = project["id"]
    try:
        product = post(client, scope + "products", name="实际多架构采集器")
        version = post(client, f"{scope}products/{product['id']}/versions", version="1.1.0")["id"]
        contract = post(client, f"{scope}product-versions/{version}/contracts", rules=[{
            "id": "measured-architecture", "fact_key": "cpu.arch", "operator": "exists", "severity": "blocker",
        }])["id"]
        post(client, f"{scope}contracts/{contract}/publish")
        measured = []
        for source in (ENV_REPORT, ARM_REPORT):
            with source.open("rb") as report:
                snapshot = client.post(scope + "environment-reports/import", files={"file": (source.name, report, "application/json")},
                                       data={"host_alias": f"actual-oci-platform-{len(measured)}"}).raise_for_status().json()
            measured.append(snapshot["id"])
        evidence["actual_snapshots"] = measured

        with sync_playwright() as automation:
            browser = automation.chromium.launch(channel="chrome")
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            login(page, password, "1440x900", project_id=project["id"])
            page.goto(f"{BASE}/{scope}products/{product['id']}")
            page.get_by_role("navigation", name="产品版本资产").get_by_role("button", name="制品", exact=True).click()
            good = upload(page, version, ARCHIVE)
            assert good["state"] == "READY" and good["arch"] == ""
            assert good["analysis"]["architectures"] == ["aarch64", "x86_64"]
            info = open_analysis(page, good)
            expect(info).to_contain_text("OCI 镜像布局")
            expect(info).to_contain_text("aarch64、x86_64")
            table = info.get_by_role("region", name="镜像平台与层").get_by_role("table")
            expect(table.get_by_role("rowheader", name="aarch64", exact=True)).to_be_visible()
            expect(table.get_by_role("rowheader", name="x86_64", exact=True)).to_be_visible()
            no_overflow(page)
            evidence["summary"] = screenshot(page, "1440x900", "oci-two-platforms")
            info.get_by_text("详细证据", exact=True).click()
            expect(info.get_by_label("静态分析明细")).to_contain_text(good["analysis"]["details"]["images"][0]["config"])
            info.get_by_role("button", name="关闭分析", exact=True).click()

            invalid = upload(page, version, INVALID)
            assert invalid["state"] == "ANALYZED_WITH_WARNINGS" and invalid["arch"] == ""
            assert invalid["analysis"]["status"] == "UNVERIFIED"
            assert any("摘要不符" in error for error in invalid["analysis"]["errors"])
            risks = open_analysis(page, invalid)
            expect(risks).to_contain_text("待确认")
            expect(risks).to_contain_text("OCI 描述符对象摘要不符")
            evidence["invalid_digest"] = screenshot(page, "1440x900", "oci-invalid-config")
            browser.close()

        x86, arm = [precheck(client, scope, sid, version, contract, good["id"]) for sid in measured]
        assert [x86["result"], arm["result"]] == ["PASS", "PASS"]
        assert x86["actual"]["target"] == "x86_64" and arm["actual"]["target"] == "aarch64"
        blocked = precheck(client, scope, measured[0], version, contract, invalid["id"])
        assert blocked["result"] == "UNVERIFIED"
        evidence.update(artifact=good["id"], platforms=good["analysis"]["details"]["images"], archive_sha256=good["sha256"],
                        damaged_artifact=invalid["id"], actual_x86_check=x86, actual_arm_check=arm, damaged_check=blocked)
    finally:
        archived = client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status().json()
        evidence["archived"] = archived["archived"]


def main():
    assert BASE == "http://127.0.0.1:18188"
    evidence = {"status": "INCOMPLETE"}
    try:
        create_invalid_copy()
        credentials = json.loads(STAGE.read_text(encoding="utf8"))
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=45, trust_env=False) as client:
            session = post(client, "auth/login", username="admin", password=credentials["admin"])
            client.headers["Authorization"] = "Bearer " + session["access_token"]
            verify(client, credentials["admin"], evidence)
            evidence["status"] = "PASS"
    finally:
        (EVIDENCE / "browser-oci-analysis.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
