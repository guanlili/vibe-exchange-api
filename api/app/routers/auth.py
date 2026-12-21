"""用户与登录。

分工（很重要）：
- **用户是我们自己的**：`users` 里的 uid 是全站主键，余额、持仓、投票、行为都挂在它下面
- **登录可以是别人的**：主站统一登录只负责证明「你是你」，证明完就在 `user_identities`
  里写下 `linkgen:<主站id> → 我们的 uid`，之后每次请求认我们自己的 uid，不必再问主站

三个入口：
- `POST /auth/sso`：主站票据换活动 token（首次自动开号，之后自动认出来）
- `POST /auth/register`：活动内注册（私有化部署 / 联调时用，可用 `VIBE_IDENTITY_MODE` 关掉）
- `POST /auth/bind`：已登录用户把主站身份绑上来；若该主站身份已有旧账号，自动合并去重
"""

from __future__ import annotations

import hashlib
import os
import uuid
from datetime import datetime, timedelta, timezone

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends
from fastapi.security import HTTPAuthorizationCredentials

from app.deps import (
    API_PREFIX,
    DEMO_ACCOUNT_ID,
    ERROR_RESPONSES,
    AccountDep,
    bearer_scheme,
    require_event,
)
from app import mailer
from app.domain import identity as identity_domain
from app.domain import invite as invite_domain
from app.domain import limits as limits_domain
from app.domain import nicknames
from app.config import phase_at
from app.domain.clock import iso, now
from app.errors import forbidden, invalid, need_login, rate_limited
from app.models import AccountRecord, AuditRecord
from app.schemas import (
    BindRequest,
    ForgotPasswordRequest,
    PasswordResetSent,
    ResetPasswordRequest,
    CredentialsRequest,
    CredentialsView,
    Envelope,
    LoginRequest,
    RegisterRequest,
    Session,
    SsoLoginRequest,
    UserProfile,
)
from app.security import password as pwd
from app.security import sso, tokens
from app.security.context import CtxDep
from app.security.ratelimit import limiter
from app.security.signup import check_signup
from app.security.risk import FLAG_LABELS, assess_registration
from app.store import store

router = APIRouter(
    prefix=API_PREFIX,
    tags=["会话"],
    dependencies=[Depends(require_event)],
    responses=ERROR_RESPONSES,
)

# 找回密码：6 位码 15 分钟有效，一个码最多试 5 次
RESET_PURPOSE = "reset"
RESET_TTL_MINUTES = 15
RESET_MAX_ATTEMPTS = 5


def identity_mode() -> str:
    """sso=只认主站；local=只认活动内注册；both=都行。

    实际取值在 `app.domain.identity`：后台可改，改完不用重启；
    没有后台覆盖时才回落到 `VIBE_IDENTITY_MODE`。
    """
    from app.domain import identity as identity_domain

    return identity_domain.current()


def _utc(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _pwd_claim(account_id: str) -> dict[str, str]:
    """把「签发时的密码版本」签进令牌：改密码后旧令牌当场失效，不用等 12 小时。

    没有密码的账号（比如只走主站 SSO 的）不签这条，也不做校验。
    """
    stamp = store.password_stamp(account_id)
    if not stamp:
        return {}
    return {"pwd": hashlib.sha256(stamp.encode()).hexdigest()[:12]}


def _session(account: AccountRecord, invite_granted: int = 0) -> Session:
    token, expires_at = tokens.issue(
        account.accountId,
        admin=account.accountId == "admin",
        ttl=tokens.DEFAULT_TTL,
        claims=_pwd_claim(account.accountId),
    )
    return Session(
        token=token,
        userId=account.accountId,
        nickname=account.nickname,
        balance=account.balance,
        expiresAt=_utc(expires_at),
        inviteGranted=invite_granted,
    )


def _require_invite(code: str) -> None:
    """默认不强制邀请码（还没有合法码源），打开 `VIBE_REQUIRE_INVITE` 才校验白名单。"""
    if os.getenv("VIBE_REQUIRE_INVITE", "").strip().lower() not in {"1", "true", "yes", "on"}:
        return
    allowed = {
        item.strip() for item in os.getenv("VIBE_INVITE_CODES", "").split(",") if item.strip()
    }
    if not code.strip() or code.strip() not in allowed:
        raise forbidden("邀请码无效，请联系活动发起人")


def _apply_invite(account: AccountRecord, raw_code: str, ctx: CtxDep) -> int:
    """新号建好之后：把邀请码归因给邀请人，双方各发 N 张，返回新号拿到的张数。

    - 邀请码认不出/不存在 → 当作没带，注册照常
    - 自己邀自己、邀请人已被冻结 → 归因无效
    - 只在投票期发奖励：开盘前本来就白拿 300 算力币，邀请再叠加等于提前抢跑
    - 邀请人当天领满（默认 20 次）→ 仍然记下归因，只是不再给他加票
    """
    code = invite_domain.normalize(raw_code)
    if not code:
        return 0
    inviter_id = store.account_id_by_invite_code(code)
    if not inviter_id or inviter_id == account.accountId:
        return 0

    notes = invite_domain.invite_notes() if phase_at(now()) == "voting" else 0
    outcome = store.grant_invite_reward(
        inviter_id=inviter_id,
        invitee_id=account.accountId,
        notes=notes,
        day_limit=invite_domain.daily_limit(),
    )
    if not outcome.attributed:
        return 0
    store.add_event(
        account.accountId,
        "invite.attributed",
        payload={
            "inviter": inviter_id,
            "inviteeNotes": outcome.inviteeNotes,
            "inviterNotes": outcome.inviterNotes,
            "inviterCapped": outcome.inviterCapped,
        },
        ctx=ctx,
    )
    _audit(
        ctx,
        action="invite.register",
        actor=account.accountId,
        target=inviter_id,
        detail=(
            f"邀请码 {code}：新号 +{outcome.inviteeNotes} 张、邀请人 "
            f"+{outcome.inviterNotes} 张"
            + ("（邀请人已达当日上限）" if outcome.inviterCapped else "")
        ),
    )
    return outcome.inviteeNotes


def _audit(ctx: CtxDep, *, action: str, actor: str, target: str | None, detail: str | None) -> None:
    store.add_audit(
        AuditRecord(
            auditId=str(uuid.uuid4()),
            action=action,
            actorId=actor,
            target=target,
            outcome="ok",
            detail=detail,
            ipHash=ctx.ipHash,
            deviceId=ctx.deviceId,
            userAgent=ctx.userAgent,
            requestId=ctx.requestId,
            createdAt=datetime.now(tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        )
    )


@router.post(
    "/auth/session",
    response_model=Envelope[Session],
    summary="进活动：带旧 token 就续签，没有就按身份模式开号",
)
def auth_session(
    ctx: CtxDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)] = None,
) -> Envelope[Session]:
    """前端「一键进入活动」的唯一入口。

    三种情况：
    1. 带了有效活动 token → 续签，认回原来的账号（刷新页面/换 tab 不丢身份）
    2. 没带或带了个过期的 → `VIBE_IDENTITY_MODE=sso` 要求去主站登录；
       `local`/`both` 则按设备开一个本地账号，让活动页在没接主站时也能自闭环
    3. 同一台设备上只开过一个本地账号 → 直接复用，不每次点开都新增账号
    """
    limiter.hit("auth", account_id=None, ip_hash=ctx.ipHash)
    token = credentials.credentials.strip() if credentials else ""
    if token.startswith("dev:") or token == "demo":
        # 开发/联调态：dev token 也允许续签成正式签名 token（生产这两个开关都是关的）
        if tokens.dev_tokens_allowed():
            dev_id = DEMO_ACCOUNT_ID if token == "demo" else token[4:].strip()
            if dev_id:
                account = store.account(
                    dev_id, None, device_id=ctx.deviceId, ip_hash=ctx.ipHash
                )
                store.touch_user(account.accountId)
                return Envelope(data=_session(account))
    if token:
        try:
            claims = tokens.verify(token)
        except Exception:  # 过期/被改/换过密钥：当作没登录，走下面的兜底
            claims = None
        if claims:
            account = store.account(
                str(claims["sub"]), None, device_id=ctx.deviceId, ip_hash=ctx.ipHash
            )
            store.touch_user(account.accountId)
            return Envelope(data=_session(account))
        if identity_mode() == "sso":
            raise need_login()

    if identity_mode() == "sso":
        raise need_login()

    device_id = (ctx.deviceId or "").strip()[:64] or None
    if device_id:
        known = store.accounts_on_device(device_id)
        if len(known) == 1:
            account = store.account(
                next(iter(known)), None, device_id=device_id, ip_hash=ctx.ipHash
            )
            store.touch_user(account.accountId)
            return Envelope(data=_session(account))

    check_signup(
        "guest", ip_hash=ctx.ipHash, ip_subnet=ctx.ipSubnet, device_id=device_id
    )
    flags = assess_registration(device_id=device_id, ip_hash=ctx.ipHash, store=store)
    account = store.ensure_user(
        nickname=nicknames.pick(store.nickname_taken),
        source="local",
        device_id=device_id,
        ip_hash=ctx.ipHash,
    )
    if flags:
        account = store.account(
            account.accountId, None, device_id=device_id, ip_hash=ctx.ipHash
        )
        store.add_flags(account.accountId, flags)
        account = store.account(account.accountId)
    invite_granted = _apply_invite(account, ctx.inviteCode or "", ctx)
    if invite_granted:
        account = store.account(account.accountId)
    store.add_event(account.accountId, "user.register", payload={"source": "session"}, ctx=ctx)
    _audit(
        ctx,
        action="user.register",
        actor=account.accountId,
        target=device_id,
        detail="一键进入活动，按设备开本地账号",
    )
    return Envelope(data=_session(account, invite_granted))


@router.post("/auth/sso", response_model=Envelope[Session], summary="主站票据换活动 token（首次自动开号）")
def sso_login(payload: SsoLoginRequest, ctx: CtxDep) -> Envelope[Session]:
    limiter.hit("auth", account_id=None, ip_hash=ctx.ipHash)
    if identity_mode() == "local":
        raise forbidden("当前活动只支持活动内注册，不接受主站登录")

    identity = sso.verify_ticket(payload.ticket)
    uid = store.uid_for_identity(identity.provider, identity.externalId)

    if uid is None:
        account = store.ensure_user(
            nickname=identity.nickname,
            source="sso",
            device_id=ctx.deviceId,
            ip_hash=ctx.ipHash,
            avatar_url=identity.avatarUrl,
        )
        store.bind_identity(
            account.accountId, identity.provider, identity.externalId, identity.nickname
        )
        store.add_event(account.accountId, "user.register", payload={"source": "sso"}, ctx=ctx)
        _audit(
            ctx,
            action="user.register",
            actor=account.accountId,
            target=identity.provider,
            detail="主站统一登录首次进入，自动开号",
        )
    else:
        account = store.account(
            uid,
            identity.nickname,
            device_id=ctx.deviceId,
            ip_hash=ctx.ipHash,
            source="sso",
            avatar_url=identity.avatarUrl,
        )
        store.bind_identity(uid, identity.provider, identity.externalId, identity.nickname)
        store.add_event(uid, "user.login", payload={"source": "sso"}, ctx=ctx)

    store.touch_user(account.accountId)
    return Envelope(data=_session(account))


@router.post("/auth/bind", response_model=Envelope[Session], summary="把主站身份绑到当前用户（自动合并旧号）")
def bind_identity(payload: BindRequest, account: AccountDep, ctx: CtxDep) -> Envelope[Session]:
    """典型场景：先本地注册投了票，后来用主站账号登录。

    处理原则：**保留当前 uid**（免得刚发的 token 失效），把同一个主站身份下的旧账号
    合并进来——持仓、投票、评语、发币记录全迁移，余额只保留一份初始 300 算力币。
    """
    limiter.hit("auth", account_id=account.accountId, ip_hash=ctx.ipHash)
    identity = sso.verify_ticket(payload.ticket)

    existing_uid = store.uid_for_identity(identity.provider, identity.externalId)
    if existing_uid and existing_uid != account.accountId:
        store.merge_users(keep_uid=account.accountId, drop_uid=existing_uid)
        store.add_event(
            account.accountId,
            "user.merge",
            payload={"mergedFrom": existing_uid, "provider": identity.provider},
            ctx=ctx,
        )
        _audit(
            ctx,
            action="user.merge",
            actor=account.accountId,
            target=existing_uid,
            detail="同主站身份的旧账号已合并，余额去重",
        )

    store.bind_identity(
        account.accountId, identity.provider, identity.externalId, identity.nickname
    )
    store.touch_user(account.accountId)
    return Envelope(data=_session(store.account(account.accountId)))


def _deliver_code(to: str, code: str) -> None:
    """后台线程里发信。发不出去只记日志：不能因为发信失败让接口回 500，
    否则「这个邮箱有没有注册」就通过报错被探出来了。"""
    try:
        mailer.send_reset_code(to, code, RESET_TTL_MINUTES)
    except mailer.MailError as exc:
        print(f"[mail] 验证码发送失败 to={to} err={exc}")


def _code_key(email: str) -> str:
    return "auth:reset:" + hashlib.sha256(email.encode()).hexdigest()[:16]


@router.post(
    "/auth/password/forgot",
    response_model=Envelope[PasswordResetSent],
    summary="找回密码：把验证码发到邮箱",
)
def forgot_password(
    payload: ForgotPasswordRequest, ctx: CtxDep, background: BackgroundTasks
) -> Envelope[PasswordResetSent]:
    """无论邮箱注没注册过，都回同一句话。

    两条限流：同一邮箱每小时 5 封、同一 IP 每小时 20 次。前者防拿别人邮箱刷信
    （顺手烧 Resend 每天 100 封的额度），后者防换邮箱刷。
    """
    limiter.hit("auth", account_id=None, ip_hash=ctx.ipHash)
    email = pwd.normalize_email(payload.email)
    if pwd.check_email(email):
        raise invalid("邮箱格式不对")

    allowed, retry = limiter.allowance(
        f"auth:reset:ip:{ctx.ipHash}", limits_domain.get("resetIp"), 3600
    )
    if not allowed:
        raise rate_limited(retry, "操作太频繁了，稍后再试")
    allowed, retry = limiter.allowance(_code_key(email), limits_domain.get("resetEmail"), 3600)
    if not allowed:
        raise rate_limited(retry, "这个邮箱要验证码太频繁了，1 小时后再试")

    account = store.user_by_email(email)
    if account is not None:
        code = pwd.new_code()
        store.save_email_code(
            account.accountId,
            email,
            RESET_PURPOSE,
            pwd.code_digest(account.accountId, code),
            iso(now() + timedelta(minutes=RESET_TTL_MINUTES)),
            ctx.ipHash,
        )
        background.add_task(_deliver_code, email, code)
        _audit(
            ctx,
            action="user.password_reset_request",
            actor=account.accountId,
            target=email,
            detail="已发送找回密码验证码",
        )
    return Envelope(data=PasswordResetSent(sent=True, expiresInMinutes=RESET_TTL_MINUTES))


@router.post(
    "/auth/password/reset",
    response_model=Envelope[Session],
    summary="找回密码：验证码换新密码（成功即登录）",
)
def reset_password(payload: ResetPasswordRequest, ctx: CtxDep) -> Envelope[Session]:
    limiter.hit("auth", account_id=None, ip_hash=ctx.ipHash)
    email = pwd.normalize_email(payload.email)
    if pwd.check_email(email):
        raise invalid("邮箱格式不对")
    problem = pwd.check_strength(payload.password)
    if problem:
        raise invalid(problem)

    generic = "验证码不对或已过期，请重新获取"
    account = store.user_by_email(email)
    if account is None:
        raise invalid(generic)

    state = store.email_code_state(account.accountId, RESET_PURPOSE)
    if not state or state.get("usedAt"):
        raise invalid(generic)
    if str(state.get("expiresAt") or "") <= iso(now()):
        raise invalid("验证码已过期，请重新获取")
    if int(state.get("attempts") or 0) >= RESET_MAX_ATTEMPTS:
        raise invalid("验证码错误次数太多，请重新获取")

    matched = pwd.code_matches(payload.code, account.accountId, state.get("codeHash"))
    store.note_email_code_attempt(account.accountId, RESET_PURPOSE, success=matched)
    if not matched:
        raise invalid(generic)
    if account.status == "frozen":
        raise forbidden("账号已被冻结，请联系活动运营")

    store.set_password(account.accountId, pwd.hash_password(payload.password))
    store.touch_user(account.accountId)
    store.add_event(
        account.accountId, "user.password_reset", payload={"method": "email_code"}, ctx=ctx
    )
    _audit(
        ctx,
        action="user.password_reset",
        actor=account.accountId,
        target=email,
        detail="用邮箱验证码重置了密码",
    )
    return Envelope(data=_session(store.account(account.accountId)))


@router.post("/auth/register", response_model=Envelope[Session], summary="活动内注册（领 300 算力币）")
def register(payload: RegisterRequest, ctx: CtxDep) -> Envelope[Session]:
    limiter.hit("auth", account_id=None, ip_hash=ctx.ipHash)
    if identity_mode() == "sso":
        raise forbidden("正式活动请用 LinkGen 主站账号登录")
    _require_invite(payload.inviteCode)

    email = pwd.normalize_email(payload.email)
    password = payload.password or ""

    # —— 正式注册：邮箱 + 密码 ——
    if email or password:
        problem = pwd.check_email(email) or pwd.check_strength(password)
        if problem:
            raise invalid(problem)
        if store.user_by_email(email) is not None:
            raise invalid("这个邮箱已经注册过了，直接登录就行", code="EMAIL_TAKEN")

    # 昵称：填了就用填的；没填就随机给个主题词名字，绝不把邮箱前缀公开出去
    nickname = payload.nickname.strip()[:16]
    if not nickname:
        nickname = nicknames.pick(store.nickname_taken)
    elif len(nickname) < 2:
        raise invalid("昵称至少 2 个字")

    device_id = (payload.deviceId or ctx.deviceId or "").strip()[:64] or None
    check_signup(
        "email" if email else "guest",
        ip_hash=ctx.ipHash,
        ip_subnet=ctx.ipSubnet,
        device_id=device_id,
    )
    flags = assess_registration(device_id=device_id, ip_hash=ctx.ipHash, store=store)

    account = store.ensure_user(
        nickname=nickname,
        source="local",
        device_id=device_id,
        ip_hash=ctx.ipHash,
    )
    if email:
        try:
            store.set_credentials(account.accountId, email, pwd.hash_password(password))
        except ValueError as exc:
            # 并发注册撞上同一邮箱（唯一索引兜底）：把刚建的空号冻结掉，别留可用的影子账号
            if str(exc) == "EMAIL_TAKEN":
                store.set_user_status(account.accountId, "frozen")
                raise invalid(
                    "这个邮箱已经注册过了，直接登录就行", code="EMAIL_TAKEN"
                ) from None
            raise invalid("注册失败，请稍后重试") from None
    if flags:
        store.add_flags(account.accountId, flags)
        account = store.account(account.accountId)
    invite_granted = _apply_invite(account, payload.inviteCode or ctx.inviteCode or "", ctx)
    if invite_granted:
        account = store.account(account.accountId)
    store.add_event(
        account.accountId,
        "user.register",
        payload={"source": "email" if email else "local"},
        ctx=ctx,
    )

    _audit(
        ctx,
        action="user.register",
        actor=account.accountId,
        target=device_id,
        detail="; ".join(FLAG_LABELS.get(flag, flag) for flag in flags)
        or ("邮箱注册" if email else "活动内注册"),
    )
    return Envelope(data=_session(account, invite_granted))


@router.post("/auth/login", response_model=Envelope[Session], summary="邮箱密码登录")
def login(payload: LoginRequest, ctx: CtxDep) -> Envelope[Session]:
    """邮箱 + 密码换活动 token。

    失败统一回「邮箱或密码不对」，不区分「这个邮箱没注册」——避免被拿来枚举账号。
    """
    limiter.hit("auth", account_id=None, ip_hash=ctx.ipHash)
    email = pwd.normalize_email(payload.email)
    if pwd.check_email(email):
        raise invalid("邮箱或密码不对")

    # 换 IP 也绕不过「同一个邮箱」这层：15 分钟内只放 10 次尝试。
    # 没有这一层，用代理池对某个邮箱慢慢试密码是拦不住的。
    email_key = f"auth:email:{hashlib.sha256(email.encode()).hexdigest()[:16]}"
    ok, retry = limiter.allowance(email_key, limits_domain.get("loginEmail"), 900)
    if not ok:
        raise rate_limited(retry, "这个邮箱登录尝试太频繁了，15 分钟后再试")

    account = store.user_by_email(email)
    if account is None:
        raise invalid("邮箱或密码不对")
    creds = store.credentials(account.accountId)
    if not creds.get("hasPassword"):
        raise invalid("这个账号还没设置密码，请先用邮箱注册或在「我的」里设置密码")
    if account.status == "frozen":
        raise forbidden("账号已被冻结，请联系活动运营")

    ok = pwd.verify_password(payload.password, store.password_hash(account.accountId))
    if not ok:
        _audit(
            ctx,
            action="user.login_failed",
            actor=account.accountId,
            target=email,
            detail="密码错误",
        )
        raise invalid("邮箱或密码不对")

    store.touch_user(account.accountId)
    store.add_event(account.accountId, "user.login", payload={"method": "password"}, ctx=ctx)
    return Envelope(data=_session(store.account(account.accountId)))


@router.get(
    "/auth/credentials",
    response_model=Envelope[CredentialsView],
    summary="看当前账号有没有设密码",
)
def read_credentials(account: AccountDep) -> Envelope[CredentialsView]:
    data = store.credentials(account.accountId)
    return Envelope(data=CredentialsView(**data))


@router.post(
    "/auth/credentials",
    response_model=Envelope[CredentialsView],
    summary="设置/修改邮箱密码（游客号升格成正式账号）",
)
def write_credentials(
    payload: CredentialsRequest, account: AccountDep, ctx: CtxDep
) -> Envelope[CredentialsView]:
    """已登录账号补邮箱密码：uid 不变，余额、持仓、投票全保留。"""
    limiter.hit("auth", account_id=account.accountId, ip_hash=ctx.ipHash)
    problem = pwd.check_email(payload.email) or pwd.check_strength(payload.password)
    if problem:
        raise invalid(problem)
    email = pwd.normalize_email(payload.email)
    try:
        store.set_credentials(
            account.accountId, email, pwd.hash_password(payload.password)
        )
    except ValueError as exc:
        if str(exc) == "EMAIL_TAKEN":
            raise invalid("这个邮箱已经被别的账号用了", code="EMAIL_TAKEN") from None
        raise invalid("账号状态异常，请重新进入活动") from None

    _audit(
        ctx,
        action="user.set_credentials",
        actor=account.accountId,
        target=email,
        detail="设置或修改了登录邮箱密码",
    )
    return Envelope(data=CredentialsView(**store.credentials(account.accountId)))


@router.get("/me", response_model=Envelope[UserProfile], summary="我的资料与行为统计")
def me(account: AccountDep, ctx: CtxDep) -> Envelope[UserProfile]:
    limiter.hit("read", account_id=account.accountId, ip_hash=ctx.ipHash)
    store.touch_user(account.accountId)
    stats = store.user_stats(account.accountId)
    providers = sorted({row.provider for row in store.identities_of(account.accountId)})
    return Envelope(
        data=UserProfile(
            accountId=account.accountId,
            nickname=account.nickname,
            avatarUrl=account.avatarUrl,
            source=account.source,
            status=account.status,
            balance=account.balance,
            riskFlags=account.riskFlags,
            identities=providers,
            createdAt=account.createdAt,
            lastSeenAt=account.lastSeenAt,
            investedWorks=stats["investedWorks"],
            votesCast=stats["votesCast"],
            notesSpent=stats["notesSpent"],
            reviewsWritten=stats["reviewsWritten"],
            sharesClaimed=stats["sharesClaimed"],
            worksSubmitted=stats["worksSubmitted"],
        )
    )
