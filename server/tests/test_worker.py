from fastapi.testclient import TestClient

from tests.conftest import login_token, make_jpeg_bytes


def test_worker_flow(client: TestClient):
    # No token -> 401
    assert client.post("/api/worker/jobs/next").status_code == 401
    assert (
        client.post("/api/worker/jobs/next", headers={"X-Worker-Token": "wrong"}).status_code
        == 401
    )

    admin_tok = login_token(client, "admin", "AdminPass!123")["access_token"]
    admin_h = {"Authorization": f"Bearer {admin_tok}"}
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
    r1 = client.post("/api/worker/jobs/next", headers=w_h)
    assert r1.status_code == 200
    job = r1.json()
    assert job["status"] == "running"

    # Second call returns 204 (no queued job left)
    r2 = client.post("/api/worker/jobs/next", headers=w_h)
    assert r2.status_code == 204

    # Progress update
    rp = client.post(
        f"/api/worker/jobs/{job['job_id']}/progress",
        headers=w_h,
        json={"step": "sfm", "progress": 45},
    )
    assert rp.status_code == 200

    # Result update
    rr = client.post(
        f"/api/worker/jobs/{job['job_id']}/result",
        headers=w_h,
        json={
            "status": "done",
            "item_updates": {
                "status": "available",
                "quality_score": 0.93,
                "render_mode": "mesh",
                "category": "包包",
            },
        },
    )
    assert rr.status_code == 200

    st = client.get(f"/api/items/{item_id}/status", headers=admin_h).json()
    assert st["item_status"] == "available"
    assert st["quality_score"] == 0.93
    assert st["job"]["progress"] == 100
