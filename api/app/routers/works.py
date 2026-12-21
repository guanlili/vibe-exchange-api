"""作品：挂牌大厅、投稿、盲盒、详情、编辑、单件战绩。"""

from __future__ import annotations

import random
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.config import event_config
from app.deps import (
    API_PREFIX,
    ERROR_RESPONSES,
    AccountDep,
    IdempotencyDep,
    optional_identity,
    require_event,
    scoped_idempotency_key,
)
from app.domain.clock import iso, now
from app.domain.rules import (
    assert_app_url,
    assert_demo_url,
    assert_model_slug,
    assert_work_copy,
)
from app.errors import conflict, forbidden, invalid, not_found
from app.models import AccountRecord, WorkRecord
from app.schemas import (
    CreateWorkResult,
    EditWorkRequest,
    EditWorkResult,
    Envelope,
    MyWork,
    SubmitWorkRequest,
    Work,
    WorkPage,
    WorkReport,
)
from app.store import categories, public_status, public_work, store
from app.security.context import CtxDep
from app.security.ratelimit import limiter

router = APIRouter(
    prefix=API_PREFIX,
    tags=["作品"],
    dependencies=[Depends(require_event)],
    responses=ERROR_RESPONSES,
)


def _category_of(raw: str | None) -> str:
    """分类只认活动既有那几类：作品页的分类筛选、榜单分组都按这份白名单走。

    早先这里没拦，前端「其他」还能填自定义名，结果库里混进「AI 游戏」「办公」
    「Personal Agent」这类自造分类，筛选点了看不见作品。现在统一回白名单。
    """
    value = (raw or "").strip()
    if not value:
        return "其他"
    if value not in categories:
        raise invalid(f"分类只能是：{'、'.join(categories)}")
    return value


def _normalize(text: str) -> str:
    return text.lower().replace(" ", "").replace("-", "").replace("　", "")


def _tokendance(
    *,
    track: bool,
    app_url: str | None,
    model_slug: str | None,
    category: str,
    own_work_id: str | None = None,
) -> tuple[bool, str | None, str | None]:
    """校验观猹赛道的三件套，返回可直接落库的 (参评, appUrl, 模型)。

    不参评就清空两个字段——宁可少存，也别留下「没参评却有归因地址」的脏数据。
    """
    if not track:
        return False, None, None
    if category == "视频":
        raise invalid("视频类作品不能参评「2026 Token 老吃家」：没有可调用的 AI 交互", "TOKENDANCE_VIDEO")
    assert_app_url(app_url)
    assert_model_slug(model_slug)
    url = str(app_url or "").strip()
    other = store.work_by_app_url(url)
    if other is not None and other.workId != own_work_id:
        raise conflict(
            "这个 App URL 已经被另一件作品登记，同一地址不能重复参赛（消耗会算到一起）",
            "APP_URL_TAKEN",
        )
    return True, url, str(model_slug or "").strip()


ViewerDep = Annotated[tuple[AccountRecord | None, bool], Depends(optional_identity)]


def _ensure_visible(record, viewer: tuple[AccountRecord | None, bool]) -> None:
    """未挂牌的作品只给作者本人和运营看。

    早先详情接口完全不看状态：pending / rejected 的作品谁拿到 id 都能读，
    等于审核还没过内容先公开了，被驳回的稿子也一直挂着。
    统一回 404 而不是 403——403 等于告诉外面「这个 id 存在」。
    """
    if record.status == "listed":
        return
    account, is_admin = viewer
    if is_admin or (account is not None and account.accountId == record.authorId):
        return
    raise not_found("作品不存在")


@router.get("/works", response_model=Envelope[WorkPage], summary="挂牌大厅")
def list_works(
    q: Annotated[str, Query(description="按标题或编号搜索")] = "",
    category: Annotated[str, Query(description="分类过滤")] = "",
    cursor: Annotated[str, Query(description="分页游标")] = "0",
    limit: Annotated[int, Query(ge=1, le=50, description="每页数量")] = 12,
) -> Envelope[WorkPage]:
    needle = _normalize(q or "")
    matched = [
        work
        for work in store.list_works()
        if work.status == "listed"
        and (not category or work.category == category)
        and (not needle or needle in _normalize(f"{work.title}{work.number}"))
    ]
    try:
        start = max(int(cursor or 0), 0)
    except ValueError:
        start = 0
    page = matched[start : start + limit]
    end = start + len(page)
    return Envelope(
        data=WorkPage(
            items=[public_work(work) for work in page],
            total=len(matched),
            nextCursor=str(end) if end < len(matched) else None,
        )
    )


@router.post("/works", response_model=Envelope[CreateWorkResult], summary="提交作品（每位创作者最多 3 件）")
def create_work(
    payload: SubmitWorkRequest,
    account: AccountDep,
    key: IdempotencyDep,
    ctx: CtxDep,
) -> Envelope[CreateWorkResult]:
    limiter.hit("work", account_id=account.accountId, ip_hash=ctx.ipHash)
    if account.status == "frozen":
        raise forbidden("账号因异常投票被暂停，请联系活动运营")
    key = scoped_idempotency_key(account.accountId, key)
    cached = store.idem_get(key) if key else None
    if isinstance(cached, CreateWorkResult):
        return Envelope(data=cached)

    from app.domain import params

    if now() > params.submit_until():
        raise conflict("本期作品挂牌已截止，等下一期开放", "WORK_WINDOW_CLOSED")

    title = payload.title.strip()
    if len(title) < 2:
        raise invalid("作品名太短")
    assert_work_copy(title, payload.description)
    assert_demo_url(payload.demoUrl)
    category = _category_of(payload.category)
    track, app_url, model_slug = _tokendance(
        track=bool(payload.tokendanceTrack),
        app_url=payload.appUrl,
        model_slug=payload.modelSlug,
        category=category,
    )

    mine = store.count_works(author_id=account.accountId)
    if mine >= event_config.max_works_per_creator:
        raise conflict(
            f"每位创作者最多挂牌 {event_config.max_works_per_creator} 件", "WORK_LIMIT"
        )

    record = WorkRecord(
        workId=str(uuid.uuid4()),
        number=store.next_number(),
        title=title,
        description=payload.description.strip(),
        category=category,
        coverUrl=payload.coverUrl,
        demoUrl=payload.demoUrl.strip(),
        videoUrl=payload.videoUrl,
        tokenPay=payload.tokenPay,
        tokendanceTrack=track,
        appUrl=app_url,
        modelSlug=model_slug,
        author=account.nickname,
        authorId=account.accountId,
        avatarUrl=account.avatarUrl,
        status="pending",
        createdAt=iso(now()),
    )
    store.put_work(record)
    store.add_event(
        account.accountId,
        "work.submit",
        payload={"workId": record.workId, "number": record.number},
        ctx=ctx,
    )

    result = CreateWorkResult(
        workId=record.workId, number=record.number, status=public_status(record.status)
    )
    if key:
        store.idem_set(key, result)
    return Envelope(data=result)


@router.get("/me/works", response_model=Envelope[list[MyWork]], summary="我的作品（含审核状态）")
def my_works(account: AccountDep) -> Envelope[list[MyWork]]:
    rows = [work for work in store.list_works() if work.authorId == account.accountId]
    rows.sort(key=lambda work: work.createdAt, reverse=True)
    return Envelope(
        data=[
            MyWork(
                workId=work.workId,
                number=work.number,
                title=work.title,
                category=work.category,
                status=public_status(work.status),
                reviewStatus=work.status,
                rejectReason=work.rejectReason,
                haltedReason=work.haltedReason,
                investors=len(
                    {
                        inv.accountId
                        for inv in store.list_investments(work_id=work.workId)
                        if inv.status == "valid"
                    }
                ),
                createdAt=work.createdAt,
                coverUrl=work.coverUrl,
                tokendanceTrack=work.tokendanceTrack,
                appUrl=work.appUrl,
                modelSlug=work.modelSlug,
            )
            for work in rows
        ]
    )


@router.get("/works/random", response_model=Envelope[Work], summary="盲盒打新")
def random_work(
    q: Annotated[str, Query()] = "",
    category: Annotated[str, Query()] = "",
    exclude: Annotated[str, Query(description="排除的作品 id")] = "",
) -> Envelope[Work]:
    pool = [
        work
        for work in store.list_works()
        if work.status == "listed"
        and work.workId != exclude
        and (not category or work.category == category)
        and (not q or q in work.title)
    ]
    if not pool:
        raise not_found("没有找到符合条件的作品")
    return Envelope(data=public_work(random.choice(pool)))


@router.get("/works/{workId}", response_model=Envelope[Work], summary="作品详情")
def get_work(workId: str, viewer: ViewerDep) -> Envelope[Work]:
    record = store.get_work(workId)
    if record is None:
        raise not_found("作品不存在")
    _ensure_visible(record, viewer)
    return Envelope(data=public_work(record))


@router.put("/works/{workId}", response_model=Envelope[EditWorkResult], summary="编辑作品（改后重新进审核）")
def edit_work(
    workId: str, payload: EditWorkRequest, account: AccountDep, ctx: CtxDep
) -> Envelope[EditWorkResult]:
    limiter.hit("work", account_id=account.accountId, ip_hash=ctx.ipHash)
    record = store.get_work(workId)
    if record is None:
        raise not_found("作品不存在")
    if record.authorId != account.accountId:
        raise forbidden("只能修改自己的作品")

    if payload.title is not None:
        if len(payload.title.strip()) < 2:
            raise invalid("作品名太短")
        record.title = payload.title.strip()
    if payload.demoUrl is not None:
        assert_demo_url(payload.demoUrl)
        record.demoUrl = payload.demoUrl.strip()
    if payload.description is not None:
        record.description = payload.description.strip()
    if payload.category is not None:
        record.category = _category_of(payload.category)
    if payload.coverUrl is not None:
        record.coverUrl = payload.coverUrl
    if payload.videoUrl is not None:
        record.videoUrl = payload.videoUrl
    if payload.tokenPay is not None:
        record.tokenPay = payload.tokenPay

    # 观猹赛道：appUrl 一旦登记就锁死（TokenPay 按完整地址统计，改地址历史不迁移）
    if payload.appUrl is not None:
        incoming = payload.appUrl.strip()
        if record.appUrl and incoming != record.appUrl:
            raise conflict(
                "App URL 登记后不可修改：TokenPay 按完整地址统计消耗，换地址历史数据不会迁移。"
                "确实要换，请联系运营在后台处理",
                "APP_URL_LOCKED",
            )
    requested_track = (
        record.tokendanceTrack if payload.tokendanceTrack is None else payload.tokendanceTrack
    )
    category = record.category if payload.category is None else payload.category
    track, app_url, model_slug = _tokendance(
        track=requested_track,
        app_url=record.appUrl if payload.appUrl is None else payload.appUrl,
        model_slug=record.modelSlug if payload.modelSlug is None else payload.modelSlug,
        category=category,
        own_work_id=record.workId,
    )
    record.tokendanceTrack = track
    record.appUrl = app_url
    record.modelSlug = model_slug

    # 改稿和首次提交走同一套文案口径：早先只校验了「作品名 ≥2 字」，
    # 于是可以先交一份合规的稿子过审，再改稿把介绍写成任意长度/任意内容——
    # 虽然改稿会退回待审，但超长文本会把审核页和详情页排版顶坏，内容安全也漏一遍。
    assert_work_copy(record.title, record.description)
    assert_demo_url(record.demoUrl)

    # 内容改动后回到待审，防止过审后偷换演示地址
    # 注意：SQL 存储返回的是快照，改字段必须走 put_work 落库（内存实现同一个对象也一样安全）
    record.status = "pending"
    record.rejectReason = None
    record.haltedReason = None
    store.put_work(record)
    store.add_event(
        account.accountId,
        "work.edit",
        payload={"workId": record.workId, "number": record.number},
        ctx=ctx,
    )
    return Envelope(data=EditWorkResult(workId=record.workId, status=public_status(record.status)))


@router.get("/works/{workId}/report", response_model=Envelope[WorkReport], summary="单件作品的持仓视角（不含票数）")
def work_report(workId: str, account: AccountDep) -> Envelope[WorkReport]:
    record = store.get_work(workId)
    if record is None:
        raise not_found("作品不存在")
    _ensure_visible(record, (account, False))
    rows = [inv for inv in store.list_investments(work_id=workId) if inv.status == "valid"]
    return Envelope(
        data=WorkReport(
            workId=record.workId,
            number=record.number,
            title=record.title,
            investors=len({row.accountId for row in rows}),
            mine=sum(1 for row in rows if row.accountId == account.accountId),
        )
    )
