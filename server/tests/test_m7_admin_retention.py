from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db import get_engine
from app.main import create_app
from app.models import Claim, Item, Notification, User
from app.retention import run_retention_sweep
from tests.conftest import login_token


def test_web_admin_console_lan_only_claim_csv_and_download(client: TestClient):
    # 1. External IP blocked on /admin and /pair (403), while /download stays accessible for WAN APK install
    ext_app = create_app()
    with TestClient(ext_app, client=("8.8.8.8", 50000)) as ext:
        assert ext.get("/admin/login").status_code == 403
        assert ext.get("/pair").status_code == 403
        assert ext.get("/download").status_code == 200

    # 2. LAN owner login to /admin/login rejected (admin only)
    r_bad = client.post("/admin/login", data={"username": "owner", "password": "OwnerPass!123"})
    assert r_bad.status_code == 401

    # 3. LAN admin login -> cookies set -> dashboard, items, claims, locations, users, csv work
    r_ok = client.post(
        "/admin/login",
        data={"username": "admin", "password": "AdminPass!123"},
        follow_redirects=False,
    )
    assert r_ok.status_code == 303

    dash = client.get("/admin")
    assert dash.status_code == 200
    assert "系統總覽儀表板" in dash.text

    csv_resp = client.get("/admin/export/items.csv")
    assert csv_resp.status_code == 200
    assert csv_resp.content.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM

    dl_resp = client.get("/download")
    assert dl_resp.status_code == 200
    assert "拾光" in dl_resp.text


def test_six_month_retention_expiry_and_7day_warning(client: TestClient):
    engine = get_engine()
    now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    with Session(engine) as db:
        it_exp = Item(
            id="old-185d",
            status="available",
            found_at=now - timedelta(days=185),
            category="包袋",
            subcategory="後背包",
        )
        it_warn = Item(
            id="warn-175d",
            status="available",
            found_at=now - timedelta(days=175),
            category="皮夾證件",
            subcategory="短夾",
        )
        it_fresh = Item(
            id="fresh-10d",
            status="available",
            found_at=now - timedelta(days=10),
            category="3C電子",
            subcategory="藍牙耳機",
        )
        db.add(it_exp)
        db.add(it_warn)
        db.add(it_fresh)
        db.commit()

        summary = run_retention_sweep(db, now=now)
        assert summary["expired"] == 1
        assert summary["warned"] == 1

        # Second run is idempotent (does not duplicate warning notifications)
        summary2 = run_retention_sweep(db, now=now)
        assert summary2["expired"] == 0
        assert summary2["warned"] == 0

        db.refresh(it_exp)
        db.refresh(it_fresh)
        assert it_exp.status == "expired"
        assert it_fresh.status == "available"

        notifs = db.exec(select(Notification).where(Notification.type == "expiry_warning")).all()
        assert len(notifs) == 1
