from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool

from app.core.auth import require_admin
from app.core.config import Settings
from app.core.logging import operation
from app.core.storage import StorageError

router = APIRouter()


@router.get("/api/settings", dependencies=[Depends(require_admin)])
def get_settings(request: Request) -> Settings:
    return request.app.state.storage.settings


@router.put("/api/settings", dependencies=[Depends(require_admin)])
async def update_settings(request: Request, settings: Settings) -> Settings:
    if settings.model_fields_set != type(settings).model_fields.keys():
        raise StorageError(400, "4項目の設定をすべて指定してください。")
    await run_in_threadpool(request.app.state.storage.update_settings, settings)
    request.app.state.cleanup.wake.set()
    operation("update_settings", "ok")
    return settings


@router.get("/api/status")
def get_status(request: Request) -> dict[str, int]:
    return request.app.state.storage.status()
