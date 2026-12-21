"""观猹充值记录：钱不经我们，但每一单都得查得到。

用户担心的原话是「别因为转发充值，没充进去再找不到了」。这里测的就是这件事：
1. 创建会话必须落本地（否则关掉页面就丢单）；
2. 状态以观猹返回为准，查一次就更新一次，`polls` 能看出这单有没有人管过；
3. 用户能看到自己的，后台能看到全部的（含昵称、导出 CSV）；
4. 用户关页面不回来时，定时对账能把 pending 推进到 paid。
"""

from __future__ import annotations

import pytest

from app.domain import tokendance as td
from app.store import store
from tests.conftest import API, auth

ADMIN = auth("admin")
KEY = "sk-pay-0123456789abcdef0123456789abcdef"
USER = "01KSV7ZM2R8SR565M5F4VYCEBM"


@pytest.fixture()
def bound(monkeypatch, client):
    monkeypatch.setattr(td, "exchange_key", lambda code, verifier: KEY)
    monkeypatch.setattr(
        td, "key_info", lambda key: {"name": "LinkGen", "expiresAt": None, "quotaLimit": None}
    )
    monkeypatch.setattr(
        td,
        "balance",
        lambda key: {"credits": 111_000_000, "creditsUsed": 0, "balance": 111_000_000},
    )
    monkeypatch.setattr(
        td,
        "usage",
        lambda key, **kwargs: [
            {"user_id": USER, "cost": 0, "model_slug": "glm-4.5-air", "created_at": "2026-12-19T06:00:00Z"}
        ],
    )
    started = client.post(
        f"{API}/tokendance/authorize", headers=auth("u-pay"), params={"mode": "headless"}
    )
    assert started.status_code == 200, started.text
    bound_ = client.post(
        f"{API}/tokendance/bind",
        headers=auth("u-pay"),
        json={"state": started.json()["data"]["state"], "code": "AUTH-CODE"},
    )
    assert bound_.status_code == 200, bound_.text
    return monkeypatch


def _session(sid: str = "SESS-1", status: str = "pending", amount: int = 10) -> dict:
    return {
        "id": sid,
        "amount": amount,
        "status": status,
        "paymentUrl": "https://pay.example.com/s/1",
        "alipayUrl": "alipays://platformapi/startapp?appId=1",
        "expiredAt": 1786500000,
        "createdAt": 1786499400,
        "paidAt": 1786499500 if status == "paid" else None,
    }


def test_pay_is_recorded_locally(client, bound) -> None:
    bound.setattr(td, "create_payment_session", lambda key, amount: _session(amount=amount))

    created = client.post(f"{API}/tokendance/pay", headers=auth("u-pay"), json={"amount": 10})
    assert created.status_code == 200, created.text

    row = store.tokendance_payment("SESS-1")
    assert row is not None
    assert row.accountId == "u-pay"
    assert row.amount == 10
    assert row.status == "pending"
    assert row.createdAt


def test_pay_status_updates_record_and_counts_polls(client, bound) -> None:
    bound.setattr(td, "create_payment_session", lambda key, amount: _session(amount=amount))
    client.post(f"{API}/tokendance/pay", headers=auth("u-pay"), json={"amount": 10})

    bound.setattr(td, "payment_status", lambda key, sid: _session(sid, "paid"))
    checked = client.get(f"{API}/tokendance/pay/SESS-1", headers=auth("u-pay"))
    assert checked.status_code == 200, checked.text

    row = store.tokendance_payment("SESS-1")
    assert row.status == "paid"
    assert row.paidAt, "到账时间必须落下来，否则后台没法按时间对账"
    assert row.polls == 1

    # 再查一次：同一单只更新，不重复建行
    client.get(f"{API}/tokendance/pay/SESS-1", headers=auth("u-pay"))
    assert store.tokendance_payment("SESS-1").polls == 2
    assert len(store.list_tokendance_payments(account_id="u-pay")) == 1


def test_my_payments_only_shows_my_own(client, bound) -> None:
    bound.setattr(td, "create_payment_session", lambda key, amount: _session(sid="SESS-A", amount=10))
    client.post(f"{API}/tokendance/pay", headers=auth("u-pay"), json={"amount": 10})

    mine = client.get(f"{API}/tokendance/payments", headers=auth("u-pay"))
    assert mine.status_code == 200, mine.text
    assert [row["sessionId"] for row in mine.json()["data"]["items"]] == ["SESS-A"]

    other = client.get(f"{API}/tokendance/payments", headers=auth("u-other"))
    assert other.status_code == 200
    assert other.json()["data"]["items"] == []
    # 别人的记录不能因为同名接口就漏出来
    assert "SESS-A" not in other.text


def test_admin_sees_all_payments_with_nickname(client, bound) -> None:
    bound.setattr(td, "create_payment_session", lambda key, amount: _session(amount=25))
    client.post(f"{API}/tokendance/pay", headers=auth("u-pay"), json={"amount": 25})

    page = client.get(f"{API}/admin/tokendance/payments", headers=ADMIN)
    assert page.status_code == 200, page.text
    data = page.json()["data"]
    assert data["total"] >= 1
    assert data["statusCounts"].get("pending", 0) >= 1
    row = data["items"][0]
    assert row["sessionId"] == "SESS-1"
    assert row["amount"] == 25
    assert row["accountId"] == "u-pay"
    # 昵称用来让人一眼认出来是谁，不能只有 ID
    assert "nickname" in row

    filtered = client.get(
        f"{API}/admin/tokendance/payments", headers=ADMIN, params={"status": "paid"}
    )
    assert filtered.status_code == 200
    assert all(item["status"] == "paid" for item in filtered.json()["data"]["items"])


def test_admin_export_payments_csv(client, bound) -> None:
    bound.setattr(td, "create_payment_session", lambda key, amount: _session(amount=10))
    client.post(f"{API}/tokendance/pay", headers=auth("u-pay"), json={"amount": 10})

    exported = client.get(f"{API}/admin/tokendance/payments.csv", headers=ADMIN)
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/csv")
    text = exported.content.decode("utf-8")
    assert text.startswith("\ufeff"), "Excel 打开中文表头需要 BOM"
    assert "会话ID" in text and "SESS-1" in text and "金额(元)" in text


def test_reconcile_script_marks_paid(client, bound) -> None:
    """用户关掉页面不再查状态时，定时对账必须能把单子推进到 paid。"""
    from datetime import timedelta

    from app.domain.clock import now, set_clock
    from scripts.refresh_tokendance import reconcile_payments

    bound.setattr(td, "create_payment_session", lambda key, amount: _session(amount=10))
    client.post(f"{API}/tokendance/pay", headers=auth("u-pay"), json={"amount": 10})

    # 刚创建的单子不立刻对账（给用户两分钟付款时间）
    bound.setattr(td, "payment_status", lambda key, sid: _session(sid, "paid"))
    assert reconcile_payments() == (0, 0)

    # 把时钟往前拨 10 分钟，模拟「创建完就再也没回来」。不能改 created_at：
    # upsert 有意不覆盖创建时间（首次落库才是真时间），这里改时钟更贴近真实场景。
    set_clock(now() + timedelta(minutes=10))

    assert reconcile_payments() == (1, 0)
    assert store.tokendance_payment("SESS-1").status == "paid"
    actions = [item.action for item in store.list_audit(limit=50)]
    assert "tokendance.pay.paid" in actions


def test_pay_status_rejects_someone_elses_session(client, bound) -> None:
    """充值会话只属于创建它的账号。

    不发这条校验时，只要知道别人的 sessionId，就能拿自己的 Key 去问上游；
    上游若也不校验归属，`_remember_payment` 会把那条记录的作者改成本人，
    充值的账就对不上了——这正是「别到时候找不到」要防的事。
    """
    bound.setattr(td, "create_payment_session", lambda key, amount: _session(sid="SESS-OWN", amount=10))
    client.post(f"{API}/tokendance/pay", headers=auth("u-pay"), json={"amount": 10})
    assert store.tokendance_payment("SESS-OWN").accountId == "u-pay"

    stolen = client.get(f"{API}/tokendance/pay/SESS-OWN", headers=auth("u-other"))
    assert stolen.status_code == 404
    # 记录归属没有被人换掉
    assert store.tokendance_payment("SESS-OWN").accountId == "u-pay"
