from datetime import datetime
import hashlib
from io import BytesIO
import json
import shutil
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel
from sqlalchemy import text
from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_session
from app.models import AuditLog, Claim, Item, ItemEmbedding, ItemFrame, Job, User, utcnow
from app.security import current_user, require_admin

router = APIRouter(prefix="/api/items", tags=["items"])

PUBLIC_STATUSES = {"available", "claim_pending"}


class SubmitItemRequest(BaseModel):
    found_at: datetime | None = None
    location_id: int | None = None
    storage_slot: str | None = None
    notes: str | None = None


def _serialize_item(item: Item, is_admin: bool) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": item.id,
        "status": item.status,
        "found_at": item.found_at.isoformat() if item.found_at else None,
        "location_id": item.location_id,
        "created_at": item.created_at.isoformat(),
        "updated_at": item.updated_at.isoformat(),
        "category": item.category,
        "subcategory": item.subcategory,
        "colors": item.colors,
        "material": item.material,
        "has_logo": item.has_logo,
        "has_charm": item.has_charm,
        "tags": item.tags,
        "dims_cm": item.dims_cm,
        "is_sensitive": item.is_sensitive,
        "quality_score": item.quality_score,
        "render_mode": item.render_mode,
        "retake_count": item.retake_count,
        "photos": (
            (item.metrics_json or {}).get("photo_files") or ["photo.png"]
            if item.render_mode == "photo"
            else []
        ),
    }
    if is_admin:
        data["storage_slot"] = item.storage_slot
        data["notes"] = item.notes
        data["ocr_text"] = item.ocr_text
        data["created_by"] = item.created_by
        data["caption"] = item.caption
        data["brand_text"] = item.brand_text
        data["claim_hint"] = item.claim_hint
        data["retake_guides"] = item.retake_guides
        data["metrics_json"] = item.metrics_json
    else:
        data["caption"] = None if item.is_sensitive else item.caption
        data["brand_text"] = None if item.is_sensitive else item.brand_text
    return data


@router.post("", status_code=status.HTTP_201_CREATED)
def create_item(
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    item = Item(created_by=admin.id, status="draft")
    session.add(item)
    session.commit()
    session.refresh(item)
    return {"id": item.id}


@router.put("/{item_id}/frames/{idx}")
async def upload_frame(
    item_id: str,
    idx: int,
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[Session, Depends(get_session)],
    session: str = Query(default="A", pattern="^[A-Za-z0-9_-]{1,8}$"),
    file: UploadFile = File(...),
    pose: str | None = Form(default=None),
):
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到物品")
    if item.status not in {"draft", "needs_retake", "failed"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="目前狀態不允許上傳照片",
        )

    settings = get_settings()
    max_bytes = settings.MAX_FRAME_MB * 1024 * 1024
    raw = await file.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"檔案超過 {settings.MAX_FRAME_MB} MB 上限",
        )

    try:
        with Image.open(BytesIO(raw)) as img:
            fmt = img.format
            img.verify()
        if fmt != "JPEG":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="僅接受 JPEG 格式圖片",
            )
    except (UnidentifiedImageError, OSError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="無效的 JPEG 圖片",
        ) from exc

    pose_data: dict[str, Any] | None = None
    if pose:
        try:
            pose_data = json.loads(pose)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="pose 格式必須為 JSON",
            ) from exc

    digest = hashlib.sha256(raw).hexdigest()
    existing = db.exec(
        select(ItemFrame).where(
            ItemFrame.item_id == item_id,
            ItemFrame.session == session,
            ItemFrame.idx == idx,
        )
    ).first()

    if existing and existing.sha256 == digest:
        return {"status": "unchanged", "filename": existing.filename, "sha256": digest}

    filename = f"{session}_{idx:03d}.jpg"
    frames_dir = settings.items_dir / item_id / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    (frames_dir / filename).write_bytes(raw)

    if existing:
        existing.sha256 = digest
        existing.pose_json = pose_data
        existing.uploaded_at = utcnow()
        db.add(existing)
    else:
        db.add(
            ItemFrame(
                item_id=item_id,
                session=session,
                idx=idx,
                filename=filename,
                sha256=digest,
                pose_json=pose_data,
            )
        )
    item.updated_at = utcnow()
    db.add(item)
    db.commit()
    return {"status": "uploaded", "filename": filename, "sha256": digest}


@router.post("/{item_id}/submit")
def submit_item(
    item_id: str,
    body: SubmitItemRequest,
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[Session, Depends(get_session)],
):
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到物品")
    if item.status not in {"draft", "needs_retake", "failed"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="物品已送出處理或不可重複送出",
        )
    if item.status == "needs_retake" and item.retake_count >= 2:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="已達補拍次數上限，請改用照片模式上架",
        )

    frames = db.exec(select(ItemFrame).where(ItemFrame.item_id == item_id)).all()
    if not frames:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="至少需上傳一張照片才能送出",
        )
    if item.status == "needs_retake":
        expected_session = f"R{item.retake_count + 1}"
        if not any(frame.session == expected_session for frame in frames):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="請先上傳本次補拍照片再送出",
            )

    final_found_at = body.found_at if body.found_at is not None else item.found_at
    final_loc_id = body.location_id if body.location_id is not None else item.location_id
    if final_found_at is None or final_loc_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="首次送出必須填寫拾獲時間與地點",
        )

    item.found_at = final_found_at
    item.location_id = final_loc_id
    if item.status == "needs_retake":
        item.retake_count += 1
    if body.storage_slot is not None:
        item.storage_slot = body.storage_slot
    if body.notes is not None:
        item.notes = body.notes
    item.status = "processing"
    item.updated_at = utcnow()
    db.add(item)

    job = Job(item_id=item_id, type="photo", status="queued", step="queued", progress=0)
    db.add(job)
    db.commit()
    db.refresh(job)
    return {"item_id": item.id, "job_id": job.id, "status": item.status}


@router.get("")
def list_items(
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
    item_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    is_admin = user.role == "admin"
    stmt = select(Item)
    if is_admin:
        if item_status:
            stmt = stmt.where(Item.status == item_status)
    else:
        if item_status:
            if item_status not in PUBLIC_STATUSES:
                return {"items": [], "total": 0}
            stmt = stmt.where(Item.status == item_status)
        else:
            stmt = stmt.where(Item.status.in_(PUBLIC_STATUSES))  # type: ignore[attr-defined]

    all_rows = db.exec(stmt.order_by(Item.created_at.desc())).all()  # type: ignore[attr-defined]
    page = all_rows[offset : offset + limit]
    return {
        "items": [_serialize_item(it, is_admin) for it in page],
        "total": len(all_rows),
    }


@router.get("/{item_id}")
def get_item(
    item_id: str,
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到物品")
    is_admin = user.role == "admin"
    if not is_admin and item.status not in PUBLIC_STATUSES:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到物品")
    return _serialize_item(item, is_admin)


@router.get("/{item_id}/status")
def get_item_status(
    item_id: str,
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到物品")
    if user.role != "admin" and item.status not in PUBLIC_STATUSES:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到物品")

    job = db.exec(
        select(Job).where(Job.item_id == item_id).order_by(Job.id.desc())  # type: ignore[union-attr]
    ).first()
    res: dict[str, Any] = {
        "item_id": item.id,
        "item_status": item.status,
        "quality_score": item.quality_score,
        "render_mode": item.render_mode,
        "job": {
            "id": job.id,
            "status": job.status,
            "step": job.step,
            "progress": job.progress,
            "error": job.error,
        }
        if job
        else None,
    }
    if user.role == "admin":
        res["retake_count"] = item.retake_count
        res["retake_guides"] = item.retake_guides
        res["metrics_json"] = item.metrics_json
        if job is not None:
            preview_path = (
                get_settings().items_dir
                / item_id
                / "previews"
                / f"{job.id}.jpg"
            )
            res["preview_ready"] = preview_path.is_file()
        else:
            res["preview_ready"] = False
    return res


@router.post("/{item_id}/retake")
def start_retake(
    item_id: str,
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[Session, Depends(get_session)],
):
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到物品")
    if item.status != "needs_retake":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="目前狀態不需補拍或不可啟動補拍",
        )
    if item.retake_count >= 2:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="已達補拍次數上限（最多 2 次）",
        )

    next_retake_count = item.retake_count + 1
    return {
        "item_id": item.id,
        "session": f"R{next_retake_count}",
        "retake_count": next_retake_count,
        "retake_guides": item.retake_guides,
        "found_at": item.found_at.isoformat() if item.found_at else None,
        "location_id": item.location_id,
        "storage_slot": item.storage_slot,
        "notes": item.notes,
    }


@router.post("/{item_id}/publish-photo")
def publish_item_photo_mode(
    item_id: str,
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[Session, Depends(get_session)],
):
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到物品")
    if item.status != "needs_retake":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="僅「待補拍」狀態之物品可切換照片模式上架",
        )
    frames = db.exec(select(ItemFrame).where(ItemFrame.item_id == item_id)).all()
    if not frames:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="找不到已上傳照片")

    item.status = "processing"
    item.updated_at = utcnow()
    db.add(item)
    job = Job(item_id=item_id, type="publish_photo", status="queued", step="queued", progress=0)
    db.add(job)
    db.commit()
    db.refresh(job)
    return {"item_id": item.id, "job_id": job.id, "status": item.status}


def delete_item_permanently(db: Session, item_id: str) -> bool:
    item = db.get(Item, item_id)
    if item is None:
        return False
    for model_cls in (ItemFrame, Job, Claim, ItemEmbedding):
        for row in db.exec(select(model_cls).where(model_cls.item_id == item_id)).all():
            db.delete(row)
    db.execute(text("DELETE FROM item_fts WHERE item_id = :iid"), {"iid": item_id})
    db.execute(text("DELETE FROM item_fts_trigram WHERE item_id = :iid"), {"iid": item_id})
    db.delete(item)
    db.commit()
    shutil.rmtree(get_settings().items_dir / item_id, ignore_errors=True)
    return True


@router.delete("/{item_id}")
def delete_item_api(
    item_id: str,
    admin: Annotated[User, Depends(require_admin)],
    db: Annotated[Session, Depends(get_session)],
):
    if not delete_item_permanently(db, item_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到物品")
    db.add(AuditLog(user_id=admin.id, action="api_delete_item", target=item_id))
    db.commit()
    return {"deleted": True, "item_id": item_id}
