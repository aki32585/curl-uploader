from unittest.mock import PropertyMock

import anyio
import pytest

from app.core.config import Config, Settings
from app.main import create_app


@pytest.fixture
def anyio_backend():
    return "asyncio"


def body(data, more=False):
    return {"type": "http.request", "body": data, "more_body": more}


async def request(app, receive, path="/stream.bin", method="PUT", headers=()):
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "scheme": "http",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(b"host", b"localhost"), *headers],
        "client": ("127.0.0.1", 12345),
    }
    messages = []

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    return messages[0]["status"]


def receiver(*messages):
    pending = iter(messages)

    async def receive():
        return next(pending)

    return receive


@pytest.mark.anyio
async def test_chunked_limit_and_disconnected_upload(tmp_path, monkeypatch):
    app = create_app(Config(tmp_path))
    monkeypatch.setattr(Settings, "file_limit", PropertyMock(return_value=6))
    async with app.router.lifespan_context(app):
        store = app.state.storage
        too_big = receiver(body(b"1234", more=True), body(b"567"))
        assert await request(app, too_big) == 413
        disconnected = receiver(body(b"abc", more=True), {"type": "http.disconnect"})
        assert await request(app, disconnected) == 400
        assert len(list(store.incoming.iterdir())) == 0
        assert len(list(store.files.iterdir())) == 0
        assert store.status()["reserved_bytes"] == 0
        assert store.list_files("", "size", "asc", 10, 0)[1] == 0


@pytest.mark.anyio
@pytest.mark.parametrize("with_length", [True, False])
async def test_concurrent_uploads_cannot_exceed_capacity(
    tmp_path, monkeypatch, with_length
):
    app = create_app(Config(tmp_path))
    monkeypatch.setattr(Settings, "storage_limit", PropertyMock(return_value=5))
    first_streaming = anyio.Event()
    let_finish = anyio.Event()
    headers = [(b"content-length", b"3")] if with_length else []

    async def receive_first():
        if not hasattr(receive_first, "started"):
            receive_first.started = True
            return body(b"abc", more=True)
        first_streaming.set()
        await let_finish.wait()
        return body(b"")

    async def first():
        assert await request(app, receive_first, headers=headers) == 201

    async with app.router.lifespan_context(app):
        store = app.state.storage
        with anyio.fail_after(5):
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(first)
                await first_streaming.wait()
                assert store.status()["uploading_bytes"] == 3
                assert store.status()["reserved_bytes"] == 3
                assert (
                    await request(app, receiver(body(b"def")), headers=headers) == 507
                )
                let_finish.set()
        assert store.status()["stored_bytes"] == 3
        assert list(store.incoming.iterdir()) == []
        assert len(list(store.files.iterdir())) == 1


@pytest.mark.anyio
async def test_multipart_borders_split_across_chunks(tmp_path):
    app = create_app(Config(tmp_path))
    first = b'--boundary\r\nContent-Disposition: form-data; name="file"; filename="stream"\r\n\r\n'
    file = b"\x00\xff\r\n--boundar"
    last = b"\r\n--boundary--\r\n"
    messages = [body(bytes([value]), more=True) for value in first + file + last]
    async with app.router.lifespan_context(app):
        assert (
            await request(
                app,
                receiver(*messages, body(b"")),
                "/api/upload",
                "POST",
                headers=[(b"content-type", b"multipart/form-data; boundary=boundary")],
            )
            == 201
        )
        (stored,) = app.state.storage.files.iterdir()
        assert stored.read_bytes() == file
