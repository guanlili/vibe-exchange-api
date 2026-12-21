"""邀请好友：一次性邀请链接 + 好友注册后双向发钞。

口径（2026-12-21）：
- 邀请链接每个账号只生成一次，第二次调用返回同一链接、同一生成时间；
- 好友点链接进来注册（`?ref=<code>` → `inviteCode` 字段或 `X-Invite-Code` 头），
  邀请码自动带过来，双方各得 3 张；
- 一个新号只归因一次，自己邀自己不生效，邀请人每天领满后只归因不发奖；
- 老的「自己点核销领票」入口下线，直接 409。
"""

from __future__ import annotations

from tests.conftest import API, auth

WEB = "http://test.local/vibe"


def _register(client, device: str, *, email: str, invite: str = ""):
    return client.post(
        f"{API}/auth/register",
        json={
            "email": email,
            "password": "vibe2026abc",
            "nickname": email.split("@")[0],
            "inviteCode": invite,
        },
        headers={"X-Device-Id": device},
    )


def _balance(client, account: str) -> int:
    return int(client.get(f"{API}/wallet", headers=auth(account)).json()["data"]["balance"])


def _code_of(client, account: str) -> str:
    report = client.get(f"{API}/investor-report", headers=auth(account)).json()["data"]
    return report["inviteCode"]


def test_invite_link_is_issued_once(client, monkeypatch) -> None:
    """生成一次之后按钮置灰：第二次调用回同一个链接与同一个生成时间。"""
    monkeypatch.setenv("VIBE_WEB_BASE", WEB)
    first = client.post(f"{API}/share/intents", headers=auth("u-inv-1"))
    assert first.status_code == 200, first.text
    data = first.json()["data"]
    assert data["alreadyIssued"] is False
    assert data["link"].startswith(f"{WEB}/?ref=")
    assert data["inviteCode"] and data["inviteCode"] in data["link"]

    again = client.post(f"{API}/share/intents", headers=auth("u-inv-1")).json()["data"]
    assert again["alreadyIssued"] is True
    assert again["issuedAt"] == data["issuedAt"]
    assert again["link"] == data["link"]


def test_investor_report_exposes_link_state(client) -> None:
    """「我的」页靠 investorReport 决定按钮置灰：未生成 → linkIssuedAt 为空。"""
    before = client.get(f"{API}/investor-report", headers=auth("u-inv-2")).json()["data"]
    assert before["linkIssuedAt"] is None
    assert before["invitedCount"] == 0
    assert before["inviteCode"]

    client.post(f"{API}/share/intents", headers=auth("u-inv-2"))
    after = client.get(f"{API}/investor-report", headers=auth("u-inv-2")).json()["data"]
    assert after["linkIssuedAt"]


def test_register_with_invite_code_grants_both_sides(client, monkeypatch) -> None:
    monkeypatch.setenv("VIBE_WEB_BASE", WEB)
    inviter = "u-inv-host"
    assert _balance(client, inviter) == 300
    code = _code_of(client, inviter)

    # 好友可能是把整段链接粘进来，也可能只贴了码：两种都要认
    joined = _register(client, "device-invitee-1", email="invitee1@example.com", invite=code)
    assert joined.status_code == 200, joined.text
    assert joined.json()["data"]["inviteGranted"] == 3
    assert joined.json()["data"]["balance"] == 600  # 初始 3 张 + 受邀 3 张
    assert _balance(client, inviter) == 600

    from app.store import store

    invitee_id = joined.json()["data"]["userId"]
    kinds = [row.kind for row in store.list_ledger(invitee_id)]
    assert "grant.invite.invitee" in kinds
    assert "grant.invite.inviter" in [row.kind for row in store.list_ledger(inviter)]
    report = client.get(f"{API}/investor-report", headers=auth(inviter)).json()["data"]
    assert report["invitedCount"] == 1

    # 第二次带同一个码（另一个新号）仍然生效，但邀请人不会因为「同一个人」多拿
    other = _register(
        client, "device-invitee-2", email="invitee2@example.com", invite=f"{WEB}/?ref={code}&act=vibe-2026"
    )
    assert other.status_code == 200, other.text
    assert other.json()["data"]["balance"] == 600


def test_guest_session_claims_invite_via_header(client) -> None:
    """点链接进来直接「一键进入」也要归因，否则不注册的用户等于白拉。"""
    code = _code_of(client, "u-inv-host2")
    joined = client.post(
        f"{API}/auth/session",
        headers={"X-Device-Id": "device-guest-invited", "X-Invite-Code": code},
        json={},
    )
    assert joined.status_code == 200, joined.text
    assert joined.json()["data"]["inviteGranted"] == 3
    assert joined.json()["data"]["balance"] == 600
    assert _balance(client, "u-inv-host2") == 600


def test_incognito_code_does_not_block_register(client) -> None:
    nobody = _register(client, "device-nocode", email="nocode@example.com", invite="ZZZZZZZZ")
    assert nobody.status_code == 200, nobody.text
    assert nobody.json()["data"]["inviteGranted"] == 0
    assert nobody.json()["data"]["balance"] == 300


def test_self_and_duplicate_attribution_rejected(client) -> None:
    from app.store import store

    inviter = "u-inv-self"
    assert _balance(client, inviter) == 300
    code = _code_of(client, inviter)
    uid = client.get(f"{API}/me", headers=auth(inviter)).json()["data"]["accountId"]

    # 自己邀自己：不给张数，也不写归因
    own = store.grant_invite_reward(inviter_id=uid, invitee_id=uid, notes=3, day_limit=20)
    assert own.attributed is False
    assert _balance(client, inviter) == 300

    # 同一个新号只归因一次：第二次调用直接拒绝，余额不动
    invitee = _register(client, "device-dup", email="dup@example.com", invite=code)
    invitee_id = invitee.json()["data"]["userId"]
    balance = _balance(client, inviter)
    again = store.grant_invite_reward(
        inviter_id=uid, invitee_id=invitee_id, notes=3, day_limit=20
    )
    assert again.attributed is False
    assert _balance(client, inviter) == balance


def test_inviter_daily_cap_still_attributes(client, monkeypatch) -> None:
    """邀请人当天领满后：新号照旧归因、照旧拿 3 张，只是邀请人不再加票。"""
    monkeypatch.setenv("VIBE_INVITE_DAILY_LIMIT", "1")
    inviter = "u-inv-cap"
    code = _code_of(client, inviter)

    first = _register(client, "device-cap-1", email="cap1@example.com", invite=code)
    assert first.json()["data"]["balance"] == 600
    assert _balance(client, inviter) == 600

    second = _register(client, "device-cap-2", email="cap2@example.com", invite=code)
    assert second.status_code == 200, second.text
    assert second.json()["data"]["balance"] == 600
    assert _balance(client, inviter) == 600  # 到上限，邀请人不再加
    assert client.get(f"{API}/investor-report", headers=auth(inviter)).json()["data"][
        "invitedCount"
    ] == 2


def test_frozen_inviter_gets_nothing(client) -> None:
    from app.store import store

    inviter = "u-inv-frozen"
    code = _code_of(client, inviter)
    uid = client.get(f"{API}/me", headers=auth(inviter)).json()["data"]["accountId"]
    store.set_user_status(uid, "frozen")

    joined = _register(client, "device-frozen", email="frozen@example.com", invite=code)
    assert joined.status_code == 200, joined.text
    assert joined.json()["data"]["inviteGranted"] == 0
    assert joined.json()["data"]["balance"] == 300


def test_share_claims_entry_is_retired(client) -> None:
    """老的「我已分享，领票」入口下线：只回一句人话，不动余额。"""
    before = _balance(client, "u-inv-retired")
    response = client.post(
        f"{API}/share/claims", headers=auth("u-inv-retired"), json={"shareId": "whatever"}
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "SHARE_CLAIM_RETIRED"
    assert _balance(client, "u-inv-retired") == before
