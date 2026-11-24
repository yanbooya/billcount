"""API 层测试: JWT 鉴权 / user_id 注入 / SSE 事件流 / 记账确认落库。

全部走内存假 store + FakeGraph, 零网络零数据库。
"""
from __future__ import annotations

import json
import time

import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import create_app

# --------------------------------------------------------------------------- 替身
class FakeUserStore:
    def __init__(self):
        self.by_openid: dict[str, int] = {}
        self.profiles: dict[int, dict] = {}        # uid -> {nickname, avatar}

    async def get_or_create(self, openid: str) -> int:
        if openid not in self.by_openid:
            self.by_openid[openid] = len(self.by_openid) + 1
        return self.by_openid[openid]

    async def get_profile(self, user_id):
        if user_id not in self.by_openid.values():
            return None
        p = self.profiles.get(user_id, {})
        return {"id": user_id, "nickname": p.get("nickname", ""),
                "avatar": p.get("avatar", "")}

    async def set_profile(self, user_id, *, nickname, avatar):
        self.profiles[user_id] = {"nickname": nickname, "avatar": avatar}
        return {"id": user_id, "nickname": nickname, "avatar": avatar}


class FakeChatStore:
    def __init__(self):
        self.sessions: dict[int, int] = {}     # sid -> uid
        self.msgs: list[dict] = []
        self._sid = 0
        self._mid = 0

    async def ensure_session(self, user_id, session_id=None):
        if session_id is not None and self.sessions.get(session_id) == user_id:
            return session_id
        self._sid += 1
        self.sessions[self._sid] = user_id
        return self._sid

    async def load_history(self, user_id, session_id, limit=12):
        rows = [m for m in self.msgs if m["sid"] == session_id and m["uid"] == user_id]
        return [(m["role"], m["content"]) for m in rows[-limit:]]

    async def add_message(self, user_id, session_id, role, content, meta=None):
        if self.sessions.get(session_id) != user_id:
            raise LookupError("session 不存在或不属于该用户")
        self._mid += 1
        self.msgs.append({"id": self._mid, "sid": session_id, "uid": user_id,
                          "role": role, "content": content, "meta": meta or {}})
        return self._mid

    async def list_sessions(self, user_id, limit=30):
        return [{"id": s, "created_at": None, "last_message": None}
                for s, u in self.sessions.items() if u == user_id][:limit]

    async def list_messages(self, user_id, session_id, limit=100):
        if self.sessions.get(session_id) != user_id:
            return None
        return [{"id": m["id"], "role": m["role"], "content": m["content"],
                 "meta": m["meta"], "created_at": None}
                for m in self.msgs if m["sid"] == session_id][:limit]


class FakeTxnStore:
    def __init__(self):
        self.created: list[tuple[int, dict]] = []
        self.owned: dict[int, int] = {}

    async def create(self, user_id, proposal):
        self.created.append((user_id, proposal))
        tid = 100 + len(self.created)
        self.owned[tid] = user_id
        return {"id": tid, "amount": proposal["amount"], "category": proposal["category"],
                "occurred_at": proposal["occurred_at"], "description": proposal["description"],
                "account": proposal["account"]}

    async def list(self, user_id, *, limit=50, offset=0,
                   category=None, start=None, end=None):
        self.list_args = {"category": category, "start": start, "end": end}
        return []

    async def update(self, user_id, txn_id, proposal):
        self.updated = getattr(self, "updated", [])
        if self.owned.get(txn_id) != user_id:
            return None
        self.updated.append((user_id, txn_id, proposal))
        return {"id": txn_id, "amount": proposal["amount"],
                "category": proposal["category"],
                "occurred_at": proposal["occurred_at"],
                "description": proposal["description"],
                "account": proposal["account"]}

    async def delete(self, user_id, txn_id):
        if self.owned.get(txn_id) == user_id:
            del self.owned[txn_id]
            return True
        return False


class FakeGraph:
    last_state: dict = {}

    def __init__(self, updates):
        self.updates = updates

    async def astream(self, state, stream_mode=None):
        FakeGraph.last_state = state
        for u in self.updates:
            yield u


SQL_UPDATES = [
    {"intent_router": {"intent": "structured_query", "confidence": 0.9,
                       "rewritten_query": "上个月餐饮花了多少"}},
    {"sql_agent": {"sql_final": "SELECT 1 WHERE user_id = :user_id",
                   "sql_result": [{"月份": "2026-10", "合计": 520.0}],
                   "sql_truncated": False,
                   "answer": "你上个月餐饮共支出 520 元。"}},
]
RECORD_UPDATES = [
    {"intent_router": {"intent": "record_transaction", "confidence": 0.95,
                       "rewritten_query": "今天午饭花了35元"}},
    {"recorder": {"record_status": "proposal",
                  "proposal": {"amount": 35.0, "category": "餐饮",
                               "occurred_at": "2026-11-23T12:30:00",
                               "description": "午饭", "account": "微信", "notes": []},
                  "answer": "收到，请确认这笔账。确认之前不会写入。"}},
]


def make_client(updates=None):
    app = create_app()
    app.state.user_store = FakeUserStore()
    app.state.chat_store = FakeChatStore()
    app.state.txn_store = FakeTxnStore()
    app.state.graph = FakeGraph(SQL_UPDATES if updates is None else updates)
    return TestClient(app), app


def login(client, code="dev:alice"):
    r = client.post("/api/v1/auth/login", json={"code": code})
    assert r.status_code == 200, r.text
    return r.json()


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def parse_sse(text):
    events = []
    for frame in text.split("\n\n"):
        ev = data = None
        for line in frame.strip("\n").split("\n"):
            if line.startswith("event: "):
                ev = line[len("event: "):]
            elif line.startswith("data: "):
                data = json.loads(line[len("data: "):])
        if ev:
            events.append((ev, data))
    return events


def stream(client, token, message, **body_over):
    r = client.post("/api/v1/chat/stream",
                    json={"message": message, **body_over}, headers=auth(token))
    assert r.status_code == 200, r.text
    return r


# --------------------------------------------------------------------------- 鉴权
def test_login_dev_mode_issues_jwt():
    client, app = make_client()
    out = login(client)
    assert out["user_id"] >= 1 and out["token"] and out["expires_at"] > time.time()
    # 同一 code 标识 → 同一用户(openid upsert)
    assert login(client)["user_id"] == out["user_id"]
    assert login(client, "dev:bob")["user_id"] != out["user_id"]
    assert client.post("/api/v1/auth/login", json={"code": "prod-code"}).status_code == 400


def test_protected_endpoints_require_valid_bearer():
    client, _ = make_client()
    assert client.get("/api/v1/transactions").status_code == 401
    assert client.get("/api/v1/transactions",
                      headers=auth("garbage")).status_code == 401
    s = get_settings()
    expired = pyjwt.encode({"sub": "1", "exp": int(time.time()) - 10},
                           s.jwt_secret, algorithm=s.jwt_algorithm)
    assert client.get("/api/v1/transactions", headers=auth(expired)).status_code == 401
    assert client.post("/api/v1/chat/stream", json={"message": "hi"}).status_code == 401


def test_user_id_always_from_token_not_body():
    client, app = make_client()
    tok = login(client)["token"]
    uid = login(client)["user_id"]
    stream(client, tok, "上个月餐饮花了多少", user_id=999)     # body 伪造身份
    assert FakeGraph.last_state["user_id"] == uid              # 图只看到 JWT 身份
    assert FakeGraph.last_state["session_id"] in app.state.chat_store.sessions
    assert all(m["uid"] == uid for m in app.state.chat_store.msgs)


# --------------------------------------------------------------------------- SSE 流
def test_stream_event_sequence_structured_query():
    client, app = make_client()
    tok = login(client)["token"]
    resp = stream(client, tok, "上个月餐饮花了多少")
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(resp.text)
    names = [e for e, _ in events]

    assert names[0] == "meta" and names[-1] == "done"
    assert names.count("progress") == 2
    i_data, i_tok = names.index("data"), names.index("token")
    assert i_data < i_tok                                      # 先表格后打字机
    assert set(names[i_tok:names.index("done")]) == {"token"}  # 连续 token 段

    d = dict(events)
    prog = [p for e, p in events if e == "progress"]
    assert prog[0]["intent"] == "structured_query" and prog[0]["confidence"] == 0.9
    assert "SELECT" in prog[1]["sql"]
    assert d["data"]["rows"] == [{"月份": "2026-10", "合计": 520.0}]
    assert "".join(t["delta"] for e, t in events if e == "token") == "你上个月餐饮共支出 520 元。"

    store: FakeChatStore = app.state.chat_store
    asst = [m for m in store.msgs if m["role"] == "assistant"][-1]
    assert asst["meta"]["sql"].startswith("SELECT") and asst["meta"]["intent"] == "structured_query"
    assert d["done"]["message_id"] == asst["id"]


def test_stream_emits_proposal_not_db_write():
    client, app = make_client(RECORD_UPDATES)
    tok = login(client)["token"]
    events = parse_sse(stream(client, tok, "今天午饭花了35").text)
    payload = {e: p for e, p in events}
    assert payload["proposal"]["amount"] == 35.0
    assert payload["proposal"]["category"] == "餐饮"
    assert app.state.txn_store.created == []                   # ★ 流式过程绝不写库


def test_stream_foreign_session_silently_recreated():
    client, app = make_client()
    store: FakeChatStore = app.state.chat_store
    store._sid = 5                                             # 给 bob 预置会话 5
    store.sessions[5] = 42
    tok = login(client)["token"]                               # alice, uid=1
    events = parse_sse(stream(client, tok, "上个月花了多少", session_id=5).text)
    meta = dict(events)["meta"]
    assert meta["session_id"] != 5                             # 静默新建, 不泄露存在性
    assert all(m["sid"] != 5 for m in store.msgs)              # bob 会话零污染


# --------------------------------------------------------------------------- 记账确认
def test_confirm_invalid_422_and_never_stores():
    client, app = make_client()
    tok = login(client)["token"]
    r = client.post("/api/v1/transactions/confirm", headers=auth(tok), json={
        "amount": 0, "category": "餐饮", "occurred_at": "2026-11-23 12:00:00",
        "description": "x",
    })
    assert r.status_code == 422
    assert any("大于 0" in x for x in r.json()["detail"]["errors"])
    assert app.state.txn_store.created == []                   # ★ 校验失败不落库


def test_confirm_revalidates_client_values_and_forces_jwt_user():
    client, app = make_client()
    out = login(client)
    r = client.post("/api/v1/transactions/confirm", headers=auth(out["token"]), json={
        "amount": "¥1,234.5", "category": "午饭",              # 客户端可篡改/口语值
        "occurred_at": "2026-11-23 12:00:00", "description": "和同事",
        "account": "微信", "user_id": 999,                     # 伪造归属 → 应被忽略
    })
    assert r.status_code == 200, r.text
    uid, proposal = app.state.txn_store.created[0]
    assert uid == out["user_id"] != 999                        # ★ user_id 只信 JWT
    assert proposal["amount"] == 1234.5 and proposal["category"] == "餐饮"
    body = r.json()
    assert body["category"] == "餐饮" and body["id"] >= 100


def test_confirm_session_writeback_scoping():
    client, app = make_client()
    tok = login(client)["token"]
    store: FakeChatStore = app.state.chat_store
    my_sid = client.post("/api/v1/sessions", headers=auth(tok)).json()["id"]
    store._sid = 77
    store.sessions[77] = 42                                    # bob 的会话

    good = {"amount": 35, "category": "餐饮",
            "occurred_at": "2026-11-23 12:00:00", "description": "午饭"}
    r = client.post("/api/v1/transactions/confirm", headers=auth(tok),
                    json={**good, "session_id": my_sid})
    assert r.status_code == 200
    assert any("已记录" in m["content"] and m["sid"] == my_sid for m in store.msgs)

    r = client.post("/api/v1/transactions/confirm", headers=auth(tok),
                    json={**good, "session_id": 77})           # 他人会话: 记账成功, 不回写
    assert r.status_code == 200
    assert app.state.txn_store.created and all(m["sid"] != 77 for m in store.msgs)


def test_txn_list_and_delete_scoping():
    client, app = make_client()
    tok = login(client)["token"]
    app.state.txn_store.owned[501] = 1     # 我的
    app.state.txn_store.owned[502] = 42    # bob 的
    assert client.get("/api/v1/transactions", headers=auth(tok)).status_code == 200
    assert client.delete("/api/v1/transactions/502", headers=auth(tok)).status_code == 404
    assert client.delete("/api/v1/transactions/501", headers=auth(tok)).status_code == 204


def test_session_messages_privacy():
    client, app = make_client()
    tok = login(client)["token"]
    sid = client.post("/api/v1/sessions", headers=auth(tok)).json()["id"]
    stream(client, tok, "上个月餐饮花了多少", session_id=sid)
    msgs = client.get(f"/api/v1/sessions/{sid}/messages", headers=auth(tok)).json()
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    store: FakeChatStore = app.state.chat_store
    store._sid = 88
    store.sessions[88] = 42
    r = client.get("/api/v1/sessions/88/messages", headers=auth(tok))
    assert r.status_code == 404                                # 无权读他人会话
