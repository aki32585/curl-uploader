import errno
import fcntl
import os
import shutil
import sqlite3
import unicodedata
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path
from stat import S_ISREG
from threading import RLock
from typing import BinaryIO, Self
from uuid import UUID, uuid4

from app.core.config import Settings
from app.core.logging import operation
from app.db.migration import initialize
from app.db.models import StoredFile, timestamp, utc_now

SORT_COLUMNS = {
    "uploaded_at": "uploaded_at",
    "filename": "casefold(filename)",
    "size": "size_bytes",
}
SORT_ORDERS = {"asc": "ASC", "desc": "DESC"}


class StorageError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def validate_filename(name: str) -> str:
    if (
        not name
        or not name.strip()
        or name in {".", ".."}
        or "/" in name
        or "\\" in name
        or any(unicodedata.category(char) in {"Cc", "Cs"} for char in name)
        or len(name.encode("utf-8")) > 255
    ):
        raise StorageError(400, "ファイル名が無効です。")
    return name


def is_id(value: str) -> bool:
    try:
        uid = UUID(value)
    except ValueError:
        return False
    return uid.version == 4 and str(uid) == value


class Storage:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.files = data_dir / "files"
        self.incoming = data_dir / "incoming"
        self.lock = RLock()
        self.resources = ExitStack()
        self.uploads: dict[str, Upload] = {}
        self.saved = 0

    def __enter__(self) -> Self:
        with ExitStack() as resources:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            lock_file = resources.enter_context((self.data_dir / ".lock").open("a"))
            try:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError(
                    "DATA_DIR is already in use by another process"
                ) from error
            self.files.mkdir(exist_ok=True)
            self.incoming.mkdir(exist_ok=True)
            if self.files.stat().st_dev != self.incoming.stat().st_dev:
                raise RuntimeError("files and incoming must be on the same filesystem")
            self.db = sqlite3.connect(self.data_dir / "app.db", check_same_thread=False)
            resources.callback(self.db.close)
            self.db.row_factory = sqlite3.Row
            self.db.create_function("casefold", 1, str.casefold, deterministic=True)
            initialize(self.db)
            values = {
                row["key"]: int(row["value"])
                for row in self.db.execute("SELECT key, value FROM settings")
            }
            self.settings = Settings(**values)
            self.recover()
            self.resources = resources.pop_all()
        return self

    def __exit__(self, *_: object) -> None:
        self.resources.close()

    def recover(self) -> None:
        known = set()
        rows = self.db.execute("SELECT * FROM files").fetchall()
        for row in rows:
            file = StoredFile(**dict(row))
            if not is_id(file.id) or file.stored_name != file.id:
                self.remove_row(file.id)
                operation("recover_invalid_metadata", "ok")
                continue
            known.add(file.id)
            path = self.files / file.id
            if file.state == "deleting":
                self.finish_delete(file)
            elif not path.is_file() or path.is_symlink():
                self.remove_row(file.id)
                known.discard(file.id)
                operation("recover_missing_file", "ok", id=file.id)
            else:
                self.saved += file.size_bytes
        for path in self.files.iterdir():
            if is_id(path.name) and path.name not in known and not path.is_dir():
                self.remove_recovery_file(path, "recover_orphan")
        for path in self.incoming.glob("*.part"):
            if is_id(path.stem) and not path.is_dir():
                self.remove_recovery_file(path, "recover_partial")

    def remove_recovery_file(self, path: Path, action: str) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            operation(action, "failed", errno=error.errno or 0)
        else:
            operation(action, "ok")

    def remove_row(self, file_id: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM files WHERE id = ?", (file_id,))

    def finish_delete(self, file: StoredFile) -> bool:
        try:
            (self.files / file.stored_name).unlink(missing_ok=True)
            self.remove_row(file.id)
        except (OSError, sqlite3.Error):
            operation("delete", "failed", id=file.id, size=file.size_bytes)
            return False
        operation("delete", "ok", id=file.id, size=file.size_bytes)
        return True

    def cutoff(self) -> str:
        return timestamp(utc_now() - timedelta(hours=self.settings.retention_hours))

    def list_files(
        self, query: str, sort: str, order: str, limit: int, offset: int
    ) -> tuple[list[StoredFile], int, int]:
        column = SORT_COLUMNS[sort]
        direction = SORT_ORDERS[order]
        with self.lock:
            where = "WHERE state = 'active' AND uploaded_at > ?"
            args = (self.cutoff(),)
            if query:
                where += " AND instr(casefold(filename), ?) > 0"
                args += (query.casefold(),)
            total = self.db.execute(
                f"SELECT count(*) FROM files {where}", args
            ).fetchone()[0]
            rows = self.db.execute(
                f"""SELECT * FROM files {where}
                ORDER BY {column} {direction}, id {direction} LIMIT ? OFFSET ?""",
                (*args, limit, offset),
            )
            return (
                [StoredFile(**dict(row)) for row in rows],
                total,
                self.settings.retention_hours,
            )

    def open_download(self, file_id: str) -> tuple[StoredFile, BinaryIO]:
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM files WHERE id = ? AND state = 'active' AND uploaded_at > ?",
                (file_id, self.cutoff()),
            ).fetchone()
            if row is not None:
                file = StoredFile(**dict(row))
                path = self.files / file.stored_name
                try:
                    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                except FileNotFoundError:
                    pass
                else:
                    try:
                        if S_ISREG(os.fstat(fd).st_mode):
                            return file, os.fdopen(fd, "rb")
                    except BaseException:
                        os.close(fd)
                        raise
                    os.close(fd)
        raise StorageError(404, "ファイルが見つかりません。")

    def delete(self, file_id: str) -> None:
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM files WHERE id = ? AND state = 'active' AND uploaded_at > ?",
                (file_id, self.cutoff()),
            ).fetchone()
            if row is None:
                raise StorageError(404, "ファイルが見つかりません。")
            self.mark_and_delete(StoredFile(**dict(row)))

    def mark_and_delete(self, file: StoredFile) -> None:
        with self.db:
            self.db.execute(
                "UPDATE files SET state = 'deleting' WHERE id = ?", (file.id,)
            )
        self.saved -= file.size_bytes
        if not self.finish_delete(file):
            raise StorageError(
                500, "ファイルを削除できませんでした。削除は後で再試行します。"
            )

    def update_settings(self, settings: Settings) -> None:
        with self.lock:
            reserved = sum(upload.reserved for upload in self.uploads.values())
            if settings.storage_limit < self.saved + reserved:
                raise StorageError(
                    400,
                    "合計容量の上限は保存済み容量と転送中の予約容量を下回れません。",
                )
            with self.db:
                self.db.executemany(
                    """INSERT INTO settings (key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
                    [(key, str(value)) for key, value in settings.model_dump().items()],
                )
            self.settings = settings

    def status(self) -> dict[str, int]:
        with self.lock:
            return {
                "stored_bytes": self.saved,
                "reserved_bytes": sum(
                    upload.reserved for upload in self.uploads.values()
                ),
                "uploading_bytes": sum(upload.size for upload in self.uploads.values()),
                "max_storage_bytes": self.settings.storage_limit,
                "max_file_size_bytes": self.settings.file_limit,
                "retention_hours": self.settings.retention_hours,
            }

    def cleanup(self) -> None:
        with self.lock:
            ids = [
                row[0]
                for row in self.db.execute(
                    "SELECT id FROM files WHERE state = 'deleting' OR uploaded_at <= ?",
                    (self.cutoff(),),
                )
            ]
        for file_id in ids:
            with self.lock:
                row = self.db.execute(
                    """SELECT * FROM files WHERE id = ?
                    AND (state = 'deleting' OR uploaded_at <= ?)""",
                    (file_id, self.cutoff()),
                ).fetchone()
                if row is None:
                    continue
                file = StoredFile(**dict(row))
                if file.state == "deleting":
                    self.finish_delete(file)
                else:
                    try:
                        self.mark_and_delete(file)
                    except StorageError:
                        continue

    def check_space(self, reservation_delta: int, disk_delta: int) -> None:
        if self.saved + sum(
            item.reserved for item in self.uploads.values()
        ) + reservation_delta > (self.settings.storage_limit):
            raise StorageError(507, "保存容量の上限に達しました。")
        committed_to_disk = sum(
            item.reserved - item.size for item in self.uploads.values()
        )
        if committed_to_disk + disk_delta > shutil.disk_usage(self.incoming).free:
            raise StorageError(507, "保存先の空き容量が不足しています。")

    def begin(
        self, filename: str | None, content_type: str | None, length: int | None = None
    ) -> "Upload":
        file_id = str(uuid4())
        filename = validate_filename(
            filename if filename is not None else f"upload-{file_id[:8]}"
        )
        reserved = length or 0
        with self.lock:
            if len(self.uploads) >= 16:
                raise StorageError(503, "同時アップロード数の上限に達しました。")
            if reserved > self.settings.file_limit:
                raise StorageError(413, "ファイルサイズの上限を超えています。")
            self.check_space(reserved, reserved)
            upload = Upload(self, file_id, filename, content_type, reserved)
            self.uploads[file_id] = upload
            return upload


class Upload:
    def __init__(
        self,
        storage: Storage,
        file_id: str,
        filename: str,
        content_type: str | None,
        reserved: int,
    ):
        self.storage = storage
        self.id = file_id
        self.filename = filename
        self.content_type = content_type
        self.reserved = reserved
        self.size = 0
        self.path = storage.incoming / f"{file_id}.part"
        self.stream: BinaryIO = self.path.open("xb", buffering=0)

    def write(self, chunk: bytes | memoryview) -> None:
        store = self.storage
        with store.lock:
            size = self.size + len(chunk)
            if size > store.settings.file_limit:
                raise StorageError(413, "ファイルサイズの上限を超えています。")
            extra = max(0, size - self.reserved)
            store.check_space(extra, extra)
            data = memoryview(chunk)
            while data:
                written = self.stream.write(data)
                if not written:
                    raise OSError(errno.EIO, "Incomplete file write")
                data = data[written:]
            self.size = size
            self.reserved += extra

    def commit(self) -> StoredFile:
        store = self.storage
        os.fsync(self.stream.fileno())
        self.stream.close()
        with store.lock:
            if self.size > store.settings.file_limit:
                raise StorageError(413, "ファイルサイズの上限を超えています。")
            file = StoredFile(
                self.id,
                self.filename,
                self.id,
                self.size,
                self.content_type,
                timestamp(utc_now()),
            )
            dest = store.files / self.id
            os.replace(self.path, dest)
            try:
                fd = os.open(store.files, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
                with store.db:
                    store.db.execute(
                        """INSERT INTO files
                        (id, filename, stored_name, size_bytes, content_type, uploaded_at, state)
                        VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (
                            file.id,
                            file.filename,
                            file.stored_name,
                            file.size_bytes,
                            file.content_type,
                            file.uploaded_at,
                            file.state,
                        ),
                    )
            except BaseException:
                store.remove_recovery_file(dest, "rollback_upload")
                raise
            store.saved += self.size
            del store.uploads[self.id]
        return file

    def close(self) -> None:
        try:
            self.stream.close()
        finally:
            with self.storage.lock:
                if self.storage.uploads.pop(self.id, None) is not None:
                    self.storage.remove_recovery_file(self.path, "discard_partial")
                    operation("upload", "discarded", id=self.id, size=self.size)
