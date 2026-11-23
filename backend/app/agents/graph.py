"""LangGraph 图装配。

目前提供:
- build_sql_subgraph(): SQL Agent 子图(可独立编译/调用/测试, 依赖可注入)
- build_rag_subgraph(): 语义问答分支(embed → retrieve → generate/no_context)
- build_graph(): 主图(intent_router + sql_agent + rag; recorder 分支留桩)

子图与主图共用 GraphState schema, 因此编译后的子图可直接作为主图节点。
"""
from __future__ import annotations

from functools import partial
from typing import Awaitable, Callable

from langgraph.graph import END, START, StateGraph

from app.agents.nodes.rag import (
    embed_query,
    no_context,
    rag_generate,
    rag_retrieve,
    route_after_retrieve,
)
from app.agents.nodes.recorder import (
    record_extract,
    record_reflect,
    record_validate,
    route_after_record_reflect,
)
from app.agents.nodes.sql_agent import (
    execute_sql,
    generate_sql,
    reflect,
    retrieve_schema,
    rewrite_question,
    route_after_reflect,
    route_after_validate,
    validate_sql,
)
from app.agents.nodes.router import dispatch, intent_router
from app.agents.state import GraphState

DbRunner = Callable[[str, int], Awaitable[tuple[list[dict], bool]]]


def build_sql_subgraph(*, llm=None, db_runner: DbRunner | None = None):
    """SQL Agent 子图。

    依赖注入(均可省):
      llm       —— 假模型/自定义模型(测试与离线环境)
      db_runner —— async (sql_final, user_id) -> (rows, truncated);
                   省省略则用 sql_guard.run_readonly 走真实只读事务
    """
    sg = StateGraph(GraphState)
    sg.add_node("rewrite_question", rewrite_question if llm is None else partial(rewrite_question, llm=llm))
    sg.add_node("retrieve_schema", retrieve_schema)
    sg.add_node("generate_sql", generate_sql if llm is None else partial(generate_sql, llm=llm))
    sg.add_node("validate_sql", validate_sql)
    sg.add_node("execute_sql", execute_sql if db_runner is None else partial(execute_sql, db_runner=db_runner))
    sg.add_node("reflect", reflect)

    sg.add_edge(START, "rewrite_question")
    sg.add_edge("rewrite_question", "retrieve_schema")
    sg.add_edge("retrieve_schema", "generate_sql")
    sg.add_edge("generate_sql", "validate_sql")
    sg.add_conditional_edges(
        "validate_sql", route_after_validate,
        {"execute_sql": "execute_sql", "reflect": "reflect"},
    )
    sg.add_edge("execute_sql", "reflect")
    sg.add_conditional_edges(
        "reflect", route_after_reflect,
        {"generate_sql": "generate_sql", END: END},
    )
    return sg.compile()


# ---------------------------------------------------------------------------
# RAG 子图
# ---------------------------------------------------------------------------
def build_rag_subgraph(*, llm=None, embedder=None, retriever=None):
    """语义问答分支。依赖注入均可省:
      llm       —— 生成模型(强)
      embedder  —— async (list[str]) -> list[list[float]]
      retriever —— async (embedding, user_id) -> list[RagDoc]; 默认双来源 pgvector 检索
    """
    sg = StateGraph(GraphState)
    sg.add_node("embed_query", embed_query if embedder is None else partial(embed_query, embedder=embedder))
    sg.add_node("rag_retrieve", rag_retrieve if retriever is None else partial(rag_retrieve, retriever=retriever))
    sg.add_node("rag_generate", rag_generate if llm is None else partial(rag_generate, llm=llm))
    sg.add_node("no_context", no_context)

    sg.add_edge(START, "embed_query")
    sg.add_edge("embed_query", "rag_retrieve")
    sg.add_conditional_edges(
        "rag_retrieve", route_after_retrieve,
        {"generate": "rag_generate", "no_context": "no_context"},
    )
    sg.add_edge("rag_generate", END)
    sg.add_edge("no_context", END)
    return sg.compile()


# ---------------------------------------------------------------------------
# 记账子图: 抽取 → 规则校验 → reflect(确认卡片 / 重试 / 致歉), 本分支永不写库
# ---------------------------------------------------------------------------
def build_record_subgraph(*, llm=None):
    sg = StateGraph(GraphState)
    sg.add_node("record_extract", record_extract if llm is None else partial(record_extract, llm=llm))
    sg.add_node("record_validate", record_validate)
    sg.add_node("record_reflect", record_reflect)

    sg.add_edge(START, "record_extract")
    sg.add_edge("record_extract", "record_validate")
    sg.add_edge("record_validate", "record_reflect")
    sg.add_conditional_edges(
        "record_reflect", route_after_record_reflect,
        {"record_extract": "record_extract", END: END},
    )
    return sg.compile()


# ---------------------------------------------------------------------------
# 主图: intent_router → {sql_agent | rag | recorder} → END
# ---------------------------------------------------------------------------
def build_graph(*, router_llm=None, sql_llm=None, db_runner=None,
                rag_llm=None, embedder=None, rag_retriever=None,
                record_llm=None, checkpointer=None):
    g = StateGraph(GraphState)
    g.add_node("intent_router", intent_router if router_llm is None else partial(intent_router, llm=router_llm))
    g.add_node("sql_agent", build_sql_subgraph(llm=sql_llm, db_runner=db_runner))
    g.add_node("rag", build_rag_subgraph(llm=rag_llm, embedder=embedder, retriever=rag_retriever))
    g.add_node("recorder", build_record_subgraph(llm=record_llm))

    g.add_edge(START, "intent_router")
    g.add_conditional_edges(
        "intent_router", dispatch,
        {"structured_query": "sql_agent", "semantic_query": "rag",
         "record_transaction": "recorder"},
    )
    g.add_edge("sql_agent", END)
    g.add_edge("rag", END)
    g.add_edge("recorder", END)
    return g.compile(checkpointer=checkpointer)
