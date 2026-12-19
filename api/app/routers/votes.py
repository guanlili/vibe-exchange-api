"""投票（注资）、钱包、改投。"""

from __future__ import annotations

import uuid

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.config import event_config
from app.deps import (
    API_PREFIX,
    ERROR_RESPONSES,
    AccountDep,
    IdempotencyDep,
    require_event,
    scoped_idempotency_key,
)
from app.domain import autofuse
from app.domain.rules import (
    InvestContext,
    ReallocateContext,
    assert_invest,
    assert_reallocate,
    assert_refund_keeps_diversification,
)
from app.domain.clock import iso, now
from app.errors import forbidden, invalid, not_found
from app.models import AuditRecord
from app.schemas import (
    Envelope,
    InvestRequest,
    InvestResult,
    LedgerEntry,
    ReallocateRequest,
    Wallet,
    WalletLedger,
)
from app.security.context import CtxDep
from app.security.ratelimit import limiter
from app.security.risk import assess_invest
from app.store import store

router = APIRouter(
    prefix=API_PREFIX,
    tags=["投票"],
    dependencies=[Depends(require_event)],
    responses=ERROR_RESPONSES,
)


def _as_int(value: float | None, message: str) -> int:
    if value is None or isinstance(value, bool):
        raise invalid(message)
    number = float(value)
    if not number.is_integer():
        raise invalid(message)
    return int(number)


def _wallet(account_id: str, balance: int, reallocations_used: int) -> Wallet:
    return Wallet(
        balance=balance,
        investedWorks=store.distinct_holdings(account_id),
        reallocationsUsed=reallocations_used,
        reallocationLimit=event_config.reallocation_limit,
        holdings=store.holdings_of(account_id),
    )


@router.post(
    "/works/{workId}/investments",
    response_model=Envelope[InvestResult],
    summary="注资（1 张 = 100 票，须 ≥8 字评语）",
)
def invest(
    workId: str,
    payload: InvestRequest,
    account: AccountDep,
    key: IdempotencyDep,
    ctx: CtxDep,
) -> Envelope[InvestResult]:
    record = store.get_work(workId)
    if record is None:
        raise not_found("作品不存在")

    limiter.hit("invest", account_id=account.accountId, ip_hash=ctx.ipHash)
    if account.status == "frozen":
        raise forbidden("账号因异常投票被暂停投票，请联系活动运营")

    # 幂等重放优先于业务校验：网络重试不该被「已投过」挡回去。
    # key 必须按账号收敛，否则别人的同名 key 会把这一票吞掉。
    key = scoped_idempotency_key(account.accountId, key)
    cached = store.idem_get(key) if key else None
    if isinstance(cached, InvestResult):
        return Envelope(data=cached)

    amount = _as_int(payload.amount, "票数必须是正整数")
    comment = payload.comment.strip()

    assert_invest(
        InvestContext(
            account=account,
            work=record,
            amount=amount,
            comment=comment,
            distinct_holdings=store.distinct_holdings(account.accountId),
            now=now(),
            once_per_work=event_config.once_per_work,
            already_invested=store.holding(account.accountId, workId) > 0,
        )
    )

    # 先算风控信号，再落账：信号只看这笔之前的历史，不能把自己也算进去
    flags = assess_invest(
        account=account,
        work_id=workId,
        ip_hash=ctx.ipHash,
        device_id=ctx.deviceId,
        comment=comment,
        store=store,
    )
    # 扣款、写票、加持仓、记流水在同一个事务里：中途失败整笔回滚，
    # 不会再出现「余额扣了、票没落地」这种对不回来的账
    booked = store.invest_atomic(
        account_id=account.accountId,
        work_id=workId,
        amount=amount,
        comment=comment,
        idempotency_key=key,
        ip_hash=ctx.ipHash,
        device_id=ctx.device,
        flags=flags,
        memo=f"投资 {record.number} {record.title}",
    )
    if booked is None:
        raise invalid("余额不足，无法完成这次注资", "INSUFFICIENT_BALANCE")
    balance, investment = booked
    if flags:
        # 只在命中信号时落审计，避免正常投票把审计表刷满
        store.add_audit(
            AuditRecord(
                auditId=str(uuid.uuid4()),
                action="invest.flagged",
                actorId=account.accountId,
                target=workId,
                outcome="ok",
                detail=", ".join(flags),
                ipHash=ctx.ipHash,
                deviceId=ctx.deviceId,
                userAgent=ctx.userAgent,
                requestId=ctx.requestId,
                createdAt=iso(now()),
            )
        )
        store.add_flags(account.accountId, flags)
    # 投完这一票顺手判一下这件作品是否已经异常到该自动停牌
    halted = autofuse.apply(workId, store)
    if halted:
        store.add_audit(
            AuditRecord(
                auditId=str(uuid.uuid4()),
                action="work.autohalt",
                actorId="system",
                target=workId,
                outcome="ok",
                detail=halted,
                ipHash=ctx.ipHash,
                deviceId=ctx.deviceId,
                userAgent=ctx.userAgent,
                requestId=ctx.requestId,
                createdAt=iso(now()),
            )
        )
    _ = investment
    store.add_event(
        account.accountId,
        "vote.invest",
        payload={"workId": workId, "amount": amount, "flags": flags},
        ctx=ctx,
    )

    result = InvestResult(
        balance=balance,
        investedWorks=store.distinct_holdings(account.accountId),
        diversified=store.distinct_holdings(account.accountId) >= 2,
        reallocationsUsed=account.reallocationsUsed,
    )
    if key:
        store.idem_set(key, result)
    return Envelope(data=result)


@router.get("/wallet", response_model=Envelope[Wallet], summary="活动钱包")
def wallet(account: AccountDep) -> Envelope[Wallet]:
    return Envelope(data=_wallet(account.accountId, account.balance, account.reallocationsUsed))


LEDGER_LABELS = {
    "grant.initial": "登录即领",
    "grant.share": "分享奖励",
    "vote": "投资投票",
    "reallocate.out": "改投撤出",
    "reallocate.in": "改投转入",
    "reallocate.refund": "改投回余额",
    "refund.exclude": "异常票退回",
    "merge": "账号合并",
    "adjust": "人工调整",
}


@router.get("/wallet/ledger", response_model=Envelope[WalletLedger], summary="百元大钞流水")
def wallet_ledger(
    account: AccountDep,
    limit: Annotated[int, Query(ge=1, le=200, description="条数")] = 50,
) -> Envelope[WalletLedger]:
    from app.config import phase_at

    phase = phase_at(now())
    rows = store.list_ledger(account.accountId, limit=limit)
    expired = phase == "closed" and account.balance > 0
    return Envelope(
        data=WalletLedger(
            balance=account.balance,
            expired=expired,
            expiredAmount=account.balance if expired else 0,
            items=[
                LedgerEntry(
                    ledgerId=row.ledgerId,
                    kind=row.kind,
                    label=LEDGER_LABELS.get(row.kind, row.kind),
                    delta=row.delta,
                    balanceAfter=row.balanceAfter,
                    workId=row.workId,
                    memo=row.memo,
                    createdAt=row.createdAt,
                )
                for row in rows
            ],
        )
    )


@router.post(
    "/portfolio/reallocate",
    response_model=Envelope[Wallet],
    summary="改投（上限 3 次，12/28 锁仓）",
)
def reallocate(
    payload: ReallocateRequest,
    account: AccountDep,
    key: IdempotencyDep,
    ctx: CtxDep,
) -> Envelope[Wallet]:
    limiter.hit("reallocate", account_id=account.accountId, ip_hash=ctx.ipHash)
    if account.status == "frozen":
        raise forbidden("账号因异常投票被暂停投票，请联系活动运营")
    key = scoped_idempotency_key(account.accountId, key)
    cached = store.idem_get(key) if key else None
    if isinstance(cached, Wallet):
        return Envelope(data=cached)

    from_work_id = payload.fromWorkId.strip()
    to_work_id = payload.toWorkId.strip() if payload.toWorkId else None
    amount = _as_int(payload.amount, f"改投金额必须是 {event_config.note_value} 的整数倍")
    from_amount = store.holding(account.accountId, from_work_id)
    to_work = store.get_work(to_work_id) if to_work_id else None

    assert_reallocate(
        ReallocateContext(
            account=account,
            from_work_id=from_work_id,
            to_work_id=to_work_id,
            amount=amount,
            from_amount=from_amount,
            to_work=to_work,
            now=now(),
        )
    )
    # 只有「改回余额」才需要守住分批原则；改到另一件作品不动总持仓数
    if to_work_id is None:
        assert_refund_keeps_diversification(store.distinct_holdings(account.accountId))

    # 条件撤出：并发改投时只有一笔能撤走同一份持仓，避免退款退两遍
    if not store.try_take_holding(account.accountId, from_work_id, amount):
        raise invalid("改投金额超过该作品当前持仓", "REALLOCATE_OVER")
    if to_work_id:
        store.add_holding(account.accountId, to_work_id, amount)
        balance = account.balance
    else:
        balance = store.add_balance(account.accountId, amount)
    used = store.bump_reallocations(account.accountId)

    from_work = store.get_work(from_work_id)
    from_label = f"{from_work.number} {from_work.title}" if from_work else from_work_id
    if to_work_id:
        store.add_ledger(
            account.accountId,
            "reallocate.out",
            -amount,
            balance,
            work_id=from_work_id,
            memo=f"改投撤出 {from_label}",
        )
        store.add_ledger(
            account.accountId,
            "reallocate.in",
            amount,
            balance,
            work_id=to_work_id,
            memo=f"改投转入 {to_work.number} {to_work.title}",
        )
    else:
        store.add_ledger(
            account.accountId,
            "reallocate.refund",
            amount,
            balance,
            work_id=from_work_id,
            memo=f"改投回余额：撤出 {from_label}",
        )

    result = _wallet(account.accountId, balance, used)
    if key:
        store.idem_set(key, result)
    return Envelope(data=result)
