from __future__ import annotations

import asyncio
from collections import defaultdict
from threading import Lock
from typing import Any

from fastapi import WebSocket
from sqlmodel import Session, select

from app.models import Notification, User


class NotificationHub:
    """WebSocket 即時通知集線器（無需依賴 Google FCM，可於內網與外網 WSS 推播）。"""

    def __init__(self) -> None:
        self._lock = Lock()
        self._conns: dict[int, set[WebSocket]] = defaultdict(set)
        self._loop: asyncio.AbstractEventLoop | None = None

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def connect(self, user_id: int, ws: WebSocket) -> None:
        await ws.accept()
        with self._lock:
            self._conns[user_id].add(ws)
            try:
                self._loop = asyncio.get_running_loop()
            except RuntimeError:
                pass

    def disconnect(self, user_id: int, ws: WebSocket) -> None:
        with self._lock:
            self._conns[user_id].discard(ws)

    async def send_to_user(self, user_id: int, payload: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._conns.get(user_id, set()))
        dead: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        if dead:
            with self._lock:
                for ws in dead:
                    self._conns[user_id].discard(ws)

    def dispatch_from_sync(self, user_id: int, payload: dict[str, Any]) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(self.send_to_user(user_id, payload), loop)


hub = NotificationHub()


def create_and_push_notification(
    db: Session,
    user_id: int,
    notif_type: str,
    title: str,
    body: str,
    payload: dict[str, Any] | None = None,
) -> Notification:
    n = Notification(
        user_id=user_id,
        type=notif_type,
        title=title,
        body=body,
        payload=payload or {},
    )
    db.add(n)
    db.commit()
    db.refresh(n)
    hub.dispatch_from_sync(
        user_id,
        {
            "id": n.id,
            "type": n.type,
            "title": n.title,
            "body": n.body,
            "payload": n.payload,
            "created_at": n.created_at.isoformat(),
        },
    )
    return n


def notify_all_admins(
    db: Session,
    notif_type: str,
    title: str,
    body: str,
    payload: dict[str, Any] | None = None,
) -> list[Notification]:
    admins = db.exec(select(User).where(User.role == "admin", User.is_active == True)).all()  # noqa: E712
    created: list[Notification] = []
    for adm in admins:
        if adm.id is not None:
            created.append(create_and_push_notification(db, adm.id, notif_type, title, body, payload))
    return created
