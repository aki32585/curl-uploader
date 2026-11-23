import pytest
from fastapi.testclient import TestClient

from app.core.config import Config
from app.core.storage import Storage, StorageError, validate_filename
from app.main import create_app


def test_storage_survives_restart_and_recovers(tmp_path):
    with Storage(tmp_path) as store:
        upload = store.begin("資料.bin", "application/octet-stream", length=4)
        upload.write(b"\x00")
        upload.write(b"abc")
        record = upload.commit()
        upload.close()
        orphan = store.begin("orphan", None)
        orphan.stream.close()
        dangling = store.begin("dangling", None)
        missing = dangling.commit()
        (store.files / missing.id).unlink()
        unknown = store.begin("unknown", None)
        unknown_file = unknown.commit()
        store.remove_row(unknown_file.id)
    with Storage(tmp_path) as reopened:
        assert reopened.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert reopened.db.execute("SELECT id FROM files").fetchone()[0] == record.id
        assert reopened.saved == 4
        assert list(reopened.files.iterdir()) == [reopened.files / record.id]
        assert (reopened.files / record.id).read_bytes() == b"\x00abc"
        assert list(reopened.incoming.iterdir()) == []


def test_only_one_storage_process(tmp_path):
    with (
        Storage(tmp_path),
        pytest.raises(RuntimeError, match="already in use"),
        Storage(tmp_path),
    ):
        pytest.fail("second store should not open")


def test_discard_releases_reservation(tmp_path):
    with Storage(tmp_path) as store:
        upload = store.begin(None, None, length=4)
        upload.write(b"a")
        upload.close()
        assert store.uploads == {}
        assert store.saved == 0
        assert list(store.incoming.iterdir()) == []


@pytest.mark.parametrize(
    "name", ["", ".", "..", "../a", "a/b", "a\\b", "a\x00", "あ" * 86]
)
def test_invalid_filename(name):
    with pytest.raises(StorageError, match="ファイル名"):
        validate_filename(name)


def test_health_and_database_on_restart(tmp_path):
    app = create_app(Config(tmp_path))
    for _ in range(2):
        with TestClient(app) as client:
            assert client.get("/healthz").json() == {"status": "ok"}
            assert (tmp_path / "app.db").is_file()
