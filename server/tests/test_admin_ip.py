from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import login_token


def test_admin_ip_allowlist_and_security_headers(client: TestClient):
    # Security headers on normal API
    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.headers.get("X-Content-Type-Options") == "nosniff"
    assert h.headers.get("X-Frame-Options") == "DENY"
    assert h.headers.get("Referrer-Policy") == "no-referrer"
    assert h.headers.get("Strict-Transport-Security") == "max-age=31536000"
    assert "access-control-allow-origin" not in {k.lower() for k in h.headers}

    tok = login_token(client, "admin", "AdminPass!123")["access_token"]

    # LAN/local client allowed on /pair
    r_lan = client.get(f"/pair?token={tok}")
    assert r_lan.status_code == 200
    assert "data:image/png;base64," in r_lan.text

    # External IP blocked on /pair with 403
    ext_app = create_app()
    with TestClient(ext_app, client=("8.8.8.8", 50000)) as ext_client:
        r_ext = ext_client.get(f"/pair?token={tok}")
        assert r_ext.status_code == 403
        assert r_ext.headers.get("X-Content-Type-Options") == "nosniff"
