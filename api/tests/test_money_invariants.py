"""金额守恒与结算分账的口径校验。

这一组不测「接口能不能调通」，只测**账对不对**：
1. 每个账号的余额必须等于它全部流水的累加（有一笔没记流水，对账时就查不出来）
2. 剔除一张已经改投过的票，不能把钱退两遍（余额 + 持仓必须守恒）
3. 结算按持仓分，持仓变了分成跟着变（改投后的口径）
4. 金额按分分配时各行之和必须等于「比例合计 × 总池」，不能出现分位尾差
5. 并列时顺序稳定，同一份数据导两次结果一致
"""

from __future__ import annotations

import pytest

from app.domain.settlement import (
    AwardSplit,
    HoldingRow,
    RankedWork,
    SettlementInput,
    compute_settlement,
    split_amounts,
)
from app.store import store


def _account(uid: str, balance: int) -> None:
    record = store.account(uid, None)
    store.add_balance(uid, balance - record.balance)


def _assets(uid: str) -> int:
    return store.account(uid).balance + sum(
        row.amount for row in store.holdings_of(uid)
    )


def _ledger_total(uid: str) -> int:
    return sum(row.delta for row in store.list_ledger(uid, limit=500))


def test_balance_equals_ledger_sum() -> None:
    _account("inv-1", 300)
    assert store.invest_atomic(
        account_id="inv-1", work_id="w-1", amount=100, comment="看好这件作品"
    )
    assert store.try_take_holding("inv-1", "w-1", 100)
    store.add_holding("inv-1", "w-2", 100)
    store.add_ledger("inv-1", "reallocate.out", -100, 200, work_id="w-1", memo="改投撤出")
    store.add_ledger("inv-1", "reallocate.in", 100, 200, work_id="w-2", memo="改投转入")
    assert _assets("inv-1") == 300  # 改投是搬运，总资产不能变

    assert store.try_take_holding("inv-1", "w-2", 100)
    balance = store.add_balance("inv-1", 100)
    store.add_ledger("inv-1", "reallocate.refund", 100, balance, work_id="w-2", memo="改投回余额")

    assert store.account("inv-1").balance == _ledger_total("inv-1")
    # 余额 + 持仓 = 开局额度（没有任何一条流水漏记）
    assert _assets("inv-1") == 300


def test_excluding_reallocated_vote_refunds_only_remaining_holding() -> None:
    """票 200 投给 A，随后改投 100 到 B，再把 A 的那张票剔除。

    钱应该只退 A 上还压着的 100：另外 100 已经在 B 上，按原金额全退等于凭空造钱。
    """
    _account("inv-2", 300)
    booked = store.invest_atomic(
        account_id="inv-2", work_id="w-1", amount=200, comment="先押两百看看"
    )
    assert booked is not None
    investment_id = booked[1].investmentId

    assert store.try_take_holding("inv-2", "w-1", 100)
    store.add_holding("inv-2", "w-2", 100)
    store.add_ledger("inv-2", "reallocate.out", -100, 100, work_id="w-1", memo="改投撤出")
    store.add_ledger("inv-2", "reallocate.in", 100, 100, work_id="w-2", memo="改投转入")

    before = _assets("inv-2")
    store.exclude_investment(investment_id, "测试剔除")
    after = _assets("inv-2")

    assert before == after == 300
    assert store.holding("inv-2", "w-1") == 0
    assert store.holding("inv-2", "w-2") == 100
    refunds = [row for row in store.list_ledger("inv-2", limit=50) if row.kind == "refund.exclude"]
    assert refunds and refunds[0].delta == 100


def test_investor_split_follows_current_holdings() -> None:
    payload = SettlementInput(
        works=[RankedWork(workId="w-1", votes=400)],
        holdings=[
            HoldingRow(accountId="a", workId="w-1", amount=100),
            HoldingRow(accountId="b", workId="w-1", amount=300),
        ],
    )
    settlement = compute_settlement(
        payload, split=AwardSplit(creator=(0.7,), investor=(0.3,))
    )
    shares = {row.accountId: row.share for row in settlement.investors}
    assert shares["a"] == pytest.approx(0.075)
    assert shares["b"] == pytest.approx(0.225)
    assert settlement.investorTotal == pytest.approx(0.3)


def test_split_amounts_adds_up_to_the_pool() -> None:
    # 三行等分一万：逐行 round 会得到 9999.99，这里必须正好 10000.00
    amounts = split_amounts([1 / 3, 1 / 3, 1 / 3], 10000)
    assert sum(amounts) == pytest.approx(10000)
    assert amounts == [3333.34, 3333.33, 3333.33]

    # 七个不整齐的比例也不许丢分
    shares = [0.25, 0.15, 0.12, 0.10, 0.08, 0.037, 0.013]
    amounts = split_amounts(shares, 88888.88)
    assert sum(amounts) == pytest.approx(sum(shares) * 88888.88, abs=0.005)


def test_tied_investors_have_stable_order() -> None:
    payload = SettlementInput(
        works=[RankedWork(workId="w-1", votes=200)],
        holdings=[
            HoldingRow(accountId="b-user", workId="w-1", amount=100),
            HoldingRow(accountId="a-user", workId="w-1", amount=100),
        ],
    )
    settlement = compute_settlement(
        payload, split=AwardSplit(creator=(0.7,), investor=(0.3,))
    )
    assert [row.accountId for row in settlement.investors] == ["a-user", "b-user"]
    again = compute_settlement(
        payload, split=AwardSplit(creator=(0.7,), investor=(0.3,))
    )
    assert [row.accountId for row in again.investors] == ["a-user", "b-user"]


def test_unfilled_ranks_do_not_claim_pool() -> None:
    """只有 2 件作品上榜时，创作者池只发出前两名，剩余部分必须为 0，不能按 70% 谎报。"""
    payload = SettlementInput(
        works=[RankedWork(workId="w-1", votes=300), RankedWork(workId="w-2", votes=100)],
        holdings=[
            HoldingRow(accountId="a", workId="w-1", amount=300),
            HoldingRow(accountId="b", workId="w-2", amount=100),
        ],
    )
    settlement = compute_settlement(
        payload,
        split=AwardSplit(
            creator=(0.25, 0.15, 0.12, 0.10, 0.08),
            investor=(0.12, 0.09, 0.045, 0.03, 0.015),
        ),
    )
    assert settlement.creatorTotal == pytest.approx(0.40)
    assert settlement.investorTotal == pytest.approx(0.21)


# —— 接口级：改投 + 剔除走完整链路，账仍然守恒 ——


def test_api_reallocate_then_exclude_keeps_books_balanced(client) -> None:
    from tests.conftest import API, auth

    headers = auth("u-flow-1")
    works = client.get(f"{API}/works", params={"status": "listed", "limit": 2}).json()["data"][
        "items"
    ]
    first, second = works[0]["workId"], works[1]["workId"]

    invest = client.post(
        f"{API}/works/{first}/investments",
        headers={**headers, "Idempotency-Key": "flow-invest-1"},
        json={"amount": 200, "comment": "先押两百，看看后期表现"},
    )
    assert invest.status_code == 200, invest.text
    assert invest.json()["data"]["balance"] == 100

    moved = client.post(
        f"{API}/portfolio/reallocate",
        headers={**headers, "Idempotency-Key": "flow-realloc-1"},
        json={"fromWorkId": first, "toWorkId": second, "amount": 100},
    )
    assert moved.status_code == 200, moved.text
    wallet = client.get(f"{API}/wallet", headers=headers).json()["data"]
    assert wallet["balance"] == 100
    holdings = {row["workId"]: row["amount"] for row in wallet["holdings"]}
    assert holdings[first] == 100 and holdings[second] == 100

    risk = client.get(f"{API}/admin/risk", headers=auth("admin")).json()["data"]
    row = next(item for item in risk["items"] if item["accountId"] == "u-flow-1")
    excluded = client.post(
        f"{API}/admin/investments/{row['investmentId']}/exclude",
        headers=auth("admin"),
        json={"reason": "测试剔除"},
    )
    assert excluded.status_code == 200, excluded.text

    wallet = client.get(f"{API}/wallet", headers=headers).json()["data"]
    holdings = {row["workId"]: row["amount"] for row in wallet["holdings"]}
    total = wallet["balance"] + sum(holdings.values())
    assert total == 300, wallet  # 投出去多少都不能变多（改投过也一样）
    assert holdings.get(second) == 100
    assert holdings.get(first, 0) == 0


def test_share_claim_atomic_respects_daily_limit() -> None:
    uid = "u-share-cap"
    store.account(uid, None)
    before = store.account(uid).balance
    results = [store.claim_share_atomic(uid, limit=3) for _ in range(5)]
    granted = [r for r in results if r is not None]

    assert len(granted) == 3  # 上限就是上限，连点也刷不出来
    assert store.share_claims_today(uid) == 3
    assert store.account(uid).balance == before + 3 * 100
    assert _ledger_total(uid) == store.account(uid).balance  # 每张都有流水，金额对得上


# —— 改投原子化 / 次数上限 / 索引 / 账号只读快路径（2026-12-21 第二批） ——


def test_reallocate_atomic_rolls_back_quota_when_move_fails() -> None:
    """改投金额超过持仓时必须整体回滚：次数不能白烧一次。

    次数自增放在撤出之前（这样并发也不会突破上限），所以「撤出失败」这条路上
    如果没回滚，用户会被扣掉一次改投机会却什么也没发生。
    """
    from app.errors import ApiError

    _account("inv-atomic", 300)
    assert store.invest_atomic(
        account_id="inv-atomic", work_id="w-1", amount=100, comment="只押一百"
    )
    before_used = store.account("inv-atomic").reallocationsUsed
    before_ledger = len(store.list_ledger("inv-atomic", limit=50))

    with pytest.raises(ApiError) as caught:
        store.reallocate_atomic(
            account_id="inv-atomic",
            from_work_id="w-1",
            to_work_id="w-2",
            amount=500,
            limit=99,
            memo_from="改投撤出",
            memo_to="改投转入",
        )
    assert caught.value.code == "REALLOCATE_OVER"
    assert store.account("inv-atomic").reallocationsUsed == before_used
    assert store.holding("inv-atomic", "w-1") == 100
    assert store.holding("inv-atomic", "w-2") == 0
    assert len(store.list_ledger("inv-atomic", limit=50)) == before_ledger


def test_reallocate_atomic_enforces_limit_itself() -> None:
    """上限判断放进原子方法里，不再依赖路由拿到的账号快照。

    路由那边读到的 `reallocationsUsed` 是请求开始时拍的快照，两个并发请求
    会读到同一个值都通过预检；真正的闸门必须是条件更新。
    """
    from app.errors import ApiError

    _account("inv-limit", 300)
    assert store.invest_atomic(
        account_id="inv-limit", work_id="w-1", amount=100, comment="押一百"
    )
    balance, used = store.reallocate_atomic(
        account_id="inv-limit",
        from_work_id="w-1",
        to_work_id="w-2",
        amount=40,
        limit=1,
        memo_from="改投撤出",
        memo_to="改投转入",
    )
    assert used == 1
    with pytest.raises(ApiError) as caught:
        store.reallocate_atomic(
            account_id="inv-limit",
            from_work_id="w-1",
            to_work_id="w-3",
            amount=40,
            limit=1,
            memo_from="改投撤出",
            memo_to="改投转入",
        )
    assert caught.value.code == "REALLOCATE_EXHAUSTED"
    assert store.holding("inv-limit", "w-1") == 60
    assert store.holding("inv-limit", "w-3") == 0


def test_reallocate_atomic_refund_returns_money_and_keeps_books() -> None:
    """改回余额：钱回到余额，且余额 = 流水累加（不出现只改对象不落流水）。"""
    _account("inv-refund", 300)
    assert store.invest_atomic(
        account_id="inv-refund", work_id="w-1", amount=100, comment="押一百"
    )
    balance, used = store.reallocate_atomic(
        account_id="inv-refund",
        from_work_id="w-1",
        to_work_id=None,
        amount=100,
        limit=5,
        memo_from="改投回余额：撤出 w-1",
    )
    assert (balance, used) == (300, 1)
    assert store.holding("inv-refund", "w-1") == 0
    assert _assets("inv-refund") == 300
    assert store.account("inv-refund").balance == _ledger_total("inv-refund")
    refunds = [
        row for row in store.list_ledger("inv-refund", limit=50) if row.kind == "reallocate.refund"
    ]
    assert refunds and refunds[0].delta == 100


def test_business_indexes_exist_after_migrate() -> None:
    """读接口的过滤列必须有索引：上线初期看不出，量一上来就是全表扫。"""
    from sqlalchemy import text

    from app.db.session import read_only

    # 线上索引由 prestart 的 migrate() 建，测试夹具只 create_all，这里显式跑一次
    store.migrate()
    with read_only() as session:
        names = {
            str(row[0])
            for row in session.execute(text("SELECT name FROM sqlite_master WHERE type = 'index'"))
        }
    for wanted in (
        "ix_works_status_created",
        "ix_holdings_account",
        "ix_investments_account_status",
        "ix_investments_work_status",
        "ix_wallet_ledger_uid_created",
        "ix_tokendance_payments_account",
        "ix_user_events_uid_created",
    ):
        assert wanted in names, f"缺少索引 {wanted}"


def test_account_repeat_call_keeps_single_device_binding() -> None:
    """账号读取走只读快路径后，重复调用仍只绑一次设备、不改昵称。"""
    from sqlalchemy import text

    from app.db.session import read_only

    first = store.account("inv-dev", "阿梨", device_id="dev-1", source="local")
    second = store.account("inv-dev", "阿梨", device_id="dev-1", source="local")
    assert first.nickname == second.nickname == "阿梨"
    assert first.createdAt == second.createdAt
    with read_only() as session:
        count = session.execute(
            text("SELECT COUNT(*) FROM event_device_bindings WHERE uid = 'inv-dev'")
        ).scalar()
    assert count == 1
