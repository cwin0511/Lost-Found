from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_session
from app.models import AuditLog, LoginAttempt, RefreshToken, User
from app.security import (
    create_access_token,
    current_user,
    generate_refresh_token,
    hash_token,
    is_rate_limited,
    verify_password,
)

router = APIRouter(prefix="/api", tags=["auth"])


class LoginRequest(BaseModel):
    username: str
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class LogoutRequest(BaseModel):
    refresh_token: str | None = None


@router.post("/auth/login")
def login(
    body: LoginRequest,
    request: Request,
    session: Annotated[Session, Depends(get_session)],
):
    ip = request.client.host if request.client else "unknown"
    if is_rate_limited(session, body.username, ip):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="嘗試次數過多，請 15 分鐘後再試",
        )

    user = session.exec(select(User).where(User.username == body.username)).first()
    ok = user is not None and user.is_active and verify_password(body.password, user.password_hash)

    session.add(LoginAttempt(username=body.username, ip=ip, success=ok))
    session.add(
        AuditLog(
            user_id=user.id if user else None,
            action="login_success" if ok else "login_failed",
            target=body.username,
            ip=ip,
        )
    )
    if not ok:
        session.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="帳號或密碼錯誤",
        )

    settings = get_settings()
    access_token = create_access_token(user)
    raw_refresh, refresh_hash = generate_refresh_token()
    session.add(
        RefreshToken(
            user_id=user.id,
            token_hash=refresh_hash,
            expires_at=datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_TTL_DAYS),
        )
    )
    session.commit()

    return {
        "access_token": access_token,
        "refresh_token": raw_refresh,
        "role": user.role,
        "display_name": user.display_name,
    }


@router.post("/auth/refresh")
def refresh(
    body: RefreshRequest,
    session: Annotated[Session, Depends(get_session)],
):
    token_hash = hash_token(body.refresh_token)
    rt = session.exec(
        select(RefreshToken).where(RefreshToken.token_hash == token_hash)
    ).first()
    if rt is None or rt.revoked:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="無效的 refresh token",
        )
    exp = rt.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if exp < datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="refresh token 已過期",
        )

    user = session.get(User, rt.user_id)
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="帳號不存在或已停用",
        )

    # Rotation: revoke old token and issue new pair
    rt.revoked = True
    session.add(rt)

    settings = get_settings()
    access_token = create_access_token(user)
    raw_refresh, new_hash = generate_refresh_token()
    session.add(
        RefreshToken(
            user_id=user.id,
            token_hash=new_hash,
            expires_at=datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_TTL_DAYS),
        )
    )
    session.commit()

    return {
        "access_token": access_token,
        "refresh_token": raw_refresh,
        "role": user.role,
        "display_name": user.display_name,
    }


@router.post("/auth/logout")
def logout(
    body: LogoutRequest,
    user: Annotated[User, Depends(current_user)],
    session: Annotated[Session, Depends(get_session)],
):
    if body.refresh_token:
        token_hash = hash_token(body.refresh_token)
        rt = session.exec(
            select(RefreshToken).where(
                RefreshToken.token_hash == token_hash,
                RefreshToken.user_id == user.id,
            )
        ).first()
        if rt:
            rt.revoked = True
            session.add(rt)
            session.commit()
    return {"ok": True}


@router.get("/me")
def me(user: Annotated[User, Depends(current_user)]):
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role,
        "display_name": user.display_name,
    }
