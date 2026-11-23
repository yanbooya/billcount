from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.core.security import create_access_token
from app.schemas.chat import LoginRequest, LoginResponse
from app.services.wechat import WxLoginError, code2session

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=LoginResponse)
async def login(body: LoginRequest, request: Request):
    """wx.login code → openid → users upsert → JWT。user_id 只存在于签名令牌中。"""
    try:
        openid = await code2session(body.code)
    except WxLoginError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"微信服务不可达: {e}")

    user_id = await request.app.state.user_store.get_or_create(openid)
    token, exp = create_access_token(user_id, openid)
    return LoginResponse(token=token, user_id=user_id, expires_at=exp)
