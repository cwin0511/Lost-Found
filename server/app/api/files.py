from pathlib import Path
import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_session
from app.models import Item, Job, User
from app.security import current_user

router = APIRouter(prefix="/api/items", tags=["files"])

ALLOWED_FILES = {"model.glb", "spin.webp", "thumb.jpg", "photo_spin.webp", "photo.png"}
MEDIA_TYPES = {
    "model.glb": "model/gltf-binary",
    "spin.webp": "image/webp",
    "photo_spin.webp": "image/webp",
    "thumb.jpg": "image/jpeg",
    "photo.png": "image/png",
}
PUBLIC_STATUSES = {"available", "claim_pending"}


@router.get("/{item_id}/files/{name}")
def get_item_file(
    item_id: str,
    name: str,
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    if name not in ALLOWED_FILES and re.fullmatch(r"photo_\d{3}\.png", name) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="不支援的檔案名稱")
    if any(sep in item_id for sep in ("/", "\\", "..")):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="無效的物品代碼")

    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到物品")
    is_admin = user.role == "admin"
    if not is_admin and item.status not in PUBLIC_STATUSES:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到物品")

    actual_name = (
        ("model_full.glb" if is_admin else "model_public.glb")
        if name == "model.glb"
        else name
    )

    settings = get_settings()
    base_dir = settings.items_dir.resolve()
    target = (base_dir / item_id / actual_name).resolve()
    if not target.is_relative_to(base_dir):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="無效的路徑")
    if not target.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="檔案尚未產生")

    media_type = "image/png" if name.startswith("photo_") else MEDIA_TYPES[name]
    return FileResponse(
        path=target,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=86400"},
    )


@router.get("/{item_id}/preview")
def get_item_preview(
    item_id: str,
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    if user.role != "admin":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到預覽")
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到物品")

    job = db.exec(
        select(Job).where(Job.item_id == item_id).order_by(Job.id.desc())  # type: ignore[union-attr]
    ).first()
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="預覽尚未產生")

    settings = get_settings()
    base_dir = settings.items_dir.resolve()
    target = (base_dir / item_id / "previews" / f"{job.id}.jpg").resolve()
    if not target.is_relative_to(base_dir):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="無效的物品代碼")
    if not target.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="預覽尚未產生")

    return FileResponse(path=target, media_type="image/jpeg")
