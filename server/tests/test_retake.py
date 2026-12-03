from fastapi.testclient import TestClient

from tests.conftest import login_token, make_jpeg_bytes


def test_retake_flow_and_limit(client: TestClient):
    admin_tok = login_token(client, "admin", "AdminPass!123")["access_token"]
    admin_h = {"Authorization": f"Bearer {admin_tok}"}
    w_h = {"X-Worker-Token": "test-worker-token"}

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

    # Cannot retake while processing -> 409
    assert client.post(f"/api/items/{item_id}/retake", headers=admin_h).status_code == 409

    # Worker marks needs_retake with guides
    job1 = client.post("/api/worker/jobs/next", headers=w_h).json()
    client.post(
        f"/api/worker/jobs/{job1['job_id']}/result",
        headers=w_h,
        json={
            "status": "done",
            "item_updates": {
                "status": "needs_retake",
                "quality_score": 0.81,
                "retake_guides": [{"sector": "左後方", "elevation": "俯角約 35°", "score": 0.74}],
            },
        },
    )

    # First retake -> R1
    r1 = client.post(f"/api/items/{item_id}/retake", headers=admin_h)
    assert r1.status_code == 200
    assert r1.json()["session"] == "R1"
    assert r1.json()["retake_count"] == 1
    assert r1.json()["retake_guides"][0]["sector"] == "左後方"

    # Upload retake frame & resubmit
    up1 = client.put(
        f"/api/items/{item_id}/frames/0?session=R1",
        headers=admin_h,
        files={"file": ("r1_0.jpg", make_jpeg_bytes((80, 90, 100)), "image/jpeg")},
    )
    assert up1.status_code == 200
    sub2 = client.post(
        f"/api/items/{item_id}/submit",
        headers=admin_h,
        json={"found_at": "2026-12-02T14:30:00Z", "location_id": 1},
    )
    assert sub2.status_code == 200

    # Worker fails quality gate again
    job2 = client.post("/api/worker/jobs/next", headers=w_h).json()
    client.post(
        f"/api/worker/jobs/{job2['job_id']}/result",
        headers=w_h,
        json={"status": "done", "item_updates": {"status": "needs_retake", "quality_score": 0.86}},
    )

    # Second retake -> R2
    r2 = client.post(f"/api/items/{item_id}/retake", headers=admin_h)
    assert r2.status_code == 200
    assert r2.json()["session"] == "R2"
    assert r2.json()["retake_count"] == 2

    # Third retake -> 409 limit reached
    r3 = client.post(f"/api/items/{item_id}/retake", headers=admin_h)
    assert r3.status_code == 409
