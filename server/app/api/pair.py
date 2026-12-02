import base64
import hashlib
from io import BytesIO
import json
from typing import Annotated

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.responses import HTMLResponse
import qrcode
from sqlmodel import Session

from app.config import get_settings
from app.db import get_session
from app.models import User
from app.security import decode_access_token

router = APIRouter(tags=["pair"])


def _require_admin_pair(
    db: Annotated[Session, Depends(get_session)],
    token: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
) -> User:
    raw = token
    if not raw and authorization and authorization.lower().startswith("bearer "):
        raw = authorization[7:].strip()
    if not raw:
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
    _: Annotated[User, Depends(_require_admin_pair)],
):
    settings = get_settings()
    lan_url = settings.LAN_URL or f"https://127.0.0.1:{settings.PORT}"
    payload: dict[str, str] = {
        "lan": lan_url,
        "sha256": _cert_sha256_hex(),
    }
    if settings.WAN_HOST.strip():
        payload["wan"] = f"https://{settings.WAN_HOST.strip()}:{settings.PORT}"

    qr = qrcode.QRCode(box_size=8, border=2)
    qr.add_data(json.dumps(payload, ensure_ascii=False))
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    html = f"""<!doctype html>
<html lang="zh-Hant">
<head><meta charset="utf-8"><title>拾光 Lost&amp;Found 伺服器配對</title></head>
<body style="font-family:sans-serif;text-align:center;padding:32px;">
  <h1>拾光 Lost&amp;Found 伺服器配對 QR Code</h1>
  <p>請使用 Android App 掃描下方條碼完成配對</p>
  <img src="data:image/png;base64,{b64}" alt="Pair QR" />
  <pre style="text-align:left;display:inline-block;background:#f4f4f5;padding:12px;border-radius:8px;">{json.dumps(payload, ensure_ascii=False, indent=2)}</pre>
</body>
</html>"""
    return HTMLResponse(content=html)
