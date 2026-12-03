import secrets
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_session
from app.models import Item, Job, utcnow

router = APIRouter(prefix="/api/worker", tags=["worker"])

ALLOWED_ITEM_UPDATE_FIELDS = {
    "status",
    "category",
    "subcategory",
    "colors",
    "material",
    "has_logo",
    "has_charm",
    "brand_text",
    "ocr_text",
    "caption",
    "tags",
    "dims_cm",
    "is_sensitive",
    "quality_score",
    "render_mode",
    "retake_count",
    "retake_guides",
    "metrics_json",
}


def verify_worker_token(
    x_worker_token: Annotated[str | None, Header(alias="X-Worker-Token")] = None,
) -> str:
    settings = get_settings()
    if not x_worker_token or not secrets.compare_digest(
        x_worker_token, settings.WORKER_TOKEN
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="無效的 worker token",
        )
    return x_worker_token


class NextJobRequest(BaseModel):
    worker_id: str = "worker-1"


class ProgressRequest(BaseModel):
    step: str
    progress: int = Field(ge=0, le=100)


class ResultRequest(BaseModel):
    status: str  # done | failed
    error: str | None = None
    item_updates: dict[str, Any] = Field(default_factory=dict)


@router.post("/jobs/next")
def claim_next_job(
    _: Annotated[str, Depends(verify_worker_token)],
    db: Annotated[Session, Depends(get_session)],
    body: NextJobRequest | None = None,
):
    worker_id = body.worker_id if body else "worker-1"
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    job = db.exec(
        select(Job).where(Job.status == "queued").order_by(Job.id.asc())  # type: ignore[union-attr]
    ).first()
    if job is None:
        db.rollback()
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    job.status = "running"
    job.worker_id = worker_id
    job.step = "claimed"
    job.updated_at = utcnow()
    db.add(job)
    db.commit()
    db.refresh(job)
    return {
        "job_id": job.id,
        "item_id": job.item_id,
        "type": job.type,
        "status": job.status,
    }


@router.post("/jobs/{job_id}/progress")
def update_job_progress(
    job_id: int,
    body: ProgressRequest,
    _: Annotated[str, Depends(verify_worker_token)],
    db: Annotated[Session, Depends(get_session)],
):
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到工作")
    job.step = body.step
    job.progress = body.progress
    job.updated_at = utcnow()
    db.add(job)
    db.commit()
    return {"ok": True}


@router.post("/jobs/{job_id}/result")
def submit_job_result(
    job_id: int,
    body: ResultRequest,
    _: Annotated[str, Depends(verify_worker_token)],
    db: Annotated[Session, Depends(get_session)],
):
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到工作")

    job.status = body.status
    job.error = body.error
    if body.status == "done":
        job.progress = 100
        job.step = "done"
    job.updated_at = utcnow()
    db.add(job)

    item = db.get(Item, job.item_id)
    if item is not None:
        for k, v in body.item_updates.items():
            if k in ALLOWED_ITEM_UPDATE_FIELDS:
                setattr(item, k, v)
        item.updated_at = utcnow()
        db.add(item)

    db.commit()
    return {"ok": True}
