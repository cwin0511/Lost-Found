from __future__ import annotations

from datetime import datetime
from io import BytesIO
import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
import numpy as np
from PIL import Image, UnidentifiedImageError
from sqlmodel import Session, select

from app.db import get_session
from app.models import LostReport, User
from app.search.embeddings import get_embedder, vec_to_blob
from app.search.matching import match_lost_report_to_items
from app.security import current_user
from app.worker.features import extract_dominant_colors
from app.worker.segment import clean_foreground_mask, get_rembg_session

router = APIRouter(prefix="/api/lost-reports", tags=["lost-reports"])


def _parse_opt_dt(val: str | None) -> datetime | None:
    if not val or not val.strip():
        return None
    return datetime.fromisoformat(val.strip())


def _serialize_report(rep: LostReport) -> dict[str, Any]:
    return {
        "id": rep.id,
        "user_id": rep.user_id,
        "description": rep.description,
        "category": rep.category,
        "colors": rep.colors,
        "matched_item_ids": rep.matched_item_ids,
        "time_from": rep.time_from.isoformat() if rep.time_from else None,
        "time_to": rep.time_to.isoformat() if rep.time_to else None,
        "location_id": rep.location_id,
        "status": rep.status,
        "created_at": rep.created_at.isoformat(),
    }


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_lost_report(
    request: Request,
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    ctype = (request.headers.get("content-type") or "").lower()
    description = ""
    category: str | None = None
    colors: list[str] = []
    time_from: datetime | None = None
    time_to: datetime | None = None
    location_id: int | None = None
    image_vec_blob: bytes | None = None

    if "multipart/form-data" in ctype:
        form = await request.form()
        description = str(form.get("description") or "").strip()
        cat_v = form.get("category")
        category = str(cat_v).strip() if cat_v else None
        cols_raw = form.get("colors")
        if cols_raw:
            try:
                colors = list(json.loads(str(cols_raw)))
            except Exception:
                colors = [c.strip() for c in str(cols_raw).split(",") if c.strip()]
        time_from = _parse_opt_dt(str(form.get("time_from") or ""))
        time_to = _parse_opt_dt(str(form.get("time_to") or ""))
        loc_v = form.get("location_id")
        location_id = int(str(loc_v)) if loc_v and str(loc_v).strip() else None

        file = form.get("file")
        if file is not None and hasattr(file, "read"):
            raw = await file.read()
            if raw:
                try:
                    with Image.open(BytesIO(raw)) as im:
                        rgb_pil = im.convert("RGB")
                except (UnidentifiedImageError, OSError) as exc:
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="無效的圖片格式") from exc
                rgb = np.asarray(rgb_pil, dtype=np.uint8)
                fg_pil = rgb_pil
                mask = np.full(rgb.shape[:2], 255, dtype=np.uint8)
                try:
                    from rembg import remove

                    rgba = np.asarray(remove(rgb_pil, session=get_rembg_session()), dtype=np.uint8)
                    if rgba.ndim == 3 and rgba.shape[2] == 4:
                        mask = clean_foreground_mask(rgba[:, :, 3])
                        arr = rgb.copy()
                        arr[mask < 128] = 245
                        fg_pil = Image.fromarray(arr, mode="RGB")
                except Exception:
                    pass
                if not colors:
                    colors = extract_dominant_colors([rgb], [mask], top_k=2)
                vec = get_embedder().encode_images([fg_pil])[0]
                image_vec_blob = vec_to_blob(vec)
    else:
        payload = await request.json()
        description = str(payload.get("description") or "").strip()
        category = payload.get("category")
        colors = list(payload.get("colors") or [])
        time_from = _parse_opt_dt(payload.get("time_from"))
        time_to = _parse_opt_dt(payload.get("time_to"))
        location_id = payload.get("location_id")

    if not description:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="請填寫遺失物品描述")

    rep = LostReport(
        user_id=user.id,  # type: ignore[arg-type]
        description=description,
        category=category,
        colors=colors,
        image_vec_blob=image_vec_blob,
        time_from=time_from,
        time_to=time_to,
        location_id=location_id,
        status="open",
    )
    db.add(rep)
    db.commit()
    db.refresh(rep)

    match_lost_report_to_items(db, rep)
    db.refresh(rep)
    return _serialize_report(rep)


@router.get("")
def list_lost_reports(
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    stmt = select(LostReport).order_by(LostReport.created_at.desc())  # type: ignore[attr-defined]
    if user.role != "admin":
        stmt = stmt.where(LostReport.user_id == user.id)
    rows = db.exec(stmt).all()
    return {"lost_reports": [_serialize_report(r) for r in rows]}


@router.post("/{report_id}/close")
def close_lost_report(
    report_id: int,
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    rep = db.get(LostReport, report_id)
    if rep is None or (rep.user_id != user.id and user.role != "admin"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到遺失登記")
    rep.status = "closed"
    db.add(rep)
    db.commit()
    db.refresh(rep)
    return _serialize_report(rep)
