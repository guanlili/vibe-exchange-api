"""接口出入参模型。这里是前端类型的唯一来源：FastAPI 会据此生成 /openapi.json。

约定：
- 所有成功响应包一层 { "data": ... }（Envelope）
- 所有错误响应 { "error": { "code", "message" } }
- 公开接口不返回票数、金额、驳回原因；这些只在后台接口出现
"""

from __future__ import annotations

from datetime import datetime
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, Field

from app.trace import current_request_id

T = TypeVar("T")

WorkStatus = Literal["pending", "listed", "rejected", "halted"]
# 公开视图只暴露这三种：halted/rejected 对外统一说成 paused（停牌复核中），
# 既不吐驳回原因，也和前端 Work.tsx 里已有的 "paused" 分支对上。
PublicWorkStatus = Literal["pending", "listed", "paused"]
Phase = Literal["before_open", "voting", "locked", "closed"]


class Envelope(BaseModel, Generic[T]):
    data: T
    # 前端契约要求每条成功响应都带，用来串联日志
    requestId: str = Field(default_factory=current_request_id)


class ErrorDetail(BaseModel):
    code: str
    message: str
    # 合作方（观猹）给的修复引导；本系统自己的错误不带
    recovery: str | None = None


class ErrorEnvelope(BaseModel):
    error: ErrorDetail


# —— 作品 ——


class Work(BaseModel):
    workId: str
    number: str
    title: str
    description: str = ""
    category: str
    coverUrl: str | None = None
    demoUrl: str
    videoUrl: str | None = None
    tokenPay: bool = False
    # 观猹专项赛道：参评作品才带模型名，appUrl 属作者内部信息不进公开作品
    tokendanceTrack: bool = False
    modelSlug: str | None = None
    author: str
    authorId: str
    avatarUrl: str | None = None
    status: PublicWorkStatus
    createdAt: str | None = None


class WorkAdmin(Work):
    appUrl: str | None = Field(default=None, description="TokenPay 归因地址，仅后台可见")
    rejectReason: str | None = None
    haltedReason: str | None = None


class WorkPage(BaseModel):
    items: list[Work]
    total: int
    nextCursor: str | None = None


class CreateWorkResult(BaseModel):
    workId: str
    number: str
    status: PublicWorkStatus


class EditWorkResult(BaseModel):
    workId: str
    status: PublicWorkStatus


class SubmitWorkRequest(BaseModel):
    title: str = ""
    description: str = ""
    category: str = "其他"
    coverUrl: str | None = None
    demoUrl: str = ""
    videoUrl: str | None = None
    tokenPay: bool = False
    # 观猹专项奖（可选）：参评必填 appUrl + 模型，appUrl 登记后不可改
    tokendanceTrack: bool = False
    appUrl: str | None = None
    modelSlug: str | None = None


class EditWorkRequest(BaseModel):
    title: str | None = None
    description: str | None = None
    category: str | None = None
    coverUrl: str | None = None
    demoUrl: str | None = None
    videoUrl: str | None = None
    tokenPay: bool | None = None
    tokendanceTrack: bool | None = None
    appUrl: str | None = None
    modelSlug: str | None = None


# —— 行情 ——


class Market(BaseModel):
    listed: int
    headline: str
    asOf: str
    categories: list[str]
    phase: Phase


class FeedItem(BaseModel):
    workId: str
    title: str
    number: str
    nickname: str
    avatarUrl: str | None = None
    createdAt: str


class Feed(BaseModel):
    items: list[FeedItem]


class RankedRow(BaseModel):
    rank: int
    workId: str
    number: str
    title: str
    # 下面三个是后端自用的附加信息，公开页不显示票数与金额
    category: str | None = None
    author: str | None = None
    votes: int | None = None


class InvestorRow(BaseModel):
    rank: int
    nickname: str
    avatarUrl: str | None = None
    # 前端列叫 score；活动规则里没有「眼光分」，暂用它表示已支持作品数
    score: int
    accountId: str | None = None
    investedWorks: int | None = None
    balance: int | None = None


class ReviewRow(BaseModel):
    reviewId: str
    workId: str
    title: str
    number: str
    nickname: str
    avatarUrl: str | None = None
    comment: str
    createdAt: str


class RankingReview(BaseModel):
    """榜单里的评语区，只带展示字段，不带审核状态。"""

    workId: str
    title: str
    number: str
    nickname: str
    avatarUrl: str | None = None
    comment: str
    createdAt: str


class Rankings(BaseModel):
    asOf: str
    items: list[RankedRow]
    investors: list[InvestorRow]
    reviews: list[RankingReview]
    # 隐藏排名期间为 true，此时 items 恒为空，便于前端和排查
    hidden: bool | None = None
    board: str | None = None


# —— 投票 / 钱包 ——


class Holding(BaseModel):
    workId: str
    amount: int


class InvestRequest(BaseModel):
    amount: float | None = None
    comment: str = ""


class InvestResult(BaseModel):
    balance: int
    investedWorks: int
    diversified: bool
    reallocationsUsed: int
    state: Literal["accepted"] = "accepted"


class Wallet(BaseModel):
    balance: int
    investedWorks: int
    reallocationsUsed: int
    reallocationLimit: int
    holdings: list[Holding] = Field(default_factory=list)


class LedgerEntry(BaseModel):
    ledgerId: str
    kind: str
    label: str = Field(description="中文流水类型")
    delta: int = Field(description="正数入账、负数出账，单位元")
    balanceAfter: int
    workId: str | None = None
    memo: str | None = None
    createdAt: str


class WalletLedger(BaseModel):
    balance: int
    expired: bool = Field(default=False, description="已收盘，未投出的余额作废")
    expiredAmount: int = 0
    items: list[LedgerEntry] = Field(default_factory=list)


class ReallocateRequest(BaseModel):
    fromWorkId: str = ""
    toWorkId: str | None = None
    amount: float | None = None


class CommentRequest(BaseModel):
    comment: str = ""


class ReviewCreated(BaseModel):
    reviewId: str
    status: Literal["published", "hidden"]


class ShareClaimResult(BaseModel):
    granted: int
    todayGranted: int
    dailyLimit: int
    balance: int


class ShareIntentResult(BaseModel):
    """专属邀请链接：每个账号只生成一次，生成后前端按钮置灰。"""

    link: str
    inviteCode: str
    # 首次生成时间；再次调用返回同一个值，`alreadyIssued` 区分「这次新生成」还是「早就有了」
    issuedAt: str
    alreadyIssued: bool = False
    # 好友注册后双方各得几张（张数可在 env 调，前端文案直接用这个值）
    notes: int = 3


class ShareClaimRequest(BaseModel):
    shareId: str = ""


class UploadRequest(BaseModel):
    # 前端传 base64：{ data, type: "image" | "video" }
    data: str = ""
    type: str = "image"


class UploadResult(BaseModel):
    url: str


# —— 会话 ——


class Session(BaseModel):
    token: str
    userId: str
    nickname: str
    balance: int
    # 令牌过期时间（UTC），前端到期前主动续期
    expiresAt: str | None = None
    # 这次注册/进入是靠邀请链接来的，且奖励已入账：前端拿来提示「你和邀请人各得 N 张」
    inviteGranted: int = 0


class RegisterRequest(BaseModel):
    """活动内自建账号。

    两种用法：
    - **正式注册**：带 `email` + `password`，邮箱唯一、密码走 scrypt
    - **游客/联调**：都不带，只给昵称就开号（旧行为，保留给测试与私有化部署）
    """

    email: str = ""
    password: str = ""
    nickname: str = ""
    inviteCode: str = ""
    deviceId: str | None = None


class LoginRequest(BaseModel):
    """邮箱 + 密码登录。"""

    email: str
    password: str


class CredentialsRequest(BaseModel):
    """给当前账号设置/修改邮箱密码（游客号升格成正式账号也走这里）。"""

    email: str
    password: str


class CredentialsView(BaseModel):
    """当前账号的登录凭据状态，前端据此显示「设置密码」还是「修改密码」。"""

    email: str | None = None
    hasPassword: bool = False
    passwordUpdatedAt: str | None = None


class ForgotPasswordRequest(BaseModel):
    """找回密码第一步：给邮箱发验证码。"""

    email: str


class ResetPasswordRequest(BaseModel):
    """找回密码第二步：邮箱 + 验证码 + 新密码。"""

    email: str
    code: str
    password: str


class PasswordResetSent(BaseModel):
    """有没有发出去。**不区分邮箱是否注册过**，避免被拿来枚举账号。"""

    sent: bool = True
    expiresInMinutes: int = 15


class MailStatus(BaseModel):
    """后台「邮件」面板用：发信通道是否就绪。"""

    enabled: bool = False
    mocked: bool = False
    sender: str = ""
    reason: str = ""


class MailTestRequest(BaseModel):
    to: str


class MailTestResult(BaseModel):
    ok: bool = True
    messageId: str | None = None
    message: str = ""


class SsoLoginRequest(BaseModel):
    """主站统一登录票据。开发期接受 `mock:<主站id>:<昵称>`。"""

    ticket: str = ""


class BindRequest(BaseModel):
    ticket: str = ""


class UserProfile(BaseModel):
    """我们自己的用户视图：身份、钱包、行为统计一次给全，前端「我的」直接用。"""

    accountId: str
    nickname: str
    avatarUrl: str | None = None
    source: Literal["sso", "local", "dev"]
    status: Literal["active", "frozen"]
    balance: int
    riskFlags: list[str]
    # 身份绑定来源，只暴露 provider，不暴露外部 id
    identities: list[str]
    createdAt: str
    lastSeenAt: str | None = None
    investedWorks: int
    votesCast: int
    notesSpent: int
    reviewsWritten: int
    sharesClaimed: int
    worksSubmitted: int


class UserRow(BaseModel):
    """后台用户行。`identity` 是**按行为派生**的标签，不是账号角色：

    有作品=创作者、有投票=投资人、两者都有=双身份、都没有=旁观。
    同一个人既能投稿又能投票，所以不做互斥的角色，只做展示与筛选。
    """

    accountId: str
    nickname: str
    source: Literal["sso", "local", "dev"]
    status: Literal["active", "frozen"]
    balance: int
    investedWorks: int
    votesCast: int
    worksSubmitted: int = 0
    identity: Literal["creator", "investor", "both", "newcomer"] = "newcomer"
    riskFlags: list[str]
    deviceId: str | None = None
    createdAt: str
    lastSeenAt: str | None = None


class UserPage(BaseModel):
    items: list[UserRow]
    total: int


class UserEventRow(BaseModel):
    """行为事件流：给数据分析/排查用，不是业务接口。"""

    uid: str
    type: str
    payload: dict[str, object] | None = None
    deviceId: str | None = None
    requestId: str | None = None
    createdAt: str


class UserEventPage(BaseModel):
    items: list[UserEventRow]
    total: int


# —— 风控与审计（后台）——


class AuditRow(BaseModel):
    auditId: str
    action: str
    actorId: str | None = None
    target: str | None = None
    outcome: Literal["ok", "rejected"]
    detail: str | None = None
    ipHash: str | None = None
    deviceId: str | None = None
    requestId: str | None = None
    createdAt: str


class AuditPage(BaseModel):
    items: list[AuditRow]
    total: int


class RiskRow(BaseModel):
    investmentId: str
    accountId: str
    workId: str
    amount: int
    status: Literal["valid", "excluded"]
    flags: list[str]
    ipHash: str | None = None
    deviceId: str | None = None
    createdAt: str


class RiskPage(BaseModel):
    items: list[RiskRow]
    total: int


# —— 收盘 ——


class CreatorAward(BaseModel):
    workId: str
    rank: int
    votes: int
    # 占总奖金池比例
    share: float


class InvestorHit(BaseModel):
    rank: int
    workId: str
    amount: int
    subShare: float


class InvestorAward(BaseModel):
    accountId: str
    share: float
    hits: list[InvestorHit] = Field(default_factory=list)


class SettlementRanked(BaseModel):
    rank: int
    workId: str
    votes: int


class Settlement(BaseModel):
    ranked: list[SettlementRanked] = Field(default_factory=list)
    creators: list[CreatorAward] = Field(default_factory=list)
    investors: list[InvestorAward] = Field(default_factory=list)
    # 校验用：应等于 0.7
    creatorTotal: float = 0.0
    # 校验用：应等于 0.3（Top5 无人持有时为 0，剩余部分按合作方口径处理）
    investorTotal: float = 0.0


class AwardWork(BaseModel):
    workId: str
    title: str
    number: str


class AwardItem(BaseModel):
    """放榜后前端直接渲染的一行：奖项名 + 获奖人 + 作品 + 说明。"""

    prize: str
    nickname: str
    work: AwardWork | None = None
    detail: str | None = None


class Awards(BaseModel):
    published: bool
    items: list[AwardItem]


class InvestorReport(BaseModel):
    investedWorks: int
    inviteCode: str
    link: str
    # 邀请链接首次生成时间：有值就说明「生成过」，前端按钮置灰；null 表示还没生成
    linkIssuedAt: str | None = None
    # 已经通过这个链接注册进来的人数（双向各发 notes 张）
    invitedCount: int = 0


class MyWork(BaseModel):
    """我的作品：含审核状态与驳回原因，仅本人可见。"""

    workId: str
    number: str
    title: str
    category: str
    status: PublicWorkStatus
    reviewStatus: str = Field(description="后台原始状态：pending/listed/rejected/halted")
    rejectReason: str | None = None
    haltedReason: str | None = None
    investors: int = 0
    createdAt: str
    coverUrl: str | None = None
    # 观猹赛道：决定「我的作品」里要不要给自检入口
    tokendanceTrack: bool = False
    appUrl: str | None = None
    modelSlug: str | None = None


class WorkReport(BaseModel):
    workId: str
    number: str
    title: str
    investors: int
    # 我在这件作品上的投票笔数（不含票数）
    mine: int


# —— 后台 ——


class RankSnapshotMeta(BaseModel):
    """快照索引：只回哪一天、什么时候打的、当时什么阶段。"""

    day: str
    takenAt: str
    phase: str


class RankSnapshotPage(BaseModel):
    items: list[RankSnapshotMeta]
    total: int


class RankSnapshotTaken(BaseModel):
    day: str
    takenAt: str
    phase: str
    listed: int
    participants: int
    works: int


class AdminLoginRequest(BaseModel):
    secret: str = Field(min_length=1, description="服务端 VIBE_ADMIN_SECRET 配置的运营密钥")
    name: str | None = Field(
        default=None, max_length=24, description="运营署名（可选），写进审计，多人共用密钥时能分清是谁"
    )


class AdminPasswordLogin(BaseModel):
    email: str = Field(min_length=3, max_length=190, description="后台账号邮箱")
    password: str = Field(min_length=1, max_length=128, description="后台账号密码")


class AdminPasswordChange(BaseModel):
    oldPassword: str = Field(min_length=1, max_length=128)
    newPassword: str = Field(min_length=8, max_length=128)


class AdminAccountOut(BaseModel):
    id: str
    email: str
    name: str
    role: str = Field(description="owner=超级管理员，ops=运营")
    status: str = Field(description="active=在用，disabled=已停用")
    createdAt: str
    lastLoginAt: str | None = None
    createdBy: str | None = None


class AdminAccountList(BaseModel):
    items: list[AdminAccountOut]


class AdminAccountCreate(BaseModel):
    email: str = Field(max_length=190)
    name: str = Field(min_length=1, max_length=24, description="显示名，进审计")
    password: str = Field(min_length=8, max_length=128)
    role: str = Field(default="ops", pattern="^(owner|ops)$")


class AdminAccountPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=24)
    email: str | None = Field(default=None, min_length=3, max_length=190)
    role: str | None = Field(default=None, pattern="^(owner|ops)$")
    status: str | None = Field(default=None, pattern="^(active|disabled)$")
    password: str | None = Field(default=None, min_length=8, max_length=128)


class AdminMe(BaseModel):
    id: str | None = Field(default=None, description="后台账号 id；用运营密钥登录时为空")
    name: str
    role: str = Field(description="owner=超级管理员，ops=运营")
    via: str = Field(description="account=账号密码登录，secret=运营密钥兜底")


class AdminSession(BaseModel):
    token: str
    expiresAt: str
    actor: str | None = Field(default=None, description="本次会话的运营署名，未填则空")
    accountId: str
    role: str = Field(default="owner", description="owner=超级管理员，ops=运营")


class LinkCheckResult(BaseModel):
    """审核辅助：演示地址可达性探测结果。"""

    url: str
    ok: bool
    status: int | None = None
    latencyMs: int = 0
    error: str = ""


class AdminReviewQueue(BaseModel):
    works: list[WorkAdmin] = Field(default_factory=list)
    reviews: list[ReviewRow] = Field(default_factory=list)


class WorkDecisionRequest(BaseModel):
    approve: bool = False
    reason: str | None = None


class WorkDecisionResult(BaseModel):
    workId: str
    status: WorkStatus


class ModerationRequest(BaseModel):
    action: Literal["hide", "restore"] = "hide"


class ModerationResult(BaseModel):
    reviewId: str
    status: Literal["published", "hidden"]


class AdminWorkPage(BaseModel):
    items: list[WorkAdmin]
    total: int


class TokendanceRow(BaseModel):
    """观猹赛道名单的一行：与甲方对账、评奖都以这份为准。"""

    workId: str
    number: str
    title: str
    author: str
    authorId: str
    appUrl: str = Field(description="归因地址，观猹按它统计调用")
    modelSlug: str | None = Field(description="作品指定模型")
    tokenPay: bool = Field(description="创作者自检的「已接入 TokenPay」")
    status: str = Field(description="作品当前状态，参评作品也可能被停牌")
    createdAt: str = Field(description="报名时间")


class TokendancePage(BaseModel):
    items: list[TokendanceRow]
    total: int
    usageNote: str = Field(description="消耗数据的来源说明：拿不到就写明为什么")


class WorkStatusRequest(BaseModel):
    """运营手动改作品状态：只允许在「上架」和「停牌」之间切。

    驳回走审核接口（要带原因给创作者），这里不重复提供。
    """

    status: Literal["listed", "halted"] = "halted"
    reason: str | None = None


class WorkStatusResult(BaseModel):
    workId: str
    status: WorkStatus
    haltedReason: str | None = None


class AccountStatusRequest(BaseModel):
    status: Literal["active", "frozen"] = "frozen"
    reason: str | None = None


class AccountStatusResult(BaseModel):
    accountId: str
    status: Literal["active", "frozen"]
    balance: int


class EventPatchRequest(BaseModel):
    tradingEnabled: bool | None = None
    awardsPublished: bool | None = None
    headline: str | None = None
    pickOfTheDay: str | None = None


class ExcludeInvestmentRequest(BaseModel):
    reason: str | None = None


class EventWindowOut(BaseModel):
    """活动四个时间点：env 默认值 + 后台覆盖后的实际值。"""

    opensAt: str = Field(description="开盘：此前只能浏览作品")
    reallocateUntil: str = Field(description="锁仓起点：不能再调仓，同时开始隐藏排名")
    closeAt: str = Field(description="截止：投票与改动全部停止，进入结算")
    awardsAt: str = Field(description="放榜：排名公开")
    phase: Phase
    overridden: bool = Field(description="是否有后台覆盖（否则全用 env 默认）")
    defaults: dict[str, str] = Field(description="env 默认的四个时间点，便于一键回滚对比")


class EventWindowPatch(BaseModel):
    """只提交要改的点；显式传 null 表示该点回落到 env 默认值。"""

    opensAt: datetime | None = None
    reallocateUntil: datetime | None = None
    closeAt: datetime | None = None
    awardsAt: datetime | None = None
    reset: bool = Field(default=False, description="为 true 时清掉全部覆盖，四个点全部回落到 env 默认")


class EventParamsOut(BaseModel):
    """发钞与挂牌参数：env 默认 + 后台覆盖后的实际值。"""

    initialNotes: int = Field(description="新用户登录即领张数")
    noteValue: int = Field(description="每次注资金额（算力币），活动期固定不可改")
    shareDailyLimit: int = Field(description="每日分享奖励上限（张）")
    submitUntil: str = Field(description="作品挂牌截止时间")
    overridden: bool = Field(description="是否有后台覆盖")
    defaults: dict[str, str] = Field(description="env 默认值，便于一键回滚对比")


class EventParamsPatch(BaseModel):
    initialNotes: int | None = Field(default=None, ge=0, le=10)
    shareDailyLimit: int | None = Field(default=None, ge=0, le=10)
    submitUntil: datetime | None = None
    reset: bool = Field(default=False, description="为 true 时清掉全部覆盖，回落到 env 默认")


class AutofuseOut(BaseModel):
    """异动自动熔断：开关与四个阈值，后台可调，改完 10 秒内生效。"""

    enabled: bool = Field(description="总开关；关掉后仍记录风控信号，只是不再自动停牌")
    windowMinutes: float = Field(description="观察窗口（分钟）")
    minSamples: int = Field(description="窗口内至少多少票才判断")
    ratio: float = Field(description="可疑票占比达到这个比例才停牌")
    minFlaggedAccounts: int = Field(description="可疑票至少来自多少个不同账号")
    overridden: bool = Field(description="是否有后台覆盖")
    defaults: dict[str, object] = Field(description="默认值，便于一键回滚对比")


class AutofusePatch(BaseModel):
    enabled: bool | None = None
    windowMinutes: float | None = Field(default=None, ge=5, le=120)
    minSamples: int | None = Field(default=None, ge=3, le=100)
    ratio: float | None = Field(default=None, ge=0.1, le=0.95)
    minFlaggedAccounts: int | None = Field(default=None, ge=2, le=20)
    reset: bool = Field(default=False, description="为 true 时清掉覆盖，回落到默认阈值")


IdentityMode = Literal["sso", "local", "both"]


class IdentityOut(BaseModel):
    """登录身份模式：后台可改，改完 10 秒内生效，不用重启。"""

    mode: IdentityMode = Field(description="sso=只认主站 / local=只认活动内注册 / both=都行")
    envDefault: IdentityMode = Field(description="环境变量里的兜底值")
    overridden: bool = Field(description="是否有后台覆盖")
    options: list[str] = Field(description="可选值，给后台下拉框用")


class IdentityPatch(BaseModel):
    mode: IdentityMode | None = None
    reset: bool = Field(default=False, description="为 true 时清掉后台覆盖，回落到环境变量")


class RulesTimelineItem(BaseModel):
    when: str = Field(max_length=40, description="时间范围，如 12.21 – 12.27")
    title: str = Field(max_length=40, description="阶段名")
    detail: str = Field(max_length=400, description="这一阶段发生什么")


class RulesPair(BaseModel):
    key: str = Field(max_length=40, description="条目名，如「同一作品」")
    value: str = Field(max_length=400, description="条目说明")


class RulesCopy(BaseModel):
    """公开规则页文案。后台可改，前端整页按这份渲染。"""

    lead: str = Field(max_length=400, description="首页一句话总纲")
    note: str = Field(max_length=400, description="防刷段的说明")
    timeline: list[RulesTimelineItem] = Field(description="时间线，按展示顺序")
    voting: list[RulesPair] = Field(description="投票规则条目")
    fairPlay: list[RulesPair] = Field(description="防刷与判罚标准条目")
    tokendance: list[RulesPair] = Field(description="观猹专项奖说明条目")
    settlement: list[str] = Field(description="榜单与结算，一条一句")
    privacy: list[str] = Field(description="隐私与数据，一条一句")
    overridden: bool = Field(description="是否有后台覆盖")
    defaults: dict[str, object] = Field(description="代码里的默认文案，便于回滚对比")


class RulesCopyPatch(BaseModel):
    """只提交要改的块；reset=true 全部回落默认。"""

    lead: str | None = Field(default=None, max_length=400)
    note: str | None = Field(default=None, max_length=400)
    timeline: list[RulesTimelineItem] | None = None
    voting: list[RulesPair] | None = None
    fairPlay: list[RulesPair] | None = None
    tokendance: list[RulesPair] | None = None
    settlement: list[str] | None = None
    privacy: list[str] | None = None
    reset: bool = Field(default=False, description="为 true 时清掉覆盖，回落到默认文案")


class LimitsConfigOut(BaseModel):
    """接口限流额度：后台可改，改完 10 秒内生效。窗口固定在代码里，这里只有次数。"""

    limits: dict[str, int] = Field(description="各动作在当前窗口内的允许次数")
    windows: dict[str, int] = Field(description="各动作的窗口秒数（只读，代码固定）")
    overridden: bool = Field(description="是否有后台覆盖")
    defaults: dict[str, int] = Field(description="代码里的默认次数，便于回滚对比")


class LimitsConfigPatch(BaseModel):
    """只提交要改的键；值为 null 表示该键回落到默认。"""

    limits: dict[str, int | None] = Field(
        default_factory=dict, description="键名见 GET 返回的 limits 字段"
    )
    reset: bool = Field(default=False, description="为 true 时全部回落默认")


class AwardsConfigOut(BaseModel):
    """奖池与分配口径：后台可配，结算预览与导出都用这一份。"""

    totalPool: float = Field(description="奖金总额（元）；0 表示还没定，只出比例不换算金额")
    creatorPoolShare: float = Field(description="创作者池占总池比例，投资人池自动拿剩下的")
    creatorWeights: list[float] = Field(description="创作者 Top1–5 相对权重，按总和归一化")
    investorWeights: list[float] = Field(description="投资人 Top1–5 相对权重，按总和归一化")
    overridden: bool = Field(description="是否有后台覆盖")
    defaults: dict[str, object] = Field(description="代码里的默认口径，便于一键回滚对比")


class AwardsConfigPatch(BaseModel):
    """只提交要改的字段；reset=true 全部回落默认。"""

    totalPool: float | None = Field(default=None, ge=0)
    creatorPoolShare: float | None = Field(default=None, gt=0, lt=1)
    creatorWeights: list[float] | None = Field(default=None, description="5 个非负权重")
    investorWeights: list[float] | None = Field(default=None, description="5 个非负权重")
    reset: bool = Field(default=False, description="为 true 时清掉覆盖，回落到默认口径")


class AwardGrantRequest(BaseModel):
    award: str = Field(description="奖项名，如「2026 年度 Vibe 王 Top 1」")
    recipient: str = Field(description="获奖人/作品署名")
    accountId: str | None = None
    workId: str | None = None
    form: Literal["token_pack", "voucher", "cash", "trophy", "other"] = "token_pack"
    credential: str | None = Field(default=None, description="兑换码 / 转账流水号 / 物流单号")
    status: Literal["pending", "sent", "failed"] = "pending"
    note: str | None = None


class AwardGrantPatch(BaseModel):
    status: Literal["pending", "sent", "failed"] | None = None
    credential: str | None = None
    note: str | None = None


class EventConfigOut(BaseModel):
    tradingEnabled: bool
    awardsPublished: bool
    headline: str
    pickOfTheDay: str
    phase: Phase


class Health(BaseModel):
    ok: bool
    eventId: str
    phase: Phase
    version: str


class BroadcastCopy(BaseModel):
    """午间播报文案：运营直接复制到群里的那段话。"""

    day: str
    phase: Phase
    text: str
    stats: dict[str, int]


# —— 观猹（TokenDance） ——
# 金额一律在这里换成「元」再出接口：微元是合作方的存储单位，前端不该看到 9 位数。


class TokendanceKeyView(BaseModel):
    """Key 的**可公开**视图：永远不含明文，只有后四位与状态。"""

    bound: bool = False
    userId: str | None = None
    keyName: str | None = None
    keyMasked: str | None = None
    expiresAt: str | None = None
    status: Literal["active", "invalid"] | None = None
    balance: float | None = None
    credits: float | None = None
    creditsUsed: float | None = None
    checkedAt: str | None = None
    # 额度：quotaLimit 为 None 表示这把 Key 不限量；effectiveRpm 是官方算出的实际限速
    quotaLimit: float | None = None
    quotaPeriod: str | None = None
    effectiveRpm: int | None = None


class TokendanceUsageView(BaseModel):
    window: str = "7d"
    calls: int = 0
    cost: float = 0.0
    # [{model, calls, cost}]
    models: list[dict[str, object]] = []
    # [{appUrl, calls, cost}]，用来让作者发现「地址填错了」
    appUrls: list[dict[str, object]] = []
    lastCallAt: str | None = None
    refreshedAt: str | None = None


class TokendanceClaimState(BaseModel):
    eligible: bool = False
    # why_not / already_redeemed / pending / no_code / not_track
    reason: str | None = None
    credits: float | None = None
    claimedAt: str | None = None
    redeemedAt: str | None = None


class TokendanceStatus(BaseModel):
    enabled: bool
    key: TokendanceKeyView
    usage: TokendanceUsageView
    claim: TokendanceClaimState
    # 本期决定明文下发：只有登录用户读自己的 status 时才有值，绑定到 status 而非 KeyView，
    # 免得 bind/unbind 的响应也带上明文。
    keyPlain: str = ""


class TokendanceAuthOut(BaseModel):
    authUrl: str = ""
    # 无状态 state（含加密后的 code_verifier），回调/粘码时原样带回
    state: str = ""
    mode: Literal["callback", "headless"] = "headless"
    # 已绑定 active Key 时直接返回当前视图，不再生成授权链接
    alreadyBound: bool = False
    key: TokendanceKeyView | None = None


class TokendanceBindIn(BaseModel):
    code: str = Field(min_length=8, max_length=512)
    state: str | None = Field(default=None, max_length=2048)


class TokendancePayIn(BaseModel):
    """给自己的观猹账户充值。官方收 1–100000 的整数元，我们收紧到 1 万，够用且不易手滑。"""

    amount: int = Field(ge=1, le=10000)


class TokendancePaySession(BaseModel):
    id: str
    amount: int
    status: str
    # PC 端渲染成二维码，移动端**不要**打开它（它是聚合码内容，不是网页地址）
    paymentUrl: str | None = None
    # 移动端由用户点击唤起支付宝；缺失就提示改用 PC 扫码
    alipayUrl: str | None = None
    expiredAt: int | None = None
    createdAt: int | None = None
    paidAt: int | None = None


class TokendancePaymentRow(BaseModel):
    """后台充值记录：谁、多少、什么状态、什么时候确认的。"""

    sessionId: str
    accountId: str
    nickname: str | None = None
    amount: int
    status: str
    createdAt: str
    checkedAt: str | None = None
    paidAt: str | None = None
    polls: int = 0
    note: str | None = None


class TokendancePaymentPage(BaseModel):
    items: list[TokendancePaymentRow]
    total: int
    statusCounts: dict[str, int] = Field(default_factory=dict)


class TokendanceClaimResult(BaseModel):
    credits: float
    balance: float
    message: str


class TokendanceCodeRow(BaseModel):
    code: str
    faceValue: int
    batch: str
    status: str
    accountId: str | None = None
    credits: float | None = None
    note: str | None = None
    createdAt: str
    claimedAt: str | None = None
    redeemedAt: str | None = None


class TokendanceCodePage(BaseModel):
    stats: dict[str, int]
    items: list[TokendanceCodeRow]


class TokendanceImportIn(BaseModel):
    """批量导入：一行一个码，支持 `码` 或 `码,面额` 或 `码,面额,批次`。"""

    text: str = Field(min_length=1, max_length=200_000)
    batch: str = Field(default="default", max_length=64)
    # 必填与否由文本决定：行内自带面额时可留空。老默认值 58 遇到过「码其实只有 ¥1」的事故，
    # 所以不再猜，缺面额直接报错。
    faceValue: int | None = Field(default=None, ge=1, le=100_000)


class TokendanceBatchRow(BaseModel):
    batch: str
    faceValueMin: int
    faceValueMax: int
    total: int
    unused: int
    closed: bool


class TokendanceBatchPage(BaseModel):
    items: list[TokendanceBatchRow]
    closed: list[str] = []


class TokendanceBatchPatch(BaseModel):
    status: str = Field(pattern="^(open|closed)$")


class TokendanceImportResult(BaseModel):
    added: int
    duplicate: int
    received: int
    stats: dict[str, int]


class TokendanceUserRow(BaseModel):
    accountId: str
    nickname: str
    email: str | None = None
    bound: bool = False
    userId: str | None = None
    keyStatus: str | None = None
    balance: float | None = None
    calls7d: int = 0
    cost7d: float = 0.0
    # [{appUrl, calls, tokens}]，按 App URL 归集的近 7 天 token 汇总
    appUrls: list[dict[str, object]] = []
    lastCallAt: str | None = None
    checkedAt: str | None = None
    hasTrackWork: bool = False
    # 这位用户最近一件观猹赛道作品，后台据此直接发起自检
    workId: str | None = None
    workTitle: str | None = None


class TokendanceUserPage(BaseModel):
    items: list[TokendanceUserRow]
    total: int
    refreshedAt: str | None = None
    usageNote: str


class TokendanceAppRow(BaseModel):
    """一个调用来源（App URL）在近 7 天的合计消耗。

    `workTitle` 有值说明这个地址和某件参评作品登记的 App URL 对上了；
    没对上多半是作者把地址填错，或者调用不是从参评作品发出的。
    """

    appUrl: str
    calls: int
    cost: float
    accounts: int
    workId: str | None = None
    workTitle: str | None = None
    author: str | None = None


class TokendanceAppPage(BaseModel):
    items: list[TokendanceAppRow]
    refreshedAt: str | None = None
    usageNote: str


class TokendanceCodeResolveIn(BaseModel):
    """运营对账一枚 `pending` 的码：确认到账（redeemed）或确认没到账（void）。"""

    outcome: Literal["redeemed", "void"]
    credits: float | None = Field(default=None, ge=0, le=100000)


class TokendanceRefreshIn(BaseModel):
    """刷新用量快照。`accountId` 留空则批量刷前 `limit` 个已绑定用户。

    官方限流是「同一用户 1 秒 1 次」，所以批量刷新必须串行、有上限；
    同步接口里最多 50 个，再多就分几次点。
    """

    accountId: str | None = Field(default=None, max_length=64)
    limit: int = Field(default=20, ge=1, le=50)


class TokendanceRefreshResult(BaseModel):
    refreshed: int
    failed: int
    skipped: int
    refreshedAt: str


class TokendanceClaimBatchIn(BaseModel):
    """批量代兑 ¥58。`accountId` 留空则遍历已绑定且 Key 有效的账号。

    用每位用户自己绑定的 Key 服务端代兑，路径与用户手动 `/claim` 完全一致；
    串行执行、有上限，失败只记审计不影响后续账号。
    """

    accountId: str | None = Field(default=None, max_length=64)
    # 串行打上游代兑（每人一次网络往返）：一次请求最多 30 个账号，
    # 再多就要靠网关超时了，宁可运营多点几次。
    limit: int = Field(default=10, ge=1, le=30)


class TokendanceClaimBatchResult(BaseModel):
    claimed: int
    failed: int
    skipped: int
    noCode: int
    finishedAt: str


class TokendanceCheckItem(BaseModel):
    """投稿自检的一项。`blocking=False` 只提示不拦（比如演示地址与 App URL 不同域）。"""

    key: str
    label: str
    ok: bool
    detail: str | None = None
    blocking: bool = True


class TokendanceCheckOut(BaseModel):
    workId: str
    ok: bool
    items: list[TokendanceCheckItem]
