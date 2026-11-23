from datetime import timedelta
from pathlib import Path
from threading import Event

from fastapi.testclient import TestClient

from app.core.config import Config, Settings
from app.db.models import timestamp, utc_now
from app.main import create_app

ADMIN = {"Authorization": "Bearer test-admin"}


def age_file(store, file_id, hours):
    with store.lock, store.db:
        store.db.execute(
            "UPDATE files SET uploaded_at = ? WHERE id = ?",
            (timestamp(utc_now() - timedelta(hours=hours)), file_id),
        )


def test_settings_permissions_and_validation(tmp_path):
    defaults = Settings().model_dump()
    app = create_app(Config(tmp_path, admin_token="test-admin"))
    with TestClient(app) as client:
        assert client.get("/api/settings").status_code == 401
        assert client.put("/api/settings", json=defaults).status_code == 401
        assert (
            client.put(
                "/api/settings", json={"retention_hours": 1}, headers=ADMIN
            ).status_code
            == 400
        )
        assert (
            client.put(
                "/api/settings", json=defaults | {"retention_hours": 0}, headers=ADMIN
            ).status_code
            == 400
        )
        assert (
            client.put(
                "/api/settings",
                json=defaults | {"cleanup_interval_minutes": "10"},
                headers=ADMIN,
            ).status_code
            == 400
        )
        assert client.get("/api/settings", headers=ADMIN).json() == defaults
    with TestClient(create_app(Config(tmp_path))) as client:
        assert client.get("/api/settings", headers=ADMIN).status_code == 401


def test_expiry_immediate_cleanup_and_persistence(tmp_path, monkeypatch):
    defaults = Settings().model_dump()
    config = Config(tmp_path, admin_token="test-admin")
    app = create_app(config)
    with TestClient(app) as client:
        posted = client.put("/report.txt", content=b"report")
        url = posted.headers["location"]
        file_id = url.rsplit("/", 1)[-1]
        store = app.state.storage
        age_file(store, file_id, hours=2)
        original_cleanup = store.cleanup
        may_cleanup = Event()
        did_cleanup = Event()

        def cleanup():
            try:
                if may_cleanup.wait(5):
                    original_cleanup()
            finally:
                did_cleanup.set()

        monkeypatch.setattr(store, "cleanup", cleanup)
        try:
            assert client.get(url).status_code == 200
            updated = defaults | {"retention_hours": 1}
            assert (
                client.put("/api/settings", json=updated, headers=ADMIN).json()
                == updated
            )
            assert client.get(url).status_code == 404
            assert client.get("/api/files").json()["total"] == 0
            assert (store.files / file_id).is_file()
        finally:
            may_cleanup.set()
        assert did_cleanup.wait(5)
        assert not (store.files / file_id).exists()
        assert client.get("/api/status").json()["stored_bytes"] == 0
        assert client.put("/next", content=b"next").status_code == 201
    with TestClient(create_app(config)) as client:
        assert client.get("/api/settings", headers=ADMIN).json() == updated
        assert client.get("/api/files").json()["items"][0]["filename"] == "next"


def test_delete_failure_retries(tmp_path, monkeypatch):
    app = create_app(Config(tmp_path, admin_token="test-admin"))
    with TestClient(app) as client:
        posted = client.put("/report.txt", content=b"report")
        url = posted.headers["location"]
        file_id = url.rsplit("/", 1)[-1]
        store = app.state.storage
        target = store.files / file_id
        unlink = Path.unlink

        def fail_on_target(path, *args, **kwargs):
            if path == target:
                raise PermissionError("simulated")
            return unlink(path, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "unlink", fail_on_target)
            assert client.delete(url, headers=ADMIN).status_code == 500
            assert client.get(url).status_code == 404
            assert target.exists()
        store.cleanup()
        assert not target.exists()
        with store.lock:
            assert store.db.execute("SELECT id FROM files").fetchall() == []


def test_periodic_cleanup_and_inflight_protection(tmp_path, monkeypatch):
    app = create_app(Config(tmp_path, admin_token="test-admin"))
    with TestClient(app) as client:
        store = app.state.storage
        posted = client.put("/report.txt", content=b"report")
        file_id = posted.headers["location"].rsplit("/", 1)[-1]
        pending = store.begin("inflight", None)
        pending.write(b"part")
        try:
            target = store.files / file_id
            ran = Event()
            cleaned = Event()
            original_cleanup = store.cleanup

            def cleanup():
                original_cleanup()
                ran.set()
                if not target.exists():
                    cleaned.set()

            monkeypatch.setattr(store, "cleanup", cleanup)
            store.settings = Settings.model_construct(cleanup_interval_minutes=0.001)
            client.portal.call(app.state.cleanup.wake.set)
            assert ran.wait(3)
            age_file(store, file_id, hours=25)
            assert cleaned.wait(3)
            assert not target.exists()
            assert pending.path.read_bytes() == b"part"
        finally:
            pending.close()
