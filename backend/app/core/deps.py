"""FastAPI 依赖: Bearer Token → user_id 注入(所有业务接口的身份来源)。

安全约定: user_id 一律取自 JWT, 任何请求体/查询参数里的 user_id 都被忽略。
"""
from __future__ import annotations

from fastapi import HTTPException, Request

from app.core.security import AuthError, decode_user_id


async def get_current_user(request: Request) -> int:
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(status_code=401, detail="缺少 Bearer Token")
    try:
        return decode_user_id(token.strip())
    except AuthError as e:
        raise HTTPException(status_code=401, detail=str(e))
