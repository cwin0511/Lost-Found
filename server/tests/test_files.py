from fastapi.testclient import TestClient

from app.config import get_settings
from tests.conftest import login_token, make_jpeg_bytes


def test_files_path_traversal_and_role_glb(client: TestClient):
    admin_tok = login_token(client, "admin", "AdminPass!123")["access_token"]
    owner_tok = login_token(client, "owner", "OwnerPass!123")["access_token"]
    admin_h = {"Authorization": f"Bearer {admin_tok}"}
    owner_h = {"Authorization": f"Bearer {owner_tok}"}

    item_id = client.post("/api/items", headers=admin_h).json()["id"]
    client.put(
        f"/api/items/{item_id}/frames/0?session=A",
        headers=admin_h,
        files={"file": ("f0.jpg", make_jpeg_bytes(), "image/jpeg")},
    )
    client.post(
        f"/api/items/{item_id}/submit",
        headers=admin_h,
        json={"found_at": "2026-12-02T14:30:00Z", "location_id": 1},
    )
    w_h = {"X-Worker-Token": "test-worker-token"}
    job = client.post("/api/worker/jobs/next", headers=w_h).json()
    client.post(
        f"/api/worker/jobs/{job['job_id']}/result",
        headers=w_h,
        json={
            "status": "done",
            "item_updates": {
                "status": "available",
                "render_mode": "photo",
                "metrics_json": {"photo_files": ["photo_000.png"]},
            },
        },
    )

    item_dir = get_settings().items_dir / item_id
    item_dir.mkdir(parents=True, exist_ok=True)
    (item_dir / "photo.png").write_bytes(b"PNG_DATA")
    (item_dir / "photo_000.png").write_bytes(b"VIEW_PNG_DATA")
    (item_dir / "model_full.glb").write_bytes(b"FULL_GLB")
    (item_dir / "model_public.glb").write_bytes(b"PUBLIC_GLB")

    # Role-based model.glb
    r_adm = client.get(f"/api/items/{item_id}/files/model.glb", headers=admin_h)
    assert r_adm.status_code == 200
    assert r_adm.content == b"FULL_GLB"

    r_own = client.get(f"/api/items/{item_id}/files/model.glb", headers=owner_h)
    assert r_own.status_code == 200
    assert r_own.content == b"PUBLIC_GLB"

    photo_resp = client.get(
        f"/api/items/{item_id}/files/photo.png",
        headers=owner_h,
    )
    assert photo_resp.status_code == 200
    assert photo_resp.headers["content-type"] == "image/png"
    assert photo_resp.content == b"PNG_DATA"

    view_resp = client.get(
        f"/api/items/{item_id}/files/photo_000.png",
        headers=owner_h,
    )
    assert view_resp.status_code == 200
    assert view_resp.headers["content-type"] == "image/png"
    assert view_resp.content == b"VIEW_PNG_DATA"
    assert client.get(f"/api/items/{item_id}", headers=owner_h).json()["photos"] == [
        "photo_000.png"
    ]

    # Path traversal rejected
    r_trav = client.get(
        f"/api/items/..%2F..%2Fetc/files/model.glb",
        headers=admin_h,
    )
    assert r_trav.status_code in (400, 404)

    r_bad_name = client.get(f"/api/items/{item_id}/files/secret.txt", headers=admin_h)
    assert r_bad_name.status_code == 404
