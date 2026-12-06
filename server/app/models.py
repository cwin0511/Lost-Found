from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import Column, JSON, UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    username: str = Field(index=True, unique=True)
    password_hash: str
    role: str = Field(default="owner")  # admin | owner
    display_name: str
    is_active: bool = Field(default=True)
    created_at: datetime = Field(default_factory=utcnow)


class Location(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    parent_id: int | None = Field(default=None, foreign_key="location.id", index=True)
    name: str
    level: int = Field(default=1)  # 1=建築, 2=樓層, 3=區域


class Item(SQLModel, table=True):
    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    status: str = Field(default="draft", index=True)
    # draft | processing | needs_retake | failed | available | claim_pending | returned | expired
    found_at: datetime | None = Field(default=None, index=True)
    location_id: int | None = Field(default=None, foreign_key="location.id", index=True)
    storage_slot: str | None = Field(default=None)
    notes: str | None = Field(default=None)
    created_by: int | None = Field(default=None, foreign_key="user.id")
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    # 特徵欄位
    category: str | None = Field(default=None, index=True)
    subcategory: str | None = Field(default=None)
    colors: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    material: str | None = Field(default=None)
    has_logo: bool | None = Field(default=None)
    has_charm: bool | None = Field(default=None)
    brand_text: str | None = Field(default=None)
    ocr_text: str | None = Field(default=None)
    caption: str | None = Field(default=None)
    tags: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    dims_cm: dict[str, float] | None = Field(default=None, sa_column=Column(JSON))
    is_sensitive: bool = Field(default=False)
    claim_hint: str | None = Field(default=None)
    quality_score: float | None = Field(default=None)
    render_mode: str | None = Field(default=None)  # mesh | photo
    retake_count: int = Field(default=0)
    retake_guides: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON))
    metrics_json: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))


class ItemFrame(SQLModel, table=True):
    __table_args__ = (
        UniqueConstraint("item_id", "session", "idx", name="uq_item_session_idx"),
    )

    id: int | None = Field(default=None, primary_key=True)
    item_id: str = Field(foreign_key="item.id", index=True)
    session: str = Field(default="A")  # A, B, R1, R2...
    idx: int
    filename: str
    sha256: str
    pose_json: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))
    uploaded_at: datetime = Field(default_factory=utcnow)


class Job(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    item_id: str = Field(foreign_key="item.id", index=True)
    type: str = Field(default="process")
    status: str = Field(default="queued", index=True)  # queued | running | done | failed
    step: str = Field(default="queued")
    progress: int = Field(default=0)
    error: str | None = Field(default=None)
    worker_id: str | None = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Claim(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    item_id: str = Field(foreign_key="item.id", index=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    answers: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    status: str = Field(default="pending")  # pending | approved | rejected
    admin_note: str | None = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow)


class LostReport(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    description: str
    category: str | None = Field(default=None)
    colors: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    image_vec_blob: bytes | None = Field(default=None)
    matched_item_ids: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    time_from: datetime | None = Field(default=None)
    time_to: datetime | None = Field(default=None)
    location_id: int | None = Field(default=None, foreign_key="location.id")
    status: str = Field(default="open")
    created_at: datetime = Field(default_factory=utcnow)


class ItemEmbedding(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    item_id: str = Field(foreign_key="item.id", index=True)
    kind: str = Field(default="mean")  # "mean" or "view_0", "view_1", ...
    dim: int = Field(default=512)
    vec_blob: bytes


class SearchSession(SQLModel, table=True):
    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    query_text: str | None = Field(default=None)
    filters_json: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    scores_json: dict[str, float] = Field(default_factory=dict, sa_column=Column(JSON))
    asked_attrs: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    history_json: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Notification(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    type: str
    title: str
    body: str
    payload: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    read: bool = Field(default=False)
    created_at: datetime = Field(default_factory=utcnow)


class AuditLog(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int | None = Field(default=None, foreign_key="user.id")
    action: str
    target: str | None = Field(default=None)
    ip: str | None = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow)


class RefreshToken(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    token_hash: str = Field(index=True, unique=True)
    expires_at: datetime
    revoked: bool = Field(default=False)


class LoginAttempt(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    username: str = Field(index=True)
    ip: str = Field(index=True)
    success: bool
    created_at: datetime = Field(default_factory=utcnow, index=True)


class SystemSetting(SQLModel, table=True):
    key: str = Field(primary_key=True)
    value: str = Field(default="")
    updated_at: datetime = Field(default_factory=utcnow)
