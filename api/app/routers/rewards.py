"""发钞、收盘公示、投资人战绩。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.config import runtime_flags
from app.deps import API_PREFIX, ERROR_RESPONSES, AccountDep, require_event
from app.domain import invite as invite_domain
from app.errors import conflict, invalid
from app.schemas import (
    AwardItem,
    Awards,
    AwardWork,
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
    summary="生成专属邀请链接（每个账号只生成一次）",
)
def create_share_intent(account: AccountDep, ctx: CtxDep) -> Envelope[ShareIntentResult]:
    """一次性邀请链接。

    老实现是「分享凭证 + 自己点核销发币」：点一下按钮就领 300 算力币，跟有没有人真的
    被邀请没关系，等于把发钞口敞开。现在改成「邀请链接 + 好友注册后双向发钞」
    （口径见 `domain/invite.py`），这里只负责第一次记下生成时间，之后永远回同一链接。
    """
    limiter.hit("share", account_id=account.accountId, ip_hash=ctx.ipHash)

    code = store.invite_code_of(account.accountId)
    if not code:
        raise invalid("账号不存在或已失效，生成不了邀请链接", "INVITE_CODE_MISSING")

    issued = store.invite_link_issued_at(account.accountId)
    already = bool(issued)
    if not issued:
        issued = store.mark_invite_link_issued(account.accountId)
    store.add_event(
        account.accountId,
        "invite.link",
        payload={"alreadyIssued": already},
        ctx=ctx,
    )
    return Envelope(
        data=ShareIntentResult(
            link=invite_domain.link_for(code),
            inviteCode=code,
            issuedAt=issued,
            alreadyIssued=already,
            notes=invite_domain.invite_notes(),
        )
    )


@router.post(
    "/share/claims",
    response_model=Envelope[ShareClaimResult],
    summary="（已下线）分享凭证核销",
)
def claim_share(
    payload: ShareClaimRequest, account: AccountDep, ctx: CtxDep
) -> Envelope[ShareClaimResult]:
    """老入口保留，只为让还开着旧页面的用户拿到一句人话，而不是 404。

    邀请奖励现在由「好友注册」触发，双方各 300 算力币、自动入账，不需要自己点核销。
    """
    store.add_event(
        account.accountId,
        "share.claim.retired",
        payload={"shareId": payload.shareId[:64]},
        ctx=ctx,
    )
    raise conflict(
        "邀请奖励改成好友注册后自动发放：好友通过你的链接注册，你们各得 "
        f"{invite_domain.invite_notes()} 张",
        "SHARE_CLAIM_RETIRED",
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
    code = store.invite_code_of(account.accountId)
    return Envelope(
        data=InvestorReport(
            investedWorks=store.distinct_holdings(account.accountId),
            inviteCode=code,
            link=invite_domain.link_for(code),
            linkIssuedAt=store.invite_link_issued_at(account.accountId),
            invitedCount=store.invited_count(account.accountId),
        )
    )
