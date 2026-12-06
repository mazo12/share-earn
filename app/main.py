"""FastAPI application factory."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import telegram_bot
from .config import BASE_DIR, config
from .db import SessionLocal
from .models import MediaFile, Setting
from .security import csrf_protect
from .services.seed import init_db
from .services.settings import load_settings
from .web import AdminRequired, LoginRequired, render

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    try:
        await telegram_bot.startup()   # webhook mode only (free hosting); no-op otherwise
    except Exception:
        logging.getLogger(__name__).exception("telegram bot startup failed; web app continues without bot")
    try:
        yield
    finally:
        await telegram_bot.shutdown()


def create_app() -> FastAPI:
    app = FastAPI(title="ShareEarn", lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)

    @app.middleware("http")
    async def maintenance_and_headers(request: Request, call_next):
        path = request.url.path
        if not path.startswith(("/admin", "/static", "/media", "/m/", "/healthz", "/lang/", "/tg/")):
            with SessionLocal() as db:
                row = db.get(Setting, "maintenance")
                on = bool(row and row.value in ("1", "true", "on"))
                if on and not request.session.get("aid"):
                    s = load_settings(db)
                    resp = render(request, "maintenance.html", s=s, status_code=503)
                    return resp
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        # Allow embedding only by ourselves and Telegram (Mini App in Telegram Web)
        response.headers.setdefault(
            "Content-Security-Policy",
            "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org")
        return response

    app.add_middleware(
        SessionMiddleware, secret_key=config.SECRET_KEY, session_cookie="se_session",
        max_age=30 * 24 * 3600, same_site=config.SESSION_SAMESITE,
        https_only=config.SESSION_HTTPS_ONLY or config.SESSION_SAMESITE == "none",
    )

    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")
    if config.UPLOAD_DIR.is_dir():  # local video uploads (VPS). Disabled on ephemeral hosting.
        app.mount("/media", StaticFiles(directory=str(config.UPLOAD_DIR)), name="media")

    from .routers import admin, auth, public, tg_webhook, user, watch

    deps = [Depends(csrf_protect)]
    app.include_router(public.router, dependencies=deps)
    app.include_router(auth.router, dependencies=deps)
    app.include_router(user.router, dependencies=deps)
    app.include_router(watch.router, dependencies=deps)
    app.include_router(admin.router, dependencies=deps)
    # Telegram -> us. Authenticated by secret path + secret header, so no CSRF/session involved.
    app.include_router(tg_webhook.router)

    @app.api_route("/healthz", methods=["GET", "HEAD"])
    def healthz(db: int = 0):
        """Render health check. Cheap by default (doesn't wake Neon); /healthz?db=1 pings the DB."""
        if db:
            from sqlalchemy import text
            with SessionLocal() as s:
                s.execute(text("SELECT 1"))
        return {"ok": True}

    @app.get("/m/{key}")
    def media_db(key: str):
        """Images stored in the DB (logo, thumbnails) - survive ephemeral disks."""
        if len(key) > 64:
            raise HTTPException(404)
        with SessionLocal() as db:
            m = db.get(MediaFile, key)
            if m is None:
                raise HTTPException(404)
            return Response(m.data, media_type=m.content_type, headers={
                "Cache-Control": "public, max-age=31536000, immutable",
                "Content-Security-Policy": "default-src 'none'"})

    @app.exception_handler(LoginRequired)
    async def _login_required(request: Request, exc: LoginRequired):
        return RedirectResponse(f"/login?next={exc.next_url}", status_code=303)

    @app.exception_handler(AdminRequired)
    async def _admin_required(request: Request, exc: AdminRequired):
        return RedirectResponse("/admin/login", status_code=303)

    @app.exception_handler(HTTPException)
    async def _http_exc(request: Request, exc: HTTPException):
        wants_json = (request.url.path.startswith("/api/") or request.url.path.startswith("/auth/telegram")
                      or "application/json" in request.headers.get("accept", ""))
        if wants_json:
            return JSONResponse({"ok": False, "detail": exc.detail}, status_code=exc.status_code)
        with SessionLocal() as db:
            s = load_settings(db)
        key = {404: "not_found", 429: "too_many"}.get(exc.status_code, "error")
        return render(request, "error.html", {"code": exc.status_code, "key": key,
                                              "detail": exc.detail}, s=s,
                      status_code=exc.status_code)

    from starlette.exceptions import HTTPException as StarletteHTTPException

    @app.exception_handler(StarletteHTTPException)
    async def _starlette_exc(request: Request, exc: StarletteHTTPException):
        return await _http_exc(request, HTTPException(exc.status_code, exc.detail))

    return app


app = create_app()
