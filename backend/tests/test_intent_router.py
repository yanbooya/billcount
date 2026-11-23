"""意图路由节点离线单测: 不依赖任何真实 LLM / 网络。

覆盖:
  严格 JSON 解析 / 围栏容错 / 重试一次成功 / 重试仍失败降级 /
  低置信改判 semantic_query+澄清 / confidence 脏值强转 / LLM 异常降级 /
  LangGraph 节点与 dispatch 契约。
"""
from __future__ import annotations

import asyncio
import json

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage

from app.agents.nodes.router import (
    DEFAULT_CLARIFICATION,
    dispatch,
    extract_json,
    intent_router,
    route_intent,
)

TODAY = "2026-11-23 星期一"


def run(coro):
    return asyncio.run(coro)


def ok_json(intent="structured_query", conf=0.92, **kw):
    payload = {
        "intent": intent,
        "confidence": conf,
        "reason": kw.get("reason", "含明确取数诉求"),
        "rewritten_query": kw.get("rewritten", "2026年10月餐饮支出合计"),
        "clarification": kw.get("clarification"),
    }
    return json.dumps(payload, ensure_ascii=False)


class RaisingLLM:
    """网络/服务持续异常的场景。"""

    async def ainvoke(self, msgs):
        raise TimeoutError("llm unreachable")


class SeqLLM:
    """按脚本顺序吐输出、并记录调用次数的假模型。"""

    def __init__(self, outputs: list[str]):
        self.outputs = list(outputs)
        self.n = 0

    async def ainvoke(self, msgs):
        out = self.outputs[min(self.n, len(self.outputs) - 1)]
        self.n += 1
        return AIMessage(content=out)


# ---------------------------------------------------------------- 解析路径
def test_plain_json():
    llm = GenericFakeChatModel(messages=iter([ok_json()]))
    r = run(route_intent("上个月吃饭花了多少", None, llm=llm, today=TODAY))
    assert r.intent == "structured_query" and r.confidence == 0.92
    assert r.rewritten_query == "2026年10月餐饮支出合计"


def test_markdown_fence_and_prose():
    bad_shape = "好的，我的判断如下:\n```json\n" + ok_json("record_transaction") + "\n```\n以上。"
    llm = GenericFakeChatModel(messages=iter([bad_shape]))
    r = run(route_intent("今天午饭35", None, llm=llm, today=TODAY))
    assert r.intent == "record_transaction"


def test_python_dict_literal_tolerated():
    py_repr = "{'intent': 'semantic_query', 'confidence': 0.8, 'reason': '归因', 'rewritten_query': '为什么餐饮变高', 'clarification': None}"
    llm = GenericFakeChatModel(messages=iter([py_repr]))
    r = run(route_intent("为什么我吃饭花这么多", None, llm=llm, today=TODAY))
    assert r.intent == "semantic_query"


def test_confidence_dirty_values_coerced():
    llm = GenericFakeChatModel(messages=iter([ok_json(conf="85%")]))
    r = run(route_intent("x", None, llm=llm, today=TODAY))
    assert abs(r.confidence - 0.85) < 1e-9


# ---------------------------------------------------------------- 重试路径
def test_retry_once_then_success():
    llm = SeqLLM(["我不是JSON，我道歉。", ok_json()])
    r = run(route_intent("上个月吃饭花了多少", None, llm=llm, today=TODAY))
    assert r.intent == "structured_query"  # 第二次成功
    assert llm.n == 2                      # 恰好: 首发 + 重试一次


def test_retry_exhausted_falls_back_to_semantic():
    llm = SeqLLM(["garbage one", "still not json {"])
    r = run(route_intent("帮我弄一下那个", None, llm=llm, today=TODAY))
    assert r.intent == "semantic_query"
    assert r.confidence == 0.0
    assert r.clarification == DEFAULT_CLARIFICATION
    assert "降级" in r.reason
    assert r.rewritten_query == "帮我弄一下那个"  # 保留原话


def test_llm_error_falls_back():
    r = run(route_intent("随便什么", None, llm=RaisingLLM(), today=TODAY))
    assert r.intent == "semantic_query" and r.confidence == 0.0


# ---------------------------------------------------------------- 低置信约束
def test_low_confidence_reclassified_with_clarification():
    # 模型自报 structured 但置信不足, 且没给澄清 → 必须改判 + 补默认澄清
    r = run(route_intent(
        "那个钱", None, llm=GenericFakeChatModel(
            messages=iter([ok_json("structured_query", conf=0.31)])), today=TODAY))
    assert r.intent == "semantic_query"
    assert r.clarification == DEFAULT_CLARIFICATION


def test_low_confidence_keeps_model_clarification():
    model_clar = "你是想查上个月的汇总，还是要记一笔新账？"
    raw = ok_json("record_transaction", conf=0.4, clarification=model_clar)
    r = run(route_intent(raw and "记一下", None,
                         llm=GenericFakeChatModel(messages=iter([raw])), today=TODAY))
    assert r.intent == "semantic_query"          # 改判
    assert r.clarification == model_clar         # 保留模型生成的澄清


def test_empty_rewritten_query_backfilled():
    raw = json.dumps({"intent": "semantic_query", "confidence": 0.9,
                      "reason": "r", "rewritten_query": ""}, ensure_ascii=False)
    r = run(route_intent("信用卡分期是什么", None,
                         llm=GenericFakeChatModel(messages=iter([raw])), today=TODAY))
    assert r.rewritten_query == "信用卡分期是什么"


# ---------------------------------------------------------------- extract_json
def test_extract_json_rejects_prose():
    with pytest.raises(ValueError):
        extract_json("纯文字没有对象")


def test_extract_json_balanced_nested():
    obj = extract_json('前缀 {"a": {"b": "}"}, "intent": "semantic_query"} 后缀')
    assert obj["a"]["b"] == "}"


# ---------------------------------------------------------------- 节点契约
def test_node_state_roundtrip():
    state = {
        "user_id": 7,
        "message": "上个月餐饮花了多少",
        "history": [HumanMessage(content="你好")],
        "today": TODAY,
    }
    import app.agents.nodes.router as router_mod

    orig = router_mod._default_router_llm
    router_mod._default_router_llm = lambda: GenericFakeChatModel(
        messages=iter([ok_json()]))
    try:
        out = run(intent_router(state))
    finally:
        router_mod._default_router_llm = orig

    assert set(out) == {"intent", "confidence", "intent_reason",
                        "rewritten_query", "needs_clarification", "clarification"}
    assert out["intent"] == "structured_query"
    assert out["needs_clarification"] is False
    assert dispatch({**state, **out}) == "structured_query"


def test_dispatch_defaults_to_semantic():
    assert dispatch({}) == "semantic_query"
