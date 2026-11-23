from secrets import compare_digest

from fastapi import HTTPException, Request

from app.core.logging import operation


def require_admin(request: Request) -> None:
    configured = request.app.state.config.admin_token
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    matches = compare_digest(configured.encode(), token.encode())
    if not configured or scheme.lower() != "bearer" or not matches:
        operation("admin_auth", "rejected", status=401, method=request.method)
        if not configured:
            detail = "このサーバーでは管理操作が無効です。"
        elif token:
            detail = "管理者トークンが正しくありません。"
        else:
            detail = "管理者トークンが必要です。"
        raise HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"})
