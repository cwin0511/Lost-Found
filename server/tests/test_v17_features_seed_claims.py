from __future__ import annotations

from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw
from sqlmodel import Session

from app.admin.router import _make_csrf
from app.ai_provider import _build_vision_prompt, _make_multiview_grid, _normalize_item_features
from app.config import get_settings
from app.db import get_engine
from app.seed import _COMMONS_CATALOG, seed_sample_items
from app.worker import features
from app.worker.features import ItemFeaturesSchema, _enrich_search_tags
from tests.conftest import login_token


def test_vision_prompt_schema_order_and_4view_grid():
    assert len(_COMMONS_CATALOG) == 50
    fields = list(ItemFeaturesSchema.model_fields.keys())
    assert fields.index("caption") < fields.index("category")
    assert fields.index("caption") < fields.index("subcategory")

    prompt = _build_vision_prompt("原翠 日式綠茶")
    assert "飲料食品" in prompt and "摺疊傘" in prompt
    assert "6–10 個" in prompt

    grid = _make_multiview_grid([Image.new("RGB", (200, 200), (20 * i, 40, 80)) for i in range(1, 5)])
    assert grid.size == (768, 768)

    norm = _normalize_item_features(
        {
            "caption": "綠色透明寶特瓶裝日式綠茶飲料，瓶身印有原翠字樣",
            "category": "飲料食品",
            "subcategory": "瓶裝綠茶",
            "colors": ["深綠"],
            "material": "塑膠矽膠",
            "brand_text": "原翠",
            "tags": ["原翠", "日式綠茶", "瓶裝飲料", "寶特瓶", "綠色標籤", "即時飲品"],
            "has_logo": True,
            "has_charm": False,
            "is_sensitive": False,
            "upright_rotation_cw": 0,
        }
    )
    assert norm["category"] == "飲料食品"
    assert norm["subcategory"] == "瓶裝綠茶"
    assert norm["colors"] == ["綠色"]
    enriched = _enrich_search_tags(norm)
    assert "原翠" in enriched["tags"] and "日式綠茶" in enriched["tags"]
    assert len(enriched["tags"]) <= 24


def test_offline_clip_ocr_disambiguates_greentea_and_umbrella(monkeypatch):
    class BottleClipFake:
        def encode_images(self, imgs):
            return np.ones((len(imgs), 1), dtype=np.float32)

        def encode_text(self, texts):
            if texts == [f"這是一個{c}" for c in features.CATEGORIES]:
                return np.array([[0.5 if c == "水壺雨傘" else 0.2] for c in features.CATEGORIES], dtype=np.float32)
            return np.full((len(texts), 1), 0.25, dtype=np.float32)

    monkeypatch.setattr(features, "get_embedder", lambda: BottleClipFake())
    out = features._offline_clip_extract(
        [Image.new("RGB", (64, 64), (40, 140, 60))],
        ["綠色"],
        "原翠 日式綠茶 580ml",
        False,
    )
    assert out["category"] == "飲料食品"
    assert out["subcategory"] == "瓶裝綠茶"
    assert out["brand_text"] == "原翠"

    # Umbrella must NEVER be classified as 飲料食品 even if CLIP initially leans toward 飲料食品
    class UmbrellaClipFake:
        def encode_images(self, imgs):
            return np.ones((len(imgs), 1), dtype=np.float32)

        def encode_text(self, texts):
            if texts == [f"這是一個{c}" for c in features.CATEGORIES]:
                return np.array([[0.5 if c == "飲料食品" else 0.2] for c in features.CATEGORIES], dtype=np.float32)
            if any("摺疊雨傘" in t for t in texts):
                return np.array([[0.6], [0.2], [0.2]], dtype=np.float32)
            return np.full((len(texts), 1), 0.25, dtype=np.float32)

    monkeypatch.setattr(features, "get_embedder", lambda: UmbrellaClipFake())
    umb_out = features._offline_clip_extract(
        [Image.new("RGB", (64, 64), (30, 30, 80))],
        ["藍色"],
        "",
        False,
    )
    assert umb_out["category"] == "水壺雨傘"
    assert umb_out["subcategory"] == "摺疊傘"


def test_seed_sample_items_enforces_4_photo_rule(client):
    # Even if a folder initially has only 1 real photo, _ensure_four_real_views creates 4 real-photo angles
    sample_dir = get_settings().DATA_DIR / "sample_photos" / "tea_bottle"
    sample_dir.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (240, 240), (240, 240, 240))
    d = ImageDraw.Draw(img)
    d.rectangle([85, 45, 155, 200], fill=(34, 139, 34))
    img.save(sample_dir / "front.jpg", format="JPEG")

    def _fake_seg(p: Path):
        rgb = np.asarray(Image.open(p).convert("RGB"))
        h, w = rgb.shape[:2]
        m = np.zeros((h, w), dtype=np.uint8)
        m[max(4, h // 8) : max(8, h - h // 8), max(4, w // 8) : max(8, w - w // 8)] = 255
        return rgb, m

    with (
        patch("app.worker.photo.segment_image", side_effect=_fake_seg),
        patch("app.worker.features.segment_image", side_effect=_fake_seg),
        patch("app.worker.features.detect_ocr_and_pii", return_value=("原翠 日式綠茶", False)),
        patch("app.worker.features.detect_ocr_with_boxes", return_value=("原翠 日式綠茶", False, [])),
        patch("app.ai_provider.analyze_item_images_vlm", return_value=(None, "test_offline")),
    ):
        with Session(get_engine()) as db:
            first_count = seed_sample_items(db, limit=1, auto_fetch=False)
            assert first_count == 1
            second_count = seed_sample_items(db, limit=1, auto_fetch=False)
            assert second_count == 0

    tok = login_token(client, "owner", "OwnerPass!123")["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}

    item_r = client.get("/api/items/sample-tea_bottle", headers=headers)
    assert item_r.status_code == 200
    body = item_r.json()
    assert len(body["photos"]) == 4
    assert body["photos"] == ["photo_000.png", "photo_001.png", "photo_002.png", "photo_003.png"]
    assert body["category"] == "飲料食品"
    assert body["subcategory"] == "瓶裝綠茶"

    login_r = client.post(
        "/admin/login",
        data={"username": "admin", "password": "AdminPass!123"},
        follow_redirects=False,
    )
    assert login_r.status_code in (302, 303)
    csrf = _make_csrf(get_settings().JWT_SECRET, "admin")
    with patch("app.seed._fetch_commons_multi", return_value=[]):
        seed_r = client.post(
            "/admin/items/seed-samples",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert seed_r.status_code in (302, 303)
