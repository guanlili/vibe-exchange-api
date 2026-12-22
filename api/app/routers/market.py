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
    WorkTokenPlayer,
    WorkTokenRanking,
    WorkTokenStat,
)
from app.security.context import CtxDep
from app.security.ratelimit import limiter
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


@router.get(
    "/tokendance/works/ranking",
    response_model=Envelope[WorkTokenRanking],
    summary="观猹赛道作品 token 榜（跨账号按 App URL 聚合）",
)
def get_tokendance_work_ranking(ctx: CtxDep) -> Envelope[WorkTokenRanking]:
    """公开只读：从各账号近 7 天用量快照里，聚合**已上架**赛道作品 App URL 的 token/calls/人数。

    不拉观猹外网、不解密钥、不写库；只用已落库的 usage 快照与作品登记信息。
    """
    # 公开接口谁都能刷，与 /me 一样走 "read" 桶
    limiter.hit("read", account_id=None, ip_hash=ctx.ipHash)

    current = now()

    def build() -> WorkTokenRanking:
        return _work_token_ranking()

    # 与 /rankings 同级 60 秒缓存；写操作 bump() 后自然失效
    data = cache.get_or_build("tokendance_work_ranking", build)
    return Envelope(data=data.model_copy(update={"asOf": iso(current)}))


def _work_token_ranking() -> WorkTokenRanking:
    # 局部导入避开与 tokendance 路由的循环依赖；常量/标记口径与那边保持一致。
    from app.routers.tokendance import USAGE_WINDOW

    accounts = store.account_map()
    keys = store.list_tokendance_keys(limit=1000)

    # 榜只统计**当前已上架**的赛道作品：不信任快照里的 isTrack（停牌/驳回后快照还在）。
    # 个人中心仍按快照 isTrack 口径展示，那边不动。
    listed_track_urls = {
        work.appUrl.strip()
        for work in store.list_works()
        if work.tokendanceTrack and work.status == "listed" and work.appUrl
    }

    # app_url -> 聚合桶：人数按 accountId 去重，top 玩家按该 url 下 tokens 排序
    agg: dict[str, dict[str, object]] = {}
    for key_record in keys:
        if key_record.status != "active":
            continue
        usage = store.tokendance_usage(key_record.accountId, USAGE_WINDOW)
        if usage is None:
            continue
        for app_url, bucket in usage.appUrls.items():
            url = str(app_url).strip()
            if url not in listed_track_urls:
                continue
            row = agg.setdefault(
                url,
                {"players": set(), "totalTokens": 0, "totalCalls": 0, "by_account": {}},
            )
            players: set[str] = row["players"]  # type: ignore[assignment]
            players.add(key_record.accountId)
            row["totalTokens"] += int(bucket.get("tokens", 0) or 0)  # type: ignore[operator]
            row["totalCalls"] += int(bucket.get("calls", 0) or 0)  # type: ignore[operator]
            by_account: dict[str, int] = row["by_account"]  # type: ignore[assignment]
            by_account[key_record.accountId] = by_account.get(key_record.accountId, 0) + int(
                bucket.get("tokens", 0) or 0
            )

    # 标题也只用已上架作品：同一 app_url 若有停牌/驳回的旧投稿，不能顶掉在架那条的标题
    works_by_url = {
        work.appUrl.strip(): work
        for work in store.list_works()
        if work.appUrl and work.status == "listed"
    }
    items: list[WorkTokenStat] = []
    for app_url, row in agg.items():
        by_account: dict[str, int] = row["by_account"]  # type: ignore[assignment]
        # 后端截断为 Top 10，只露昵称不露 accountId
        top_players = sorted(by_account.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
        player_tokens = [
            WorkTokenPlayer(
                nickname=accounts[account_id].nickname if account_id in accounts else "",
                tokens=tokens,
            )
            for account_id, tokens in top_players
        ]
        work = works_by_url.get(app_url)
        items.append(
            WorkTokenStat(
                appUrl=app_url,
                workId=work.workId if work else None,
                title=work.title if work else None,
                number=work.number if work else None,
                players=len(row["players"]),  # type: ignore[arg-type]
                totalTokens=row["totalTokens"],  # type: ignore[arg-type]
                totalCalls=row["totalCalls"],  # type: ignore[arg-type]
                playerTokens=player_tokens,
            )
        )
    items.sort(key=lambda item: (-item.totalTokens, item.appUrl))
    return WorkTokenRanking(window=USAGE_WINDOW, asOf=iso(now()), items=items)
