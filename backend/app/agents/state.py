"""LangGraph 全局状态定义 (GraphState)。

约定: total=False —— 各节点只返回自己写入的 key 的增量 dict,
由 LangGraph reducer 合并; list[str] 类型的 error 用 operator.add 追加。
"""
from __future__ import annotations

import operator
from typing import Annotated, Literal, TypedDict

from langchain_core.messages import AnyMessage

Intent = Literal["structured_query", "semantic_query", "record_transaction"]


class GraphState(TypedDict, total=False):
    # ---- 输入 ----
    user_id: int
    session_id: int
    message: str
    history: list[AnyMessage]            # 最近对话(由 chat_service 加载注入)
    today: str                           # "2026-11-23 星期五", 供时间表达解析

    # ---- 意图路由节点输出 ----
    intent: Intent
    confidence: float
    intent_reason: str
    rewritten_query: str                 # 规范化后的问题(下游 SQL/RAG 使用)
    needs_clarification: bool            # True → 下游先输出澄清问题
    clarification: str | None            # 澄清话术

    # ---- SQL Agent 子图 ----
    query_spec: dict                     # rewrite_question 产出: {question,time_start,time_end,note}
    schema_ctx: str                      # retrieve_schema 产出: 本次相关表结构+查询规范
    sql: str                             # LLM 原始候选 SQL(未验证,不可执行)
    sql_explanation: str
    sql_final: str | None                # validate 归一化后的实际执行 SQL(仅此可进执行层)
    sql_error: str | None                # 校验/运行错误文本(reflect 的重试信号)
    sql_retry: int                       # reflect 已发起的重试次数
    sql_reflection: str | None           # reflect 回喂给 generate_sql 的修正反馈
    sql_result: list[dict] | None
    sql_truncated: bool
    sql_agent_status: Literal["ok", "retrying", "exhausted"] | None

    # ---- RAG 分支 ----
    query_embedding: list[float]
    docs: list[dict]                   # [{content, source, similarity}] 注入 Prompt 的上下文
    rag_citations: list[str]           # 命中的来源标签(审计/前端展示)
    rag_status: Literal["answered", "no_context", "grounding_fallback"] | None

    # ---- 记账分支 (recorder) ----
    record_raw: dict | None              # 模型抽取中间态(宽容, 未过规则)
    record_error: str | None
    record_retry: int
    record_feedback: str | None          # 回喂抽取节点的修正指令
    proposal: dict | None                # ★ 确认卡片数据; 仅 /transactions/confirm 会落库
    record_status: Literal["proposal", "invalid"] | None

    # ---- 输出 ----
    answer: str
    errors: Annotated[list[str], operator.add]  # 降级/重试审计轨迹
