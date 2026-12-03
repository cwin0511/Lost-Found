from __future__ import annotations

from datetime import datetime, timedelta, timezone
import numpy as np
from sqlmodel import Session, select

from app.models import Item, ItemEmbedding, LostReport
from app.search.embeddings import blob_to_vec, get_embedder
from app.search.engine import get_location_subtree_ids, parse_query_cues
from app.ws import create_and_push_notification


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _compute_pair_score(
    db: Session,
    report: LostReport,
    item: Item,
    q_vec: np.ndarray,
    cues: dict,
) -> float:
    emb_rows = db.exec(select(ItemEmbedding).where(ItemEmbedding.item_id == item.id)).all()
    if emb_rows:
        sims = [float(np.dot(q_vec, blob_to_vec(r.vec_blob))) for r in emb_rows if len(blob_to_vec(r.vec_blob)) == len(q_vec)]
        clip_sim = max(sims) if sims else 0.0
    else:
        clip_sim = 0.0

    # Time plausibility (with +/- 24h tolerance)
    time_bonus = 0.0
    it_found = _to_utc(item.found_at)
    t_from = _to_utc(report.time_from)
    t_to = _to_utc(report.time_to)
    if it_found is not None and (t_from is not None or t_to is not None):
        if (t_from is None or it_found >= t_from - timedelta(hours=24)) and (
            t_to is None or it_found <= t_to + timedelta(hours=24)
        ):
            time_bonus = 0.12
        else:
            time_bonus = -0.15

    # Location plausibility
    loc_bonus = 0.0
    if report.location_id is not None and item.location_id is not None:
        subtree = get_location_subtree_ids(db, report.location_id)
        if item.location_id in subtree:
            loc_bonus = 0.14

    # Attribute overlap (category, colors, material, description keywords)
    attr_bonus = 0.0
    rep_cat = report.category or (cues["categories"][0] if cues["categories"] else None)
    if rep_cat and item.category == rep_cat:
        attr_bonus += 0.18
    rep_colors = list(report.colors or []) + [c for c in cues["colors"] if c not in (report.colors or [])]
    if rep_colors and item.colors:
        if any(c in item.colors for c in rep_colors):
            attr_bonus += 0.16
    if item.subcategory and item.subcategory in (report.description or ""):
        attr_bonus += 0.18
    if item.material and item.material in cues.get("materials", []):
        attr_bonus += 0.10

    return float(np.clip(clip_sim + time_bonus + loc_bonus + attr_bonus, 0.0, 1.0))


def _report_query_vec(report: LostReport) -> np.ndarray:
    if report.image_vec_blob:
        return blob_to_vec(report.image_vec_blob)
    embedder = get_embedder()
    return embedder.encode_text([report.description])[0]


def match_lost_report_to_items(
    db: Session,
    report: LostReport,
    threshold: float = 0.42,
) -> list[str]:
    """建立遺失登記時，反向比對現有待認領物品並推播相符通知給失主。"""
    q_vec = _report_query_vec(report)
    cues = parse_query_cues(report.description)
    items = db.exec(select(Item).where(Item.status == "available")).all()
    matched: list[tuple[str, float]] = []
    for it in items:
        sc = _compute_pair_score(db, report, it, q_vec, cues)
        if sc >= threshold:
            matched.append((it.id, sc))
    matched.sort(key=lambda x: x[1], reverse=True)
    matched_ids = [m[0] for m in matched[:5]]

    if matched_ids:
        existing = list(report.matched_item_ids or [])
        new_ids = [iid for iid in matched_ids if iid not in existing]
        report.matched_item_ids = list(dict.fromkeys(existing + matched_ids))
        db.add(report)
        db.commit()
        for iid in new_ids:
            it = db.get(Item, iid)
            label = (it.subcategory or it.category or "拾獲物品") if it else "拾獲物品"
            create_and_push_notification(
                db,
                report.user_id,
                "lost_match",
                "發現疑似符合您遺失登記的物品",
                f"系統比對到一件「{label}」，請點擊查看 3D 模型確認是否為您的失物。",
                {"item_id": iid, "lost_report_id": report.id},
            )
    return matched_ids


def match_item_to_lost_reports(
    db: Session,
    item: Item,
    threshold: float = 0.42,
) -> list[int]:
    """新物品處理就緒上架時，比對所有未結案遺失登記並即時推播給失主。"""
    if item.status != "available":
        return []
    open_reports = db.exec(select(LostReport).where(LostReport.status == "open")).all()
    notified_reports: list[int] = []
    for rep in open_reports:
        q_vec = _report_query_vec(rep)
        cues = parse_query_cues(rep.description)
        sc = _compute_pair_score(db, rep, item, q_vec, cues)
        if sc >= threshold and rep.id is not None:
            existing = list(rep.matched_item_ids or [])
            if item.id not in existing:
                rep.matched_item_ids = existing + [item.id]
                db.add(rep)
                db.commit()
                label = item.subcategory or item.category or "拾獲物品"
                create_and_push_notification(
                    db,
                    rep.user_id,
                    "lost_match",
                    "最新拾獲物疑似與您的遺失登記相符",
                    f"新歸檔物品「{label}」外觀與描述特徵接近，請開啟 App 查看 3D 預覽。",
                    {"item_id": item.id, "lost_report_id": rep.id},
                )
            notified_reports.append(rep.id)
    return notified_reports
