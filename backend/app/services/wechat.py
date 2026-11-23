"""微信 jscode2session: code → openid。

开发模式: 未配置 wx_app_id/secret 时, 接受 "dev:<标识>" 形态的 code,
映射为 openid "dev-<标识>", 便于小程序开发者工具/Postman 本地联调。
"""
from __future__ import annotations

from app.core.config import get_settings

WX_LOGIN_URL = "https://api.weixin.qq.com/sns/jscode2session"


class WxLoginError(Exception):
    pass


async def code2session(code: str) -> str:
    s = get_settings()
    if not s.wx_app_id or not s.wx_app_secret:
        if code.startswith("dev:"):
            return f"dev-{code[4:][:48]}"
        raise WxLoginError("服务端未配置微信 AppID, 请使用 dev:<标识> 登录")

    import httpx  # 惰性

    params = {
        "appid": s.wx_app_id,
        "secret": s.wx_app_secret,
        "js_code": code,
        "grant_type": "authorization_code",
    }
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(WX_LOGIN_URL, params=params)
        resp.raise_for_status()
        data = resp.json()
    if "openid" not in data:
        raise WxLoginError(f"微信登录失败: errcode={data.get('errcode')} {data.get('errmsg', '')}")
    return data["openid"]
