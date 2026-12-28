from __future__ import annotations

import uuid

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Product, ProductVersion
from app.product.catalog import find_or_resolve_product_version, normalize_product_name, suggest_from_filenames


def test_suggest_from_filenames_extracts_name_and_version():
    suggestion = suggest_from_filenames(["AcmeAgent-2.3.1-linux-amd64.tar.gz"])
    assert suggestion["version"] == "2.3.1"
    assert suggestion["product_name"] == "AcmeAgent"
    assert suggestion["source"] == "filename" and 0.6 <= suggestion["confidence"] <= 0.85

    rpm = suggest_from_filenames(["README.md", "DataNode_v4.2.0-1.x86_64.rpm"])
    assert rpm["version"].startswith("4.2.0") and "DataNode" in rpm["product_name"]
    default = suggest_from_filenames([])
    assert default["product_name"] and default["version"]
    assert normalize_product_name("  My   Product\nName ") == "My Product Name"


def test_suggest_and_resolve_api_reuses_without_duplicates(client, auth, project_id):
    suffix = uuid.uuid4().hex[:8]
    filename = f"AcmeDemo{suffix}-2.3.1-linux-amd64.tar.gz"
    base = f"/api/v1/projects/{project_id}/products"

    s1 = client.post(f"{base}/suggest", json={"filenames": [filename]}, headers=auth)
    assert s1.status_code == 200, s1.text
    sug = s1.json()
    assert sug["version"] == "2.3.1" and "AcmeDemo" in sug["product_name"]
    assert sug["existing_product_id"] is None and sug["existing_version_id"] is None

    r1 = client.post(
        f"{base}/resolve",
        json={"product_name": sug["product_name"], "version_name": sug["version"], "filenames": [filename]},
        headers=auth,
    )
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["created_product"] is True and b1["created_version"] is True and b1["reused"] is False
    assert b1["product"]["id"] == b1["product_id"] and b1["version"]["id"] == b1["product_version_id"]
    assert b1["version"]["version"] == "2.3.1" and b1["suggestion"]["version"] == "2.3.1"

    r2 = client.post(
        f"{base}/resolve",
        json={"product_name": f"  {sug['product_name'].upper()}  ", "version_name": "2.3.1"},
        headers=auth,
    )
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2["reused"] is True and b2["created_product"] is False and b2["created_version"] is False
    assert b2["product_id"] == b1["product_id"] and b2["product_version_id"] == b1["product_version_id"]

    r3 = client.post(
        f"{base}/resolve", json={"product_name": sug["product_name"], "version_name": "2.4.0"}, headers=auth
    ).json()
    assert r3["created_product"] is False and r3["created_version"] is True and r3["reused"] is False
    assert r3["product_id"] == b1["product_id"] and r3["product_version_id"] != b1["product_version_id"]

    s2 = client.post(f"{base}/suggest", json={"filenames": [filename]}, headers=auth).json()
    assert s2["existing_product_id"] == b1["product_id"] and s2["existing_version_id"] == b1["product_version_id"]

    # 从包名自动补齐名称与版本（不显式传 product_name / version_name）
    filename2 = f"SuggestOnly{suffix}-5.6.7-linux-x86_64.zip"
    r4 = client.post(f"{base}/resolve", json={"filenames": [filename2]}, headers=auth).json()
    assert r4["version"]["version"] == "5.6.7" and r4["created_version"] is True

    no_create = client.post(
        f"{base}/resolve",
        json={"product_name": sug["product_name"], "version_name": "9.9.9-nonexistent", "create": False},
        headers=auth,
    )
    assert no_create.status_code == 404

    with SessionLocal() as session:
        prod_count = session.scalar(
            select(func.count(Product.id)).where(
                Product.project_id == project_id,
                func.lower(func.btrim(Product.name)) == sug["product_name"].lower(),
            )
        )
        assert prod_count == 1
        ver_count = session.scalar(select(func.count(ProductVersion.id)).where(ProductVersion.product_id == b1["product_id"]))
        assert ver_count == 2


def test_resolve_is_scoped_to_project_and_suggest_by_product_id(client, auth, project_id):
    other = client.post(
        "/api/v1/projects", json={"key": f"b06-p-{uuid.uuid4().hex[:8]}", "name": "B06 第二项目"}, headers=auth
    )
    assert other.status_code in (201, 409)
    other_id = other.json()["id"] if other.status_code == 201 else None
    assert other_id is not None

    shared_name = f"SharedName-{uuid.uuid4().hex[:6]}"
    in_other = client.post(
        f"/api/v1/projects/{other_id}/products/resolve",
        json={"product_name": shared_name, "version_name": "1.0.0"}, headers=auth,
    ).json()
    in_current = client.post(
        f"/api/v1/projects/{project_id}/products/resolve",
        json={"product_name": shared_name, "version_name": "1.0.0"}, headers=auth,
    ).json()
    assert in_other["product_id"] != in_current["product_id"]
    assert in_other["product_version_id"] != in_current["product_version_id"]

    suggest = client.post(
        f"/api/v1/projects/{project_id}/products/suggest",
        json={"filenames": ["other-name-9.9.9.tar.gz"], "product_id": in_current["product_id"]},
        headers=auth,
    )
    assert suggest.status_code == 200
    assert suggest.json()["product_name"] == shared_name and suggest.json()["existing_product_id"] == in_current["product_id"]

    cross_suggest = client.post(
        f"/api/v1/projects/{project_id}/products/suggest", json={"product_id": in_other["product_id"]}, headers=auth
    )
    assert cross_suggest.status_code == 404


def test_catalog_service_direct_reuse(project_id):
    admin_id = 1
    name = f"DirectCatalog-{uuid.uuid4().hex[:6]}"
    with SessionLocal() as session:
        p1, v1, cp1, cv1 = find_or_resolve_product_version(session, project_id, name, "3.1.4", admin_id, create=True)
        session.commit()
        assert cp1 and cv1
        p2, v2, cp2, cv2 = find_or_resolve_product_version(session, project_id, name.lower(), "3.1.4", admin_id, create=True)
        session.commit()
        assert not cp2 and not cv2 and p1.id == p2.id and v1.id == v2.id
