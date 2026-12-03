from io import BytesIO

from fastapi.testclient import TestClient
import numpy as np
from PIL import Image

from app.config import get_settings
from app.worker.render import generate_quick_photo_preview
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
    assert job["type"] == "photo"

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
    assert st["render_mode"] == "mesh"
    assert st["job"]["progress"] == 100


def test_worker_job_types_use_photo_pipeline(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import app.worker.runner as runner

    class FakeResponse:
        status_code = 200

        def __init__(self, job_type):
            self.job_type = job_type

        def json(self):
            return {"job_id": 41, "item_id": "photo-item", "type": self.job_type}

        def raise_for_status(self):
            return None

    class FakeClient:
        def __init__(self, job_type):
            self.job_type = job_type
            self.posts = []

        def post(self, path, **kwargs):
            self.posts.append((path, kwargs))
            return FakeResponse(self.job_type)

    monkeypatch.setattr(
        runner,
        "get_settings",
        lambda: SimpleNamespace(
            DATA_DIR=tmp_path,
            items_dir=tmp_path / "items",
        ),
    )
    monkeypatch.setattr(
        runner,
        "_collect_item_inputs",
        lambda _item_id: (False, 0, [tmp_path / "photo.jpg"], {}),
    )
    monkeypatch.setattr(
        runner,
        "process_photo_item",
        lambda *_args: SimpleNamespace(
            updates={"status": "available", "render_mode": "photo"},
            embeddings=[],
        ),
    )

    for job_type in ("photo", "publish_photo", "process"):
        client = FakeClient(job_type)
        assert runner.process_one_job(client, "test-worker") is True
        result_posts = [kwargs["json"] for path, kwargs in client.posts if path.endswith("/result")]
        assert len(result_posts) == 1
        assert result_posts[0]["status"] == "done"
        assert result_posts[0]["item_updates"]["render_mode"] == "photo"


def test_technical_failure_is_distinct_and_can_be_reprocessed(client: TestClient):
    admin_tok = login_token(client, "admin", "AdminPass!123")["access_token"]
    admin_h = {"Authorization": f"Bearer {admin_tok}"}
    worker_h = {"X-Worker-Token": "test-worker-token"}
    frame = make_jpeg_bytes()

    item_id = client.post("/api/items", headers=admin_h).json()["id"]
    uploaded = client.put(
        f"/api/items/{item_id}/frames/0?session=A",
        headers=admin_h,
        files={"file": ("frame.jpg", frame, "image/jpeg")},
    )
    assert uploaded.status_code == 200
    client.post(
        f"/api/items/{item_id}/submit",
        headers=admin_h,
        json={"found_at": "2026-12-02T14:30:00Z", "location_id": 1},
    )

    job = client.post("/api/worker/jobs/next", headers=worker_h).json()
    failed = client.post(
        f"/api/worker/jobs/{job['job_id']}/result",
        headers=worker_h,
        json={
            "status": "failed",
            "error": "COLMAP process exited",
            "item_updates": {"status": "failed"},
        },
    )
    assert failed.status_code == 200

    status_resp = client.get(f"/api/items/{item_id}/status", headers=admin_h).json()
    assert status_resp["item_status"] == "failed"
    assert status_resp["job"]["status"] == "failed"
    assert status_resp["job"]["error"] == "COLMAP process exited"

    unchanged = client.put(
        f"/api/items/{item_id}/frames/0?session=A",
        headers=admin_h,
        files={"file": ("frame.jpg", frame, "image/jpeg")},
    )
    assert unchanged.status_code == 200
    assert unchanged.json()["status"] == "unchanged"

    resubmitted = client.post(f"/api/items/{item_id}/submit", headers=admin_h, json={})
    assert resubmitted.status_code == 200
    assert resubmitted.json()["status"] == "processing"


def test_fast_photo_preview_is_available_to_admin(client: TestClient):
    admin_tok = login_token(client, "admin", "AdminPass!123")["access_token"]
    admin_h = {"Authorization": f"Bearer {admin_tok}"}
    item_id = client.post("/api/items", headers=admin_h).json()["id"]
    oriented_frame = Image.new("RGB", (32, 24), color=(20, 40, 60))
    exif = oriented_frame.getexif()
    exif[274] = 6
    frame_bytes = BytesIO()
    oriented_frame.save(frame_bytes, format="JPEG", exif=exif)
    uploaded = client.put(
        f"/api/items/{item_id}/frames/0?session=A",
        headers=admin_h,
        files={"file": ("frame.jpg", frame_bytes.getvalue(), "image/jpeg")},
    )
    assert uploaded.status_code == 200

    submitted = client.post(
        f"/api/items/{item_id}/submit",
        headers=admin_h,
        json={"found_at": "2026-12-02T14:30:00Z", "location_id": 1},
    )
    assert submitted.status_code == 200
    job_id = submitted.json()["job_id"]
    assert client.get(f"/api/items/{item_id}/status", headers=admin_h).json()["preview_ready"] is False

    settings = get_settings()
    frame_path = settings.items_dir / item_id / "frames" / "A_000.jpg"
    preview_path = settings.items_dir / item_id / "previews" / f"{job_id}.jpg"
    assert generate_quick_photo_preview([frame_path], preview_path) == 1

    status_resp = client.get(f"/api/items/{item_id}/status", headers=admin_h)
    assert status_resp.json()["preview_ready"] is True
    preview_resp = client.get(f"/api/items/{item_id}/preview", headers=admin_h)
    assert preview_resp.status_code == 200
    assert preview_resp.headers["content-type"] == "image/jpeg"
    with Image.open(BytesIO(preview_resp.content)) as preview:
        assert preview.format == "JPEG"
        assert preview.size == (1024, 256)
        pixels = np.asarray(preview)
        source = np.all(pixels < 180, axis=2)
        ys, xs = np.where(source)
        assert (ys.max() - ys.min()) > (xs.max() - xs.min())

    owner_tok = login_token(client, "owner", "OwnerPass!123")["access_token"]
    owner_h = {"Authorization": f"Bearer {owner_tok}"}
    assert client.get(f"/api/items/{item_id}/preview", headers=owner_h).status_code == 404
