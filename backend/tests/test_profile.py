"""「我的」页接口测试: GET /auth/me + PUT /auth/profile。

红线回归: 身份只认 JWT(body 伪造 user_id/openid 无效)、头像形态硬校验、
昵称宽松清洗(空白折叠+截断)。全离线 FakeUserStore。
"""
from __future__ import annotations

from tests.test_api_sse import auth, login, make_client

OK_AVATAR = "data:image/png;base64,iVBORw0KGgo="


def test_me_requires_auth():
    client, _ = make_client()
    assert client.get("/api/v1/auth/me").status_code == 401


def test_me_shape_and_roundtrip():
    client, app = make_client()
    tok = login(client)["token"]
    r = client.get("/api/v1/auth/me", headers=auth(tok))
    assert r.status_code == 200
    assert r.json() == {"user_id": 1, "nickname": "", "avatar": ""}

    r = client.put("/api/v1/auth/profile", headers=auth(tok),
                   json={"nickname": "  小 明  ", "avatar": OK_AVATAR})
    assert r.status_code == 200
    assert r.json()["nickname"] == "小 明"                  # 空白折叠+strip
    assert r.json()["avatar"] == OK_AVATAR
    assert client.get("/api/v1/auth/me", headers=auth(tok)).json()["nickname"] == "小 明"


def test_nickname_truncated_to_20():
    client, _ = make_client()
    tok = login(client)["token"]
    r = client.put("/api/v1/auth/profile", headers=auth(tok),
                   json={"nickname": "长" * 40, "avatar": ""})
    assert r.status_code == 200
    assert r.json()["nickname"] == "长" * 20


def test_avatar_rejects_non_image_dataurl_or_oversize():
    client, app = make_client()
    tok = login(client)["token"]
    for bad in ("http://evil.com/a.png", "data:application/x-msdownload;base64,QQ=="):
        r = client.put("/api/v1/auth/profile", headers=auth(tok),
                       json={"nickname": "x", "avatar": bad})
        assert r.status_code == 422, bad
        assert "头像" in r.json()["detail"]["errors"][0]
    r = client.put("/api/v1/auth/profile", headers=auth(tok),
                   json={"nickname": "x", "avatar": "data:image/png;base64," + "A" * 300_001})
    assert r.status_code == 422
    assert not app.state.user_store.profiles               # 全部未落库


def test_profile_forged_identity_ignored():
    client, app = make_client()
    tok = login(client)["token"]
    r = client.put("/api/v1/auth/profile", headers=auth(tok),
                   json={"nickname": "真身", "avatar": "",
                         "user_id": 999, "openid": "dev:mallory"})
    assert r.status_code == 200
    assert r.json()["user_id"] == 1                        # 只认 JWT
    assert app.state.user_store.profiles == {1: {"nickname": "真身", "avatar": ""}}
