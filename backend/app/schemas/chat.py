"""请求/响应模型: auth & chat。"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    code: str = Field(min_length=1, max_length=256)   # wx.login 返回的 code


class LoginResponse(BaseModel):
    token: str
    user_id: int
    expires_at: int


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    message: str = Field(min_length=1, max_length=500)
    session_id: int | None = None


class SessionOut(BaseModel):
    id: int
    created_at: str | None = None
    last_message: str | None = None


class MessageOut(BaseModel):
    id: int
    role: str
    content: str
    meta: dict = {}
    created_at: str | None = None
