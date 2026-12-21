"""存储层记录模型。

字段与 db/schema.sql 一一对应；路由层只通过 Store 读写这些记录，
接真实数据库时替换 store 的实现即可，规则与路由不动。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

WorkStatus = Literal["pending", "listed", "rejected", "halted"]
InvestmentStatus = Literal["valid", "excluded"]
ReviewStatus = Literal["published", "hidden"]


class WorkRecord(BaseModel):
    workId: str
    number: str
    title: str
    description: str = ""
    category: str = "其他"
    coverUrl: str | None = None
    demoUrl: str
    videoUrl: str | None = None
    tokenPay: bool = False
    # 观猹（TokenPay）专项赛道：参评作品才需要这两个字段，
    # appUrl 是 TokenPay 的归因标识（按完整地址匹配），登记后不可修改
    tokendanceTrack: bool = False
    appUrl: str | None = None
    modelSlug: str | None = None
    author: str
    authorId: str
    avatarUrl: str | None = None
    status: WorkStatus = "pending"
    # 只在作者本人与后台可见，公开接口不返回
    rejectReason: str | None = None
    haltedReason: str | None = None
    createdAt: str


class AdminAccountRecord(BaseModel):
    """后台账号（与活动用户完全分开，不进榜单、不占额度）。"""

    id: str
    email: str
    name: str
    role: Literal["owner", "ops"] = "ops"
    status: Literal["active", "disabled"] = "active"
    createdAt: str
    lastLoginAt: str | None = None
    createdBy: str | None = None


class AccountRecord(BaseModel):
    """活动侧用户：**accountId 就是我们自己的 uid**，全站主键。

    主站账号、设备指纹、邀请码都只是挂在它上面的身份绑定（见 UserIdentityRecord），
    所以：登录方式可以换、可以多来源，但用户与我们自己的数据（余额/持仓/行为）不搬家。
    不存密码、不存第三方会话。
    """

    accountId: str
    nickname: str
    avatarUrl: str | None = None
    # 算力币余额（1 算力币 = 1 票；一次注资 100 算力币起）
    balance: int = 0
    reallocationsUsed: int = 0
    createdAt: str
    # 防小号：注册时的设备指纹与 IP 哈希（IP 只存哈希，不留明文）
    deviceId: str | None = None
    ipHash: str | None = None
    # active=正常，frozen=命中风控暂停投票（金额保留，可人工解冻）
    status: Literal["active", "frozen"] = "active"
    riskFlags: list[str] = []
    # 这个用户是怎么来的：主站统一登录 / 活动内注册 / 开发用身份
    source: Literal["sso", "local", "dev"] = "local"
    # 初始 3 张只发一次，合并账号时用这个字段去重
    initialGranted: bool = True
    lastSeenAt: str | None = None


class UserIdentityRecord(BaseModel):
    """外部身份绑定：provider + external_id 唯一指向一个 uid。

    provider 取值：`linkgen`（主站统一登录）、`device`（设备指纹）、`invite`（邀请码归因）。
    """

    uid: str
    provider: str
    externalId: str
    nickname: str | None = None
    createdAt: str
    lastUsedAt: str | None = None


class UserEventRecord(BaseModel):
    """用户行为事件：做数据分析和漏斗用，不参与业务规则。"""

    eventId: str
    uid: str
    type: str
    payload: dict[str, object] | None = None
    ipHash: str | None = None
    deviceId: str | None = None
    userAgent: str | None = None
    requestId: str | None = None
    createdAt: str


class InvestmentRecord(BaseModel):
    investmentId: str
    accountId: str
    workId: str
    # 单位元，必须是 100 的整数倍
    amount: int
    comment: str
    status: InvestmentStatus = "valid"
    excludedReason: str | None = None
    idempotencyKey: str | None = None
    createdAt: str
    # 防作弊：记录当时的来源与命中的可疑信号，结算时可整条剔除
    ipHash: str | None = None
    deviceId: str | None = None
    flags: list[str] = []


class ReviewRecord(BaseModel):
    reviewId: str
    accountId: str
    workId: str
    comment: str
    status: ReviewStatus = "published"
    createdAt: str


class ShareClaimRecord(BaseModel):
    accountId: str
    # 自然日（北京时间）
    day: str
    notes: int = 1
    createdAt: str


class FeedRecord(BaseModel):
    workId: str
    title: str
    number: str
    nickname: str
    avatarUrl: str | None = None
    createdAt: str


class AuditRecord(BaseModel):
    """所有敏感写操作的留痕：谁、在什么环境下、对什么做了什么。"""

    auditId: str
    action: str
    actorId: str | None = None
    target: str | None = None
    outcome: Literal["ok", "rejected"] = "ok"
    detail: str | None = None
    ipHash: str | None = None
    deviceId: str | None = None
    userAgent: str | None = None
    requestId: str | None = None
    createdAt: str


class ShareIntentRecord(BaseModel):
    """分享发钞的一次性凭证：先生成、再核销，防止直接刷接口。"""

    intentId: str
    accountId: str
    createdAt: str
    expiresAt: str
    usedAt: str | None = None


class LedgerRecord(BaseModel):
    """钱包流水一条：谁、什么类型、动了多少、动完余额、关联作品。"""

    ledgerId: str
    uid: str
    kind: str
    delta: int
    balanceAfter: int
    workId: str | None = None
    memo: str | None = None
    createdAt: str


class AwardGrantRecord(BaseModel):
    """发奖台账一条。"""

    grantId: str
    award: str
    accountId: str | None = None
    recipient: str
    workId: str | None = None
    form: str = "token_pack"
    credential: str | None = None
    status: str = "pending"
    note: str | None = None
    createdBy: str | None = None
    createdAt: str
    updatedAt: str


class TokendancePaymentRecord(BaseModel):
    """本地留存的观猹充值会话。`status` 只认观猹侧的返回，不以跳出页面为准。"""

    sessionId: str
    accountId: str
    amount: int
    status: str = "pending"
    createdAt: str
    checkedAt: str | None = None
    paidAt: str | None = None
    polls: int = 0
    note: str | None = None


class TokendanceKeyRecord(BaseModel):
    """活动账号绑定的观猹 Key。

    注意 `keyEnc` 是密文，只在 service 层解密后直接传给客户端；**不要放进任何
    返回给前端的 schema**。
    """

    accountId: str
    keyEnc: str
    keyName: str | None = None
    userId: str | None = None
    expiresAt: str | None = None
    status: Literal["active", "invalid"] = "active"
    balance: int | None = None
    credits: int | None = None
    creditsUsed: int | None = None
    checkedAt: str | None = None
    quotaLimit: int | None = None
    quotaPeriod: str | None = None
    effectiveRpm: int | None = None
    createdAt: str
    updatedAt: str


class RedemptionCodeRecord(BaseModel):
    code: str
    faceValue: int = 58
    batch: str = "default"
    # void = 运营对账确认「没到账」，把这枚码作废并放用户去重新领
    status: Literal["unused", "claimed", "redeemed", "invalid", "pending", "void"] = "unused"
    accountId: str | None = None
    credits: int | None = None
    note: str | None = None
    createdAt: str
    claimedAt: str | None = None
    redeemedAt: str | None = None


class TokendanceUsageRecord(BaseModel):
    accountId: str
    windowKey: str = "7d"
    calls: int = 0
    cost: int = 0
    models: dict[str, dict[str, int]] = {}
    appUrls: dict[str, dict[str, int]] = {}
    lastCallAt: str | None = None
    refreshedAt: str
