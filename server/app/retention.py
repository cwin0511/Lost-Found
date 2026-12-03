from __future__ import annotations

from datetime import datetime, timedelta, timezone
from sqlmodel import Session, select

from app.models import AuditLog, Item, Notification, utcnow
from app.ws import notify_all_admins


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def run_retention_sweep(db: Session, now: datetime | None = None) -> dict[str, int]:
    """每日保管期限檢查：超過 180 天標記 expired；173–180 天發出到期前 7 天管理員提醒。"""
    cur = _to_utc(now) or utcnow()
    cutoff_expired = cur - timedelta(days=180)
    cutoff_warn = cur - timedelta(days=173)

    items = db.exec(select(Item).where(Item.status == "available")).all()
    expired_count = 0
    warned_count = 0

    existing_notifs = db.exec(
        select(Notification).where(Notification.type == "expiry_warning")
    ).all()
    warned_ids = {
        str(n.payload.get("item_id"))
        for n in existing_notifs
        if isinstance(n.payload, dict) and n.payload.get("item_id")
    }

    for it in items:
        ref_dt = _to_utc(it.found_at) or _to_utc(it.created_at)
        if ref_dt is None:
            continue
        if ref_dt <= cutoff_expired:
            it.status = "expired"
            it.updated_at = cur
            db.add(it)
            db.add(AuditLog(user_id=None, action="item_expired_180d", target=it.id))
            expired_count += 1
        elif ref_dt <= cutoff_warn and it.id not in warned_ids:
            label = it.subcategory or it.category or "拾獲物品"
            notify_all_admins(
                db,
                "expiry_warning",
                "物品即將屆滿 6 個月保管期限",
                f"「{label}」（編號 {it.id[:8]}）將於 7 天內到期，請於管理後台確認處理方式。",
                {"item_id": it.id},
            )
            warned_ids.add(it.id)
            warned_count += 1

    if expired_count > 0:
        db.commit()
    return {"expired": expired_count, "warned": warned_count}
