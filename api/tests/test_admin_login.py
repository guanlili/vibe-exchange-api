"""运营后台登录：密钥换令牌。

没有密钥时后台入口必须彻底关闭——这是唯一一处「不需要身份就能换到 admin 权限」的地方，
多一个默认口令就等于活动数据全裸。
"""

from __future__ import annotations

import os

from app.security import tokens
from tests.conftest import API, auth

ADMIN = auth("admin")
SECRET = "test-admin-secret-please-change"


def test_closed_when_secret_not_configured(client, monkeypatch) -> None:
    monkeypatch.delenv("VIBE_ADMIN_SECRET", raising=False)
    response = client.post(f"{API}/admin/session", json={"secret": SECRET})
    assert response.status_code == 403, response.text


def test_rejects_wrong_secret(client, monkeypatch) -> None:
    monkeypatch.setenv("VIBE_ADMIN_SECRET", SECRET)
    response = client.post(f"{API}/admin/session", json={"secret": "nope"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "BAD_ADMIN_SECRET"


def test_issues_token_that_can_open_backend(client, monkeypatch) -> None:
    monkeypatch.setenv("VIBE_ADMIN_SECRET", SECRET)
    response = client.post(f"{API}/admin/session", json={"secret": SECRET})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["accountId"] == "admin"

    # 拿到的令牌要真能进后台，而不是发一张废纸
    header = {"Authorization": f"Bearer {data['token']}"}
    queue = client.get(f"{API}/admin/reviews", headers=header)
    assert queue.status_code == 200, queue.text

    # 普通活动令牌进不来后台
    assert client.get(f"{API}/admin/reviews", headers=auth("u-normal")).status_code == 403


def test_login_is_audited(client, monkeypatch) -> None:
    monkeypatch.setenv("VIBE_ADMIN_SECRET", SECRET)
    client.post(f"{API}/admin/session", json={"secret": SECRET})
    audit = client.get(
        f"{API}/admin/audit", headers=ADMIN, params={"action": "admin.login"}
    )
    rows = audit.json()["data"]["items"]
    assert [row["action"] for row in rows] == ["admin.login"]
    assert rows[0]["actorId"] == "anonymous"


def test_token_is_admin_flagged() -> None:
    os.environ.setdefault("VIBE_SESSION_SECRET", "x" * 32)
    token, _ = tokens.issue("admin", admin=True)
    assert tokens.verify(token)["adm"] is True


def test_admin_is_not_counted_as_participant(client, monkeypatch) -> None:
    """运营登录会留一条 admin 账号记录，但它不能污染参与人数与用户列表。"""
    from app.domain.clock import set_clock
    from app.domain.snapshot import take_snapshot
    from app.store import store

    monkeypatch.setenv("VIBE_ADMIN_SECRET", SECRET)
    token = client.post(f"{API}/admin/session", json={"secret": SECRET}).json()["data"]["token"]
    header = {"Authorization": f"Bearer {token}"}
    assert client.get(f"{API}/admin/reviews", headers=header).status_code == 200
    assert "admin" in store.account_map()

    users = client.get(f"{API}/admin/users", headers=ADMIN).json()["data"]
    assert all(row["accountId"] != "admin" for row in users["items"])

    set_clock("2026-12-22T12:05:00+08:00")
    snapshot = take_snapshot()
    assert snapshot["participants"] == 0
    assert snapshot["untouchedBalance"] == 0


def test_event_config_is_readable_and_writable(client) -> None:
    """后台「活动开关」页签要先读一次当前状态，只给 PATCH 会让页面永远加载不出来。"""
    before = client.get(f"{API}/admin/event", headers=ADMIN)
    assert before.status_code == 200, before.text
    assert before.json()["data"]["tradingEnabled"] is True

    patched = client.patch(
        f"{API}/admin/event", headers=ADMIN, json={"tradingEnabled": False}
    )
    assert patched.status_code == 200, patched.text
    after = client.get(f"{API}/admin/event", headers=ADMIN).json()["data"]
    assert after["tradingEnabled"] is False

    # 关盘之后写操作必须被拦，读没问题
    closed = client.post(
        f"{API}/works/w-001/investments",
        headers=auth("u-cfg"),
        json={"amount": 100, "comment": "关盘之后不该投得进去"},
    )
    assert closed.status_code == 409
    assert closed.json()["error"]["code"] == "EVENT_CLOSED"


def test_rotating_secret_invalidates_issued_tokens(client, monkeypatch) -> None:
    """轮换密钥等于一键踢掉所有在线运营，不用等 12 小时自然过期。"""
    monkeypatch.setenv("VIBE_ADMIN_SECRET", SECRET)
    token = client.post(f"{API}/admin/session", json={"secret": SECRET}).json()["data"]["token"]
    header = {"Authorization": f"Bearer {token}"}
    assert client.get(f"{API}/admin/reviews", headers=header).status_code == 200

    monkeypatch.setenv("VIBE_ADMIN_SECRET", "rotated-by-someone-else")
    assert client.get(f"{API}/admin/reviews", headers=header).status_code == 403


def test_admin_ttl_is_configurable(client, monkeypatch) -> None:
    monkeypatch.setenv("VIBE_ADMIN_SECRET", SECRET)
    monkeypatch.setenv("VIBE_ADMIN_TTL_HOURS", "1")
    data = client.post(f"{API}/admin/session", json={"secret": SECRET}).json()["data"]
    payload = tokens.verify(data["token"])
    assert 3500 <= payload["exp"] - payload["iat"] <= 3700
