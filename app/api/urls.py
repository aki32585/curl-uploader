from fastapi import Request

from app.core.config import normalize_authority


def download_url(request: Request, file_id: str) -> str:
    path = str(request.app.url_path_for("download_file", file_id=file_id))
    config = request.app.state.config
    if config.public_base_url:
        return config.public_base_url + path
    hosts = request.headers.getlist("host")
    authority = normalize_authority(hosts[0]) if len(hosts) == 1 else None
    if authority in config.trusted_hosts:
        return f"{request.scope['scheme']}://{authority}{path}"
    return path
