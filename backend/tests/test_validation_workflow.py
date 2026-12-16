"""Database regression for task idempotency, asset bindings, and stale revisions."""
from app.db import SessionLocal
from app.models import Artifact, Customer, EnvironmentProfile, EnvironmentSnapshot, utcnow


def test_validation_revisions_bind_project_assets_and_reject_stale_requests(client, auth, project_id):
    root = f"/api/v1/projects/{project_id}"
    product = client.post(f"{root}/products", headers=auth, json={"name": "Version 2 workflow test"}).json()
    version_id = client.post(f"{root}/products/{product['id']}/versions", headers=auth, json={"version": "1"}).json()["id"]
    version_url = f"{root}/product-versions/{version_id}"
    recipe_id = client.post(f"{version_url}/recipes", headers=auth, json={
        "name": "Test recipe", "mode": "native", "spec": {"steps": [{"name": "Check", "command": "uname -m"}]},
    }).json()["id"]
    contract = client.post(f"{version_url}/contracts", headers=auth, json={"rules": [
        {"id": "arch", "fact_key": "cpu.arch", "operator": "eq", "expected": "x86_64", "severity": "blocker"},
    ]}).json()
    contract_id = contract["id"]
    assert client.post(f"{root}/contracts/{contract_id}/publish", headers=auth, json={}).status_code == 200
    with SessionLocal() as session:
        customer = Customer(project_id=project_id, name="workflow-fixture")
        session.add(customer)
        session.flush()
        profile = EnvironmentProfile(project_id=project_id, customer_id=customer.id, host_alias="workflow-fixture")
        session.add(profile)
        session.flush()
        snapshot = EnvironmentSnapshot(project_id=project_id, profile_id=profile.id, report_id="workflow-test", collected_at=utcnow())
        artifact = Artifact(
            project_id=project_id, product_version_id=version_id, name="workflow-test",
            kind="script", size_bytes=3, sha256="b" * 64, storage_path="workflow-test",
        )
        session.add_all([snapshot, artifact])
        session.flush()
        snapshot_id, artifact_id = snapshot.id, artifact.id
        session.commit()
    task_url = f"{root}/validation-tasks"
    request = {"title": "Test durable workflow", "request_key": "create-workflow-1"}
    task = client.post(task_url, headers=auth, json=request)
    assert task.status_code == 201
    task_id = task.json()["id"]
    assert client.post(task_url, headers=auth, json=request).json()["id"] == task_id
    address = f"{task_url}/{task_id}"
    binding = {
        "revision": 0, "request_key": "freeze-workflow-1", "snapshot_id": snapshot_id, "artifact_id": artifact_id,
        "product_version_id": version_id, "contract_version_id": contract_id, "recipe_id": recipe_id,
    }
    first = client.post(f"{address}/attempts", headers=auth, json=binding)
    assert first.status_code == 201, first.text
    first_id = first.json()["id"]
    assert client.post(f"{address}/attempts", headers=auth, json=binding).json()["id"] == first_id
    assert client.post(f"{address}/attempts", headers=auth, json={**binding, "request_key": "different"}).status_code == 409
    second = client.post(f"{address}/attempts", headers=auth, json={
        **binding, "request_key": "freeze-workflow-2", "revision": 1,
    })
    assert second.status_code == 201
    response = client.get(address, headers=auth).json()
    assert len(response["attempts"]) == 2 and response["current_attempt"]["id"] == second.json()["id"]
    precheck = {
        "snapshot_id": snapshot_id, "artifact_id": artifact_id, "product_version_id": version_id,
        "contract_version_id": contract_id, "validation_attempt_id": first_id,
    }
    stale = client.post(f"{root}/compatibility-runs", headers=auth, json=precheck)
    assert stale.status_code == 409 and stale.json()["error_code"] == "STALE_ATTEMPT"
    mismatch = client.post(f"{root}/compatibility-runs", headers=auth, json={
        **precheck, "snapshot_id": snapshot_id + 1, "validation_attempt_id": second.json()["id"],
    })
    assert mismatch.status_code == 409 and mismatch.json()["error_code"] == "ATTEMPT_BINDING_MISMATCH"
