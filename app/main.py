import errno
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.datastructures import MutableHeaders
from starlette.responses import FileResponse, JSONResponse
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api import files, settings, upload
from app.core.cleanup import Cleanup
from app.core.config import Config
from app.core.logging import operation
from app.core.storage import Storage, StorageError

STATIC = Path(__file__).with_name("static")


class SecurityHeaders:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_headers)


def action_name(request: Request) -> str:
    return getattr(request.scope.get("endpoint"), "__name__", request.method)


def create_app(config: Config | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.config = config or Config.from_env()
        if not app.state.config.admin_token:
            operation("admin_disabled", "not_configured")
        with Storage(app.state.config.data_dir) as storage:
            app.state.storage = storage
            app.state.cleanup = Cleanup(storage)
            try:
                yield
            finally:
                await app.state.cleanup.stop()

    app = FastAPI(
        title="curl-uploader",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )
    app.add_middleware(SecurityHeaders)

    @app.exception_handler(StorageError)
    async def storage_error(request: Request, error: StorageError) -> JSONResponse:
        operation(action_name(request), "rejected", status=error.status)
        return JSONResponse({"detail": error.detail}, status_code=error.status)

    @app.exception_handler(OSError)
    @app.exception_handler(sqlite3.Error)
    async def disk_error(
        request: Request, error: OSError | sqlite3.Error
    ) -> JSONResponse:
        full = getattr(error, "errno", None) in {errno.ENOSPC, errno.EDQUOT} or (
            getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL
        )
        status = 507 if full else 500
        operation(action_name(request), "failed", status=status)
        detail = (
            "保存先の空き容量が不足しています。"
            if full
            else "ストレージ操作に失敗しました。"
        )
        return JSONResponse({"detail": detail}, status_code=status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(
        _request: Request, _error: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse({"detail": "パラメーターが無効です。"}, status_code=400)

    app.include_router(files.router)
    app.include_router(settings.router)

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(
            STATIC / "index.html",
            headers={
                "Content-Security-Policy": (
                    "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
                ),
                "Referrer-Policy": "no-referrer",
            },
        )

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/{unknown:path}", include_in_schema=False)
    def not_found(unknown: str) -> JSONResponse:
        return JSONResponse({"detail": "ページが見つかりません。"}, status_code=404)

    app.include_router(upload.router)
    return app


app = create_app()
