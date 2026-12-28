"""Database integration tests for the acceptance gate. Engine execution has its own E2E tests."""
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import AcceptanceRecord, Artifact, CheckItem, CheckRun, DeploymentRun, Sandbox, utcnow
from app.reports.render import build_content


def test_checklist_is_immutable_and_unsigned_or_diagnostic_runs_do_not_pass(client, auth, project_id):
    base = f"/api/v1/projects/{project_id}"
    product = client.post(f"{base}/products", headers=auth, json={"name": "Checklist gate sample"}).json()
    version = client.post(f"{base}/products/{product['id']}/versions", headers=auth, json={"version": "1.0"}).json()
    version_url = f"{base}/product-versions/{version['id']}"
    checklist_url = f"{version_url}/acceptance-checklists"
    items = [
        {"id": "http", "title": "HTTP", "procedure": "Open application", "expected": "HTTP 200"},
        {"id": "persist", "title": "Persistence", "procedure": "Reload the application", "expected": "Data persists",
         "evidence_required": True},
    ]
    first = client.post(checklist_url, headers=auth, json={"items": items})
    assert first.status_code == 201
    assert client.post(checklist_url, headers=auth, json={"items": items}).json()["id"] == first.json()["id"]
    second = client.post(checklist_url, headers=auth, json={"items": [items[0]]})
    assert second.status_code == 201 and second.json()["version"] == 2
    assert [row["version"] for row in client.get(checklist_url, headers=auth).json()] == [2, 1]
    recipe = client.post(
        f"{version_url}/recipes", headers=auth,
        json={"name": "Fixture", "mode": "native", "spec": {"steps": [{"name": "Runtime", "command": "python3 -V"}]}},
    ).json()
    with SessionLocal() as session:
        sandbox = Sandbox(project_id=project_id, name="checklist-fixture", state="RUNNING")
        artifact = Artifact(
            project_id=project_id, product_version_id=version["id"], name="checklist-evidence.dat",
            kind="binary", size_bytes=5, storage_path="fixtures/checklist-evidence.dat", sha256="a" * 64,
        )
        session.add_all([sandbox, artifact])
        session.flush()
        evidence_id = artifact.id
        def append_run(checklist_id, diagnostic=False):
            run = DeploymentRun(
                project_id=project_id, sandbox_id=sandbox.id, product_version_id=version["id"], artifact_id=artifact.id,
                recipe_id=recipe["id"], mode="native", state="SUCCEEDED", checklist_id=checklist_id,
                result={"diagnostic_mode": diagnostic},
            )
            session.add(run)
            session.flush()
            return run.id

        scoped = append_run(first.json()["id"])
        legacy = append_run(None)
        diagnostic = append_run(first.json()["id"], diagnostic=True)
        session.flush()
        session.add(CheckRun(
            project_id=project_id, deployment_run_id=scoped, kind="auto", generation=1, state="SUCCEEDED",
            summary={"passed": 1, "failed": 0, "skipped": 0, "unknown": 0, "total": 1},
            started_at=utcnow(), finished_at=utcnow(),
            items=[CheckItem(name="business", status="PASS", expected="ok", actual="ok")],
        ))
        session.commit()

    def submit(run, data):
        return client.post(f"{base}/deployment-runs/{run}/acceptance", headers=auth, json=data)

    assert submit(scoped, {"items": [{"item": "invented", "status": "PASS"}]}).status_code == 422
    assert submit(scoped, {"items": [{"item": "http", "status": "PASS", "reviewer": "forged"}]}).status_code == 422
    assert submit(scoped, {"items": [{"item": "http", "status": "PASS"}]}).status_code == 201
    assert submit(scoped, {"sign": True}).status_code == 422
    assert submit(scoped, {"items": [{"item": "persist", "status": "PASS"}], "sign": True}).status_code == 422
    assert submit(scoped, {"items": [{"item": "http", "status": "PASS", "note": "repeat"}]}).status_code == 201
    assert submit(scoped, {"items": [{"item": "persist", "status": "PASS", "evidence_artifact_id": evidence_id}],
                           "sign": True}).status_code == 201
    assert submit(scoped, {"items": [{"item": "http", "status": "FAIL"}]}).status_code == 409
    assert submit(legacy, {"items": [{"item": "http", "status": "PASS"}]}).status_code == 201
    assert submit(legacy, {"sign": True}).status_code == 409
    assert submit(diagnostic, {"sign": True}).status_code == 409
    with SessionLocal() as session:
        assert session.scalar(select(func.count(AcceptanceRecord.id)).where(AcceptanceRecord.deployment_run_id == scoped)) == 3
        assert build_content(session, session.get(DeploymentRun, legacy))["verdict"] == "INCOMPLETE"
        assert build_content(session, session.get(DeploymentRun, diagnostic))["verdict"] == "INCOMPLETE"
        assert build_content(session, session.get(DeploymentRun, scoped))["verdict"] == "INCOMPLETE"
