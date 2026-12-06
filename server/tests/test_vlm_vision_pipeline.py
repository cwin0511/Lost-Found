import numpy as np
from PIL import Image

from app import ai_provider
from app.worker import features, segment


def test_mask_quality_guard_white_balance_and_decontamination():
    bad_mask = np.zeros((200, 200), dtype=np.uint8)
    bad_mask[10:15, 10:15] = 255
    assert segment.assess_mask_quality(bad_mask)["quality"] == "fallback"

    good_mask = np.zeros((200, 200), dtype=np.uint8)
    good_mask[40:160, 50:150] = 255
    assert segment.assess_mask_quality(good_mask)["quality"] == "ok"

    # Yellow-tinted indoor frame should be pulled closer to neutral by bounded white balance
    rgb = np.full((200, 200, 3), (220, 200, 150), dtype=np.uint8)
    wb = segment.auto_white_balance(rgb, good_mask)
    assert wb.shape == rgb.shape
    assert float(wb[:, :, 2].mean()) > float(rgb[:, :, 2].mean())

    # Edge decontamination replaces contaminated fringe color with inner core color
    fringe_rgb = np.full((200, 200, 3), (30, 30, 30), dtype=np.uint8)
    fringe_rgb[40:42, 50:150] = (240, 240, 240)
    cleaned = segment.decontaminate_foreground_edges(fringe_rgb, good_mask)
    assert float(cleaned[40, 100].mean()) < 60.0


def test_som_detail_sheet_and_physical_priors():
    rgb = np.full((320, 480, 3), (230, 230, 230), dtype=np.uint8)
    rgb[60:260, 120:360] = (30, 40, 55)
    # Add high-gradient detail patch
    rgb[110:150, 180:260:4] = (240, 240, 240)
    mask = np.zeros((320, 480), dtype=np.uint8)
    mask[60:260, 120:360] = 255
    box = np.array([[180, 110], [260, 110], [260, 150], [180, 150]], dtype=np.int32)

    priors = features.compute_physical_priors(rgb, mask, ["黑色"], [(box, "LogiLink", 0.92)])
    assert priors["aspect_ratio"] == 1.2
    assert priors["high_conf_ocr"] == ["LogiLink"]

    som = features.build_som_context_image(rgb, mask, [(box, "LogiLink", 0.92)])
    assert max(som.size) <= 512

    sheet = features.build_detail_zoom_sheet(rgb, mask, [(box, "LogiLink", 0.92)])
    assert sheet is not None and sheet.size == (768, 768)


def test_consistency_conflict_and_conditional_cross_model_verification(monkeypatch):
    assert ai_provider._detect_consistency_conflict(
        {"category": "其他", "caption": "黑色無線滑鼠附滾輪", "visual_evidence": ["滾輪"]},
        "",
    ) is not None
    assert ai_provider._detect_consistency_conflict(
        {"category": "水壺雨傘", "caption": "綠色瓶子", "visual_evidence": []},
        "原翠 日式綠茶",
    ) is not None

    calls: list[tuple[str, bool]] = []

    def fake_ollama(cfg, crops, ocr, priors=None, som=None, det=None, critique=None):
        calls.append(("ollama", critique is not None))
        return {
            "visual_evidence": ["黑色圓潤外殼", "滾輪"],
            "caption": "黑色滑鼠附滾輪",
            "category": "其他",
            "subcategory": "日常用品",
            "colors": ["黑色"],
            "material": "塑膠矽膠",
            "brand_text": None,
            "has_logo": False,
            "has_charm": False,
            "tags": ["黑色"],
            "is_sensitive": False,
            "claim_hint": None,
            "confidence": 0.52,
            "upright_rotation_cw": 0,
        }

    def fake_gemini(cfg, crops, ocr, priors=None, som=None, det=None, critique=None):
        calls.append(("gemini", critique is not None))
        return {
            "visual_evidence": ["黑色外殼", "中央滾輪", "USB接收器"],
            "caption": "黑色無線光學滑鼠附滾輪",
            "category": "3C電子",
            "subcategory": "鍵盤滑鼠",
            "colors": ["黑色"],
            "material": "塑膠矽膠",
            "brand_text": "LogiLink",
            "has_logo": True,
            "has_charm": False,
            "tags": ["滑鼠", "滾輪"],
            "is_sensitive": False,
            "claim_hint": "底部有接收器槽",
            "confidence": 0.94,
            "upright_rotation_cw": 0,
        }

    monkeypatch.setattr(
        ai_provider,
        "get_ai_config",
        lambda _db=None: {
            "ai_provider_mode": "auto_ollama_first",
            "ollama_base_url": "http://127.0.0.1:11434",
            "ollama_vision_model": "gemma4:12b",
            "ollama_keep_alive": "60m",
            "ollama_timeout_sec": 45,
            "gemini_api_key": "fake-key",
            "gemini_model": "gemini-3.5-flash-lite",
        },
    )
    monkeypatch.setattr(ai_provider, "_call_ollama_vision", fake_ollama)
    monkeypatch.setattr(ai_provider, "_call_gemini_vision", fake_gemini)

    res, err = ai_provider.analyze_item_images_vlm([Image.new("RGB", (64, 64), (20, 20, 20))], "", return_diag=True)
    assert err is None
    assert calls == [("ollama", False), ("gemini", True)]
    assert res["category"] == "3C電子"
    assert res["subcategory"] == "鍵盤滑鼠"
    assert res["_cross_verified"] is True
    assert res["_needs_review"] is False
