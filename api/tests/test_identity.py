"""用户体系：我们自己的 uid + 外部身份绑定 + 合并去重。

这些用例守的是三条底线：
1. 主站 id 不直接当主键——活动侧永远只认自己的 uid
2. 合并账号不能凭空多出额度（初始 3 张只发一次）
3. 身份模式可控：正式活动可以只开主站登录，关掉自由注册
"""

from __future__ import annotations

import pytest

from app.domain.clock import now
from app.security.ratelimit import limiter
from app.store import store
from tests.conftest import API, auth


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def register(client, nickname: str, device: str) -> dict:
    response = client.post(
        f"{API}/auth/register",
        json={"nickname": nickname, "deviceId": device},
        headers={"X-Device-Id": device},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def sso_login(client, ticket: str, device: str = "dev-sso") -> dict:
    response = client.post(
        f"{API}/auth/sso",
        json={"ticket": ticket},
        headers={"X-Device-Id": device},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


# —— 主站登录 ——


def test_sso_first_visit_creates_our_own_uid(client) -> None:
    session = sso_login(client, "mock:lg-9001:林小列")

    # 我们的 uid 自己生成，不等于主站 id
    assert session["userId"].startswith("u-")
    assert session["userId"] != "lg-9001"
    assert session["nickname"] == "林小列"
    assert session["balance"] == 300

    profile = client.get(f"{API}/me", headers=bearer(session["token"])).json()["data"]
    assert profile["source"] == "sso"
    assert profile["identities"] == ["linkgen"]
    assert profile["votesCast"] == 0
    assert profile["investedWorks"] == 0


def test_sso_second_visit_resolves_same_uid(client) -> None:
    first = sso_login(client, "mock:lg-9002:阿列")
    second = sso_login(client, "mock:lg-9002:阿列改了个名")

    assert first["userId"] == second["userId"]
    assert second["nickname"] == "阿列改了个名"
    # 再进一次不会重发额度
    assert second["balance"] == 300
    assert len(store.list_accounts()) <= 2  # 加种子账号


def test_sso_mock_ticket_rejected_when_disabled(client, monkeypatch) -> None:
    monkeypatch.setenv("VIBE_SSO_MOCK", "0")
    limiter.reset()
    response = client.post(f"{API}/auth/sso", json={"ticket": "mock:lg-9003:伪造"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "SSO_TICKET_INVALID"


def test_sso_requires_ticket(client) -> None:
    response = client.post(f"{API}/auth/sso", json={"ticket": ""})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "SSO_TICKET_MISSING"


# —— 合并 ——


def test_bind_merges_previous_account_without_extra_grant(client) -> None:
    local = register(client, "先注册的人", "device-A")
    old_uid = local["userId"]

    # 另一台设备上用同一个主站账号进来，先开出一个账号
    other = sso_login(client, "mock:lg-9004:同一个主站人", device="device-B")
    other_uid = other["userId"]
    assert other_uid != old_uid

    # 旧账号先花掉一张，保证持仓也要迁移
    spent = client.post(
        f"{API}/works/w-002/investments",
        json={"amount": 100, "comment": "这个工作台的编排思路我可以直接用起来"},
        headers={**bearer(other["token"]), "Idempotency-Key": "merge-old-1"},
    )
    assert spent.status_code == 200, spent.text
    assert store.holding(other_uid, "w-002") == 100

    merged = client.post(
        f"{API}/auth/bind",
        json={"ticket": "mock:lg-9004:同一个主站人"},
        headers=bearer(local["token"]),
    )
    assert merged.status_code == 200, merged.text
    data = merged.json()["data"]

    # 保留当前 uid：刚发的 token 继续有效
    assert data["userId"] == old_uid
    # 300 + 200 - 一份初始 300 = 200，额度没翻倍
    assert data["balance"] == 200

    assert store.get_account(old_uid) is not None
    assert store.get_account(other_uid) is None
    assert store.holding(old_uid, "w-002") == 100
    assert store.holding(other_uid, "w-002") == 0

    # 绑定后同一个主站票再登录，落到的就是合并后的账号
    again = sso_login(client, "mock:lg-9004:同一个主站人", device="device-C")
    assert again["userId"] == old_uid

    profile = client.get(f"{API}/me", headers=bearer(data["token"])).json()["data"]
    assert profile["identities"] == ["linkgen"]
    assert profile["investedWorks"] == 1
    assert profile["votesCast"] == 1


def test_merge_takes_union_of_risk_flags_and_max_reallocations() -> None:
    store.account("u-keep", "甲")
    store.account("u-drop", "乙")
    store.add_flags("u-keep", ["FRESH_ACCOUNT"])
    store.add_flags("u-drop", ["IP_CLUSTER", "FRESH_ACCOUNT"])
    store.set_reallocations("u-keep", 1)
    store.set_reallocations("u-drop", 3)
    store.set_holding("u-drop", "w-003", 200)

    merged = store.merge_users(keep_uid="u-keep", drop_uid="u-drop")

    assert merged.accountId == "u-keep"
    assert merged.riskFlags == ["FRESH_ACCOUNT", "IP_CLUSTER"]
    assert merged.reallocationsUsed == 3
    assert store.holding("u-keep", "w-003") == 200
    assert store.get_account("u-drop") is None


# —— 身份模式 ——


def test_identity_mode_sso_blocks_local_register(client, monkeypatch) -> None:
    monkeypatch.setenv("VIBE_IDENTITY_MODE", "sso")
    limiter.reset()
    response = client.post(f"{API}/auth/register", json={"nickname": "想自己注册"})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"


def test_identity_mode_local_blocks_sso(client, monkeypatch) -> None:
    monkeypatch.setenv("VIBE_IDENTITY_MODE", "local")
    limiter.reset()
    response = client.post(f"{API}/auth/sso", json={"ticket": "mock:lg-9005:只走本地"})
    assert response.status_code == 403


# —— 我的资料与后台 ——


def test_me_requires_login(client) -> None:
    response = client.get(f"{API}/me")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "NEED_LOGIN"


def test_me_counts_user_behaviour(client) -> None:
    session = register(client, "统计用的人", "device-stat")
    token = session["token"]

    client.post(
        f"{API}/works/w-001/investments",
        json={"amount": 100, "comment": "猫猫副驾这个交互很聪明我想试试看"},
        headers={**bearer(token), "Idempotency-Key": "stat-1"},
    )
    client.post(
        f"{API}/works/w-004/reviews",
        json={"comment": "只评不投，但我确实觉得这个方向可以做产品"},
        headers={**bearer(token), "Idempotency-Key": "stat-2"},
    )

    profile = client.get(f"{API}/me", headers=bearer(token)).json()["data"]
    assert profile["votesCast"] == 1
    assert profile["notesSpent"] == 100
    assert profile["reviewsWritten"] == 1
    assert profile["balance"] == 200
    assert profile["source"] == "local"
    assert profile["identities"] == []


def test_admin_can_list_users_and_events(client) -> None:
    session = register(client, "后台要看到的人", "device-admin")
    client.post(
        f"{API}/works/w-001/investments",
        json={"amount": 100, "comment": "给后台统计留一条投票事件记录用"},
        headers={**bearer(session["token"]), "Idempotency-Key": "admin-1"},
    )

    admin = auth("admin")
    users = client.get(f"{API}/admin/users", headers=admin)
    assert users.status_code == 200
    rows = users.json()["data"]["items"]
    assert any(row["accountId"] == session["userId"] for row in rows)

    events = client.get(f"{API}/admin/events", params={"uid": session["userId"]}, headers=admin)
    assert events.status_code == 200
    types = [row["type"] for row in events.json()["data"]["items"]]
    assert "user.register" in types
    assert "vote.invest" in types


def test_user_events_require_admin(client) -> None:
    session = register(client, "普通用户别进后台", "device-plain")
    response = client.get(f"{API}/admin/users", headers=bearer(session["token"]))
    assert response.status_code == 403


def test_touch_user_updates_last_seen(client) -> None:
    session = register(client, "活跃用户", "device-touch")
    uid = session["userId"]
    assert store.get_account(uid).lastSeenAt is not None

    # 走一次 /me 会刷新 lastSeenAt，且不会改动其他字段
    client.get(f"{API}/me", headers=bearer(session["token"]))
    after = store.get_account(uid)
    assert after is not None and after.lastSeenAt is not None
    assert after.balance == 300


def test_register_rejects_too_short_nickname(client) -> None:
    """填了但只有 1 个字：拒绝。空/纯空格不走这里，按「没填」随机生成（见 test_nickname）。"""
    limiter.reset()
    response = client.post(f"{API}/auth/register", json={"nickname": "a"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_ARGUMENT"


def test_event_clock_is_fixed_in_tests() -> None:
    """顺带守一下时钟夹具：事件时间都来自同一个受控时钟。"""
    assert now().year == 2026


# —— 一键进活动（没接主站时也要能自闭环） ——


def test_session_without_ticket_opens_local_account(client) -> None:
    first = client.post(f"{API}/auth/session", json={}, headers={"X-Device-Id": "session-dev"})
    assert first.status_code == 200, first.text
    data = first.json()["data"]
    assert data["token"].startswith("v1.")
    assert data["balance"] == 300

    # 同一台设备再进一次：复用同一个账号，不新增
    again = client.post(f"{API}/auth/session", json={}, headers={"X-Device-Id": "session-dev"})
    assert again.json()["data"]["userId"] == data["userId"]
    assert len(store.list_accounts()) == 1


def test_session_requires_login_when_mode_is_sso(client, monkeypatch) -> None:
    monkeypatch.setenv("VIBE_IDENTITY_MODE", "sso")
    limiter.reset()
    response = client.post(f"{API}/auth/session", json={}, headers={"X-Device-Id": "session-sso"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "NEED_LOGIN"
    assert len(store.list_accounts()) == 0
