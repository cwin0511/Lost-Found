from fastapi.testclient import TestClient

from tests.conftest import login_token, make_jpeg_bytes


def test_owner_masking_and_draft_hidden(client: TestClient):
    admin_tok = login_token(client, "admin", "AdminPass!123")["access_token"]
    owner_tok = login_token(client, "owner", "OwnerPass!123")["access_token"]
    admin_h = {"Authorization": f"Bearer {admin_tok}"}
    owner_h = {"Authorization": f"Bearer {owner_tok}"}

    item_id = client.post("/api/items", headers=admin_h).json()["id"]

    # Draft hidden from owner
    assert client.get(f"/api/items/{item_id}", headers=owner_h).status_code == 404
    assert client.get("/api/items", headers=owner_h).json()["total"] == 0

    client.put(
        f"/api/items/{item_id}/frames/0?session=A",
        headers=admin_h,
        files={"file": ("f0.jpg", make_jpeg_bytes(), "image/jpeg")},
    )
    client.post(
        f"/api/items/{item_id}/submit",
        headers=admin_h,
        json={
            "found_at": "2026-12-02T14:30:00Z",
            "location_id": 1,
            "storage_slot": "櫃台 A-01",
            "notes": "只有管理員能看",
        },
    )

    # Worker marks item available and sensitive
    w_h = {"X-Worker-Token": "test-worker-token"}
    job = client.post("/api/worker/jobs/next", headers=w_h).json()
    client.post(
        f"/api/worker/jobs/{job['job_id']}/result",
        headers=w_h,
        json={
            "status": "done",
            "item_updates": {
                "status": "available",
                "is_sensitive": True,
                "caption": "身分證件",
                "brand_text": "Taiwan ID",
                "ocr_text": "A123456789",
            },
        },
    )

    # Admin sees all fields
    admin_view = client.get(f"/api/items/{item_id}", headers=admin_h).json()
    assert admin_view["storage_slot"] == "櫃台 A-01"
    assert admin_view["notes"] == "只有管理員能看"
    assert admin_view["ocr_text"] == "A123456789"
    assert admin_view["caption"] == "身分證件"

    # Owner has sensitive fields masked
    owner_view = client.get(f"/api/items/{item_id}", headers=owner_h).json()
    assert "storage_slot" not in owner_view
    assert "notes" not in owner_view
    assert "ocr_text" not in owner_view
    assert owner_view["caption"] is None
    assert owner_view["brand_text"] is None
