"""预算 CRUD + 统计口径测试。

stats_service 纯函数层负责全部派生数学(离线可全量断言);
API 层负责校验/鉴权/组装 —— 两层都在这里覆盖。
"""
from __future__ import annotations

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services import stats_service as ss
from tests.test_api_sse import FakeUserStore, auth, login, parse_sse  # noqa: F401


# ============================================================ 纯函数: 日期与口径
class TestMonthMath:
    def test_parse_month(self):
        assert ss.parse_month("2026-01") == (dt.date(2026, 1, 1), dt.date(2026, 2, 1))
        assert ss.parse_month("2026-12") == (dt.date(2026, 12, 1), dt.date(2027, 1, 1))

    @pytest.mark.parametrize("bad", ["", "2026-13", "2026-0", "26-11", "2026/11", "2026-11-05"])
    def test_parse_month_rejects(self, bad):
        with pytest.raises(ValueError):
            ss.parse_month(bad)

    def test_add_months_across_year(self):
        assert ss.add_months(dt.date(2026, 11, 1), 2) == dt.date(2027, 1, 1)
        assert ss.add_months(dt.date(2026, 1, 1), -1) == dt.date(2025, 12, 1)


def _data(by_cat, budgets):
    return {"by_category": by_cat, "budgets": budgets,
            "start": "x", "end": "y"}


class TestBuildSummary:
    DATA = _data(
        by_cat=[
            {"category": "餐饮", "total": 800.0, "count": 24},
            {"category": "交通", "total": 200.0, "count": 10},
            {"category": "工资", "total": 10000.0, "count": 1},
            {"category": "理财", "total": 50.0, "count": 2},
        ],
        budgets=[
            {"id": 1, "category": "ALL", "amount": 5000.0, "period": "monthly"},
            {"id": 2, "category": "餐饮", "amount": 1000.0, "period": "monthly"},
            {"id": 3, "category": "交通", "amount": 100.0, "period": "monthly"},
            {"id": 4, "category": "购物", "amount": 300.0, "period": "weekly"},  # 不进月视图
        ],
    )

    def test_totals(self):
        out = ss.build_summary("2026-11", self.DATA)
        assert out["expense"] == 1000.0
        assert out["income"] == 10050.0
        assert out["net"] == 9050.0
        assert out["month_start"] == "2026-11-01"

    def test_by_category_pct_and_order(self):
        cats = ss.build_summary("2026-11", self.DATA)["by_category"]
        assert [c["category"] for c in cats] == ["餐饮", "交通", "工资", "理财"]  # 支出降序在前
        assert cats[0]["pct"] == 80.0 and cats[1]["pct"] == 20.0
        assert cats[2]["is_income"] and cats[2]["pct"] == pytest.approx(99.5)

    def test_budget_status(self):
        bs = ss.build_summary("2026-11", self.DATA)["budget_status"]
        by_cat = {b["category"]: b for b in bs}
        assert by_cat["ALL"]["spent"] == 1000.0 and by_cat["ALL"]["remaining"] == 4000.0
        assert by_cat["餐饮"]["remaining"] == 200.0 and not by_cat["餐饮"]["overspent"]
        assert by_cat["交通"]["remaining"] == -100.0 and by_cat["交通"]["overspent"]
        assert "购物" not in by_cat                       # weekly 不进月度视图
        assert bs[0]["category"] == "ALL"                 # ALL 排最前

    def test_empty_month(self):
        out = ss.build_summary("2026-11", _data([], []))
        assert out == {"month": "2026-11", "month_start": "2026-11-01",
                       "expense": 0.0, "income": 0.0, "net": 0.0,
                       "by_category": [], "budget_status": []}


class TestBuildTrend:
    def test_zero_fill_and_window(self):
        t = ss.build_trend("2026-07", 5,
                           expense_rows=[{"month": "2026-08", "total": 900.5},
                                         {"month": "2026-11", "total": 1200.0}],
                           income_rows=[{"month": "2026-07", "total": 8000.0}])
        assert t["labels"] == ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
        assert t["expense"] == [0.0, 900.5, 0.0, 0.0, 1200.0]
        assert t["income"] == [8000.0, 0.0, 0.0, 0.0, 0.0]
        assert t["max_month"] == "2026-11" and t["total_expense"] == 2100.5

    def test_rolls_over_year(self):
        t = ss.build_trend("2025-11", 3, expense_rows=[], income_rows=[])
        assert t["labels"] == ["2025-11", "2025-12", "2026-01"]


# ============================================================ API 组装
class FakeBudgetStore:
    def __init__(self):
        self.rows: dict[int, dict] = {}
        self.calls: list[tuple] = []
        self._id = 0

    async def list(self, user_id):
        self.calls.append(("list", user_id))
        return [r for r in self.rows.values() if r["user_id"] == user_id]

    async def upsert(self, user_id, *, category, amount, period):
        self.calls.append(("upsert", user_id, category, amount, period))
        for r in self.rows.values():
            if r["user_id"] == user_id and r["category"] == category and r["period"] == period:
                r["amount"] = amount
                return r
        self._id += 1
        row = {"id": self._id, "user_id": user_id, "category": category,
               "amount": amount, "period": period}
        self.rows[self._id] = row
        return row

    async def delete(self, user_id, budget_id):
        self.calls.append(("delete", user_id, budget_id))
        r = self.rows.get(budget_id)
        if r and r["user_id"] == user_id:
            del self.rows[budget_id]
            return True
        return False


class FakeStatsStore:
    def __init__(self, data=None, expense=None, income=None):
        self.data = data or TestBuildSummary.DATA
        self.expense = expense or []
        self.income = income or []
        self.seen: list[tuple] = []

    async def summary_data(self, user_id, start, end):
        self.seen.append(("summary", user_id, start, end))
        return self.data

    async def trend_data(self, user_id, start, *, income=False):
        self.seen.append(("trend", user_id, start, income))
        return self.income if income else self.expense


def make_client(budget_store=None, stats_store=None):
    app = create_app()
    app.state.user_store = FakeUserStore()
    app.state.budget_store = budget_store if budget_store is not None else FakeBudgetStore()
    app.state.stats_store = stats_store if stats_store is not None else FakeStatsStore()
    return TestClient(app), app


# ------------------------------------------------------------ budgets
def test_budget_crud_flow_and_validation():
    client, app = make_client()
    out = login(client)
    h = auth(out["token"])

    r = client.put("/api/v1/budgets", headers=h,
                   json={"category": "餐饮", "amount": 1000, "period": "monthly"})
    assert r.status_code == 200
    assert r.json() == {"id": 1, "category": "餐饮", "amount": 1000.0, "period": "monthly"}

    # 幂等 upsert: 同 (category, period) 改额不新增
    r = client.put("/api/v1/budgets", headers=h, json={"category": "餐饮", "amount": 1200})
    assert r.json()["amount"] == 1200.0
    assert len(app.state.budget_store.rows) == 1

    # ALL 预算合法
    assert client.put("/api/v1/budgets", headers=h,
                      json={"category": "ALL", "amount": 5000}).status_code == 200

    listed = client.get("/api/v1/budgets", headers=h).json()
    assert {(b["category"], b["amount"]) for b in listed} == \
        {("ALL", 5000.0), ("餐饮", 1200.0)}

    assert client.delete(f"/api/v1/budgets/1", headers=h).status_code == 204
    assert client.delete("/api/v1/budgets/1", headers=h).status_code == 404
    assert client.delete("/api/v1/budgets/99999", headers=h).status_code == 404


@pytest.mark.parametrize("bad_body", [
    {"category": "午饭", "amount": 100},        # 口语分类不在预算白名单
    {"category": "餐饮", "amount": 0},           # 必须 > 0
    {"category": "餐饮", "amount": -5},
    {"category": "餐饮", "amount": 2e7},         # 超上限
    {"category": "餐饮", "amount": 100, "period": "yearly"},  # period 枚举
    {"category": "", "amount": 100},
])
def test_budget_in_validation_422(bad_body):
    client, app = make_client()
    h = auth(login(client)["token"])
    assert client.put("/api/v1/budgets", headers=h, json=bad_body).status_code == 422
    assert app.state.budget_store.calls == []    # 校验失败不触 store


def test_budget_requires_auth_and_uses_jwt_user():
    client, app = make_client()
    assert client.get("/api/v1/budgets").status_code == 401
    assert client.put("/api/v1/budgets", json={"category": "餐饮", "amount": 1}).status_code == 401
    out = login(client, "dev:carol")
    client.put("/api/v1/budgets", headers=auth(out["token"]),
               json={"category": "餐饮", "amount": 10, "user_id": 999})  # 伪造忽略
    upserts = [c for c in app.state.budget_store.calls if c[0] == "upsert"]
    assert upserts and all(c[1] == out["user_id"] for c in upserts)


# ------------------------------------------------------------ stats
def test_stats_summary_endpoint():
    client, _ = make_client()
    h = auth(login(client)["token"])
    r = client.get("/api/v1/stats/summary?month=2026-11", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["expense"] == 1000.0 and body["net"] == 9050.0
    assert body["budget_status"][0]["category"] == "ALL"
    # store 收到的是 JWT 身份 + 正确的半开区间
    store = client.app.state.stats_store
    assert store.seen[0] == ("summary", 1, dt.date(2026, 11, 1), dt.date(2026, 12, 1))


def test_stats_default_month_and_bad_format():
    client, _ = make_client()
    h = auth(login(client)["token"])
    r = client.get("/api/v1/stats/summary", headers=h)
    assert r.status_code == 200
    assert r.json()["month"] == ss.current_month()
    assert client.get("/api/v1/stats/summary?month=2026-13", headers=h).status_code == 422
    assert client.get("/api/v1/stats/summary?month=abc", headers=h).status_code == 422


def test_stats_trend_endpoint():
    store = FakeStatsStore(
        expense=[{"month": "2026-10", "total": 700.0}, {"month": "2026-11", "total": 900.0}],
        income=[{"month": "2026-11", "total": 12000.0}],
    )
    client, _ = make_client(stats_store=store)
    h = auth(login(client)["token"])
    r = client.get("/api/v1/stats/trend?months=3&end_month=2026-11", headers=h)
    body = r.json()
    assert body["labels"] == ["2026-09", "2026-10", "2026-11"]
    assert body["expense"] == [0.0, 700.0, 900.0]
    assert body["income"] == [0.0, 0.0, 12000.0]
    # 窗口起点 = 末月前推 months-1
    assert store.seen[0] == ("trend", 1, dt.date(2026, 9, 1), False)
    assert store.seen[1] == ("trend", 1, dt.date(2026, 9, 1), True)
    assert client.get("/api/v1/stats/trend?months=25", headers=h).status_code == 422


def test_stats_requires_auth():
    client, _ = make_client()
    assert client.get("/api/v1/stats/summary").status_code == 401
    assert client.get("/api/v1/stats/trend").status_code == 401
