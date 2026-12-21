"""发钞、收盘公示、投资人战绩。"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends

from app.config import event_config, runtime_flags
from app.domain import params
from app.deps import API_PREFIX, ERROR_RESPONSES, AccountDep, require_event
from app.domain.clock import iso, now
from app.domain.rules import ensure_voting
from app.errors import conflict, invalid
from app.models import AuditRecord
from app.schemas import (
    AwardItem,
    AwardWork,
    Awards,
    Envelope,
    InvestorReport,
    ShareClaimRequest,
    ShareClaimResult,
    ShareIntentResult,
)
from app.security.context import CtxDep
from app.security.ratelimit import limiter
from app.services import current_settlement
from app.store import store

router = APIRouter(
    prefix=API_PREFIX,
    tags=["发钞"],
    dependencies=[Depends(require_event)],
    responses=ERROR_RESPONSES,
)


@router.post(
    "/share/intents",
    response_model=Envelope[ShareIntentResult],
    summary="生成分享凭证（24 小时内有效、一次性）",
)
def create_share_intent(account: AccountDep, ctx: CtxDep) -> Envelope[ShareIntentResult]:
    """发钞前置：先拿凭证，真实分享后再核销。

    原实现是「调一次接口就发一张」，等于把发钞口直接暴露给脚本；
    现在改成两段式，凭证绑定账号、24 小时过期、只能用一次。
    """
    ensure_voting()
    limiter.hit("share", account_id=account.accountId, ip_hash=ctx.ipHash)

    used = store.share_claims_today(account.accountId)
    if used >= params.share_daily_limit():
        raise conflict(
            f"今天邀请奖励已领满 {params.share_daily_limit()} 张", "SHARE_LIMIT"
        )

    intent = store.create_share_intent(account_id=account.accountId, ttl_seconds=24 * 3600)
    code = f"LG-{account.accountId[-6:].upper()}"
    return Envelope(
        data=ShareIntentResult(
            shareId=intent.intentId,
            expiresAt=intent.expiresAt,
            remainingToday=params.share_daily_limit() - used,
            link=f"https://linkgen.cc/vibe/?ref={code[3:]}&act={event_config.event_id}",
        )
    )


@router.post(
    "/share/claims",
    response_model=Envelope[ShareClaimResult],
    summary="核销分享凭证发钞（每日最多 +3 张）",
)
def claim_share(
    payload: ShareClaimRequest, account: AccountDep, ctx: CtxDep
) -> Envelope[ShareClaimResult]:
    ensure_voting()
    limiter.hit("share", account_id=account.accountId, ip_hash=ctx.ipHash)

    used = store.share_claims_today(account.accountId)
    if used >= params.share_daily_limit():
        raise conflict(
            f"今天邀请奖励已领满 {params.share_daily_limit()} 张", "SHARE_LIMIT"
        )

    intent = store.redeem_share_intent(payload.shareId.strip(), account.accountId)
    if intent is None:
        raise invalid("邀请凭证无效、已使用或已过期", "SHARE_INTENT_INVALID")

    balance = store.claim_share_atomic(account.accountId, limit=params.share_daily_limit())
    if balance is None:
        raise conflict(
            f"今天邀请奖励已领满 {params.share_daily_limit()} 张", "SHARE_LIMIT"
        )
    store.add_event(account.accountId, "share.claim", payload={"intentId": intent.intentId}, ctx=ctx)
    store.add_audit(
        AuditRecord(
            auditId=str(uuid.uuid4()),
            action="share.claim",
            actorId=account.accountId,
            target=intent.intentId,
            outcome="ok",
            ipHash=ctx.ipHash,
            deviceId=ctx.deviceId,
            userAgent=ctx.userAgent,
            requestId=ctx.requestId,
            createdAt=iso(now()),
        )
    )
    return Envelope(
        data=ShareClaimResult(
            granted=1,
            todayGranted=store.share_claims_today(account.accountId),
            dailyLimit=params.share_daily_limit(),
            balance=balance,
        )
    )


@router.get("/awards", response_model=Envelope[Awards], summary="收盘公示（published 才展示）")
def get_awards() -> Envelope[Awards]:
    if not runtime_flags.awards_published:
        return Envelope(data=Awards(published=False, items=[]))

    settlement = current_settlement()
    items: list[AwardItem] = []

    for row in settlement.creators:
        work = store.get_work(row.workId)
        items.append(
            AwardItem(
                prize=f"创作奖 Top{row.rank}",
                nickname=work.author if work else "",
                work=(
                    AwardWork(workId=work.workId, title=work.title, number=work.number)
                    if work
                    else None
                ),
                detail=f"占总奖金池 {row.share:.0%} · 作品编号 {work.number if work else '-'}",
            )
        )

    for row in settlement.investors:
        account = store.get_account(row.accountId)
        items.append(
            AwardItem(
                prize="慧眼投资人",
                nickname=account.nickname if account else row.accountId,
                work=None,
                detail=f"占总奖金池 {row.share:.0%} · 命中 {len(row.hits)} 件作品",
            )
        )

    return Envelope(data=Awards(published=True, items=items))


@router.get("/investor-report", response_model=Envelope[InvestorReport], summary="投资人的邀请码与战绩")
def investor_report(account: AccountDep) -> Envelope[InvestorReport]:
    code = f"LG-{account.accountId[-6:].upper()}"
    return Envelope(
        data=InvestorReport(
            investedWorks=store.distinct_holdings(account.accountId),
            inviteCode=code,
            link=f"https://linkgen.cc/vibe/?ref={code[3:]}&act={event_config.event_id}",
        )
    )
