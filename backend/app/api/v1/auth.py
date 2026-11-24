from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Request

from app.core.deps import get_current_user
from app.core.security import create_access_token
from app.schemas.chat import LoginRequest, LoginResponse
from app.schemas.profile import ProfileIn, ProfileOut
from app.services.wechat import WxLoginError, code2session

router = APIRouter(prefix="/auth", tags=["auth"])

AVATAR_MAX_CHARS = 300_000          # base64 data URL 上限(原图约 220KB)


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


@router.get("/me", response_model=ProfileOut)
async def my_profile(
    request: Request,
    user_id: int = Depends(get_current_user),
):
    """当前登录用户资料(「我的」页)。身份只认 JWT, 不接受任何入参指定用户。"""
    row = await request.app.state.user_store.get_profile(user_id)
    if row is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    return ProfileOut(user_id=int(row["id"]), nickname=row["nickname"],
                      avatar=row["avatar"])


@router.put("/profile", response_model=ProfileOut)
async def update_profile(
    body: ProfileIn,
    request: Request,
    user_id: int = Depends(get_current_user),
):
    """保存微信头像/昵称。宽松清洗(空白折叠/截断) + 硬性拒绝非法头像形态。"""
    nickname = re.sub(r"\s+", " ", body.nickname or "").strip()[:20]
    avatar = (body.avatar or "").strip()
    errors = []
    if avatar and not avatar.startswith("data:image/"):
        errors.append("头像必须是 data:image/...;base64 图片")
    elif len(avatar) > AVATAR_MAX_CHARS:
        errors.append("头像过大, 请换一张小图")
    if errors:
        raise HTTPException(status_code=422, detail={"errors": errors})
    row = await request.app.state.user_store.set_profile(
        user_id, nickname=nickname, avatar=avatar,
    )
    return ProfileOut(user_id=int(row["id"]), nickname=row["nickname"],
                      avatar=row["avatar"])
