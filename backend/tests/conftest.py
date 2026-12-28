from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TMP_STORAGE = Path(tempfile.mkdtemp(prefix="vvp-test-storage-"))

os.environ.setdefault("VVP_ENV", "test")
os.environ["VVP_DATABASE_URL"] = os.environ.get(
    "VVP_TEST_DATABASE_URL", "postgresql+psycopg://vvp:vvp@127.0.0.1:55432/vvp_test"
)
os.environ["VVP_JWT_SECRET"] = "test-secret-for-pytest-only-not-production"
os.environ["VVP_STORAGE_ROOT"] = str(TMP_STORAGE)
os.environ["VVP_SCHEMAS_DIR"] = str(ROOT / "shared" / "schemas")
os.environ["VVP_COLLECTOR_BIN"] = str(ROOT / "artifacts" / "bin" / "vvp-collector-linux-amd64")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Project, User  # noqa: E402
from app.security import hash_password  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def prepare_database():
    from app.db import Base

    import re

    if not re.fullmatch(r"vvp_test(?:_[a-z0-9]+)?", engine.url.database or ""):
        raise RuntimeError("Database reset only allowed on dedicated vvp_test[_slice] databases")
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    Base.metadata.create_all(engine)
    yield
    Base.metadata.drop_all(engine)


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def admin_token():
    with SessionLocal() as session:
        user = User(
            username="admin",
            display_name="管理员",
            role="admin",
            password_hash=hash_password("AdminPass-12345"),
        )
        session.add(user)
        session.commit()
    with TestClient(app) as c:
        resp = c.post("/api/v1/auth/login", json={"username": "admin", "password": "AdminPass-12345"})
        assert resp.status_code == 200, resp.text
        return resp.json()["access_token"]


@pytest.fixture(scope="session")
def project_id(admin_token):
    with TestClient(app) as c:
        resp = c.post(
            "/api/v1/projects",
            json={"key": "demo-project", "name": "演示项目", "description": "自动化测试项目"},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code in (201, 409), resp.text
        if resp.status_code == 409:
            with SessionLocal() as session:
                return session.query(Project).filter_by(key="demo-project").one().id
        return resp.json()["id"]


@pytest.fixture()
def auth(admin_token):
    return {"Authorization": f"Bearer {admin_token}"}


@pytest.fixture(scope="session", autouse=True)
def cleanup_storage():
    yield
    shutil.rmtree(TMP_STORAGE, ignore_errors=True)
