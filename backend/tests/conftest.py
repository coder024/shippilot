from __future__ import annotations

import hashlib
import hmac
import json
import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="shippilot-test-")
os.environ.update(
    {
        "SHIPPILOT_DATABASE_URL": f"sqlite:///{_tmp}/test.db",
        "SHIPPILOT_ENV": "test",
        "SHIPPILOT_VECTOR_STORE": "memory",
        "SHIPPILOT_INTEGRATIONS_BACKEND": "fixtures",
        "SHIPPILOT_LLM_PROVIDER": "rule_based",
        "SHIPPILOT_QUEUE_BACKEND": "inline",
        "SHIPPILOT_GITHUB_WEBHOOK_SECRET": "test-secret",
        "SHIPPILOT_JWT_SECRET": "test-jwt-secret-that-is-at-least-32-bytes",
    }
)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import create_all, session_factory  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import DEMO_PASSWORD, seed  # noqa: E402


@pytest.fixture(scope="session")
def seeded() -> dict:
    create_all()
    with session_factory()() as db:
        return seed(db, index=True)


@pytest.fixture()
def db(seeded):
    s = session_factory()()
    yield s
    s.close()


@pytest.fixture(scope="session")
def client(seeded) -> TestClient:
    with TestClient(app) as c:
        yield c


def _login(client: TestClient, email: str) -> dict:
    r = client.post("/api/auth/login", json={"email": email, "password": DEMO_PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture(scope="session")
def admin(client) -> dict:
    return _login(client, "admin@payments.example")


@pytest.fixture(scope="session")
def dev(client) -> dict:
    return _login(client, "dev@payments.example")


@pytest.fixture(scope="session")
def viewer(client) -> dict:
    return _login(client, "viewer@payments.example")


@pytest.fixture(scope="session")
def outsider(client) -> dict:
    return _login(client, "dev@identity.example")


def sign(body: dict) -> tuple[bytes, str]:
    raw = json.dumps(body).encode()
    return raw, "sha256=" + hmac.new(b"test-secret", raw, hashlib.sha256).hexdigest()
