"""邀请奖励的时间窗：只在投票期发钞，开盘前与锁仓后只归因。

理由与老的分享发钞一致：开盘前注册本来就能拿初始 3 张，邀请奖励再放开，
等于让早到的人凭空叠加领先优势；锁仓之后更不能加票。
"""

from __future__ import annotations

import pytest

from app.domain.clock import set_clock

from .conftest import API, auth

BEFORE_OPEN = "2026-12-18T10:00:00+08:00"
LOCKED = "2026-12-29T10:00:00+08:00"


def _register(client, device: str, email: str, invite: str):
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


@pytest.mark.parametrize("moment", [BEFORE_OPEN, LOCKED])
def test_invite_reward_only_in_voting(client, moment: str) -> None:
    inviter = "u-iw-host"
    code = client.get(f"{API}/investor-report", headers=auth(inviter)).json()["data"]["inviteCode"]

    set_clock(moment)
    joined = _register(client, f"device-iw-{moment[:7]}", "iw@example.com", code)
    assert joined.status_code == 200, joined.text
    # 归因记下了，但非投票期不发钞
    assert joined.json()["data"]["inviteGranted"] == 0
    assert joined.json()["data"]["balance"] == 300
    assert _balance(client, inviter) == 300
    report = client.get(f"{API}/investor-report", headers=auth(inviter)).json()["data"]
    assert report["invitedCount"] == 1


def test_invite_link_can_be_generated_outside_voting(client) -> None:
    """生成链接不是发钞动作：开盘前也能拿到链接，发奖仍然卡在投票期。"""
    set_clock(BEFORE_OPEN)
    response = client.post(f"{API}/share/intents", headers=auth("u-iw-link"))
    assert response.status_code == 200, response.text
    assert response.json()["data"]["link"]
