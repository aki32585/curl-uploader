import re
from email.message import Message

from fastapi import APIRouter, Request
from python_multipart import MultipartParser
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import parse_options_header
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse, PlainTextResponse, Response

from app.api.urls import download_url
from app.core.logging import operation
from app.core.storage import Storage, StorageError, Upload
from app.db.models import StoredFile

router = APIRouter()
MAX_FORM_OVERHEAD = 64 * 1024
MAX_PART_HEADERS = 16 * 1024
BOUNDARY = re.compile(rb"[a-zA-Z0-9'()+_,./:=? -]{1,70}")


def content_length(request: Request) -> int | None:
    value = request.headers.get("content-length")
    if value is None:
        return None
    if not re.fullmatch(r"[0-9]{1,19}", value):
        raise StorageError(400, "Content-Lengthが無効です。")
    return int(value)


def upload_response(request: Request, file: StoredFile) -> Response:
    url = download_url(request, file.id)
    headers = {"Location": url}
    operation("upload", "ok", id=file.id, size=file.size_bytes)
    for value in request.headers.get("accept", "").split(","):
        media, *params = value.lower().split(";")
        if media.strip() == "application/json":
            quality = next(
                (
                    param.strip()[2:]
                    for param in params
                    if param.strip().startswith("q=")
                ),
                "1",
            )
            try:
                accepts_json = 0 < float(quality) <= 1
            except ValueError:
                accepts_json = False
            if accepts_json:
                retention = request.app.state.storage.settings.retention_hours
                return JSONResponse(
                    file.public(retention, url), status_code=201, headers=headers
                )
    return PlainTextResponse(url + "\n", status_code=201, headers=headers)


def invalid_form() -> StorageError:
    return StorageError(400, "multipartフォームにファイルを1件指定してください。")


class MultipartUpload:
    def __init__(self, store: Storage, boundary: bytes):
        self.store = store
        self.upload: Upload | None = None
        self.ended = False
        self.received = 0
        self.header_size = 0
        self.headers: dict[bytes, bytes] = {}
        self.field = bytearray()
        self.value = bytearray()
        self.parser = MultipartParser(
            boundary,
            {
                "on_part_begin": self.part_begin,
                "on_header_field": lambda data, start, end: self.header_data(
                    self.field, data, start, end
                ),
                "on_header_value": lambda data, start, end: self.header_data(
                    self.value, data, start, end
                ),
                "on_header_end": self.header_end,
                "on_headers_finished": self.headers_finished,
                "on_part_data": self.part_data,
                "on_end": self.end,
            },
        )

    def part_begin(self) -> None:
        if self.upload is not None:
            raise invalid_form()

    def header_data(self, target: bytearray, data: bytes, start: int, end: int) -> None:
        self.header_size += end - start
        if self.header_size > MAX_PART_HEADERS:
            raise invalid_form()
        target.extend(data[start:end])

    def header_end(self) -> None:
        key = bytes(self.field).lower()
        if key in self.headers or len(self.headers) >= 16:
            raise invalid_form()
        self.headers[key] = bytes(self.value)
        self.field.clear()
        self.value.clear()

    def headers_finished(self) -> None:
        try:
            disposition = self.headers.get(b"content-disposition", b"").decode("utf-8")
        except UnicodeDecodeError as error:
            raise invalid_form() from error
        message = Message()
        message["Content-Disposition"] = disposition
        params = message.get_params(header="Content-Disposition", failobj=[])
        values = dict(params[1:])
        filename = values.get("filename")
        if (
            not params
            or params[0][0].lower() != "form-data"
            or len(values) != len(params) - 1
            or values.get("name") != "file"
            or not isinstance(filename, str)
        ):
            raise invalid_form()
        content_type = self.headers.get(b"content-type", b"").decode("latin-1") or None
        self.upload = self.store.begin(filename, content_type)

    def part_data(self, data: bytes, start: int, end: int) -> None:
        if self.upload is None:
            raise invalid_form()
        self.upload.write(memoryview(data)[start:end])

    def end(self) -> None:
        self.ended = True

    def write(self, data: bytes) -> None:
        self.received += len(data)
        self.parser.write(data)
        if self.received - (self.upload.size if self.upload else 0) > MAX_FORM_OVERHEAD:
            raise invalid_form()


@router.post("/api/upload")
async def multipart_upload(request: Request) -> Response:
    content_type, params = parse_options_header(request.headers.get("content-type"))
    boundary = params.get(b"boundary", b"")
    if content_type != b"multipart/form-data" or not BOUNDARY.fullmatch(boundary):
        raise invalid_form()
    store = request.app.state.storage
    length = content_length(request)
    if length is not None and length > store.settings.file_limit + MAX_FORM_OVERHEAD:
        raise StorageError(413, "ファイルサイズの上限を超えています。")
    form = MultipartUpload(store, boundary)
    try:
        async for chunk in request.stream():
            if chunk:
                await run_in_threadpool(form.write, chunk)
        if not form.ended or form.upload is None:
            raise invalid_form()
        file = await run_in_threadpool(form.upload.commit)
    except MultipartParseError as error:
        raise invalid_form() from error
    except ClientDisconnect as error:
        raise StorageError(400, "アップロードが中断されました。") from error
    finally:
        if form.upload is not None:
            form.upload.close()
    return upload_response(request, file)


@router.put("/")
async def unnamed_upload(request: Request) -> Response:
    return await raw_upload(request)


@router.put("/{filename:path}")
async def named_upload(request: Request, filename: str) -> Response:
    return await raw_upload(request, filename)


async def raw_upload(request: Request, filename: str | None = None) -> Response:
    upload = None
    try:
        length = content_length(request)
        upload = request.app.state.storage.begin(
            filename, request.headers.get("content-type"), length
        )
        async for chunk in request.stream():
            if chunk:
                await run_in_threadpool(upload.write, chunk)
        if length is not None and length != upload.size:
            raise StorageError(400, "転送されたサイズがContent-Lengthと一致しません。")
        file = await run_in_threadpool(upload.commit)
    except ClientDisconnect as error:
        raise StorageError(400, "アップロードが中断されました。") from error
    finally:
        if upload is not None:
            upload.close()
    return upload_response(request, file)
