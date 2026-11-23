from dataclasses import dataclass
from datetime import UTC, datetime, timedelta


def utc_now() -> datetime:
    return datetime.now(UTC)


def timestamp(value: datetime) -> str:
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class StoredFile:
    id: str
    filename: str
    stored_name: str
    size_bytes: int
    content_type: str | None
    uploaded_at: str
    state: str = "active"

    def public(self, retention_hours: int, download_url: str) -> dict[str, str | int]:
        expires_at = datetime.fromisoformat(self.uploaded_at) + timedelta(
            hours=retention_hours
        )
        return {
            "id": self.id,
            "filename": self.filename,
            "size": self.size_bytes,
            "download_url": download_url,
            "uploaded_at": self.uploaded_at,
            "expires_at": timestamp(expires_at),
        }
