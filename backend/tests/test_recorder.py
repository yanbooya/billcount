"""记账解析 Pipeline(record_transaction 分支)测试。

核心不变量: 本分支永不写库 —— 成功只出 proposal 卡片; 失败则 proposal=None,
前端无卡片可确认, 结构上杜绝脏数据落库。
"""
from __future__ import annotations

import asyncio
import json

from app.agents.graph import build_graph, build_record_subgraph
from app.agents.nodes.recorder import INVALID_ANSWER
from tests.helpers import SeqLLM

TODAY = "2026-11-23 15:30 星期一"

GOOD = json.dumps({
    "amount": "35", "category": "午饭", "occurred_at": "2026-11-23 12:30:00",
    "description": "和同事午饭", "account": "微信", "confidence": 0.9,
}, ensure_ascii=False)


def run(sub, state):
    return asyncio.run(sub.ainvoke({"user_id": 1, "session_id": 1, "today": TODAY, **state}))


# ---------------------------------------------------------------------------
def test_happy_path_proposal_card():
    llm = SeqLLM([GOOD])
    out = run(build_record_subgraph(llm=llm),
              {"message": "今天午饭和同事吃了35块, 微信付的"})
    assert out["record_status"] == "proposal"
    p = out["proposal"]
    assert p["amount"] == 35.0
    assert p["category"] == "餐饮"                      # 别名已归一
    assert p["occurred_at"] == "2026-11-23T12:30:00"
    assert p["account"] == "微信"
    assert any("归入" in n for n in p["notes"])
    assert "请确认这笔账" in out["answer"]
    assert "确认之前不会写入" in out["answer"]
    assert llm.n == 1


def test_unparseable_twice_invalid_no_proposal():
    llm = SeqLLM(["这不是JSON", "抱歉我做不到"])
    out = run(build_record_subgraph(llm=llm), {"message": "记一笔账"})
    assert llm.n == 2                                   # 恰好回喂一次
    assert out["record_status"] == "invalid"
    assert out["proposal"] is None                      # ★ 无卡片 = 无法确认 = 不落库
    assert out["answer"] == INVALID_ANSWER
    assert out["errors"]


def test_zero_amount_retry_feedback_mentions_rule():
    zero = json.dumps({"amount": 0, "category": "餐饮", "occurred_at": "",
                       "description": "", "account": "其他", "confidence": 0.1},
                      ensure_ascii=False)
    llm = SeqLLM([zero, GOOD])
    out = run(build_record_subgraph(llm=llm), {"message": "随便记一笔"})
    assert out["record_status"] == "proposal"           # 第二次修正成功
    assert llm.n == 2
    retry_prompt = " ".join(m.content for m in llm.msgs_log[1])
    assert "金额" in retry_prompt and "大于 0" in retry_prompt  # 反馈带回了具体错误


def test_bad_category_retry_then_success():
    bad = json.dumps({"amount": 20, "category": "宠物殡葬", "occurred_at": "2026-11-23 10:00:00",
                      "description": "", "account": "其他", "confidence": 0.8}, ensure_ascii=False)
    llm = SeqLLM([bad, GOOD])
    out = run(build_record_subgraph(llm=llm), {"message": "记一笔"})
    assert out["record_status"] == "proposal"
    feedback = " ".join(m.content for m in llm.msgs_log[1])
    assert "白名单" in feedback


def test_future_time_rejected():
    future = json.dumps({"amount": 100, "category": "购物",
                         "occurred_at": "2027-06-01 09:00:00",
                         "description": "预言", "account": "其他", "confidence": 0.9},
                        ensure_ascii=False)
    llm = SeqLLM([future, future])
    out = run(build_record_subgraph(llm=llm), {"message": "记一笔"})
    assert out["record_status"] == "invalid"
    assert "晚于当前" in str(out["errors"])


# ---------------------------------------------------------------------------
def test_main_graph_record_branch_e2e():
    router_llm = SeqLLM([json.dumps({
        "intent": "record_transaction", "confidence": 0.95,
        "reason": "用户在记一笔消费", "rewritten_query": "今天午饭花了35元",
    }, ensure_ascii=False)])
    record_llm = SeqLLM([GOOD])
    g = build_graph(router_llm=router_llm, record_llm=record_llm)
    out = asyncio.run(g.ainvoke({
        "user_id": 7, "session_id": 3, "today": TODAY,
        "message": "帮我记一下, 今天午饭花了35",
    }))
    assert out["intent"] == "record_transaction"
    assert out["record_status"] == "proposal"
    assert out["proposal"]["amount"] == 35.0
    assert "sql_result" not in out or out.get("sql_result") is None  # 不走 SQL 分支
