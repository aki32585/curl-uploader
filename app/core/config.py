import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

MIB = 1024**2
GIB = 1024**3
AUTHORITY = re.compile(
    r"(?:[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?\.?|\[[0-9a-fA-F:.]+\])"
    r"(?::[0-9]{1,5})?"
)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    retention_hours: int = Field(default=24, ge=1, le=720)
    max_file_size_mb: int = Field(default=1024, ge=1, le=1_048_576)
    max_storage_gb: int = Field(default=20, ge=1, le=1024)
    cleanup_interval_minutes: int = Field(default=10, ge=1, le=60)

    @property
    def file_limit(self) -> int:
        return self.max_file_size_mb * MIB

    @property
    def storage_limit(self) -> int:
        return self.max_storage_gb * GIB


def normalize_authority(authority: str) -> str | None:
    if not AUTHORITY.fullmatch(authority):
        return None
    try:
        parsed = urlsplit(f"//{authority}")
        host = parsed.hostname
        port = parsed.port
        if not host or port == 0:
            return None
        host = f"[{host}]" if ":" in host else host.rstrip(".")
        return f"{host}:{port}" if port is not None else host
    except ValueError:
        return None


LOCAL_AUTHORITIES = frozenset(
    value
    for host in ("localhost", "127.0.0.1", "[::1]")
    for value in (host, f"{host}:8080")
)


@dataclass(frozen=True)
class Config:
    data_dir: Path
    admin_token: str = ""
    public_base_url: str = ""
    trusted_hosts: frozenset[str] = LOCAL_AUTHORITIES

    @classmethod
    def from_env(cls) -> "Config":
        base_url = os.getenv("PUBLIC_BASE_URL", "")
        if base_url:
            match = re.fullmatch(r"(https?)://([^/?#]+)/*", base_url)
            authority = normalize_authority(match[2]) if match else None
            if not match or not authority:
                raise ValueError("PUBLIC_BASE_URL must be an HTTP(S) origin")
            base_url = f"{match[1]}://{authority}"
        hosts = os.getenv("TRUSTED_HOSTS")
        trusted_hosts = cls.trusted_hosts
        if hosts:
            names = [
                normalize_authority(value.strip())
                for value in hosts.split(",")
                if value.strip()
            ]
            if None in names:
                raise ValueError(
                    "TRUSTED_HOSTS must contain hostnames or IP addresses with optional ports"
                )
            trusted_hosts = frozenset(name for name in names if name is not None)
        return cls(
            data_dir=Path(os.getenv("DATA_DIR", "data")),
            admin_token=os.getenv("ADMIN_TOKEN", ""),
            public_base_url=base_url,
            trusted_hosts=trusted_hosts,
        )
