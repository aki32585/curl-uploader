import errno
from unittest.mock import PropertyMock
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from app.core.config import Config, Settings
from app.core.storage import Upload
from app.main import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(Config(tmp_path, admin_token="test-admin"))
    with TestClient(app, base_url="http://localhost:8080") as client:
        yield client


def test_cli_upload_download_and_duplicate_names(client):
    data = b"\x00\x01\xffbinary"
    plain = client.put("/", content=data)
    assert plain.status_code == 201
    path = plain.headers["location"]
    assert plain.text == path + "\n"
    assert path.startswith("http://localhost:8080/api/files/")
    assert client.get(path).content == data

    name = "資料 01.bin"
    named = client.put(
        "/" + quote(name), content=data, headers={"Accept": "application/json"}
    )
    assert named.status_code == 201
    assert named.json()["filename"] == name
    fetch = client.get(named.headers["location"])
    assert fetch.content == data
    assert (
        fetch.headers["content-disposition"]
        == f"attachment; filename*=UTF-8''{quote(name)}"
    )

    multipart = client.post(
        "/api/upload",
        files={"file": (name, b"", "application/octet-stream")},
        headers={"Accept": "application/json"},
    )
    assert multipart.status_code == 201
    assert multipart.json()["filename"] == name
    assert named.json()["id"] != multipart.json()["id"]
    assert client.get(multipart.headers["location"]).content == b""


def test_list_search_sort_and_delete(client):
    assert client.put("/SMALL.html", content=b"a").status_code == 201
    large = client.put("/small.jpg", content=b"larger")
    query = "/api/files?q=small&sort=size&order=asc&limit=1"
    result = client.get(query).json()
    assert result["total"] == 2
    assert result["items"][0]["filename"] == "SMALL.html"
    assert client.get(query + "&offset=1").json()["items"][0]["filename"] == "small.jpg"
    assert client.get("/api/files?sort=bad").status_code == 400
    fetch = client.get(result["items"][0]["download_url"])
    assert fetch.headers["content-disposition"] == 'attachment; filename="SMALL.html"'
    assert fetch.headers["x-content-type-options"] == "nosniff"
    assert fetch.headers["cache-control"] == "no-store"
    assert fetch.headers["content-type"] == "application/octet-stream"
    url = large.headers["location"]
    assert client.delete(url).status_code == 401
    assert (
        client.delete(url, headers={"Authorization": "Bearer wrong"}).status_code == 401
    )
    assert (
        client.delete(url, headers={"Authorization": "Bearer test-admin"}).status_code
        == 204
    )
    assert client.get(url).status_code == 404
    assert client.get("/small.jpg").status_code == 404


@pytest.mark.parametrize("name", ["a%2Fb", "a%5Cb", "%2E%2E", "a%01", "a" * 256])
def test_reject_invalid_url_names(client, name):
    assert client.put("/" + name, content=b"").status_code == 400


@pytest.mark.parametrize(
    "host", ["elsewhere.invalid", "localhost:81", "invalid@localhost"]
)
def test_does_not_use_untrusted_host_or_forwarded_host(client, host):
    resp = client.put(
        "/name",
        headers={
            "Host": host,
            "X-Forwarded-Host": "elsewhere.invalid",
            "Forwarded": "host=elsewhere.invalid",
        },
    )
    assert resp.status_code == 201
    assert resp.headers["location"].startswith("/api/files/")
    assert "elsewhere.invalid" not in resp.text


def test_public_url_overrides_request_host(tmp_path):
    app = create_app(Config(tmp_path, public_base_url="https://uploader.lan:8443"))
    with TestClient(app) as client:
        response = client.put("/name", headers={"Host": "elsewhere.invalid"})
        assert response.status_code == 201
        assert response.headers["location"].startswith(
            "https://uploader.lan:8443/api/files/"
        )


def test_reject_invalid_multipart(client):
    assert client.post("/api/upload").status_code == 400
    assert (
        client.post("/api/upload", files={"other": ("name", b"x")}).status_code == 400
    )
    assert (
        client.post(
            "/api/upload",
            files=[
                ("file", ("one", b"1")),
                ("file", ("two", b"2")),
            ],
        ).status_code
        == 400
    )
    headers = {"Content-Type": "multipart/form-data; boundary=test"}
    incomplete = (
        b'--test\r\nContent-Disposition: form-data; name="file"; filename="x"\r\n\r\nx'
    )
    assert (
        client.post("/api/upload", headers=headers, content=incomplete).status_code
        == 400
    )
    traversal = incomplete.replace(b'filename="x"', b'filename="C:\\fakepath\\x"')
    assert (
        client.post(
            "/api/upload", headers=headers, content=traversal + b"\r\n--test--\r\n"
        ).status_code
        == 400
    )
    assert list(client.app.state.storage.incoming.iterdir()) == []


def test_quota_preserves_existing_file(client, monkeypatch):
    monkeypatch.setattr(Settings, "storage_limit", PropertyMock(return_value=5))
    first = client.put("/a", content=b"abc")
    assert first.status_code == 201
    assert client.put("/b", content=b"def").status_code == 507
    assert client.get(first.headers["location"]).content == b"abc"


def test_known_and_multipart_size_limits(client, monkeypatch):
    monkeypatch.setattr(Settings, "file_limit", PropertyMock(return_value=3))
    assert client.put("/a", content=b"abcd").status_code == 413
    assert client.post("/api/upload", files={"file": ("a", b"abcd")}).status_code == 413
    assert list(client.app.state.storage.incoming.iterdir()) == []


def test_disk_full_releases_reservation(client, monkeypatch):
    def impossible_write(self, chunk):
        raise OSError(errno.ENOSPC, "simulated")

    monkeypatch.setattr(Upload, "write", impossible_write)
    assert client.put("/a", content=b"x").status_code == 507
    assert list(client.app.state.storage.incoming.iterdir()) == []
    assert client.app.state.storage.uploads == {}
