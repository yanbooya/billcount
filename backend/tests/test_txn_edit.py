"""流水修改/过滤端点测试: PUT /transactions/{id} + GET 列表 category/month 过滤。

全离线(FakeTxnStore)。红线回归: 修改与 confirm 同规格过规则层、
越权 404、身份只认 JWT、body 伪造无效、空 occurred_at 拒绝。
"""
from __future__ import annotations

import datetime as dt

from tests.test_api_sse import auth, login, make_client


def _past(days: int = 2) -> str:
    return (dt.datetime.now() - dt.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


GOOD = {"amount": 88.5, "category": "餐饮", "description": "火锅",
        "account": "支付宝", "occurred_at": _past()}


# --------------------------------------------------------------------------- API
def test_put_requires_auth():
    client, _ = make_client()
    r = client.put("/api/v1/transactions/501", json=GOOD)
    assert r.status_code == 401


def test_put_happy_path():
    client, app = make_client()
    tok = login(client)["token"]
    app.state.txn_store.owned[501] = 1                  # 我的记录
    r = client.put("/api/v1/transactions/501", headers=auth(tok), json=GOOD)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == 501 and body["amount"] == 88.5 and body["category"] == "餐饮"
    uid, txn_id, proposal = app.state.txn_store.updated[0]
    assert (uid, txn_id) == (1, 501)
    assert proposal["amount"] == 88.5 and proposal["account"] == "支付宝"


def test_put_rejects_empty_occurred_at_without_touching_store():
    """空时间不得兜底成"现在" —— 修改历史账不能被悄悄挪到今天。"""
    client, app = make_client()
    tok = login(client)["token"]
    app.state.txn_store.owned[501] = 1
    r = client.put("/api/v1/transactions/501", headers=auth(tok),
                   json={**GOOD, "occurred_at": ""})
    assert r.status_code == 422
    assert "发生时间" in r.json()["detail"]["errors"][0]
    assert not getattr(app.state.txn_store, "updated", [])


def test_put_rules_layer_same_strictness_as_confirm():
    client, app = make_client()
    tok = login(client)["token"]
    app.state.txn_store.owned[501] = 1
    for bad in ({"amount": 0}, {"category": "彩票"}, {"amount": "abc"},
                {"occurred_at": "2026-13-45 99:99"}):
        r = client.put("/api/v1/transactions/501", headers=auth(tok),
                       json={**GOOD, **bad})
        assert r.status_code == 422, bad
        assert "errors" in r.json()["detail"]
    assert not getattr(app.state.txn_store, "updated", [])


def test_put_scoping_and_forged_identity():
    client, app = make_client()
    tok = login(client)["token"]
    app.state.txn_store.owned[501] = 1
    app.state.txn_store.owned[502] = 42                 # bob 的
    assert client.put("/api/v1/transactions/502", headers=auth(tok),
                      json=GOOD).status_code == 404
    assert client.put("/api/v1/transactions/999", headers=auth(tok),
                      json=GOOD).status_code == 404     # 不存在

    # body 伪造身份字段: extra=ignore + uid 取 JWT
    r = client.put("/api/v1/transactions/501", headers=auth(tok),
                   json={**GOOD, "user_id": 999, "openid": "dev:mallory"})
    assert r.status_code == 200
    assert app.state.txn_store.updated[-1][0] == 1


def test_list_category_and_month_filters_reach_store():
    client, app = make_client()
    tok = login(client)["token"]
    r = client.get("/api/v1/transactions?category=餐饮&month=2026-11",
                   headers=auth(tok))
    assert r.status_code == 200
    args = app.state.txn_store.list_args
    assert args["category"] == "餐饮"
    assert args["start"] == dt.date(2026, 11, 1)        # 半开区间 [月初, 下月初)
    assert args["end"] == dt.date(2026, 12, 1)

    client.get("/api/v1/transactions", headers=auth(tok))
    args = app.state.txn_store.list_args
    assert args == {"category": None, "start": None, "end": None}

    assert client.get("/api/v1/transactions?month=2026-13",
                      headers=auth(tok)).status_code == 422
    assert client.get("/api/v1/transactions?month=202611",
                      headers=auth(tok)).status_code == 422
