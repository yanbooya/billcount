"""RAG 分支节点: embed_query → rag_retrieve → rag_generate / no_context。

约束落实:
- 检索不到相关上下文 → 不调用 LLM, 直接返回"信息不足"话术(no_context 节点);
- 回答必须引用来源 → prompt 规则 + citations 抽取(来源标签随 meta 落库);
- 不得编造数值 → 生成后做数值溯源审计: 金额/百分比必须逐字出现在材料或用户
  问题中, 违规则回喂修正重写一次, 仍违规就降级为"信息不足"类话术, 绝不放行。
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Awaitable, Callable

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage

from app.agents.nodes._parse import content_to_text
from app.agents.prompts.rag import CORRECTION_TEMPLATE, build_rag_messages
from app.agents.state import GraphState
from app.core.config import get_settings
from app.services import rag_store
from app.services.embedding import Embedder

logger = logging.getLogger(__name__)

NO_CONTEXT_ANSWER = (
    "根据你现有的记账记录和设置，还没有足够的信息回答这个问题。"
    "你可以告诉我新的预算目标或消费偏好(比如「本月餐饮控制在1500元内」)，"
    "或者直接查询具体数字(比如「上个月餐饮一共花了多少」)。"
)
GROUNDING_FALLBACK = (
    "现有上下文没有提供回答所需的具体数值，我不做猜测。"
    "需要精确数据的话，可以直接让我查询账目，或先补充预算、偏好信息。"
)

# 带单位数值: 35元 / 8,888 块 / 20% / ¥99
_MONEY_SUFFIX_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:元|块|percent|%|％)")
_MONEY_PREFIX_RE = re.compile(r"[¥￥]\s*(\d[\d,]*(?:\.\d+)?)")


def extract_money_values(text: str) -> set[float]:
    vals: set[float] = set()
    for m in _MONEY_SUFFIX_RE.finditer(text or ""):
        try:
            vals.add(float(m.group(1).replace(",", "")))
        except ValueError:
            pass
    for m in _MONEY_PREFIX_RE.finditer(text or ""):
        try:
            vals.add(float(m.group(1).replace(",", "")))
        except ValueError:
            pass
    return vals


def ungrounded_money(answer: str, allowed_text: str) -> list[float]:
    """答案中出现、但材料/问题里没有逐字出处的数值。"""
    return sorted(extract_money_values(answer) - extract_money_values(allowed_text))


Retriever = Callable[[list[float], int], Awaitable[list[dict]]]


# ---------------------------------------------------------------------------
# 1. embed_query
# ---------------------------------------------------------------------------
async def embed_query(state: GraphState, *, embedder: Embedder | None = None) -> dict:
    q = (state.get("rewritten_query") or state.get("message") or "").strip()
    if not q:
        return {"query_embedding": [], "docs": []}
    try:
        fn = embedder or _default_embedder()
        emb = (await asyncio.wait_for(fn([q]), timeout=30))[0]
        return {"query_embedding": emb}
    except Exception as e:
        logger.warning("rag embed 失败: %s", e)
        return {"query_embedding": [], "errors": [f"rag embedding 失败: {e}"]}


# ---------------------------------------------------------------------------
# 2. rag_retrieve
# ---------------------------------------------------------------------------
async def rag_retrieve(state: GraphState, *, retriever: Retriever | None = None) -> dict:
    emb = state.get("query_embedding") or []
    if not emb:
        return {"docs": []}
    try:
        fn = retriever or rag_store.default_retriever()
        docs = await asyncio.wait_for(fn(emb, int(state["user_id"])), timeout=30)
        return {"docs": docs}
    except Exception as e:
        logger.warning("rag retrieve 失败: %s", e)
        return {"docs": [], "errors": [f"rag 检索失败: {e}"]}


def route_after_retrieve(state: GraphState) -> str:
    return "generate" if state.get("docs") else "no_context"


def no_context(state: GraphState) -> dict:
    """零命中: 不调用 LLM, 明确"信息不足", 不编造。"""
    return {
        "answer": _with_clarification(state, NO_CONTEXT_ANSWER),
        "rag_citations": [],
        "rag_status": "no_context",
    }


# ---------------------------------------------------------------------------
# 3. rag_generate: LLM 生成 + 数值溯源审计(重试一次后降级)
# ---------------------------------------------------------------------------
async def rag_generate(state: GraphState, *, llm: BaseChatModel | None = None) -> dict:
    s = get_settings()
    docs = state.get("docs") or []
    question = (state.get("rewritten_query") or state.get("message") or "").strip()
    citations = list(dict.fromkeys(rag_store.parse_source_label(d["content"]) for d in docs))
    allowed_text = question + "\n" + "\n".join(d["content"] for d in docs)

    llm = llm or _strong_llm()
    msgs = build_rag_messages(question, docs, state.get("today") or "")

    stray: list[float] = []
    for attempt in range(1 + s.rag_grounding_retries):
        try:
            raw = await asyncio.wait_for(
                llm.ainvoke(msgs), timeout=s.router_timeout_s * 4
            )
            answer = content_to_text(raw.content).strip()
        except Exception as e:
            return {
                "answer": _with_clarification(state, NO_CONTEXT_ANSWER),
                "rag_citations": citations,
                "rag_status": "no_context",
                "errors": [f"rag 生成失败: {type(e).__name__}: {e}"],
            }
        if answer and not (stray := ungrounded_money(answer, allowed_text)):
            return {
                "answer": _with_clarification(state, answer),
                "rag_citations": citations,
                "rag_status": "answered",
            }
        if attempt < s.rag_grounding_retries:
            # 回喂修正: 明确列出不合规数值, 要求重新生成
            msgs = msgs + [
                AIMessage(content=answer or "(空)"),
                HumanMessage(content=CORRECTION_TEMPLATE.format(
                    values="、".join(f"{v:g}" for v in stray) or "(空回答)")),
            ]

    # 审计仍不过 → 宁缺毋滥
    return {
        "answer": _with_clarification(state, GROUNDING_FALLBACK),
        "rag_citations": citations,
        "rag_status": "grounding_fallback",
        "errors": [f"数值未溯源, 已降级: {stray}"],
    }


# ---------------------------------------------------------------------------
def _with_clarification(state: GraphState, answer: str) -> str:
    """低置信路由时(规格: 附带澄清问题), 在回答前先问澄清。"""
    if state.get("needs_clarification") and state.get("clarification"):
        return f"{state['clarification']}\n\n{answer}"
    return answer


def _default_embedder() -> Embedder:
    from app.services.embedding import get_embedder

    return get_embedder()


def _strong_llm() -> BaseChatModel:
    from app.agents.llm import get_strong_llm

    return get_strong_llm()
