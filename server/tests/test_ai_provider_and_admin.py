from __future__ import annotations

from unittest.mock import MagicMock, patch

from sqlmodel import Session, select

from app.admin.router import _make_csrf
from app.ai_provider import clear_query_cache, expand_search_query, get_ai_config, mask_secret, save_ai_config
from app.config import get_settings
from app.db import get_engine
from app.models import Item, Job, SystemSetting
from tests.conftest import login_token


def test_system_setting_and_masking(client):
    assert mask_secret("") == ""
    assert mask_secret("AIzaSy1234567890abcd") == "AIza••••abcd"

    with Session(get_engine()) as db:
        save_ai_config(
            db,
            {
                "ai_provider_mode": "auto_gemini_first",
                "ollama_text_model": "gemma4:26b",
                "gemini_api_key": "AIzaSyTestSecret9981",
            },
        )
        cfg = get_ai_config(db)
        assert cfg["ai_provider_mode"] == "auto_gemini_first"
        assert cfg["gemini_api_key"] == "AIzaSyTestSecret9981"
        row = db.get(SystemSetting, "ai_provider_mode")
        assert row is not None and row.value == "auto_gemini_first"


def test_expand_search_query_local_fallback_and_mocked_ollama(client):
    with Session(get_engine()) as db:
        clear_query_cache()
        save_ai_config(db, {"ai_provider_mode": "local_clip_only"})
        local_res = expand_search_query("喝水的黑色杯子", [], db=db)
        assert "水壺雨傘" in local_res["suggested_categories"]
        assert "馬克杯" in local_res["suggested_keywords"]

        clear_query_cache()
        save_ai_config(db, {"ai_provider_mode": "ollama_only", "ollama_text_model": "gemma4:26b"})
        fake_resp = MagicMock()
        fake_resp.raise_for_status.return_value = None
        fake_resp.json.return_value = {
            "message": {
                "content": '{"intent_hint":"飲水容器","suggested_categories":["水壺雨傘"],"suggested_keywords":["馬克杯","保溫杯","隨行杯","陶瓷"],"followup_question":"杯子有握把嗎？","followup_options":["有握把","無握把直筒"]}'
            }
        }
        with patch("app.ai_provider.httpx.Client") as mock_client_cls:
            mock_client_cls.return_value.__enter__.return_value.post.return_value = fake_resp
            ollama_res = expand_search_query("喝水的", [], db=db)

        assert "Ollama" in ollama_res["provider_badge"]
        assert ollama_res["suggested_categories"] == ["水壺雨傘"]
        assert "馬克杯" in ollama_res["suggested_keywords"]
        assert ollama_res["followup_question"] == "杯子有握把嗎？"


def test_progressive_question_stop_count_1_and_ai_assist(client):
    with Session(get_engine()) as db:
        it1 = Item(
            id="mug-1",
            status="available",
            category="水壺雨傘",
            subcategory="馬克杯",
            colors=["黑色"],
            material="玻璃陶瓷",
            tags=["水壺雨傘", "馬克杯", "黑色", "喝水的"],
            caption="黑色陶瓷馬克杯",
        )
        it2 = Item(
            id="thermos-1",
            status="available",
            category="水壺雨傘",
            subcategory="保溫杯",
            colors=["銀色"],
            material="金屬",
            tags=["水壺雨傘", "保溫杯", "銀色", "喝水的"],
            caption="銀色金屬保溫杯",
        )
        db.add(it1)
        db.add(it2)
        db.commit()
        save_ai_config(db, {"ai_provider_mode": "local_clip_only"})

    tok = login_token(client, "owner", "OwnerPass!123")["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}

    r = client.post("/api/search", json={"query": "喝水的"}, headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["ai_assist_pending"] is True
    # Only 2 items exist, yet stop_count=1 still offers a progressive question!
    assert body["next_question"] is not None
    q = body["next_question"]

    ans_r = client.post(
        f"/api/search/{body['session_id']}/answer",
        json={"attribute": q["attribute"], "answer": q["options"][0]},
        headers=headers,
    )
    assert ans_r.status_code == 200
    ans_body = ans_r.json()
    assert len(ans_body["answered_steps"]) == 1
    assert ans_body["answered_steps"][0]["answer"] == q["options"][0]

    assist_r = client.post(f"/api/search/{body['session_id']}/ai-assist", headers=headers)
    assert assist_r.status_code == 200
    assist_body = assist_r.json()
    assert "水壺雨傘" in assist_body["suggested_categories"]
    assert len(assist_body["suggested_keywords"]) >= 3


def test_admin_ai_routes_and_reanalyze(client):
    login_r = client.post(
        "/admin/login",
        data={"username": "admin", "password": "AdminPass!123"},
        follow_redirects=False,
    )
    assert login_r.status_code in (302, 303)

    page = client.get("/admin/ai")
    assert page.status_code == 200
    assert "AI 模型設定" in page.text

    csrf = _make_csrf(get_settings().JWT_SECRET, "admin")
    save_r = client.post(
        "/admin/ai/save",
        data={
            "csrf_token": csrf,
            "ai_provider_mode": "auto_gemini_first",
            "ollama_base_url": "http://127.0.0.1:11434",
            "ollama_vision_model": "gemma4:26b",
            "ollama_text_model": "gemma4:26b",
            "ollama_keep_alive": "60m",
            "ollama_timeout_sec": "30",
            "gemini_api_key": "AIzaSyNewAdminKey4321",
            "gemini_model": "gemini-2.5-flash",
        },
        follow_redirects=False,
    )
    assert save_r.status_code in (302, 303)
    with Session(get_engine()) as db:
        assert get_ai_config(db)["gemini_api_key"] == "AIzaSyNewAdminKey4321"

    # Blank gemini_api_key preserves existing secret
    client.post(
        "/admin/ai/save",
        data={
            "csrf_token": csrf,
            "ai_provider_mode": "auto_ollama_first",
            "gemini_api_key": "",
        },
        follow_redirects=False,
    )
    with Session(get_engine()) as db:
        assert get_ai_config(db)["gemini_api_key"] == "AIzaSyNewAdminKey4321"
        db.add(Item(id="unclass-1", status="available", category=None, subcategory=None))
        db.commit()

    re_r = client.post(
        "/admin/ai/reanalyze-items",
        data={"csrf_token": csrf, "scope": "unclassified"},
        follow_redirects=False,
    )
    assert re_r.status_code in (302, 303)
    with Session(get_engine()) as db:
        jobs = db.exec(select(Job).where(Job.item_id == "unclass-1")).all()
        assert len(jobs) == 1


def test_query_grounded_similarity_inventory_question_and_admin_photo(client, monkeypatch):
    import numpy as np
    from PIL import Image
    import app.search.engine as eng
    from app.config import get_settings

    class ZeroEmb:
        dim = 512

        def encode_text(self, texts):
            return np.zeros((len(texts), 512), dtype=np.float32)

    monkeypatch.setattr(eng, "get_embedder", lambda: ZeroEmb())

    with Session(get_engine()) as db:
        db.add(Item(id="drink-g", status="available", category="飲料食品", subcategory="瓶裝飲料", colors=["綠色"], material="塑膠矽膠", tags=["飲料", "綠茶"], caption="綠色瓶裝飲料"))
        db.add(Item(id="drink-o", status="available", category="飲料食品", subcategory="瓶裝飲料", colors=["橘色"], material="塑膠矽膠", tags=["飲料", "果汁"], caption="橘色瓶裝飲料"))
        db.add(Item(id="bag-b", status="available", category="包袋", subcategory="後背包", colors=["黑色"], material="帆布尼龍", tags=["後背包"], caption="黑色後背包"))
        db.commit()

    # Empty browse must omit fake similarity %
    tok = login_token(client, "owner", "OwnerPass!123")["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    r_empty = client.post("/api/search", json={}, headers=h)
    assert r_empty.status_code == 200
    assert all(it["similarity"] is None for it in r_empty.json()["items"])

    # Query "飲料": drinks outscore unrelated backpack, and follow-up asks color with DB options 綠色/橘色
    r_q = client.post("/api/search", json={"query": "飲料"}, headers=h)
    assert r_q.status_code == 200
    body = r_q.json()
    by_id = {it["id"]: it["similarity"] for it in [*body["items"], *body["other_possible"]]}
    assert by_id["drink-g"] > by_id["bag-b"]
    assert by_id["bag-b"] < 0.35
    q = body["next_question"]
    assert q is not None
    assert q["attribute"] == "primary_color"
    assert "飲料" in q["question"]
    assert set(q["options"]) == {"綠色", "橘色", "不確定"}

    # Admin item detail serves photo.png & photo_000.png without 404
    item_dir = get_settings().items_dir / "drink-g"
    item_dir.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), (20, 160, 60)).save(item_dir / "photo.png", format="PNG")
    Image.new("RGB", (32, 32), (20, 160, 60)).save(item_dir / "photo_000.png", format="PNG")

    login_r = client.post("/admin/login", data={"username": "admin", "password": "AdminPass!123"}, follow_redirects=False)
    assert login_r.status_code in (302, 303)
    assert client.get("/admin/items/drink-g/file/photo.png").status_code == 200
    assert client.get("/admin/items/drink-g/file/photo_000.png").status_code == 200

    # Cloudflare Tunnel external IP header must block /admin & /pair even via 127.0.0.1 loopback
    blocked = client.get("/admin/login", headers={"CF-Connecting-IP": "1.2.3.4"})
    assert blocked.status_code == 403
    monkeypatch.setattr(get_settings(), "WAN_HOST", "https://demo-abc.trycloudflare.com/")
    pair_r = client.get("/pair")
    assert pair_r.status_code == 200
    assert "data:image/png;base64," in pair_r.text
    assert "demo-abc.trycloudflare.com" not in pair_r.text
    assert "https://127.0.0.1" not in pair_r.text


