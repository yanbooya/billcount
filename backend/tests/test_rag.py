"""RAG 分支单测: 格式化/排序过滤/数值溯源审计/子图流程/主图穿透。全程离线。"""
from __future__ import annotations

import asyncio
import datetime as dt
import decimal
import json

from app.agents.graph import build_graph, build_rag_subgraph
from app.agents.nodes import rag as rag_nodes
from app.services import rag_store
from tests.helpers import FakeEmbedder, SeqLLM

TODAY = "2026-11-23 星期一"
BUDGET_DOC = {"content": "[预算|月度|餐饮] 月度餐饮预算为2000元",
              "source": "context", "similarity": 0.86}
TXN_DOC = {"content": "[记账|2026-11-23|交通] 35元 | 打车",
           "source": "txn", "similarity": 0.71}


def run(coro):
    return asyncio.run(coro)


def base_state(**kw):
    st = {"user_id": 7, "message": "我餐饮预算还够吗",
          "rewritten_query": "2026年11月餐饮预算是否充足", "today": TODAY}
    st.update(kw)
    return st


# ================================================================ 写入侧格式化
def test_format_txn_document():
    c = rag_store.format_txn_document(
        occurred_at=dt.datetime(2026, 11, 23, 12, 30, tzinfo=dt.timezone.utc),
        category="交通", amount=decimal.Decimal("35.00"), description="打车")
    assert c == "[记账|2026-11-23|交通] 35元 | 打车"


def test_format_budget_document():
    assert rag_store.format_budget_document(
        category="ALL", amount=5000, period="monthly") == "[预算|月度|总预算] 月度总预算为5000元"
    assert rag_store.format_budget_document(
        category="餐饮", amount=decimal.Decimal("2000.00"), period="monthly") == \
        "[预算|月度|餐饮] 月度餐饮预算为2000元"


def test_fmt_money_and_truncate():
    assert rag_store.fmt_money(decimal.Decimal("35.50")) == "35.5"
    assert rag_store.fmt_money("1200.00") == "1200"
    long_doc = rag_store.format_preference_document("x" * 500)
    assert long_doc.startswith("[偏好] ") and len(long_doc) <= 500


def test_parse_source_label():
    assert rag_store.parse_source_label(BUDGET_DOC["content"]) == "预算|月度|餐饮"
    assert rag_store.parse_source_label("无前缀文本") == "上下文"


# ================================================================ 排序过滤
def test_rank_documents_threshold_dedup_topk():
    docs = [
        {"content": "a", "similarity": 0.90},
        {"content": "b", "similarity": 0.20},   # 距离 0.8 > 0.45 → 剔除
        {"content": "c", "similarity": 0.55},   # 距离 0.45 恰好保留
        {"content": "a", "similarity": 0.95},   # 重复内容去重(保留更高相似度)
    ]
    out = rag_store.rank_documents(docs, max_distance=0.45, top_k=2)
    assert [d["content"] for d in out] == ["a", "c"]
    assert out[0]["similarity"] == 0.95


# ================================================================ 数值溯源审计
def test_extract_and_ungrounded_money():
    allowed = "月度餐饮预算为2000元 交通 35元"
    assert rag_nodes.ungrounded_money("根据预算2000元，花了35元", allowed) == []
    assert rag_nodes.ungrounded_money("2,000元预算已用完", allowed) == []   # 千分位等价
    assert rag_nodes.ungrounded_money("已消费8888元", allowed) == [8888.0]
    assert rag_nodes.ungrounded_money("涨幅约20%", allowed) == [20.0]
    assert rag_nodes.ungrounded_money("¥99 的支出", "材料: ¥99") == []
    # 无单位的日期/序号不参与审计
    assert rag_nodes.ungrounded_money("2026年11月23日记录", allowed) == []


# ================================================================ 子图流程
def make_subgraph(reply, docs=(BUDGET_DOC, TXN_DOC)):
    llm = SeqLLM(reply if isinstance(reply, list) else [reply])
    emb = FakeEmbedder()
    captured = {}

    async def retriever(e, uid):
        captured["uid"] = uid
        return list(docs)

    sg = build_rag_subgraph(llm=llm, embedder=emb, retriever=retriever)
    return sg, llm, emb, captured


def test_rag_hit_cites_sources():
    answer = "根据你月度的餐饮预算，上限是2000元；你11月23日还有一笔35元的打车支出。"
    sg, llm, emb, cap = make_subgraph(answer)
    st = run(sg.ainvoke(base_state()))
    assert st["rag_status"] == "answered"
    assert st["answer"] == answer
    assert st["rag_citations"] == ["预算|月度|餐饮", "记账|2026-11-23|交通"]
    assert st["docs"] == [BUDGET_DOC, TXN_DOC]
    assert llm.n == 1 and emb.n == 1 and cap["uid"] == 7
    # 材料(带来源标签)已注入 Prompt
    prompt = llm.msgs_log[0][-1].content
    assert "[预算|月度|餐饮]" in prompt and "[记账|2026-11-23|交通]" in prompt


def test_rag_no_docs_says_insufficient_without_llm():
    sg, llm, emb, cap = make_subgraph(["不应该被调用"], docs=[])
    st = run(sg.ainvoke(base_state()))
    assert st["rag_status"] == "no_context"
    assert "足够的信息" in st["answer"]
    assert llm.n == 0          # 零命中绝不生成 → 无从编造
    assert st["rag_citations"] == []


def test_rag_grounding_violation_corrected_once():
    sg, llm, emb, cap = make_subgraph([
        "你的餐饮预算是2000元，目前已经花了8888元。",          # 编造 8888
        "你的餐饮预算为2000元，具体消耗请让我查询账目。",        # 合规
    ])
    st = run(sg.ainvoke(base_state()))
    assert st["rag_status"] == "answered"
    assert "8888" not in st["answer"]
    assert llm.n == 2
    correction = llm.msgs_log[1][-1].content
    assert "在材料里不存在" in correction and "8888" in correction


def test_rag_grounding_still_violating_falls_back():
    sg, llm, emb, cap = make_subgraph([
        "肯定超了，花了8888元。",
        "那大概是9999元吧。",
    ])
    st = run(sg.ainvoke(base_state()))
    assert st["rag_status"] == "grounding_fallback"
    assert "8888" not in st["answer"] and "9999" not in st["answer"]
    assert any("未溯源" in e for e in st.get("errors", []))


def test_rag_embed_failure_degrades_to_no_context():
    llm = SeqLLM(["n/a"])
    emb = FakeEmbedder(exc=RuntimeError("embedding 服务不可用"))
    called = []

    async def retriever(e, uid):
        called.append(1)
        return [BUDGET_DOC]

    sg = build_rag_subgraph(llm=llm, embedder=emb, retriever=retriever)
    st = run(sg.ainvoke(base_state()))
    assert st["rag_status"] == "no_context"
    assert not called                      # 拿不到向量就不检索
    assert any("embedding" in e for e in st.get("errors", []))


def test_rag_retrieve_failure_degrades():
    llm = SeqLLM(["n/a"])

    async def broken(e, uid):
        raise RuntimeError("pgvector down")

    sg = build_rag_subgraph(llm=llm, embedder=FakeEmbedder(), retriever=broken)
    st = run(sg.ainvoke(base_state()))
    assert st["rag_status"] == "no_context"
    assert llm.n == 0
    assert any("检索失败" in e for e in st.get("errors", []))


def test_rag_prepends_clarification_when_low_confidence():
    sg, llm, emb, cap = make_subgraph(["好问题。"])
    st = run(sg.ainvoke(base_state(
        needs_clarification=True,
        clarification="你是想查具体数字，还是听我的建议？")))
    assert st["answer"].startswith("你是想查具体数字")


# ================================================================ 主图穿透
def test_main_graph_semantic_path_e2e():
    router_llm = SeqLLM([json.dumps({
        "intent": "semantic_query", "confidence": 0.85, "reason": "归因",
        "rewritten_query": "为什么最近开销大", "clarification": None},
        ensure_ascii=False)])
    rag_llm = SeqLLM(["根据你月度的餐饮预算2000元，最近的35元打车等记录显示消费平稳。"])

    async def retriever(e, uid):
        return [BUDGET_DOC, TXN_DOC]

    gr = build_graph(router_llm=router_llm, rag_llm=rag_llm,
                     embedder=FakeEmbedder(), rag_retriever=retriever)
    st = run(gr.ainvoke({
        "user_id": 7, "message": "为什么我最近开销变大了", "today": TODAY}))
    assert st["intent"] == "semantic_query"
    assert st["rag_status"] == "answered"
    assert "2000元" in st["answer"]
    assert len(st["rag_citations"]) == 2
