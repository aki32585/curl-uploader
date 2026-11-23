from typing import Annotated, BinaryIO, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from starlette.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from app.api.urls import download_url
from app.core.auth import require_admin
from app.core.logging import operation
from app.core.storage import StorageError, is_id

router = APIRouter()


@router.get("/api/files")
def list_files(
    request: Request,
    q: Annotated[str, Query(max_length=255)] = "",
    sort: Literal["filename", "size", "uploaded_at"] = "uploaded_at",
    order: Literal["asc", "desc"] = "desc",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
) -> dict:
    files, total, retention = request.app.state.storage.list_files(
        q, sort, order, limit, offset
    )
    return {
        "items": [
            file.public(retention, download_url(request, file.id)) for file in files
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


class DownloadResponse(StreamingResponse):
    def __init__(self, stream: BinaryIO, filename: str, size: int):
        self.stream = stream
        if filename.isascii():
            escaped = filename.replace('"', r"\"")
            disposition = f'attachment; filename="{escaped}"'
        else:
            disposition = f"attachment; filename*=UTF-8''{quote(filename, safe='')}"
        super().__init__(
            iter(lambda: stream.read(256 * 1024), b""),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": disposition,
                "Content-Length": str(size),
            },
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.stream.close()


@router.get("/api/files/{file_id}")
def download_file(request: Request, file_id: str) -> DownloadResponse:
    if not is_id(file_id):
        raise StorageError(404, "ファイルが見つかりません。")
    file, stream = request.app.state.storage.open_download(file_id)
    operation("download_started", "ok", id=file_id, size=file.size_bytes)
    return DownloadResponse(stream, file.filename, file.size_bytes)


@router.delete("/api/files/{file_id}", dependencies=[Depends(require_admin)])
def delete_file(request: Request, file_id: str) -> Response:
    if not is_id(file_id):
        raise StorageError(404, "ファイルが見つかりません。")
    request.app.state.storage.delete(file_id)
    return Response(status_code=204)
