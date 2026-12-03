from __future__ import annotations

from io import BytesIO
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
import numpy as np
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel
from sqlmodel import Session

from app.api.items import _serialize_item
from app.db import get_session
from app.models import Item, SearchSession, User, utcnow
from app.search.embeddings import get_embedder
from app.search.engine import PUBLIC_SEARCH_STATUSES, rank_items_hybrid
from app.search.narrowing import (
    apply_answer_reweight,
    load_location_names,
    partition_candidates,
    select_next_question,
)
from app.security import current_user
from app.worker.features import extract_dominant_colors
from app.worker.segment import clean_foreground_mask, get_rembg_session

router = APIRouter(prefix="/api/search", tags=["search"])


class SearchRequest(BaseModel):
    query: str | None = None
    category: str | None = None
    color: str | None = None
    location_id: int | None = None
    found_from: str | None = None
    found_to: str | None = None


class AnswerRequest(BaseModel):
    attribute: str
    answer: str


def _serialize_ranked(
    pairs: list[tuple[Item, float]],
    is_admin: bool,
    loc_names: dict[int, str],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for it, sim in pairs:
        d = _serialize_item(it, is_admin)
        d["similarity"] = round(float(sim), 4)
        d["location_name"] = loc_names.get(it.location_id, "") if it.location_id is not None else ""
        out.append(d)
    return out


def _start_search_session(
    db: Session,
    user: User,
    query_text: str | None,
    filters: dict[str, Any],
    ranked: list[tuple[Item, float]],
) -> dict[str, Any]:
    loc_names = load_location_names(db)
    scores_map = {it.id: float(sc) for it, sc in ranked}
    items_by_id = {it.id: it for it, _ in ranked}
    sess = SearchSession(
        user_id=user.id,  # type: ignore[arg-type]
        query_text=query_text,
        filters_json=filters,
        scores_json=scores_map,
        asked_attrs=[],
        history_json=[],
    )
    db.add(sess)
    db.commit()
    db.refresh(sess)

    primary, other = partition_candidates(scores_map, items_by_id)
    next_q = select_next_question(primary, [], loc_names, stop_count=5)
    is_admin = user.role == "admin"
    return {
        "session_id": sess.id,
        "items": _serialize_ranked(primary, is_admin, loc_names),
        "other_possible": _serialize_ranked(other, is_admin, loc_names),
        "next_question": next_q,
        "total_candidates": len(ranked),
        "can_back": False,
    }


@router.post("")
def search_items(
    body: SearchRequest,
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    filters = {
        "category": body.category,
        "color": body.color,
        "location_id": body.location_id,
        "found_from": body.found_from,
        "found_to": body.found_to,
    }
    ranked = rank_items_hybrid(db, query_text=body.query, filters=filters)
    return _start_search_session(db, user, body.query, filters, ranked)


@router.post("/image")
async def search_by_image(
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
    file: UploadFile = File(...),
    query: str | None = Form(default=None),
    category: str | None = Form(default=None),
    location_id: int | None = Form(default=None),
    found_from: str | None = Form(default=None),
    found_to: str | None = Form(default=None),
):
    raw = await file.read(12 * 1024 * 1024 + 1)
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="圖片超過 12 MB 上限")
    try:
        with Image.open(BytesIO(raw)) as im:
            rgb_pil = im.convert("RGB")
    except (UnidentifiedImageError, OSError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="無效的圖片格式") from exc

    rgb = np.asarray(rgb_pil, dtype=np.uint8)
    mask = np.full(rgb.shape[:2], 255, dtype=np.uint8)
    fg_pil = rgb_pil
    try:
        from rembg import remove

        rgba = np.asarray(remove(rgb_pil, session=get_rembg_session()), dtype=np.uint8)
        if rgba.ndim == 3 and rgba.shape[2] == 4:
            mask = clean_foreground_mask(rgba[:, :, 3])
            fg_arr = rgb.copy()
            fg_arr[mask < 128] = 245
            fg_pil = Image.fromarray(fg_arr, mode="RGB")
    except Exception:
        pass

    colors = extract_dominant_colors([rgb], [mask], top_k=2)
    q_vec = get_embedder().encode_images([fg_pil])[0]

    filters = {
        "category": category,
        "location_id": location_id,
        "found_from": found_from,
        "found_to": found_to,
    }
    ranked = rank_items_hybrid(
        db,
        query_text=query,
        filters=filters,
        query_image_vec=q_vec,
        query_image_colors=colors,
    )
    return _start_search_session(db, user, query or "[以圖搜圖]", filters, ranked)


def _load_session_items(db: Session, scores_json: dict[str, float]) -> dict[str, Item]:
    out: dict[str, Item] = {}
    for iid in scores_json.keys():
        it = db.get(Item, iid)
        if it is not None and it.status in PUBLIC_SEARCH_STATUSES:
            out[iid] = it
    return out


@router.post("/{session_id}/answer")
def answer_narrowing(
    session_id: str,
    body: AnswerRequest,
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    sess = db.get(SearchSession, session_id)
    if sess is None or (sess.user_id != user.id and user.role != "admin"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到搜尋工作階段")

    history = list(sess.history_json or [])
    history.append(
        {
            "scores_json": dict(sess.scores_json or {}),
            "asked_attrs": list(sess.asked_attrs or []),
        }
    )

    items_by_id = _load_session_items(db, sess.scores_json or {})
    loc_names = load_location_names(db)
    new_scores = apply_answer_reweight(
        sess.scores_json or {},
        items_by_id,
        loc_names,
        body.attribute,
        body.answer,
    )
    asked = list(sess.asked_attrs or [])
    if body.attribute not in asked:
        asked.append(body.attribute)

    sess.scores_json = new_scores
    sess.asked_attrs = asked
    sess.history_json = history
    sess.updated_at = utcnow()
    db.add(sess)
    db.commit()
    db.refresh(sess)

    primary, other = partition_candidates(new_scores, items_by_id)
    next_q = select_next_question(primary, asked, loc_names, stop_count=5)
    is_admin = user.role == "admin"
    return {
        "session_id": sess.id,
        "items": _serialize_ranked(primary, is_admin, loc_names),
        "other_possible": _serialize_ranked(other, is_admin, loc_names),
        "next_question": next_q,
        "total_candidates": len(primary) + len(other),
        "can_back": len(history) > 0,
    }


@router.post("/{session_id}/back")
def back_narrowing(
    session_id: str,
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    sess = db.get(SearchSession, session_id)
    if sess is None or (sess.user_id != user.id and user.role != "admin"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到搜尋工作階段")

    history = list(sess.history_json or [])
    if not history:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="已經是第一題")

    prev = history.pop()
    sess.scores_json = dict(prev["scores_json"])
    sess.asked_attrs = list(prev["asked_attrs"])
    sess.history_json = history
    sess.updated_at = utcnow()
    db.add(sess)
    db.commit()
    db.refresh(sess)

    items_by_id = _load_session_items(db, sess.scores_json or {})
    loc_names = load_location_names(db)
    primary, other = partition_candidates(sess.scores_json or {}, items_by_id)
    next_q = select_next_question(primary, sess.asked_attrs or [], loc_names, stop_count=5)
    is_admin = user.role == "admin"
    return {
        "session_id": sess.id,
        "items": _serialize_ranked(primary, is_admin, loc_names),
        "other_possible": _serialize_ranked(other, is_admin, loc_names),
        "next_question": next_q,
        "total_candidates": len(primary) + len(other),
        "can_back": len(history) > 0,
    }
