"""注册昵称：不填就随机主题词组合，绝不把邮箱前缀公开出去。

口径（2026-12-21 用户拍板）：不填昵称 → 「前缀词 + 角色词」随机组合
（竹林观察员 / 霓虹投资人 / 云上小队长），重名再加 2 位编号；
游客「一键进入」用同一个生成器。

这里守住三件容易悄悄退化的事：
1. 不填昵称时，昵称不是邮箱前缀（否则邮箱前半个地址会印在大厅、榜单、流水上）；
2. 邮箱前缀不足 2 字（`a@x.com`）照样能注册——旧逻辑会 400 把自己拦住；
3. 撞名时会挂编号，且生成器真的在查重。
"""

from __future__ import annotations

import re

from app.domain import nicknames
from tests.conftest import API

THEME = re.compile(
    rf"^({'|'.join(nicknames.PREFIXES)})({'|'.join(nicknames.ROLES)})(\d{{2,4}})?$"
)


def _register(client, *, email: str, nickname: str = "", device: str = "dev-nick-1"):
    return client.post(
        f"{API}/auth/register",
        json={"email": email, "password": "vibe2026abc", "nickname": nickname},
        headers={"X-Device-Id": device},
    )


def test_register_without_nickname_never_leaks_email_prefix(client) -> None:
    resp = _register(client, email="zhangwei1993@example.com")
    assert resp.status_code == 200, resp.text
    nickname = resp.json()["data"]["nickname"]
    assert nickname != "zhangwei1993"
    assert "zhangwei" not in nickname
    assert THEME.match(nickname), nickname


def test_short_email_prefix_can_still_register(client) -> None:
    """`a@x.com` 这种前缀只有 1 个字符的邮箱，以前会 400「昵称至少 2 个字」。"""
    resp = _register(client, email="a@x.com", device="dev-nick-2")
    assert resp.status_code == 200, resp.text
    assert THEME.match(resp.json()["data"]["nickname"])


def test_explicit_one_char_nickname_is_still_rejected(client) -> None:
    resp = _register(client, email="b@x.com", nickname="梨", device="dev-nick-3")
    assert resp.status_code == 400, resp.text
    assert "昵称至少 2 个字" in resp.text


def test_explicit_nickname_is_kept(client) -> None:
    resp = _register(client, email="c@x.com", nickname="李梨", device="dev-nick-4")
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["nickname"] == "李梨"


def test_guest_session_uses_same_generator(client) -> None:
    resp = client.post(f"{API}/auth/session", headers={"X-Device-Id": "dev-nick-5"})
    assert resp.status_code == 200, resp.text
    nickname = resp.json()["data"]["nickname"]
    # 老实现是「投资人 + 4 位十六进制」，这里必须已经换掉
    assert not re.match(r"^投资人[0-9a-f]{4}$", nickname), nickname
    assert THEME.match(nickname), nickname


def test_two_guests_on_different_devices_get_different_names(client) -> None:
    names = set()
    for i in range(6):
        resp = client.post(f"{API}/auth/session", headers={"X-Device-Id": f"dev-nick-6-{i}"})
        assert resp.status_code == 200, resp.text
        names.add(resp.json()["data"]["nickname"])
    assert len(names) == 6


class _FixedRng:
    """永远吐同一个组合，逼生成器走「加编号」分支。"""

    def choice(self, seq):
        return seq[0]

    def randrange(self, start: int, stop: int) -> int:
        return start


def test_pick_appends_number_when_base_name_is_taken() -> None:
    base = f"{nicknames.PREFIXES[0]}{nicknames.ROLES[0]}"

    # 裸名和 2 位编号都被占了 → 必须退到 4 位编号，且仍然查重
    def taken(name: str) -> bool:
        return name.startswith(base) and len(name) <= len(base) + 2

    name = nicknames.pick(taken, rng=_FixedRng())
    assert name == f"{base}1000"


def test_pick_falls_back_to_four_digits_when_two_digit_space_is_full() -> None:
    base = f"{nicknames.PREFIXES[0]}{nicknames.ROLES[0]}"
    name = nicknames.pick(lambda n: len(n) <= len(base) + 2, rng=_FixedRng())
    assert len(name) > len(base) + 2


def test_store_reports_nickname_taken(client) -> None:
    from app.store import store

    resp = _register(client, email="d@x.com", nickname="竹林观察员", device="dev-nick-7")
    assert resp.status_code == 200, resp.text
    assert store.nickname_taken("竹林观察员") is True
    assert store.nickname_taken("  竹林观察员  ") is True
    assert store.nickname_taken("没人用过这个名字") is False
