"""本期简化：授权后自动领 ¥58、明文 Key 仅本人可读、不换 Key、按 App URL 聚合 tokens。

这些测试守住的是「赔钱/泄露」边界：
- 自动领取必须幂等，失败不能把绑定拖下水；
- 明文 Key 只从本人 status 出来，别人和 bind 响应都拿不到；
- 已绑定账号重新 authorize/bind 不覆盖原 Key；
- usage 按 App URL 归集 total_tokens，缺失才相加 input/output。
"""

from __future__ import annotations

import json

import pytest

from app.domain import tokendance as td
from app.routers.tokendance import _aggregate
from app.store import store
from tests.conftest import API, auth
from tests.test_tokendance_bind import KEY, USER, _bind, _submit


@pytest.fixture()
def patched(monkeypatch):
    monkeypatch.setattr(td, "exchange_key", lambda code, verifier: KEY)
    monkeypatch.setattr(
        td,
        "key_info",
        lambda key: {"name": "LinkGen 2026 Vibe", "expiresAt": None, "quotaLimit": None},
    )
    monkeypatch.setattr(
        td,
        "balance",
        lambda key: {"credits": 111_000_000, "creditsUsed": 457_031, "balance": 110_542_969},
    )
    monkeypatch.setattr(
        td,
        "usage",
        lambda key, **kwargs: [
            {
                "user_id": USER,
                "cost": 8,
                "total_tokens": 100,
                "model_slug": "glm-4.5-air",
                "app_url": "https://demo.example.com/app",
                "created_at": "2026-12-19T06:34:58Z",
            }
        ],
    )
    monkeypatch.setattr(td, "redeem", lambda key, code: 58_000_000)
    return monkeypatch


# —— 1) 自动领取幂等 ——


def test_bind_auto_claims_and_is_idempotent(client, patched) -> None:
    """绑定时有码池：自动兑一枚；再 bind 不重复领。"""
    store.import_redemption_codes([("AUTO-1", 58, "b1"), ("AUTO-2", 58, "b1")])
    assert _bind(client, "u-auto").status_code == 200

    # 已有 active Key：再 bind 走「不换 Key」分支，也不该触发第二次领奖
    assert _bind(client, "u-auto").status_code == 200
    stats = store.redemption_stats()
    assert stats["redeemed"] == 1
    assert stats["unused"] == 1

    status = client.get(f"{API}/tokendance/status", headers=auth("u-auto")).json()["data"]
    assert status["claim"]["reason"] == "already_redeemed"


def test_bind_auto_claim_does_not_require_a_work(client, patched) -> None:
    """口径（2026-12-20 定）：绑定即领，不要求先交观猹赛道作品。

    这条是防止「资格门槛」被悄悄加回来的哨兵——只绑 Key、一件作品都没有，
    码池里的 ¥58 也必须自动兑出去。历史教训：早先 `_auto_claim` 要求先有赛道作品，
    老测试又没导码（断言 `unused == 0` 恒成立），门槛复辟没有任何测试会红。
    """
    store.import_redemption_codes([("AUTO-NOWORK", 58, "b1")])
    assert _bind(client, "u-nowork").status_code == 200
    stats = store.redemption_stats()
    assert stats["redeemed"] == 1, stats
    status = client.get(f"{API}/tokendance/status", headers=auth("u-nowork")).json()["data"]
    assert status["claim"]["reason"] == "already_redeemed"


def test_bind_auto_claim_without_code_does_not_fail(client, patched) -> None:
    """码池空了：绑定仍成功，不抛错。"""
    assert _bind(client, "u-nocode").status_code == 200
    assert store.redemption_stats()["unused"] == 0


def test_bind_auto_claim_failure_does_not_fail_bind(client, patched) -> None:
    """兑换码无效：绑定依然成功，码被标 invalid，不抛 500。"""

    def bad(_key: str, _code: str) -> int:
        raise td.TokendanceError("bad_request", "无效兑换码", status=400)

    patched.setattr(td, "redeem", bad)
    store.import_redemption_codes([("AUTO-BAD", 58, "b1")])
    bound = _bind(client, "u-bad")
    assert bound.status_code == 200, bound.text
    assert store.redemption_stats()["invalid"] == 1


def test_manual_claim_after_auto_claim_still_reports_already(client, patched) -> None:
    """兜底手动 claim 仍保留，但已领过要明确拒绝。"""
    store.import_redemption_codes([("AUTO-M", 58, "b1")])
    assert _bind(client, "u-manual").status_code == 200

    again = client.post(f"{API}/tokendance/claim", headers=auth("u-manual"))
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "TOKENDANCE_ALREADY_CLAIMED"


# —— 2) 明文 Key 仅本人可读 ——


def test_key_plain_only_in_own_status(client, patched) -> None:
    bound = _bind(client, "u-key")
    assert KEY not in json.dumps(bound.json())  # bind 视图不带明文
    status = client.get(f"{API}/tokendance/status", headers=auth("u-key")).json()["data"]
    assert status["keyPlain"] == KEY
    assert status["key"]["bound"] is True

    # 别的账号 status 里不能看到我的 Key
    other = client.get(f"{API}/tokendance/status", headers=auth("u-other")).json()["data"]
    assert other["keyPlain"] == ""
    assert KEY not in json.dumps(other)
    # bind/claim 响应也不能带明文
    assert KEY not in json.dumps(client.post(f"{API}/tokendance/claim", headers=auth("u-key")).json())


# —— 3) 已绑定不重复授权 ——


def test_authorize_and_bind_do_not_replace_existing_key(client, patched) -> None:
    assert _bind(client, "u-stable").status_code == 200
    original = store.tokendance_key("u-stable")
    assert original is not None

    calls: list[str] = []

    def unexpected(*_args, **_kwargs):
        calls.append("exchange")
        return KEY

    patched.setattr(td, "exchange_key", unexpected)
    auth_again = client.post(
        f"{API}/tokendance/authorize", headers=auth("u-stable"), params={"mode": "headless"}
    )
    assert auth_again.status_code == 200
    data = auth_again.json()["data"]
    assert data["alreadyBound"] is True
    assert data["authUrl"] == ""
    assert data["state"] == ""
    assert data["key"]["bound"] is True

    bind_again = client.post(
        f"{API}/tokendance/bind",
        headers=auth("u-stable"),
        json={"code": "code-should-not-be-used", "state": "unused"},
    )
    assert bind_again.status_code == 200
    assert calls == []  # _bind 没被调用
    assert store.tokendance_key("u-stable").keyEnc == original.keyEnc


# —— 4) App URL tokens 聚合 ——


def test_app_url_tokens_from_total_and_input_output(client, patched) -> None:
    def usage_rows(_key: str, **_kwargs):
        return [
            {
                "user_id": USER,
                "cost": 3,
                "total_tokens": 120,
                "app_url": "https://a.example.com/app",
                "created_at": "2026-12-19T06:34:58Z",
            },
            {
                "user_id": USER,
                "cost": 2,
                "input_tokens": 30,
                "output_tokens": 20,
                "app_url": "https://a.example.com/app",
                "created_at": "2026-12-19T06:35:58Z",
            },
            {
                "user_id": USER,
                "cost": 1,
                "total_tokens": 7,
                "app_url": "https://b.example.com/app",
                "created_at": "2026-12-19T06:36:58Z",
            },
        ]

    patched.setattr(td, "usage", usage_rows)
    assert _bind(client, "u-tokens").status_code == 200
    status = client.get(f"{API}/tokendance/status", headers=auth("u-tokens")).json()["data"]
    buckets = {row["appUrl"]: row for row in status["usage"]["appUrls"]}
    assert buckets["https://a.example.com/app"]["tokens"] == 170  # 120 + (30+20)
    assert buckets["https://a.example.com/app"]["calls"] == 2
    assert buckets["https://b.example.com/app"]["tokens"] == 7
    assert "cost" in buckets["https://a.example.com/app"]


def test_admin_users_show_app_url_tokens(client, patched) -> None:
    assert _bind(client, "u-adm").status_code == 200
    page = client.get(
        f"{API}/admin/tokendance/users?only=bound", headers=auth("admin")
    ).json()["data"]
    row = next(item for item in page["items"] if item["accountId"] == "u-adm")
    assert row["appUrls"][0]["appUrl"] == "https://demo.example.com/app"
    assert row["appUrls"][0]["tokens"] == 100


def test_app_urls_only_count_registered_track_works(client, patched) -> None:
    """观猹红字：用户 Key 下非赛事项目的调用不算赛事数据。"""
    assert _submit(client, "u-track").status_code == 200
    rows = [
        {
            "user_id": USER,
            "cost": 1,
            "total_tokens": 100,
            "app_url": "https://demo.example.com/app",
            "created_at": "2026-12-19T06:34:58Z",
        },
        {
            "user_id": USER,
            "cost": 1,
            "total_tokens": 999,
            "app_url": "https://other.example.com/x",
            "created_at": "2026-12-19T06:35:58Z",
        },
    ]
    patched.setattr(td, "usage", lambda key, **kwargs: rows)
    assert _bind(client, "u-track").status_code == 200
    status = client.get(f"{API}/tokendance/status", headers=auth("u-track")).json()["data"]
    buckets = {row["appUrl"]: row for row in status["usage"]["appUrls"]}
    assert set(buckets) == {"https://demo.example.com/app", "https://other.example.com/x"}
    assert buckets["https://demo.example.com/app"]["isTrack"] is True
    assert buckets["https://other.example.com/x"]["isTrack"] is False
    assert buckets["https://demo.example.com/app"]["tokens"] == 100
