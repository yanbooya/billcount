"""月度 AI 点评接口模型。入参刻意 extra=ignore: 伪造 user_id 一律丢弃。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    month: str = Field(default="", description="YYYY-MM; 空串=当月")


class ReviewItem(BaseModel):
    title: str
    text: str


class ReviewOut(BaseModel):
    status: Literal["ok", "no_data", "fallback"]
    month: str
    facts: dict
    score: int | None = None
    verdict: str | None = None
    items: list[ReviewItem] = []
