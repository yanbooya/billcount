"""LangGraph 意图路由节点。

输入 : GraphState 中的 message / history / user_id (以及 today)
输出 : 严格路由结果 —— intent / confidence / reason / rewritten_query / clarification
约束 :
  1. 用 Pydantic 模型解析 LLM 输出;
  2. 解析失败重试一次(把坏输出回喂给模型);
  3. 仍失败 → 降级 semantic_query, 并生成澄清问题;
  4. confidence < 0.6 → 改判 semantic_query, 附带澄清问题。

LLM 只做"理解", 不触达任何数据执行 —— 与全局架构原则一致。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel, Field, field_validator

# extract_json 经 router 模块再导出, 保持既有测试/调用方的 import 路径兼容
from app.agents.nodes._parse import content_to_text, extract_json
from app.agents.prompts.router import (
    RETRY_FEEDBACK_TEMPLATE,
    build_router_messages,
)
from app.agents.state import GraphState, Intent
from app.core.config import get_settings

logger = logging.getLogger(__name__)

_WEEKDAYS = "一二三四五六日"

DEFAULT_CLARIFICATION = (
    "我想确认一下你的需求: 你是想查某笔具体的账目数据、让我帮你分析或建议,"
    "还是要记一笔新的收支?"
)


# --------------------------------------------------------------------------
# Pydantic 解析模型
# --------------------------------------------------------------------------
class IntentRoute(BaseModel):
    """路由器契约输出。前三键 + rewritten_query 为规格四键;
    clarification 为可选扩展键(低置信澄清问题来源)。"""

    intent: Literal["structured_query", "semantic_query", "record_transaction"]
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = ""
    rewritten_query: str = ""
    clarification: str | None = None

    @field_validator("intent", mode="before")
    @classmethod
    def _norm_intent(cls, v):  # 容忍大小写/空格差异, 值域错误交给 Literal
        return str(v).strip().lower() if v is not None else ""

    @field_validator("confidence", mode="before")
    @classmethod
    def _coerce_confidence(cls, v):
        """容忍 "0.85"、"85%"、越界值(截断到 [0,1])等脏输出。"""
        if isinstance(v, str):
            s = v.strip()
            scale = 0.01 if s.endswith("%") else 1.0
            try:
                v = float(s.rstrip("%").strip()) * scale
            except ValueError as e:
                raise ValueError(f"confidence 不是数字: {v!r}") from e
        v = float(v)
        return min(max(v, 0.0), 1.0)

    @field_validator("reason", "rewritten_query", mode="before")
    @classmethod
    def _to_str(cls, v):
        return "" if v is None else str(v).strip()

    @field_validator("clarification", mode="before")
    @classmethod
    def _clean_clar(cls, v):
        if v is None:
            return None
        v = str(v).strip()
        return v or None


# --------------------------------------------------------------------------
# 路由主流程
# --------------------------------------------------------------------------
async def route_intent(
    message: str,
    history: list | None = None,
    *,
    llm: BaseChatModel | None = None,
    today: str | None = None,
) -> IntentRoute:
    """调用轻量 LLM 分类 → Pydantic 解析 → 失败重试一次 → 仍失败则降级。

    网络异常/超时视同解析失败, 走同一重试与降级路径。
    """
    s = get_settings()
    llm = llm or _default_router_llm()
    today = today or _now_str()
    msgs = build_router_messages(message, history, today, s.router_history_turns)

    last_err: Exception | None = None
    bad = ""  # 最近一次(可能畸形的)原始输出, 供回喂重试
    for attempt in range(1 + s.router_max_parse_retries):
        if attempt:  # 重试轮: 把坏输出回喂, 强化格式指令
            msgs = msgs + [
                AIMessage(content=bad),
                HumanMessage(content=RETRY_FEEDBACK_TEMPLATE.format(bad_output=bad[:500] or "(空)")),
            ]
        try:
            raw = await asyncio.wait_for(
                llm.ainvoke(msgs), timeout=s.router_timeout_s
            )
            bad = content_to_text(raw.content)
            route = IntentRoute.model_validate(extract_json(bad))
            if attempt:
                logger.info("intent 路由第 %s 次尝试成功", attempt + 1)
            return _finalize(route, message)
        except Exception as e:  # noqa: BLE001 —— 按规格统一收敛为降级
            last_err = e
            logger.warning("intent 路由第 %s 次尝试失败: %s", attempt + 1, e)

    return _finalize(_fallback_route(message), message, degraded=True, error=last_err)


def _fallback_route(message: str) -> IntentRoute:
    return IntentRoute(
        intent="semantic_query",
        confidence=0.0,
        reason="路由解析失败, 规则降级",
        rewritten_query=message.strip(),
        clarification=DEFAULT_CLARIFICATION,
    )


def _finalize(route: IntentRoute, message: str, *, degraded: bool = False, error: Exception | None = None) -> IntentRoute:
    """归一化: 补全 rewritten_query; 置信度不足则降级 semantic_query 并保证带澄清。"""
    updates: dict = {}
    if not route.rewritten_query:
        updates["rewritten_query"] = message.strip()
    if route.confidence < get_settings().router_min_confidence:
        # 规格: 低置信 → 默认走 semantic_query 且附带澄清问题
        if route.intent != "semantic_query":
            updates["intent"] = "semantic_query"
        if not route.clarification:
            updates["clarification"] = DEFAULT_CLARIFICATION
    if degraded:
        updates["reason"] = f"路由降级(解析失败): {type(error).__name__ if error else ''}"
    return route.model_copy(update=updates) if updates else route


def _default_router_llm() -> BaseChatModel:
    from app.agents.llm import get_router_llm  # 懒加载: 测试环境不依赖 langchain-openai

    return get_router_llm()


def _now_str() -> str:
    now = datetime.now()
    return f"{now:%Y-%m-%d} 星期{_WEEKDAYS[now.weekday()]}"


# --------------------------------------------------------------------------
# LangGraph 节点 & 条件路由函数
# --------------------------------------------------------------------------
async def intent_router(state: GraphState, *, llm=None) -> dict:
    """主图节点: 读取 message/history/user_id, 写回路由字段。llm 仅供测试注入。"""
    s = get_settings()
    route = await route_intent(
        state["message"], state.get("history"), llm=llm, today=state.get("today")
    )
    return {
        "intent": route.intent,
        "confidence": route.confidence,
        "intent_reason": route.reason,
        "rewritten_query": route.rewritten_query,
        # _finalize 已保证: 低置信时 clarification 必然非空
        "needs_clarification": route.confidence < s.router_min_confidence,
        "clarification": route.clarification,
    }


def dispatch(state: GraphState) -> Intent:
    """主图 add_conditional_edges 的路由函数 (graph.py 中注册)。"""
    return state.get("intent", "semantic_query")
