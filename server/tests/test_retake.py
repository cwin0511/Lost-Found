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
    assert client.get(f"/api/items/{item_id}/status", headers=admin_h).json()["retake_count"] == 0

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
    assert client.get(f"/api/items/{item_id}/status", headers=admin_h).json()["retake_count"] == 1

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

    # Starting the same unsubmitted retake is idempotent and does not consume an attempt.
    r2_again = client.post(f"/api/items/{item_id}/retake", headers=admin_h)
    assert r2_again.status_code == 200
    assert r2_again.json()["session"] == "R2"

    client.put(
        f"/api/items/{item_id}/frames/0?session=R2",
        headers=admin_h,
        files={"file": ("r2_0.jpg", make_jpeg_bytes((90, 100, 110)), "image/jpeg")},
    )
    assert client.post(f"/api/items/{item_id}/submit", headers=admin_h, json={}).status_code == 200
    assert client.get(f"/api/items/{item_id}/status", headers=admin_h).json()["retake_count"] == 2

    job3 = client.post("/api/worker/jobs/next", headers=w_h).json()
    client.post(
        f"/api/worker/jobs/{job3['job_id']}/result",
        headers=w_h,
        json={"status": "done", "item_updates": {"status": "needs_retake"}},
    )

    # Third retake and another reconstruction submission are both rejected.
    assert client.post(f"/api/items/{item_id}/retake", headers=admin_h).status_code == 409
    assert client.post(f"/api/items/{item_id}/submit", headers=admin_h, json={}).status_code == 409


def test_retake_preserves_metadata_and_publish_photo(client: TestClient):
    admin_tok = login_token(client, "admin", "AdminPass!123")["access_token"]
    admin_h = {"Authorization": f"Bearer {admin_tok}"}
    w_h = {"X-Worker-Token": "test-worker-token"}

    item_id = client.post("/api/items", headers=admin_h).json()["id"]
    client.put(
        f"/api/items/{item_id}/frames/0?session=A",
        headers=admin_h,
        files={"file": ("f0.jpg", make_jpeg_bytes(), "image/jpeg")},
    )
    # Draft without location_id rejected (400)
    bad_sub = client.post(f"/api/items/{item_id}/submit", headers=admin_h, json={})
    assert bad_sub.status_code == 400

    assert (
        client.post(
            f"/api/items/{item_id}/submit",
            headers=admin_h,
            json={
                "found_at": "2026-12-02T14:30:00Z",
                "location_id": 1,
                "storage_slot": "B-09",
                "notes": "黑色皮夾",
            },
        ).status_code
        == 200
    )

    job1 = client.post("/api/worker/jobs/next", headers=w_h).json()
    client.post(
        f"/api/worker/jobs/{job1['job_id']}/result",
        headers=w_h,
        json={"status": "done", "item_updates": {"status": "needs_retake", "quality_score": 0.72}},
    )

    rt = client.post(f"/api/items/{item_id}/retake", headers=admin_h)
    assert rt.status_code == 200
    assert rt.json()["storage_slot"] == "B-09"
    assert rt.json()["location_id"] == 1

    # A retake submission must include new retake frames.
    assert client.post(f"/api/items/{item_id}/submit", headers=admin_h, json={}).status_code == 400
    uploaded_retake = client.put(
        f"/api/items/{item_id}/frames/0?session=R1",
        headers=admin_h,
        files={"file": ("r1_0.jpg", make_jpeg_bytes((80, 90, 100)), "image/jpeg")},
    )
    assert uploaded_retake.status_code == 200

    # Resubmit omitting found_at & location_id preserves original metadata
    assert client.post(f"/api/items/{item_id}/submit", headers=admin_h, json={}).status_code == 200
    got = client.get(f"/api/items/{item_id}", headers=admin_h).json()
    assert got["storage_slot"] == "B-09"
    assert got["notes"] == "黑色皮夾"
    assert got["location_id"] == 1

    job2 = client.post("/api/worker/jobs/next", headers=w_h).json()
    client.post(
        f"/api/worker/jobs/{job2['job_id']}/result",
        headers=w_h,
        json={"status": "done", "item_updates": {"status": "needs_retake"}},
    )

    # Admin can choose publish-photo directly instead of forced retake
    pub = client.post(f"/api/items/{item_id}/publish-photo", headers=admin_h)
    assert pub.status_code == 200
    assert pub.json()["status"] == "processing"
    next_job = client.post("/api/worker/jobs/next", headers=w_h).json()
    assert next_job["type"] == "publish_photo"
    completed = client.post(
        f"/api/worker/jobs/{next_job['job_id']}/result",
        headers=w_h,
        json={
            "status": "done",
            "item_updates": {"status": "available", "render_mode": "photo"},
        },
    )
    assert completed.status_code == 200
    status_resp = client.get(f"/api/items/{item_id}/status", headers=admin_h)
    assert status_resp.status_code == 200
    assert status_resp.json()["item_status"] == "available"
    assert status_resp.json()["render_mode"] == "photo"
