"""SQL Agent 子图端到端单测: 假 LLM + 假 DB runner, 无网络无数据库。"""
from __future__ import annotations

import asyncio
import json

from langchain_core.messages import AIMessage

from app.agents.graph import build_sql_subgraph
from app.agents.nodes.sql_agent import retrieve_schema

TODAY = "2026-11-23 星期一"
GOOD_SQL = (
    "SELECT ROUND(SUM(amount)::numeric,2) AS total FROM transactions "
    "WHERE user_id = :user_id AND category = '餐饮' "
    "AND occurred_at >= '2026-10-01' AND occurred_at < '2026-11-01'"
)
ROWS = [{"total": 233.5}]


class SeqLLM:
    """按脚本吐回复, 记录调用次数与每次的消息(供断言回喂内容)。"""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.n = 0
        self.msgs_log: list = []

    async def ainvoke(self, msgs):
        self.msgs_log.append(msgs)
        out = self.outputs[min(self.n, len(self.outputs) - 1)]
        self.n += 1
        return AIMessage(content=out)


def rewrite_out(q="2026年10月餐饮总支出是多少"):
    return json.dumps(
        {"question": q, "time_start": "2026-10-01", "time_end": "2026-11-01", "note": None},
        ensure_ascii=False,
    )


def gen_out(sql=GOOD_SQL):
    return json.dumps({"sql": sql, "explanation": "按月汇总餐饮支出"}, ensure_ascii=False)


def base_state():
    return {
        "user_id": 7, "session_id": 1,
        "message": "上个月吃饭花了多少",
        "rewritten_query": "2026年10月餐饮总支出",
        "today": TODAY,
    }


def last_user_text(llm, call_index):
    msgs = llm.msgs_log[call_index]
    return msgs[-1].content


# ---------------------------------------------------------------- 主流程
def test_happy_path():
    llm = SeqLLM([rewrite_out(), gen_out()])
    executed = []

    async def runner(sql, uid):
        executed.append((sql, uid))
        return ROWS, False

    sg = build_sql_subgraph(llm=llm, db_runner=runner)
    st = asyncio.run(sg.ainvoke(base_state()))

    assert st["sql_agent_status"] == "ok"
    assert st["sql_result"] == ROWS
    assert st["query_spec"]["time_start"] == "2026-10-01"
    # 执行的是归一化后的 sql_final(含 :user_id + 自动 LIMIT), 且 user_id 由后端注入
    assert executed == [(st["sql_final"], 7)]
    assert ":user_id" in st["sql_final"] and "LIMIT 500" in st["sql_final"]
    assert llm.n == 2  # rewrite + generate 各一次


def test_validation_reject_then_fix():
    llm = SeqLLM([
        rewrite_out(),
        gen_out("DELETE FROM transactions WHERE user_id = :user_id"),  # 坏 SQL
        gen_out(),                                                      # 修正后
    ])
    executed = []

    async def runner(sql, uid):
        executed.append(sql)
        return ROWS, False

    st = asyncio.run(build_sql_subgraph(llm=llm, db_runner=runner).ainvoke(base_state()))
    assert st["sql_agent_status"] == "ok"
    assert llm.n == 3
    assert len(executed) == 1  # 被 validate 拒绝的 SQL 从未进入执行层
    # 重试时把校验失败原因回喂给了 generate
    assert "SQL 校验拒绝" in last_user_text(llm, 2)
    assert "DELETE" in last_user_text(llm, 2)  # 附上了上一版 SQL


def test_empty_result_retries_twice_then_friendly():
    llm = SeqLLM([rewrite_out()] + [gen_out()] * 3)
    called = []

    async def empty_runner(sql, uid):
        called.append(sql)
        return [], False

    st = asyncio.run(build_sql_subgraph(llm=llm, db_runner=empty_runner).ainvoke(base_state()))
    assert st["sql_agent_status"] == "exhausted"
    assert llm.n == 4                # 首发 + 恰好 2 次重试
    assert len(called) == 3          # 每版 SQL 都真实执行过
    assert "没有查到你符合条件的账目" in st["answer"]
    assert st.get("errors") in (None, [])  # 空数据不算故障
    # 空结果的反馈文案指向常见原因
    assert "0 行" in last_user_text(llm, 2)
    assert "category" in last_user_text(llm, 2)


def test_runtime_error_exhausted_returns_friendly_error():
    llm = SeqLLM([rewrite_out()] + [gen_out()] * 3)

    async def broken(sql, uid):
        raise RuntimeError("relation does not exist")

    st = asyncio.run(build_sql_subgraph(llm=llm, db_runner=broken).ainvoke(base_state()))
    assert st["sql_agent_status"] == "exhausted"
    assert "抱歉" in st["answer"]
    assert any("放弃" in e for e in st.get("errors", []))
    assert st["sql_result"] is None


def test_transient_runtime_error_recovers():
    llm = SeqLLM([rewrite_out(), gen_out(), gen_out()])
    calls = {"n": 0}

    async def flaky(sql, uid):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("canceling statement due to statement timeout")
        return ROWS, False

    st = asyncio.run(build_sql_subgraph(llm=llm, db_runner=flaky).ainvoke(base_state()))
    assert st["sql_agent_status"] == "ok"
    assert st["sql_result"] == ROWS
    assert llm.n == 3  # 一次失败一次重试


def test_llm_garbage_output_recovers_via_reflect():
    # generate 持续失败(返回非 JSON): 不会崩溃, 走满重试后给友好文案
    llm = SeqLLM([rewrite_out(), "对不起我不会写SQL", "还是不行", "呵呵"])

    async def runner(sql, uid):  # 永远不该被调用
        raise AssertionError("unreachable")

    st = asyncio.run(build_sql_subgraph(llm=llm, db_runner=runner).ainvoke(base_state()))
    assert st["sql_agent_status"] == "exhausted"
    assert "抱歉" in st["answer"]
    assert llm.n == 4


# ---------------------------------------------------------------- 节点级细节
def test_retrieve_schema_keyword_picks_budgets():
    out = retrieve_schema({"query_spec": {"question": "这个月餐饮预算超了多少"}})
    assert "budgets" in out["schema_ctx"] and "transactions" in out["schema_ctx"]
    out2 = retrieve_schema({"query_spec": {"question": "10月总支出"}})
    assert "budgets" not in out2["schema_ctx"]


def test_rewrite_bad_date_normalized_to_none():
    llm = SeqLLM([
        json.dumps({"question": "q", "time_start": "上个月", "time_end": None, "note": None},
                   ensure_ascii=False),
        gen_out(),
    ])

    async def runner(sql, uid):
        return ROWS, False

    st = asyncio.run(build_sql_subgraph(llm=llm, db_runner=runner).ainvoke(base_state()))
    assert st["query_spec"]["time_start"] is None  # 非法日期格式被 Pydantic 拦成 None
    assert st["sql_agent_status"] == "ok"


def test_subgraph_is_composable_as_main_graph_node():
    from app.agents.graph import build_graph, build_sql_subgraph

    gr = build_graph()  # 装配期不触网: 只验证图能编译
    assert {"intent_router", "sql_agent", "rag", "recorder"} <= set(gr.get_graph().nodes)
    # 编译后的子图(与主图同 state schema)可直接作为节点挂接, 内部结构独立完整
    sub = build_sql_subgraph()
    assert {"rewrite_question", "retrieve_schema", "generate_sql",
            "validate_sql", "execute_sql", "reflect"} <= set(sub.get_graph().nodes)


def test_main_graph_structured_path_e2e():
    """意图路由判为 structured_query 后, 全链路穿透 SQL 子图。"""
    from app.agents.graph import build_graph

    router_llm = SeqLLM([json.dumps({
        "intent": "structured_query", "confidence": 0.9, "reason": "明确取数",
        "rewritten_query": "2026年10月餐饮总支出", "clarification": None},
        ensure_ascii=False)])
    sql_llm = SeqLLM([rewrite_out(), gen_out()])

    async def runner(sql, uid):
        return ROWS, False

    gr = build_graph(router_llm=router_llm, sql_llm=sql_llm, db_runner=runner)
    st = asyncio.run(gr.ainvoke(base_state()))
    assert st["intent"] == "structured_query"
    assert st["sql_agent_status"] == "ok"
    assert st["sql_result"] == ROWS
