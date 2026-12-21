"""观猹（TokenDance）：绑定 Key、个人中心状态、领 ¥58。

设计要点，改之前先读：

1. **Key 只存密文**。进出这个模块的明文只在内存里活几毫秒，任何响应、日志、审计
   detail 里都不许出现；要提及时用 `secretbox.mask()`。
2. **绑定不需要 Key 字段回传**。PKCE 的 `code_verifier` 由服务端生成，加密进 `state`
   给前端带一圈再带回来 —— 无状态、跨 worker 可用、600 秒过期。
3. **回调可能收不到**（线上是 http + hash 路由，官方要求 HTTPS）。所以同时提供
   `POST /bind`：用户在授权页复制授权码粘回来，走同一套 `_bind()`。
4. **领钱不重试**。兑换码是一次性的，超时/5xx 一律落 `pending` 待人工对账，
   绝不自动重发，宁可慢也不能一码两用。
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import timedelta
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Query
from fastapi.responses import RedirectResponse

from app.deps import API_PREFIX, ERROR_RESPONSES, AccountDep, current_identity, require_event
from app.domain import codebatches, linkcheck
from app.domain import tokendance as td
from app.domain.clock import iso, now
from app.errors import ApiError, conflict, forbidden, invalid, not_found
from app.models import (
    AuditRecord,
    RedemptionCodeRecord,
    TokendanceKeyRecord,
    TokendancePaymentRecord,
    TokendanceUsageRecord,
)
from app.schemas import (
    Envelope,
    TokendanceAuthOut,
    TokendanceBindIn,
    TokendanceCheckItem,
    TokendanceCheckOut,
    TokendanceClaimResult,
    TokendanceClaimState,
    TokendanceKeyView,
    TokendancePayIn,
    TokendancePaySession,
    TokendancePaymentPage,
    TokendanceStatus,
    TokendanceUsageView,
)
from app.security import secretbox
from app.security.context import CtxDep
from app.security.ratelimit import limiter
from app.store import store

router = APIRouter(
    prefix=API_PREFIX,
    tags=["观猹"],
    dependencies=[Depends(require_event)],
    responses=ERROR_RESPONSES,
)

# 授权上下文有效期：与官方「授权码 10 分钟有效」对齐
STATE_TTL = 600
# 余额/用量快照的容忍时间：页面刷新别把观猹接口打成 DDoS（同用户限 1 次/秒）
SNAPSHOT_TTL = 60
USAGE_WINDOW = "7d"
USAGE_DAYS = 7

# 本活动只发 ¥58：码池里混进别的面额（比如当初 ¥1 的测试码）不能顺手发出去。
# 环境变量留了口子，运营真要改面额不用动代码；设 0 / 空 / off 表示不按面额过滤。
CLAIM_FACE_VALUE_ENV = "VIBE_TOKENDANCE_CLAIM_FACE_VALUE"
CLAIM_FACE_VALUE_DEFAULT = 58


def _claim_face_value() -> int | None:
    import os

    raw = os.getenv(CLAIM_FACE_VALUE_ENV, "").strip()
    if not raw:
        return CLAIM_FACE_VALUE_DEFAULT
    if raw.lower() in {"0", "off", "none", "-"}:
        return None
    try:
        value = int(raw)
    except ValueError:
        return CLAIM_FACE_VALUE_DEFAULT
    return value if value > 0 else None


def _guard_enabled() -> None:
    if not td.enabled():
        raise ApiError("TOKENDANCE_DISABLED", "观猹通道暂未开启", 503)


def _active_key(account_id: str) -> TokendanceKeyRecord | None:
    """本期不换 Key：已有 active 记录就直接复用，不再授权/覆盖。"""
    record = store.tokendance_key(account_id)
    return record if record is not None and record.status == "active" else None


def _as_error(exc: td.TokendanceError) -> ApiError:
    """把远端四类错误翻译成给用户的话，并把官方 `Recovery-Action` 一起带出去。

    前端据 `recovery` 给不同动作：重新授权 / 换模型 / 稍后重试，
    比笼统一句"出错了"有用得多。
    """
    if exc.kind == "unauthorized":
        return ApiError("TOKENDANCE_REAUTH", "观猹授权已失效，请重新绑定", 409, recovery=exc.recovery)
    if exc.kind == "forbidden":
        return ApiError(
            "TOKENDANCE_FORBIDDEN", "这把 Key 没有该模型的权限，或应用被禁用", 409, recovery=exc.recovery
        )
    if exc.kind == "rate_limited":
        return ApiError("TOKENDANCE_BUSY", "观猹接口繁忙，请稍后再试", 429, recovery=exc.recovery)
    if exc.kind == "bad_request":
        return ApiError("TOKENDANCE_BAD_REQUEST", exc.message, 400, recovery=exc.recovery)
    return ApiError("TOKENDANCE_UNAVAILABLE", "观猹服务暂不可用，请稍后再试", 503, recovery=exc.recovery)


def _plain_key(account_id: str) -> tuple[str, TokendanceKeyRecord]:
    record = store.tokendance_key(account_id)
    if record is None:
        raise invalid("还没有绑定观猹账号", "TOKENDANCE_NOT_BOUND")
    try:
        key = secretbox.decrypt(record.keyEnc)
    except ValueError as exc:
        raise ApiError("TOKENDANCE_REAUTH", "观猹授权已失效，请重新绑定", 409) from exc
    return key, record


def _ensure_user_id(
    account_id: str, key: str, record: TokendanceKeyRecord
) -> str | None:
    """领钱前尽量把观猹 user_id 补上。

    一人一次有两层：活动账号一层（码池唯一索引），观猹账号一层（user_id 唯一索引）。
    绑定那一刻新号可能还没有用量记录、探测不到 user_id，第二层就形同虚设 ——
    所以领钱前再探一次：拿到就回填，撞唯一索引说明这个观猹账号已经被别的活动账号
    领过钱，直接拒（`put_tokendance_key` 抛 409）。
    """
    if record.userId:
        return record.userId
    try:
        rows = td.usage(key, limit=1)
    except td.TokendanceError:
        return None
    user_id = ""
    if rows:
        user_id = str(rows[0].get("user_id") or "").strip()
    if not user_id:
        return None
    # 撞到别人先绑的同一观猹账号 → 这里会抛 409，绝不吞
    store.put_tokendance_key(
        record.model_copy(update={"userId": user_id, "updatedAt": iso(now())})
    )
    return user_id


def _auto_claim(account_id: str) -> None:
    """授权成功后顺手领 ¥58。失败只记审计，不影响绑定本身。

    复用手动 claim 的同一套资格规则与占位逻辑：重复领、无码、资格不足都只落一条审计，
    不抛给调用方（用户还能走 /claim 手动兜底）。绝不在这里重试兑换码。
    """
    # 口径与手动领取一致：有 Key 就能领，不要求先交作品（2026-12-20 定的）
    if not _has_live_key(account_id):
        _audit("tokendance.auto_claim.skipped", account_id, "-", "no_key")
        return
    if store.code_of_account(account_id) is not None:
        # redeemed / claimed / pending 一律不重复领
        _audit("tokendance.auto_claim.skipped", account_id, "-", "already_claimed_or_pending")
        return
    try:
        key, record = _plain_key(account_id)
        _ensure_user_id(account_id, key, record)
        code = store.claim_redemption_code(
            account_id, face_value=_claim_face_value()
        )
    except ApiError as exc:
        _audit("tokendance.auto_claim.skipped", account_id, "-", f"bind_only:{exc.code}")
        return
    if code is None:
        _audit("tokendance.auto_claim.skipped", account_id, "-", "no_code")
        return

    try:
        credits = td.redeem(key, code.code)
    except td.TokendanceError as exc:
        note = f"{exc.kind}: {exc.message}"
        status = "invalid" if exc.kind == "bad_request" else "pending"
        store.mark_redemption_code(code.code, status, note=note)
        _audit("tokendance.auto_claim.failed", account_id, "-", status)
        return
    if credits <= 0:
        store.mark_redemption_code(code.code, "pending", note="返回 credits=0")
        _audit("tokendance.auto_claim.failed", account_id, "-", "pending:credits=0")
        return
    store.mark_redemption_code(code.code, "redeemed", credits=credits)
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
    _audit("tokendance.auto_claim", account_id, "-", f"代兑成功 {credits} 微元")


def _audit(action: str, actor_id: str, target: str, detail: str = "") -> None:
    store.add_audit(
        AuditRecord(
            auditId=uuid.uuid4().hex,
            action=action,
            actorId=actor_id,
            target=target,
            detail=detail[:500] or None,
            createdAt=iso(now()),
        )
    )


# —— 授权上下文（无状态 state） ——


def _make_state(account_id: str) -> tuple[str, str]:
    verifier = td.new_verifier()
    payload = json.dumps(
        {"v": verifier, "a": account_id, "t": int(time.time())},
        separators=(",", ":"),
    )
    return verifier, secretbox.encrypt(payload)


def _read_state(state: str, *, expect_account: str | None = None) -> tuple[str, str]:
    try:
        payload = json.loads(secretbox.decrypt(state))
    except (ValueError, json.JSONDecodeError) as exc:
        raise invalid("授权上下文无效，请重新发起绑定", "TOKENDANCE_STATE") from exc
    account_id = str(payload.get("a") or "")
    verifier = str(payload.get("v") or "")
    issued = int(payload.get("t") or 0)
    if not account_id or len(verifier) < 43:
        raise invalid("授权上下文无效，请重新发起绑定", "TOKENDANCE_STATE")
    if time.time() - issued > STATE_TTL:
        raise invalid("授权已超时，请重新发起绑定", "TOKENDANCE_STATE")
    if expect_account and account_id != expect_account:
        raise invalid("授权上下文与当前账号不匹配", "TOKENDANCE_STATE")
    return account_id, verifier


def _web_base() -> str:
    import os

    return os.getenv("VIBE_WEB_BASE", "").strip().rstrip("/")


# —— 绑定 ——


def _bind(account_id: str, code: str, verifier: str) -> TokendanceKeyRecord:
    try:
        key = td.exchange_key(code, verifier)
        info = td.key_info(key)
        snapshot = td.balance(key)
    except td.TokendanceError as exc:
        raise _as_error(exc) from exc

    # user_id 只能从用量记录里读（官方没有 userinfo）；全新账号为空，先留着待补
    user_id: str | None = None
    try:
        rows = td.usage(key, limit=1)
        if rows:
            user_id = str(rows[0].get("user_id") or "").strip() or None
    except td.TokendanceError:
        user_id = None

    stamp = iso(now())
    existing = store.tokendance_key(account_id)
    record = TokendanceKeyRecord(
        accountId=account_id,
        keyEnc=secretbox.encrypt(key),
        keyName=(str(info.get("name") or "") or None),
        userId=user_id,
        expiresAt=(str(info.get("expiresAt") or "") or None),
        status="active",
        balance=snapshot["balance"],
        credits=snapshot["credits"],
        creditsUsed=snapshot["creditsUsed"],
        checkedAt=stamp,
        quotaLimit=info.get("quotaLimit"),
        quotaPeriod=(str(info.get("quotaPeriod") or "") or None),
        effectiveRpm=info.get("effectiveRpm"),
        createdAt=existing.createdAt if existing else stamp,
        updatedAt=stamp,
    )
    # 同一观猹账号被别人绑走过 → store 抛 409，这里不吞
    store.put_tokendance_key(record)
    # 顺手把用量快照拉一份：绑定后个人中心/后台立刻有数，不用等第一次定时刷新。
    # 拉失败不影响绑定本身（余额已经有了），下次打开页面还会再试。
    try:
        _refresh_usage(account_id, key, force=True)
    except ApiError:
        pass
    _audit("tokendance.bind", account_id, secretbox.mask(key), f"绑定观猹 Key（user_id={user_id or '待补'}）")
    # 绑定成功后尝试自动领 ¥58；任何失败只记审计，不影响绑定结果。
    try:
        _auto_claim(account_id)
    except Exception as exc:  # noqa: BLE001 - 代兑失败绝不能让绑定回滚
        _audit("tokendance.auto_claim.failed", account_id, "-", f"unexpected:{type(exc).__name__}")
    return record


# —— 取数 ——


def _usage_window() -> str:
    """近 7 天，北京时间，格式 `YYYYMMDD-YYYYMMDD`（含起止两天）。"""
    current = now()
    start = current - timedelta(days=USAGE_DAYS - 1)
    return f"{start.strftime('%Y%m%d')}-{current.strftime('%Y%m%d')}"


def _track_urls() -> set[str]:
    return {
        w.appUrl.strip()
        for w in store.list_works()
        if w.tokendanceTrack and w.appUrl and w.appUrl.strip()
    }


def _aggregate(
    rows: list[dict[str, Any]], track_urls: set[str] | None = None
) -> tuple[int, int, dict, dict, str | None]:
    cost = 0
    models: dict[str, dict[str, int]] = {}
    app_urls: dict[str, dict[str, int]] = {}
    last: str | None = None
    for row in rows:
        try:
            item_cost = int(row.get("cost") or 0)
        except (TypeError, ValueError):
            item_cost = 0
        # token 数优先用 total_tokens；缺失时再相加 input_tokens + output_tokens。
        try:
            tokens = int(row.get("total_tokens") or 0)
        except (TypeError, ValueError):
            tokens = 0
        if not tokens:
            for field in ("input_tokens", "output_tokens"):
                try:
                    tokens += int(row.get(field) or 0)
                except (TypeError, ValueError):
                    pass
        cost += item_cost
        model = str(row.get("model_slug") or "未知")
        app_url = str(row.get("app_url") or "").strip()
        model_bucket = models.setdefault(model, {"calls": 0, "cost": 0})
        model_bucket["calls"] += 1
        model_bucket["cost"] += item_cost
        if app_url:
            is_track = track_urls is not None and app_url in track_urls
            bucket = app_urls.setdefault(
                app_url, {"calls": 0, "cost": 0, "tokens": 0, "isTrack": is_track}
            )
            bucket["calls"] += 1
            bucket["cost"] += item_cost
            bucket["tokens"] += tokens
        if last is None:
            last = str(row.get("created_at") or "") or None
    return len(rows), cost, models, app_urls, last


def _refresh_usage(account_id: str, key: str, *, force: bool = False) -> TokendanceUsageRecord:
    cached = store.tokendance_usage(account_id, USAGE_WINDOW)
    if cached is not None and not force:
        try:
            age = (now() - _parse(cached.refreshedAt)).total_seconds()
        except ValueError:
            age = SNAPSHOT_TTL + 1
        if age < SNAPSHOT_TTL:
            return cached
    try:
        # 单页上限 500，重度用户 7 天不止一页；翻到不满页为止（最多 3 页）。
        rows, _truncated = td.usage_all(key, window=_usage_window())
    except td.TokendanceError as exc:
        if exc.kind in {"unauthorized", "forbidden"}:
            # 用户在观猹控制台删了/停用了这把 Key：本地必须跟着失效，
            # 否则页面一直显示"已绑定"，用户以为一切正常，直到领钱失败。
            store.mark_tokendance_invalid(account_id, at=iso(now()))
        if cached is not None and exc.kind in {"rate_limited", "unavailable"}:
            return cached
        raise _as_error(exc) from exc
    calls, cost, models, app_urls, last = _aggregate(rows, _track_urls())
    record = TokendanceUsageRecord(
        accountId=account_id,
        windowKey=USAGE_WINDOW,
        calls=calls,
        cost=cost,
        models=models,
        appUrls=app_urls,
        lastCallAt=last,
        refreshedAt=iso(now()),
    )
    store.put_tokendance_usage(record)
    return record


def _parse(stamp: str):
    from datetime import datetime

    return datetime.fromisoformat(stamp)


def _usage_view(record: TokendanceUsageRecord | None) -> TokendanceUsageView:
    if record is None:
        return TokendanceUsageView(window=USAGE_WINDOW)
    models = [
        {"model": name, "calls": data.get("calls", 0), "cost": round(data.get("cost", 0) / td.MICRO_PER_YUAN, 2)}
        for name, data in sorted(record.models.items(), key=lambda kv: kv[1].get("calls", 0), reverse=True)
    ][:5]
    app_urls = [
        {
            "appUrl": url,
            "calls": data.get("calls", 0),
            "cost": round(data.get("cost", 0) / td.MICRO_PER_YUAN, 2),
            "tokens": data.get("tokens", 0),
            "isTrack": bool(data.get("isTrack", False)),
        }
        for url, data in sorted(record.appUrls.items(), key=lambda kv: kv[1].get("calls", 0), reverse=True)
    ]
    return TokendanceUsageView(
        window=USAGE_WINDOW,
        calls=record.calls,
        cost=round(record.cost / td.MICRO_PER_YUAN, 2),
        models=models,
        appUrls=app_urls,
        lastCallAt=record.lastCallAt,
        refreshedAt=record.refreshedAt,
    )


def _key_view(record: TokendanceKeyRecord | None) -> TokendanceKeyView:
    if record is None:
        return TokendanceKeyView()
    view = TokendanceKeyView(
        bound=True,
        userId=record.userId,
        keyName=record.keyName,
        expiresAt=record.expiresAt,
        status=record.status,
        balance=None if record.balance is None else round(record.balance / td.MICRO_PER_YUAN, 2),
        credits=None if record.credits is None else round(record.credits / td.MICRO_PER_YUAN, 2),
        creditsUsed=None if record.creditsUsed is None else round(record.creditsUsed / td.MICRO_PER_YUAN, 2),
        checkedAt=record.checkedAt,
        quotaLimit=None if record.quotaLimit is None else round(record.quotaLimit / td.MICRO_PER_YUAN, 2),
        quotaPeriod=record.quotaPeriod,
        effectiveRpm=record.effectiveRpm,
    )
    try:
        view.keyMasked = secretbox.mask(secretbox.decrypt(record.keyEnc))
    except ValueError:
        view.keyMasked = "已失效"
    return view


def _has_live_key(account_id: str) -> bool:
    """能不能领 ¥58，只看有没有一把能用的观猹 Key。

    12-20 口径变更：不再要求提交观猹赛道作品，注册 + 绑定 Key 就能领（观众也领）。
    钱是兑进用户自己的观猹账户，所以必须有一把有效 Key —— 这是物理前提，不是资格限制。
    """
    record = store.tokendance_key(account_id)
    return record is not None and record.status == "active"


def _claim_state(account_id: str) -> TokendanceClaimState:
    if not _has_live_key(account_id):
        # 没绑 Key 就没法代兑（钱要进他自己的观猹账户），提示去绑定而不是去投稿
        return TokendanceClaimState(eligible=False, reason="no_key")
    record = store.code_of_account(account_id)
    if record is None:
        return TokendanceClaimState(eligible=True)
    if record.status == "redeemed":
        return TokendanceClaimState(
            eligible=False,
            reason="already_redeemed",
            credits=None if record.credits is None else round(record.credits / td.MICRO_PER_YUAN, 2),
            claimedAt=record.claimedAt,
            redeemedAt=record.redeemedAt,
        )
    if record.status in {"claimed", "pending"}:
        return TokendanceClaimState(
            eligible=False, reason="pending", claimedAt=record.claimedAt
        )
    return TokendanceClaimState(eligible=True)


# —— 端点 ——


@router.get(
    "/tokendance/status",
    response_model=Envelope[TokendanceStatus],
    summary="观猹账户状态：绑定、余额、近 7 天用量、能否领 ¥58",
)
def status(account: AccountDep) -> Envelope[TokendanceStatus]:
    if not td.enabled():
        return Envelope(
            data=TokendanceStatus(
                enabled=False,
                key=TokendanceKeyView(),
                usage=TokendanceUsageView(),
                claim=TokendanceClaimState(),
            )
        )
    record = store.tokendance_key(account.accountId)
    usage = None
    key_plain = ""
    if record is not None and record.status == "active":
        try:
            key = secretbox.decrypt(record.keyEnc)
            # 本期决定明文下发：只在本人 status 里回传，不写日志/审计。
            key_plain = key
        except ValueError:
            key = ""
        if key:
            try:
                usage = _refresh_usage(account.accountId, key)
            except ApiError:
                usage = store.tokendance_usage(account.accountId, USAGE_WINDOW)
                # 刷新可能把 Key 标成了 invalid，重读一次让页面拿到最新状态
                record = store.tokendance_key(account.accountId) or record
    return Envelope(
        data=TokendanceStatus(
            enabled=True,
            key=_key_view(record),
            usage=_usage_view(usage),
            claim=_claim_state(account.accountId),
            keyPlain=key_plain,
        )
    )


@router.post(
    "/tokendance/authorize",
    response_model=Envelope[TokendanceAuthOut],
    summary="发起观猹授权：返回授权链接（回调 / 粘码两种模式）",
)
def authorize(
    account: AccountDep,
    mode: str = Query(default="auto", pattern="^(auto|callback|headless)$"),
) -> Envelope[TokendanceAuthOut]:
    _guard_enabled()
    import os

    existing = _active_key(account.accountId)
    if existing is not None:
        # 已绑定就不再生成授权链接，前端拿这个视图直接刷新当前状态。
        return Envelope(
            data=TokendanceAuthOut(alreadyBound=True, key=_key_view(existing))
        )
    _, state = _make_state(account.accountId)
    payload = json.loads(secretbox.decrypt(state))
    challenge = td.challenge_for(str(payload["v"]))
    callback = os.getenv("VIBE_TOKENDANCE_CALLBACK", "").strip()
    use_callback = mode == "callback" or (mode == "auto" and callback.startswith("https://"))
    auth = td.auth_url(
        challenge=challenge,
        callback_url=callback if use_callback else None,
        key_name=f"LinkGen 2026 Vibe · {account.nickname}"[:80],
    )
    return Envelope(
        data=TokendanceAuthOut(
            authUrl=auth,
            state=state,
            mode="callback" if use_callback else "headless",
        )
    )


@router.post(
    "/tokendance/bind",
    response_model=Envelope[TokendanceKeyView],
    summary="用授权码完成绑定（无回调时用户手动粘贴）",
)
def bind(body: TokendanceBindIn, account: AccountDep) -> Envelope[TokendanceKeyView]:
    _guard_enabled()
    existing = _active_key(account.accountId)
    if existing is not None:
        # 已有 active Key：不覆盖、不再 _bind()，直接回当前视图。
        return Envelope(data=_key_view(existing))
    verifier = ""
    if body.state:
        _, verifier = _read_state(body.state, expect_account=account.accountId)
    if not verifier:
        raise invalid("缺少授权上下文，请从授权页重新发起", "TOKENDANCE_STATE")
    record = _bind(account.accountId, body.code.strip(), verifier)
    return Envelope(data=_key_view(record))


@router.get(
    "/tokendance/callback",
    summary="观猹授权回调（浏览器跳转，无 Bearer）",
)
def callback(
    code: str = Query(min_length=8, max_length=512),
    state: str = Query(min_length=8, max_length=2048),
    error: str | None = Query(default=None),
) -> Any:
    web = _web_base()
    if error:
        target = f"{web}/#/me?tokendance=denied" if web else None
        return RedirectResponse(target) if target else Envelope(data={"ok": False, "error": error})
    account_id, verifier = _read_state(state)
    if _active_key(account_id) is not None:
        # 已绑定：回调不再覆盖现有 Key，按成功回跳。
        return RedirectResponse(f"{web}/#/me?tokendance=ok") if web else Envelope(data={"ok": True})
    try:
        _bind(account_id, code.strip(), verifier)
    except ApiError as exc:
        if not web:
            raise
        return RedirectResponse(f"{web}/#/me?tokendance=fail&code={exc.code}")
    if not web:
        return Envelope(data={"ok": True})
    return RedirectResponse(f"{web}/#/me?tokendance=ok")


@router.post(
    "/tokendance/claim",
    response_model=Envelope[TokendanceClaimResult],
    summary="领取 ¥58：取出码池里的一枚，用本人 Key 服务端代兑",
)
def claim(account: AccountDep, ctx: CtxDep) -> Envelope[TokendanceClaimResult]:
    _guard_enabled()
    # 领码会打远端代兑：本地先按人限流，别让一个人把上游「同用户 1 秒 1 次」撞满
    limiter.hit("tokendance", account_id=account.accountId, ip_hash=ctx.ipHash)
    if not _has_live_key(account.accountId):
        raise forbidden("先在个人中心绑定你的观猹 Key，再来领这笔额度")
    existing = store.code_of_account(account.accountId)
    if existing is not None and existing.status == "redeemed":
        raise conflict("已经领过了", "TOKENDANCE_ALREADY_CLAIMED")
    if existing is not None and existing.status in {"claimed", "pending"}:
        raise conflict("上一次领取还在处理中，请稍后刷新", "TOKENDANCE_PENDING")

    key, record = _plain_key(account.accountId)
    _ensure_user_id(account.accountId, key, record)
    # 运营停发的批次不进候选：某批码出问题或已在别的渠道发过，后台一键停，不用改库
    paused = sorted(codebatches.closed())
    face = _claim_face_value()
    code = store.claim_redemption_code(
        account.accountId, face_value=face, exclude_batches=paused or None
    )
    if code is None:
        # 并发下两个请求可能都过了前面的预检，只有一个能拿到码；另一个要报「已领过」
        # 而不是「发完了」，否则用户会以为是自己没抢到
        if store.code_of_account(account.accountId) is not None:
            raise conflict("已经领过了", "TOKENDANCE_ALREADY_CLAIMED")
        if paused:
            raise conflict(
                "当前批次已暂停发放，请联系运营补一枚", "TOKENDANCE_NO_CODE"
            )
        if face is not None:
            raise conflict(
                f"当前没有 ¥{face} 的码了，请联系运营补码", "TOKENDANCE_NO_CODE"
            )
        raise conflict("这一批已经发完，请联系运营补码", "TOKENDANCE_NO_CODE")

    try:
        credits = td.redeem(key, code.code)
    except td.TokendanceError as exc:
        if exc.kind == "bad_request":
            store.mark_redemption_code(code.code, "invalid", note=exc.message)
            raise conflict(
                "这枚兑换码无效或已被使用，请联系运营换一枚", "TOKENDANCE_CODE_INVALID"
            ) from exc
        # 网络/5xx：结果未知，绝不重试；落 pending 等人工对账
        store.mark_redemption_code(code.code, "pending", note=f"{exc.kind}: {exc.message}")
        raise ApiError(
            "TOKENDANCE_PENDING", "兑换结果未确认，请勿重复点击，稍后会自动对账", 409
        ) from exc

    if credits <= 0:
        store.mark_redemption_code(code.code, "pending", note="返回 credits=0")
        raise ApiError("TOKENDANCE_PENDING", "兑换结果未确认，稍后会自动对账", 409)

    store.mark_redemption_code(code.code, "redeemed", credits=credits)
    _audit(
        "tokendance.claim",
        account.accountId,
        secretbox.mask(key),
        f"代兑成功 {credits} 微元（{code.code[:4]}…{code.code[-4:]}）",
    )

    balance = record.balance or 0
    try:
        snapshot = td.balance(key)
        balance = snapshot["balance"]
        store.touch_tokendance_balance(
            account.accountId,
            balance=snapshot["balance"],
            credits=snapshot["credits"],
            credits_used=snapshot["creditsUsed"],
            checked_at=iso(now()),
        )
    except (td.TokendanceError, AttributeError):
        balance = balance + credits

    yuan = round(credits / td.MICRO_PER_YUAN, 2)
    return Envelope(
        data=TokendanceClaimResult(
            credits=yuan,
            balance=round(balance / td.MICRO_PER_YUAN, 2),
            message=f"已到账 ¥{yuan:.2f}，钱已经进你自己的观猹账户",
        )
    )


@router.delete(
    "/tokendance/key",
    response_model=Envelope[TokendanceKeyView],
    summary="解绑观猹 Key（只删本地密文，官方没有吊销接口）",
)
def unbind(account: AccountDep) -> Envelope[TokendanceKeyView]:
    store.drop_tokendance_key(account.accountId)
    _audit("tokendance.unbind", account.accountId, "-", "解绑观猹 Key")
    return Envelope(data=TokendanceKeyView())


def _pay_session(session: dict[str, Any]) -> TokendancePaySession:
    return TokendancePaySession(
        id=str(session.get("id") or ""),
        amount=int(session.get("amount") or 0),
        status=str(session.get("status") or "pending"),
        paymentUrl=session.get("paymentUrl"),
        alipayUrl=session.get("alipayUrl"),
        expiredAt=session.get("expiredAt"),
        createdAt=session.get("createdAt"),
        paidAt=session.get("paidAt"),
    )


@router.post(
    "/tokendance/pay",
    response_model=Envelope[TokendancePaySession],
    summary="给自己的观猹账户充值（钱由用户直接付给观猹，不经我们）",
)
def create_pay(
    body: TokendancePayIn, account: AccountDep, ctx: CtxDep
) -> Envelope[TokendancePaySession]:
    """¥58 花完后站内直接续，不用跳去观猹控制台。

    资金流是「用户 → 观猹」，我们只代为创建会话、透传收款码，
    所以不碰钱、不需要商户资质。
    """
    _guard_enabled()
    limiter.hit("tokendance", account_id=account.accountId, ip_hash=ctx.ipHash)
    key, _record = _plain_key(account.accountId)
    try:
        session = td.create_payment_session(key, body.amount)
    except td.TokendanceError as exc:
        raise _as_error(exc) from exc
    view = _pay_session(session)
    # 落到本地：用户关掉页面之后，这单到底付没付还能查得到、对得上
    store.put_tokendance_payment(
        TokendancePaymentRecord(
            sessionId=view.id,
            accountId=account.accountId,
            amount=view.amount,
            status=view.status,
            createdAt=iso(now()),
            checkedAt=iso(now()),
            paidAt=None,
            polls=0,
            note=None,
        )
    )
    _audit(
        "tokendance.pay.create",
        account.accountId,
        view.id[:12],
        f"创建充值会话 {view.amount} 元（状态 {view.status}）",
    )
    return Envelope(data=view)


@router.get(
    "/tokendance/pay/{sessionId}",
    response_model=Envelope[TokendancePaySession],
    summary="查询充值会话状态（paid 才算成功，以它为准，不以跳出支付宝为准）",
)
def pay_status(
    sessionId: str, account: AccountDep, ctx: CtxDep
) -> Envelope[TokendancePaySession]:
    _guard_enabled()
    if not sessionId or len(sessionId) > 128:
        raise invalid("充值会话不存在")
    limiter.hit("tokendance", account_id=account.accountId, ip_hash=ctx.ipHash)
    # 归属校验：会话 id 只在创建它的账号下可见。早先直接拿 id 去问上游，
    # 只有上游自己也校验归属才拦得住；拦不住的话 `_remember_payment` 会把
    # 那条记录的作者改成本人，充值的账就对不上了。
    known = store.tokendance_payment(sessionId)
    if known is not None and known.accountId != account.accountId:
        raise not_found("充值会话不存在")
    key, _record = _plain_key(account.accountId)
    try:
        session = td.payment_status(key, sessionId)
    except td.TokendanceError as exc:
        raise _as_error(exc) from exc
    if session.get("status") == "paid":
        # 到账了顺手刷一次余额，用户不用等 30 分钟的定时任务
        try:
            snapshot = td.balance(key)
            store.touch_tokendance_balance(
                account.accountId,
                balance=snapshot["balance"],
                credits=snapshot["credits"],
                credits_used=snapshot["creditsUsed"],
                checked_at=iso(now()),
            )
        except (td.TokendanceError, AttributeError):
            pass
    view = _pay_session(session)
    _remember_payment(account.accountId, view)
    return Envelope(data=view)


def _remember_payment(account_id: str, view: TokendancePaySession) -> None:
    """把一次状态查询的结果落库。已有记录按 session 更新，没有就补一行。"""
    existing = store.tokendance_payment(view.id)
    paid_at = None
    if view.status == "paid":
        # 观猹给的 paidAt 是秒级时间戳；转成本地 ISO，后台按时间排序/导出才统一
        if view.paidAt:
            from datetime import datetime, timezone

            paid_at = datetime.fromtimestamp(int(view.paidAt), tz=timezone.utc).astimezone().isoformat()
        paid_at = paid_at or iso(now())
    store.put_tokendance_payment(
        TokendancePaymentRecord(
            sessionId=view.id,
            accountId=account_id,
            amount=view.amount,
            status=view.status,
            createdAt=existing.createdAt if existing else iso(now()),
            checkedAt=iso(now()),
            paidAt=paid_at or (existing.paidAt if existing else None),
            polls=(existing.polls if existing else 0) + 1,
            note=existing.note if existing else None,
        )
    )


@router.get(
    "/tokendance/payments",
    response_model=Envelope[TokendancePaymentPage],
    summary="我的观猹充值记录（钱直接付给观猹，这里只记我们发起的会话）",
)
def my_payments(account: AccountDep) -> Envelope[TokendancePaymentPage]:
    rows = store.list_tokendance_payments(account_id=account.accountId, limit=50)
    counts: dict[str, int] = {}
    for row in store.list_tokendance_payments(account_id=account.accountId, limit=1000):
        counts[row.status] = counts.get(row.status, 0) + 1
    return Envelope(
        data=TokendancePaymentPage(
            items=[_payment_row(row) for row in rows],
            total=sum(counts.values()),
            statusCounts=counts,
        )
    )


def _payment_row(row: TokendancePaymentRecord, nickname: str | None = None) -> Any:
    from app.schemas import TokendancePaymentRow as _Row

    return _Row(
        sessionId=row.sessionId,
        accountId=row.accountId,
        nickname=nickname,
        amount=row.amount,
        status=row.status,
        createdAt=row.createdAt,
        checkedAt=row.checkedAt,
        paidAt=row.paidAt,
        polls=row.polls,
        note=row.note,
    )


def _host(url: str | None) -> str:
    host = (urlsplit(str(url or "").strip()).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


@router.post(
    "/works/{workId}/tokendance/check",
    response_model=Envelope[TokendanceCheckOut],
    summary="观猹投稿自检（地址可达 / 同域 / 模型在目录内 / 模型有权限）",
)
def check_work(
    workId: str,
    identity: Annotated[tuple[Any, bool], Depends(current_identity)],
) -> Envelope[TokendanceCheckOut]:
    """作者（或运营）点一下，逐项告诉作者「哪里不对」。

    为什么不在投稿时同步跑：探第三方站点会拖慢提交，试调模型还要花作者的钱。
    这里只做「按需点一下」，而且试调上限 `max_tokens=1`。
    """
    account, is_admin = identity
    work = store.get_work(workId)
    if work is None:
        raise not_found("作品不存在")
    if not is_admin and work.authorId != account.accountId:
        raise forbidden("只能自检自己的作品")

    items: list[TokendanceCheckItem] = []

    if not work.tokendanceTrack or not work.appUrl:
        items.append(
            TokendanceCheckItem(
                key="track",
                label="已报名观猹赛道",
                ok=False,
                detail="这件作品还没勾选观猹赛道；改稿时补上 App URL 与模型即可",
            )
        )
        return Envelope(data=TokendanceCheckOut(workId=workId, ok=False, items=items))

    items.append(TokendanceCheckItem(key="track", label="已报名观猹赛道", ok=True))

    # 1) 同域：TokenPay 按完整地址归集，演示页和 App 不同域通常意味着地址填错
    same = _host(work.appUrl) == _host(work.demoUrl)
    items.append(
        TokendanceCheckItem(
            key="same_domain",
            label="App URL 与演示地址同域",
            ok=same,
            blocking=False,
            detail=None
            if same
            else f"演示地址在 {_host(work.demoUrl) or '未知域名'}，App URL 在 {_host(work.appUrl)}；"
            "如果这是两个不同站点可以忽略，但消耗只会记在 App URL 上",
        )
    )

    # 2) 地址可达（复用审核用的 SSRF 防护探测）
    probe = linkcheck.check(work.appUrl)
    items.append(
        TokendanceCheckItem(
            key="reachable",
            label="App URL 能打开",
            ok=bool(probe.get("ok")),
            detail=None
            if probe.get("ok")
            else f"探测失败：{probe.get('error') or '站点没有正常响应（需要 2xx/3xx）'}",
        )
    )

    # 3) 模型：目录校验 + 用作者自己的 Key 试调（未绑定就跳过，不阻断）
    record = store.tokendance_key(work.authorId)
    if record is None or record.status != "active":
        items.append(
            TokendanceCheckItem(
                key="model",
                label="模型可用",
                ok=True,
                blocking=False,
                detail="还没绑定观猹 Key，绑定后可以再点一次，我们会用你的 Key 试调一次确认权限",
            )
        )
        return Envelope(
            data=TokendanceCheckOut(
                workId=workId,
                ok=all(item.ok for item in items if item.blocking),
                items=items,
            )
        )

    slug = str(work.modelSlug or "").strip()
    try:
        key = secretbox.decrypt(record.keyEnc)
    except ValueError:
        items.append(
            TokendanceCheckItem(
                key="model",
                label="模型可用",
                ok=False,
                detail="本地 Key 密文解不开（可能是加密密钥变过），请解绑后重新绑定",
            )
        )
        return Envelope(data=TokendanceCheckOut(workId=workId, ok=False, items=items))

    try:
        listed = slug in td.model_ids(key)
        if not listed:
            items.append(
                TokendanceCheckItem(
                    key="model",
                    label="模型名在观猹目录里",
                    ok=False,
                    detail=f"观猹模型目录里没有 `{slug}`，请按控制台里的模型 ID 原样填写",
                )
            )
        else:
            items.append(TokendanceCheckItem(key="model", label="模型名在观猹目录里", ok=True))
            allowed = td.probe_model(key, slug, app_url=work.appUrl)
            items.append(
                TokendanceCheckItem(
                    key="model_allowed",
                    label="你的 Key 有该模型权限",
                    ok=allowed,
                    detail=None
                    if allowed
                    else f"试调返回无权限：请在观猹控制台给这把 Key 开通 `{slug}`，或改用一个有权限的模型",
                )
            )
    except td.TokendanceError as exc:
        # 429 / 网络问题不算作者写错，标成非阻断提示
        items.append(
            TokendanceCheckItem(
                key="model",
                label="模型可用",
                ok=True,
                blocking=False,
                detail=f"暂时没法向观猹确认（{exc.message}），稍后再点一次",
            )
        )

    return Envelope(
        data=TokendanceCheckOut(
            workId=workId,
            ok=all(item.ok for item in items if item.blocking),
            items=items,
        )
    )
