"""预算请求/响应模型。白名单与 DB CHECK 约束同集, 双重防线。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from app.services.txn_rules import CATEGORIES

BUDGET_CATEGORIES = ("ALL",) + CATEGORIES
PERIODS = ("monthly", "weekly")


class BudgetIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    category: str
    amount: float
    period: Literal["monthly", "weekly"] = "monthly"

    @field_validator("category")
    @classmethod
    def _cat(cls, v: str) -> str:
        v = (v or "").strip()
        if v not in BUDGET_CATEGORIES:
            raise ValueError(f"分类需在 {'/'.join(BUDGET_CATEGORIES)} 内")
        return v

    @field_validator("amount")
    @classmethod
    def _amt(cls, v: float) -> float:
        if v <= 0 or v > 10_000_000:
            raise ValueError("预算金额须大于 0 且不超过 1000 万")
        return round(v, 2)


class BudgetOut(BaseModel):
    id: int
    category: str
    amount: float
    period: str
