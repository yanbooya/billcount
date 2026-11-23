"""SSE 对话编排: store 持久化 + LangGraph 执行 + 事件流生成。

事件协议(与 miniprogram/utils/sse.js 一一对应):
  meta     会话/消息 id、最终 intent
  progress 图节点级进度(stage + 标签, 附审计用的 sql 等)
  data     结构化查询结果 {sql, rows, truncated}
  token    流式文本增量 {delta}
  proposal 记账确认卡片数据(用户确认前绝不落库)
  done     助手消息 id(全量事件已持久化到 messages.meta)
  error    {code, message}
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, AsyncIterator

from langchain_core.messages import AIMessage, HumanMessage

from app.core.config import get_settings
from app.services import stores as _stores

logger = logging.getLogger(__name__)

# 顶层节点 → 进度标签
_STAGE_LABELS = {
    "intent_router": "正在理解你的意图…",
    "sql_agent": "正在查询账目数据…",
    "rag": "正在检索相关上下文…",
    "recorder": "正在解析这笔账…",
}


def sse_frame(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def _to_lc_messages(history: list[tuple[str, str]]):
    return [
        HumanMessage(content=c) if r == "user" else AIMessage(content=c)
        for r, c in history if r in ("user", "assistant")
    ]


async def stream_chat(
    *,
    user_id: int,
    message: str,
    session_id: int | None = None,
    graph=None,
    store=None,
) -> AsyncIterator[str]:
    """生成 SSE 帧流。user_id 只信 JWT 参数, 不接受任何外部传入。"""
    s = get_settings()
    store = store or _stores.ChatStore()
    try:
        sid = await store.ensure_session(user_id, session_id)
        umid = await store.add_message(user_id, sid, "user", message)
    except Exception as e:  # noqa: BLE001
        logger.exception("会话初始化失败")
        yield sse_frame("error", {"code": "session_error", "message": str(e)})
        return

    yield sse_frame("meta", {"session_id": sid, "user_message_id": umid})

    try:
        history = await store.load_history(user_id, sid, limit=s.router_history_turns + 1)
    except Exception:  # noqa: BLE001
        history = []
    history = history[:-1]  # 去掉刚写入的本轮用户消息

    state_in = {
        "user_id": user_id,
        "session_id": sid,
        "message": message,
        "history": _to_lc_messages(history),
        "today": _today_str(),
    }

    graph = graph or _get_default_graph()
    final: dict[str, Any] = {}
    try:
        async for update in graph.astream(state_in, stream_mode="updates"):
            for node, delta in (update or {}).items():
                if not isinstance(delta, dict):
                    continue
                final.update({k: v for k, v in delta.items() if v is not None})
                payload: dict[str, Any] = {"stage": node}
                if label := _STAGE_LABELS.get(node):
                    payload["label"] = label
                if node == "intent_router":
                    payload.update({"intent": delta.get("intent"),
                                    "confidence": delta.get("confidence")})
                if delta.get("sql_final"):
                    payload["sql"] = delta["sql_final"]  # 审计展示, 不可执行回来
                if delta.get("errors"):
                    payload["detail"] = delta["errors"][-1]
                yield sse_frame("progress", payload)
    except Exception as e:  # noqa: BLE001
        logger.exception("graph 执行失败")
        yield sse_frame("error", {"code": "graph_error", "message": str(e)})
        return

    # ---- 结构化产物事件 ----
    if final.get("sql_result") is not None:
        yield sse_frame("data", {
            "rows": final["sql_result"][:50],
            "truncated": bool(final.get("sql_truncated")) or len(final["sql_result"]) > 50,
            "sql": final.get("sql_final"),
        })
    if final.get("proposal"):
        yield sse_frame("proposal", final["proposal"])

    # ---- 打字机 token 流 ----
    answer = final.get("answer") or "我暂时无法回答这个问题，可以换个说法试试。"
    size = max(s.sse_chunk_chars, 1)
    for i in range(0, len(answer), size):
        yield sse_frame("token", {"delta": answer[i:i + size]})
        if s.sse_flush_delay_s:
            await asyncio.sleep(s.sse_flush_delay_s)

    # ---- 持久化(含审计 meta, 刷新页面可还原卡片/数据) ----
    meta = {
        "intent": final.get("intent"),
        "confidence": final.get("confidence"),
        "sql": final.get("sql_final"),
        "rows_sample": (final.get("sql_result") or [])[:20] or None,
        "citations": final.get("rag_citations") or None,
        "rag_status": final.get("rag_status"),
        "record_status": final.get("record_status"),
        "proposal": final.get("proposal"),
        "errors": final.get("errors") or None,
    }
    try:
        mid = await store.add_message(user_id, sid, "assistant", answer, meta=meta)
        yield sse_frame("done", {"message_id": mid})
    except Exception as e:  # noqa: BLE001
        logger.exception("助手消息保存失败")
        yield sse_frame("error", {"code": "persist_error", "message": str(e)})


# ---------------------------------------------------------------------------
_default_graph = None


def _get_default_graph():
    global _default_graph
    if _default_graph is None:
        from app.agents.graph import build_graph

        _default_graph = build_graph()
    return _default_graph


_WEEKDAYS = "一二三四五六日"


def _today_str() -> str:
    from datetime import datetime

    now = datetime.now()
    return f"{now:%Y-%m-%d %H:%M} 星期{_WEEKDAYS[now.weekday()]}"
