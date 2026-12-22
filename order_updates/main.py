from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from http import HTTPStatus
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import api, reconcile, webhooks
from .auth import AdminAuth
from .config import Settings
from .db import Database
from .errors import ApiError
from .middleware import HardeningMiddleware
from .ratelimit import RateLimiter
from .sentclient import SentClient, SentGateway
from .state import AppState
from .updates import OrderService

log = logging.getLogger("order_updates")

STATIC_DIR = Path(__file__).parent / "static"
ORDER_WINDOW_SECONDS = 60 * 60


def _page(name: str) -> FileResponse:
    path = STATIC_DIR / name
    if not path.is_file():
        raise ApiError(404, "That page is not available.", "not_found")
    return FileResponse(path)


def _error(status: int, message: str, code: str | None = None) -> JSONResponse:
    body = {"error": message, **({"code": code} if code else {})}
    return JSONResponse(body, status_code=status)


def create_app(settings: Settings | None = None, sent_client: SentGateway | None = None) -> FastAPI:
    settings = settings or Settings()
    db = Database(settings.resolved_database_url)
    gateway = sent_client or SentClient(settings.sent_dm_api_key, settings.sent_sandbox)
    state = AppState(
        settings=settings,
        db=db,
        gateway=gateway,
        service=OrderService(settings, gateway),
        auth=AdminAuth(settings.admin_password, settings.proxy_hops),
        order_limiter=RateLimiter(settings.orders_per_hour_per_ip, ORDER_WINDOW_SECONDS),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        for warning in settings.startup_warnings():
            print(f"Warning: {warning}", file=sys.stderr, flush=True)
        sweeper = asyncio.create_task(reconcile.run_forever(db, state.service))
        yield
        sweeper.cancel()
        with suppress(asyncio.CancelledError):
            await sweeper
        db.dispose()

    app = FastAPI(title="Order updates", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.services = state
    app.add_middleware(HardeningMiddleware)

    @app.exception_handler(ApiError)
    async def api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return _error(exc.status, exc.message, exc.code)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 413:
            return _error(413, "The request is too large.", "too_large")
        message = (
            exc.detail if isinstance(exc.detail, str) and exc.status_code != 404 else HTTPStatus(exc.status_code).phrase
        )
        return _error(exc.status_code, "Not found." if exc.status_code == 404 else message)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        return _error(400, "The request is not valid. Check the fields and try again.", "invalid_input")

    @app.exception_handler(Exception)
    async def unexpected(_request: Request, exc: Exception) -> JSONResponse:
        log.error("Unhandled error", exc_info=exc)
        return _error(500, "Something went wrong on the server. Try again.", "server_error")

    app.include_router(api.public)
    app.include_router(api.session_router)
    app.include_router(api.admin)
    app.include_router(webhooks.router)

    @app.get("/healthz")
    def healthz() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/", include_in_schema=False)
    def dashboard() -> FileResponse:
        return _page("index.html")

    @app.get("/login", include_in_schema=False)
    def login_page() -> FileResponse:
        return _page("login.html")

    @app.get("/track/{token}", include_in_schema=False)
    def track_page(token: str) -> FileResponse:
        return _page("track.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


def __getattr__(name: str) -> FastAPI:
    if name == "app":
        created = create_app()
        globals()["app"] = created
        return created
    raise AttributeError(name)
