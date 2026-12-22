"""运营后台：审核队列、作品过审、评语隐藏、活动开关、结算预览、审计与风控。

后台每个会改变对外状态的写操作都要留审计：谁、什么时候、从哪个 IP/设备、做了什么。
活动只有三天结算窗口，事后追不了就只能认，所以留痕放在写操作里，不靠日志兜底。
"""

from __future__ import annotations

import csv
import hmac
import io
import os
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Response

from app import mailer
from app.config import event_config, phase_at, runtime_flags
from app.deps import (
    API_PREFIX,
    ERROR_RESPONSES,
    AdminActor,
    AdminActorDep,
    AdminDep,
    OwnerDep,
    require_event,
)
from app.domain import linkcheck, rulecopy
from app.domain import window as window_domain
from app.domain.clock import iso, now
from app.domain.settlement import split_amounts
from app.domain.snapshot import take_snapshot as take_snapshot_now
from app.errors import conflict, forbidden, invalid, not_found
from app.models import AuditRecord, AwardGrantRecord
from app.schemas import (
    AccountStatusRequest,
    AccountStatusResult,
    AdminAccountCreate,
    AdminAccountList,
    AdminAccountOut,
    AdminAccountPatch,
    AdminLoginRequest,
    AdminMe,
    AdminPasswordChange,
    AdminPasswordLogin,
    AdminReviewQueue,
    AdminSession,
    AdminWorkPage,
    AuditPage,
    AuditRow,
    AutofuseOut,
    AutofusePatch,
    AwardGrantPatch,
    AwardGrantRequest,
    AwardsConfigOut,
    AwardsConfigPatch,
    BroadcastCopy,
    Envelope,
    EventConfigOut,
    EventParamsOut,
    EventParamsPatch,
    EventPatchRequest,
    EventWindowOut,
    EventWindowPatch,
    ExcludeInvestmentRequest,
    IdentityOut,
    IdentityPatch,
    LimitsConfigOut,
    LimitsConfigPatch,
    LinkCheckResult,
    MailStatus,
    MailTestRequest,
    MailTestResult,
    ModerationRequest,
    ModerationResult,
    RankSnapshotMeta,
    RankSnapshotPage,
    RankSnapshotTaken,
    RiskPage,
    RiskRow,
    RulesCopy,
    RulesCopyPatch,
    Settlement,
    TokendancePage,
    TokendanceRow,
    UserEventPage,
    UserEventRow,
    UserPage,
    UserRow,
    WorkDecisionRequest,
    WorkDecisionResult,
    WorkStatusRequest,
    WorkStatusResult,
)
from app.security import password as pwd
from app.security import tokens
from app.security.context import CtxDep
from app.security.ratelimit import limiter
from app.security.risk import FLAG_LABELS
from app.services import current_settlement
from app.store import admin_work, review_row, store

router = APIRouter(
    prefix=API_PREFIX,
    tags=["后台"],
    dependencies=[Depends(require_event)],
    responses=ERROR_RESPONSES,
)


# 导出层的公式注入：昵称、作品名、评语都是用户自己能填的，Excel/WPS 打开
# 以 = + - @ 开头的单元格会当公式执行（DDE 甚至能拉外部命令）。导出前统一加单引号，
# 让它保持纯文本。数字、None 不动。
_FORMULA_HEADS = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value: object) -> object:
    if isinstance(value, str) and value.startswith(_FORMULA_HEADS):
        return "'" + value
    return value


def _row(writer, cells) -> None:
    writer.writerow([_csv_safe(cell) for cell in cells])


def _actor_label(admin) -> str:
    """审计里的操作人：后台令牌是共用密钥，所以把登录时填的署名带上。

    形如 `admin/李梨`；没填署名就是 `admin`，游客操作是 `anonymous`。
    """
    # 超管专属接口传进来的是 AdminActor（没有活动账号），名字直接取账号显示名
    if isinstance(admin, AdminActor):
        name = (admin.name or "").strip()
        return f"admin/{name}" if name else "admin"
    account_id = getattr(admin, "accountId", None)
    if not account_id:
        return "anonymous"
    nickname = (getattr(admin, "nickname", None) or "").strip()
    if account_id == "admin" and nickname.startswith("admin/"):
        return nickname
    return account_id


def _audit(
    ctx: CtxDep,
    admin,
    *,
    action: str,
    target: str | None = None,
    detail: str | None = None,
    outcome: str = "ok",
) -> None:
    store.add_audit(
        AuditRecord(
            auditId=str(uuid.uuid4()),
            action=action,
            actorId=_actor_label(admin),
            target=target,
            outcome=outcome,  # type: ignore[arg-type]
            detail=detail,
            ipHash=ctx.ipHash,
            deviceId=ctx.deviceId,
            userAgent=ctx.userAgent,
            requestId=ctx.requestId,
            createdAt=iso(now()),
        )
    )


@router.post(
    "/admin/session",
    response_model=Envelope[AdminSession],
    summary="运营密钥换后台令牌（未配置 VIBE_ADMIN_SECRET 时关闭）",
)
def admin_session(payload: AdminLoginRequest, ctx: CtxDep) -> Envelope[AdminSession]:
    """给运营用的最小登录方式：一个服务端密钥换 12 小时后台令牌。

    为什么不复用活动账号：运营不该占用投资人额度，也不该因为一次误操作
    把自己变成榜单上的「投资人」。没配密钥时这里直接 403，不留默认口令。
    """
    secret = os.getenv("VIBE_ADMIN_SECRET", "").strip()
    if not secret:
        raise forbidden("未配置运营密钥，后台登录已关闭")
    # 按 IP 限速：密钥错误也走同一个额度，避免被当成口令爆破入口
    limiter.hit("auth", account_id="", ip_hash=ctx.ipHash)
    if not hmac.compare_digest(payload.secret, secret):
        raise invalid("运营密钥不正确", "BAD_ADMIN_SECRET")
    actor = (payload.name or "").strip()[:24] or None
    token, expires_at = tokens.issue(
        "admin",
        admin=True,
        name=actor,
        role="owner",
        ttl=tokens.admin_ttl_seconds(),
    )
    _audit(
        ctx,
        admin=None,
        action="admin.login",
        detail="运营密钥登录" + (f" · 署名 {actor}" if actor else ""),
    )
    return Envelope(
        data=AdminSession(
            token=token,
            expiresAt=iso(datetime.fromtimestamp(expires_at, tz=UTC)),
            accountId="admin",
            actor=actor,
            role="owner",
        )
    )


@router.post(
    "/admin/login",
    response_model=Envelope[AdminSession],
    summary="后台账号登录（邮箱 + 密码）",
)
def admin_login(payload: AdminPasswordLogin, ctx: CtxDep) -> Envelope[AdminSession]:
    """运营用自己的后台账号登录。

    为什么不再共用一把密钥：审计里要能指到具体的人；不同角色能力不同，
    密钥没法区分「谁能改奖池」。账号是独立表，不占活动用户额度、不上榜单。
    """
    limiter.hit("auth", account_id="", ip_hash=ctx.ipHash)
    email = pwd.normalize_email(payload.email)
    row = store.admin_by_email(email)
    stored = store.admin_password_hash(row.id) if row else None
    # 账号不存在也走一次校验，避免用响应快慢枚举哪些邮箱有后台
    if not pwd.verify_password(payload.password, stored) or row is None:
        raise invalid("邮箱或密码不对", "BAD_ADMIN_LOGIN")
    if row.status != "active":
        raise forbidden("该后台账号已停用，请联系超级管理员")
    token, expires_at = tokens.issue(
        "admin",
        admin=True,
        name=row.name,
        role=row.role,
        admin_id=row.id,
        ttl=tokens.admin_ttl_seconds(),
    )
    store.admin_update(row.id, {"lastLoginAt": iso(now())})
    _audit(
        ctx,
        admin=None,
        action="admin.login",
        target=row.id,
        detail=f"后台账号登录 · {row.email} · {row.role}",
    )
    return Envelope(
        data=AdminSession(
            token=token,
            expiresAt=iso(datetime.fromtimestamp(expires_at, tz=UTC)),
            accountId="admin",
            actor=row.name,
            role=row.role,
        )
    )


@router.get("/admin/me", response_model=Envelope[AdminMe], summary="当前后台操作人与角色")
def read_admin_me(actor: AdminActorDep, ctx: CtxDep) -> Envelope[AdminMe]:
    return Envelope(
        data=AdminMe(id=actor.id, name=actor.name, role=actor.role, via=actor.via)
    )


@router.post(
    "/admin/password",
    response_model=Envelope[AdminMe],
    summary="改自己的后台密码（需旧密码）",
)
def change_own_password(
    payload: AdminPasswordChange, actor: AdminActorDep, ctx: CtxDep
) -> Envelope[AdminMe]:
    """自助改密。运营改自己的，超管也能改自己的；忘记密码只能找超管重置。"""
    limiter.hit("auth", account_id="admin", ip_hash=ctx.ipHash)
    if actor.via != "account" or not actor.id:
        raise invalid("用运营密钥登录的会话不能改密码，请用后台账号登录")
    old = payload.oldPassword
    new = payload.newPassword
    stored = store.admin_password_hash(actor.id)
    if not pwd.verify_password(old, stored):
        raise invalid("原密码不对", "BAD_OLD_PASSWORD")
    problem = pwd.check_strength(new)
    if problem:
        raise invalid(problem, "WEAK_PASSWORD")
    store.admin_update(actor.id, {"password_hash": pwd.hash_password(new)})
    _audit(ctx, admin=actor, action="admin.password", target=actor.id, detail="后台自助改密")
    return Envelope(data=AdminMe(id=actor.id, name=actor.name, role=actor.role, via=actor.via))


def _owner_count() -> int:
    return sum(1 for row in store.admin_list() if row.role == "owner" and row.status == "active")


@router.get(
    "/admin/accounts",
    response_model=Envelope[AdminAccountList],
    summary="后台账号列表（仅超级管理员）",
)
def list_admin_accounts(owner: OwnerDep, ctx: CtxDep) -> Envelope[AdminAccountList]:
    limiter.hit("admin", account_id="admin", ip_hash=ctx.ipHash)
    rows = store.admin_list()
    return Envelope(
        data=AdminAccountList(
            items=[
                AdminAccountOut(
                    id=row.id,
                    email=row.email,
                    name=row.name,
                    role=row.role,
                    status=row.status,
                    createdAt=row.createdAt,
                    lastLoginAt=row.lastLoginAt,
                    createdBy=row.createdBy,
                )
                for row in rows
            ]
        )
    )


@router.post(
    "/admin/accounts",
    response_model=Envelope[AdminAccountOut],
    summary="新增后台账号（仅超级管理员）",
    status_code=201,
)
def create_admin_account(
    payload: AdminAccountCreate, owner: OwnerDep, ctx: CtxDep
) -> Envelope[AdminAccountOut]:
    limiter.hit("admin", account_id="admin", ip_hash=ctx.ipHash)
    problem = pwd.check_email(payload.email) or pwd.check_strength(payload.password)
    if problem:
        raise invalid(problem, "BAD_ADMIN_ACCOUNT")
    if store.admin_by_email(payload.email):
        raise conflict("这个邮箱已经有后台账号了", "ADMIN_EMAIL_TAKEN")
    try:
        row = store.admin_add(
            email=pwd.normalize_email(payload.email),
            name=payload.name,
            password_hash=pwd.hash_password(payload.password),
            role=payload.role,
            created_by=owner.name or None,
        )
    except ValueError as exc:
        raise conflict(str(exc), "ADMIN_EMAIL_TAKEN") from exc
    _audit(
        ctx,
        admin=owner,
        action="admin.account.create",
        target=row.id,
        detail=f"新增后台账号 {row.email} · {row.role}",
    )
    return Envelope(
        data=AdminAccountOut(
            id=row.id,
            email=row.email,
            name=row.name,
            role=row.role,
            status=row.status,
            createdAt=row.createdAt,
            lastLoginAt=row.lastLoginAt,
            createdBy=row.createdBy,
        ),
    )


@router.patch(
    "/admin/accounts/{adminId}",
    response_model=Envelope[AdminAccountOut],
    summary="改后台账号（改名/改角色/停用/重置密码，仅超级管理员）",
)
def patch_admin_account(
    payload: AdminAccountPatch, owner: OwnerDep, ctx: CtxDep, adminId: str
) -> Envelope[AdminAccountOut]:
    limiter.hit("admin", account_id="admin", ip_hash=ctx.ipHash)
    row = store.admin_by_id(adminId)
    if row is None:
        raise not_found("后台账号不存在")
    fields: dict = {}
    if payload.name is not None:
        fields["name"] = payload.name
    if payload.email is not None:
        problem = pwd.check_email(payload.email)
        if problem:
            raise invalid(problem, "BAD_ADMIN_ACCOUNT")
        fields["email"] = pwd.normalize_email(payload.email)
    if payload.role is not None:
        fields["role"] = payload.role
    if payload.status is not None:
        fields["status"] = payload.status
    if payload.password is not None:
        problem = pwd.check_strength(payload.password)
        if problem:
            raise invalid(problem, "WEAK_PASSWORD")
        fields["password_hash"] = pwd.hash_password(payload.password)

    losing_owner = (row.role == "owner" and row.status == "active") and (
        fields.get("role", "owner") != "owner" or fields.get("status", "active") != "active"
    )
    if losing_owner and _owner_count() <= 1:
        raise invalid("这是最后一个在用的超级管理员，不能降级或停用", "LAST_OWNER")

    updated = store.admin_update(adminId, fields)
    if updated is None:
        raise not_found("后台账号不存在")
    changes = [
        f"{key}={value}"
        for key, value in (
            ("name", payload.name),
            ("email", payload.email),
            ("role", payload.role),
            ("status", payload.status),
            ("password", "已重置" if payload.password else None),
        )
        if value is not None
    ]
    _audit(
        ctx,
        admin=owner,
        action="admin.account.update",
        target=adminId,
        detail=f"{row.email} · " + ("，".join(changes) or "无变更"),
    )
    return Envelope(
        data=AdminAccountOut(
            id=updated.id,
            email=updated.email,
            name=updated.name,
            role=updated.role,
            status=updated.status,
            createdAt=updated.createdAt,
            lastLoginAt=updated.lastLoginAt,
            createdBy=updated.createdBy,
        )
    )


@router.get("/admin/reviews", response_model=Envelope[AdminReviewQueue], summary="审核队列：挂牌 + 评语")
def review_queue(admin: AdminDep, ctx: CtxDep) -> Envelope[AdminReviewQueue]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    pending = [admin_work(work) for work in store.list_works(status="pending")]
    reviews = [
        review_row(row, store.work_map(), store.account_map())
        for row in store.list_reviews(limit=50)
    ]
    return Envelope(data=AdminReviewQueue(works=pending, reviews=reviews))


@router.post("/admin/works/{workId}/review", response_model=Envelope[WorkDecisionResult], summary="作品过审 / 驳回")
def decide_work(
    workId: str, payload: WorkDecisionRequest, admin: AdminDep, ctx: CtxDep
) -> Envelope[WorkDecisionResult]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    record = store.get_work(workId)
    if record is None:
        raise not_found("作品不存在")
    before = record.status
    status = "listed" if payload.approve else "rejected"
    reason = None if payload.approve else (payload.reason or "内容不合规")
    store.set_work_status(workId, status, reject_reason=reason)
    record = record.model_copy(update={"status": status, "rejectReason": reason})
    _audit(
        ctx,
        admin,
        action="work.decide",
        target=workId,
        detail=f"{before} -> {record.status}：{record.rejectReason or '通过'}",
    )
    return Envelope(data=WorkDecisionResult(workId=record.workId, status=record.status))


@router.get("/admin/works", response_model=Envelope[AdminWorkPage], summary="作品列表（可按状态筛，含驳回/停牌原因）")
def list_admin_works(
    admin: AdminDep,
    ctx: CtxDep,
    status: str | None = Query(default=None, pattern="^(pending|listed|rejected|halted)$"),
    limit: int = Query(default=200, ge=1, le=500),
) -> Envelope[AdminWorkPage]:
    """公开接口只给 listed，停牌和驳回的作品运营得能自己看见，否则没法恢复。"""
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    rows = store.list_works(status=status)
    rows.sort(key=lambda work: work.number)
    return Envelope(
        data=AdminWorkPage(items=[admin_work(work) for work in rows[:limit]], total=len(rows))
    )


@router.post("/admin/works/{workId}/status", response_model=Envelope[WorkStatusResult], summary="作品停牌 / 恢复上架")
def set_work_status(
    workId: str, payload: WorkStatusRequest, admin: AdminDep, ctx: CtxDep
) -> Envelope[WorkStatusResult]:
    """停牌 = 停止注资、退出榜单与结算，票不退（恢复后回榜）。

    版权/内容事故时不能等下架复核完再处理，这里给运营一个立刻止血的开关；
    票不退是有意的：否则停牌会被用来当“清票”按钮。
    """
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    record = store.get_work(workId)
    if record is None:
        raise not_found("作品不存在")
    before = record.status
    if before == "pending":
        raise conflict("作品还没过审，先走审核", "WORK_PENDING_REVIEW")
    reason = None if payload.status == "listed" else (payload.reason or "运营停牌复核")
    store.set_work_status(
        workId, payload.status, halted_reason=reason if payload.status == "halted" else None
    )
    record = record.model_copy(
        update={"status": payload.status, "haltedReason": reason if payload.status == "halted" else None}
    )
    _audit(
        ctx,
        admin,
        action="work.status",
        target=workId,
        detail=f"{before} -> {payload.status}：{reason or '恢复上架'}",
    )
    return Envelope(
        data=WorkStatusResult(
            workId=record.workId, status=record.status, haltedReason=record.haltedReason
        )
    )


@router.post("/admin/users/{accountId}/status", response_model=Envelope[AccountStatusResult], summary="冻结 / 解冻账号")
def set_account_status(
    accountId: str, payload: AccountStatusRequest, admin: AdminDep, ctx: CtxDep
) -> Envelope[AccountStatusResult]:
    """冻结后该账号不能再投票、写评语、投稿；已投的票保留（是否剔除走单条剔除）。

    刷票通常是一台设备开一堆号：只剔除单条清不干净，必须有按号封停这一手。
    """
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    if accountId == "admin":
        raise forbidden("运营账号不能被冻结")
    account = store.get_account(accountId)
    if account is None:
        raise not_found("账号不存在")
    store.set_user_status(accountId, payload.status)
    _audit(
        ctx,
        admin,
        action="user.status",
        target=accountId,
        detail=f"active -> {payload.status}：{payload.reason or '手动调整'}",
    )
    return Envelope(
        data=AccountStatusResult(
            accountId=accountId, status=payload.status, balance=account.balance
        )
    )


@router.post("/admin/reviews/{reviewId}", response_model=Envelope[ModerationResult], summary="评语隐藏 / 恢复")
def moderate_review(
    reviewId: str, payload: ModerationRequest, admin: AdminDep, ctx: CtxDep
) -> Envelope[ModerationResult]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    stored = store.get_review(reviewId)
    if stored is None:
        raise not_found("评语不存在")
    record = (
        store.set_review_status(
            reviewId, "published" if payload.action == "restore" else "hidden"
        )
        or stored
    )
    _audit(ctx, admin, action=f"review.{payload.action}", target=reviewId, detail=record.comment[:40])
    return Envelope(data=ModerationResult(reviewId=record.reviewId, status=record.status))


def _config_out() -> EventConfigOut:
    return EventConfigOut(
        tradingEnabled=runtime_flags.trading_enabled,
        awardsPublished=runtime_flags.awards_published,
        headline=runtime_flags.headline,
        pickOfTheDay=runtime_flags.pick_of_the_day,
        phase=phase_at(now()),
    )


@router.get("/admin/event", response_model=Envelope[EventConfigOut], summary="读当前活动配置（开关盘 / 放榜 / 播报文案）")
def read_event(admin: AdminDep, ctx: CtxDep) -> Envelope[EventConfigOut]:
    """后台「活动开关」页签进入时先读一次，避免只靠 PATCH 返回值猜当前状态。"""
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    return Envelope(data=_config_out())


@router.patch("/admin/event", response_model=Envelope[EventConfigOut], summary="活动配置（开关盘 / 放榜 / 播报文案）")
def patch_event(payload: EventPatchRequest, admin: AdminDep, ctx: CtxDep) -> Envelope[EventConfigOut]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    changes: list[str] = []
    if payload.tradingEnabled is not None:
        runtime_flags.trading_enabled = payload.tradingEnabled
        changes.append(f"tradingEnabled={payload.tradingEnabled}")
    if payload.awardsPublished is not None:
        runtime_flags.awards_published = payload.awardsPublished
        changes.append(f"awardsPublished={payload.awardsPublished}")
    if payload.headline is not None:
        runtime_flags.headline = payload.headline
        changes.append(f"headline={payload.headline}")
    if payload.pickOfTheDay is not None:
        runtime_flags.pick_of_the_day = payload.pickOfTheDay
        changes.append(f"pickOfTheDay={payload.pickOfTheDay}")
    if changes:
        _audit(ctx, admin, action="event.configure", target=None, detail="; ".join(changes))
    return Envelope(data=_config_out())


def _window_out(window: dict[str, datetime]) -> EventWindowOut:
    return EventWindowOut(
        opensAt=window["opensAt"].isoformat(),
        reallocateUntil=window["reallocateUntil"].isoformat(),
        closeAt=window["closeAt"].isoformat(),
        awardsAt=window["awardsAt"].isoformat(),
        phase=phase_at(now()),
        overridden=window_domain.overridden(),
        defaults={name: value.isoformat() for name, value in window_domain.defaults().items()},
    )


@router.get("/admin/window", response_model=Envelope[EventWindowOut], summary="活动时间窗（含后台覆盖）")
def read_window(admin: AdminDep, ctx: CtxDep) -> Envelope[EventWindowOut]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    return Envelope(data=_window_out(window_domain.current()))


@router.patch("/admin/window", response_model=Envelope[EventWindowOut], summary="改活动时间窗（改完立即生效，不用重启）")
def patch_window(
    payload: EventWindowPatch, admin: AdminDep, ctx: CtxDep
) -> Envelope[EventWindowOut]:
    """运营最常做的一次性调整：提前开盘、故障推迟、改锁仓时间。

    以前写死在 env 里，改一次要重启容器——开盘当天不适合重启，所以改成写库覆盖：
    进程内 10 秒缓存，多 worker 最多 10 秒全部对齐。
    `reset=true` 一键回落到 env 默认，避免慌的时候记不住原值。
    """
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    if payload.reset:
        window = window_domain.reset()
        _audit(ctx, admin, action="event.window", detail="全部时间点回落到 env 默认")
        return Envelope(data=_window_out(window))

    changes: dict[str, str | None] = {}
    for name in ("opensAt", "reallocateUntil", "closeAt", "awardsAt"):
        if name in payload.model_fields_set:
            value = getattr(payload, name)
            changes[name] = None if value is None else value.isoformat()
    if not changes:
        raise invalid("没有要改的时间点", "EMPTY_WINDOW_PATCH")

    before = window_domain.current()
    try:
        window = window_domain.apply(changes)
    except ValueError as exc:
        raise invalid(str(exc), "BAD_WINDOW_ORDER") from exc

    detail = "; ".join(
        f"{name} {before[name].strftime('%m-%d %H:%M')}→{window[name].strftime('%m-%d %H:%M')}"
        for name in changes
        if before[name] != window[name]
    ) or "提交与现值一致"
    _audit(ctx, admin, action="event.window", detail=detail)
    return Envelope(data=_window_out(window))


@router.get("/admin/settlement", response_model=Envelope[Settlement], summary="结算预览（只出比例，不出金额）")
def preview_settlement(admin: AdminDep, ctx: CtxDep) -> Envelope[Settlement]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    return Envelope(data=current_settlement())


@router.get(
    "/admin/settlement/export",
    summary="结算名单导出（CSV，奖金列按总池换算，仅超级管理员）",
    response_class=Response,
)
def export_settlement(
    admin: OwnerDep,
    ctx: CtxDep,
    totalPool: float | None = Query(
        default=None,
        ge=0,
        description="奖金总额（元）；不传则用后台配好的总池，后台也没定就只出比例",
    ),
) -> Response:
    """导出发奖名单。

    为什么是 CSV 而不是 xlsx：这一步只是把名单交给财务/运营，CSV 用 Excel 双击就能开，
    不需要为了一个导出把 openpyxl 塞进镜像。金额列在奖金总额未定时留空，
    总池优先取本次请求带的 `?totalPool=`，没带就用后台「奖池与分配」里配的值；
    两处都没有（=0）时金额列留空，只出比例。
    """
    limiter.hit("admin", account_id="admin", ip_hash=ctx.ipHash)
    from app.domain import awards as awards_domain

    if totalPool is None:
        configured = awards_domain.total_pool()
        totalPool = configured if configured > 0 else None
    settlement = current_settlement()
    works = store.work_map()
    accounts = store.account_map()

    # 金额一次算完再写行：逐行 round 会有分位尾差（三行 1/3 分 1 万 = 9999.99），
    # 用最大余数法保证「各行金额之和 = 比例合计 × 总池」，财务拿合计就能对上。
    investors = sorted(settlement.investors, key=lambda row: (-row.share, row.accountId))
    shares = [award.share for award in settlement.creators] + [award.share for award in investors]
    amounts = split_amounts(shares, totalPool) if totalPool is not None else []

    def _amount(index: int) -> str:
        return "" if totalPool is None else f"{amounts[index]:.2f}"

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    _row(writer,
        [
            "类型",
            "名次",
            "作品编号",
            "作品名",
            "获奖人/投资人",
            "uid",
            "占总奖金池",
            "金额(元)",
        ]
    )
    for index, award in enumerate(settlement.creators):
        work = works.get(award.workId)
        creator = accounts.get(work.authorId) if work else None
        _row(writer,
            [
                "创作者",
                award.rank,
                work.number if work else "",
                work.title if work else "",
                creator.nickname if creator else (work.author if work else ""),
                work.authorId if work else "",
                f"{award.share:.0%}",
                _amount(index),
            ]
        )
    for index, award in enumerate(investors, start=len(settlement.creators)):
        rank = index - len(settlement.creators) + 1
        account = accounts.get(award.accountId)
        hits = "; ".join(
            f"{works[hit.workId].number if hit.workId in works else hit.workId}"
            f"×{hit.amount}"
            for hit in award.hits
        )
        _row(writer,
            [
                "投资人",
                rank,
                "",
                hits,
                account.nickname if account else "",
                award.accountId,
                f"{award.share:.0%}",
                _amount(index),
            ]
        )
    # 汇总行方便财务核对：合计是「实际写出去的金额之和」，不是总池。
    # 奖项没发满（作品不足 5 件、某名次无人持仓）时再单列一行「未分配」，
    # 让「应发 + 未发 = 总池」在表里能直接对上，而不是差一截没人知道去哪了。
    awarded = sum(shares)
    _row(writer,
        [
            "合计",
            "",
            "",
            "",
            "",
            "",
            f"{awarded:.0%}",
            "" if totalPool is None else f"{sum(amounts):.2f}",
        ]
    )
    if totalPool is not None and round(totalPool - sum(amounts), 2) > 0:
        _row(writer,
            [
                "未分配",
                "",
                "",
                "",
                "作品不足 5 件或该名次无人持仓，这部分不发",
                "",
                f"{1 - awarded:.0%}",
                f"{round(totalPool - sum(amounts), 2):.2f}",
            ]
        )

    _audit(
        ctx,
        admin,
        action="settlement.export",
        detail=f"创作者 {len(settlement.creators)} 行 / 投资人 {len(settlement.investors)} 行"
        + (f" / 总池 {totalPool} 元" if totalPool is not None else " / 只出比例"),
    )
    filename = f"vibe-2026-settlement-{iso(now())[:10]}.csv"
    # BOM 是为了 Excel 直接认出 UTF-8，不然中文全变问号
    body = "\ufeff" + buffer.getvalue()
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/admin/works/{workId}/link-check",
    response_model=Envelope[LinkCheckResult],
    summary="演示地址可达性探测（审核辅助，防 SSRF）",
)
def check_work_link(admin: AdminDep, ctx: CtxDep, workId: str) -> Envelope[LinkCheckResult]:
    """审核时点一下，判断投稿填的演示地址是不是真能打开。

    只做只读探测，不因为打不开就自动驳回——有些站点会拦机房 IP，
    最终还是要人看一眼。探测本身记审计，出问题能回溯是谁探了哪个地址。
    """
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    record = store.get_work(workId)
    if record is None:
        raise not_found("作品不存在")
    result = linkcheck.check(record.demoUrl)
    _audit(
        ctx,
        admin,
        action="work.linkcheck",
        target=workId,
        detail=f"{record.demoUrl} → {'可达' if result['ok'] else '不可达'} {result.get('status') or result.get('error')}",
    )
    return Envelope(data=LinkCheckResult(**result))


@router.get(
    "/admin/snapshots",
    response_model=Envelope[RankSnapshotPage],
    summary="每日 12:00 榜单快照（索引）",
)
def list_snapshots(
    admin: AdminDep,
    ctx: CtxDep,
    limit: int = Query(default=30, ge=1, le=90),
) -> Envelope[RankSnapshotPage]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    rows = store.list_rank_snapshots(limit=limit)
    return Envelope(
        data=RankSnapshotPage(
            items=[
                RankSnapshotMeta(
                    day=row["day"], takenAt=row["takenAt"], phase=row["phase"]
                )
                for row in rows
            ],
            total=len(rows),
        )
    )


@router.post(
    "/admin/snapshots",
    response_model=Envelope[RankSnapshotTaken],
    summary="手动打一张榜单快照（演练/补打用）",
)
def take_snapshot(
    admin: AdminDep,
    ctx: CtxDep,
    day: str | None = Query(default=None, description="补打某天，格式 2026-12-28；不传则按今天"),
) -> Envelope[RankSnapshotTaken]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    if phase_at(now()) == "before_open":
        # 开盘前没有任何投票，打出来的快照全是空壳，补打也没意义；等开盘后再补漏的那天
        raise conflict("活动尚未开盘，没有可快照的榜单")
    payload = take_snapshot_now(day=day)
    _audit(
        ctx,
        admin,
        action="snapshot.take",
        target=payload.get("day"),
        detail=f"phase={payload.get('phase')} 作品={payload.get('listed')} 参与人={payload.get('participants')}",
    )
    return Envelope(
        data=RankSnapshotTaken(
            day=payload["day"],
            takenAt=payload["takenAt"],
            phase=payload["phase"],
            listed=payload.get("listed", 0),
            participants=payload.get("participants", 0),
            works=len(payload.get("works", [])),
        )
    )


@router.get("/admin/audit", response_model=Envelope[AuditPage], summary="审计流水")
def audit_page(
    admin: AdminDep,
    ctx: CtxDep,
    limit: int = Query(default=50, ge=1, le=200),
    action: str | None = Query(default=None, description="按动作过滤，如 work.decide"),
) -> Envelope[AuditPage]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    rows = store.audit_page(limit=limit, action=action)
    return Envelope(
        data=AuditPage(
            items=[
                AuditRow(
                    auditId=row.auditId,
                    action=row.action,
                    actorId=row.actorId,
                    target=row.target,
                    outcome=row.outcome,
                    detail=row.detail,
                    ipHash=row.ipHash,
                    deviceId=row.deviceId,
                    requestId=row.requestId,
                    createdAt=row.createdAt,
                )
                for row in rows
            ],
            total=store.count_audit(),
        )
    )


@router.get("/admin/audit/export", summary="导出审计流水（CSV，带操作人署名）")
def export_audit(
    admin: AdminDep,
    ctx: CtxDep,
    limit: int = Query(default=2000, ge=1, le=20000, description="最多导出多少条"),
    action: str | None = Query(default=None, description="按动作过滤，如 work.decide"),
) -> Response:
    """审计导出给合规/事后复盘：谁、什么时候、哪个 IP/设备、干了什么。

    IP/设备在库里只有哈希，导出后也拿不到真实 IP。
    """
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    rows = store.audit_page(limit=limit, action=action)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    _row(writer, ["时间", "动作", "操作人", "对象", "结果", "说明", "IP哈希", "设备", "请求ID"])
    for row in rows:
        _row(writer,
            [
                row.createdAt,
                row.action,
                row.actorId or "",
                row.target or "",
                "通过" if row.outcome == "ok" else "拒绝",
                row.detail or "",
                row.ipHash or "",
                row.deviceId or "",
                row.requestId or "",
            ]
        )
    _audit(
        ctx,
        admin,
        action="audit.export",
        detail=f"导出 {len(rows)} 条" + (f" / 动作 {action}" if action else ""),
    )
    filename = f"vibe-2026-audit-{iso(now())[:10]}.csv"
    return Response(
        content="\ufeff" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/admin/risk", response_model=Envelope[RiskPage], summary="可疑投票（命中风控信号）")
def risk_page(
    admin: AdminDep,
    ctx: CtxDep,
    limit: int = Query(default=100, ge=1, le=500),
) -> Envelope[RiskPage]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    rows = [inv for inv in store.list_investments() if inv.flags]
    return Envelope(
        data=RiskPage(
            items=[
                RiskRow(
                    investmentId=inv.investmentId,
                    accountId=inv.accountId,
                    workId=inv.workId,
                    amount=inv.amount,
                    status=inv.status,
                    flags=inv.flags,
                    ipHash=inv.ipHash,
                    deviceId=inv.deviceId,
                    createdAt=inv.createdAt,
                )
                for inv in rows[:limit]
            ],
            total=len(rows),
        )
    )


def _collect_users(
    q: str | None,
    source: str | None,
    flagged: bool,
    identity: str | None,
) -> list[UserRow]:
    """用户列表与导出共用一份口径：同一套筛选项，别让两个入口给出不同名单。"""
    keyword = (q or "").strip().lower()
    want = (identity or "").strip().lower()
    if want and want not in ("creator", "investor", "both", "newcomer"):
        raise invalid("identity 只能是 creator / investor / both / newcomer")
    rows: list[UserRow] = []
    accounts = store.list_accounts()
    stats_by_uid = store.user_stats_many([a.accountId for a in accounts if a.accountId != "admin"])
    for account in accounts:
        if account.accountId == "admin":
            # 运营账号不是活动用户，别让它出现在数据分析和人群圈选里
            continue
        if source and account.source != source:
            continue
        if flagged and not account.riskFlags:
            continue
        if keyword and keyword not in account.nickname.lower() and keyword not in account.accountId.lower():
            continue
        stats = stats_by_uid.get(account.accountId) or store.user_stats(account.accountId)
        has_work = stats.get("worksSubmitted", 0) > 0
        has_vote = stats["votesCast"] > 0 or stats["investedWorks"] > 0
        label = "both" if has_work and has_vote else "creator" if has_work else "investor" if has_vote else "newcomer"
        if want and want != label:
            continue
        rows.append(
            UserRow(
                accountId=account.accountId,
                nickname=account.nickname,
                source=account.source,
                status=account.status,
                balance=account.balance,
                investedWorks=stats["investedWorks"],
                votesCast=stats["votesCast"],
                worksSubmitted=stats.get("worksSubmitted", 0),
                identity=label,
                riskFlags=account.riskFlags,
                deviceId=account.deviceId,
                createdAt=account.createdAt,
                lastSeenAt=account.lastSeenAt,
            )
        )
    rows.sort(key=lambda row: (-row.votesCast, row.createdAt))
    return rows


@router.get("/admin/users", response_model=Envelope[UserPage], summary="用户列表（含行为聚合，做分析用）")
def users_page(
    admin: AdminDep,
    ctx: CtxDep,
    q: str | None = Query(default=None, description="按昵称或 uid 模糊查"),
    source: str | None = Query(default=None, description="sso / local / dev"),
    flagged: bool = Query(default=False, description="只看命中过风控的用户"),
    identity: str | None = Query(
        default=None, description="创作者 creator / 投资人 investor / 双身份 both / 旁观 newcomer"
    ),
    limit: int = Query(default=100, ge=1, le=500),
) -> Envelope[UserPage]:
    """`identity` 是按行为算出来的标签，不是权限：同一个人可以既投稿又投票。"""
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    rows = _collect_users(q, source, flagged, identity)
    return Envelope(data=UserPage(items=rows[:limit], total=len(rows)))


IDENTITY_LABELS = {
    "creator": "创作者",
    "investor": "投资人",
    "both": "双身份",
    "newcomer": "旁观",
}


@router.get("/admin/users/export", summary="导出用户名单（CSV，带行为聚合与邮箱）")
def export_users(
    admin: AdminDep,
    ctx: CtxDep,
    q: str | None = Query(default=None, description="按昵称或 uid 模糊查"),
    source: str | None = Query(default=None, description="sso / local / dev"),
    flagged: bool = Query(default=False, description="只看命中过风控的用户"),
    identity: str | None = Query(default=None, description="creator / investor / both / newcomer"),
) -> Response:
    """导出的是「当前筛选结果」，不是全量：筛什么导什么，避免导错人群。

    含邮箱，属于个人信息：导一次记一条审计，谁导的、导了多少都能追。
    """
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    rows = _collect_users(q, source, flagged, identity)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    _row(writer,
        [
            "用户ID",
            "昵称",
            "邮箱",
            "来源",
            "状态",
            "身份标签",
            "余额(元)",
            "投票数",
            "支持作品数",
            "投稿数",
            "风控标记",
            "设备",
            "注册时间",
            "最近活跃",
        ]
    )
    for row in rows:
        email = store.credentials(row.accountId).get("email") or ""
        _row(writer,
            [
                row.accountId,
                row.nickname,
                email,
                row.source,
                "正常" if row.status == "active" else "已冻结",
                IDENTITY_LABELS.get(row.identity, row.identity),
                row.balance,
                row.votesCast,
                row.investedWorks,
                row.worksSubmitted,
                "、".join(FLAG_LABELS.get(flag, flag) for flag in row.riskFlags),
                row.deviceId or "",
                row.createdAt,
                row.lastSeenAt or "",
            ]
        )
    _audit(
        ctx,
        admin,
        action="users.export",
        detail=f"导出 {len(rows)} 个用户"
        + (f" / 筛选 {q or '-'} {source or '-'} {identity or '-'} {'风控' if flagged else ''}").strip(),
    )
    filename = f"vibe-2026-users-{iso(now())[:10]}.csv"
    return Response(
        content="\ufeff" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )



USAGE_NOTE = (
    "待甲方提供数据：观猹开放平台只给「当前 Key 所属用户」的用量，没有按 App URL 聚合的接口；"
    "拿到导出后按 App URL 补录排名，不在本系统手填消耗（避免两套真相）。"
)


def _tokendance_rows() -> list[TokendanceRow]:
    """参评作品名单。按报名时间排，方便甲方按批次核对。"""
    works = [work for work in store.list_works() if work.tokendanceTrack and work.appUrl]
    works.sort(key=lambda work: (work.createdAt, work.number))
    return [
        TokendanceRow(
            workId=work.workId,
            number=work.number,
            title=work.title,
            author=work.author,
            authorId=work.authorId,
            appUrl=work.appUrl or "",
            modelSlug=work.modelSlug,
            tokenPay=work.tokenPay,
            status=work.status,
            createdAt=work.createdAt,
        )
        for work in works
    ]


@router.get(
    "/admin/tokendance",
    response_model=Envelope[TokendancePage],
    summary="观猹赛道名单（参评作品 + 归因地址）",
)
def tokendance_page(admin: AdminDep, ctx: CtxDep) -> Envelope[TokendancePage]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    rows = _tokendance_rows()
    return Envelope(data=TokendancePage(items=rows, total=len(rows), usageNote=USAGE_NOTE))


@router.get(
    "/admin/tokendance.csv",
    summary="导出观猹赛道名单（按 App URL 对账用）",
)
def tokendance_csv(admin: AdminDep, ctx: CtxDep) -> Response:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    rows = _tokendance_rows()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    _row(writer,
        ["作品编号", "作品名", "作者", "作者ID", "App URL", "模型", "已接入自检", "作品状态", "报名时间"],
    )
    for row in rows:
        _row(writer,
            [
                row.number,
                row.title,
                row.author,
                row.authorId,
                row.appUrl,
                row.modelSlug or "",
                "是" if row.tokenPay else "否",
                row.status,
                row.createdAt,
            ]
        )
    _audit(ctx, admin, action="tokendance.export", detail=f"导出 {len(rows)} 件参评作品")
    filename = f"vibe-2026-tokendance-{iso(now())[:10]}.csv"
    return Response(
        content="\ufeff" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/admin/events", response_model=Envelope[UserEventPage], summary="用户行为事件流（分析底座）")
def events_page(
    admin: AdminDep,
    ctx: CtxDep,
    uid: str | None = Query(default=None),
    event_type: str | None = Query(default=None, description="如 user.register / user.login / vote.invest"),
    limit: int = Query(default=100, ge=1, le=500),
) -> Envelope[UserEventPage]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    rows = store.list_user_events(uid=uid, event_type=event_type, limit=limit)
    return Envelope(
        data=UserEventPage(
            items=[
                UserEventRow(
                    uid=event.uid,
                    type=event.type,
                    payload=event.payload,
                    deviceId=event.deviceId,
                    requestId=event.requestId,
                    createdAt=event.createdAt,
                )
                for event in rows[:limit]
            ],
            total=len(rows),
        )
    )


@router.post(
    "/admin/investments/{investmentId}/exclude",
    response_model=Envelope[RiskRow],
    summary="剔除一条可疑投票（退回余额、移出榜单）",
)
def exclude_investment(
    investmentId: str, payload: ExcludeInvestmentRequest, admin: AdminDep, ctx: CtxDep
) -> Envelope[RiskRow]:
    """剔除而不是删除：票与钱原路退回，记录留痕，结算时不再计入。"""
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    record = store.get_investment(investmentId)
    if record is None:
        raise not_found("投票记录不存在")
    if record.status != "excluded":
        reason = payload.reason or "命中风控规则，人工剔除"
        excluded = store.exclude_investment(investmentId, reason)
        if excluded is not None:
            record = excluded[0]
        _audit(
            ctx,
            admin,
            action="investment.exclude",
            target=investmentId,
            detail=f"{record.accountId} @ {record.workId} 退役 {record.amount} 元：{record.excludedReason}",
        )
    return Envelope(
        data=RiskRow(
            investmentId=record.investmentId,
            accountId=record.accountId,
            workId=record.workId,
            amount=record.amount,
            status=record.status,
            flags=record.flags,
            ipHash=record.ipHash,
            deviceId=record.deviceId,
            createdAt=record.createdAt,
        )
    )


# —— 发钞与挂牌参数（后台可改，10 秒内生效）——


def _params_out() -> EventParamsOut:
    from app.domain import params as params_domain

    value = params_domain.current()
    defaults = params_domain.defaults()
    return EventParamsOut(
        initialNotes=int(value["initialNotes"]),  # type: ignore[arg-type]
        noteValue=event_config.note_value,
        shareDailyLimit=int(value["shareDailyLimit"]),  # type: ignore[arg-type]
        submitUntil=value["submitUntil"].isoformat(),  # type: ignore[union-attr]
        overridden=params_domain.overridden(),
        defaults={
            name: (item.isoformat() if isinstance(item, datetime) else str(item))
            for name, item in defaults.items()
        },
    )


@router.get(
    "/admin/rules-copy",
    response_model=Envelope[RulesCopy],
    summary="规则页文案（当前生效版）",
)
def read_rules_copy_admin(admin: AdminDep, ctx: CtxDep) -> Envelope[RulesCopy]:
    from app.routers.rulespage import to_schema

    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    return Envelope(data=to_schema(rulecopy.current()))


@router.patch(
    "/admin/rules-copy",
    response_model=Envelope[RulesCopy],
    summary="改规则页文案（10 秒内生效，只收结构化纯文本）",
)
def patch_rules_copy_admin(
    payload: RulesCopyPatch, admin: AdminDep, ctx: CtxDep
) -> Envelope[RulesCopy]:
    from app.routers.rulespage import to_schema

    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    if payload.reset:
        rulecopy.reset()
        _audit(ctx, admin, action="rules.reset", detail="规则页文案回落默认")
        return Envelope(data=to_schema(rulecopy.current()))

    changes = {
        key: value
        for key, value in payload.model_dump(exclude_none=True, exclude={"reset"}).items()
    }
    if not changes:
        raise invalid("没有要改的文案块")
    try:
        rulecopy.apply(changes)
    except KeyError as exc:
        raise invalid(f"未知的文案块：{exc}") from None
    except ValueError as exc:
        raise invalid(str(exc)) from None

    _audit(ctx, admin, action="rules.config", detail=f"改了：{'、'.join(changes)}")
    return Envelope(data=to_schema(rulecopy.current()))


@router.get(
    "/admin/limits",
    response_model=Envelope[LimitsConfigOut],
    summary="接口限流额度（窗口固定，次数可调）",
)
def read_limits(admin: AdminDep, ctx: CtxDep) -> Envelope[LimitsConfigOut]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    return Envelope(data=_limits_out())


@router.patch(
    "/admin/limits",
    response_model=Envelope[LimitsConfigOut],
    summary="改接口限流额度（10 秒内生效，不用重启）",
)
def patch_limits(
    payload: LimitsConfigPatch, admin: AdminDep, ctx: CtxDep
) -> Envelope[LimitsConfigOut]:
    from app.domain import limits as limits_domain

    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    if payload.reset:
        limits_domain.reset()
        _audit(ctx, admin, action="limits.reset", detail="限流额度回落默认")
        return Envelope(data=_limits_out())

    before = limits_domain.current()
    try:
        after = limits_domain.apply(dict(payload.limits))
    except KeyError as exc:
        raise invalid(f"未知的限流键：{exc}") from None
    except ValueError as exc:
        raise invalid(str(exc)) from None

    detail = "；".join(
        f"{name}: {before[name]} → {after[name]}"
        for name in payload.limits
        if before.get(name) != after.get(name)
    ) or "提交与现值一致"
    _audit(ctx, admin, action="limits.config", detail=detail)
    return Envelope(data=_limits_out())


def _limits_out() -> LimitsConfigOut:
    from app.domain import limits as limits_domain
    from app.security.ratelimit import IP_RULE, RULES

    windows = {kind: rule.window for kind, rule in RULES.items()}
    windows["ipTotal"] = IP_RULE.window
    windows["signupEmailIp"] = 3600
    windows["signupEmailNet"] = 3600
    windows["signupEmailDevice"] = 3600
    windows["signupGuestIp"] = 3600
    windows["signupGuestNet"] = 3600
    windows["signupGuestDevice"] = 3600
    windows["signupAlertPerHour"] = 3600
    return LimitsConfigOut(
        limits=limits_domain.current(),
        windows=windows,
        overridden=limits_domain.overridden(),
        defaults=limits_domain.defaults(),
    )


@router.get(
    "/admin/awards/config",
    response_model=Envelope[AwardsConfigOut],
    summary="奖池与分配口径（总池金额 / 两池占比 / Top5 权重）",
)
def read_awards_config(admin: AdminDep, ctx: CtxDep) -> Envelope[AwardsConfigOut]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    return Envelope(data=_awards_out())


@router.patch(
    "/admin/awards/config",
    response_model=Envelope[AwardsConfigOut],
    summary="改奖池与分配口径（结算预览与导出立即生效，仅超级管理员）",
)
def patch_awards_config(
    payload: AwardsConfigPatch, admin: OwnerDep, ctx: CtxDep
) -> Envelope[AwardsConfigOut]:
    from app.domain import awards as awards_domain

    limiter.hit("admin", account_id="admin", ip_hash=ctx.ipHash)
    if payload.reset:
        awards_domain.reset()
        _audit(ctx, admin, action="awards.reset", detail="奖池与分配口径回落默认")
        return Envelope(data=_awards_out())

    changes: dict[str, object | None] = {}
    if payload.totalPool is not None:
        changes["totalPool"] = payload.totalPool
    if payload.creatorPoolShare is not None:
        changes["creatorPoolShare"] = payload.creatorPoolShare
    if payload.creatorWeights is not None:
        changes["creatorWeights"] = payload.creatorWeights
    if payload.investorWeights is not None:
        changes["investorWeights"] = payload.investorWeights
    if not changes:
        return Envelope(data=_awards_out())

    before = awards_domain.current()
    try:
        after = awards_domain.apply(changes)
    except ValueError as exc:
        raise invalid(str(exc)) from None

    detail = "；".join(
        f"{name}: {before[name]} → {after[name]}"
        for name in changes
        if before.get(name) != after.get(name)
    ) or "提交与现值一致"
    _audit(ctx, admin, action="awards.config", detail=detail)
    return Envelope(data=_awards_out())


def _awards_out() -> AwardsConfigOut:
    from app.domain import awards as awards_domain

    value = awards_domain.current()
    return AwardsConfigOut(
        totalPool=float(value["totalPool"]),  # type: ignore[arg-type]
        creatorPoolShare=float(value["creatorPoolShare"]),  # type: ignore[arg-type]
        creatorWeights=[float(x) for x in value["creatorWeights"]],  # type: ignore[union-attr]
        investorWeights=[float(x) for x in value["investorWeights"]],  # type: ignore[union-attr]
        overridden=awards_domain.overridden(),
        defaults=awards_domain.defaults(),
    )


@router.get("/admin/params", response_model=Envelope[EventParamsOut], summary="发钞与挂牌参数")
def read_params(admin: AdminDep, ctx: CtxDep) -> Envelope[EventParamsOut]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    return Envelope(data=_params_out())


@router.patch("/admin/params", response_model=Envelope[EventParamsOut], summary="改发钞参数 / 挂牌截止")
def patch_params(
    payload: EventParamsPatch, admin: AdminDep, ctx: CtxDep
) -> Envelope[EventParamsOut]:
    from app.domain import params as params_domain

    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    if payload.reset:
        params_domain.reset()
        _audit(ctx, admin, action="params.reset", detail="发钞参数与挂牌截止回落 env 默认")
        return Envelope(data=_params_out())

    changes: dict[str, object | None] = {}
    if payload.initialNotes is not None:
        changes["initialNotes"] = payload.initialNotes
    if payload.shareDailyLimit is not None:
        changes["shareDailyLimit"] = payload.shareDailyLimit
    if payload.submitUntil is not None:
        changes["submitUntil"] = payload.submitUntil
    if not changes:
        return Envelope(data=_params_out())

    try:
        params_domain.apply(changes)
    except ValueError as error:
        raise invalid(str(error)) from error
    summary = ", ".join(
        f"{name}={value.isoformat() if isinstance(value, datetime) else value}"
        for name, value in changes.items()
    )
    _audit(ctx, admin, action="params.update", detail=summary)
    return Envelope(data=_params_out())


# —— 异动自动熔断：开盘后万一被刷票，运营要能把闸门拧松而不是等发版 ——


def _autofuse_out() -> AutofuseOut:
    from app.domain import autofuse as autofuse_domain

    value = autofuse_domain.current()
    return AutofuseOut(
        enabled=bool(value["enabled"]),
        windowMinutes=float(value["windowMinutes"]),
        minSamples=int(value["minSamples"]),
        ratio=float(value["ratio"]),
        minFlaggedAccounts=int(value["minFlaggedAccounts"]),
        overridden=autofuse_domain.overridden(),
        defaults=autofuse_domain.DEFAULTS,
    )


@router.get("/admin/autofuse", response_model=Envelope[AutofuseOut], summary="自动停牌开关与阈值")
def read_autofuse(admin: AdminDep, ctx: CtxDep) -> Envelope[AutofuseOut]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    return Envelope(data=_autofuse_out())


@router.patch("/admin/autofuse", response_model=Envelope[AutofuseOut], summary="改自动停牌开关 / 阈值")
def patch_autofuse(
    payload: AutofusePatch,
    admin: AdminActorDep,
    ctx: CtxDep,
) -> Envelope[AutofuseOut]:
    """总开关给 ops，阈值只给 owner：把阈值调松等于放刷票进来，不能是值班人能改的。"""
    from app.domain import autofuse as autofuse_domain

    limiter.hit("admin", account_id="admin", ip_hash=ctx.ipHash)
    if payload.reset:
        if not admin.is_owner:
            raise forbidden("只有超管能恢复默认阈值")
        autofuse_domain.reset()
        _audit(ctx, admin, action="autofuse.reset", detail="自动停牌阈值回落默认")
        return Envelope(data=_autofuse_out())

    changes: dict[str, object] = {}
    if payload.enabled is not None:
        changes["enabled"] = payload.enabled
    thresholds = {
        "windowMinutes": payload.windowMinutes,
        "minSamples": payload.minSamples,
        "ratio": payload.ratio,
        "minFlaggedAccounts": payload.minFlaggedAccounts,
    }
    touched = {name: value for name, value in thresholds.items() if value is not None}
    if touched and not admin.is_owner:
        raise forbidden("只有超管能改停牌阈值")
    changes.update(touched)
    if not changes:
        return Envelope(data=_autofuse_out())

    try:
        autofuse_domain.save_settings(changes)  # type: ignore[arg-type]
    except ValueError as error:
        raise invalid(str(error)) from error
    summary = ", ".join(f"{name}={value}" for name, value in changes.items())
    _audit(ctx, admin, action="autofuse.update", detail=summary)
    return Envelope(data=_autofuse_out())


# —— 登录身份模式：开盘当天主站票据一抖，运营要能自己切回活动内登录 ——


def _identity_out() -> IdentityOut:
    from app.domain import identity as identity_domain

    return IdentityOut(
        mode=identity_domain.current(),
        envDefault=identity_domain.env_default(),
        overridden=identity_domain.overridden(),
        options=list(identity_domain.MODES),
    )


@router.get("/admin/identity", response_model=Envelope[IdentityOut], summary="登录身份模式")
def read_identity(admin: AdminDep, ctx: CtxDep) -> Envelope[IdentityOut]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    return Envelope(data=_identity_out())


@router.patch("/admin/identity", response_model=Envelope[IdentityOut], summary="切登录身份模式")
def patch_identity(
    payload: IdentityPatch,
    admin: AdminActorDep,
    ctx: CtxDep,
) -> Envelope[IdentityOut]:
    """只有超管能改：切错模式等于把一半人挡在门外。

    `sso` 时活动内注册会关掉、只认主站票据；`local` 时反过来；
    `both` 两条路都开。已签发的令牌不受影响，不用让在线用户重新登录。
    """
    from app.domain import identity as identity_domain

    limiter.hit("admin", account_id="admin", ip_hash=ctx.ipHash)
    if not admin.is_owner:
        raise forbidden("只有超管能切登录身份模式")
    from app.security import sso as sso_security

    if payload.mode == "sso" and not sso_security.mock_allowed() and not (
        os.getenv("VIBE_SSO_SECRET", "").strip()
    ):
        raise invalid(
            "主站票据共享密钥还没配（VIBE_SSO_SECRET 为空），切到 sso 会让用户登不进来"
        )
    before = identity_domain.current()
    try:
        if payload.reset:
            identity_domain.reset()
        elif payload.mode is not None:
            identity_domain.save(payload.mode)
        else:
            return Envelope(data=_identity_out())
    except ValueError as error:
        raise invalid(str(error)) from error
    after = identity_domain.current()
    _audit(ctx, admin, action="identity.update", detail=f"{before} → {after}")
    return Envelope(data=_identity_out())


# —— 评语研报：≥8 字有效评语导出，结算后直接做《年度投资人评语研报》素材 ——


@router.get("/admin/comments/export", summary="导出有效体验评语（CSV，评语研报素材）")
def export_comments(
    admin: AdminDep,
    ctx: CtxDep,
    includeExcluded: bool = Query(default=False, description="是否包含已被剔除的投票评语"),
    minChars: int = Query(default=8, ge=1, le=200, description="按字数下限过滤"),
) -> Response:
    """《年度投资人评语研报》的原料。

    每条投票都必须带 ≥8 字评语，所以评语的主体在投票记录里（不是单独评语表）；
    默认只导有效票，被剔除的票要么没质量、要么在申诉，单独开关控制。
    """
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    works = {work.workId: work for work in store.list_works()}
    accounts = {account.accountId: account for account in store.list_accounts()}
    rows = [
        inv
        for inv in store.list_investments()
        if (includeExcluded or inv.status == "valid")
        and len(inv.comment.strip()) >= minChars
    ]

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    _row(writer,
        ["时间", "作品编号", "作品名", "作者", "评语人", "评语", "字数", "票数", "状态"]
    )
    for inv in rows:
        work = works.get(inv.workId)
        _row(writer,
            [
                inv.createdAt,
                work.number if work else "",
                work.title if work else inv.workId,
                work.author if work else "",
                accounts[inv.accountId].nickname if inv.accountId in accounts else inv.accountId,
                inv.comment,
                len(inv.comment.strip()),
                inv.amount,
                "有效" if inv.status == "valid" else "已剔除",
            ]
        )
    _audit(
        ctx,
        admin,
        action="comments.export",
        detail=f"导出 {len(rows)} 条评语" + ("（含剔除）" if includeExcluded else ""),
    )
    filename = f"vibe-2026-comments-{iso(now())[:10]}.csv"
    return Response(
        content="\ufeff" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# —— 发奖台账：名单确认与发放留痕（奖金由合作方出，站内只记账）——


@router.get("/admin/awards", response_model=Envelope[list[AwardGrantRecord]], summary="发奖台账")
def list_awards(
    admin: AdminDep, ctx: CtxDep, limit: int = Query(default=200, ge=1, le=2000)
) -> Envelope[list[AwardGrantRecord]]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    return Envelope(data=store.list_award_grants(limit=limit))


@router.post("/admin/awards", response_model=Envelope[AwardGrantRecord], summary="登记一条发奖")
def create_award(
    payload: AwardGrantRequest, admin: AdminDep, ctx: CtxDep
) -> Envelope[AwardGrantRecord]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    if not payload.recipient.strip():
        raise invalid("获奖人不能为空")
    stamp = iso(now())
    record = AwardGrantRecord(
        grantId=str(uuid.uuid4()),
        award=payload.award.strip(),
        accountId=payload.accountId,
        recipient=payload.recipient.strip(),
        workId=payload.workId,
        form=payload.form,
        credential=payload.credential,
        status=payload.status,
        note=payload.note,
        createdBy=_actor_label(admin),
        createdAt=stamp,
        updatedAt=stamp,
    )
    store.add_award_grant(record)
    _audit(
        ctx,
        admin,
        action="award.create",
        target=record.grantId,
        detail=f"{record.award} / {record.recipient} / {record.form} / {record.status}",
    )
    return Envelope(data=record)


@router.patch(
    "/admin/awards/{grantId}",
    response_model=Envelope[AwardGrantRecord],
    summary="更新发放状态 / 凭证号",
)
def patch_award(
    grantId: str, payload: AwardGrantPatch, admin: AdminDep, ctx: CtxDep
) -> Envelope[AwardGrantRecord]:
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    record = store.update_award_grant(
        grantId,
        status=payload.status,
        credential=payload.credential,
        note=payload.note,
    )
    if record is None:
        raise not_found("发奖记录不存在")
    _audit(
        ctx,
        admin,
        action="award.update",
        target=grantId,
        detail=f"{record.award} / {record.recipient} → {record.status}",
    )
    return Envelope(data=record)


# —— 午间播报：用当日快照口径生成一段可直接复制到群里的行情快讯 ——


@router.get("/admin/broadcast", response_model=Envelope[BroadcastCopy], summary="生成午间播报文案")
def broadcast(admin: AdminDep, ctx: CtxDep) -> Envelope[BroadcastCopy]:
    """12.21–12.27 每日 12:00 播报。

    口径约束：公开页面不显示具体票数与金额，所以播报只说「多少件作品在交易、
    多少人入场、今天新增多少笔投资」，不报票数、不报金额、不报排名。
    """
    limiter.hit("admin", account_id=admin.accountId, ip_hash=ctx.ipHash)
    moment = now()
    day = iso(moment)[:10]
    today = iso(moment)[:10]

    works = [work for work in store.list_works() if work.status == "listed"]
    investments = store.list_investments()
    valid = [inv for inv in investments if inv.status == "valid"]
    today_valid = [inv for inv in valid if inv.createdAt[:10] == today]
    accounts = store.list_accounts()
    today_new = [account for account in accounts if account.createdAt[:10] == today]
    investors = {inv.accountId for inv in valid}

    stats = {
        "listedWorks": len(works),
        "investors": len(investors),
        "todayInvestments": len(today_valid),
        "todayNewUsers": len(today_new),
    }
    pick = runtime_flags.pick_of_the_day.strip()
    phase = phase_at(moment)

    if phase == "before_open":
        text = (
            f"【Vibe 年度小赏 · {day}】距离 12/21 开盘还有时间，"
            f"已挂牌 {stats['listedWorks']} 件作品，作品征集进行中。"
            + (f"今日潜力股：{pick}。" if pick else "")
        )
    elif phase == "voting":
        text = (
            f"【Vibe 年度小赏 · 午间大盘 {day}】"
            f"{stats['listedWorks']} 件作品在交易，{stats['investors']} 位投资人已入场；"
            f"今天新增 {stats['todayInvestments']} 笔投资、"
            f"{stats['todayNewUsers']} 位新投资人。"
            + (f"今日潜力股：{pick}。" if pick else "")
            + "榜单与票数收盘后揭晓，先看作品再下手。"
        )
    elif phase == "locked":
        text = (
            f"【Vibe 年度小赏 · {day}】已锁仓，停止改投；"
            f"{stats['listedWorks']} 件作品、{stats['investors']} 位投资人进入收盘倒计时，"
            "12/31 统一放榜。"
        )
    else:
        text = (
            f"【Vibe 年度小赏 · {day}】活动已收盘，"
            f"共 {stats['listedWorks']} 件作品、{stats['investors']} 位投资人参与，"
            "结果以公示页为准。"
        )

    _audit(ctx, admin, action="broadcast.generate", detail=f"{day} / {phase}")
    return Envelope(data=BroadcastCopy(day=day, phase=phase, text=text, stats=stats))


# —— 邮件通道（Resend）——

@router.get(
    "/admin/mail/status",
    response_model=Envelope[MailStatus],
    summary="发信通道状态（有没有配 Key、发件人是谁）",
)
def mail_status(actor: AdminActorDep, ctx: CtxDep) -> Envelope[MailStatus]:
    limiter.hit("admin", account_id="admin", ip_hash=ctx.ipHash)
    state = mailer.status()
    return Envelope(
        data=MailStatus(
            enabled=bool(state["enabled"]),
            mocked=bool(state["mocked"]),
            sender=str(state["from"]),
            reason=str(state["reason"]),
        )
    )


@router.post(
    "/admin/mail/test",
    response_model=Envelope[MailTestResult],
    summary="发一封测试信（验证 Key 与发件域名）",
)
def mail_test(
    payload: MailTestRequest, actor: AdminActorDep, ctx: CtxDep
) -> Envelope[MailTestResult]:
    limiter.hit("admin", account_id="admin", ip_hash=ctx.ipHash)
    to = pwd.normalize_email(payload.to)
    problem = pwd.check_email(to)
    if problem:
        raise invalid(problem)
    if not mailer.enabled():
        raise invalid("还没配置 VIBE_RESEND_API_KEY，发不了信", "MAIL_NOT_CONFIGURED")
    try:
        message_id = mailer.send_test(to)
    except mailer.MailError as exc:
        _audit(ctx, actor, action="admin.mail_test", target=to, detail=str(exc)[:200], outcome="rejected")
        raise invalid(f"发送失败：{exc}", "MAIL_SEND_FAILED") from None
    _audit(ctx, actor, action="admin.mail_test", target=to, detail="发送测试邮件")
    return Envelope(
        data=MailTestResult(ok=True, messageId=message_id, message="已交给 Resend，收不到先查垃圾箱")
    )
