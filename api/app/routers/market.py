"""大盘、快讯流、榜单。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.cache import cache
from app.config import phase_at, rankings_hidden_at, runtime_flags
from app.deps import API_PREFIX, ERROR_RESPONSES, require_event
from app.domain.clock import iso, now
from app.schemas import (
    Envelope,
    Feed,
    FeedItem,
    InvestorRow,
    Market,
    RankedRow,
    Rankings,
    RankingReview,
)
from app.store import categories, review_row, store

router = APIRouter(
    prefix=API_PREFIX,
    tags=["行情"],
    dependencies=[Depends(require_event)],
    responses=ERROR_RESPONSES,
)

BoardName = Annotated[str, Query(description="榜单类型：main / investors / reviews / fun")]


@router.get("/market", response_model=Envelope[Market], summary="大盘")
def get_market() -> Envelope[Market]:
    current = now()

    def build() -> Market:
        return Market(
            listed=store.count_works(status="listed"),
            headline=runtime_flags.headline,
            asOf=iso(current),
            categories=categories,
            phase=phase_at(current),
        )

    # 大屏轮询打得很密，60 秒缓存 + 写操作 bump，够用又不会打爆库
    data = cache.get_or_build("market", build)
    # asOf / phase 是「此刻」的事实，不能跟着缓存一起变旧
    return Envelope(data=data.model_copy(update={"asOf": iso(current), "phase": phase_at(current)}))


@router.get("/feed", response_model=Envelope[Feed], summary="近期注资 · 最新 50 条")
def get_feed() -> Envelope[Feed]:
    items = [
        FeedItem(
            workId=row.workId,
            title=row.title,
            number=row.number,
            nickname=row.nickname,
            avatarUrl=row.avatarUrl,
            createdAt=row.createdAt,
        )
        for row in store.recent_feed(50)
    ]
    return Envelope(data=Feed(items=items))


@router.get("/rankings", response_model=Envelope[Rankings], summary="榜单（12/28–12/30 隐藏排名）")
def get_rankings(board: BoardName = "main") -> Envelope[Rankings]:
    current = now()
    hidden = rankings_hidden_at(current)

    if hidden:
        # 锁仓期只回数量，不回顺序与票数，避免最后三天被带节奏
        return Envelope(
            data=Rankings(asOf=iso(current), hidden=True, board=board, items=[], investors=[], reviews=[])
        )

    def build() -> Rankings:
        # 两个批量聚合代替逐条查询：作品数/账号数都涨，查询数不跟着涨
        votes_map = store.votes_by_work()
        works = [
            (work, votes_map.get(work.workId, 0)) for work in store.list_works(status="listed")
        ]
        ranked = sorted(
            ((work, votes) for work, votes in works if votes > 0),
            key=lambda pair: (-pair[1], pair[0].workId),
        )[:20]
        items = [
            RankedRow(
                rank=index + 1,
                workId=work.workId,
                number=work.number,
                title=work.title,
                category=work.category,
                author=work.author,
                votes=None,  # 公开页不显示票数与金额
            )
            for index, (work, _votes) in enumerate(ranked)
        ]

        reviews = [
            RankingReview(
                workId=row.workId,
                title=row.title,
                number=row.number,
                nickname=row.nickname,
                avatarUrl=row.avatarUrl,
                comment=row.comment,
                createdAt=row.createdAt,
            )
            for row in (
                review_row(rec, store.work_map(), store.account_map())
                for rec in store.list_reviews(status="published")
                if rec.status == "published"
            )
        ][:10]

        holdings_map = store.distinct_holdings_map()
        investors = [
            InvestorRow(
                rank=0,
                nickname=account.nickname,
                avatarUrl=account.avatarUrl,
                score=holdings_map.get(account.accountId, 0),
                accountId=account.accountId,
                investedWorks=holdings_map.get(account.accountId, 0),
                balance=None,
            )
            for account in store.list_accounts()
        ]
        investors = [row for row in investors if (row.score or 0) > 0]
        # 同分按 accountId 兜底，保证每次刷新名次一致（否则并列的人每次顺序都可能变）
        investors.sort(key=lambda row: (-(row.score or 0), row.accountId or ""))
        investors = [
            row.model_copy(update={"rank": index + 1})
            for index, row in enumerate(investors[:20])
        ]

        return Rankings(
            asOf=iso(current),
            hidden=False,
            board=board,
            items=items,
            investors=investors,
            reviews=reviews,
        )

    data = cache.get_or_build(f"rankings:{board}", build)
    return Envelope(data=data.model_copy(update={"asOf": iso(current)}))
