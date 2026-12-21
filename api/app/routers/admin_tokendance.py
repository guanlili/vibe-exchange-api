"""观猹（TokenDance）后台：全体用户的 token 视图、码池、批量刷新。

**能力边界写在最前面**（页面也要照抄）：官方没有平台级汇总接口，一把 Key 只能查
它所属的那个人。所以这里看到的是「我们遍历已绑定用户的 Key 聚合出来的镜像」：
- 未绑定的用户没有数据，不是 0；
- 数值不是实时，页面上必须标 `refreshedAt`；
- 刷新受「同一用户 1 秒 1 次」限流约束，批量只能串行且有上限。
"""

from __future__ import annotations

import csv
import io
import uuid

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from app.deps import API_PREFIX, ERROR_RESPONSES, AdminDep, require_event
from app.domain import codebatches
from app.domain import tokendance as td
from app.errors import ApiError, invalid, not_found
from app.domain.clock import iso, now
from app.models import AuditRecord
from app.routers.admin import _collect_users
from app.routers.tokendance import (
    USAGE_WINDOW,
    _claim_face_value,
    _ensure_user_id,
    _plain_key,
    _refresh_usage,
)
from app.schemas import (
    Envelope,
    TokendanceAppPage,
    TokendanceAppRow,
    TokendanceBatchPage,
    TokendanceBatchPatch,
    TokendanceBatchRow,
    TokendanceClaimBatchIn,
    TokendanceClaimBatchResult,
    TokendanceCodePage,
    TokendanceCodeResolveIn,
    TokendanceCodeRow,
    TokendanceImportIn,
    TokendanceImportResult,
    TokendancePaymentPage,
    TokendancePaymentRow,
    TokendanceRefreshIn,
    TokendanceRefreshResult,
    TokendanceUserPage,
    TokendanceUserRow,
)
from app.security import secretbox
from app.store import store

router = APIRouter(
    prefix=API_PREFIX,
    tags=["观猹·后台"],
    dependencies=[Depends(require_event)],
    responses=ERROR_RESPONSES,
)

USAGE_NOTE = (
    "数据来源：TokenDance 开放平台（余额 / 用量接口），用每位用户授权的 Key 逐个拉取后"
    "按 App URL 聚合。官方没有平台级汇总接口，所以：未绑定的用户没有数据（不是 0），"
    "数值为快照（见刷新时间），不是实时值。"
)


def _audit(action: str, actor: str, target: str, detail: str = "") -> None:
    store.add_audit(
        AuditRecord(
            auditId=uuid.uuid4().hex,
            action=action,
            actorId=actor,
            target=target,
            detail=detail[:500] or None,
            createdAt=iso(now()),
        )
    )


def _refresh_one(account_id: str) -> bool:
    """拉一次余额 + 近 7 天用量。返回是否真的刷了（未绑定/已失效返回 False）。"""
    record = store.tokendance_key(account_id)
    if record is None or record.status != "active":
        return False
    try:
        key = secretbox.decrypt(record.keyEnc)
    except ValueError:
        return False
    stamp = iso(now())
    snapshot = td.balance(key)
    store.touch_tokendance_balance(
        account_id,
        balance=snapshot["balance"],
        credits=snapshot["credits"],
        credits_used=snapshot["creditsUsed"],
        checked_at=stamp,
    )
    # 用量走同一个刷新函数：401 时它会把本地绑定标 invalid，
    # 后台和前端就不会再显示一个"看起来正常"的失效 Key。
    _refresh_usage(account_id, key, force=True)
    return True


@router.get(
    "/admin/tokendance/users",
    response_model=Envelope[TokendanceUserPage],
    summary="全体用户观猹视图（绑定 / 余额 / 近 7 天调用与消耗）",
)
def users(
    admin: AdminDep,
    only: str = Query(default="all", pattern="^(all|bound|invalid|unbound|track)$"),
    limit: int = Query(default=200, ge=1, le=500),
) -> Envelope[TokendanceUserPage]:
    accounts = _collect_users(None, None, False, None)
    works = store.list_works()
    # 每位作者留一件赛道作品给后台做自检入口（有多件时取最新的那件）
    track_works: dict[str, object] = {}
    for work in sorted(works, key=lambda item: item.createdAt):
        if work.tokendanceTrack:
            track_works[work.authorId] = work
    keys = {record.accountId: record for record in store.list_tokendance_keys(limit=1000)}

    items: list[TokendanceUserRow] = []
    latest: str | None = None
    for account in accounts:
        record = keys.get(account.accountId)
        usage = store.tokendance_usage(account.accountId, USAGE_WINDOW)
        track = track_works.get(account.accountId)
        has_track = track is not None
        if only == "bound" and record is None:
            continue
        if only == "unbound" and record is not None:
            continue
        if only == "invalid" and (record is None or record.status != "invalid"):
            continue
        if only == "track" and not has_track:
            continue
        if usage is not None and (latest is None or usage.refreshedAt > latest):
            latest = usage.refreshedAt
        email = store.credentials(account.accountId).get("email")
        items.append(
            TokendanceUserRow(
                accountId=account.accountId,
                nickname=account.nickname,
                email=str(email) if email else None,
                bound=record is not None,
                userId=None if record is None else record.userId,
                keyStatus=None if record is None else record.status,
                balance=(
                    None
                    if record is None or record.balance is None
                    else round(record.balance / td.MICRO_PER_YUAN, 2)
                ),
                calls7d=0 if usage is None else usage.calls,
                cost7d=0.0 if usage is None else round(usage.cost / td.MICRO_PER_YUAN, 2),
                appUrls=(
                    []
                    if usage is None
                    else [
                        {
                            "appUrl": url,
                            "calls": data.get("calls", 0),
                            "tokens": data.get("tokens", 0),
                            "isTrack": bool(data.get("isTrack", False)),
                        }
                        for url, data in sorted(
                            usage.appUrls.items(),
                            key=lambda kv: kv[1].get("tokens", 0),
                            reverse=True,
                        )
                    ]
                ),
                lastCallAt=None if usage is None else usage.lastCallAt,
                checkedAt=None if record is None else record.checkedAt,
                hasTrackWork=has_track,
                workId=None if track is None else track.workId,
                workTitle=None if track is None else track.title,
            )
        )
    items.sort(key=lambda row: (row.cost7d, row.calls7d), reverse=True)
    return Envelope(
        data=TokendanceUserPage(
            items=items[:limit],
            total=len(items),
            refreshedAt=latest,
            usageNote=USAGE_NOTE,
        )
    )


@router.post(
    "/admin/tokendance/refresh",
    response_model=Envelope[TokendanceRefreshResult],
    summary="刷新用量快照（单个或批量，串行，受官方 1 次/秒 限流）",
)
def refresh(admin: AdminDep, payload: TokendanceRefreshIn) -> Envelope[TokendanceRefreshResult]:
    if payload.accountId:
        targets = [payload.accountId]
    else:
        targets = [record.accountId for record in store.list_tokendance_keys(limit=payload.limit)]
    refreshed = failed = 0
    for account_id in targets:
        try:
            if _refresh_one(account_id):
                refreshed += 1
        except (td.TokendanceError, ApiError, ValueError):
            failed += 1
    stamp = iso(now())
    _audit(
        "tokendance.refresh",
        admin.accountId,
        payload.accountId or f"batch:{len(targets)}",
        f"刷新 {refreshed} 个，失败 {failed} 个",
    )
    return Envelope(
        data=TokendanceRefreshResult(
            refreshed=refreshed,
            failed=failed,
            skipped=len(targets) - refreshed - failed,
            refreshedAt=stamp,
        )
    )


def _claim_one(account_id: str, actor: str) -> str:
    """批量代兑单个账号：走与用户手动 `/claim` 完全一致的资格与占位规则。

    口径必须和 claim() 对齐，否则后台会把用户领不到的码发出去（或反之）：
    - 有 Key 就能领，不要求先交赛道作品（2026-12-20 定的口径）；
    - 面额过滤 + 停发批次排除都在这里复现；
    - 一人一次靠 `claim_redemption_code` 的唯一索引，不是这里的前置判断；
    - 兑换结果未知一律落 pending，绝不重试。

    返回 claimed / failed / skipped / noCode，由调用方计数。
    """
    existing = store.code_of_account(account_id)
    if existing is not None:
        # redeemed / claimed / pending 一律不重复领
        _audit("tokendance.claim.batch", actor, account_id, "skipped:already_claimed_or_pending")
        return "skipped"

    try:
        key, record = _plain_key(account_id)
        # 与手动领取同口径：领钱前再探一次观猹 user_id，撞唯一索引说明这个观猹账号
        # 已经被别的活动账号领过，这里不吞异常，按失败计数。
        _ensure_user_id(account_id, key, record)
    except ApiError as exc:
        _audit("tokendance.claim.batch", actor, account_id, f"skipped:{exc.code}")
        return "skipped"

    paused = sorted(codebatches.closed())
    code = store.claim_redemption_code(
        account_id, face_value=_claim_face_value(), exclude_batches=paused or None
    )
    if code is None:
        _audit("tokendance.claim.batch", actor, account_id, "no_code")
        return "noCode"

    try:
        credits = td.redeem(key, code.code)
    except td.TokendanceError as exc:
        # 与 claim() 一致：bad_request 标 invalid，网络/5xx 标 pending 绝不重试
        status = "invalid" if exc.kind == "bad_request" else "pending"
        note = exc.message if exc.kind == "bad_request" else f"{exc.kind}: {exc.message}"
        store.mark_redemption_code(code.code, status, note=note)
        _audit("tokendance.claim.batch", actor, account_id, f"failed:{status}")
        return "failed"
    if credits <= 0:
        store.mark_redemption_code(code.code, "pending", note="返回 credits=0")
        _audit("tokendance.claim.batch", actor, account_id, "failed:pending:credits=0")
        return "failed"

    store.mark_redemption_code(code.code, "redeemed", credits=credits)
    # 财务流水口径与手动领取一致：一条 tokendance.claim，actor 记操作人（后台是谁点的），
    # target 记到账账号，这样审计里既能看到钱去了谁、也能看到是谁操作的。
    _audit(
        "tokendance.claim",
        actor,
        account_id,
        f"后台代兑成功 {credits} 微元（{secretbox.mask(key)}，{code.code[:4]}…{code.code[-4:]}）",
    )

    try:
        snapshot = td.balance(key)
        store.touch_tokendance_balance(
            account_id,
            balance=snapshot["balance"],
            credits=snapshot["credits"],
            credits_used=snapshot["creditsUsed"],
            checked_at=iso(now()),
        )
    except td.TokendanceError:
        pass
    _audit("tokendance.claim.batch", actor, account_id, f"claimed:{credits}")
    return "claimed"


@router.post(
    "/admin/tokendance/claim/batch",
    response_model=Envelope[TokendanceClaimBatchResult],
    summary="批量代兑 ¥58（用用户自己的 Key，串行）",
)
def claim_batch(
    admin: AdminDep, payload: TokendanceClaimBatchIn
) -> Envelope[TokendanceClaimBatchResult]:
    """一键把待领的账号都代兑掉。

    串行 + 上限：上游是「同一用户 1 秒 1 次」，并发打只会互相限流；
    一个账号失败也只记审计，绝不中断后面的账号，也绝不重试兑换码。
    """
    if payload.accountId:
        targets = [payload.accountId]
    else:
        targets = [
            record.accountId
            for record in store.list_tokendance_keys(limit=payload.limit)
            if record.status == "active"
        ]

    counts = {"claimed": 0, "failed": 0, "skipped": 0, "noCode": 0}
    for account_id in targets:
        try:
            outcome = _claim_one(account_id, admin.accountId)
        except Exception as exc:  # noqa: BLE001 - 单个账号炸了不能中断后续账号
            _audit(
                "tokendance.claim.batch",
                admin.accountId,
                account_id,
                f"failed:{type(exc).__name__}",
            )
            counts["failed"] += 1
            continue
        counts[outcome] += 1

    _audit(
        "tokendance.claim.batch",
        admin.accountId,
        payload.accountId or f"batch:{len(targets)}",
        f"成功 {counts['claimed']}，失败 {counts['failed']}，跳过 {counts['skipped']}，无码 {counts['noCode']}",
    )
    return Envelope(
        data=TokendanceClaimBatchResult(
            claimed=counts["claimed"],
            failed=counts["failed"],
            skipped=counts["skipped"],
            noCode=counts["noCode"],
            finishedAt=iso(now()),
        )
    )


@router.get(
    "/admin/tokendance/codes",
    response_model=Envelope[TokendanceCodePage],
    summary="兑换码池：余量与发放记录",
)
def codes(
    admin: AdminDep,
    status: str | None = Query(default=None, pattern="^(unused|claimed|redeemed|invalid|pending)$"),
    limit: int = Query(default=200, ge=1, le=1000),
) -> Envelope[TokendanceCodePage]:
    rows = store.list_redemption_codes(status=status, limit=limit)
    return Envelope(
        data=TokendanceCodePage(
            stats=store.redemption_stats(),
            items=[
                TokendanceCodeRow(
                    code=row.code,
                    faceValue=row.faceValue,
                    batch=row.batch,
                    status=row.status,
                    accountId=row.accountId,
                    credits=(
                        None if row.credits is None else round(row.credits / td.MICRO_PER_YUAN, 2)
                    ),
                    note=row.note,
                    createdAt=row.createdAt,
                    claimedAt=row.claimedAt,
                    redeemedAt=row.redeemedAt,
                )
                for row in rows
            ],
        )
    )


def _parse_codes(
    text: str, batch: str, face_value: int | None
) -> tuple[list[tuple[str, int, str]], int, int]:
    """解析粘贴的码。返回 `(行, 格式错的行数, 缺面额的行数)`。

    `face_value` 现在是可空：文本里每行自带面额时可以只贴 `码,面额`；
    两头都没有面额的行不猜（默认 58 那个老值害过人），单独计数交给调用方报错。
    """
    rows: list[tuple[str, int, str]] = []
    bad = 0
    missing = 0
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.replace("，", ",").split(",")]
        code = cells[0] if cells else ""
        if not code or code.startswith("#"):
            continue
        if len(code) < 6 or len(code) > 120:
            bad += 1
            continue
        value = face_value
        if len(cells) > 1 and cells[1]:
            try:
                value = int(cells[1])
            except ValueError:
                bad += 1
                continue
        if value is None:
            missing += 1
            continue
        row_batch = cells[2] if len(cells) > 2 and cells[2] else batch
        rows.append((code, max(1, min(value, 100_000)), row_batch[:64]))
    return rows, bad, missing


@router.post(
    "/admin/tokendance/codes/import",
    response_model=Envelope[TokendanceImportResult],
    summary="批量导入兑换码（一行一枚，支持 码,面额,批次）",
)
def import_codes(admin: AdminDep, payload: TokendanceImportIn) -> Envelope[TokendanceImportResult]:
    rows, bad, missing = _parse_codes(payload.text, payload.batch, payload.faceValue)
    if missing:
        raise invalid(
            f"面额必填：有 {missing} 行没写面额。填一个统一面额，或把行写成「码,面额」"
        )
    result = store.import_redemption_codes(rows)
    _audit(
        "tokendance.codes.import",
        admin.accountId,
        payload.batch,
        f"新增 {result['added']}，重复 {result['duplicate']}，格式错 {bad}",
    )
    return Envelope(
        data=TokendanceImportResult(
            added=result["added"],
            duplicate=result["duplicate"],
            received=result["received"],
            stats=store.redemption_stats(),
        )
    )


@router.get(
    "/admin/tokendance/batches",
    response_model=Envelope[TokendanceBatchPage],
    summary="兑换码批次：每批总量、余量、是否停发",
)
def batches(admin: AdminDep) -> Envelope[TokendanceBatchPage]:
    paused = codebatches.closed()
    rows = [
        TokendanceBatchRow(
            batch=str(item["batch"]),
            faceValueMin=int(item["faceValueMin"]),
            faceValueMax=int(item["faceValueMax"]),
            total=int(item["total"]),
            unused=int(item["unused"]),
            closed=str(item["batch"]) in paused,
        )
        for item in store.code_batches()
    ]
    return Envelope(data=TokendanceBatchPage(items=rows, closed=sorted(paused)))


@router.patch(
    "/admin/tokendance/batches/{batch}",
    response_model=Envelope[TokendanceBatchPage],
    summary="停发 / 恢复一个兑换码批次",
)
def patch_batch(
    admin: AdminDep, batch: str, payload: TokendanceBatchPatch
) -> Envelope[TokendanceBatchPage]:
    if payload.status not in {"open", "closed"}:
        raise invalid("status 只能是 open 或 closed")
    known = {str(item["batch"]) for item in store.code_batches()}
    if batch not in known:
        raise not_found("没有这个批次")
    codebatches.set_closed(batch, payload.status == "closed")
    _audit(
        "tokendance.code.batch",
        admin.accountId,
        batch,
        "停发" if payload.status == "closed" else "恢复发放",
    )
    return batches(admin)


@router.get("/admin/tokendance/codes.csv", summary="导出兑换码发放记录（CSV，含 BOM）")
def export_codes(admin: AdminDep) -> StreamingResponse:
    rows = store.list_redemption_codes(limit=5000)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["兑换码", "面额(元)", "批次", "状态", "领取账号", "到账(元)", "备注", "入库时间", "领取时间", "到账时间"])
    for row in rows:
        writer.writerow(
            [
                _cell(row.code),
                row.faceValue,
                _cell(row.batch),
                row.status,
                _cell(row.accountId or ""),
                "" if row.credits is None else round(row.credits / td.MICRO_PER_YUAN, 2),
                _cell(row.note or ""),
                row.createdAt,
                row.claimedAt or "",
                row.redeemedAt or "",
            ]
        )
    _audit("tokendance.codes.export", admin.accountId, "-", f"导出 {len(rows)} 行")
    data = "\ufeff" + buffer.getvalue()
    return StreamingResponse(
        iter([data.encode("utf-8")]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="tokendance-codes.csv"'},
    )


@router.get(
    "/admin/tokendance/payments",
    response_model=Envelope[TokendancePaymentPage],
    summary="观猹充值记录：谁发起了多少、付没付、什么时候确认的",
)
def payments(
    admin: AdminDep,
    accountId: str | None = Query(default=None),
    status: str | None = Query(default=None, pattern="^(pending|paid|failed|closed|refunded)$"),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> Envelope[TokendancePaymentPage]:
    rows = store.list_tokendance_payments(
        account_id=accountId, status=status, limit=limit, offset=offset
    )
    # 状态计数按当前筛选口径算（不带分页），页面顶部的数字才对得上
    scoped = store.list_tokendance_payments(
        account_id=accountId, limit=1000
    )
    counts: dict[str, int] = {}
    for row in scoped:
        counts[row.status] = counts.get(row.status, 0) + 1
    items: list[TokendancePaymentRow] = []
    for row in rows:
        account = store.get_account(row.accountId)
        items.append(
            TokendancePaymentRow(
                sessionId=row.sessionId,
                accountId=row.accountId,
                nickname=account.nickname if account else None,
                amount=row.amount,
                status=row.status,
                createdAt=row.createdAt,
                checkedAt=row.checkedAt,
                paidAt=row.paidAt,
                polls=row.polls,
                note=row.note,
            )
        )
    return Envelope(
        data=TokendancePaymentPage(
            items=items,
            total=sum(counts.values()),
            statusCounts=counts,
        )
    )


@router.get("/admin/tokendance/payments.csv", summary="导出观猹充值记录（CSV，含 BOM）")
def export_payments(admin: AdminDep) -> StreamingResponse:
    rows = store.list_tokendance_payments(limit=5000)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        ["会话ID", "账号", "昵称", "金额(元)", "状态", "创建时间", "最近查询", "到账时间", "查询次数", "备注"]
    )
    for row in rows:
        account = store.get_account(row.accountId)
        writer.writerow(
            [
                _cell(row.sessionId),
                _cell(row.accountId),
                _cell(account.nickname if account else ""),
                row.amount,
                row.status,
                row.createdAt,
                row.checkedAt or "",
                row.paidAt or "",
                row.polls,
                _cell(row.note or ""),
            ]
        )
    _audit("tokendance.payments.export", admin.accountId, "-", f"导出 {len(rows)} 行")
    data = "\ufeff" + buffer.getvalue()
    return StreamingResponse(
        iter([data.encode("utf-8")]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="tokendance-payments.csv"'},
    )


def _cell(value: str) -> str:
    """防 CSV 公式注入：`= + - @` 开头加单引号（导出层单独扫一遍）。"""
    text = str(value)
    if text[:1] in {"=", "+", "-", "@"}:
        return "'" + text
    return text


@router.get(
    "/admin/tokendance/leaderboard",
    response_model=Envelope[TokendanceAppPage],
    summary="按调用来源（App URL）聚合的近 7 天消耗榜",
)
def leaderboard(
    admin: AdminDep,
    limit: int = Query(default=50, ge=1, le=500),
) -> Envelope[TokendanceAppPage]:
    """「哪件作品/哪个地址把 token 吃了」——运营分奖金、判断推广力度的依据。

    数据来自各用户用量快照里的 `appUrls`，按地址累加；同一个地址被多人使用会合并。
    """
    works = store.list_works()
    by_url = {work.appUrl: work for work in works if work.appUrl}
    accounts = {account.accountId: account for account in _collect_users(None, None, False, None)}

    buckets: dict[str, dict[str, object]] = {}
    latest: str | None = None
    for record in store.list_tokendance_keys(limit=1000):
        usage = store.tokendance_usage(record.accountId, USAGE_WINDOW)
        if usage is None:
            continue
        if latest is None or usage.refreshedAt > latest:
            latest = usage.refreshedAt
        for url, data in usage.appUrls.items():
            bucket = buckets.setdefault(
                url, {"calls": 0, "cost": 0, "accounts": set()}
            )
            bucket["calls"] = int(bucket["calls"]) + int(data.get("calls", 0))  # type: ignore[arg-type]
            bucket["cost"] = int(bucket["cost"]) + int(data.get("cost", 0))  # type: ignore[arg-type]
            bucket["accounts"].add(record.accountId)  # type: ignore[union-attr]

    items: list[TokendanceAppRow] = []
    for url, bucket in buckets.items():
        work = by_url.get(url)
        author = accounts.get(work.authorId) if work is not None else None
        items.append(
            TokendanceAppRow(
                appUrl=url,
                calls=int(bucket["calls"]),  # type: ignore[arg-type]
                cost=round(int(bucket["cost"]) / td.MICRO_PER_YUAN, 2),  # type: ignore[arg-type]
                accounts=len(bucket["accounts"]),  # type: ignore[arg-type]
                workId=None if work is None else work.workId,
                workTitle=None if work is None else work.title,
                author=None if author is None else author.nickname,
            )
        )
    items.sort(key=lambda row: (row.cost, row.calls), reverse=True)
    return Envelope(
        data=TokendanceAppPage(
            items=items[:limit],
            refreshedAt=latest,
            usageNote=USAGE_NOTE,
        )
    )


@router.post(
    "/admin/tokendance/codes/{code}/resolve",
    response_model=Envelope[TokendanceCodeRow],
    summary="对账一枚 pending 兑换码：确认到账，或确认没到账并释放给用户重领",
)
def resolve_code(
    admin: AdminDep,
    code: str,
    payload: TokendanceCodeResolveIn,
) -> Envelope[TokendanceCodeRow]:
    """`pending` 是「调用超时、结果未知」，只有人能判。

    确认到账 → 标 redeemed（用户保持已领）；
    确认没到账 → 标 void（这枚码作废，用户下次点领取会自动拿一枚新的）。
    """
    row = store.redemption_code(code)
    if row is None:
        raise ApiError("NOT_FOUND", "没有这枚码", 404)
    if row.status != "pending":
        raise ApiError("CONFLICT", f"只有待对账的码需要处理，这枚是 {row.status}", 409)

    if payload.outcome == "redeemed":
        if payload.credits is None:
            raise ApiError("INVALID_ARGUMENT", "确认到账必须填实际到账金额（元）", 400)
        credits = int(round(payload.credits * td.MICRO_PER_YUAN))
        store.mark_redemption_code(
            code, "redeemed", credits=credits, note=f"运营对账：确认到账（{admin.nickname}）"
        )
    else:
        store.mark_redemption_code(code, "void", note=f"运营对账：未到账，释放（{admin.nickname}）")

    _audit(
        "tokendance.code.resolve",
        admin.accountId,
        code[:4] + "…" + code[-4:],
        f"{payload.outcome}（account={row.accountId}）",
    )
    updated = store.redemption_code(code)
    assert updated is not None
    return Envelope(
        data=TokendanceCodeRow(
            code=updated.code,
            faceValue=updated.faceValue,
            batch=updated.batch,
            status=updated.status,
            accountId=updated.accountId,
            credits=None if updated.credits is None else round(updated.credits / td.MICRO_PER_YUAN, 2),
            note=updated.note,
            createdAt=updated.createdAt,
            claimedAt=updated.claimedAt,
            redeemedAt=updated.redeemedAt,
        )
    )
