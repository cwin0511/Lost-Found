from io import BytesIO
from pathlib import Path
from PIL import Image
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import get_engine, init_db
from app.models import Location, User
from app.security import hash_password
from sqlmodel import Session


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("JWT_SECRET", "test-secret-key-at-least-32-bytes-long")
    monkeypatch.setenv("WORKER_TOKEN", "test-worker-token")
    monkeypatch.setenv("MAX_FRAME_MB", "1")
    get_settings.cache_clear()
    get_engine.cache_clear()

    from app.main import create_app

    init_db()
    engine = get_engine()
    with Session(engine) as session:
        session.add(
            User(
                username="admin",
                password_hash=hash_password("AdminPass!123"),
                role="admin",
                display_name="管理員",
            )
        )
        session.add(
            User(
                username="owner",
                password_hash=hash_password("OwnerPass!123"),
                role="owner",
                display_name="失主",
            )
        )
        session.add(Location(name="圖書館", level=1, parent_id=None))
        session.commit()

    app = create_app()
    with TestClient(app, client=("127.0.0.1", 50000)) as tc:
        yield tc

    get_settings.cache_clear()
    get_engine.cache_clear()


def make_jpeg_bytes(color: tuple[int, int, int] = (20, 40, 60), size: tuple[int, int] = (64, 64)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color=color).save(buf, format="JPEG")
    return buf.getvalue()


def login_token(client: TestClient, username: str, password: str) -> dict:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()
