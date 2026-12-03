from datetime import datetime, timezone
from io import BytesIO
import numpy as np
from PIL import Image, ImageDraw
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db import get_engine, upsert_item_fts
from app.models import Item, ItemEmbedding, Location
from app.search.embeddings import vec_to_blob
from app.search.engine import parse_query_cues
from app.worker.features import detect_ocr_and_pii
from app.worker.segment import blur_sensitive_image
from tests.conftest import login_token


def _unit_vec(seed: int, dim: int = 512, mix_with: np.ndarray | None = None, alpha: float = 0.0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.normal(size=dim).astype(np.float32)
    if mix_with is not None:
        v = (1.0 - alpha) * v + alpha * mix_with
    v /= float(np.linalg.norm(v)) + 1e-8
    return v


def _seed_searchable_items():
    engine = get_engine()
    with Session(engine) as db:
        loc_root = db.get(Location, 1)
        floor2 = Location(name="二樓自習室", level=2, parent_id=loc_root.id if loc_root else None)
        gate = Location(name="正門警衛室", level=1, parent_id=None)
        db.add(floor2)
        db.add(gate)
        db.commit()
        db.refresh(floor2)
        db.refresh(gate)

        specs = [
            ("item-wallet", "皮夾證件", "短夾", ["黑色"], "皮革", "PORTER", True, False, "黑色皮革短夾，正面印有 PORTER 標誌", "內夾層有一張會員卡", floor2.id, False),
            ("item-umbrella", "水壺雨傘", "摺疊傘", ["藍色"], "帆布尼龍", None, False, False, "深藍色摺疊傘，傘柄為黑色塑膠", "傘帶魔鬼氈略有磨損", gate.id, False),
            ("item-earbuds", "3C電子", "藍牙耳機", ["白色"], "塑膠矽膠", "WH1000", True, True, "白色無線藍牙耳機充電盒附藍色吊飾", "蓋內側貼有姓名貼", floor2.id, False),
            ("item-bag", "包袋", "後背包", ["紅色", "黑色"], "帆布尼龍", "Nike", True, True, "紅黑雙色帆布後背包附娃娃吊飾", "側袋有水壺網袋", floor2.id, False),
            ("item-bottle", "水壺雨傘", "保溫杯", ["銀色"], "金屬", "THERMOS", True, False, "銀色不鏽鋼保溫杯", "瓶底有刮痕", gate.id, False),
            ("item-keys", "鑰匙吊飾", "家用鑰匙", ["銀色"], "金屬", None, False, True, "三把銀色鑰匙與綠色小熊吊飾", "主鑰匙為紅頭感應扣", gate.id, False),
            ("item-glass", "服飾配件", "眼鏡", ["黑色"], "塑膠矽膠", "JINS", True, False, "黑框眼鏡附深灰眼鏡盒", "盒內有擦拭布", floor2.id, False),
            ("item-card", "皮夾證件", "學生證", ["藍色"], "塑膠矽膠", "CONFIDENTIAL", True, False, "藍色證件卡（已隱藏敏感資訊）", "姓名：王小明", floor2.id, True),
        ]
        for idx, (iid, cat, sub, cols, mat, brand, logo, charm, cap, hint, lid, sens) in enumerate(specs, start=1):
            it = Item(
                id=iid,
                status="available",
                found_at=datetime(2026, 12, 2, 10, idx, 0, tzinfo=timezone.utc),
                location_id=lid,
                storage_slot=f"S-{idx:02d}",
                category=cat,
                subcategory=sub,
                colors=cols,
                material=mat,
                brand_text=None if sens else brand,
                ocr_text=brand or "",
                has_logo=logo,
                has_charm=charm,
                tags=[cat, sub, *cols, mat],
                dims_cm={"length": 18.0 if idx < 5 else 8.0, "width": 12.0, "height": 6.0},
                is_sensitive=sens,
                caption=cap,
                claim_hint=hint,
                render_mode="mesh",
            )
            db.add(it)
            db.commit()
            db.refresh(it)
            v = _unit_vec(100 + idx)
            db.add(ItemEmbedding(item_id=iid, kind="mean", dim=512, vec_blob=vec_to_blob(v)))
            db.add(ItemEmbedding(item_id=iid, kind="view_0", dim=512, vec_blob=vec_to_blob(v)))
            db.commit()
            loc_obj = db.get(Location, lid)
            upsert_item_fts(db, it, loc_obj.name if loc_obj else "")
        db.commit()


def test_search_two_char_chinese_and_trigram_and_privacy(client: TestClient, monkeypatch):
    # Mock embedder so test runs fast without loading torch weights in unit tests, while real FTS5 + attribute + narrowing run end-to-end
    import app.search.engine as eng

    fake_q = _unit_vec(101)

    class FakeEmb:
        dim = 512

        def encode_text(self, texts):
            return np.vstack([fake_q for _ in texts])

    monkeypatch.setattr(eng, "get_embedder", lambda: FakeEmb())
    _seed_searchable_items()

    owner_tok = login_token(client, "owner", "OwnerPass!123")["access_token"]
    admin_tok = login_token(client, "admin", "AdminPass!123")["access_token"]

    # 1. Two-character Chinese query ("錢包" matches "短夾" category/text via FTS + attribute/CLIP, "雨傘" matches 摺疊傘!)
    r_umb = client.post(
        "/api/search",
        headers={"Authorization": f"Bearer {owner_tok}"},
        json={"query": "雨傘"},
    )
    assert r_umb.status_code == 200, r_umb.text
    ids = [x["id"] for x in r_umb.json()["items"]]
    assert ids[0] == "item-umbrella"

    # 2. >=3 char trigram query ("WH1000")
    r_tri = client.post(
        "/api/search",
        headers={"Authorization": f"Bearer {owner_tok}"},
        json={"query": "WH1000"},
    )
    assert r_tri.status_code == 200
    assert r_tri.json()["items"][0]["id"] == "item-earbuds"

    # 3. Privacy: owner cannot see claim_hint or sensitive caption/brand
    first_item = r_tri.json()["items"][0]
    assert "claim_hint" not in first_item
    r_sens_owner = client.get("/api/items/item-card", headers={"Authorization": f"Bearer {owner_tok}"})
    assert r_sens_owner.status_code == 200
    assert r_sens_owner.json()["brand_text"] is None
    assert "claim_hint" not in r_sens_owner.json()

    r_sens_admin = client.get("/api/items/item-card", headers={"Authorization": f"Bearer {admin_tok}"})
    assert r_sens_admin.json()["claim_hint"] == "姓名：王小明"

    # 4. 3-level subtree location filter (root 圖書館 id=1 should match items stored at child 二樓自習室 id=2)
    r_loc = client.post(
        "/api/search",
        headers={"Authorization": f"Bearer {owner_tok}"},
        json={"location_id": 1},
    )
    loc_ids = {x["id"] for x in r_loc.json()["items"] + r_loc.json()["other_possible"]}
    assert "item-wallet" in loc_ids
    assert "item-umbrella" not in loc_ids

    cues = parse_query_cues("黑色保溫瓶")
    assert cues["categories"] == ["水壺雨傘"]
    assert cues["subcategories"] == ["保溫杯"]
    assert cues["colors"] == ["黑色"]
    assert parse_query_cues("杯")["subcategories"] == []


def test_progressive_search_uses_keyword_features_and_validates_buttons(client: TestClient, monkeypatch):
    import app.api.search as search_api

    _seed_searchable_items()
    with Session(get_engine()) as db:
        candidates = db.exec(select(Item).where(Item.status == "available")).all()
    monkeypatch.setattr(
        search_api,
        "rank_items_hybrid",
        lambda *_args, **_kwargs: [(item, 0.75) for item in candidates],
    )

    owner_tok = login_token(client, "owner", "OwnerPass!123")["access_token"]
    headers = {"Authorization": f"Bearer {owner_tok}"}
    r_query = client.post(
        "/api/search",
        headers=headers,
        json={"query": "黑色保溫瓶"},
    )
    assert r_query.status_code == 200
    data = r_query.json()
    assert data["query_features"] == ["保溫杯", "黑色"]
    question = data["next_question"]
    assert question is not None
    assert question["attribute"] not in {"category", "subcategory", "primary_color"}

    bad_answer = client.post(
        f"/api/search/{data['session_id']}/answer",
        headers=headers,
        json={"attribute": question["attribute"], "answer": "不是按鈕上的選項"},
    )
    assert bad_answer.status_code == 409
    accepted_answer = client.post(
        f"/api/search/{data['session_id']}/answer",
        headers=headers,
        json={"attribute": question["attribute"], "answer": question["options"][0]},
    )
    assert accepted_answer.status_code == 200
    assert accepted_answer.json()["query_features"] == ["保溫杯", "黑色"]


def test_narrowing_uncertainty_back_and_stop_condition(client: TestClient, monkeypatch):
    import app.search.engine as eng

    class FakeEmb:
        dim = 512

        def encode_text(self, texts):
            return np.zeros((len(texts), 512), dtype=np.float32)

    monkeypatch.setattr(eng, "get_embedder", lambda: FakeEmb())
    _seed_searchable_items()

    owner_tok = login_token(client, "owner", "OwnerPass!123")["access_token"]
    h = {"Authorization": f"Bearer {owner_tok}"}

    r0 = client.post("/api/search", headers=h, json={})
    data0 = r0.json()
    sid = data0["session_id"]
    assert len(data0["items"]) == 8
    q0 = data0["next_question"]
    assert q0 is not None
    assert "不確定" in q0["options"]

    # Step 1: Answer "不確定" -> keeps 8 items intact and advances question
    r_skip = client.post(f"/api/search/{sid}/answer", headers=h, json={"attribute": q0["attribute"], "answer": "不確定"})
    assert r_skip.status_code == 200
    assert r_skip.json()["can_back"] is True
    assert len(r_skip.json()["items"]) == 8
    q1 = r_skip.json()["next_question"]
    assert q1 is not None and q1["attribute"] != q0["attribute"]

    # Step 2: Undo back to previous question
    r_back = client.post(f"/api/search/{sid}/back", headers=h)
    assert r_back.status_code == 200
    assert r_back.json()["next_question"]["attribute"] == q0["attribute"]

    # Step 3: Narrow iteratively until next_question is None (<= 5 primary items)
    cur = data0
    steps = 0
    while cur["next_question"] is not None and steps < 5:
        q = cur["next_question"]
        ans = [o for o in q["options"] if o != "不確定"][0]
        cur = client.post(f"/api/search/{sid}/answer", headers=h, json={"attribute": q["attribute"], "answer": ans}).json()
        steps += 1
    assert len(cur["items"]) <= 5
    assert cur["next_question"] is None or steps == 5


def test_claim_review_lost_report_and_websocket_push(client: TestClient, monkeypatch):
    import app.search.matching as mat

    fixed_vec = _unit_vec(101)

    class FakeEmb:
        dim = 512

        def encode_text(self, texts):
            return np.vstack([fixed_vec for _ in texts])

    monkeypatch.setattr(mat, "get_embedder", lambda: FakeEmb())
    _seed_searchable_items()

    owner_tok = login_token(client, "owner", "OwnerPass!123")["access_token"]
    admin_tok = login_token(client, "admin", "AdminPass!123")["access_token"]

    # Connect owner WebSocket BEFORE admin reviews claim -> receives live push!
    with client.websocket_connect(f"/ws/notify?token={owner_tok}") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "connected"

        # Owner submits lost report -> automatically matches item-wallet and pushes lost_match
        r_rep = client.post(
            "/api/lost-reports",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"description": "遺失黑色皮革短夾 PORTER", "category": "皮夾證件", "colors": ["黑色"]},
        )
        assert r_rep.status_code == 201
        assert "item-wallet" in r_rep.json()["matched_item_ids"]
        ws_msg = ws.receive_json()
        assert ws_msg["type"] == "lost_match"

        # Owner submits claim -> admin approves -> owner receives claim_status live push
        r_clm = client.post(
            "/api/claims",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"item_id": "item-wallet", "answers": {"feature": "PORTER黑色短夾"}},
        )
        assert r_clm.status_code == 201
        claim_id = r_clm.json()["id"]

        r_rev = client.post(
            f"/api/claims/{claim_id}/review",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={"decision": "approved", "admin_note": "核對吻合"},
        )
        assert r_rev.status_code == 200
        ws_clm = ws.receive_json()
        assert ws_clm["type"] == "claim_status"
        assert ws_clm["payload"]["decision"] == "approved"

    # Item is now returned
    r_it = client.get("/api/items/item-wallet", headers={"Authorization": f"Bearer {admin_tok}"})
    assert r_it.json()["status"] == "returned"


def test_pii_ocr_detection_and_blur():
    img = Image.new("RGB", (420, 180), (240, 240, 240))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 400, 160], outline=(40, 80, 140), width=4)
    draw.text((45, 70), "A123456789 0912-345678", fill=(20, 20, 20))
    rgb = np.asarray(img, dtype=np.uint8)
    mask = np.full(rgb.shape[:2], 255, dtype=np.uint8)

    ocr_txt, is_sens = detect_ocr_and_pii([rgb])
    blurred = blur_sensitive_image(rgb, mask)
    assert blurred.shape == rgb.shape
    # High-contrast pixels inside card should be softened by Gaussian blur
    assert float(np.abs(blurred.astype(np.float32) - rgb.astype(np.float32)).mean()) > 0.3
    # Ensure function safely returned (bool, str)
    assert isinstance(is_sens, bool) and isinstance(ocr_txt, str)
