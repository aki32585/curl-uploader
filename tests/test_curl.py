import hashlib
import json
import shutil
import subprocess

import pytest

from app.core.config import Config
from tests.live_server import live_server


@pytest.mark.skipif(shutil.which("curl") is None, reason="curl is not installed")
def test_real_curl_and_server_restart(tmp_path):
    source = tmp_path / "source.bin"
    with source.open("wb") as file:
        file.write(bytes(range(256)))
        file.truncate(64 * 1024**2)

    config = Config(tmp_path / "data")

    def curl(*args):
        return subprocess.check_output(
            [
                "curl",
                "-sS",
                "--fail-with-body",
                "--noproxy",
                "*",
                "--max-time",
                "30",
                *args,
            ],
            cwd=tmp_path,
        )

    with live_server(config) as origin:
        url = curl("-T", str(source), origin).decode().strip()
        assert url.startswith(origin + "/api/files/")
        curl("-o", "result.bin", url)
        with (
            source.open("rb") as original,
            (tmp_path / "result.bin").open("rb") as fetched,
        ):
            assert (
                hashlib.file_digest(original, "sha256").digest()
                == hashlib.file_digest(fetched, "sha256").digest()
            )
        attached = tmp_path / "from-curl.txt"
        attached.write_bytes(b"multipart")
        result = json.loads(
            curl(
                "-H",
                "Accept: application/json",
                "-F",
                f"file=@{attached}",
                origin + "/api/upload",
            )
        )
        assert result["filename"] == attached.name
        uploaded = json.loads(
            curl(
                "-H",
                "Accept: application/json",
                "-T",
                str(attached),
                origin + "/renamed.txt",
            )
        )
    with live_server(config) as origin:
        curl("-OJ", origin + "/api/files/" + uploaded["id"])
        assert (tmp_path / "renamed.txt").read_bytes() == b"multipart"
        assert curl(origin + "/api/files/" + result["id"]) == b"multipart"
