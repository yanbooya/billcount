"""JWT 签发与校验。"""
from __future__ import annotations

import time

import jwt

from app.core.config import get_settings


class AuthError(Exception):
    pass


def create_access_token(user_id: int, openid: str = "") -> tuple[str, int]:
    """返回 (token, 过期时间戳)。sub 即 user_id —— 后续所有接口的唯一身份来源。"""
    s = get_settings()
    exp = int(time.time()) + s.jwt_expire_minutes * 60
    payload = {"sub": str(user_id), "openid": openid, "exp": exp, "iat": int(time.time())}
    return jwt.encode(payload, s.jwt_secret, algorithm=s.jwt_algorithm), exp


def decode_user_id(token: str) -> int:
    try:
        payload = jwt.decode(token, get_settings().jwt_secret,
                             algorithms=[get_settings().jwt_algorithm])
        return int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError) as e:
        raise AuthError("登录态无效或已过期，请重新登录") from e
