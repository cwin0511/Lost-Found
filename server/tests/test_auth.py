from datetime import datetime, timedelta, timezone
import jwt
from fastapi.testclient import TestClient

from app.config import get_settings
from tests.conftest import login_token


def test_login_success_and_me(client: TestClient):
    data = login_token(client, "admin", "AdminPass!123")
    assert data["role"] == "admin"
    assert "access_token" in data
    assert "refresh_token" in data

    me = client.get("/api/me", headers={"Authorization": f"Bearer {data['access_token']}"})
    assert me.status_code == 200
    assert me.json()["username"] == "admin"


def test_login_wrong_password_401(client: TestClient):
    resp = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
    assert resp.status_code == 401


def test_login_rate_limit_429(client: TestClient):
    for _ in range(5):
        r = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
        assert r.status_code == 401

    # 6th attempt even with correct password must return 429
    r6 = client.post("/api/auth/login", json={"username": "admin", "password": "AdminPass!123"})
    assert r6.status_code == 429


def test_refresh_rotation_and_reuse_fails(client: TestClient):
    data = login_token(client, "owner", "OwnerPass!123")
    old_rt = data["refresh_token"]

    r1 = client.post("/api/auth/refresh", json={"refresh_token": old_rt})
    assert r1.status_code == 200
    new_rt = r1.json()["refresh_token"]
    assert new_rt != old_rt

    # Old refresh token must fail
    r2 = client.post("/api/auth/refresh", json={"refresh_token": old_rt})
    assert r2.status_code == 401


def test_expired_access_token_rejected(client: TestClient):
    settings = get_settings()
    expired = jwt.encode(
        {
            "sub": "1",
            "role": "admin",
            "exp": datetime.now(timezone.utc) - timedelta(minutes=1),
        },
        settings.JWT_SECRET,
        algorithm="HS256",
    )
    resp = client.get("/api/me", headers={"Authorization": f"Bearer {expired}"})
    assert resp.status_code == 401
