from __future__ import annotations

import base64
from io import BytesIO
import ipaddress
import json
from pathlib import Path
import socket
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
import qrcode

from app.config import get_settings

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def ip_in_cidrs(ip_str: str, cidrs: list[str]) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    for cidr in cidrs:
        try:
            if addr in ipaddress.ip_network(cidr, strict=False):
                return True
        except ValueError:
            continue
    return False


def detect_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            obj = ipaddress.ip_address(ip)
            if obj.is_private and not obj.is_loopback:
                return ip
    except Exception:
        pass
    return "127.0.0.1"


def resolve_lan_host(request: Request | None = None) -> str:
    settings = get_settings()
    lan_url = settings.LAN_URL.strip()
    if lan_url:
        host = urlparse(lan_url).hostname or ""
        if host and host not in {"127.0.0.1", "localhost", "::1"}:
            return host
    if request is not None:
        r_host = request.url.hostname or ""
        try:
            ip_obj = ipaddress.ip_address(r_host)
            if ip_obj.is_private and not ip_obj.is_loopback:
                return r_host
        except ValueError:
            pass
    return detect_lan_ip()


def get_apk_download_url(request: Request | None = None) -> str:
    settings = get_settings()
    host = resolve_lan_host(request)
    if settings.APK_HTTP_PORT > 0:
        return f"http://{host}:{settings.APK_HTTP_PORT}/download"
    return f"https://{host}:{settings.PORT}/download"


def make_qr_base64(text: str) -> str:
    qr = qrcode.QRCode(box_size=8, border=2)
    qr.add_data(text)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def load_apk_meta() -> tuple[bool, float, dict]:
    settings = get_settings()
    apk_file = settings.DATA_DIR / "apk" / "lostfound-release.apk"
    ver_file = settings.DATA_DIR / "apk" / "version.json"
    info = (
        json.loads(ver_file.read_text(encoding="utf-8-sig"))
        if ver_file.is_file()
        else {
            "version_code": 1,
            "version_name": "1.0.0",
            "notes": "拾光 Android App",
        }
    )
    has_apk = apk_file.is_file()
    apk_mb = round(apk_file.stat().st_size / (1024 * 1024), 2) if has_apk else 0.0
    return has_apk, apk_mb, info


def load_mobile_packages_meta() -> dict:
    has_apk, apk_mb, info = load_apk_meta()
    settings = get_settings()
    ipa_file = settings.DATA_DIR / "apk" / "lostfound-release.ipa"
    has_ipa = ipa_file.is_file()
    ipa_mb = round(ipa_file.stat().st_size / (1024 * 1024), 2) if has_ipa else 0.0
    return {
        "has_apk": has_apk,
        "apk_mb": apk_mb,
        "has_ipa": has_ipa,
        "ipa_mb": ipa_mb,
        "info": info,
    }


def create_apk_http_app() -> FastAPI:
    app = FastAPI(title="拾光 Lost&Found 內網 APK 引導下載", docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def lan_only_guard(request: Request, call_next):
        settings = get_settings()
        client_ip = request.client.host if request.client else ""
        if not ip_in_cidrs(client_ip, settings.admin_cidrs):
            return JSONResponse(status_code=403, content={"detail": "APK 下載僅限內網存取"})
        return await call_next(request)

    @app.get("/")
    def root_redirect():
        return RedirectResponse(url="/download")

    @app.get("/download", response_class=HTMLResponse)
    def http_download_page(request: Request):
        pkg = load_mobile_packages_meta()
        dl_url = get_apk_download_url(request)
        return templates.TemplateResponse(
            request,
            "admin/download.html",
            {
                **pkg,
                "dl_url": dl_url,
                "dl_qr_b64": make_qr_base64(dl_url),
                "ios_ota_url": "",
            },
        )

    @app.get("/download/apk")
    def http_download_apk():
        settings = get_settings()
        apk_file = settings.DATA_DIR / "apk" / "lostfound-release.apk"
        if not apk_file.is_file():
            raise HTTPException(status_code=404, detail="尚未發佈 APK 檔案")
        return FileResponse(
            apk_file,
            media_type="application/vnd.android.package-archive",
            filename="shiguang-lostfound.apk",
        )

    @app.get("/download/ipa")
    def http_download_ipa():
        settings = get_settings()
        ipa_file = settings.DATA_DIR / "apk" / "lostfound-release.ipa"
        if not ipa_file.is_file():
            raise HTTPException(status_code=404, detail="尚未發佈 IPA 檔案")
        return FileResponse(
            ipa_file,
            media_type="application/octet-stream",
            filename="shiguang-lostfound.ipa",
        )

    return app
