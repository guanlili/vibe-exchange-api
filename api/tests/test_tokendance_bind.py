"""观猹绑定与代兑：身份去重、Key 不外泄、码不重复发。

这里刻意不测「接口能不能通」，测的是三件会出错就赔钱的事：
1. 同一个人换设备重新授权（新 Key、同 user_id）不能变成两个账号；
2. Key 明文不能出现在任何响应里；
3. 兑换码被占位之后，失败/超时不能自动重发（宁可 pending 也不能一码两用）。
"""

from __future__ import annotations

import json

import pytest

from app.domain import tokendance as td
from app.store import store
from tests.conftest import API, auth

KEY = "sk-test-0123456789abcdef0123456789abcdef"
USER = "01KSV7ZM2R8SR565M5F4VYCEBM"


def _fake_balance(_key: str) -> dict[str, int]:
    return {"credits": 111_000_000, "creditsUsed": 457_031, "balance": 110_542_969}


def _fake_usage(_key: str, **_kwargs) -> list[dict]:
    return [
        {
            "user_id": USER,
            "cost": 8,
            "model_slug": "glm-4.5-air",
            "app_url": "https://demo.example.com/app",
            "created_at": "2026-12-19T06:34:58Z",
        }
    ]


@pytest.fixture()
def patched(monkeypatch):
    monkeypatch.setattr(td, "exchange_key", lambda code, verifier: KEY)
    monkeypatch.setattr(
        td,
        "key_info",
        lambda key: {"name": "LinkGen 2026 Vibe", "expiresAt": None, "quotaLimit": None},
    )
    monkeypatch.setattr(td, "balance", _fake_balance)
    monkeypatch.setattr(td, "usage", _fake_usage)
    return monkeypatch


def _bind(client, account: str):
    started = client.post(
        f"{API}/tokendance/authorize", headers=auth(account), params={"mode": "headless"}
    )
    assert started.status_code == 200, started.text
    state = started.json()["data"]["state"]
    return client.post(
        f"{API}/tokendance/bind",
        headers=auth(account),
        json={"code": "code-from-tokendance-1234", "state": state},
    )


def _submit(client, account: str):
    return client.post(
        f"{API}/works",
        headers=auth(account),
        json={
            "title": "能跑的小工具",
            "description": "一个真的能调模型的 AI 小工具。",
            "category": "工具",
            "demoUrl": "https://demo.example.com/app",
            "tokenPay": True,
            "tokendanceTrack": True,
            "appUrl": "https://demo.example.com/app",
            "modelSlug": "glm-4.5-air",
        },
    )


def test_authorize_returns_pkce_link_without_callback(client) -> None:
    started = client.post(
        f"{API}/tokendance/authorize", headers=auth("u-a"), params={"mode": "headless"}
    )
    assert started.status_code == 200
    data = started.json()["data"]
    assert "code_challenge=" in data["authUrl"]
    assert data["mode"] == "headless"
    assert "callback_url" not in data["authUrl"]
    # state 是密文，里面不能有 verifier 明文
    assert data["state"] != data["authUrl"]


def test_bind_hides_key_and_exposes_user_id(client, patched) -> None:
    bound = _bind(client, "u-a")
    assert bound.status_code == 200, bound.text
    payload = json.dumps(bound.json(), ensure_ascii=False)
    assert KEY not in payload
    assert bound.json()["data"]["keyMasked"].startswith("sk-tes")

    status = client.get(f"{API}/tokendance/status", headers=auth("u-a")).json()["data"]
    assert status["key"]["bound"] is True
    assert status["key"]["userId"] == USER
    assert status["key"]["balance"] == 110.54
    assert status["usage"]["calls"] == 1
    # 12-20 口径：绑了 Key 就能领，不需要作品，因此 eligible 直接为真、没有 reason
    assert status["claim"]["eligible"] is True
    assert status["claim"]["reason"] is None


def test_same_tokendance_user_cannot_bind_two_accounts(client, patched) -> None:
    assert _bind(client, "u-a").status_code == 200
    second = _bind(client, "u-b")
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "CONFLICT"
    assert store.tokendance_key("u-b") is None


def test_claim_needs_key_not_track_work(client, patched) -> None:
    """12-20 起：领 ¥58 不再要求提交作品，只要绑了 Key（观众也领）。

    反过来没 Key 也不能领 —— 钱要兑进他自己的观猹账户，这是物理前提。
    """
    patched.setattr(td, "redeem", lambda key, code: 58_000_000)
    store.import_redemption_codes([("CODE-1", 58, "b1")])
    denied = client.post(f"{API}/tokendance/claim", headers=auth("u-a"))
    assert denied.status_code == 403
    assert denied.json()["error"]["message"].count("绑定")
    assert store.redemption_stats()["unused"] == 1

    # 绑定即自动领取（2026-12-20 的设计）：绑完钱就到账，再点手动领取要明确拒绝
    _bind(client, "u-a")
    assert store.redemption_stats()["redeemed"] == 1
    allowed = client.post(f"{API}/tokendance/claim", headers=auth("u-a"))
    assert allowed.status_code == 409, allowed.text
    assert allowed.json()["error"]["code"] == "TOKENDANCE_ALREADY_CLAIMED"


def test_claim_no_code_left(client, patched) -> None:
    _bind(client, "u-a")
    _submit(client, "u-a")
    empty = client.post(f"{API}/tokendance/claim", headers=auth("u-a"))
    assert empty.status_code == 409
    assert empty.json()["error"]["code"] == "TOKENDANCE_NO_CODE"


def test_claim_redeems_once_then_blocks(client, patched) -> None:
    _bind(client, "u-a")
    _submit(client, "u-a")
    store.import_redemption_codes([("CODE-1", 58, "b1"), ("CODE-2", 58, "b1")])
    patched.setattr(td, "redeem", lambda key, code: 58_000_000)

    first = client.post(f"{API}/tokendance/claim", headers=auth("u-a"))
    assert first.status_code == 200, first.text
    assert first.json()["data"]["credits"] == 58.0
    assert store.redemption_stats()["redeemed"] == 1

    again = client.post(f"{API}/tokendance/claim", headers=auth("u-a"))
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "TOKENDANCE_ALREADY_CLAIMED"
    # 第二枚没被动过
    assert store.redemption_stats()["unused"] == 1


def test_claim_bad_code_marks_invalid_and_does_not_leak_code(client, patched) -> None:
    _bind(client, "u-a")
    _submit(client, "u-a")
    store.import_redemption_codes([("CODE-BAD", 58, "b1")])

    def boom(key: str, code: str) -> int:
        raise td.TokendanceError("bad_request", "无效兑换码", status=400)

    patched.setattr(td, "redeem", boom)
    response = client.post(f"{API}/tokendance/claim", headers=auth("u-a"))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "TOKENDANCE_CODE_INVALID"
    assert "CODE-BAD" not in response.text
    assert store.redemption_stats()["invalid"] == 1


def test_claim_timeout_goes_pending_not_retried(client, patched) -> None:
    _bind(client, "u-a")
    _submit(client, "u-a")
    store.import_redemption_codes([("CODE-SLOW", 58, "b1")])

    def timeout(key: str, code: str) -> int:
        raise td.TokendanceError("unavailable", "ConnectionError")

    patched.setattr(td, "redeem", timeout)
    response = client.post(f"{API}/tokendance/claim", headers=auth("u-a"))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "TOKENDANCE_PENDING"
    assert store.redemption_stats()["pending"] == 1
    assert store.redemption_stats()["unused"] == 0


def test_unbind_clears_binding(client, patched) -> None:
    _bind(client, "u-a")
    assert client.delete(f"{API}/tokendance/key", headers=auth("u-a")).status_code == 200
    assert store.tokendance_key("u-a") is None


def test_key_401_marks_binding_invalid(client, patched) -> None:
    """用户在观猹控制台删了 Key：我们必须跟着失效，而不是继续显示"已绑定"。"""
    _bind(client, "u-a")
    admin = auth("admin")

    def boom(_key: str, **_kwargs):
        raise td.TokendanceError("unauthorized", "key 无效", status=401)

    patched.setattr(td, "usage", boom)
    refreshed = client.post(
        f"{API}/admin/tokendance/refresh", headers=admin, json={"accountId": "u-a"}
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["data"]["failed"] == 1
    assert store.tokendance_key("u-a").status == "invalid"

    page = client.get(f"{API}/tokendance/status", headers=auth("u-a")).json()["data"]
    assert page["key"]["status"] == "invalid"
    assert page["claim"]["eligible"] is False


# —— B5：自助充值（钱直接付给观猹） ——


def test_pay_creates_session_with_qr(client, patched) -> None:
    _bind(client, "u-a")
    patched.setattr(
        td,
        "create_payment_session",
        lambda key, amount: {
            "id": "SESS-1",
            "amount": amount,
            "status": "pending",
            "paymentUrl": "https://pay.example.com/s/1",
            "alipayUrl": "alipays://platformapi/startapp?appId=1",
            "expiredAt": 1786500000,
            "createdAt": 1786499400,
            "paidAt": None,
        },
    )
    created = client.post(f"{API}/tokendance/pay", headers=auth("u-a"), json={"amount": 10})
    assert created.status_code == 200, created.text
    data = created.json()["data"]
    assert data["amount"] == 10
    assert data["status"] == "pending"
    # PC 端拿 paymentUrl 渲染二维码，移动端拿 alipayUrl 唤起支付宝
    assert data["paymentUrl"].startswith("https://pay.example.com/")
    assert data["alipayUrl"].startswith("alipays://")


def test_pay_status_paid_refreshes_balance(client, patched) -> None:
    _bind(client, "u-a")
    patched.setattr(
        td,
        "payment_status",
        lambda key, sid: {"id": sid, "amount": 10, "status": "paid", "paidAt": 1786499500},
    )
    patched.setattr(
        td, "balance", lambda key: {"credits": 200_000_000, "creditsUsed": 0, "balance": 200_000_000}
    )
    checked = client.get(f"{API}/tokendance/pay/SESS-1", headers=auth("u-a"))
    assert checked.status_code == 200, checked.text
    assert checked.json()["data"]["status"] == "paid"
    # 到账后顺手刷新余额，用户不用等定时任务
    assert store.tokendance_key("u-a").balance == 200_000_000


def test_pay_requires_bound_key(client) -> None:
    denied = client.post(f"{API}/tokendance/pay", headers=auth("u-a"), json={"amount": 10})
    assert denied.status_code == 400
    assert denied.json()["error"]["code"] == "TOKENDANCE_NOT_BOUND"


def test_pay_amount_is_validated(client, patched) -> None:
    _bind(client, "u-a")
    too_much = client.post(f"{API}/tokendance/pay", headers=auth("u-a"), json={"amount": 99999})
    assert too_much.status_code == 400
    zero = client.post(f"{API}/tokendance/pay", headers=auth("u-a"), json={"amount": 0})
    assert zero.status_code == 400


# —— B6：官方 Recovery-Action 透给前端 ——


def test_remote_recovery_action_reaches_client(client, patched) -> None:
    _bind(client, "u-a")

    def boom(key: str, amount: int):
        raise td.TokendanceError(
            "forbidden", "应用已被停用", status=403, recovery="contact_support"
        )

    patched.setattr(td, "create_payment_session", boom)
    denied = client.post(f"{API}/tokendance/pay", headers=auth("u-a"), json={"amount": 10})
    assert denied.status_code == 409
    assert denied.json()["error"]["recovery"] == "contact_support"


def test_claim_skips_wrong_face_value(client, patched) -> None:
    """码池里混进 ¥1 的测试码，不能当成 ¥58 发出去。

    本活动只发 ¥58；面额不符的码留在池里等人处理，不动它。
    """
    _bind(client, "u-a")
    patched.setattr(td, "redeem", lambda key, code: 1_000_000)
    store.import_redemption_codes([("CODE-CHEAP", 1, "test")])

    blocked = client.post(f"{API}/tokendance/claim", headers=auth("u-a"))
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "TOKENDANCE_NO_CODE"
    assert "58" in blocked.json()["error"]["message"]
    # ¥1 那枚没被占走，还是闲置
    assert store.redemption_stats()["unused"] == 1
    assert store.code_of_account("u-a") is None


def test_claim_picks_the_58_code_from_mixed_pool(client, patched) -> None:
    _bind(client, "u-a")
    seen: list[str] = []

    def redeem(_key: str, code: str) -> int:
        seen.append(code)
        return 58_000_000

    patched.setattr(td, "redeem", redeem)
    store.import_redemption_codes([("CODE-CHEAP", 1, "test"), ("CODE-58", 58, "b1")])

    ok = client.post(f"{API}/tokendance/claim", headers=auth("u-a"))
    assert ok.status_code == 200, ok.text
    assert seen == ["CODE-58"]
    assert ok.json()["data"]["credits"] == 58.0


def test_claim_backfills_user_id_and_blocks_second_identity(client, patched) -> None:
    """绑定时探测不到 user_id 不等于可以钻空子：领钱前再探一次。

    B 先占住观猹账号 USER；A 绑定时 usage 空、user_id 缺失；
    A 领钱时探测到同一个 USER → 必须拒，且不能把码占走。
    """
    patched.setattr(td, "usage", _fake_usage)
    assert _bind(client, "u-b").status_code == 200
    assert store.tokendance_key("u-b").userId == USER

    patched.setattr(td, "usage", lambda key, **kwargs: [])
    assert _bind(client, "u-a").status_code == 200
    assert store.tokendance_key("u-a").userId is None

    store.import_redemption_codes([("CODE-1", 58, "b1")])
    patched.setattr(td, "redeem", lambda key, code: 58_000_000)
    patched.setattr(td, "usage", _fake_usage)

    denied = client.post(f"{API}/tokendance/claim", headers=auth("u-a"))
    assert denied.status_code == 409, denied.text
    assert "别的活动账号" in denied.json()["error"]["message"]
    assert store.redemption_stats()["unused"] == 1
    assert store.code_of_account("u-a") is None
