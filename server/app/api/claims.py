from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.db import get_session
from app.models import AuditLog, Claim, Item, User, utcnow
from app.security import current_user, require_admin
from app.ws import create_and_push_notification, notify_all_admins

router = APIRouter(prefix="/api/claims", tags=["claims"])


class ClaimCreate(BaseModel):
    item_id: str
    answers: dict[str, Any] = Field(default_factory=dict)


class ClaimReview(BaseModel):
    decision: Literal["approved", "rejected"]
    admin_note: str | None = None


def _serialize_claim(c: Claim, item: Item | None, claimant: User | None = None) -> dict[str, Any]:
    return {
        "id": c.id,
        "item_id": c.item_id,
        "user_id": c.user_id,
        "claimant_name": claimant.display_name if claimant else None,
        "answers": c.answers,
        "status": c.status,
        "admin_note": c.admin_note,
        "created_at": c.created_at.isoformat(),
        "item_category": item.category if item else None,
        "item_subcategory": item.subcategory if item else None,
        "item_status": item.status if item else None,
    }


@router.post("", status_code=status.HTTP_201_CREATED)
def submit_claim(
    body: ClaimCreate,
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    item = db.get(Item, body.item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到物品")
    if item.status != "available":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="該物品目前已進入認領審核或已領回")

    existing = db.exec(
        select(Claim).where(
            Claim.item_id == item.id,
            Claim.user_id == user.id,
            Claim.status == "pending",
        )
    ).first()
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="您已提交過此物品的認領申請")

    claim = Claim(
        item_id=item.id,
        user_id=user.id,  # type: ignore[arg-type]
        answers=body.answers,
        status="pending",
    )
    item.status = "claim_pending"
    item.updated_at = utcnow()
    db.add(claim)
    db.add(item)
    db.commit()
    db.refresh(claim)

    label = item.subcategory or item.category or "失物"
    notify_all_admins(
        db,
        "claim_new",
        "收到新的認領申請",
        f"{user.display_name} 申請認領「{label}」，請至後台核對驗證問題。",
        {"claim_id": claim.id, "item_id": item.id},
    )
    return _serialize_claim(claim, item, user)


@router.get("")
def list_claims(
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    stmt = select(Claim).order_by(Claim.created_at.desc())  # type: ignore[attr-defined]
    if user.role != "admin":
        stmt = stmt.where(Claim.user_id == user.id)
    rows = db.exec(stmt).all()
    out = []
    for c in rows:
        it = db.get(Item, c.item_id)
        u = db.get(User, c.user_id)
        out.append(_serialize_claim(c, it, u))
    return {"claims": out}


@router.post("/{claim_id}/review")
def review_claim(
    claim_id: int,
    body: ClaimReview,
    request: Request,
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[Session, Depends(get_session)],
):
    claim = db.get(Claim, claim_id)
    if claim is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到認領申請")
    if claim.status != "pending":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="此申請已審核完成")

    item = db.get(Item, claim.item_id)
    claim.status = body.decision
    claim.admin_note = body.admin_note
    db.add(claim)

    if item is not None:
        if body.decision == "approved":
            item.status = "returned"
        else:
            other_pending = db.exec(
                select(Claim).where(
                    Claim.item_id == item.id,
                    Claim.id != claim.id,
                    Claim.status == "pending",
                )
            ).first()
            item.status = "claim_pending" if other_pending is not None else "available"
        item.updated_at = utcnow()
        db.add(item)

    db.add(
        AuditLog(
            user_id=admin.id,
            action=f"claim_{body.decision}",
            target=f"claim:{claim.id}/item:{claim.item_id}",
            ip=request.client.host if request.client else None,
        )
    )
    db.commit()
    db.refresh(claim)

    label = (item.subcategory or item.category or "拾獲物品") if item else "拾獲物品"
    if body.decision == "approved":
        title = "認領申請已核准"
        msg = f"您申請認領的「{label}」已通過審核，請攜帶證件前往服務櫃台核對領回。"
        if item and item.storage_slot:
            msg += f"（存放編號：{item.storage_slot}）"
    else:
        title = "認領申請未通過"
        msg = f"很抱歉，「{label}」認領驗證未通過{f'：{body.admin_note}' if body.admin_note else '，如有疑問請洽管理員'}。"

    create_and_push_notification(
        db,
        claim.user_id,
        "claim_status",
        title,
        msg,
        {"claim_id": claim.id, "item_id": claim.item_id, "decision": body.decision},
    )
    return _serialize_claim(claim, item, db.get(User, claim.user_id))
