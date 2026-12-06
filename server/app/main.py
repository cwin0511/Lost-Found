import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlmodel import Session
import uvicorn

from app.admin.router import router as admin_router
from app.api import app_info, auth, claims, files, items, locations, lost_reports, notifications, pair, search, worker
from app.apk_http import create_apk_http_app, ip_in_cidrs
from app.config import get_settings
from app.db import get_engine, init_db
from app.retention import run_retention_sweep
from app.ws import hub


def get_client_ip(request: Request) -> str:
    host = request.client.host if request.client else ""
    if host in ("127.0.0.1", "::1"):
        cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
        if cf_ip:
            return cf_ip
        xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        if xff:
            return xff
    return host


_ip_in_cidrs = ip_in_cidrs


async def _daily_retention_loop() -> None:
    while True:
        await asyncio.sleep(24 * 3600)
        try:
            with Session(get_engine()) as db:
                run_retention_sweep(db)
        except Exception:
            pass


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    hub.set_loop(asyncio.get_running_loop())
    try:
        with Session(get_engine()) as db:
            run_retention_sweep(db)
    except Exception:
        pass
    task = asyncio.create_task(_daily_retention_loop())

    apk_server: uvicorn.Server | None = None
    apk_task: asyncio.Task | None = None
    settings = get_settings()
    if os.environ.get("PYTEST_CURRENT_TEST") is None and settings.APK_HTTP_PORT > 0:
        cfg = uvicorn.Config(
            create_apk_http_app(),
            host="0.0.0.0",
            port=settings.APK_HTTP_PORT,
            log_level="info",
        )
        apk_server = uvicorn.Server(cfg)
        apk_task = asyncio.create_task(apk_server.serve())

    try:
        yield
    finally:
        task.cancel()
        if apk_server is not None:
            apk_server.should_exit = True
        if apk_task is not None:
            try:
                await apk_task
            except Exception:
                pass


def create_app() -> FastAPI:
    app = FastAPI(title="拾光 Lost&Found API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(GZipMiddleware, minimum_size=512)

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

    static_dir = Path(__file__).resolve().parent / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    app.include_router(admin_router)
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
