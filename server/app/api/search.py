from __future__ import annotations

from io import BytesIO
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel
from sqlmodel import Session

from app.ai_provider import expand_search_query
from app.api.items import _serialize_item
from app.db import get_session
from app.models import Item, SearchSession, User, utcnow
from app.search.embeddings import get_embedder
from app.search.engine import PUBLIC_SEARCH_STATUSES, parse_query_cues, rank_items_hybrid
from app.search.narrowing import (
    apply_answer_reweight,
    load_location_names,
    partition_candidates,
    select_next_question,
)
from app.security import current_user
from app.worker.features import extract_dominant_colors, extract_keywords_from_image
from app.worker.segment import clean_foreground_mask, get_rembg_session

router = APIRouter(prefix="/api/search", tags=["search"])
logger = logging.getLogger(__name__)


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
    show_similarity: bool = True,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for it, sim in pairs:
        d = _serialize_item(it, is_admin)
        d["similarity"] = round(float(sim), 4) if show_similarity else None
        d["location_name"] = loc_names.get(it.location_id, "") if it.location_id is not None else ""
        out.append(d)
    return out


def _query_features(query_text: str | None) -> tuple[list[str], set[str]]:
    cues = parse_query_cues(query_text)
    labels: list[str] = []
    attrs: set[str] = set()
    if cues["subcategories"]:
        labels.extend(cues["subcategories"])
        attrs.update({"category", "subcategory"})
    elif cues["categories"]:
        labels.extend(cues["categories"])
        attrs.add("category")
    if cues["colors"]:
        labels.extend(cues["colors"])
        attrs.add("primary_color")
    if cues["materials"]:
        labels.extend(cues["materials"])
        attrs.add("material")
    return list(dict.fromkeys(labels)), attrs


def _answered_steps(history_json: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for h in history_json or []:
        if "answer" in h and "attribute" in h:
            out.append(
                {
                    "attribute": str(h["attribute"]),
                    "question": str(h.get("question") or ""),
                    "answer": str(h["answer"]),
                }
            )
    return out


def _next_question(
    candidates: list[tuple[Item, float]],
    asked_attrs: list[str],
    loc_names: dict[int, str],
    query_text: str | None,
) -> dict[str, Any] | None:
    _, known_attrs = _query_features(query_text)
    return select_next_question(
        candidates,
        asked_attrs,
        loc_names,
        stop_count=1,
        known_attrs=known_attrs,
        query_text=query_text,
    )


def _start_search_session(
    db: Session,
    user: User,
    query_text: str | None,
    filters: dict[str, Any],
    ranked: list[tuple[Item, float]],
    extracted_keywords: list[str] | None = None,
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
    query_features, _ = _query_features(query_text)
    extra_kw = [k for k in (extracted_keywords or []) if k]
    merged_features = list(dict.fromkeys([*extra_kw, *query_features]))
    next_q = _next_question(primary, [], loc_names, query_text)
    is_admin = user.role == "admin"
    has_query = bool((query_text or "").strip() or extra_kw)
    return {
        "session_id": sess.id,
        "items": _serialize_ranked(primary, is_admin, loc_names, show_similarity=has_query),
        "other_possible": _serialize_ranked(other, is_admin, loc_names, show_similarity=has_query),
        "next_question": next_q,
        "query_features": merged_features,
        "extracted_keywords": extra_kw,
        "total_candidates": len(ranked),
        "can_back": False,
        "answered_steps": [],
        "ai_assist_pending": bool((query_text or "").strip()),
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
            rgb_pil = ImageOps.exif_transpose(im).convert("RGB")
    except (UnidentifiedImageError, OSError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="無效的圖片格式") from exc

    rgb = np.asarray(rgb_pil, dtype=np.uint8)
    mask = np.full(rgb.shape[:2], 255, dtype=np.uint8)
    fg_pil = rgb_pil
    try:
        from rembg import remove

        rgba = np.asarray(remove(rgb_pil, session=get_rembg_session()), dtype=np.uint8)
    except Exception as exc:
        logger.exception("Image-search background removal failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="圖片去背暫時失敗，請稍後重試或改用文字搜尋",
        ) from exc
    if rgba.ndim != 3 or rgba.shape[2] != 4:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="圖片去背未能產生有效遮罩，請改用背景簡單的照片",
        )
    mask = clean_foreground_mask(rgba[:, :, 3])
    if not (mask >= 128).any():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="無法辨識參考圖片中的物品，請更換背景較簡單的照片",
        )
    fg_arr = rgb.copy()
    fg_arr[mask < 128] = 245
    fg_pil = Image.fromarray(fg_arr, mode="RGB")

    kw_info = extract_keywords_from_image(rgb, mask)
    extracted_kw: list[str] = list(kw_info.get("keywords") or [])
    colors = (kw_info.get("features") or {}).get("colors") or extract_dominant_colors([rgb], [mask], top_k=2)
    q_vec = get_embedder().encode_images([fg_pil])[0]

    merged_query = " ".join(p.strip() for p in [query or "", kw_info.get("query_text") or ""] if p and p.strip())
    filters = {
        "category": category,
        "location_id": location_id,
        "found_from": found_from,
        "found_to": found_to,
    }
    ranked = rank_items_hybrid(
        db,
        query_text=merged_query or None,
        filters=filters,
        query_image_vec=q_vec,
        query_image_colors=colors,
    )
    return _start_search_session(
        db,
        user,
        merged_query or "[以圖搜圖]",
        filters,
        ranked,
        extracted_keywords=extracted_kw,
    )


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

    items_by_id = _load_session_items(db, sess.scores_json or {})
    loc_names = load_location_names(db)
    current_primary, _ = partition_candidates(sess.scores_json or {}, items_by_id)
    offered = _next_question(
        current_primary,
        sess.asked_attrs or [],
        loc_names,
        sess.query_text,
    )
    if (
        offered is None
        or body.attribute != offered["attribute"]
        or body.answer not in offered["options"]
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="這個特徵選項已失效，請依目前顯示的問題重新選擇",
        )

    history = list(sess.history_json or [])
    history.append(
        {
            "attribute": body.attribute,
            "question": offered["question"],
            "answer": body.answer,
            "scores_json": dict(sess.scores_json or {}),
            "asked_attrs": list(sess.asked_attrs or []),
        }
    )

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
    next_q = _next_question(primary, asked, loc_names, sess.query_text)
    is_admin = user.role == "admin"
    return {
        "session_id": sess.id,
        "items": _serialize_ranked(primary, is_admin, loc_names),
        "other_possible": _serialize_ranked(other, is_admin, loc_names),
        "next_question": next_q,
        "query_features": _query_features(sess.query_text)[0],
        "total_candidates": len(primary) + len(other),
        "can_back": len(history) > 0,
        "answered_steps": _answered_steps(history),
        "ai_assist_pending": False,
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
    next_q = _next_question(primary, sess.asked_attrs or [], loc_names, sess.query_text)
    is_admin = user.role == "admin"
    return {
        "session_id": sess.id,
        "items": _serialize_ranked(primary, is_admin, loc_names),
        "other_possible": _serialize_ranked(other, is_admin, loc_names),
        "next_question": next_q,
        "query_features": _query_features(sess.query_text)[0],
        "total_candidates": len(primary) + len(other),
        "can_back": len(history) > 0,
        "answered_steps": _answered_steps(history),
        "ai_assist_pending": False,
    }


@router.post("/{session_id}/ai-assist")
def ai_assist_search(
    session_id: str,
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    sess = db.get(SearchSession, session_id)
    if sess is None or (sess.user_id != user.id and user.role != "admin"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到搜尋工作階段")

    items_by_id = _load_session_items(db, sess.scores_json or {})
    primary, _ = partition_candidates(sess.scores_json or {}, items_by_id)
    loc_names = load_location_names(db)
    summary = [
        {
            "id": it.id,
            "category": it.category,
            "subcategory": it.subcategory,
            "colors": it.colors,
            "material": it.material,
            "brand_text": None if it.is_sensitive else it.brand_text,
            "tags": (it.tags or [])[:4],
            "location": loc_names.get(it.location_id, "") if it.location_id is not None else "",
        }
        for it, _ in primary[:10]
    ]
    expansion = expand_search_query(sess.query_text or "", summary, db=db)

    entropy_q = _next_question(primary, sess.asked_attrs or [], loc_names, sess.query_text)
    ai_question = None
    if (
        entropy_q is None
        and expansion.get("followup_question")
        and len(expansion.get("followup_options") or []) >= 2
    ):
        ai_question = {
            "attribute": "ai_keyword",
            "question": expansion["followup_question"],
            "options": [*expansion["followup_options"], "不確定"],
            "remaining_count": len(primary),
        }

    return {
        "session_id": sess.id,
        "provider_badge": expansion.get("provider_badge", ""),
        "intent_hint": expansion.get("intent_hint", ""),
        "suggested_categories": expansion.get("suggested_categories", []),
        "suggested_keywords": expansion.get("suggested_keywords", []),
        "ai_question": ai_question,
    }
