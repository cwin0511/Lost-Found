import asyncio
from contextlib import asynccontextmanager
import ipaddress

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api import app_info, auth, claims, files, items, locations, lost_reports, notifications, pair, search, worker
from app.config import get_settings
from app.db import init_db
from app.ws import hub


def get_client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _ip_in_cidrs(ip_str: str, cidrs: list[str]) -> bool:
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


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    hub.set_loop(asyncio.get_running_loop())
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="拾光 Lost&Found API", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def admin_ip_and_security_headers(request: Request, call_next):
        path = request.url.path
        if path.startswith("/admin") or path.startswith("/pair"):
            settings = get_settings()
            client_ip = get_client_ip(request)
            if not _ip_in_cidrs(client_ip, settings.admin_cidrs):
                resp = JSONResponse(
                    status_code=403,
                    content={"detail": "管理介面僅限內網存取"},
                )
                resp.headers["X-Content-Type-Options"] = "nosniff"
                resp.headers["X-Frame-Options"] = "DENY"
                resp.headers["Referrer-Policy"] = "no-referrer"
                resp.headers["Strict-Transport-Security"] = "max-age=31536000"
                return resp

        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.get("/api/health")
    def health():
        return {"ok": True, "version": "0.1.0"}

    app.include_router(auth.router)
    app.include_router(items.router)
    app.include_router(files.router)
    app.include_router(locations.router)
    app.include_router(search.router)
    app.include_router(claims.router)
    app.include_router(lost_reports.router)
    app.include_router(notifications.router)
    app.include_router(app_info.router)
    app.include_router(worker.router)
    app.include_router(pair.router)
    return app


app = create_app()
