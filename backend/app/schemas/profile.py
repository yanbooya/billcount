"""「我的」页资料模型。身份只认 JWT; body 里任何 user_id/openid 字段一律被忽略。"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ProfileIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    nickname: str = ""
    avatar: str = ""          # data:image/...;base64 整串, 或空串(清除头像)


class ProfileOut(BaseModel):
    user_id: int
    nickname: str
    avatar: str
