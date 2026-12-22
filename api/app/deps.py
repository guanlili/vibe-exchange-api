"""公共依赖：活动校验、身份、幂等键、请求上下文。

身份解析顺序（生产）：
1. 活动签发的签名 token（`v1.<payload>.<sig>`）→ 验签、校验过期、取 accountId
2. 主站接入后：先验主站 ticket 再签发活动 token，本层不动
3. `dev:<accountId>` / `demo` 只在非生产且 `VIBE_ALLOW_DEV_TOKENS` 打开时可用，
   否则任何人都能改字符串冒充别人投票。生产启动会打告警并拒绝这类 token。
"""

from __future__ import annotations

import hashlib
from typing import Annotated, Literal

from fastapi import Depends, Header, Path
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from app.config import EVENT_ID_ALIASES
from app.errors import ApiError, forbidden, need_login, not_found
from app.models import AccountRecord
from app.schemas import ErrorEnvelope
from app.security import tokens
from app.security.context import CtxDep
from app.store import store

API_PREFIX = "/api/v1/events/{eventId}"

# 所有路由共用同一套错误响应声明：前端只认 { error: { code, message } }
ERROR_RESPONSES: dict[int | str, dict] = {
    400: {"model": ErrorEnvelope, "description": "参数或业务规则不通过"},
    401: {"model": ErrorEnvelope, "description": "未登录或登录态失效"},
    403: {"model": ErrorEnvelope, "description": "无权限"},
    404: {"model": ErrorEnvelope, "description": "资源不存在"},
    409: {"model": ErrorEnvelope, "description": "状态冲突（重复投票、锁仓、已收盘等）"},
    422: {"model": ErrorEnvelope, "description": "参数结构不合法（已统一包装，不使用默认 422）"},
    429: {"model": ErrorEnvelope, "description": "操作过于频繁，按 Retry-After 退避"},
}

DEMO_ACCOUNT_ID = "demo-investor"
ADMIN_ACCOUNT_ID = "admin"

bearer_scheme = HTTPBearer(
    auto_error=False, description="活动会话 token（v1.<payload>.<sig>）；开发环境兼容 dev:<accountId>"
)


def require_event(eventId: str = Path(description="活动 id，vibe-2026")) -> str:
    if eventId not in EVENT_ID_ALIASES:
        raise not_found("活动不存在")
    return eventId


def _resolve(token: str, ctx) -> tuple[AccountRecord, bool]:
    if not token:
        raise need_login()

    if token in {"demo"} or token.startswith("dev:"):
        if not tokens.dev_tokens_allowed():
            raise forbidden("开发用身份已关闭，请用活动会话 token")
        account_id = DEMO_ACCOUNT_ID if token == "demo" else token[4:].strip()
        if not account_id:
            raise need_login()
        account = store.account(
            account_id, None, device_id=ctx.deviceId, ip_hash=ctx.ipHash
        )
        return account, account_id == ADMIN_ACCOUNT_ID

    payload = tokens.verify(token)
    account_id = str(payload["sub"])
    account = store.account(account_id, None, device_id=ctx.deviceId, ip_hash=ctx.ipHash)
    # 改过密码的账号，改之前的令牌一律作废：令牌是无状态的，不校验这一条，
    # 令牌被人拿走后再改密码也拦不住（12 小时内照样能投票）。
    stamp = store.password_stamp(account_id)
    if stamp:
        expected = hashlib.sha256(stamp.encode()).hexdigest()[:12]
        if payload.get("pwd") != expected:
            raise ApiError("NEED_LOGIN", "密码已修改，请重新登录", 401)
    is_admin = bool(payload.get("adm"))
    if is_admin:
        # 与 `current_admin` 同一口径：密钥为空只关兜底登录，不废账号令牌
        expected = tokens.admin_kid()
        if expected and payload.get("adm_kid") != expected:
            raise forbidden("后台令牌已失效（后台升级或运营密钥已轮换），请重新登录")
        # 账号令牌：每次请求回查这一行。停用/删除账号即刻失效，
        # 不用等 12 小时令牌过期，也不依赖黑名单。
        admin_id = payload.get("adm_aid")
        if admin_id:
            row = store.admin_by_id(str(admin_id))
            if row is None or row.status != "active":
                raise forbidden("后台账号已停用或不存在，请联系超级管理员")
            account = account.model_copy(update={"nickname": f"admin/{row.name}"})
    name = payload.get("adm_name")
    if is_admin and isinstance(name, str) and name.strip():
        # 后台令牌由多人共用一个密钥，署名挂在昵称上（统一前缀 admin/），_audit 直接读
        account = account.model_copy(update={"nickname": f"admin/{name.strip()}"})
    return account, is_admin


def current_identity(
    ctx: CtxDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)] = None,
) -> tuple[AccountRecord, bool]:
    token = credentials.credentials.strip() if credentials else ""
    return _resolve(token, ctx)


def current_account(
    identity: Annotated[tuple[AccountRecord, bool], Depends(current_identity)],
) -> AccountRecord:
    return identity[0]


def optional_identity(
    ctx: CtxDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)] = None,
) -> tuple[AccountRecord | None, bool]:
    """可选登录：没带令牌或令牌失效都当匿名，不抛 401。

    给「公开接口但要按身份多给一点」的场景用（作品详情：listed 谁都能看，
    待审/驳回只给作者本人和运营）。令牌坏掉按匿名处理，别让一个过期 token
    把本来能看的公开内容也挡了。
    """
    token = credentials.credentials.strip() if credentials else ""
    if not token:
        return None, False
    try:
        return _resolve(token, ctx)
    except ApiError:
        return None, False


def admin_account(
    identity: Annotated[tuple[AccountRecord, bool], Depends(current_identity)],
) -> AccountRecord:
    account, is_admin = identity
    if not is_admin:
        raise forbidden("需要运营后台权限")
    return account


def idempotency_key(
    value: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> str | None:
    return value.strip() if value and value.strip() else None


def scoped_idempotency_key(account_id: str, key: str | None) -> str | None:
    """把幂等键收敛到账号作用域。

    早先 `event_idempotency` 的主键就是客户端传来的裸 key，跨用户共享：
    A 用某个 key 投了 w-001，B 用同一个 key 投 w-002，会直接命中 A 的缓存结果——
    既把 A 的余额与持仓回给 B，又让 B 这一票静默落空（钱没扣、票没记）。
    现在拼上账号再哈希，不同账号的同名 key 互不影响，同一账号的重试照样幂等。
    """
    if not key:
        return None
    return hashlib.sha256(f"{account_id}:{key}".encode()).hexdigest()[:48]


class AdminActor(BaseModel):
    """当前后台操作人。`via=secret` 是超管用运营密钥兜底登录，没有账号行。"""

    id: str | None = None
    name: str = ""
    role: Literal["owner", "ops"] = "ops"
    via: Literal["account", "secret"] = "secret"

    @property
    def is_owner(self) -> bool:
        return self.role == "owner"


def current_admin(
    ctx: CtxDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)] = None,
) -> AdminActor:
    """解析后台令牌里的「是谁、什么角色」，鉴权口径与 `_resolve` 保持一致。"""
    token = credentials.credentials.strip() if credentials else ""
    if not token:
        raise need_login()
    # 开发身份：`dev:admin` 仍然当超管用（开发和单测的唯一捷径），
    # 生产环境 `dev_tokens_allowed()` 为 False，这里根本走不到。
    if token in {"demo"} or token.startswith("dev:"):
        if not tokens.dev_tokens_allowed():
            raise forbidden("开发用身份已关闭")
        dev_id = DEMO_ACCOUNT_ID if token == "demo" else token[4:].strip()
        if dev_id != ADMIN_ACCOUNT_ID:
            raise forbidden("需要运营后台权限")
        return AdminActor(id=None, name="开发管理员", role="owner", via="secret")
    payload = tokens.verify(token)
    if not payload.get("adm"):
        raise forbidden("需要运营后台权限")
    expected = tokens.admin_kid()
    # 密钥为空时只代表「关掉了运营密钥兜底登录」，不该顺带把账号令牌一起废掉：
    # 早先是 `not expected or ...`，于是把 .env 里的密钥删掉重启，超管账号也会
    # 立刻全部 403，后台彻底进不去。现在只在密钥存在时做指纹比对。
    if expected and payload.get("adm_kid") != expected:
        raise forbidden("后台令牌已失效（后台升级或运营密钥已轮换），请重新登录")
    role = str(payload.get("adm_role") or "owner")
    if role not in {"owner", "ops"}:
        role = "ops"
    admin_id = payload.get("adm_aid")
    if admin_id:
        row = store.admin_by_id(str(admin_id))
        if row is None or row.status != "active":
            raise forbidden("后台账号已停用或不存在，请联系超级管理员")
        return AdminActor(id=row.id, name=row.name, role=row.role, via="account")
    name = str(payload.get("adm_name") or "").strip() or "运营密钥"
    return AdminActor(id=None, name=name, role=role, via="secret")


def require_owner(actor: Annotated[AdminActor, Depends(current_admin)]) -> AdminActor:
    if not actor.is_owner:
        raise forbidden("该操作仅超级管理员可用")
    return actor


AccountDep = Annotated[AccountRecord, Depends(current_account)]
AdminDep = Annotated[AccountRecord, Depends(admin_account)]
AdminActorDep = Annotated[AdminActor, Depends(current_admin)]
OwnerDep = Annotated[AdminActor, Depends(require_owner)]
IdempotencyDep = Annotated[str | None, Depends(idempotency_key)]
