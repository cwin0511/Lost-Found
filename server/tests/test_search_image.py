from fastapi.testclient import TestClient

from tests.conftest import login_token, make_jpeg_bytes


def test_image_search_reports_background_removal_failure(client: TestClient, monkeypatch):
    import app.api.search as search_api

    owner_token = login_token(client, "owner", "OwnerPass!123")["access_token"]
    monkeypatch.setattr(search_api, "get_rembg_session", lambda: object())

    def fail_removal(*_args, **_kwargs):
        raise RuntimeError("segmentation unavailable")

    monkeypatch.setattr("rembg.remove", fail_removal)
    response = client.post(
        "/api/search/image",
        headers={"Authorization": f"Bearer {owner_token}"},
        files={"file": ("reference.jpg", make_jpeg_bytes(), "image/jpeg")},
    )

    assert response.status_code == 503
    assert "去背暫時失敗" in response.json()["detail"]


def test_image_search_extracts_local_ai_keywords(client: TestClient, monkeypatch):
    import numpy as np
    from sqlmodel import Session
    import app.api.search as search_api
    from app.db import get_engine, upsert_item_fts
    from app.models import Item

    with Session(get_engine()) as db:
        it = Item(
            id="img-kw-1",
            status="available",
            category="皮夾證件",
            subcategory="短夾",
            colors=["黑色"],
            material="皮革",
            tags=["短夾", "皮夾證件", "黑色", "皮革"],
            caption="黑色皮革短夾",
        )
        db.add(it)
        db.commit()
        upsert_item_fts(db, it, "")
        db.commit()

    owner_token = login_token(client, "owner", "OwnerPass!123")["access_token"]
    monkeypatch.setattr(search_api, "get_rembg_session", lambda: object())

    def fake_remove(pil_img, session=None):
        arr = np.zeros((pil_img.height, pil_img.width, 4), dtype=np.uint8)
        arr[4:-4, 4:-4, :3] = (20, 20, 20)
        arr[4:-4, 4:-4, 3] = 255
        return arr

    monkeypatch.setattr("rembg.remove", fake_remove)
    monkeypatch.setattr(
        search_api,
        "extract_keywords_from_image",
        lambda rgb, mask: {
            "keywords": ["皮夾證件", "短夾", "黑色", "皮革"],
            "query_text": "皮夾證件 短夾 黑色 皮革",
            "features": {"colors": ["黑色"]},
        },
    )

    class DummyEmbedder:
        def encode_images(self, imgs):
            return np.ones((len(imgs), 512), dtype=np.float32)

    monkeypatch.setattr(search_api, "get_embedder", lambda: DummyEmbedder())

    resp = client.post(
        "/api/search/image",
        headers={"Authorization": f"Bearer {owner_token}"},
        files={"file": ("query.jpg", make_jpeg_bytes((20, 20, 20)), "image/jpeg")},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "短夾" in body["extracted_keywords"]
    assert "黑色" in body["query_features"]
    assert any(row["id"] == "img-kw-1" for row in body["items"])
