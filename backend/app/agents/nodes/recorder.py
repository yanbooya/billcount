"""记账解析 Pipeline 的 LangGraph 节点(record_transaction 分支)。

record_extract(主力模型抽取) → record_validate(纯代码规则) → record_reflect
   ↑___________________≤1 次回喂修正___________________|

铁律: 本分支【永不写库】。成功只产出 proposal(确认卡片数据)+ 请确认话术;
用户点确认后走 POST /transactions/confirm, 由普通业务代码重新全量校验再落库。
解析/校验失败: 不产生 proposal → 前端无卡片可确认 → 结构上杜绝脏数据入库。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, Field, field_validator

from app.agents.nodes._parse import content_to_text, extract_json
from app.agents.prompts.record import build_record_messages
from app.agents.state import GraphState
from app.core.config import get_settings
from app.services.txn_rules import TxnRuleError, normalize_record

logger = logging.getLogger(__name__)

INVALID_ANSWER = (
    "抱歉，这笔账我没能准确解析出来。请再说一次，带上金额和时间，"
    "比如「今天午饭微信花了35」。"
)


class RecordExtract(BaseModel):
    """模型抽取的宽容中间态 —— 规则校验归一化在它之后。"""

    amount: Any
    category: str = ""
    occurred_at: str = ""
    description: str = ""
    account: str | None = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)

    @field_validator("confidence", mode="before")
    @classmethod
    def _clamp(cls, v):
        try:
            return min(max(float(v), 0.0), 1.0)
        except (TypeError, ValueError):
            return 0.5


# ---------------------------------------------------------------------------
async def record_extract(state: GraphState, *, llm: BaseChatModel | None = None) -> dict:
    """调用主力模型, 抽取严格 JSON; 失败只置错误, 不落任何数据。"""
    s = get_settings()
    question = (state.get("rewritten_query") or state.get("message") or "").strip()
    prev = state.get("record_raw")
    msgs = build_record_messages(
        question, state.get("today") or "",
        feedback=state.get("record_feedback"),
        prev_json=str(prev) if prev else None,
    )
    try:
        llm = llm or _strong_llm()
        raw = await asyncio.wait_for(
            llm.ainvoke(msgs), timeout=s.router_timeout_s * 2
        )
        rec = RecordExtract.model_validate(extract_json(content_to_text(raw.content)))
        return {"record_raw": rec.model_dump(), "record_error": None}
    except Exception as e:
        logger.warning("record_extract 失败: %s", e)
        return {"record_raw": None, "record_error": f"抽取输出无法解析({type(e).__name__})"}


def record_validate(state: GraphState) -> dict:
    """纯代码规则校验(金额>0/分类白名单/时间可解析/账户兜底/上限)。"""
    raw = state.get("record_raw")
    if raw is None:
        return {"proposal": None,
                "record_error": state.get("record_error") or "抽取结果为空"}
    try:
        proposal = normalize_record(raw)
    except TxnRuleError as e:
        return {"proposal": None, "record_error": "；".join(e.errors)}
    return {"proposal": proposal, "record_error": None}


def record_reflect(state: GraphState) -> dict:
    """成功 → 确认卡片; 失败且未超限 → 回喂重试; 超限 → 致歉, 绝不落库。"""
    s = get_settings()
    proposal = state.get("proposal")
    retry = int(state.get("record_retry") or 0)

    if proposal:
        p = proposal
        when = p["occurred_at"][:16]
        note = f"\n备注: {p['description']}" if p["description"] else ""
        hints = "".join(f"\n(提示: {n})" for n in p.get("notes", []))
        return {
            "record_status": "proposal",
            "record_retry": 0,
            "record_feedback": None,
            "answer": (
                f"收到，请确认这笔账：{p['category']} {p['amount']:g}元 · "
                f"{when} · {p['account']}{note}{hints}\n"
                "确认无误点「记入账本」；确认之前不会写入。"
            ),
        }

    if retry >= s.record_max_retries:
        return {
            "record_status": "invalid",
            "record_retry": 0,
            "record_feedback": None,
            "proposal": None,
            "answer": INVALID_ANSWER,
            "errors": [f"记账解析放弃(重试{retry}次): {state.get('record_error')}"],
        }

    return {
        "record_status": None,
        "record_retry": retry + 1,
        "record_feedback": state.get("record_error") or "输出无法解析",
    }


def route_after_record_reflect(state: GraphState) -> str:
    return "record_extract" if state.get("record_status") is None else "__end__"


def _strong_llm() -> BaseChatModel:
    from app.agents.llm import get_strong_llm

    return get_strong_llm()
