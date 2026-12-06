from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any

import numpy as np
from sqlalchemy import text
from sqlmodel import Session, select

from app.db import tokenize_for_fts
from app.models import Item, ItemEmbedding, Location
from app.search.embeddings import blob_to_vec, get_embedder
from app.search.vocabulary import CATEGORY_ALIASES, SUBCATEGORY_ALIASES
from app.worker.features import CATEGORIES, COLOR_PALETTE, MATERIALS, SUBCATEGORIES

PUBLIC_SEARCH_STATUSES = {"available", "claim_pending"}

_COLOR_SYNONYMS: dict[str, str] = {
    "黑": "黑色",
    "白": "白色",
    "灰": "灰色",
    "銀": "銀色",
    "紅": "紅色",
    "藍": "藍色",
    "綠": "綠色",
    "黃": "黃色",
    "橘": "橘色",
    "橙": "橘色",
    "紫": "紫色",
    "粉": "粉紅色",
    "粉紅": "粉紅色",
    "棕": "棕色",
    "咖": "棕色",
    "咖啡": "棕色",
    "卡其": "米色",
    "米": "米色",
    "米白": "米色",
    "深藍": "藍色",
    "天藍": "藍色",
}

_MATERIAL_SYNONYMS: dict[str, str] = {
    "皮": "皮革",
    "真皮": "皮革",
    "牛皮": "皮革",
    "皮革": "皮革",
    "帆布": "帆布尼龍",
    "尼龍": "帆布尼龍",
    "帆布尼龍": "帆布尼龍",
    "金屬": "金屬",
    "不鏽鋼": "金屬",
    "鋁": "金屬",
    "鐵": "金屬",
    "塑膠": "塑膠矽膠",
    "壓克力": "塑膠矽膠",
    "矽膠": "塑膠矽膠",
    "玻璃": "玻璃陶瓷",
    "陶瓷": "玻璃陶瓷",
    "布": "布料毛絨",
    "毛絨": "布料毛絨",
    "棉": "布料毛絨",
    "紙": "紙質",
}


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def get_location_subtree_ids(db: Session, root_id: int) -> set[int]:
    rows = db.exec(select(Location)).all()
    children_map: dict[int | None, list[int]] = {}
    for loc in rows:
        if loc.id is not None:
            children_map.setdefault(loc.parent_id, []).append(loc.id)
    out: set[int] = set()
    stack = [root_id]
    while stack:
        cur = stack.pop()
        if cur in out:
            continue
        out.add(cur)
        stack.extend(children_map.get(cur, []))
    return out


def parse_query_cues(query_text: str | None) -> dict[str, Any]:
    q = (query_text or "").strip()
    if not q:
        return {"colors": [], "materials": [], "categories": [], "subcategories": [], "terms": []}

    found_colors: list[str] = []
    for k, v in _COLOR_SYNONYMS.items():
        if k in q and v not in found_colors:
            found_colors.append(v)

    found_mats: list[str] = []
    for k, v in _MATERIAL_SYNONYMS.items():
        if k in q and v not in found_mats:
            found_mats.append(v)

    found_subs: list[str] = []
    for alias, canonical in sorted(
        SUBCATEGORY_ALIASES.items(),
        key=lambda pair: len(pair[0]),
        reverse=True,
    ):
        if alias in q and canonical not in found_subs:
            found_subs.append(canonical)

    found_cats: list[str] = [category for category in CATEGORIES if category in q]
    for alias, canonical in sorted(
        CATEGORY_ALIASES.items(),
        key=lambda pair: len(pair[0]),
        reverse=True,
    ):
        if alias in q and canonical not in found_cats:
            found_cats.append(canonical)
    for subcategory in found_subs:
        for category, subcategories in SUBCATEGORIES.items():
            if subcategory in subcategories and category not in found_cats:
                found_cats.append(category)

    alnum_terms = [t.lower() for t in re.findall(r"[A-Za-z0-9_-]{2,}", q)]
    return {
        "colors": found_colors,
        "materials": found_mats,
        "categories": found_cats,
        "subcategories": list(dict.fromkeys(found_subs)),
        "terms": alnum_terms,
    }


def _build_safe_fts_match(query_text: str) -> str:
    seg = tokenize_for_fts(query_text)
    toks = [t for t in seg.split() if len(t) >= 2]
    if not toks:
        toks = [t for t in seg.split() if t]
    # Limit clause count and quote every token cleanly
    uniq = list(dict.fromkeys(toks))[:24]
    return " OR ".join(f'"{t}"' for t in uniq)


def rank_items_hybrid(
    db: Session,
    query_text: str | None = None,
    filters: dict[str, Any] | None = None,
    query_image_vec: np.ndarray | None = None,
    query_image_colors: list[str] | None = None,
) -> list[tuple[Item, float]]:
    """混合檢索：硬篩選（狀態／時間／地點子樹／類別）＋ RRF 融合（Chinese-CLIP 向量 + SQLite FTS5 + 結構化屬性）。"""
    filters = filters or {}
    stmt = select(Item).where(Item.status.in_(PUBLIC_SEARCH_STATUSES))  # type: ignore[attr-defined]
    if filters.get("category"):
        stmt = stmt.where(Item.category == filters["category"])

    allowed_locs: set[int] | None = None
    if filters.get("location_id") is not None:
        allowed_locs = get_location_subtree_ids(db, int(filters["location_id"]))

    found_from = _to_utc(datetime.fromisoformat(filters["found_from"])) if isinstance(filters.get("found_from"), str) and filters.get("found_from") else _to_utc(filters.get("found_from"))
    found_to = _to_utc(datetime.fromisoformat(filters["found_to"])) if isinstance(filters.get("found_to"), str) and filters.get("found_to") else _to_utc(filters.get("found_to"))
    filter_color = filters.get("color")

    raw_items = db.exec(stmt.order_by(Item.created_at.desc())).all()  # type: ignore[attr-defined]
    candidates: list[Item] = []
    for it in raw_items:
        if allowed_locs is not None and (it.location_id is None or it.location_id not in allowed_locs):
            continue
        it_found = _to_utc(it.found_at)
        if found_from is not None and (it_found is None or it_found < found_from):
            continue
        if found_to is not None and (it_found is None or it_found > found_to):
            continue
        if filter_color and filter_color not in (it.colors or []):
            continue
        candidates.append(it)

    if not candidates:
        return []

    cand_map = {it.id: it for it in candidates}
    cand_ids = set(cand_map.keys())

    # 1. CLIP semantic similarity (0.5 * mean + 0.5 * max view)
    q_vec: np.ndarray | None = None
    if query_image_vec is not None:
        q_vec = np.asarray(query_image_vec, dtype=np.float32).reshape(-1)
        q_norm = float(np.linalg.norm(q_vec)) + 1e-8
        q_vec = q_vec / q_norm
    elif query_text and query_text.strip():
        embedder = get_embedder()
        q_vec = embedder.encode_text([query_text.strip()])[0]

    clip_scores: dict[str, float] = {iid: 0.0 for iid in cand_ids}
    if q_vec is not None:
        emb_rows = db.exec(
            select(ItemEmbedding).where(ItemEmbedding.item_id.in_(list(cand_ids)))  # type: ignore[attr-defined]
        ).all()
        by_item_mean: dict[str, float] = {}
        by_item_max: dict[str, float] = {}
        for row in emb_rows:
            v = blob_to_vec(row.vec_blob)
            if len(v) != len(q_vec):
                continue
            sim = float(np.dot(q_vec, v))
            if row.kind == "mean":
                by_item_mean[row.item_id] = sim
            else:
                prev = by_item_max.get(row.item_id, -1.0)
                if sim > prev:
                    by_item_max[row.item_id] = sim
        for iid in cand_ids:
            m_sim = by_item_mean.get(iid, by_item_max.get(iid, 0.0))
            v_sim = by_item_max.get(iid, m_sim)
            clip_scores[iid] = max(0.0, 0.5 * m_sim + 0.5 * v_sim)

    # 2. Dual SQLite FTS5 lexical score (unicode61 CJK bigram/unigram + trigram substring)
    fts_scores: dict[str, float] = {iid: 0.0 for iid in cand_ids}
    if query_text and query_text.strip():
        match_expr = _build_safe_fts_match(query_text)
        if match_expr:
            try:
                rows = db.execute(
                    text("SELECT item_id, bm25(item_fts) AS rank FROM item_fts WHERE item_fts MATCH :q ORDER BY rank LIMIT 200"),
                    {"q": match_expr},
                ).fetchall()
                for idx, (iid, _) in enumerate(rows):
                    if iid in cand_ids:
                        fts_scores[iid] = max(fts_scores[iid], 1.0 / float(idx + 1))
            except Exception:
                pass
        # Trigram exact >=3 char substring boost
        clean_chunks = re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{3,}", query_text)
        for chunk in clean_chunks[:4]:
            try:
                rows = db.execute(
                    text("SELECT item_id FROM item_fts_trigram WHERE item_fts_trigram MATCH :q LIMIT 100"),
                    {"q": f'"{chunk}"'},
                ).fetchall()
                for (iid,) in rows:
                    if iid in cand_ids:
                        fts_scores[iid] += 0.65
            except Exception:
                pass

    # 3. Structured attribute cues score & query-coverage ratio
    cues = parse_query_cues(query_text)
    if query_image_colors:
        for col in query_image_colors:
            if col not in cues["colors"]:
                cues["colors"].append(col)

    expected_cue_w = (
        (3.5 if cues["subcategories"] else 0.0)
        + (2.0 if cues["categories"] else 0.0)
        + 2.2 * len(cues["colors"])
        + (1.6 if cues["materials"] else 0.0)
        + 1.8 * len(cues["terms"])
    )

    attr_scores: dict[str, float] = {iid: 0.0 for iid in cand_ids}
    cue_match_scores: dict[str, float] = {iid: 0.0 for iid in cand_ids}
    q_lower = (query_text or "").lower()
    for it in candidates:
        s = 0.0
        cue_hit = 0.0
        if it.subcategory and it.subcategory in cues["subcategories"]:
            s += 3.5
            cue_hit += 3.5
        if it.category and it.category in cues["categories"]:
            s += 2.0
            cue_hit += 2.0
        for col in cues["colors"]:
            if col in (it.colors or []):
                s += 2.2
                cue_hit += 2.2
        if it.material and it.material in cues["materials"]:
            s += 1.6
            cue_hit += 1.6
        if not it.is_sensitive:
            if it.brand_text and it.brand_text.lower() in q_lower:
                s += 3.0
                cue_hit += 1.8
            for t in cues["terms"]:
                if (it.brand_text and t in it.brand_text.lower()) or any(t in tg.lower() for tg in (it.tags or [])):
                    s += 1.8
                    cue_hit += 1.8
            if it.caption:
                for ch in re.findall(r"[\u4e00-\u9fff]{2}", query_text or ""):
                    if ch in it.caption:
                        s += 0.7
        for tg in it.tags or []:
            if tg and tg in (query_text or ""):
                s += 1.2
        attr_scores[it.id] = s
        cue_match_scores[it.id] = min(1.0, cue_hit / expected_cue_w) if expected_cue_w > 0 else min(1.0, s / 2.4)

    # No query text and no image -> newest first (neutral internal weight; API omits % badge)
    if q_vec is None and not (query_text and query_text.strip()):
        return [(it, 0.75) for it in candidates]

    # Combine via RRF for ranking order, and compute calibrated query-grounded similarity %
    k_rrf = 30.0
    clip_order = sorted(cand_ids, key=lambda x: clip_scores[x], reverse=True)
    fts_order = [iid for iid in sorted(cand_ids, key=lambda x: fts_scores[x], reverse=True) if fts_scores[iid] > 0.0]
    attr_order = [iid for iid in sorted(cand_ids, key=lambda x: attr_scores[x], reverse=True) if attr_scores[iid] > 0.0]

    rrf: dict[str, float] = {iid: 0.0 for iid in cand_ids}
    w_clip = 1.6 if query_image_vec is not None else 1.35
    w_fts = 1.15
    w_attr = 1.25

    for rank, iid in enumerate(clip_order, start=1):
        rrf[iid] += w_clip / (k_rrf + rank)
    for rank, iid in enumerate(fts_order, start=1):
        rrf[iid] += w_fts / (k_rrf + rank)
    for rank, iid in enumerate(attr_order, start=1):
        rrf[iid] += w_attr / (k_rrf + rank)

    ranked_ids = sorted(cand_ids, key=lambda x: (rrf[x], cue_match_scores[x], clip_scores[x], attr_scores[x]), reverse=True)
    out: list[tuple[Item, float]] = []
    for iid in ranked_ids:
        raw_clip = clip_scores[iid]
        if query_image_vec is not None:
            clip_rel = float(np.clip((raw_clip - 0.35) / 0.55, 0.0, 1.0))
        else:
            clip_rel = float(np.clip((raw_clip - 0.14) / 0.24, 0.0, 1.0))
        fts_rel = min(1.0, fts_scores[iid])
        attr_rel = cue_match_scores[iid]

        if query_image_vec is not None:
            sim = 0.65 * clip_rel + 0.20 * attr_rel + 0.15 * fts_rel
        elif expected_cue_w > 0:
            sim = 0.50 * attr_rel + 0.25 * fts_rel + 0.25 * clip_rel
        else:
            sim = 0.45 * clip_rel + 0.35 * fts_rel + 0.20 * attr_rel

        norm_score = float(np.clip(sim, 0.05, 0.99))
        out.append((cand_map[iid], round(norm_score, 4)))
    return out
