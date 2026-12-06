from __future__ import annotations

from sqlmodel import Session, select

from app.admin.router import _make_csrf
from app.config import get_settings
from app.db import get_engine, upsert_item_fts
from app.models import Item, ItemEmbedding, ItemFrame, Job
from tests.conftest import login_token


def _seed_item_with_children(item_id: str) -> None:
    settings = get_settings()
    item_dir = settings.items_dir / item_id
    item_dir.mkdir(parents=True, exist_ok=True)
    (item_dir / "photo.png").write_bytes(b"fake-png")

    with Session(get_engine()) as db:
        it = Item(id=item_id, status="available", category="包袋", subcategory="後背包", colors=["黑色"])
        db.add(it)
        db.add(ItemFrame(item_id=item_id, session="A", idx=0, filename="frame_000.jpg", sha256="abc"))
        db.add(Job(item_id=item_id, type="photo", status="done", step="done", progress=100))
        db.add(ItemEmbedding(item_id=item_id, kind="mean", dim=4, vec_blob=b"\x00" * 16))
        upsert_item_fts(db, it, "圖書館")
        db.commit()


def test_api_delete_item_admin_only_and_cleanup(client):
    _seed_item_with_children("del-api-1")

    owner_tok = login_token(client, "owner", "OwnerPass!123")["access_token"]
    r_forbid = client.delete("/api/items/del-api-1", headers={"Authorization": f"Bearer {owner_tok}"})
    assert r_forbid.status_code == 403

    admin_tok = login_token(client, "admin", "AdminPass!123")["access_token"]
    r_ok = client.delete("/api/items/del-api-1", headers={"Authorization": f"Bearer {admin_tok}"})
    assert r_ok.status_code == 200
    assert r_ok.json() == {"deleted": True, "item_id": "del-api-1"}

    assert not (get_settings().items_dir / "del-api-1").exists()
    with Session(get_engine()) as db:
        assert db.get(Item, "del-api-1") is None
        assert db.exec(select(ItemFrame).where(ItemFrame.item_id == "del-api-1")).all() == []
        assert db.exec(select(Job).where(Job.item_id == "del-api-1")).all() == []
        assert db.exec(select(ItemEmbedding).where(ItemEmbedding.item_id == "del-api-1")).all() == []

    r_missing = client.delete("/api/items/del-api-1", headers={"Authorization": f"Bearer {admin_tok}"})
    assert r_missing.status_code == 404


def test_admin_web_delete_item(client):
    _seed_item_with_children("del-web-1")
    login_r = client.post(
        "/admin/login",
        data={"username": "admin", "password": "AdminPass!123"},
        follow_redirects=False,
    )
    assert login_r.status_code in (302, 303)

    csrf = _make_csrf(get_settings().JWT_SECRET, "admin")
    del_r = client.post(
        "/admin/items/del-web-1/delete",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert del_r.status_code in (302, 303)
    with Session(get_engine()) as db:
        assert db.get(Item, "del-web-1") is None
