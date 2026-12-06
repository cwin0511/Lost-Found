import hashlib
import json
from typing import Annotated

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse
from sqlmodel import Session

from app.admin.router import _get_admin_user_from_cookie
from app.apk_http import get_apk_download_url, make_qr_base64, resolve_lan_host
from app.config import get_settings
from app.db import get_session
from app.models import User
from app.security import decode_access_token

router = APIRouter(tags=["pair"])


def _require_admin_pair(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    token: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
) -> User:
    raw = token
    if not raw and authorization and authorization.lower().startswith("bearer "):
        raw = authorization[7:].strip()
    if not raw:
        cookie_admin = _get_admin_user_from_cookie(request, db)
        if cookie_admin is not None:
            return cookie_admin
        accept = (request.headers.get("accept") or "").lower()
        if "text/html" in accept:
            raise HTTPException(
                status_code=status.HTTP_303_SEE_OTHER,
                headers={"Location": "/admin/login?next=/pair"},
            )
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="需要管理員登入")
    payload = decode_access_token(raw)
    user = db.get(User, int(payload["sub"]))
    if user is None or not user.is_active or user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="需要管理員權限")
    return user


def _cert_sha256_hex() -> str:
    settings = get_settings()
    cert_path = settings.certs_dir / "server.crt"
    if not cert_path.is_file():
        return ""
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    return hashlib.sha256(cert.public_bytes(Encoding.DER)).hexdigest()


@router.get("/pair", response_class=HTMLResponse)
def pair_page(
    request: Request,
    _: Annotated[User, Depends(_require_admin_pair)],
):
    settings = get_settings()
    host = resolve_lan_host(request)
    lan_url = f"https://{host}:{settings.PORT}"
    payload: dict[str, str] = {
        "lan": lan_url,
        "sha256": _cert_sha256_hex(),
    }
    raw_wan = settings.WAN_HOST.strip()
    if raw_wan:
        payload["wan"] = (
            raw_wan.rstrip("/")
            if raw_wan.startswith(("https://", "http://"))
            else f"https://{raw_wan}:{settings.PORT}"
        )

    dl_url = f"{payload['wan']}/download" if payload.get("wan") else get_apk_download_url(request)
    dl_qr_b64 = make_qr_base64(dl_url)
    pair_qr_b64 = make_qr_base64(json.dumps(payload, ensure_ascii=False))
    subtitle = (
        "支援內網 Wi-Fi 與外網 4G/5G，請依序掃描以下兩組 QR Code 完成安裝與配對："
        if payload.get("wan")
        else "請先讓手機連上同一區網 Wi-Fi，再依序完成以下兩步驟："
    )

    html = f"""<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8">
  <title>拾光 Lost&amp;Found 下載與伺服器配對</title>
  <style>
    body {{ font-family:"Microsoft JhengHei",sans-serif; background:#f8fafc; color:#0f172a; margin:0; padding:28px; text-align:center; }}
    .grid {{ display:flex; flex-wrap:wrap; justify-content:center; gap:24px; max-width:920px; margin:20px auto; }}
    .card {{ background:#fff; border-radius:16px; padding:24px; width:400px; box-shadow:0 4px 18px rgba(15,23,42,.08); }}
    .btn {{ display:inline-block; margin-top:10px; padding:8px 14px; background:#0f766e; color:#fff; border-radius:8px; text-decoration:none; font-size:13px; font-weight:600; }}
    .warn {{ font-size:13px; color:#b45309; background:#fef3c7; padding:8px 10px; border-radius:8px; }}
    .hint {{ font-size:12.5px; color:#475569; margin:10px 0 0; }}
  </style>
</head>
<body>
  <h1 style="color:#0f766e;margin-bottom:6px;">拾光 Lost&amp;Found 手機安裝與配對中心</h1>
  <p style="color:#475569;margin-top:0;">{subtitle}</p>
  <div class="grid">
    <div class="card">
      <h2 style="margin-top:0;color:#0f766e;">步驟 1：下載安裝 APK</h2>
      <p style="font-size:14px;">用手機<strong>系統相機／掃一掃</strong>掃描下載 App（支援外網下載）</p>
      <img src="data:image/png;base64,{dl_qr_b64}" alt="APK Download QR" style="max-width:240px;" />
      <p class="hint">已隱藏伺服器位址，請直接掃碼下載安裝</p>
      <a class="btn" href="data:image/png;base64,{dl_qr_b64}" download="shiguang-apk-qr.png">儲存下載 QR 圖片</a>
    </div>
    <div class="card">
      <h2 style="margin-top:0;color:#0f766e;">步驟 2：App 內安全配對</h2>
      <p class="warn">此條碼含加密憑證指紋，請在安裝完成後打開「拾光 App」內建掃碼器掃描，勿用系統相機。</p>
      <img src="data:image/png;base64,{pair_qr_b64}" alt="Pair QR" style="max-width:240px;" />
      <p class="hint">已封裝內外網與憑證資訊（不公開明文網址）</p>
      <div style="margin-top:4px;">
        <a class="btn" href="data:image/png;base64,{pair_qr_b64}" download="shiguang-pair-qr.png">儲存配對 QR 圖片</a>
      </div>
    </div>
  </div>
</body>
</html>"""
    return HTMLResponse(content=html)
