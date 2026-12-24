"""Verify ordinary operations against real accounts and two isolated projects."""
import hashlib
import json
import secrets
import time

import httpx

from guest_profile import wait_job
from managed_deployment import API, EVIDENCE, ROOT, STAGE, artifact, create_assets, post


def verify_role(client, role, scope, foreign, guest, protected_artifact, start_job, report_sample):
    checks = {}

    def check(name, response, expected):
        checks[name] = response.status_code
        assert response.status_code in expected, (role, name, response.status_code)
        return response

    sandbox = f"{scope}sandboxes/{guest}"
    note = f"/home/vvp/role-{role}.txt"
    check("read_guest_file_list", client.get(sandbox + "/files", params={"path": "/home/vvp"}), {200})
    check("read_visible_job", client.get(f"jobs/{start_job}"), {200})
    check("read_other_project_artifact", client.get(f"{foreign}artifacts/{protected_artifact}"), {200} if role == "admin" else {404})
    check("wrong_project_object", client.get(f"{scope}artifacts/{protected_artifact}"), {404})
    check("wrong_project_read_ticket", client.post(scope + "read-tickets", json={
        "purpose": "artifact.download", "object_id": protected_artifact,
    }), {404})
    with report_sample.open("rb") as source:
        check("import_report", client.post(scope + "environment-reports/import", files={
            "file": (report_sample.name, source, "application/json"),
        }, data={"host_alias": f"policy-{role}"}), {403} if role == "viewer" else {200, 201})
    engineering = role in {"engineer", "admin"}
    check("create_product", client.post(scope + "products", json={"name": f"policy-product-{role}"}), {201} if engineering else {403})
    check("write_guest_file", client.put(sandbox + "/files/content", json={"path": note, "content": role}), {200} if engineering else {403})
    terminal = check("terminal_ticket", client.post(sandbox + "/terminal-sessions"), {201} if engineering else {403})
    if engineering:
        ticket = post(client, scope + "read-tickets", purpose="guest.download", object_id=guest, path=note)
        body = check("guest_ticketed_download", client.get(sandbox + "/files/download", params={"path": note},
                    headers={"X-VVP-Read-Ticket": ticket["ticket"]}), {200})
        assert hashlib.sha256(body.content).hexdigest() == hashlib.sha256(role.encode()).hexdigest()
        terminal_id = terminal.json()["id"]
        check("close_terminal", client.post(f"{scope}terminal-sessions/{terminal_id}/close"), {200})
    return checks


def main():
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    with httpx.Client(base_url=API, timeout=45, trust_env=False) as admin:
        principal = post(admin, "auth/login", username="admin", password=credentials["admin"])
        admin.headers["Authorization"] = "Bearer " + principal["access_token"]
        scope, template, _, _, _, _ = create_assets(admin, credentials)
        suffix = str(time.time_ns() // 1_000_000)
        foreign_project = post(admin, "projects", key=f"policy-foreign-{suffix}", name="隔离权限边界实测")
        foreign = f"projects/{foreign_project['id']}/"
        protected = artifact(admin, foreign, None, "script", "native", ROOT / "testdata/smoke/app.py")
        creation = post(admin, scope + "sandboxes", name=f"policy-{suffix}", template_id=template, ttl_hours=1)
        guest = creation["sandbox"]["id"]
        job = creation["job_id"]
        results = {"project": int(scope.split("/")[1]), "foreign": foreign_project["id"], "sandbox": guest, "roles": {}}
        users = []
        try:
            assert wait_job(admin, job)["status"] == "SUCCEEDED"
            report = ROOT / "artifacts/test-evidence/p0-collector/repeat-1.json"
            for role in ("viewer", "delivery", "engineer", "admin"):
                if role == "admin":
                    results["roles"][role] = verify_role(admin, role, scope, foreign, guest, protected, job, report)
                    continue
                username, password = f"policy-{role}-{suffix}", secrets.token_urlsafe(20)
                created = post(admin, "users", username=username, password=password, role=role)
                users.append(created["id"])
                post(admin, scope + "members", user_id=created["id"], role="engineer")
                with httpx.Client(base_url=API, timeout=45, trust_env=False) as member:
                    auth = post(member, "auth/login", username=username, password=password)
                    member.headers["Authorization"] = "Bearer " + auth["access_token"]
                    results["roles"][role] = verify_role(member, role, scope, foreign, guest, protected, job, report)
                    assert admin.delete(f"{scope}members/{created['id']}").status_code == 204
                    revoked = member.get(f"{scope}sandboxes/{guest}/files", params={"path": "/home/vvp"})
                    assert revoked.status_code == 404
                    results["roles"][role]["access_after_membership_removed"] = 404
        finally:
            for user_id in users:
                admin.patch(f"users/{user_id}", json={"is_active": False}).raise_for_status()
            removal = admin.delete(f"{scope}sandboxes/{guest}").raise_for_status().json()["job_id"]
            assert wait_job(admin, removal)["status"] == "SUCCEEDED"
            assert admin.get(f"{scope}sandboxes/{guest}").raise_for_status().json()["cleanup_status"] == "DONE"
            results["cleanup_job"] = removal
            results["temporary_accounts_disabled"] = users
    (EVIDENCE / "project-policy-matrix.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf8")
    print("Four real roles, scoped object reads, terminal tickets and membership revocation verified")


if __name__ == "__main__":
    main()
