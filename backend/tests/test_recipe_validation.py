"""Validate that invalid recipe steps fail through the regular project API."""
import pytest


@pytest.mark.parametrize("timeout", ["60", 0, -1, True, 7201])
def test_rejects_invalid_recipe_timeout(client, auth, project_id, timeout):
    root = f"/api/v1/projects/{project_id}"
    product = client.post(f"{root}/products", headers=auth, json={"name": f"Recipe timeout {timeout!r}"})
    assert product.status_code == 201
    version = client.post(f"{root}/products/{product.json()['id']}/versions", headers=auth, json={"version": "1.0"})
    assert version.status_code == 201
    response = client.post(f"{root}/product-versions/{version.json()['id']}/recipes", headers=auth, json={
        "name": "Timeout validation", "mode": "native",
        "spec": {"steps": [{"name": "Check runtime", "command": "python3 -V", "timeout_seconds": timeout}]},
    })
    assert response.status_code == 422
    assert response.json()["error_code"] == "INVALID_RECIPE"
