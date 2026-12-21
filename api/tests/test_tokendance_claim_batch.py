"""后台批量代兑 ¥58：用用户自己的 Key 代兑、跳过已领、幂等。

守住的是「赔钱」边界：批量接口只能对每个账号走一遍 claim() 的核心流程，
已领过的不重复兑，失败不中断后续，重复调用不再发钱。
"""

from __future__ import annotations

import pytest

from app.domain import tokendance as td
from app.store import store
from tests.conftest import API, auth
from tests.test_tokendance_bind import _bind, _submit


def submit_with_url(client, account: str, url: str):
    """同 _submit，但用自定义 appUrl/demoUrl，避开「一址一作」登记冲突。"""
    return client.post(
        f"{API}/works",
        headers=auth(account),
        json={
            "title": "能跑的小工具",
            "description": "一个真的能调模型的 AI 小工具。",
            "category": "工具",
            "demoUrl": url,
            "tokenPay": True,
            "tokendanceTrack": True,
            "appUrl": url,
            "modelSlug": "glm-4.5-air",
        },
    )


@pytest.fixture()
def patched(monkeypatch):
    # 每个账号的 verifier 不同（_make_state 随机生成），据此发不同的 Key/user_id，
    # 避开观猹 user_id 唯一索引把「两个测试账号绑同一把 Key」判成重复绑定。
    def fake_exchange(code, verifier):
        return f"td-key-{verifier[:12]}"

    monkeypatch.setattr(td, "exchange_key", fake_exchange)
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
                "user_id": f"td-user-{key[-12:]}",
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


def test_admin_claim_batch(client, patched) -> None:
    balance = {"value": 110_542_969}

    def fake_balance(_key: str) -> dict[str, int]:
        return {
            "credits": 111_000_000,
            "creditsUsed": 457_031,
            "balance": balance["value"],
        }

    def fake_redeem(_key: str, _code: str) -> int:
        balance["value"] += 58_000_000
        return 58_000_000

    patched.setattr(td, "balance", fake_balance)
    patched.setattr(td, "redeem", fake_redeem)

    # 先绑定、此时码池为空，绑定时的自动领取跳过，不消耗兑换码
    assert _submit(client, "u-claimed").status_code == 200
    assert _bind(client, "u-claimed").status_code == 200
    assert submit_with_url(client, "u-new", "https://new.example.com/app").status_code == 200
    assert _bind(client, "u-new").status_code == 200

    new_before = store.tokendance_key("u-new").balance

    # u-claimed 自己已经领过一次（走用户侧 claim，留 redeemed 记录）
    store.import_redemption_codes([("BATCH-CLAIMED", 58, "b1")])
    user_claim = client.post(f"{API}/tokendance/claim", headers=auth("u-claimed"))
    assert user_claim.status_code == 200, user_claim.text
    claimed_before_batch = store.tokendance_key("u-claimed").balance

    # 给批量留一枚码
    store.import_redemption_codes([("BATCH-NEW", 58, "b1")])

    resp = client.post(f"{API}/admin/tokendance/claim/batch", headers=auth("admin"), json={})
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["claimed"] == 1
    assert data["skipped"] == 1
    assert data["failed"] == 0
    assert data["noCode"] == 0

    # 已领用户余额不变；新领用户余额增加
    assert store.tokendance_key("u-claimed").balance == claimed_before_batch
    assert store.tokendance_key("u-new").balance > new_before

    # 再调一次：幂等，没人再领
    again = client.post(f"{API}/admin/tokendance/claim/batch", headers=auth("admin"), json={})
    assert again.status_code == 200, again.text
    data2 = again.json()["data"]
    assert data2["claimed"] == 0
    assert data2["skipped"] == 2


def test_claim_batch_does_not_require_track_work(client, patched) -> None:
    """口径（2026-12-20 定）：有 Key 就能领，不要求先交赛道作品。

    #48 原来的实现抄了早期版本，多了一道 `_has_track_work` 闸，会把没交作品的
    用户直接跳过（钱发不出去），这里钉住。
    """
    assert _bind(client, "u-nowork").status_code == 200
    store.import_redemption_codes([("BATCH-NOWORK", 58, "b1")])

    resp = client.post(
        f"{API}/admin/tokendance/claim/batch",
        headers=auth("admin"),
        json={"accountId": "u-nowork"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["claimed"] == 1


def test_claim_batch_skips_wrong_face_value(client, patched) -> None:
    """码池里混进的 ¥1 测试码不能发给用户：批量代兑要按面额过滤。"""
    assert _bind(client, "u-face").status_code == 200
    store.import_redemption_codes([("BATCH-CHEAP", 1, "b1")])

    resp = client.post(
        f"{API}/admin/tokendance/claim/batch",
        headers=auth("admin"),
        json={"accountId": "u-face"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["noCode"] == 1
    # 码没被占用：用户之后还能正常领
    assert store.code_of_account("u-face") is None
