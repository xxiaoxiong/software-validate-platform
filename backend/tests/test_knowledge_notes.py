"""P6-12 常见问题与修复方案：结构化标签、检索与关联校验。"""
from __future__ import annotations


def _create(client, auth, project_id, **overrides):
    payload = {
        "title": "Guest 内 systemd 服务未启动",
        "symptom": "systemctl is-active 返回 inactive",
        "cause": "unit 未 enable 或 EnvironmentFile 缺失",
        "remediation": "补全 EnvironmentFile 后 systemctl enable --now",
        "tags": ["systemd", "native"],
    }
    payload.update(overrides)
    return client.post(f"/api/v1/projects/{project_id}/knowledge-notes", json=payload, headers=auth)


def test_create_search_update_delete(client, auth, project_id):
    created = _create(client, auth, project_id)
    assert created.status_code == 201, created.text
    note = created.json()
    assert note["tags"] == ["systemd", "native"]
    assert note["report_id"] is None

    by_tag = client.get(f"/api/v1/projects/{project_id}/knowledge-notes", params={"tag": "systemd"}, headers=auth)
    assert by_tag.status_code == 200
    assert any(item["id"] == note["id"] for item in by_tag.json()["items"])

    by_text = client.get(
        f"/api/v1/projects/{project_id}/knowledge-notes", params={"q": "EnvironmentFile"}, headers=auth
    )
    assert by_text.json()["total"] == 1

    updated = client.patch(
        f"/api/v1/projects/{project_id}/knowledge-notes/{note['id']}",
        json={"remediation": "改用 /etc/vvp/app.env 并 enable --now", "tags": ["systemd", "env"]},
        headers=auth,
    )
    assert updated.status_code == 200
    assert updated.json()["tags"] == ["systemd", "env"]

    deleted = client.delete(f"/api/v1/projects/{project_id}/knowledge-notes/{note['id']}", headers=auth)
    assert deleted.status_code == 204
    assert client.get(f"/api/v1/projects/{project_id}/knowledge-notes/{note['id']}", headers=auth).status_code == 404


def test_note_rejects_cross_project_report_link(client, auth, project_id):
    resp = _create(client, auth, project_id, report_id=999999)
    assert resp.status_code == 404
    assert resp.json()["error_code"] == "NOT_FOUND"


def test_note_tag_validation(client, auth, project_id):
    too_long = _create(client, auth, project_id, tags=["x" * 41])
    assert too_long.status_code == 400
    too_many = _create(client, auth, project_id, tags=[f"t{i}" for i in range(21)])
    assert too_many.status_code == 400
    duplicated = _create(client, auth, project_id, tags=["dup", "DUP", "dup"])
    assert duplicated.status_code == 201
    assert duplicated.json()["tags"] == ["dup"]
