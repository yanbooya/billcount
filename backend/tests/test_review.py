"""AI 月度点评链路测试: 事实组装/渲染、结构校验、数值溯源审计、回喂与降级、API 面。

全离线: FakeStatsStore + SeqLLM + FakeEmbedder, 零网络零数据库。
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import pytest

from app.agents.prompts.review import REVIEW_CORRECTION_TEMPLATE
from app.main import create_app
from app.services import review_service as rs
from app.services import stats_service as ss
from tests.helpers import FakeEmbedder, SeqLLM
from tests.test_api_sse import FakeUserStore, auth, login  # 复用替身与助手

# --------------------------------------------------------------------------- 数据
DATA_CUR = {
    "by_category": [
        {"category": "餐饮", "total": 520.0, "count": 5},
        {"category": "交通", "total": 180.0, "count": 4},
        {"category": "工资", "total": 5000.0, "count": 1},
    ],
    "budgets": [{"id": 1, "category": "餐饮", "amount": 1000.0, "period": "monthly"}],
    "start": "2026-11-01", "end": "2026-12-01",
}
DATA_PREV = {
    "by_category": [{"category": "餐饮", "total": 300.0, "count": 3}],
    "budgets": [{"id": 1, "category": "餐饮", "amount": 1000.0, "period": "monthly"}],
    "start": "2026-10-01", "end": "2026-11-01",
}
DATA_EMPTY = {"by_category": [], "budgets": [], "start": "", "end": ""}

OK_JSON = json.dumps({
    "score": 78,
    "verdict": "本月总支出700元，结余4300元",
    "items": [
        {"title": "消费结构", "text": "餐饮520元占比74.3%，是最大开销"},
        {"title": "预算执行", "text": "餐饮预算1000元已花520元，尚未超支"},
        {"title": "环比变化", "text": "支出比上月增长133.3%"},
        {"title": "改善建议", "text": "关注餐饮520元的上涨趋势"},
    ],
}, ensure_ascii=False)

# 999元 在材料/参考里都不存在 → 必被审计拦下
BAD_JSON = OK_JSON.replace("520元的上涨趋势", "999元的上涨趋势")


class TwoMonthStore:
    def __init__(self, cur=DATA_CUR, prev=DATA_PREV):
        self.by_month = {"2026-11": cur, "2026-10": prev}
        self.seen: list = []

    async def summary_data(self, user_id, start, end):
        self.seen.append((user_id, start, end))
        return self.by_month.get(f"{start:%Y-%m}", DATA_EMPTY)


class EmptyStore:
    """任何月份都无账(防"今天恰好是 2026-11"这类日历巧合穿透 fixture)。"""

    def __init__(self):
        self.seen: list = []

    async def summary_data(self, user_id, start, end):
        self.seen.append((user_id, start, end))
        return DATA_EMPTY


async def _noop_retriever(emb, uid):
    return []


def _run(coro):
    return asyncio.run(coro)


def gen(store=None, outputs=(OK_JSON,), *, embedder=None, retriever=_noop_retriever,
        month="2026-11", uid=7):
    llm = SeqLLM(outputs)
    res = _run(rs.generate_review(
        uid, month,
        stats_store=store or TwoMonthStore(),
        llm=llm,
        embedder=embedder if embedder is not None else FakeEmbedder(),
        retriever=retriever,
    ))
    return res, llm


# --------------------------------------------------------------------------- 纯函数
def test_assemble_facts_mom_math():
    cur = ss.build_summary("2026-11", DATA_CUR)
    prev = ss.build_summary("2026-10", DATA_PREV)
    f = rs.assemble_facts(cur, prev)
    assert (f["expense"], f["income"], f["net"]) == (700.0, 5000.0, 4300.0)
    assert f["mom_expense_pct"] == 133.3          # (700-300)/300
    assert f["mom_income_pct"] is None            # 上月收入 0 → 不除零造数
    assert f["budget_status"][0]["remaining"] == 480.0


def test_render_material_carries_units_for_grounding():
    f = rs.assemble_facts(ss.build_summary("2026-11", DATA_CUR),
                          ss.build_summary("2026-10", DATA_PREV))
    text = rs.render_material(f)
    # 审计正则只认带单位数字, 渲染层必须把 元/% 带上
    assert "700元" in text and "74.3%" in text and "133.3%" in text
    assert "预算 1000元" in text and "已花 520元" in text
    assert "上月没有收入" in text                  # mom_income None 的定性表述


def test_render_material_no_budget():
    f = rs.assemble_facts(ss.build_summary("2026-11", DATA_EMPTY),
                          ss.build_summary("2026-10", DATA_EMPTY))
    assert "尚未设置预算" in rs.render_material(f)


def test_validate_review_rejects_and_clamps():
    with pytest.raises(ValueError, match="score"):
        rs.validate_review({"verdict": "x", "items": [
            {"title": "a", "text": "b"}, {"title": "c", "text": "d"}]})
    with pytest.raises(ValueError, match="items"):
        rs.validate_review({"score": 5, "verdict": "x", "items": [{"title": "a", "text": "b"}]})
    out = rs.validate_review({"score": 250, "verdict": "很" * 80,
                              "items": [{"title": "长" * 30, "text": "容" * 200},
                                        {"title": "b", "text": " ok "}]} )
    assert out["score"] == 100 and len(out["verdict"]) == 60
    assert len(out["items"][0]["title"]) == 12 and len(out["items"][0]["text"]) == 120
    assert out["items"][1]["text"] == "ok"


# --------------------------------------------------------------------------- 服务层
def test_happy_path_ok_with_facts_passthrough():
    res, llm = gen(outputs=(OK_JSON,))
    assert res["status"] == "ok" and llm.n == 1
    assert res["score"] == 78 and len(res["items"]) == 4
    assert res["facts"]["expense"] == 700.0
    assert res["month"] == "2026-11"


def test_store_called_for_both_months_with_half_open_ranges():
    store = TwoMonthStore()
    res, _ = gen(store=store)
    assert res["status"] == "ok"
    assert store.seen == [
        (7, dt.date(2026, 11, 1), dt.date(2026, 12, 1)),
        (7, dt.date(2026, 10, 1), dt.date(2026, 11, 1)),
    ]


def test_no_data_short_circuit_without_llm():
    res, llm = gen(store=TwoMonthStore(cur=DATA_EMPTY), outputs=(OK_JSON,))
    assert res["status"] == "no_data"
    assert llm.n == 0                              # 红线: 无账不调模型
    assert res["facts"]["expense"] == 0.0


def test_forged_amount_gets_one_correction_then_ok():
    res, llm = gen(outputs=(BAD_JSON, OK_JSON))
    assert res["status"] == "ok" and llm.n == 2
    corrected = llm.msgs_log[1]
    assert any("999" in str(m.content) for m in corrected)   # 无出处数字被点名回喂
    assert any("出处" in str(m.content) for m in corrected)


def test_persistent_forgery_degrades_to_fallback():
    res, llm = gen(outputs=(BAD_JSON, BAD_JSON))
    assert res["status"] == "fallback" and llm.n == 2
    assert "score" not in res                      # 不放行任何编造结论
    assert res["facts"]["expense"] == 700.0        # 但确定性事实仍在, 前端可画数字卡


def test_unparsable_output_retried_once():
    res, llm = gen(outputs=("抱歉，我暂时无法点评。", OK_JSON))
    assert res["status"] == "ok" and llm.n == 2


def test_rag_failure_does_not_block():
    res, llm = gen(outputs=(OK_JSON,), embedder=FakeEmbedder(exc=RuntimeError("embedding 挂了")))
    assert res["status"] == "ok" and llm.n == 1    # 参考文档降级为空, 主链路照常


def test_refs_provide_extra_grounding():
    # 无预算数据时材料不含 1000元, 但 RAG 文档含 → 引用它不算编造
    async def retriever(emb, uid):
        return [{"content": "用户长期偏好: 餐饮预算 1000元", "source": "budget", "similarity": 0.2}]
    res, llm = gen(store=TwoMonthStore(cur={**DATA_CUR, "budgets": []}),
                   outputs=(OK_JSON,), retriever=retriever)
    assert res["status"] == "ok"


def test_correction_template_renders():
    s = REVIEW_CORRECTION_TEMPLATE.format(problems="结构不对", values="999", prev="{}")
    assert "999" in s and "结构不对" in s


# --------------------------------------------------------------------------- API 面
def _api_client(monkeypatch, store=None):
    from fastapi.testclient import TestClient
    app = create_app()
    app.state.user_store = FakeUserStore()
    app.state.stats_store = store if store is not None else TwoMonthStore()
    monkeypatch.setattr(rs, "_default_llm", lambda: SeqLLM([OK_JSON]))
    monkeypatch.setattr(rs, "_default_embedder", lambda: FakeEmbedder())
    monkeypatch.setattr(rs, "_default_retriever", lambda: _noop_retriever)
    return TestClient(app), app


def test_api_requires_token_and_validates_month(monkeypatch):
    client, _ = _api_client(monkeypatch)
    assert client.post("/api/v1/stats/review", json={}).status_code == 401
    out = login(client)
    for bad in ("2026/11", "2026-13", "26-11"):
        r = client.post("/api/v1/stats/review", headers=auth(out["token"]),
                        json={"month": bad})
        assert r.status_code == 422, bad


def test_api_ignores_forged_identity(monkeypatch):
    client, app = _api_client(monkeypatch)
    out = login(client, code="dev:bob")            # FakeUserStore 首登 → uid=1
    r = client.post("/api/v1/stats/review", headers=auth(out["token"]),
                    json={"month": "2026-11", "user_id": 999, "uid": 42})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok" and body["facts"]["net"] == 4300.0
    # 红线断言: store 只见 JWT 派生 uid=1; 伪造字段被 extra=ignore 丢弃
    assert {s[0] for s in app.state.stats_store.seen} == {1}


def test_api_empty_month_defaults_to_current(monkeypatch):
    client, app = _api_client(monkeypatch, store=EmptyStore())
    out = login(client)
    r = client.post("/api/v1/stats/review", headers=auth(out["token"]), json={})
    assert r.status_code == 200
    assert r.json()["status"] == "no_data"     # 当月无账 → 短路, 且 body 回显当月
    assert r.json()["month"] == ss.current_month()
