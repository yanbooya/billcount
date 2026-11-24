"""记账确认/流水模型。confirm 入参刻意宽容(与 recorder 抽取中间态同构),
由 txn_rules 做唯一严格裁判 —— 客户端回传值一律重新全量校验。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class RecordConfirmIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    amount: Any                              # str/number 均可, 规则层解析
    category: str = ""
    occurred_at: str = ""
    description: str = ""
    account: str | None = None
    session_id: int | None = None            # 传入则向该会话回写"已记录"消息


class TxnUpdateIn(BaseModel):
    """修改流水: 与 confirm 同构的全字段回传(编辑表单预载原值),
    规则层同样重新全量校验 —— 修改不存在"只补默认"的宽松通道。"""
    model_config = ConfigDict(extra="ignore")
    amount: Any
    category: str = ""
    occurred_at: str = ""          # 修改场景必填(端点拦截空值, 防止悄悄改到当天)
    description: str = ""
    account: str | None = None


class TxnOut(BaseModel):
    id: int
    amount: float
    category: str
    occurred_at: str
    description: str
    account: str


class TxnListOut(BaseModel):
    items: list[TxnOut]
    limit: int
    offset: int
