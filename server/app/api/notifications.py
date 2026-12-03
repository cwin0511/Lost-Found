from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from sqlmodel import Session, select

from app.db import get_engine, get_session
from app.models import Notification, User
from app.security import current_user, decode_access_token
from app.ws import hub

router = APIRouter(tags=["notifications"])


@router.get("/api/notifications")
def list_notifications(
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    rows = db.exec(
        select(Notification)
        .where(Notification.user_id == user.id)
        .order_by(Notification.created_at.desc())  # type: ignore[attr-defined]
    ).all()
    unread = sum(1 for n in rows if not n.read)
    return {
        "unread_count": unread,
        "notifications": [
            {
                "id": n.id,
                "type": n.type,
                "title": n.title,
                "body": n.body,
                "payload": n.payload,
                "read": n.read,
                "created_at": n.created_at.isoformat(),
            }
            for n in rows[:100]
        ],
    }


@router.post("/api/notifications/{notif_id}/read")
def mark_notification_read(
    notif_id: int,
    user: Annotated[User, Depends(current_user)],
    db: Annotated[Session, Depends(get_session)],
):
    n = db.get(Notification, notif_id)
    if n is None or n.user_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="找不到通知")
    n.read = True
    db.add(n)
    db.commit()
    return {"ok": True}


@router.websocket("/ws/notify")
async def ws_notify(websocket: WebSocket, token: str | None = Query(default=None)):
    raw_token = token
    if not raw_token:
        auth_h = websocket.headers.get("authorization", "")
        if auth_h.lower().startswith("bearer "):
            raw_token = auth_h.split(None, 1)[1].strip()
    if not raw_token:
        await websocket.close(code=4401)
        return

    try:
        payload = decode_access_token(raw_token)
        user_id = int(payload["sub"])
        with Session(get_engine()) as db:
            u = db.get(User, user_id)
            if u is None or not u.is_active:
                await websocket.close(code=4401)
                return
    except Exception:
        await websocket.close(code=4401)
        return

    await hub.connect(user_id, websocket)
    try:
        await websocket.send_json({"type": "connected", "user_id": user_id})
        while True:
            msg = await websocket.receive_text()
            if msg == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        hub.disconnect(user_id, websocket)
    except Exception:
        hub.disconnect(user_id, websocket)
