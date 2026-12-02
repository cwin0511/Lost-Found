from io import BytesIO
from PIL import Image
from fastapi.testclient import TestClient

from tests.conftest import login_token, make_jpeg_bytes


def test_owner_cannot_create_item(client: TestClient):
    tok = login_token(client, "owner", "OwnerPass!123")["access_token"]
    r = client.post("/api/items", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 403


def test_upload_frame_idempotent_and_validation(client: TestClient):
    tok = login_token(client, "admin", "AdminPass!123")["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}

    item_id = client.post("/api/items", headers=headers).json()["id"]
    jpg = make_jpeg_bytes()

    r1 = client.put(
        f"/api/items/{item_id}/frames/0?session=A",
        headers=headers,
        files={"file": ("f0.jpg", jpg, "image/jpeg")},
        data={"pose": '{"az": 10.0, "el": 15.0}'},
    )
    assert r1.status_code == 200
    assert r1.json()["status"] == "uploaded"

    # Re-upload same bytes -> unchanged
    r2 = client.put(
        f"/api/items/{item_id}/frames/0?session=A",
        headers=headers,
        files={"file": ("f0.jpg", jpg, "image/jpeg")},
    )
    assert r2.status_code == 200
    assert r2.json()["status"] == "unchanged"

    # Non-JPEG (PNG) -> 400
    png_buf = BytesIO()
    Image.new("RGB", (32, 32), (1, 2, 3)).save(png_buf, format="PNG")
    r_png = client.put(
        f"/api/items/{item_id}/frames/1?session=A",
        headers=headers,
        files={"file": ("f1.png", png_buf.getvalue(), "image/png")},
    )
    assert r_png.status_code == 400

    # Exceed MAX_FRAME_MB (1MB in test fixture) -> 413
    big_bytes = b"\xff\xd8\xff" + b"0" * (1024 * 1024 + 100)
    r_big = client.put(
        f"/api/items/{item_id}/frames/2?session=A",
        headers=headers,
        files={"file": ("big.jpg", big_bytes, "image/jpeg")},
    )
    assert r_big.status_code == 413

    # Submit -> processing + job created
    r_sub = client.post(
        f"/api/items/{item_id}/submit",
        headers=headers,
        json={
            "found_at": "2026-12-02T14:30:00Z",
            "location_id": 1,
            "storage_slot": "A-12",
            "notes": "內部備註",
        },
    )
    assert r_sub.status_code == 200
    assert r_sub.json()["status"] == "processing"
    assert r_sub.json()["job_id"] > 0

    # Upload while processing -> 409
    r_dup = client.put(
        f"/api/items/{item_id}/frames/3?session=A",
        headers=headers,
        files={"file": ("f3.jpg", jpg, "image/jpeg")},
    )
    assert r_dup.status_code == 409
