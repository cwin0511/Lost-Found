from __future__ import annotations

import math
from typing import Any

from sqlmodel import Session, select

from app.models import Item, Location

SKIP_LABEL = "不確定"

ATTR_DEFS: list[tuple[str, str]] = [
    ("category", "這件物品屬於哪一大類？"),
    ("subcategory", "物品種類最接近哪一項？"),
    ("primary_color", "主要外觀顏色最接近哪一種？"),
    ("secondary_color", "是否有明顯的第二配色？"),
    ("material", "外觀主要材質是什麼？"),
    ("feature_tag", "外觀或品牌最接近哪個特徵？"),
    ("size_bucket", "物品大約的尺寸大小？"),
    ("has_logo", "外觀是否有顯著品牌標誌或印字？"),
    ("has_charm", "物品上是否附掛吊飾、掛繩或鑰匙圈？"),
    ("location_area", "較可能在哪個區域拾獲？"),
]

_GENERIC_TAGS = {
    "分類待確認",
    "具體類型待確認",
    "其他",
    "日常用品",
}


def load_location_names(db: Session) -> dict[int, str]:
    rows = db.exec(select(Location)).all()
    by_id = {loc.id: loc for loc in rows if loc.id is not None}
    out: dict[int, str] = {}
    for lid, loc in by_id.items():
        if loc.parent_id and loc.parent_id in by_id:
            out[lid] = f"{by_id[loc.parent_id].name} {loc.name}"
        else:
            out[lid] = loc.name
    return out


def item_attr_value(item: Item, attr: str, loc_names: dict[int, str]) -> str | None:
    if attr == "category":
        return item.category
    if attr == "subcategory":
        return item.subcategory
    if attr == "primary_color":
        return item.colors[0] if item.colors else None
    if attr == "secondary_color":
        return item.colors[1] if item.colors and len(item.colors) > 1 else "無明顯配色"
    if attr == "material":
        return item.material
    if attr == "feature_tag":
        if not item.is_sensitive and item.brand_text:
            return item.brand_text
        skip = {item.category, item.subcategory, item.material, *(item.colors or []), *_GENERIC_TAGS}
        for tg in item.tags or []:
            t = (tg or "").strip()
            if 2 <= len(t) <= 10 and t not in skip:
                return t
        return None
    if attr == "size_bucket":
        if not item.dims_cm:
            return None
        max_dim = float(max(item.dims_cm.values()))
        if max_dim < 15.0:
            return "小型（<15cm）"
        if max_dim <= 35.0:
            return "中型（15–35cm）"
        return "大型（>35cm）"
    if attr == "has_logo":
        if item.has_logo is None:
            return None
        return "是" if item.has_logo else "否"
    if attr == "has_charm":
        if item.has_charm is None:
            return None
        return "是" if item.has_charm else "否"
    if attr == "location_area":
        if item.location_id is None:
            return None
        return loc_names.get(item.location_id)
    return None


def select_next_question(
    candidates: list[tuple[Item, float]],
    asked_attrs: list[str],
    loc_names: dict[int, str],
    stop_count: int = 1,
    known_attrs: set[str] | None = None,
    query_text: str | None = None,
) -> dict[str, Any] | None:
    """依候選集加權分數挑選資訊熵最大且尚未由查詢確認的屬性。"""
    if len(candidates) <= stop_count:
        return None

    total_w = sum(max(1e-6, sc) for _, sc in candidates)
    asked_set = set(asked_attrs) | (known_attrs or set())

    best_attr: str | None = None
    best_prompt: str = ""
    best_entropy: float = 0.0
    best_options: list[str] = []

    for attr, prompt in ATTR_DEFS:
        if attr in asked_set:
            continue
        dist: dict[str, float] = {}
        known_w = 0.0
        for item, sc in candidates:
            val = item_attr_value(item, attr, loc_names)
            if not val:
                continue
            w = max(1e-6, sc)
            dist[val] = dist.get(val, 0.0) + w
            known_w += w

        if len(dist) < 2 or known_w < 0.25 * total_w:
            continue

        # Normalize probabilities over known items, multiply by known ratio so mostly-populated attrs win
        entropy = 0.0
        for val_w in dist.values():
            p = val_w / known_w
            if p > 1e-9:
                entropy -= p * math.log2(p)
        info_gain = entropy * (known_w / total_w)

        # Pick top distinct options sorted by probability
        opts = [k for k, _ in sorted(dist.items(), key=lambda kv: kv[1], reverse=True)[:6]]
        if len(opts) < 2:
            continue

        if info_gain > best_entropy:
            best_entropy = info_gain
            best_attr = attr
            best_prompt = prompt
            best_options = opts

    if best_attr is None or best_entropy < 0.12:
        return None

    topic = (query_text or "").strip()[:12]
    prompt_text = best_prompt
    if topic and best_attr in {"primary_color", "subcategory", "material", "feature_tag", "location_area"}:
        prompt_text = f"您找的「{topic}」，{best_prompt}"

    return {
        "attribute": best_attr,
        "question": prompt_text,
        "options": [*best_options, SKIP_LABEL],
        "remaining_count": len(candidates),
    }


def apply_answer_reweight(
    scores: dict[str, float],
    items_by_id: dict[str, Item],
    loc_names: dict[int, str],
    attr: str,
    answer: str,
) -> dict[str, float]:
    """軟性重加權（絕不硬刪除候選，不符者分數調降後自動退入其他可能）。"""
    if answer == SKIP_LABEL:
        return dict(scores)

    updated: dict[str, float] = {}
    for iid, old_score in scores.items():
        item = items_by_id.get(iid)
        if item is None:
            continue
        if attr == "feature_tag":
            matches = (not item.is_sensitive and item.brand_text == answer) or (answer in (item.tags or []))
            mult = 1.35 if matches else 0.25
        else:
            val = item_attr_value(item, attr, loc_names)
            if val == answer:
                mult = 1.35
            elif val is None:
                mult = 0.85
            else:
                mult = 0.20
        updated[iid] = min(0.99, round(old_score * mult, 6))
    return updated


def partition_candidates(
    scores: dict[str, float],
    items_by_id: dict[str, Item],
    primary_ratio_cutoff: float = 0.42,
) -> tuple[list[tuple[Item, float]], list[tuple[Item, float]]]:
    """依目前權重排序並切分『主要符合』與『其他可能』清單，保留與查詢對齊的真實相似度。"""
    ranked_ids = sorted(
        [iid for iid in scores.keys() if iid in items_by_id],
        key=lambda iid: scores[iid],
        reverse=True,
    )
    if not ranked_ids:
        return [], []
    top_s = max(scores[ranked_ids[0]], 1e-6)
    primary: list[tuple[Item, float]] = []
    other: list[tuple[Item, float]] = []
    for iid in ranked_ids:
        sc = scores[iid]
        display_sim = min(0.99, max(0.01, round(sc, 4)))
        if sc >= top_s * primary_ratio_cutoff and len(primary) < 30:
            primary.append((items_by_id[iid], display_sim))
        else:
            other.append((items_by_id[iid], display_sim))
    return primary, other
