from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from io import BytesIO, StringIO
import json
from pathlib import Path
import secrets
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
import jwt
from sqlmodel import Session, select

from app.ai_provider import get_ai_config, inspect_ollama_runtime, mask_secret, save_ai_config, test_provider
from app.api.items import delete_item_permanently
from app.apk_http import get_apk_download_url, load_apk_meta, load_mobile_packages_meta, make_qr_base64
from app.config import get_settings
from app.db import get_session
from app.models import AuditLog, Claim, Item, Job, Location, LostReport, User, utcnow
from app.security import hash_password, verify_password
from app.ws import create_and_push_notification

router = APIRouter(tags=["admin-web"])

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

COOKIE_NAME = "shiguang_admin_session"


def _make_csrf(secret: str, username: str) -> str:
    return hmac.new(secret.encode("utf-8"), f"csrf:{username}".encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def _create_admin_cookie(user: User) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "username": user.username,
        "role": user.role,
        "typ": "admin_cookie",
        "exp": now + timedelta(hours=12),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm="HS256")


def _get_admin_user_from_cookie(request: Request, db: Session) -> User | None:
    tok = request.cookies.get(COOKIE_NAME)
    if not tok:
        return None
    settings = get_settings()
    try:
        payload = jwt.decode(tok, settings.JWT_SECRET, algorithms=["HS256"])
        if payload.get("typ") != "admin_cookie" or payload.get("role") != "admin":
            return None
        uid = int(payload["sub"])
        u = db.get(User, uid)
        if u is None or not u.is_active or u.role != "admin":
            return None
        return u
    except Exception:
        return None


def _require_web_admin(request: Request, db: Session) -> User:
    u = _get_admin_user_from_cookie(request, db)
    if u is None:
        raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/admin/login"})
    return u


def _verify_csrf(request: Request, user: User, csrf_token: str) -> None:
    expected = _make_csrf(get_settings().JWT_SECRET, user.username)
    if not csrf_token or not secrets.compare_digest(csrf_token, expected):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF 驗證失敗")


@router.get("/admin/login", response_class=HTMLResponse)
def admin_login_page(request: Request, error: str = "", next: str = ""):
    return templates.TemplateResponse(request, "admin/login.html", {"error": error, "next_url": next})


@router.post("/admin/login")
def admin_login_submit(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    username: str = Form(...),
    password: str = Form(...),
    next_url: str = Form(""),
):
    u = db.exec(select(User).where(User.username == username.strip())).first()
    if u is None or not u.is_active or u.role != "admin" or not verify_password(password, u.password_hash):
        return templates.TemplateResponse(
            request,
            "admin/login.html",
            {"error": "帳號密碼錯誤，或此帳號不具備管理員權限", "next_url": next_url},
            status_code=401,
        )
    tok = _create_admin_cookie(u)
    dest = next_url if (next_url.startswith("/") and not next_url.startswith("//")) else "/admin"
    resp = RedirectResponse(url=dest, status_code=status.HTTP_303_SEE_OTHER)
    resp.set_cookie(
        key=COOKIE_NAME,
        value=tok,
        httponly=True,
        secure=(request.url.scheme == "https"),
        samesite="lax",
        max_age=12 * 3600,
    )
    return resp


@router.post("/admin/logout")
def admin_logout():
    resp = RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    resp.delete_cookie(COOKIE_NAME)
    return resp


@router.get("/admin", response_class=HTMLResponse)
def admin_dashboard(request: Request, db: Annotated[Session, Depends(get_session)]):
    admin = _get_admin_user_from_cookie(request, db)
    if admin is None:
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)

    all_items = db.exec(select(Item)).all()
    claims_pending = db.exec(select(Claim).where(Claim.status == "pending")).all()
    open_reports = db.exec(select(LostReport).where(LostReport.status == "open")).all()

    now = utcnow()
    warn_cutoff = now - timedelta(days=173)
    expiring_soon = [
        it
        for it in all_items
        if it.status == "available"
        and (it.found_at or it.created_at).replace(tzinfo=timezone.utc) <= warn_cutoff
    ]

    stats = {
        "total": len(all_items),
        "available": sum(1 for i in all_items if i.status == "available"),
        "processing": sum(1 for i in all_items if i.status == "processing"),
        "needs_retake": sum(1 for i in all_items if i.status == "needs_retake"),
        "claim_pending": len(claims_pending),
        "open_reports": len(open_reports),
        "expired": sum(1 for i in all_items if i.status == "expired"),
    }
    return templates.TemplateResponse(
        request,
        "admin/dashboard.html",
        {
            "admin": admin,
            "stats": stats,
            "expiring_soon": expiring_soon,
            "csrf": _make_csrf(get_settings().JWT_SECRET, admin.username),
        },
    )


@router.get("/admin/items", response_class=HTMLResponse)
def admin_items_page(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    status_filter: str = "",
):
    admin = _get_admin_user_from_cookie(request, db)
    if admin is None:
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)

    stmt = select(Item).order_by(Item.created_at.desc())  # type: ignore[attr-defined]
    if status_filter:
        stmt = stmt.where(Item.status == status_filter)
    items = db.exec(stmt).all()
    locs = {l.id: l.name for l in db.exec(select(Location)).all() if l.id is not None}
    return templates.TemplateResponse(
        request,
        "admin/items.html",
        {
            "admin": admin,
            "items": items,
            "locs": locs,
            "status_filter": status_filter,
            "csrf": _make_csrf(get_settings().JWT_SECRET, admin.username),
        },
    )


@router.get("/admin/items/{item_id}", response_class=HTMLResponse)
def admin_item_detail(
    item_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
):
    admin = _get_admin_user_from_cookie(request, db)
    if admin is None:
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="找不到物品")
    settings = get_settings()
    item_dir = settings.items_dir / item.id
    has_glb = (item_dir / "model_full.glb").is_file()
    has_compare = (item_dir / "holdout_compare.jpg").is_file()
    photos = sorted(p.name for p in item_dir.glob("photo_00*.png")) if item_dir.is_dir() else []
    if not photos and (item_dir / "photo.png").is_file():
        photos = ["photo.png"]
    elif not photos and (item_dir / "thumb.jpg").is_file():
        photos = ["thumb.jpg"]
    loc = db.get(Location, item.location_id) if item.location_id else None
    return templates.TemplateResponse(
        request,
        "admin/item_detail.html",
        {
            "admin": admin,
            "item": item,
            "loc_name": loc.name if loc else "未指定",
            "has_glb": has_glb,
            "has_compare": has_compare,
            "photos": photos,
            "csrf": _make_csrf(get_settings().JWT_SECRET, admin.username),
        },
    )


@router.get("/admin/items/{item_id}/file/{fname}")
def admin_item_file(
    item_id: str,
    fname: str,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
):
    _require_web_admin(request, db)
    is_numbered_photo = len(fname) == 13 and fname.startswith("photo_") and fname.endswith(".png") and fname[6:9].isdigit()
    allowed = {"model_full.glb", "spin.webp", "photo_spin.webp", "thumb.jpg", "photo.png", "holdout_compare.jpg"}
    if fname not in allowed and not is_numbered_photo:
        raise HTTPException(status_code=404, detail="不支援的檔案")
    base = get_settings().items_dir.resolve()
    target = (base / item_id / fname).resolve()
    if not target.is_relative_to(base):
        raise HTTPException(status_code=404, detail="檔案不存在")
    if not target.is_file() and fname in {"thumb.jpg", "photo.png"}:
        for fallback_name in ("photo.png", "photo_000.png", "thumb.jpg"):
            cand = (base / item_id / fallback_name).resolve()
            if cand.is_relative_to(base) and cand.is_file():
                target = cand
                fname = fallback_name
                break
    if not target.is_file():
        raise HTTPException(status_code=404, detail="檔案不存在")
    media = {
        "model_full.glb": "model/gltf-binary",
        "spin.webp": "image/webp",
        "photo_spin.webp": "image/webp",
        "thumb.jpg": "image/jpeg",
        "photo.png": "image/png",
        "holdout_compare.jpg": "image/jpeg",
    }.get(fname, "image/png")
    return FileResponse(target, media_type=media)


@router.post("/admin/items/{item_id}/status")
def admin_update_item_status(
    item_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    new_status: str = Form(...),
    csrf_token: str = Form(...),
):
    admin = _require_web_admin(request, db)
    _verify_csrf(request, admin, csrf_token)
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="找不到物品")
    if new_status not in {"available", "needs_retake", "failed", "returned", "expired"}:
        raise HTTPException(status_code=400, detail="無效的狀態")
    item.status = new_status
    item.updated_at = utcnow()
    db.add(item)
    db.add(AuditLog(user_id=admin.id, action=f"admin_status_{new_status}", target=item.id, ip=request.client.host if request.client else None))
    db.commit()
    return RedirectResponse(url=f"/admin/items/{item_id}", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/admin/claims", response_class=HTMLResponse)
def admin_claims_page(request: Request, db: Annotated[Session, Depends(get_session)]):
    admin = _get_admin_user_from_cookie(request, db)
    if admin is None:
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    claims = db.exec(select(Claim).order_by(Claim.created_at.desc())).all()  # type: ignore[attr-defined]
    rows = []
    for c in claims:
        rows.append({
            "claim": c,
            "item": db.get(Item, c.item_id),
            "user": db.get(User, c.user_id),
        })
    return templates.TemplateResponse(
        request,
        "admin/claims.html",
        {
            "admin": admin,
            "rows": rows,
            "csrf": _make_csrf(get_settings().JWT_SECRET, admin.username),
        },
    )


@router.post("/admin/claims/{claim_id}/review")
def admin_review_claim_submit(
    claim_id: int,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    decision: str = Form(...),
    admin_note: str = Form(""),
    csrf_token: str = Form(...),
):
    admin = _require_web_admin(request, db)
    _verify_csrf(request, admin, csrf_token)
    claim = db.get(Claim, claim_id)
    if claim is None:
        raise HTTPException(status_code=404, detail="找不到認領申請")
    if decision not in {"approved", "rejected"}:
        raise HTTPException(status_code=400, detail="無效的審核決定")

    claim.status = decision
    claim.admin_note = admin_note.strip() or None
    db.add(claim)

    item = db.get(Item, claim.item_id)
    if item is not None:
        item.status = "returned" if decision == "approved" else "available"
        item.updated_at = utcnow()
        db.add(item)
    db.add(AuditLog(user_id=admin.id, action=f"web_claim_{decision}", target=f"claim:{claim.id}", ip=request.client.host if request.client else None))
    db.commit()

    label = (item.subcategory or item.category or "拾獲物品") if item else "拾獲物品"
    create_and_push_notification(
        db,
        claim.user_id,
        "claim_status",
        "認領申請已核准" if decision == "approved" else "認領申請未通過",
        f"您對「{label}」的認領審核結果：{'通過，請攜帶證件前往領取' if decision == 'approved' else '未通過'}",
        {"claim_id": claim.id, "item_id": claim.item_id, "decision": decision},
    )
    return RedirectResponse(url="/admin/claims", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/admin/lost-reports", response_class=HTMLResponse)
def admin_lost_reports_page(request: Request, db: Annotated[Session, Depends(get_session)]):
    admin = _get_admin_user_from_cookie(request, db)
    if admin is None:
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    reports = db.exec(select(LostReport).order_by(LostReport.created_at.desc())).all()  # type: ignore[attr-defined]
    users = {u.id: u for u in db.exec(select(User)).all() if u.id is not None}
    locs = {l.id: l.name for l in db.exec(select(Location)).all() if l.id is not None}
    return templates.TemplateResponse(
        request,
        "admin/lost_reports.html",
        {"admin": admin, "reports": reports, "users": users, "locs": locs},
    )


@router.get("/admin/locations", response_class=HTMLResponse)
def admin_locations_page(request: Request, db: Annotated[Session, Depends(get_session)]):
    admin = _get_admin_user_from_cookie(request, db)
    if admin is None:
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    locs = db.exec(select(Location).order_by(Location.level, Location.id)).all()
    by_id = {l.id: l.name for l in locs if l.id is not None}
    return templates.TemplateResponse(
        request,
        "admin/locations.html",
        {
            "admin": admin,
            "locs": locs,
            "by_id": by_id,
            "csrf": _make_csrf(get_settings().JWT_SECRET, admin.username),
        },
    )


@router.post("/admin/locations")
def admin_add_location(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    name: str = Form(...),
    parent_id: str = Form(""),
    level: int = Form(1),
    csrf_token: str = Form(...),
):
    admin = _require_web_admin(request, db)
    _verify_csrf(request, admin, csrf_token)
    pid = int(parent_id) if parent_id.strip() else None
    db.add(Location(name=name.strip(), parent_id=pid, level=level))
    db.commit()
    return RedirectResponse(url="/admin/locations", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/admin/users", response_class=HTMLResponse)
def admin_users_page(request: Request, db: Annotated[Session, Depends(get_session)]):
    admin = _get_admin_user_from_cookie(request, db)
    if admin is None:
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    users = db.exec(select(User).order_by(User.id)).all()
    return templates.TemplateResponse(
        request,
        "admin/users.html",
        {
            "admin": admin,
            "users": users,
            "csrf": _make_csrf(get_settings().JWT_SECRET, admin.username),
        },
    )


@router.post("/admin/users")
def admin_create_user(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    username: str = Form(...),
    display_name: str = Form(...),
    role: str = Form("owner"),
    password: str = Form(...),
    csrf_token: str = Form(...),
):
    admin = _require_web_admin(request, db)
    _verify_csrf(request, admin, csrf_token)
    if db.exec(select(User).where(User.username == username.strip())).first() is not None:
        raise HTTPException(status_code=409, detail="帳號名稱已存在")
    db.add(
        User(
            username=username.strip(),
            password_hash=hash_password(password),
            role=role if role in {"admin", "owner"} else "owner",
            display_name=display_name.strip(),
            is_active=True,
        )
    )
    db.commit()
    return RedirectResponse(url="/admin/users", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/admin/users/{user_id}/toggle")
def admin_toggle_user(
    user_id: int,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    csrf_token: str = Form(...),
):
    admin = _require_web_admin(request, db)
    _verify_csrf(request, admin, csrf_token)
    u = db.get(User, user_id)
    if u is not None and u.id != admin.id:
        u.is_active = not u.is_active
        db.add(u)
        db.commit()
    return RedirectResponse(url="/admin/users", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/admin/apk", response_class=HTMLResponse)
def admin_apk_page(request: Request, db: Annotated[Session, Depends(get_session)]):
    admin = _get_admin_user_from_cookie(request, db)
    if admin is None:
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    has_apk, apk_mb, info = load_apk_meta()
    dl_url = get_apk_download_url(request)
    return templates.TemplateResponse(
        request,
        "admin/apk.html",
        {
            "admin": admin,
            "has_apk": has_apk,
            "apk_mb": apk_mb,
            "info": info,
            "dl_url": dl_url,
            "dl_qr_b64": make_qr_base64(dl_url),
            "csrf": _make_csrf(get_settings().JWT_SECRET, admin.username),
        },
    )


@router.post("/admin/apk")
async def admin_upload_apk(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    version_code: int = Form(...),
    version_name: str = Form(...),
    notes: str = Form(""),
    csrf_token: str = Form(...),
    file: UploadFile = File(...),
):
    admin = _require_web_admin(request, db)
    _verify_csrf(request, admin, csrf_token)
    settings = get_settings()
    apk_dir = settings.DATA_DIR / "apk"
    apk_dir.mkdir(parents=True, exist_ok=True)
    raw = await file.read()
    (apk_dir / "lostfound-release.apk").write_bytes(raw)
    (apk_dir / "version.json").write_text(
        json.dumps(
            {
                "version_code": version_code,
                "version_name": version_name.strip(),
                "download_path": "/download/apk",
                "notes": notes.strip() or "系統更新",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return RedirectResponse(url="/admin/apk", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/admin/export/items.csv")
def admin_export_items_csv(request: Request, db: Annotated[Session, Depends(get_session)]):
    _require_web_admin(request, db)
    items = db.exec(select(Item).order_by(Item.created_at.desc())).all()  # type: ignore[attr-defined]
    locs = {l.id: l.name for l in db.exec(select(Location)).all() if l.id is not None}

    buf = StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ID", "狀態", "類別", "子類", "顏色", "材質", "地點", "保管櫃號", "拾獲時間", "相似度", "模式", "描述"])
    for it in items:
        writer.writerow([
            it.id,
            it.status,
            it.category or "",
            it.subcategory or "",
            "/".join(it.colors or []),
            it.material or "",
            locs.get(it.location_id, "") if it.location_id else "",
            it.storage_slot or "",
            it.found_at.isoformat() if it.found_at else "",
            it.quality_score or "",
            it.render_mode or "",
            it.caption or "",
        ])
    data = ("\ufeff" + buf.getvalue()).encode("utf-8")
    return Response(
        content=data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="lostfound_items.csv"'},
    )


@router.get("/download", response_class=HTMLResponse)
def mobile_download_page(request: Request):
    pkg = load_mobile_packages_meta()
    dl_url = get_apk_download_url(request)
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    ios_ota_url = ""
    if pkg["has_ipa"] and scheme == "https" and host:
        from urllib.parse import quote
        manifest_url = f"https://{host}/download/ios/manifest.plist"
        ios_ota_url = f"itms-services://?action=download-manifest&url={quote(manifest_url, safe='')}"
    return templates.TemplateResponse(
        request,
        "admin/download.html",
        {
            **pkg,
            "dl_url": dl_url,
            "dl_qr_b64": make_qr_base64(dl_url),
            "ios_ota_url": ios_ota_url,
        },
    )


@router.get("/download/apk")
def download_apk_file():
    settings = get_settings()
    apk_file = settings.DATA_DIR / "apk" / "lostfound-release.apk"
    if not apk_file.is_file():
        raise HTTPException(status_code=404, detail="尚未發佈 APK 檔案")
    return FileResponse(
        apk_file,
        media_type="application/vnd.android.package-archive",
        filename="shiguang-lostfound.apk",
    )


@router.get("/download/ipa")
def download_ipa_file():
    settings = get_settings()
    ipa_file = settings.DATA_DIR / "apk" / "lostfound-release.ipa"
    if not ipa_file.is_file():
        raise HTTPException(status_code=404, detail="尚未發佈 IPA 檔案")
    return FileResponse(
        ipa_file,
        media_type="application/octet-stream",
        filename="shiguang-lostfound.ipa",
    )


@router.get("/download/ios/manifest.plist")
def download_ios_manifest(request: Request):
    pkg = load_mobile_packages_meta()
    if not pkg["has_ipa"]:
        raise HTTPException(status_code=404, detail="尚未發佈 IPA 檔案")
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    ipa_url = f"https://{host}/download/ipa"
    ver = str(pkg["info"].get("version_name", "1.8.0"))
    plist_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>items</key>
  <array>
    <dict>
      <key>assets</key>
      <array>
        <dict>
          <key>kind</key>
          <string>software-package</string>
          <key>url</key>
          <string>{ipa_url}</string>
        </dict>
      </array>
      <key>metadata</key>
      <dict>
        <key>bundle-identifier</key>
        <string>tw.lostfound.shiguang</string>
        <key>bundle-version</key>
        <string>{ver}</string>
        <key>kind</key>
        <string>software</string>
        <key>title</key>
        <string>拾光 Lost&amp;Found</string>
      </dict>
    </dict>
  </array>
</dict>
</plist>
"""
    return Response(content=plist_xml, media_type="application/xml")


_AI_MODE_LABELS = {
    "auto_ollama_first": "自動備援：Ollama 優先",
    "auto_gemini_first": "自動備援：Gemini 優先",
    "ollama_only": "純本機 Ollama",
    "gemini_only": "純雲端 Gemini",
    "local_clip_only": "純離線 CLIP + 詞庫",
}
_AI_MODE_DESCS = {
    "auto_ollama_first": "優先使用本機 Ollama，失敗或逾時自動切換 Gemini，最後退回 CLIP。",
    "auto_gemini_first": "優先使用雲端 Gemini 極速推論，無金鑰或斷網時退回本機 Ollama。",
    "ollama_only": "資料完全不出內網，強制由本機 Ollama GPU 執行。",
    "gemini_only": "所有智慧聯想與視覺建檔皆使用 Google Gemini API。",
    "local_clip_only": "不呼叫生成式 LLM，純靠 DirectML Chinese-CLIP 與詞庫。",
}


@router.get("/admin/ai", response_class=HTMLResponse)
def admin_ai_page(request: Request, db: Annotated[Session, Depends(get_session)], flash: str = ""):
    admin = _get_admin_user_from_cookie(request, db)
    if admin is None:
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)

    cfg = get_ai_config(db)
    ollama_info = inspect_ollama_runtime(cfg["ollama_base_url"])
    return templates.TemplateResponse(
        request,
        "admin/ai_settings.html",
        {
            "admin": admin,
            "cfg": cfg,
            "gemini_masked": mask_secret(cfg.get("gemini_api_key")),
            "ollama_info": ollama_info,
            "mode_labels": _AI_MODE_LABELS,
            "mode_descs": _AI_MODE_DESCS,
            "flash": flash,
            "csrf": _make_csrf(get_settings().JWT_SECRET, admin.username),
        },
    )


@router.post("/admin/ai/save")
def admin_ai_save(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    csrf_token: str = Form(...),
    ai_provider_mode: str = Form("auto_ollama_first"),
    ollama_base_url: str = Form("http://127.0.0.1:11434"),
    ollama_vision_model: str = Form("gemma4:12b"),
    ollama_text_model: str = Form("gemma4:12b"),
    ollama_keep_alive: str = Form("60m"),
    ollama_timeout_sec: int = Form(45),
    gemini_api_key: str = Form(""),
    clear_gemini_key: str = Form(""),
    gemini_model: str = Form("gemini-3.5-flash-lite"),
):
    admin = _require_web_admin(request, db)
    _verify_csrf(request, admin, csrf_token)

    updates: dict[str, Any] = {
        "ai_provider_mode": ai_provider_mode,
        "ollama_base_url": ollama_base_url,
        "ollama_vision_model": ollama_vision_model,
        "ollama_text_model": ollama_text_model,
        "ollama_keep_alive": ollama_keep_alive,
        "ollama_timeout_sec": ollama_timeout_sec,
        "gemini_model": gemini_model,
    }
    if clear_gemini_key == "1":
        updates["gemini_api_key"] = ""
    elif gemini_api_key.strip():
        updates["gemini_api_key"] = gemini_api_key.strip()

    save_ai_config(db, updates)
    db.add(
        AuditLog(
            user_id=admin.id,
            action="admin_update_ai_settings",
            target=ai_provider_mode,
            ip=request.client.host if request.client else None,
        )
    )
    db.commit()
    return RedirectResponse(url="/admin/ai?flash=AI+%E8%A8%AD%E5%AE%9A%E5%B7%B2%E5%84%B2%E5%AD%98%E4%B8%A6%E5%8D%B3%E6%99%82%E7%94%9F%E6%95%88", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/admin/ai/ollama-models", response_class=HTMLResponse)
def admin_ai_scan_ollama(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    csrf_token: str = Form(...),
    ollama_base_url: str = Form("http://127.0.0.1:11434"),
):
    admin = _require_web_admin(request, db)
    _verify_csrf(request, admin, csrf_token)
    info = inspect_ollama_runtime(ollama_base_url)
    if not info["online"]:
        return HTMLResponse(f'<span style="color:#dc2626;">連線失敗：{info["error"]}</span>')
    if not info["models"]:
        return HTMLResponse('<span style="color:#d97706;">已連線 Ollama，但尚未安裝任何模型。</span>')
    badges = "".join(
        f'<span class="badge" style="margin-right:4px;">{m["name"]}{" [Vision]" if m["has_vision"] else ""}</span>'
        for m in info["models"]
    )
    return HTMLResponse(f"已掃描 {len(info['models'])} 個模型：{badges}")


@router.post("/admin/ai/test", response_class=HTMLResponse)
def admin_ai_test(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    csrf_token: str = Form(...),
    provider: str = Form(...),
):
    admin = _require_web_admin(request, db)
    _verify_csrf(request, admin, csrf_token)
    res = test_provider(provider, db)
    if not res["ok"]:
        return HTMLResponse(f'<div style="color:#dc2626;font-weight:600;">✗ {provider} 測試失敗（{res["latency_ms"]} ms）：{res["error"]}</div>')
    kws = "、".join((res.get("result") or {}).get("suggested_keywords") or [])
    return HTMLResponse(
        f'<div style="color:#16a34a;font-weight:600;">✓ {res["model"]} 回應成功（{res["latency_ms"]} ms）· 關鍵字聯想：{kws}</div>'
    )


@router.post("/admin/ai/reanalyze-items")
def admin_ai_reanalyze_items(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    csrf_token: str = Form(...),
    scope: str = Form("unclassified"),
):
    admin = _require_web_admin(request, db)
    _verify_csrf(request, admin, csrf_token)

    items = db.exec(select(Item).where(Item.status == "available")).all()
    queued = 0
    for it in items:
        src = (it.metrics_json or {}).get("analyzer_source") if isinstance(it.metrics_json, dict) else None
        if scope == "unclassified" and it.category and it.subcategory and src != "offline:clip":
            continue
        db.add(Job(item_id=it.id, type="photo", status="queued", step="queued", progress=0))
        queued += 1
    db.add(
        AuditLog(
            user_id=admin.id,
            action="admin_reanalyze_items",
            target=f"{scope}:{queued}",
            ip=request.client.host if request.client else None,
        )
    )
    db.commit()
    return RedirectResponse(url=f"/admin/ai?flash=%E5%B7%B2%E6%8E%92%E5%85%A5+{queued}+%E4%BB%B6%E7%89%A9%E5%93%81%E9%87%8D%E6%96%B0%E5%88%86%E6%9E%90", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/admin/items/{item_id}/delete")
def admin_delete_item(
    item_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    csrf_token: str = Form(...),
):
    admin = _require_web_admin(request, db)
    _verify_csrf(request, admin, csrf_token)
    delete_item_permanently(db, item_id)
    db.add(
        AuditLog(
            user_id=admin.id,
            action="admin_delete_item",
            target=item_id,
            ip=request.client.host if request.client else None,
        )
    )
    db.commit()
    return RedirectResponse(url="/admin/items", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/admin/items/seed-samples")
def admin_seed_samples(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    csrf_token: str = Form(...),
):
    from app.seed import seed_sample_items

    admin = _require_web_admin(request, db)
    _verify_csrf(request, admin, csrf_token)
    count = seed_sample_items(db)
    db.add(
        AuditLog(
            user_id=admin.id,
            action="admin_seed_samples",
            target=str(count),
            ip=request.client.host if request.client else None,
        )
    )
    db.commit()
    return RedirectResponse(url="/admin/items", status_code=status.HTTP_303_SEE_OTHER)
