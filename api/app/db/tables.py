"""数据库表结构（SQLAlchemy 2.0 声明式）。

设计取舍，写在这里免得后人踩：
1. **时间一律存 ISO 字符串**（`String(40)`）。业务层比较截止时间用的是字符串比较
   （`expiresAt <= iso(now())`），全部写入同一个时区偏移时字典序等价于时间序。
   改成 `TIMESTAMPTZ` 要同步改 `domain/rules.py` 里的比较，别只改一边。
2. **排序用自增 `seq`**，不用时间戳。活动三天里同一秒会发生几十条（连点投票），
   只按时间排会抖动；`seq` 保证「最新在前」稳定。
3. **状态字段用 String + CheckConstraint**，不用数据库 ENUM：ENUM 加值要 ALTER TYPE，
   上线期改口径会很疼。
4. 金额单位是元，`Integer`；票数 = 金额 / 100，不落库。
"""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

WORK_STATUSES = ("pending", "listed", "rejected", "halted")
USER_STATUSES = ("active", "frozen")
SOURCES = ("sso", "local", "dev")
INVESTMENT_STATUSES = ("valid", "excluded")
REVIEW_STATUSES = ("published", "hidden")


class Base(DeclarativeBase):
    pass


def _in(column: str, values: tuple[str, ...]) -> str:
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({joined})"


class UserRow(Base):
    __tablename__ = "event_users"

    uid: Mapped[str] = mapped_column(String(64), primary_key=True)
    nickname: Mapped[str] = mapped_column(String(64))
    avatar_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    balance: Mapped[int] = mapped_column(Integer, default=0)
    reallocations_used: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="active")
    source: Mapped[str] = mapped_column(String(16), default="local")
    initial_granted: Mapped[bool] = mapped_column(Boolean, default=True)
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    ip_hash: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 自建账号：邮箱 + 密码（都用小写归一化）。游客账号这两列是空的，
    # 后面在「我的」里补邮箱密码就升格成正式账号，uid 不变、余额持仓不动。
    email: Mapped[str | None] = mapped_column(String(190), nullable=True)
    # 邀请好友：invite_code 首次需要时生成（8 位，去掉易混字符），全局唯一；
    # invited_by 记「被谁邀请来的」，一个号只能归属一次；invite_link_issued_at 记
    # 邀请链接首次生成时间——链接每个账号只生成一次，生成后前端按钮置灰。
    invite_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    invited_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    invite_link_issued_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    password_updated_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    risk_flags: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[str] = mapped_column(String(40))
    last_seen_at: Mapped[str | None] = mapped_column(String(40), nullable=True)

    __table_args__ = (
        CheckConstraint(_in("status", USER_STATUSES), name="ck_users_status"),
        CheckConstraint(_in("source", SOURCES), name="ck_users_source"),
        Index("ix_users_balance", "balance"),
    )


class UserIdentityRow(Base):
    __tablename__ = "event_user_identities"

    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    external_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    uid: Mapped[str] = mapped_column(String(64), index=True)
    nickname: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))
    last_used_at: Mapped[str | None] = mapped_column(String(40), nullable=True)


class UserEventRow(Base):
    __tablename__ = "event_user_events"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(36), unique=True)
    uid: Mapped[str] = mapped_column(String(64), index=True)
    type: Mapped[str] = mapped_column(String(48), index=True)
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    ip_hash: Mapped[str | None] = mapped_column(String(32), nullable=True)
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))

    __table_args__ = (Index("ix_user_events_uid_time", "uid", "created_at"),)


class WorkRow(Base):
    __tablename__ = "event_works"

    work_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    number: Mapped[str] = mapped_column(String(16), unique=True)
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(32), default="其他")
    cover_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    demo_url: Mapped[str] = mapped_column(String(512))
    video_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    token_pay: Mapped[bool] = mapped_column(Boolean, default=False)
    # 观猹专项赛道（可选）：app_url 是 TokenPay 归因用的完整地址，作品登记后不再改
    tokendance_track: Mapped[bool] = mapped_column(Boolean, default=False)
    app_url: Mapped[str | None] = mapped_column(String(300), nullable=True)
    model_slug: Mapped[str | None] = mapped_column(String(64), nullable=True)
    author: Mapped[str] = mapped_column(String(64))
    author_id: Mapped[str] = mapped_column(String(64), index=True)
    avatar_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    reject_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    halted_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))

    __table_args__ = (CheckConstraint(_in("status", WORK_STATUSES), name="ck_works_status"),)


class HoldingRow(Base):
    __tablename__ = "event_holdings"

    account_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    work_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    amount: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[str] = mapped_column(String(40))


class InvestmentRow(Base):
    __tablename__ = "event_investments"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    investment_id: Mapped[str] = mapped_column(String(36), unique=True)
    account_id: Mapped[str] = mapped_column(String(64), index=True)
    work_id: Mapped[str] = mapped_column(String(64), index=True)
    amount: Mapped[int] = mapped_column(Integer)
    comment: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(16), default="valid", index=True)
    excluded_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    ip_hash: Mapped[str | None] = mapped_column(String(32), nullable=True)
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    flags: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[str] = mapped_column(String(40))

    __table_args__ = (
        CheckConstraint(_in("status", INVESTMENT_STATUSES), name="ck_investments_status"),
        Index("ix_investments_work_status", "work_id", "status"),
        Index("ix_investments_account_time", "account_id", "created_at"),
    )


class ReviewRow(Base):
    __tablename__ = "event_reviews"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    review_id: Mapped[str] = mapped_column(String(36), unique=True)
    account_id: Mapped[str] = mapped_column(String(64), index=True)
    work_id: Mapped[str] = mapped_column(String(64), index=True)
    comment: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(16), default="published", index=True)
    created_at: Mapped[str] = mapped_column(String(40))

    __table_args__ = (
        CheckConstraint(_in("status", REVIEW_STATUSES), name="ck_reviews_status"),
        Index("ix_reviews_work_time", "work_id", "created_at"),
    )


class FeedRow(Base):
    __tablename__ = "event_feed"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    work_id: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(120))
    number: Mapped[str] = mapped_column(String(16))
    nickname: Mapped[str] = mapped_column(String(64))
    avatar_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))


class ShareIntentRow(Base):
    __tablename__ = "event_share_intents"

    intent_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[str] = mapped_column(String(40))
    expires_at: Mapped[str] = mapped_column(String(40))
    used_at: Mapped[str | None] = mapped_column(String(40), nullable=True)


class ShareClaimRow(Base):
    __tablename__ = "event_share_claims"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[str] = mapped_column(String(64), index=True)
    day: Mapped[str] = mapped_column(String(10), index=True)
    notes: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[str] = mapped_column(String(40))

    __table_args__ = (Index("ix_share_claims_account_day", "account_id", "day"),)


class AuditRow(Base):
    __tablename__ = "event_admin_audit"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    audit_id: Mapped[str] = mapped_column(String(36), unique=True)
    action: Mapped[str] = mapped_column(String(64), index=True)
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target: Mapped[str | None] = mapped_column(String(128), nullable=True)
    outcome: Mapped[str] = mapped_column(String(16), default="ok")
    detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    ip_hash: Mapped[str | None] = mapped_column(String(32), nullable=True)
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))


class IdempotencyRow(Base):
    """幂等结果缓存：key → 已完成的响应体（JSON）。

    只存「成功结果」，失败不缓存；过期靠时间字段判断，清理任务在 prestart 里跑。
    """

    __tablename__ = "event_idempotency"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(String(40))

    __table_args__ = (Index("ix_idempotency_created", "created_at"),)


class RankSnapshotRow(Base):
    """每日 12:00 榜单快照。

    `day` 用北京时间日期做主键：两个 worker 会在同一分钟都尝试打快照，
    靠主键冲突让后到的那个直接读已有结果，不靠锁也不靠 leader 选举。
    `payload` 存完整结算口径（含票数），公开页永远拿不到这张表的数据。
    """

    __tablename__ = "event_rank_snapshots"

    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    taken_at: Mapped[str] = mapped_column(String(40))
    phase: Mapped[str] = mapped_column(String(16))
    payload: Mapped[dict] = mapped_column(JSON)


__all__ = [
    "AuditRow",
    "AwardGrantRow",
    "DeviceBindingRow",
    "EmailTokenRow",
    "Base",
    "FeedRow",
    "HoldingRow",
    "IdempotencyRow",
    "InvestmentRow",
    "LedgerRow",
    "RankSnapshotRow",
    "ReviewRow",
    "ShareClaimRow",
    "ShareIntentRow",
    "UserEventRow",
    "UserIdentityRow",
    "UserRow",
    "WorkRow",
    "AdminUserRow",
]


class SettingRow(Base):
    """运行期可改的配置（键值对）。

    只放运营需要在活动期间改、又不想重启的东西：目前是四个时间点。
    读的时候加进程内 10 秒缓存，改完最多 10 秒全进程生效。
    """

    __tablename__ = "event_settings"

    k: Mapped[str] = mapped_column(String(64), primary_key=True)
    v: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(String(40))


class AdminUserRow(Base):
    """运营后台账号：**独立于活动用户**，不占投资人额度、不上榜单。

    为什么要账号化：之前所有人共用一个 `VIBE_ADMIN_SECRET`，谁也说不清审计里
    `admin/李梨` 是不是本人，也做不到「运营改不了奖池」。一个账号一行，角色挂在行上，
    停用即当场失效（每次请求都回查状态，不靠令牌自然过期）。
    """

    __tablename__ = "admin_users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    email: Mapped[str] = mapped_column(String(190), nullable=False)
    name: Mapped[str] = mapped_column(String(48), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    # owner=超级管理员（唯一能管账号、奖池、结算导出）；ops=运营
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="ops")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)
    last_login_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(48), nullable=True)


class EmailTokenRow(Base):
    """邮箱验证码：目前只有「找回密码」一种用途。

    只存**摘要**不存明文（数据库被拖走也换不出验证码）；同一 (uid, purpose) 只保留
    最新一条未用记录，重发即覆盖，避免旧码还能用。`attempts` 用来挡暴力试码——
    6 位纯数字只有一百万种，不限次数十来分钟就能撞开。
    """

    __tablename__ = "event_email_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    uid: Mapped[str] = mapped_column(String(64), index=True)
    email: Mapped[str] = mapped_column(String(190))
    # reset=找回密码；以后要加「验证邮箱」「换邮箱」就往这里加值
    purpose: Mapped[str] = mapped_column(String(24), default="reset")
    code_hash: Mapped[str] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    ip_hash: Mapped[str | None] = mapped_column(String(32), nullable=True)
    expires_at: Mapped[str] = mapped_column(String(40))
    used_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))

    __table_args__ = (Index("ix_email_tokens_uid_purpose", "uid", "purpose", "created_at"),)


class DeviceBindingRow(Base):
    """设备指纹 ↔ 用户 多对多。

    为什么不只用 `event_users.device_id`：合并账号后，一个人的历史设备仍然算
    「他名下」，风控统计（同设备几个号、同 IP 几个号）不能因为合并就漏掉。
    """

    __tablename__ = "event_device_bindings"

    device_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    uid: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[str] = mapped_column(String(40))


class LedgerRow(Base):
    """百元大钞流水：每一次余额变动都留一条，供「我的钱包」和结算对账用。

    为什么单开一张表而不是从持仓/评语反推：改投（reallocate）只改持仓、不新增投票记录，
    作废、合并账号、人工剔除也都会动余额；只有逐笔流水能还原「钱是怎么没的」。
    """

    __tablename__ = "event_wallet_ledger"

    ledger_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    uid: Mapped[str] = mapped_column(String(64), index=True)
    # grant.initial / grant.share / vote / reallocate.out / reallocate.in
    # / reallocate.refund / refund.exclude / merge / adjust
    kind: Mapped[str] = mapped_column(String(32), index=True)
    # 正数入账、负数出账，单位元
    delta: Mapped[int] = mapped_column(Integer)
    balance_after: Mapped[int] = mapped_column(Integer)
    work_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    memo: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), index=True)

    __table_args__ = (Index("ix_wallet_ledger_uid_created", "uid", "created_at"),)


class AwardGrantRow(Base):
    """发奖台账：谁得了什么奖、以什么形式发（Token 直充 / 兑换码）、凭证号与状态。

    奖金由合作方发放，站内只负责「名单确认 + 发放留痕」，所以不记金额流水，
    只记奖品形式、凭证与经办人，出问题能对着审计查。
    """

    __tablename__ = "event_award_grants"

    grant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    award: Mapped[str] = mapped_column(String(64), index=True)
    account_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    recipient: Mapped[str] = mapped_column(String(64))
    work_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # token_pack=算力包直充 / voucher=兑换码 / cash=现金或转账 / trophy=实物 / other
    form: Mapped[str] = mapped_column(String(16), default="token_pack")
    credential: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # pending=待发 / sent=已发 / failed=失败
    status: Mapped[str] = mapped_column(String(16), default="pending")
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), index=True)
    updated_at: Mapped[str] = mapped_column(String(40))


class TokendanceKeyRow(Base):
    """活动账号 ↔ 观猹 Key 的绑定（一个账号一把，account_id 主键）。

    Key 是用户授权给我们的钱包凭据，能花他的钱，所以**只存 Fernet 密文**：
    接口、日志、导出、异常栈里都不许出现明文。

    `user_id` 从 `/usage` 记录里读出来（实测换新 Key 后不变），是他观猹账户的
    稳定标识：用它可以做到「同一个人换设备重新授权也只算一个人」。
    """

    __tablename__ = "event_tokendance_keys"

    account_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    key_enc: Mapped[str] = mapped_column(Text)
    key_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    expires_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # active=可用 / invalid=失效（401/403、用户解绑、重新授权覆盖）
    status: Mapped[str] = mapped_column(String(16), default="active")
    # 最近一次余额快照，单位微元（1 元 = 1,000,000）
    balance: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    credits: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    credits_used: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    checked_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # 这把 Key 的额度：限额（微元，NULL=不限）、周期（month/…，NULL=不限）、实际 rpm
    quota_limit: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    quota_period: Mapped[str | None] = mapped_column(String(16), nullable=True)
    effective_rpm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))
    updated_at: Mapped[str] = mapped_column(String(40))

    # 同一个观猹账号只能绑一个活动账号；只对已探测到 user_id 的绑定生效。
    # 这里声明是为了 `create_all`（单测 reset）也能建出来；线上 migrate 另有一条
    # 同名 `CREATE UNIQUE INDEX IF NOT EXISTS`，重复执行安全。
    __table_args__ = (
        Index(
            "ux_tokendance_keys_user",
            "user_id",
            unique=True,
            postgresql_where=text("user_id IS NOT NULL"),
            sqlite_where=text("user_id IS NOT NULL"),
        ),
    )


class TokendancePaymentRow(Base):
    """观猹充值会话的本地镜像。

    钱是「用户 → 观猹」，我们只代建会话、透传收款码，不碰钱。但如果不落库，
    用户关掉页面之后我们就再也说不出「这单到底付没付」—— 对账、客服、结算全抓瞎。
    所以每次创建都落一行，状态以观猹 `payment/sessions/{id}` 的返回为准。
    """

    __tablename__ = "event_tokendance_payments"

    session_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(64), index=True)
    # 面额，单位元（用户自己填的充值金额）
    amount: Mapped[int] = mapped_column(Integer, default=0)
    # pending / paid / failed / closed / refunded，和观猹侧一一对应
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    created_at: Mapped[str] = mapped_column(String(40), index=True)
    checked_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    paid_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # 查了几次状态：运营一眼看出哪些单子从来没被确认过
    polls: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)


class RedemptionCodeRow(Base):
    """观猹兑换码池。码是一次性的，兑完即废，所以状态机只管一件事：别发给两个人。

    status 流转：unused → claimed（已发给某人，正在兑）→ redeemed（已到账）
    / invalid（兑失败且确定不可用）/ pending（超时，需人工对账）
    """

    __tablename__ = "event_redemption_codes"

    code: Mapped[str] = mapped_column(String(120), primary_key=True)
    # 面额，单位元；实测码里写死，¥1 的码不会变成 ¥58
    face_value: Mapped[int] = mapped_column(Integer, default=58)
    batch: Mapped[str] = mapped_column(String(64), default="default", index=True)
    status: Mapped[str] = mapped_column(String(16), default="unused", index=True)
    account_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    # 同一账号在 claimed/redeemed/pending 期间只能有一枚码，挡住并发重复领取；
    # migrate 里另有同名 CREATE UNIQUE INDEX IF NOT EXISTS，重复执行安全。
    __table_args__ = (
        Index(
            "ux_redemption_codes_active_account",
            "account_id",
            unique=True,
            postgresql_where=text(
                "account_id IS NOT NULL AND status IN ('claimed','redeemed','pending')"
            ),
            sqlite_where=text(
                "account_id IS NOT NULL AND status IN ('claimed','redeemed','pending')"
            ),
        ),
    )
    # 实际到账，单位微元；兑成功才写
    credits: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))
    claimed_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    redeemed_at: Mapped[str | None] = mapped_column(String(40), nullable=True)


class TokendanceUsageRow(Base):
    """用量快照：一次拉取算一行，按 (账号, 窗口) 覆盖写。

    官方没有平台级汇总接口，也没有 app_url 过滤参数，只能拿每个用户自己的 Key
    把明细拉回来本地聚合。所以这里存的是**镜像**，页面必须标刷新时间。
    """

    __tablename__ = "event_tokendance_usage"

    account_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # 7d / 30d / 20261219-20261225
    window_key: Mapped[str] = mapped_column(String(24), primary_key=True)
    calls: Mapped[int] = mapped_column(Integer, default=0)
    # 微元
    cost: Mapped[int] = mapped_column(BigInteger, default=0)
    # {"glm-4.5-air": {"calls": 3, "cost": 1200}, ...}
    models_json: Mapped[dict] = mapped_column(JSON, default=dict)
    # {"https://x/work/1": {"calls": 2, "cost": 900}, ...}
    app_urls_json: Mapped[dict] = mapped_column(JSON, default=dict)
    last_call_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    refreshed_at: Mapped[str] = mapped_column(String(40))
