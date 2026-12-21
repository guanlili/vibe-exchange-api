"""SQL 存储实现（Postgres 生产 / SQLite 单测）。

对外暴露的方法与 `memory.Store` 完全一致——路由层不知道底下是内存还是数据库。
差异只有两点，都是刻意的：

1. **返回的是记录快照（Pydantic 模型），不是活引用**。改字段不会自动落库，
   要调用 `add_balance / add_flags / set_work_status ...` 这类显式方法。
   （内存实现里 `account.balance += x` 能生效，是因为返回的就是字典里那个对象；
   换成数据库后这种「隐式写」会静默丢失，所以全部改成显式方法。）
2. **列表查询带上限**。活动期最多几百个用户、一百多件作品，`list_*` 默认不截断；
   审计和事件流按需传 limit。
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import case, delete, func, select, text, update
from sqlalchemy.exc import IntegrityError

from app.config import beijing_day, event_config
from app.domain import invite as invite_domain
from app.db import engine as db_engine, session as db_session
from app.db.session import read_only as db_read_only
from app.db.tables import (
    AdminUserRow,
    AuditRow,
    AwardGrantRow,
    Base,
    DeviceBindingRow,
    EmailTokenRow,
    FeedRow,
    HoldingRow,
    IdempotencyRow,
    InvestmentRow,
    LedgerRow,
    RankSnapshotRow,
    RedemptionCodeRow,
    ReviewRow,
    SettingRow,
    ShareClaimRow,
    ShareIntentRow,
    TokendanceKeyRow,
    TokendancePaymentRow,
    TokendanceUsageRow,
    UserEventRow,
    UserIdentityRow,
    UserRow,
    WorkRow,
)
from app.domain.clock import iso, now
from app.errors import conflict, invalid
from app.models import (
    AccountRecord,
    AdminAccountRecord,
    AuditRecord,
    AwardGrantRecord,
    FeedRecord,
    LedgerRecord,
    InvestmentRecord,
    RedemptionCodeRecord,
    ReviewRecord,
    ShareClaimRecord,
    ShareIntentRecord,
    TokendanceKeyRecord,
    TokendancePaymentRecord,
    TokendanceUsageRecord,
    UserEventRecord,
    UserIdentityRecord,
    WorkRecord,
)
from app.schemas import CreateWorkResult as _CreateWorkResult
from app.schemas import Holding
from app.schemas import InvestResult as _InvestResult
from app.store.seed import SEED_WORKS

# 幂等缓存里可能出现的结果类型：只登记「成功响应」模型，别的类型不进缓存
_IDEMPOTENT_TYPES = {
    "InvestResult": _InvestResult,
    "CreateWorkResult": _CreateWorkResult,
    "ReviewRecord": ReviewRecord,
}


def _now() -> str:
    return iso(now())


def _initial_balance() -> int:
    """新用户初始额度：张数可在后台调，每张固定 100 元。"""
    from app.domain.params import initial_notes  # 延迟 import，避免 store ←→ domain 循环

    return initial_notes() * event_config.note_value


def _uid() -> str:
    return f"u-{uuid.uuid4().hex[:12]}"


class SqlStore:
    # —— 生命周期 ——

    def reset(self) -> None:
        """建表 + 灌种子。单测每个用例调一次；线上由 prestart 调一次。"""
        engine = db_engine()
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)
        self._seed()

    def migrate(self) -> None:
        """幂等建表 + 幂等补列（线上 prestart 用，不删数据）。

        `create_all` 只建缺的表，不会给已有表加列；账号体系上的新字段靠下面的
        `ADD COLUMN IF NOT EXISTS` 补，重复执行安全。
        """
        engine = db_engine()
        Base.metadata.create_all(engine)
        self._migrate_columns(engine)

    @staticmethod
    def _migrate_columns(engine: Any) -> None:
        """幂等补列。

        **别全用 `ADD COLUMN IF NOT EXISTS`**：PostgreSQL 认，SQLite 不认（语法直接报错）。
        本地演练 / 开发库跑的就是 SQLite，所以这里按方言分两条路：
        - PG：一条 DDL 搞定，`IF NOT EXISTS` 幂等
        - SQLite：先 `PRAGMA table_info` 看列在不在，再按需 ADD
        """
        indexes = [
            # 邮箱唯一（不区分大小写）：只对非空生效，游客账号可以都没有邮箱
            # 邀请码全局唯一：脚本撞码由数据库兜住，生成时冲突重试
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_users_invite_code"
            " ON event_users (invite_code) WHERE invite_code IS NOT NULL",
            # 后台按邀请人查「这个人拉了多少号」，注册归因也要按 invited_by 计数
            "CREATE INDEX IF NOT EXISTS ix_users_invited_by ON event_users (invited_by)",
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_users_email ON event_users (LOWER(email))"
            " WHERE email IS NOT NULL",
            # 后台账号邮箱唯一：应用层也查，但数据库这层兜住并发建号
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_admin_users_email"
            " ON admin_users (LOWER(email))",
            # 观猹 App URL 全局唯一：TokenPay 按完整地址归集调用，两个作品登记同一个地址
            # 会让消耗统计串到一起。只对参评作品（非空）生效。
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_works_app_url ON event_works (app_url)"
            " WHERE app_url IS NOT NULL",
            # 观猹账号唯一：同一个人换设备重新授权会拿到新 Key，但 user_id 不变，
            # 用它兜住「一人多号领两次钱」。只对已探测到 user_id 的绑定生效。
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_tokendance_keys_user"
            " ON event_tokendance_keys (user_id) WHERE user_id IS NOT NULL",
            # 发码时按 (状态, 入库顺序) 取最老的一枚，走索引
            "CREATE INDEX IF NOT EXISTS ix_redemption_codes_status"
            " ON event_redemption_codes (status, created_at)",
            # 同一账号在领取/兑换中只能有一枚活跃码，数据库层兜住并发重复领取
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_redemption_codes_active_account"
            " ON event_redemption_codes (account_id)"
            " WHERE account_id IS NOT NULL AND status IN ('claimed','redeemed','pending')",
            # 大厅列表、后台作品列表都按状态筛 + 按时间倒序翻页
            "CREATE INDEX IF NOT EXISTS ix_works_status_created"
            " ON event_works (status, created_at)",
            # 我的持仓 / 我的作品：都按账号取
            "CREATE INDEX IF NOT EXISTS ix_holdings_account ON event_holdings (account_id)",
            "CREATE INDEX IF NOT EXISTS ix_investments_account_status"
            " ON event_investments (account_id, status)",
            # 榜单的 GROUP BY work_id 与单件作品票数
            "CREATE INDEX IF NOT EXISTS ix_investments_work_status"
            " ON event_investments (work_id, status)",
            # 钱包流水：按账号倒序取最近 N 条
            "CREATE INDEX IF NOT EXISTS ix_wallet_ledger_uid_created"
            " ON event_wallet_ledger (uid, created_at)",
            # 观猹充值记录与用户行为流：后台按账号查
            "CREATE INDEX IF NOT EXISTS ix_tokendance_payments_account"
            " ON event_tokendance_payments (account_id, created_at)",
            "CREATE INDEX IF NOT EXISTS ix_user_events_uid_created"
            " ON event_user_events (uid, created_at)",
        ]
        wanted: dict[str, dict[str, str]] = {
            "event_users": {
                "email": "VARCHAR(190)",
                "password_hash": "VARCHAR(255)",
                "password_updated_at": "VARCHAR(40)",
                "invite_code": "VARCHAR(16)",
                "invited_by": "VARCHAR(64)",
                "invite_link_issued_at": "VARCHAR(40)",
            },
            "event_works": {
                "tokendance_track": "BOOLEAN DEFAULT FALSE",
                "app_url": "VARCHAR(300)",
                "model_slug": "VARCHAR(64)",
            },
            "event_tokendance_keys": {
                "quota_limit": "BIGINT",
                "quota_period": "VARCHAR(16)",
                "effective_rpm": "INTEGER",
            },
        }
        dialect = engine.dialect.name
        with engine.begin() as conn:
            for table, columns in wanted.items():
                if dialect == "postgresql":
                    for column, ddl in columns.items():
                        conn.execute(
                            text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {ddl}")
                        )
                else:
                    existing = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})"))}
                    for column, ddl in columns.items():
                        if column not in existing:
                            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
            # 旧版本可能给同账号留下多枚活跃码；建唯一索引前先把重复的标记为 invalid，
            # 保留最新一枚，避免迁移直接失败。
            conn.execute(
                text(
                    """
                    UPDATE event_redemption_codes
                    SET status = 'invalid', note = 'dedup-before-unique-index'
                    WHERE account_id IS NOT NULL
                      AND status IN ('claimed', 'redeemed', 'pending')
                      AND code NOT IN (
                        SELECT code FROM (
                          SELECT code,
                                 ROW_NUMBER() OVER (
                                   PARTITION BY account_id
                                   ORDER BY
                                   CASE status
                                     WHEN 'redeemed' THEN 0
                                     WHEN 'pending' THEN 1
                                     WHEN 'claimed' THEN 2
                                     ELSE 3
                                   END,
                                   created_at DESC, code DESC
                                 ) AS rn
                          FROM event_redemption_codes
                          WHERE account_id IS NOT NULL
                            AND status IN ('claimed', 'redeemed', 'pending')
                        ) WHERE rn = 1
                      )
                    """
                )
            )
            for sql in indexes:
                conn.execute(text(sql))

    def bootstrap(self) -> None:
        """线上启动初始化：建表 + 空库灌种子。重复执行安全，绝不清数据。"""
        self.migrate()
        self._seed()

    def _seed(self) -> None:
        if self.count_works():
            return
        stamp = _now()
        with db_session() as s:
            for index, (title, author, category, description, token_pay) in enumerate(
                SEED_WORKS, start=1
            ):
                seq = f"{index:03d}"
                s.add(
                    WorkRow(
                        work_id=f"w-{seq}",
                        number=f"VIBE-{seq}",
                        title=title,
                        description=description,
                        category=category,
                        cover_url=None,
                        demo_url="https://example.com/",
                        video_url=None,
                        token_pay=token_pay,
                        author=author,
                        author_id=f"creator-{index}",
                        avatar_url=None,
                        status="listed",
                        created_at=stamp,
                    )
                )

    # —— 用户 ——

    def account(
        self,
        account_id: str,
        nickname: str | None = None,
        *,
        device_id: str | None = None,
        ip_hash: str | None = None,
        source: str = "local",
        avatar_url: str | None = None,
    ) -> AccountRecord:
        stamp = _now()
        # 快路径：账号已存在、也没有要补的字段和设备关系 → 只读一次就返回。
        # 之前每个带身份的请求都会开一个会提交的写事务（SELECT 用户 + SELECT 设备 + COMMIT），
        # 60 秒轮询 × 多个接口，等于给库白白加热；真实写入的情况本来就少。
        with db_read_only() as ro:
            row = ro.get(UserRow, account_id)
            if row is not None:
                dirty = (
                    (nickname and row.nickname != nickname)
                    or (avatar_url and not row.avatar_url)
                    or (source == "sso" and row.source != "sso")
                    or (device_id and not row.device_id)
                    or (
                        device_id
                        and ro.get(DeviceBindingRow, {"device_id": device_id, "uid": account_id})
                        is None
                    )
                )
                if not dirty:
                    return self._account(row)
        with db_session() as s:
            row = s.get(UserRow, account_id)
            created = row is None
            if row is None:
                row = UserRow(
                    uid=account_id,
                    nickname=nickname or f"投资人{account_id[-4:]}",
                    avatar_url=avatar_url,
                    balance=_initial_balance(),
                    reallocations_used=0,
                    status="active",
                    source=source,
                    initial_granted=True,
                    device_id=device_id,
                    ip_hash=ip_hash,
                    risk_flags=[],
                    created_at=stamp,
                    last_seen_at=stamp,
                )
                s.add(row)
                if device_id:
                    self._bind_device(s, device_id, account_id, stamp)
            else:
                if nickname and row.nickname != nickname:
                    row.nickname = nickname
                if avatar_url and not row.avatar_url:
                    row.avatar_url = avatar_url
                if source == "sso" and row.source != "sso":
                    row.source = "sso"
                if device_id and not row.device_id:
                    row.device_id = device_id
                if device_id:
                    self._bind_device(s, device_id, account_id, stamp)
            s.flush()
            if created and row.balance:
                s.add(
                    LedgerRow(
                        ledger_id=uuid.uuid4().hex,
                        uid=account_id,
                        kind="grant.initial",
                        delta=row.balance,
                        balance_after=row.balance,
                        work_id=None,
                        memo=f"登录即领 {row.balance // event_config.note_value} 张百元大钞",
                        created_at=stamp,
                    )
                )
            return self._account(row)

    @staticmethod
    def _bind_device(s, device_id: str, uid: str, stamp: str) -> None:
        exists = s.get(DeviceBindingRow, {"device_id": device_id, "uid": uid})
        if exists is None:
            s.add(DeviceBindingRow(device_id=device_id, uid=uid, created_at=stamp))

    @staticmethod
    def _account(row: UserRow) -> AccountRecord:
        return AccountRecord(
            accountId=row.uid,
            nickname=row.nickname,
            avatarUrl=row.avatar_url,
            balance=row.balance,
            reallocationsUsed=row.reallocations_used,
            createdAt=row.created_at,
            deviceId=row.device_id,
            ipHash=row.ip_hash,
            status=row.status,  # type: ignore[arg-type]
            riskFlags=list(row.risk_flags or []),
            source=row.source,  # type: ignore[arg-type]
            initialGranted=row.initial_granted,
            lastSeenAt=row.last_seen_at,
        )

    def accounts_on_device(self, device_id: str) -> set[str]:
        with db_session() as s:
            rows = s.scalars(
                select(DeviceBindingRow.uid).where(DeviceBindingRow.device_id == device_id)
            ).all()
            return set(rows)

    def get_account(self, account_id: str) -> AccountRecord | None:
        with db_session() as s:
            row = s.get(UserRow, account_id)
            return self._account(row) if row else None

    def list_accounts(self) -> list[AccountRecord]:
        with db_session() as s:
            return [self._account(row) for row in s.scalars(select(UserRow)).all()]

    def account_map(self) -> dict[str, AccountRecord]:
        return {record.accountId: record for record in self.list_accounts()}

    # —— 邀请好友 ——

    def invite_code_of(self, uid: str) -> str:
        """取邀请码，没有就生成一个（唯一索引兜住并发撞码，冲突重试）。"""
        with db_read_only() as ro:
            row = ro.get(UserRow, uid)
            if row is None:
                return ""
            if row.invite_code:
                return str(row.invite_code)
        for _ in range(6):
            code = invite_domain.new_code()
            try:
                with db_session() as s:
                    result = s.execute(
                        update(UserRow)
                        .where(UserRow.uid == uid, UserRow.invite_code.is_(None))
                        .values(invite_code=code)
                        .execution_options(synchronize_session=False)
                    )
                    if (result.rowcount or 0) == 1:
                        return code
            except IntegrityError:
                continue  # 撞上别人的码，换一个再来
            with db_read_only() as ro:
                row = ro.get(UserRow, uid)
                if row is not None and row.invite_code:
                    return str(row.invite_code)
        return ""

    def account_id_by_invite_code(self, code: str) -> str | None:
        if not code:
            return None
        with db_read_only() as ro:
            return ro.scalar(select(UserRow.uid).where(UserRow.invite_code == code))

    def invite_link_issued_at(self, uid: str) -> str | None:
        with db_read_only() as ro:
            row = ro.get(UserRow, uid)
            if row is None or not row.invite_link_issued_at:
                return None
            return str(row.invite_link_issued_at)

    def mark_invite_link_issued(self, uid: str) -> str:
        """记下「链接已生成」。只写第一次，之后原样返回首次时间。"""
        stamp = _now()
        with db_session() as s:
            s.execute(
                update(UserRow)
                .where(UserRow.uid == uid, UserRow.invite_link_issued_at.is_(None))
                .values(invite_link_issued_at=stamp)
                .execution_options(synchronize_session=False)
            )
        return self.invite_link_issued_at(uid) or stamp

    def invited_count(self, uid: str) -> int:
        with db_read_only() as ro:
            return int(
                ro.scalar(
                    select(func.count()).select_from(UserRow).where(UserRow.invited_by == uid)
                )
                or 0
            )

    def grant_invite_reward(
        self, *, inviter_id: str, invitee_id: str, notes: int, day_limit: int
    ) -> invite_domain.Outcome:
        """把新号归因给邀请人并发双向奖励：归因、加钱、写流水在同一个事务里。

        并发下同一个新号只可能被归属一次：锁住被邀请人行再判断 `invited_by`。
        邀请人的每日上限按流水条数算（`grant.invite.inviter`），超了照旧归因、不再加票。
        """
        stamp = _now()
        day = beijing_day(now())
        amount = max(0, notes) * event_config.note_value
        with db_session() as s:
            invitee = s.get(UserRow, invitee_id, with_for_update=True)
            if invitee is None or invitee.invited_by or invitee_id == inviter_id:
                return invite_domain.Outcome(attributed=False)
            inviter = s.get(UserRow, inviter_id, with_for_update=True)
            if inviter is None or inviter.status != "active":
                return invite_domain.Outcome(attributed=False)
            invitee.invited_by = inviter_id
            if amount <= 0:
                return invite_domain.Outcome(attributed=True)
            invitee.balance = int(invitee.balance) + amount
            s.add(
                LedgerRow(
                    ledger_id=uuid.uuid4().hex,
                    uid=invitee_id,
                    kind="grant.invite.invitee",
                    delta=amount,
                    balance_after=int(invitee.balance),
                    work_id=None,
                    memo=f"受邀注册奖励 {notes} 张（邀请码 {inviter.invite_code or ''}）",
                    created_at=stamp,
                )
            )
            used = int(
                s.scalar(
                    select(func.count())
                    .select_from(LedgerRow)
                    .where(
                        LedgerRow.uid == inviter_id,
                        LedgerRow.kind == "grant.invite.inviter",
                        LedgerRow.created_at.like(f"{day}%"),
                    )
                )
                or 0
            )
            if used >= day_limit:
                return invite_domain.Outcome(
                    attributed=True, inviteeNotes=notes, inviterNotes=0, inviterCapped=True
                )
            inviter.balance = int(inviter.balance) + amount
            s.add(
                LedgerRow(
                    ledger_id=uuid.uuid4().hex,
                    uid=inviter_id,
                    kind="grant.invite.inviter",
                    delta=amount,
                    balance_after=int(inviter.balance),
                    work_id=None,
                    memo=f"邀请好友注册奖励 {notes} 张（今日第 {used + 1} 次）",
                    created_at=stamp,
                )
            )
            return invite_domain.Outcome(
                attributed=True, inviteeNotes=notes, inviterNotes=notes
            )

    def ensure_user(
        self,
        *,
        nickname: str,
        source: str,
        device_id: str | None = None,
        ip_hash: str | None = None,
        avatar_url: str | None = None,
    ) -> AccountRecord:
        return self.account(
            _uid(),
            nickname,
            device_id=device_id,
            ip_hash=ip_hash,
            source=source,
            avatar_url=avatar_url,
        )

    def touch_user(self, uid: str) -> None:
        with db_session() as s:
            s.execute(update(UserRow).where(UserRow.uid == uid).values(last_seen_at=_now()))

    def add_balance(self, uid: str, delta: int) -> int:
        """唯一的余额变更入口：负数不允许把余额打成负值。"""
        with db_session() as s:
            row = s.get(UserRow, uid)
            if row is None:
                return 0
            row.balance = max(0, row.balance + delta)
            s.flush()
            return row.balance

    def try_spend(self, uid: str, amount: int) -> int | None:
        """条件扣款：余额够才扣，返回扣后余额；不够返回 None。

        为什么不「读余额-判断-写回」：两次并发投票（双击、网络重试）读到同一个
        余额都能通过校验，后一次把余额压到 0，持仓却记了两笔，等于凭空造票。
        条件 UPDATE 把判断和扣减放进一条语句，由数据库保证只成功一次。
        """
        if amount <= 0:
            return None
        with db_session() as s:
            result = s.execute(
                update(UserRow)
                .where(UserRow.uid == uid, UserRow.balance >= amount)
                .values(balance=UserRow.balance - amount)
                .execution_options(synchronize_session=False)
            )
            if (result.rowcount or 0) != 1:
                return None
            s.expire_all()
            row = s.get(UserRow, uid)
            return int(row.balance) if row is not None else None

    def invest_atomic(
        self,
        *,
        account_id: str,
        work_id: str,
        amount: int,
        comment: str,
        flags: list[str] | None = None,
        ip_hash: str | None = None,
        device_id: str | None = None,
        idempotency_key: str | None = None,
        memo: str | None = None,
    ) -> tuple[int, InvestmentRecord] | None:
        """注资一步落地：扣余额 + 写投票 + 加持仓 + 记流水（+ 动态），同一个事务。

        早先是 `try_spend` → `add_ledger` → `add_investment` 三次独立提交（三段事务）。
        每段单独看都正确，连起来却有个小窗口：余额扣掉了、投票还没写，进程被杀、
        容器被重启、或第三条 SQL 撞上唯一约束，用户的钱就凭空少了而没有对应持仓——
        这类账对不回来（流水和投票各缺一半，只能人工按日志补）。
        现在要么全成，要么全滚；余额不足直接返回 None，调用方照旧报「余额不足」。
        """
        if amount <= 0:
            return None
        stamp = _now()
        investment_id = str(uuid.uuid4())
        record = InvestmentRecord(
            investmentId=investment_id,
            accountId=account_id,
            workId=work_id,
            amount=amount,
            comment=comment,
            status="valid",
            idempotencyKey=idempotency_key,
            createdAt=stamp,
            ipHash=ip_hash,
            deviceId=device_id,
            flags=list(flags or []),
        )
        try:
            with db_session() as s:
                deducted = s.execute(
                    update(UserRow)
                    .where(UserRow.uid == account_id, UserRow.balance >= amount)
                    .values(balance=UserRow.balance - amount)
                    .execution_options(synchronize_session=False)
                )
                if (deducted.rowcount or 0) != 1:
                    return None
                s.flush()
                user = s.get(UserRow, account_id)
                if user is None:  # 理论上不会发生；抛错让整笔回滚，别留下「只扣钱」
                    raise conflict("账号状态异常，这次注资已取消")
                balance_after = int(user.balance)

                s.add(
                    LedgerRow(
                        ledger_id=uuid.uuid4().hex,
                        uid=account_id,
                        kind="vote",
                        delta=-amount,
                        balance_after=balance_after,
                        work_id=work_id,
                        memo=memo,
                        created_at=stamp,
                    )
                )
                s.add(
                    InvestmentRow(
                        investment_id=investment_id,
                        account_id=account_id,
                        work_id=work_id,
                        amount=amount,
                        comment=comment,
                        status="valid",
                        idempotency_key=idempotency_key,
                        ip_hash=ip_hash,
                        device_id=device_id,
                        flags=record.flags,
                        created_at=stamp,
                    )
                )
                held = s.get(HoldingRow, {"account_id": account_id, "work_id": work_id})
                if held is None:
                    s.add(
                        HoldingRow(
                            account_id=account_id,
                            work_id=work_id,
                            amount=amount,
                            updated_at=stamp,
                        )
                    )
                else:
                    s.execute(
                        update(HoldingRow)
                        .where(
                            HoldingRow.account_id == account_id,
                            HoldingRow.work_id == work_id,
                        )
                        .values(amount=HoldingRow.amount + amount, updated_at=stamp)
                        .execution_options(synchronize_session=False)
                    )

                work = s.get(WorkRow, work_id)
                if work is not None:
                    s.add(
                        FeedRow(
                            work_id=work.work_id,
                            title=work.title,
                            number=work.number,
                            nickname=user.nickname,
                            avatar_url=user.avatar_url,
                            created_at=stamp,
                        )
                    )
        except IntegrityError:
            # 唯一约束兜住的重复提交（同一幂等键并发两次）：整笔回滚，余额没动
            raise conflict("这笔注资已经提交过了，请刷新余额") from None
        return balance_after, record

    def add_flags(self, uid: str, flags: list[str]) -> list[str]:
        if not flags:
            return []
        with db_session() as s:
            row = s.get(UserRow, uid)
            if row is None:
                return []
            row.risk_flags = sorted(set(row.risk_flags or []) | set(flags))
            s.flush()
            return list(row.risk_flags)

    def bump_reallocations(self, uid: str) -> int:
        with db_session() as s:
            row = s.get(UserRow, uid)
            if row is None:
                return 0
            row.reallocations_used += 1
            s.flush()
            return row.reallocations_used

    def set_reallocations(self, uid: str, value: int) -> None:
        with db_session() as s:
            s.execute(
                update(UserRow).where(UserRow.uid == uid).values(reallocations_used=value)
            )

    def set_user_status(self, uid: str, status: str) -> None:
        with db_session() as s:
            s.execute(update(UserRow).where(UserRow.uid == uid).values(status=status))

    # —— 身份 ——

    # —— 自建账号：邮箱 + 密码 ——

    def user_by_email(self, email: str) -> AccountRecord | None:
        email = (email or "").strip().lower()
        if not email:
            return None
        with db_session() as s:
            row = s.execute(
                select(UserRow).where(func.lower(UserRow.email) == email)
            ).scalar_one_or_none()
            if row is None:
                return None
            account_id = row.uid
        return self.account(account_id)

    def nickname_taken(self, nickname: str) -> bool:
        name = (nickname or "").strip()
        if not name:
            return False
        with db_session() as s:
            row = s.execute(
                select(UserRow.uid).where(UserRow.nickname == name).limit(1)
            ).first()
        return row is not None

    def password_hash(self, uid: str) -> str | None:
        with db_session() as s:
            row = s.get(UserRow, uid)
            return row.password_hash if row else None

    def credentials(self, uid: str) -> dict[str, Any]:
        """当前账号的登录凭据状态：有没有邮箱、有没有密码。"""
        with db_session() as s:
            row = s.get(UserRow, uid)
            if row is None:
                return {"email": None, "hasPassword": False, "passwordUpdatedAt": None}
            return {
                "email": row.email,
                "hasPassword": bool(row.password_hash),
                "passwordUpdatedAt": row.password_updated_at,
            }

    def set_credentials(self, uid: str, email: str, password_hash: str) -> None:
        """设置/修改邮箱密码。邮箱被别人占用时抛 ValueError('EMAIL_TAKEN')。"""
        email = (email or "").strip().lower()
        with db_session() as s:
            taken = s.execute(
                select(UserRow.uid).where(
                    func.lower(UserRow.email) == email, UserRow.uid != uid
                )
            ).scalar_one_or_none()
            if taken:
                raise ValueError("EMAIL_TAKEN")
            row = s.get(UserRow, uid)
            if row is None:
                raise ValueError("NO_USER")
            row.email = email
            row.password_hash = password_hash
            row.password_updated_at = _now()
            s.flush()

    def set_password(self, uid: str, password_hash: str) -> None:
        """只改密码不动邮箱（找回密码用）。"""
        with db_session() as s:
            row = s.get(UserRow, uid)
            if row is None:
                raise ValueError("NO_USER")
            row.password_hash = password_hash
            row.password_updated_at = _now()
            s.flush()

    def password_stamp(self, uid: str) -> str | None:
        """当前密码哈希：签发令牌时把它的摘要写进 payload，改密码后旧令牌即失效。

        不用 `password_updated_at` 做版本：同一秒内连续改两次密码时间戳相同，
        那时旧令牌会活下来；哈希本身每次改都变，没有这个缝。
        """
        with db_session() as s:
            return s.scalar(select(UserRow.password_hash).where(UserRow.uid == uid))

    # —— 邮箱验证码（找回密码）——
    def save_email_code(
        self,
        uid: str,
        email: str,
        purpose: str,
        code_hash: str,
        expires_at: str,
        ip_hash: str | None = None,
    ) -> None:
        """写新码：先把同 (uid, purpose) 的旧记录删掉，保证只有最新的能验。"""
        stamp = _now()
        with db_session() as s:
            s.execute(
                delete(EmailTokenRow).where(
                    EmailTokenRow.uid == uid, EmailTokenRow.purpose == purpose
                )
            )
            s.add(
                EmailTokenRow(
                    id=str(uuid.uuid4()),
                    uid=uid,
                    email=(email or "").strip().lower(),
                    purpose=purpose,
                    code_hash=code_hash,
                    attempts=0,
                    ip_hash=ip_hash,
                    expires_at=expires_at,
                    used_at=None,
                    created_at=stamp,
                )
            )

    def email_code_state(self, uid: str, purpose: str) -> dict | None:
        with db_session() as s:
            row = s.execute(
                select(EmailTokenRow)
                .where(EmailTokenRow.uid == uid, EmailTokenRow.purpose == purpose)
                .order_by(EmailTokenRow.created_at.desc())
                .limit(1)
            ).scalar_one_or_none()
            if row is None:
                return None
            return {
                "email": row.email,
                "codeHash": row.code_hash,
                "attempts": row.attempts,
                "expiresAt": row.expires_at,
                "ipHash": row.ip_hash,
                "usedAt": row.used_at,
                "createdAt": row.created_at,
            }

    def note_email_code_attempt(self, uid: str, purpose: str, *, success: bool) -> None:
        with db_session() as s:
            row = s.execute(
                select(EmailTokenRow)
                .where(EmailTokenRow.uid == uid, EmailTokenRow.purpose == purpose)
                .order_by(EmailTokenRow.created_at.desc())
                .limit(1)
            ).scalar_one_or_none()
            if row is None:
                return
            row.attempts = int(row.attempts or 0) + 1
            if success:
                row.used_at = _now()
            s.flush()

    def uid_for_identity(self, provider: str, external_id: str) -> str | None:
        with db_session() as s:
            row = s.get(UserIdentityRow, {"provider": provider, "external_id": external_id})
            if row is None:
                return None
            return row.uid if s.get(UserRow, row.uid) else None

    def bind_identity(
        self,
        uid: str,
        provider: str,
        external_id: str,
        nickname: str | None = None,
    ) -> UserIdentityRecord:
        stamp = _now()
        with db_session() as s:
            row = s.get(UserIdentityRow, {"provider": provider, "external_id": external_id})
            if row is None:
                row = UserIdentityRow(
                    provider=provider,
                    external_id=external_id,
                    uid=uid,
                    nickname=nickname,
                    created_at=stamp,
                    last_used_at=stamp,
                )
                s.add(row)
            else:
                row.uid = uid
                row.last_used_at = stamp
                if nickname:
                    row.nickname = nickname
            s.flush()
            return UserIdentityRecord(
                uid=row.uid,
                provider=row.provider,
                externalId=row.external_id,
                nickname=row.nickname,
                createdAt=row.created_at,
                lastUsedAt=row.last_used_at,
            )

    def identities_of(self, uid: str) -> list[UserIdentityRecord]:
        with db_session() as s:
            rows = s.scalars(select(UserIdentityRow).where(UserIdentityRow.uid == uid)).all()
            return [
                UserIdentityRecord(
                    uid=row.uid,
                    provider=row.provider,
                    externalId=row.external_id,
                    nickname=row.nickname,
                    createdAt=row.created_at,
                    lastUsedAt=row.last_used_at,
                )
                for row in rows
            ]

    def merge_users(self, keep_uid: str, drop_uid: str) -> AccountRecord:
        """合并：持仓/投票/评语/发钞/身份全部迁到 keep，余额按去重后的额度结算。"""
        if keep_uid == drop_uid:
            return self.get_account(keep_uid)  # type: ignore[return-value]
        grant = _initial_balance()
        with db_session() as s:
            keep = s.get(UserRow, keep_uid)
            drop = s.get(UserRow, drop_uid)
            if keep is None or drop is None:
                return self._account(keep or drop)  # type: ignore[arg-type]

            duplicate = grant if (keep.initial_granted and drop.initial_granted) else 0
            before = keep.balance
            combined_cash = keep.balance + drop.balance
            keep.balance = max(0, combined_cash - duplicate)
            # 两个账号都把初始额度投出去了（现金不够扣重复的那一份）时，这里扣不干净：
            # 现金最低扣到 0，剩下的重复额度其实还躺在持仓里。不能悄悄放过，
            # 打一个风控标记让人工在后台看到并按需剔除超额的那几笔票。
            shortfall = duplicate - min(duplicate, combined_cash)
            if shortfall > 0:
                keep.risk_flags = sorted(
                    set(keep.risk_flags or []) | {"MERGE_DUP_SHORTFALL"}
                )
            if drop.balance and keep.balance != before:
                s.add(
                    LedgerRow(
                        ledger_id=uuid.uuid4().hex,
                        uid=keep_uid,
                        kind="merge",
                        delta=keep.balance - before,
                        balance_after=keep.balance,
                        work_id=None,
                        memo=f"合并账号余额（扣除重复初始额度 {duplicate} 元）",
                        created_at=_now(),
                    )
                )
            keep.reallocations_used = max(keep.reallocations_used, drop.reallocations_used)
            keep.risk_flags = sorted(set(keep.risk_flags or []) | set(drop.risk_flags or []))
            if drop.status == "frozen":
                keep.status = "frozen"
            keep.created_at = min(keep.created_at, drop.created_at)
            keep.last_seen_at = max(
                [stamp for stamp in (keep.last_seen_at, drop.last_seen_at) if stamp], default=None
            )

            # 持仓合并
            for holding in s.scalars(
                select(HoldingRow).where(HoldingRow.account_id == drop_uid)
            ).all():
                target = s.get(HoldingRow, {"account_id": keep_uid, "work_id": holding.work_id})
                if target is None:
                    s.add(
                        HoldingRow(
                            account_id=keep_uid,
                            work_id=holding.work_id,
                            amount=holding.amount,
                            updated_at=_now(),
                        )
                    )
                else:
                    target.amount += holding.amount
                s.delete(holding)

            # 流水迁移
            s.execute(
                update(InvestmentRow)
                .where(InvestmentRow.account_id == drop_uid)
                .values(account_id=keep_uid)
            )
            s.execute(
                update(ReviewRow).where(ReviewRow.account_id == drop_uid).values(account_id=keep_uid)
            )
            s.execute(
                update(ShareClaimRow)
                .where(ShareClaimRow.account_id == drop_uid)
                .values(account_id=keep_uid)
            )
            s.execute(
                update(ShareIntentRow)
                .where(ShareIntentRow.account_id == drop_uid)
                .values(account_id=keep_uid)
            )
            s.execute(
                update(UserEventRow).where(UserEventRow.uid == drop_uid).values(uid=keep_uid)
            )
            s.execute(
                update(UserIdentityRow)
                .where(UserIdentityRow.uid == drop_uid)
                .values(uid=keep_uid)
            )
            s.execute(
                update(DeviceBindingRow)
                .where(DeviceBindingRow.uid == drop_uid)
                .values(uid=keep_uid)
            )

            s.delete(drop)
            s.flush()
            return self._account(keep)

    # —— 事件流 ——

    def add_event(
        self, uid: str, event_type: str, *, payload: dict[str, object] | None = None, ctx=None
    ) -> UserEventRecord:
        record = UserEventRecord(
            eventId=str(uuid.uuid4()),
            uid=uid,
            type=event_type,
            payload=payload,
            ipHash=getattr(ctx, "ipHash", None),
            deviceId=getattr(ctx, "deviceId", None),
            userAgent=getattr(ctx, "userAgent", None),
            requestId=getattr(ctx, "requestId", None),
            createdAt=_now(),
        )
        with db_session() as s:
            s.add(
                UserEventRow(
                    event_id=record.eventId,
                    uid=record.uid,
                    type=record.type,
                    payload=record.payload,
                    ip_hash=record.ipHash,
                    device_id=record.deviceId,
                    user_agent=record.userAgent,
                    request_id=record.requestId,
                    created_at=record.createdAt,
                )
            )
        return record

    def list_user_events(
        self, *, uid: str | None = None, event_type: str | None = None, limit: int = 100
    ) -> list[UserEventRecord]:
        stmt = select(UserEventRow).order_by(UserEventRow.seq.desc())
        if uid:
            stmt = stmt.where(UserEventRow.uid == uid)
        if event_type:
            stmt = stmt.where(UserEventRow.type == event_type)
        with db_session() as s:
            rows = s.scalars(stmt.limit(limit)).all()
            return [
                UserEventRecord(
                    eventId=row.event_id,
                    uid=row.uid,
                    type=row.type,
                    payload=row.payload,
                    ipHash=row.ip_hash,
                    deviceId=row.device_id,
                    userAgent=row.user_agent,
                    requestId=row.request_id,
                    createdAt=row.created_at,
                )
                for row in rows
            ]

    def user_stats(self, uid: str) -> dict[str, int]:
        with db_session() as s:
            invested = s.scalar(
                select(func.count())
                .select_from(HoldingRow)
                .where(HoldingRow.account_id == uid, HoldingRow.amount > 0)
            )
            votes = s.scalar(
                select(func.count())
                .select_from(InvestmentRow)
                .where(InvestmentRow.account_id == uid, InvestmentRow.status == "valid")
            )
            spent = s.scalar(
                select(func.coalesce(func.sum(InvestmentRow.amount), 0)).where(
                    InvestmentRow.account_id == uid, InvestmentRow.status == "valid"
                )
            )
            reviews = s.scalar(
                select(func.count()).select_from(ReviewRow).where(ReviewRow.account_id == uid)
            )
            shares = s.scalar(
                select(func.count())
                .select_from(ShareClaimRow)
                .where(ShareClaimRow.account_id == uid)
            )
            works = s.scalar(
                select(func.count()).select_from(WorkRow).where(WorkRow.author_id == uid)
            )
        return {
            "investedWorks": int(invested or 0),
            "votesCast": int(votes or 0),
            "notesSpent": int(spent or 0),
            "reviewsWritten": int(reviews or 0),
            "sharesClaimed": int(shares or 0),
            "worksSubmitted": int(works or 0),
        }

    def user_stats_many(self, uids: list[str]) -> dict[str, dict[str, int]]:
        """一次算一批人的行为聚合。

        后台用户页和导出是「一人六条 count」，500 人就是 3000 次查询；
        开盘后名单变长时这一页会明显卡。改成按 account_id 分组的六个聚合，
        查询次数与人数无关。
        """
        stats = {
            uid: {
                "investedWorks": 0,
                "votesCast": 0,
                "notesSpent": 0,
                "reviewsWritten": 0,
                "sharesClaimed": 0,
                "worksSubmitted": 0,
            }
            for uid in uids
        }
        if not uids:
            return stats
        with db_session() as s:
            holdings = s.execute(
                select(HoldingRow.account_id, func.count())
                .where(HoldingRow.account_id.in_(uids), HoldingRow.amount > 0)
                .group_by(HoldingRow.account_id)
            ).all()
            votes = s.execute(
                select(
                    InvestmentRow.account_id,
                    func.count(),
                    func.coalesce(func.sum(InvestmentRow.amount), 0),
                )
                .where(
                    InvestmentRow.account_id.in_(uids),
                    InvestmentRow.status == "valid",
                )
                .group_by(InvestmentRow.account_id)
            ).all()
            reviews = s.execute(
                select(ReviewRow.account_id, func.count())
                .where(ReviewRow.account_id.in_(uids))
                .group_by(ReviewRow.account_id)
            ).all()
            shares = s.execute(
                select(ShareClaimRow.account_id, func.count())
                .where(ShareClaimRow.account_id.in_(uids))
                .group_by(ShareClaimRow.account_id)
            ).all()
            works = s.execute(
                select(WorkRow.author_id, func.count())
                .where(WorkRow.author_id.in_(uids))
                .group_by(WorkRow.author_id)
            ).all()
        for uid, count in holdings:
            if uid in stats:
                stats[uid]["investedWorks"] = int(count or 0)
        for uid, count, spent in votes:
            if uid in stats:
                stats[uid]["votesCast"] = int(count or 0)
                stats[uid]["notesSpent"] = int(spent or 0)
        for uid, count in reviews:
            if uid in stats:
                stats[uid]["reviewsWritten"] = int(count or 0)
        for uid, count in shares:
            if uid in stats:
                stats[uid]["sharesClaimed"] = int(count or 0)
        for uid, count in works:
            if uid in stats:
                stats[uid]["worksSubmitted"] = int(count or 0)
        return stats

    # —— 后台账号 ——

    @staticmethod
    def _admin_record(row: AdminUserRow) -> AdminAccountRecord:
        return AdminAccountRecord(
            id=row.id,
            email=row.email,
            name=row.name,
            role=row.role,  # type: ignore[arg-type]
            status=row.status,  # type: ignore[arg-type]
            createdAt=row.created_at,
            lastLoginAt=row.last_login_at,
            createdBy=row.created_by,
        )

    def admin_by_email(self, email: str) -> AdminAccountRecord | None:
        target = (email or "").strip().lower()
        if not target:
            return None
        with db_session() as s:
            row = s.execute(
                select(AdminUserRow).where(func.lower(AdminUserRow.email) == target)
            ).scalars().first()
            return self._admin_record(row) if row else None

    def admin_by_id(self, admin_id: str) -> AdminAccountRecord | None:
        with db_session() as s:
            row = s.get(AdminUserRow, (admin_id or "").strip())
            return self._admin_record(row) if row else None

    def admin_list(self) -> list[AdminAccountRecord]:
        with db_session() as s:
            rows = s.execute(
                select(AdminUserRow).order_by(AdminUserRow.created_at)
            ).scalars().all()
            return [self._admin_record(row) for row in rows]

    def admin_add(
        self,
        *,
        email: str,
        name: str,
        password_hash: str,
        role: str,
        created_by: str | None = None,
    ) -> AdminAccountRecord:
        if self.admin_by_email(email):
            raise ValueError("邮箱已被其他后台账号使用")
        row = AdminUserRow(
            id=f"a-{uuid.uuid4().hex[:10]}",
            email=email.strip().lower(),
            name=name.strip(),
            password_hash=password_hash,
            role=role,
            status="active",
            created_at=_now(),
            created_by=created_by,
        )
        with db_session() as s:
            s.add(row)
        return self._admin_record(row)

    def admin_password_hash(self, admin_id: str) -> str | None:
        with db_session() as s:
            row = s.get(AdminUserRow, (admin_id or "").strip())
            return row.password_hash if row else None

    def admin_update(self, admin_id: str, fields: dict) -> AdminAccountRecord | None:
        with db_session() as s:
            row = s.get(AdminUserRow, (admin_id or "").strip())
            if row is None:
                return None
            if fields.get("email"):
                email = str(fields["email"]).strip().lower()
                other = s.execute(
                    select(AdminUserRow).where(
                        func.lower(AdminUserRow.email) == email, AdminUserRow.id != row.id
                    )
                ).scalars().first()
                if other is not None:
                    raise ValueError("邮箱已被其他后台账号使用")
                row.email = email
            for key, column in (
                ("name", "name"),
                ("role", "role"),
                ("status", "status"),
                ("lastLoginAt", "last_login_at"),
                ("password_hash", "password_hash"),
            ):
                value = fields.get(key)
                if value:
                    setattr(row, column, value)
            s.flush()
            return self._admin_record(row)

    # —— 审计 ——

    def get_setting(self, key: str) -> str | None:
        with db_session() as s:
            row = s.get(SettingRow, key)
            return row.v if row else None

    def put_setting(self, key: str, value: str) -> None:
        with db_session() as s:
            row = s.get(SettingRow, key)
            stamp = _now()
            if row is None:
                s.add(SettingRow(k=key, v=value, updated_at=stamp))
            else:
                row.v = value
                row.updated_at = stamp

    def delete_setting(self, key: str) -> None:
        with db_session() as s:
            row = s.get(SettingRow, key)
            if row is not None:
                s.delete(row)

    # —— 余额流水 ——

    def add_ledger(
        self,
        uid: str,
        kind: str,
        delta: int,
        balance_after: int,
        *,
        work_id: str | None = None,
        memo: str | None = None,
    ) -> LedgerRecord:
        record = LedgerRecord(
            ledgerId=uuid.uuid4().hex,
            uid=uid,
            kind=kind,
            delta=delta,
            balanceAfter=balance_after,
            workId=work_id,
            memo=memo,
            createdAt=_now(),
        )
        with db_session() as s:
            s.add(
                LedgerRow(
                    ledger_id=record.ledgerId,
                    uid=record.uid,
                    kind=record.kind,
                    delta=record.delta,
                    balance_after=record.balanceAfter,
                    work_id=record.workId,
                    memo=record.memo,
                    created_at=record.createdAt,
                )
            )
        return record

    def list_ledger(self, uid: str, limit: int = 50) -> list[LedgerRecord]:
        with db_session() as s:
            rows = s.scalars(
                select(LedgerRow)
                .where(LedgerRow.uid == uid)
                .order_by(LedgerRow.created_at.desc(), LedgerRow.ledger_id.desc())
                .limit(limit)
            ).all()
            return [
                LedgerRecord(
                    ledgerId=row.ledger_id,
                    uid=row.uid,
                    kind=row.kind,
                    delta=row.delta,
                    balanceAfter=row.balance_after,
                    workId=row.work_id,
                    memo=row.memo,
                    createdAt=row.created_at,
                )
                for row in rows
            ]

    # —— 发奖台账 ——

    def add_award_grant(self, record: AwardGrantRecord) -> AwardGrantRecord:
        with db_session() as s:
            s.add(
                AwardGrantRow(
                    grant_id=record.grantId,
                    award=record.award,
                    account_id=record.accountId,
                    recipient=record.recipient,
                    work_id=record.workId,
                    form=record.form,
                    credential=record.credential,
                    status=record.status,
                    note=record.note,
                    created_by=record.createdBy,
                    created_at=record.createdAt,
                    updated_at=record.updatedAt,
                )
            )
        return record

    @staticmethod
    def _grant(row: AwardGrantRow) -> AwardGrantRecord:
        return AwardGrantRecord(
            grantId=row.grant_id,
            award=row.award,
            accountId=row.account_id,
            recipient=row.recipient,
            workId=row.work_id,
            form=row.form,
            credential=row.credential,
            status=row.status,
            note=row.note,
            createdBy=row.created_by,
            createdAt=row.created_at,
            updatedAt=row.updated_at,
        )

    def list_award_grants(self, *, limit: int = 100) -> list[AwardGrantRecord]:
        with db_session() as s:
            rows = s.scalars(
                select(AwardGrantRow).order_by(AwardGrantRow.created_at.desc()).limit(limit)
            ).all()
            return [self._grant(row) for row in rows]

    def get_award_grant(self, grant_id: str) -> AwardGrantRecord | None:
        with db_session() as s:
            row = s.get(AwardGrantRow, grant_id)
            return self._grant(row) if row is not None else None

    def update_award_grant(
        self,
        grant_id: str,
        *,
        status: str | None = None,
        credential: str | None = None,
        note: str | None = None,
    ) -> AwardGrantRecord | None:
        with db_session() as s:
            row = s.get(AwardGrantRow, grant_id)
            if row is None:
                return None
            if status is not None:
                row.status = status
            if credential is not None:
                row.credential = credential
            if note is not None:
                row.note = note
            row.updated_at = _now()
            s.flush()
            return self._grant(row)

    def add_audit(self, record: AuditRecord) -> AuditRecord:
        with db_session() as s:
            s.add(
                AuditRow(
                    audit_id=record.auditId,
                    action=record.action,
                    actor_id=record.actorId,
                    target=record.target,
                    outcome=record.outcome,
                    detail=record.detail,
                    ip_hash=record.ipHash,
                    device_id=record.deviceId,
                    user_agent=record.userAgent,
                    request_id=record.requestId,
                    created_at=record.createdAt,
                )
            )
        return record

    def list_audit(self, *, limit: int = 50, action: str | None = None) -> list[AuditRecord]:
        stmt = select(AuditRow).order_by(AuditRow.seq.desc())
        if action:
            stmt = stmt.where(AuditRow.action == action)
        with db_session() as s:
            rows = s.scalars(stmt.limit(limit)).all()
            return [
                AuditRecord(
                    auditId=row.audit_id,
                    action=row.action,
                    actorId=row.actor_id,
                    target=row.target,
                    outcome=row.outcome,  # type: ignore[arg-type]
                    detail=row.detail,
                    ipHash=row.ip_hash,
                    deviceId=row.device_id,
                    userAgent=row.user_agent,
                    requestId=row.request_id,
                    createdAt=row.created_at,
                )
                for row in rows
            ]

    def audit_page(self, *, limit: int = 50, action: str | None = None) -> list[AuditRecord]:
        return self.list_audit(limit=limit, action=action)

    def count_audit(self, action: str | None = None) -> int:
        stmt = select(func.count()).select_from(AuditRow)
        if action:
            stmt = stmt.where(AuditRow.action == action)
        with db_session() as s:
            return int(s.scalar(stmt) or 0)

    # —— 分享凭证 ——

    def create_share_intent(self, *, account_id: str, ttl_seconds: int) -> ShareIntentRecord:
        stamp = now()
        record = ShareIntentRecord(
            intentId=str(uuid.uuid4()),
            accountId=account_id,
            createdAt=iso(stamp),
            expiresAt=iso(stamp + timedelta(seconds=ttl_seconds)),
        )
        with db_session() as s:
            s.add(
                ShareIntentRow(
                    intent_id=record.intentId,
                    account_id=record.accountId,
                    created_at=record.createdAt,
                    expires_at=record.expiresAt,
                )
            )
        return record

    def redeem_share_intent(self, intent_id: str, account_id: str) -> ShareIntentRecord | None:
        stamp = _now()
        with db_session() as s:
            # 条件更新抢占核销权：两个并发请求都会读到 used_at 为空，
            # 只有 rowcount=1 的那个真正核销成功，另一个拿不到额外奖励。
            result = s.execute(
                update(ShareIntentRow)
                .where(
                    ShareIntentRow.intent_id == intent_id,
                    ShareIntentRow.account_id == account_id,
                    ShareIntentRow.used_at.is_(None),
                    ShareIntentRow.expires_at > stamp,
                )
                .values(used_at=stamp)
                .execution_options(synchronize_session=False)
            )
            if (result.rowcount or 0) != 1:
                return None
            row = s.get(ShareIntentRow, intent_id)
            if row is None:
                return None
            return ShareIntentRecord(
                intentId=row.intent_id,
                accountId=row.account_id,
                createdAt=row.created_at,
                expiresAt=row.expires_at,
                usedAt=row.used_at,
            )

    # —— 作品 ——

    def put_work(self, record: WorkRecord) -> WorkRecord:
        try:
            with db_session() as s:
                row = s.get(WorkRow, record.workId)
                values = dict(
                    number=record.number,
                    title=record.title,
                    description=record.description,
                    category=record.category,
                    cover_url=record.coverUrl,
                    demo_url=record.demoUrl,
                    video_url=record.videoUrl,
                    token_pay=record.tokenPay,
                    tokendance_track=record.tokendanceTrack,
                    app_url=record.appUrl,
                    model_slug=record.modelSlug,
                    author=record.author,
                    author_id=record.authorId,
                    avatar_url=record.avatarUrl,
                    status=record.status,
                    reject_reason=record.rejectReason,
                    halted_reason=record.haltedReason,
                    created_at=record.createdAt,
                )
                if row is None:
                    s.add(WorkRow(work_id=record.workId, **values))
                else:
                    for key, value in values.items():
                        setattr(row, key, value)
        except IntegrityError:
            # 并发撞上 app_url 唯一索引：应用层的「先查再写」挡不住同时提交的两件作品，
            # 这里翻译成 409，而不是把数据库报错抛成 500。
            if record.appUrl:
                raise conflict(
                    "这个 App URL 已经被另一件作品登记，同一地址不能重复参赛（消耗会算到一起）"
                ) from None
            raise
        return record

    def set_work_status(
        self,
        work_id: str,
        status: str,
        *,
        reject_reason: str | None = None,
        halted_reason: str | None = None,
    ) -> None:
        with db_session() as s:
            s.execute(
                update(WorkRow)
                .where(WorkRow.work_id == work_id)
                .values(status=status, reject_reason=reject_reason, halted_reason=halted_reason)
            )

    @staticmethod
    def _work(row: WorkRow) -> WorkRecord:
        return WorkRecord(
            workId=row.work_id,
            number=row.number,
            title=row.title,
            description=row.description,
            category=row.category,
            coverUrl=row.cover_url,
            demoUrl=row.demo_url,
            videoUrl=row.video_url,
            tokenPay=row.token_pay,
            tokendanceTrack=bool(row.tokendance_track),
            appUrl=row.app_url,
            modelSlug=row.model_slug,
            author=row.author,
            authorId=row.author_id,
            avatarUrl=row.avatar_url,
            status=row.status,  # type: ignore[arg-type]
            rejectReason=row.reject_reason,
            haltedReason=row.halted_reason,
            createdAt=row.created_at,
        )

    def work_by_app_url(self, app_url: str) -> WorkRecord | None:
        """按 TokenPay 归因地址找作品：登记前查重，避免两个作品共用一个地址。"""
        with db_session() as s:
            row = s.scalar(select(WorkRow).where(WorkRow.app_url == app_url))
            return self._work(row) if row else None

    def get_work(self, work_id: str) -> WorkRecord | None:
        with db_session() as s:
            row = s.get(WorkRow, work_id)
            return self._work(row) if row else None

    def list_works(self, *, status: str | None = None) -> list[WorkRecord]:
        stmt = select(WorkRow).order_by(WorkRow.number)
        if status:
            stmt = stmt.where(WorkRow.status == status)
        with db_session() as s:
            return [self._work(row) for row in s.scalars(stmt).all()]

    def work_map(self) -> dict[str, WorkRecord]:
        return {record.workId: record for record in self.list_works()}

    def count_works(self, *, author_id: str | None = None, status: str | None = None) -> int:
        stmt = select(func.count()).select_from(WorkRow)
        if author_id:
            stmt = stmt.where(WorkRow.author_id == author_id)
        if status:
            stmt = stmt.where(WorkRow.status == status)
        with db_session() as s:
            return int(s.scalar(stmt) or 0)

    def next_number(self) -> str:
        return f"VIBE-{self.count_works() + 1:03d}"

    # —— 持仓 ——

    def holding(self, account_id: str, work_id: str) -> int:
        with db_session() as s:
            row = s.get(HoldingRow, {"account_id": account_id, "work_id": work_id})
            return row.amount if row else 0

    def holdings_of(self, account_id: str) -> list[Holding]:
        with db_session() as s:
            rows = s.scalars(
                select(HoldingRow).where(
                    HoldingRow.account_id == account_id, HoldingRow.amount > 0
                )
            ).all()
            return [Holding(workId=row.work_id, amount=row.amount) for row in rows]

    def distinct_holdings(self, account_id: str) -> int:
        with db_session() as s:
            return int(
                s.scalar(
                    select(func.count())
                    .select_from(HoldingRow)
                    .where(HoldingRow.account_id == account_id, HoldingRow.amount > 0)
                )
                or 0
            )

    def distinct_holdings_map(self) -> dict[str, int]:
        """一次 GROUP BY 拿到每个账号持有了几件作品。

        投资人榜原本是「遍历全部账号，每人两次 distinct_holdings」——
        几千用户就是上万次查询，而且这接口是公开的、随便刷。
        """
        with db_session() as s:
            rows = s.execute(
                select(HoldingRow.account_id, func.count())
                .where(HoldingRow.amount > 0)
                .group_by(HoldingRow.account_id)
            ).all()
        return {str(account_id): int(total or 0) for account_id, total in rows}

    def holding_map(self) -> dict[tuple[str, str], int]:
        with db_session() as s:
            rows = s.scalars(select(HoldingRow).where(HoldingRow.amount > 0)).all()
            return {(row.account_id, row.work_id): row.amount for row in rows}

    def set_holding(self, account_id: str, work_id: str, amount: int) -> None:
        with db_session() as s:
            row = s.get(HoldingRow, {"account_id": account_id, "work_id": work_id})
            if amount > 0:
                if row is None:
                    s.add(
                        HoldingRow(
                            account_id=account_id,
                            work_id=work_id,
                            amount=amount,
                            updated_at=_now(),
                        )
                    )
                else:
                    row.amount = amount
                    row.updated_at = _now()
            elif row is not None:
                s.delete(row)

    def add_holding(self, account_id: str, work_id: str, delta: int) -> int:
        """原子增减持仓，返回变更后数量。

        读出来加完再写回，两次并发转入会互相覆盖（都从 0 读到 0，最后只留一笔），
        所以加法交给数据库做 `amount = amount + delta`。
        """
        if delta == 0:
            return self.holding(account_id, work_id)
        with db_session() as s:
            result = s.execute(
                update(HoldingRow)
                .where(
                    HoldingRow.account_id == account_id,
                    HoldingRow.work_id == work_id,
                )
                .values(amount=HoldingRow.amount + delta, updated_at=_now())
                .execution_options(synchronize_session=False)
            )
            if (result.rowcount or 0) == 0:
                if delta > 0:
                    s.add(
                        HoldingRow(
                            account_id=account_id,
                            work_id=work_id,
                            amount=delta,
                            updated_at=_now(),
                        )
                    )
                    return delta
                return 0
            s.expire_all()
            return self.holding(account_id, work_id)

    def try_take_holding(self, account_id: str, work_id: str, amount: int) -> bool:
        """条件撤出持仓：持仓够才扣，返回是否成功。

        改投是「撤出 + 转入」两步，若先读持仓再写回，两次并发改投会把同一笔钱
        退两遍（余额凭空变多）。判断和扣减同样交给一条条件 UPDATE。
        """
        if amount <= 0:
            return False
        with db_session() as s:
            result = s.execute(
                update(HoldingRow)
                .where(
                    HoldingRow.account_id == account_id,
                    HoldingRow.work_id == work_id,
                    HoldingRow.amount >= amount,
                )
                .values(amount=HoldingRow.amount - amount, updated_at=_now())
                .execution_options(synchronize_session=False)
            )
            return (result.rowcount or 0) == 1

    def reallocate_atomic(
        self,
        *,
        account_id: str,
        from_work_id: str,
        to_work_id: str | None,
        amount: int,
        limit: int,
        memo_from: str,
        memo_to: str | None = None,
    ) -> tuple[int, int]:
        """改投一步落地：次数自增 + 撤出 + 转入（或回余额）+ 记流水，同一个事务。

        早先这四步各是一个事务：撤出走条件 UPDATE（并发安全），但随后
        `add_holding` / `add_balance` / `bump_reallocations` / `add_ledger` 分三次提交。
        中间任何一步失败（进程被杀、容器重启、DB 抖动）都会留下「持仓被撤走、
        余额没进、流水也没有」的账，只能人工按日志补。注资早就改成了单事务
        （`invest_atomic`），改投这一步一直漏着。

        次数上限也在这里兜：`reallocations_used < limit` 写在条件 UPDATE 里，
        并发两笔同时通过预检时只有一笔能加成功，不会出现「上限 3 次实际改了 5 次」。
        """
        if amount <= 0:
            raise invalid("改投金额必须大于 0", "REALLOCATE_INVALID")
        stamp = _now()
        with db_session() as s:
            bumped = s.execute(
                update(UserRow)
                .where(UserRow.uid == account_id, UserRow.reallocations_used < limit)
                .values(reallocations_used=UserRow.reallocations_used + 1)
                .execution_options(synchronize_session=False)
            )
            if (bumped.rowcount or 0) != 1:
                user = s.get(UserRow, account_id)
                if user is None:
                    raise conflict("账号状态异常，这次改投已取消")
                raise conflict(
                    f"改投次数已用完（上限 {limit} 次）", "REALLOCATE_EXHAUSTED"
                )

            took = s.execute(
                update(HoldingRow)
                .where(
                    HoldingRow.account_id == account_id,
                    HoldingRow.work_id == from_work_id,
                    HoldingRow.amount >= amount,
                )
                .values(amount=HoldingRow.amount - amount, updated_at=stamp)
                .execution_options(synchronize_session=False)
            )
            if (took.rowcount or 0) != 1:
                # 抛错让整个事务回滚，别留下「次数加了、仓位没动」
                raise invalid("改投金额超过该作品当前持仓", "REALLOCATE_OVER")

            if to_work_id:
                moved = s.execute(
                    update(HoldingRow)
                    .where(
                        HoldingRow.account_id == account_id,
                        HoldingRow.work_id == to_work_id,
                    )
                    .values(amount=HoldingRow.amount + amount, updated_at=stamp)
                    .execution_options(synchronize_session=False)
                )
                if (moved.rowcount or 0) == 0:
                    s.add(
                        HoldingRow(
                            account_id=account_id,
                            work_id=to_work_id,
                            amount=amount,
                            updated_at=stamp,
                        )
                    )
            else:
                s.execute(
                    update(UserRow)
                    .where(UserRow.uid == account_id)
                    .values(balance=UserRow.balance + amount)
                    .execution_options(synchronize_session=False)
                )

            s.flush()
            user = s.get(UserRow, account_id)
            if user is None:
                raise conflict("账号状态异常，这次改投已取消")
            balance = int(user.balance)
            used = int(user.reallocations_used or 0)

            # 流水口径与旧实现保持一致：改投到另一件作品记「撤出 + 转入」两条，
            # 改回余额只记一条退款，避免历史账本出现两种画法。
            if to_work_id:
                s.add(
                    LedgerRow(
                        ledger_id=uuid.uuid4().hex,
                        uid=account_id,
                        kind="reallocate.out",
                        delta=-amount,
                        balance_after=balance,
                        work_id=from_work_id,
                        memo=memo_from,
                        created_at=stamp,
                    )
                )
                s.add(
                    LedgerRow(
                        ledger_id=uuid.uuid4().hex,
                        uid=account_id,
                        kind="reallocate.in",
                        delta=amount,
                        balance_after=balance,
                        work_id=to_work_id,
                        memo=memo_to,
                        created_at=stamp,
                    )
                )
            else:
                s.add(
                    LedgerRow(
                        ledger_id=uuid.uuid4().hex,
                        uid=account_id,
                        kind="reallocate.refund",
                        delta=amount,
                        balance_after=balance,
                        work_id=from_work_id,
                        memo=memo_from,
                        created_at=stamp,
                    )
                )
        return balance, used

    def votes_for(self, work_id: str) -> int:
        with db_session() as s:
            return int(
                s.scalar(
                    select(func.coalesce(func.sum(InvestmentRow.amount), 0)).where(
                        InvestmentRow.work_id == work_id, InvestmentRow.status == "valid"
                    )
                )
                or 0
            )

    def votes_by_work(self) -> dict[str, int]:
        """一次 GROUP BY 拿到全部作品的票数。

        榜单原本是「先拉全部作品，再逐件 votes_for」，作品数与查询数 1:1；
        缓存 60 秒到期那一下会把 N+1 次查询同时打出来，开盘高峰正好撞上。
        """
        with db_session() as s:
            rows = s.execute(
                select(InvestmentRow.work_id, func.coalesce(func.sum(InvestmentRow.amount), 0))
                .where(InvestmentRow.status == "valid")
                .group_by(InvestmentRow.work_id)
            ).all()
        return {str(work_id): int(total or 0) for work_id, total in rows}

    # —— 投票 ——

    def add_investment(
        self,
        *,
        account_id: str,
        work_id: str,
        amount: int,
        comment: str,
        idempotency_key: str | None = None,
        ip_hash: str | None = None,
        device_id: str | None = None,
        flags: list[str] | None = None,
    ) -> InvestmentRecord:
        stamp = _now()
        record = InvestmentRecord(
            investmentId=str(uuid.uuid4()),
            accountId=account_id,
            workId=work_id,
            amount=amount,
            comment=comment,
            status="valid",
            idempotencyKey=idempotency_key,
            createdAt=stamp,
            ipHash=ip_hash,
            deviceId=device_id,
            flags=list(flags or []),
        )
        with db_session() as s:
            s.add(
                InvestmentRow(
                    investment_id=record.investmentId,
                    account_id=account_id,
                    work_id=work_id,
                    amount=amount,
                    comment=comment,
                    status="valid",
                    idempotency_key=idempotency_key,
                    ip_hash=ip_hash,
                    device_id=device_id,
                    flags=record.flags,
                    created_at=stamp,
                )
            )
            held = s.get(HoldingRow, {"account_id": account_id, "work_id": work_id})
            if held is None:
                s.add(
                    HoldingRow(
                        account_id=account_id,
                        work_id=work_id,
                        amount=amount,
                        updated_at=stamp,
                    )
                )
            else:
                # 加法交给数据库：同一件作品允许重复注资时，读改写会丢一笔
                s.execute(
                    update(HoldingRow)
                    .where(
                        HoldingRow.account_id == account_id,
                        HoldingRow.work_id == work_id,
                    )
                    .values(amount=HoldingRow.amount + amount, updated_at=stamp)
                    .execution_options(synchronize_session=False)
                )

            work = s.get(WorkRow, work_id)
            account = s.get(UserRow, account_id)
            if work is not None and account is not None:
                s.add(
                    FeedRow(
                        work_id=work.work_id,
                        title=work.title,
                        number=work.number,
                        nickname=account.nickname,
                        avatar_url=account.avatar_url,
                        created_at=stamp,
                    )
                )
        return record

    def get_investment(self, investment_id: str) -> InvestmentRecord | None:
        with db_session() as s:
            row = s.scalar(
                select(InvestmentRow).where(InvestmentRow.investment_id == investment_id)
            )
            return self._investment(row) if row else None

    def list_investments(
        self,
        *,
        work_id: str | None = None,
        account_id: str | None = None,
        since: str | None = None,
        limit: int = 2000,
    ) -> list[InvestmentRecord]:
        """`since` 是给自动熔断用的时间下界：只取窗口内的票，别把整件作品的历史都拉回来。"""
        stmt = select(InvestmentRow).order_by(InvestmentRow.seq.desc())
        if work_id:
            stmt = stmt.where(InvestmentRow.work_id == work_id)
        if account_id:
            stmt = stmt.where(InvestmentRow.account_id == account_id)
        if since:
            stmt = stmt.where(InvestmentRow.created_at >= since)
        with db_session() as s:
            return [self._investment(row) for row in s.scalars(stmt.limit(limit)).all()]

    @staticmethod
    def _investment(row: InvestmentRow) -> InvestmentRecord:
        return InvestmentRecord(
            investmentId=row.investment_id,
            accountId=row.account_id,
            workId=row.work_id,
            amount=row.amount,
            comment=row.comment,
            status=row.status,  # type: ignore[arg-type]
            excludedReason=row.excluded_reason,
            idempotencyKey=row.idempotency_key,
            createdAt=row.created_at,
            ipHash=row.ip_hash,
            deviceId=row.device_id,
            flags=list(row.flags or []),
        )

    def exclude_investment(self, investment_id: str, reason: str) -> tuple[InvestmentRecord, int] | None:
        """剔除一条投票：状态改 excluded、持仓扣回、余额退回，全部在一个事务里。"""
        with db_session() as s:
            row = s.scalar(
                select(InvestmentRow).where(InvestmentRow.investment_id == investment_id)
            )
            if row is None:
                return None
            if row.status != "excluded":
                row.status = "excluded"
                row.excluded_reason = reason
                held = s.get(
                    HoldingRow, {"account_id": row.account_id, "work_id": row.work_id}
                )
                held_amount = int(held.amount) if held is not None else 0
                # 只退「还压在这件作品上的」那部分。改投已经把这笔钱的一部分挪去别的作品了，
                # 若仍按原投票金额全额退，等于同一笔钱退两遍：用户的余额+持仓会比投出去的多。
                refund = min(int(row.amount), max(0, held_amount))
                if held is not None and refund:
                    held.amount = held_amount - refund
                    if held.amount == 0:
                        s.delete(held)
                account = s.get(UserRow, row.account_id)
                balance = account.balance if account else 0
                if account is not None and refund:
                    account.balance += refund
                    balance = account.balance
                    moved = int(row.amount) - refund
                    s.add(
                        LedgerRow(
                            ledger_id=uuid.uuid4().hex,
                            uid=row.account_id,
                            kind="refund.exclude",
                            delta=refund,
                            balance_after=balance,
                            work_id=row.work_id,
                            memo=(
                                f"投票被人工剔除退回：{reason}"
                                + (f"（其中 {moved} 元已改投他处，不重复退）" if moved else "")
                            ),
                            created_at=_now(),
                        )
                    )
                s.flush()
                return self._investment(row), balance
            s.flush()
            account = s.get(UserRow, row.account_id)
            return self._investment(row), (account.balance if account else 0)

    # —— 评语 ——

    def add_review(
        self, *, account_id: str, work_id: str, comment: str, idempotency_key: str | None = None
    ) -> ReviewRecord:
        if idempotency_key:
            cached = self.idem_get(f"review:{account_id}:{idempotency_key}")
            if isinstance(cached, ReviewRecord):
                return cached
        record = ReviewRecord(
            reviewId=str(uuid.uuid4()),
            accountId=account_id,
            workId=work_id,
            comment=comment,
            status="published",
            createdAt=_now(),
        )
        with db_session() as s:
            s.add(
                ReviewRow(
                    review_id=record.reviewId,
                    account_id=account_id,
                    work_id=work_id,
                    comment=comment,
                    status="published",
                    created_at=record.createdAt,
                )
            )
        if idempotency_key:
            self.idem_set(f"review:{account_id}:{idempotency_key}", record)
        return record

    def list_reviews(
        self, *, status: str | None = None, limit: int = 5000
    ) -> list[ReviewRecord]:
        stmt = select(ReviewRow).order_by(ReviewRow.seq.desc())
        if status:
            stmt = stmt.where(ReviewRow.status == status)
        with db_session() as s:
            rows = s.scalars(stmt.limit(limit)).all()
            return [
                ReviewRecord(
                    reviewId=row.review_id,
                    accountId=row.account_id,
                    workId=row.work_id,
                    comment=row.comment,
                    status=row.status,  # type: ignore[arg-type]
                    createdAt=row.created_at,
                )
                for row in rows
            ]

    def get_review(self, review_id: str) -> ReviewRecord | None:
        with db_session() as s:
            row = s.scalar(select(ReviewRow).where(ReviewRow.review_id == review_id))
            if row is None:
                return None
            return ReviewRecord(
                reviewId=row.review_id,
                accountId=row.account_id,
                workId=row.work_id,
                comment=row.comment,
                status=row.status,  # type: ignore[arg-type]
                createdAt=row.created_at,
            )

    def set_review_status(self, review_id: str, status: str) -> ReviewRecord | None:
        with db_session() as s:
            row = s.scalar(select(ReviewRow).where(ReviewRow.review_id == review_id))
            if row is None:
                return None
            row.status = status
            s.flush()
            return ReviewRecord(
                reviewId=row.review_id,
                accountId=row.account_id,
                workId=row.work_id,
                comment=row.comment,
                status=row.status,  # type: ignore[arg-type]
                createdAt=row.created_at,
            )

    # —— 发钞记账 ——

    def claim_share_atomic(self, account_id: str, *, limit: int) -> int | None:
        """核销一张分享奖励：限流计数 + 记账 + 加钱在同一个事务里。

        原来是「查今天领了几张 → 插 claim → 加余额 → 写流水」四个独立事务，
        连点两次核销能同时通过上限判断，把每日 +3 张刷成 +4 张（真金白银）；
        中途失败又会留下「claim 记了、钱没到」。这里锁账号行，把四步压成一个事务，
        到上限直接返回 None，由调用方回 409。
        """
        stamp = _now()
        day = beijing_day(now())
        amount = event_config.note_value
        with db_session() as s:
            row = s.get(UserRow, account_id, with_for_update=True)
            if row is None:
                return None
            used = int(
                s.scalar(
                    select(func.count())
                    .select_from(ShareClaimRow)
                    .where(
                        ShareClaimRow.account_id == account_id,
                        ShareClaimRow.day == day,
                    )
                )
                or 0
            )
            if used >= limit:
                return None
            s.add(
                ShareClaimRow(account_id=account_id, day=day, notes=1, created_at=stamp)
            )
            row.balance = int(row.balance) + amount
            s.add(
                LedgerRow(
                    ledger_id=uuid.uuid4().hex,
                    uid=account_id,
                    kind="grant.share",
                    delta=amount,
                    balance_after=row.balance,
                    work_id=None,
                    memo=f"分享有效点击奖励（今日第 {used + 1} 张）",
                    created_at=stamp,
                )
            )
            return int(row.balance)

    def add_share_claim(self, *, account_id: str, notes: int = 1) -> ShareClaimRecord:
        stamp = _now()
        record = ShareClaimRecord(
            accountId=account_id, day=beijing_day(now()), notes=notes, createdAt=stamp
        )
        with db_session() as s:
            s.add(
                ShareClaimRow(
                    account_id=account_id,
                    day=record.day,
                    notes=notes,
                    created_at=stamp,
                )
            )
        return record

    def share_claims_today(self, account_id: str) -> int:
        with db_session() as s:
            return int(
                s.scalar(
                    select(func.count())
                    .select_from(ShareClaimRow)
                    .where(
                        ShareClaimRow.account_id == account_id,
                        ShareClaimRow.day == beijing_day(now()),
                    )
                )
                or 0
            )

    # —— 快讯流 ——

    def recent_feed(self, limit: int = 50) -> list[FeedRecord]:
        with db_session() as s:
            rows = s.scalars(select(FeedRow).order_by(FeedRow.seq.desc()).limit(limit)).all()
            return [
                FeedRecord(
                    workId=row.work_id,
                    title=row.title,
                    number=row.number,
                    nickname=row.nickname,
                    avatarUrl=row.avatar_url,
                    createdAt=row.created_at,
                )
                for row in rows
            ]

    # —— 幂等 ——

    def idem_get(self, key: str) -> Any:
        with db_session() as s:
            row = s.get(IdempotencyRow, key)
            if row is None:
                return None
        kind = row.payload.get("kind")
        model = _IDEMPOTENT_TYPES.get(str(kind))
        data = row.payload.get("data")
        if model is None or data is None:
            return None
        return model(**data)

    def idem_set(self, key: str, value: Any) -> None:
        payload: dict[str, Any]
        if hasattr(value, "model_dump"):
            payload = {"kind": type(value).__name__, "data": value.model_dump()}
        else:  # pragma: no cover - 不该发生
            payload = {"kind": type(value).__name__, "data": dict(value)}
        with db_session() as s:
            row = s.get(IdempotencyRow, key)
            if row is None:
                s.add(IdempotencyRow(key=key, payload=payload, created_at=_now()))
            else:
                row.payload = payload

    def purge_idempotency(self, keep_hours: int = 48) -> int:
        from datetime import datetime, timezone

        cutoff = datetime.now(tz=timezone.utc) - timedelta(hours=keep_hours)
        stamp = cutoff.isoformat().replace("+00:00", "Z")
        with db_session() as s:
            result = s.execute(delete(IdempotencyRow).where(IdempotencyRow.created_at < stamp))
            return int(result.rowcount or 0)

    # —— 榜单快照（每日 12:00）——

    def save_rank_snapshot(
        self, day: str, phase: str, payload: dict[str, Any], taken_at: str | None = None
    ) -> dict[str, Any]:
        """写快照；当天已有就原样返回，保证多 worker 并发下只留第一份。"""
        stamp = taken_at or _now()
        with db_session() as s:
            existing = s.get(RankSnapshotRow, day)
            if existing is not None:
                return dict(existing.payload)
            s.add(
                RankSnapshotRow(day=day, taken_at=stamp, phase=phase, payload=dict(payload))
            )
        return dict(payload)

    def get_rank_snapshot(self, day: str) -> dict[str, Any] | None:
        with db_session() as s:
            row = s.get(RankSnapshotRow, day)
            return None if row is None else dict(row.payload)

    def list_rank_snapshots(self, limit: int = 30) -> list[dict[str, Any]]:
        with db_session() as s:
            rows = s.scalars(
                select(RankSnapshotRow).order_by(RankSnapshotRow.day.desc()).limit(limit)
            ).all()
            return [
                {
                    "day": row.day,
                    "takenAt": row.taken_at,
                    "phase": row.phase,
                    "payload": dict(row.payload),
                }
                for row in rows
            ]

    # —— 观猹（TokenDance）：绑定 / 码池 / 用量快照 ——

    @staticmethod
    def _td_key(row: TokendanceKeyRow) -> TokendanceKeyRecord:
        return TokendanceKeyRecord(
            accountId=row.account_id,
            keyEnc=row.key_enc,
            keyName=row.key_name,
            userId=row.user_id,
            expiresAt=row.expires_at,
            status="active" if row.status == "active" else "invalid",
            balance=row.balance,
            credits=row.credits,
            creditsUsed=row.credits_used,
            checkedAt=row.checked_at,
            quotaLimit=row.quota_limit,
            quotaPeriod=row.quota_period,
            effectiveRpm=row.effective_rpm,
            createdAt=row.created_at,
            updatedAt=row.updated_at,
        )

    def tokendance_key(self, account_id: str) -> TokendanceKeyRecord | None:
        with db_session() as s:
            row = s.get(TokendanceKeyRow, account_id)
            return None if row is None else self._td_key(row)

    def tokendance_key_by_user(self, user_id: str) -> TokendanceKeyRecord | None:
        if not user_id:
            return None
        with db_session() as s:
            row = s.scalars(
                select(TokendanceKeyRow).where(TokendanceKeyRow.user_id == user_id)
            ).first()
            return None if row is None else self._td_key(row)

    def put_tokendance_key(self, record: TokendanceKeyRecord) -> None:
        """按 account_id upsert；`user_id` 撞唯一索引说明这个观猹账户已被别人绑走。"""
        with db_session() as s:
            row = s.get(TokendanceKeyRow, record.accountId)
            if row is None:
                row = TokendanceKeyRow(
                    account_id=record.accountId,
                    created_at=record.createdAt,
                    updated_at=record.updatedAt,
                )
                s.add(row)
            row.key_enc = record.keyEnc
            row.key_name = record.keyName
            row.user_id = record.userId
            row.expires_at = record.expiresAt
            row.status = record.status
            row.balance = record.balance
            row.credits = record.credits
            row.credits_used = record.creditsUsed
            row.checked_at = record.checkedAt
            row.quota_limit = record.quotaLimit
            row.quota_period = record.quotaPeriod
            row.effective_rpm = record.effectiveRpm
            row.updated_at = record.updatedAt
            try:
                s.flush()
            except IntegrityError as exc:
                raise conflict("这个观猹账号已经绑定过别的活动账号，请用原账号登录") from exc

    def touch_tokendance_balance(
        self,
        account_id: str,
        *,
        balance: int,
        credits: int,
        credits_used: int,
        checked_at: str,
        status: str = "active",
    ) -> None:
        with db_session() as s:
            row = s.get(TokendanceKeyRow, account_id)
            if row is None:
                return
            row.balance = balance
            row.credits = credits
            row.credits_used = credits_used
            row.checked_at = checked_at
            row.status = status
            row.updated_at = checked_at

    def mark_tokendance_invalid(self, account_id: str, *, at: str) -> None:
        """Key 失效（官方 401/403）：只改状态，余额保留最后一次快照。

        为什么不删行：删了用户就看不到自己绑过哪把 Key，也无法"点一下重新授权"；
        保留 invalid 状态，前端能明确提示，后台也能筛出这批人。
        """
        with db_session() as s:
            row = s.get(TokendanceKeyRow, account_id)
            if row is None:
                return
            row.status = "invalid"
            row.updated_at = at

    def drop_tokendance_key(self, account_id: str) -> None:
        with db_session() as s:
            row = s.get(TokendanceKeyRow, account_id)
            if row is not None:
                s.delete(row)

    def list_tokendance_keys(self, limit: int = 500) -> list[TokendanceKeyRecord]:
        with db_session() as s:
            rows = s.scalars(
                select(TokendanceKeyRow)
                .order_by(TokendanceKeyRow.created_at.desc())
                .limit(limit)
            ).all()
            return [self._td_key(row) for row in rows]

    @staticmethod
    def _code(row: RedemptionCodeRow) -> RedemptionCodeRecord:
        return RedemptionCodeRecord(
            code=row.code,
            faceValue=row.face_value,
            batch=row.batch,
            status=row.status,  # type: ignore[arg-type]
            accountId=row.account_id,
            credits=row.credits,
            note=row.note,
            createdAt=row.created_at,
            claimedAt=row.claimed_at,
            redeemedAt=row.redeemed_at,
        )

    def import_redemption_codes(
        self, rows: list[tuple[str, int, str]]
    ) -> dict[str, int]:
        """批量入库 `(code, 面额, 批次)`；已存在的码跳过，返回统计。"""
        stamp = _now()
        added = duplicate = 0
        with db_session() as s:
            for code, face_value, batch in rows:
                if s.get(RedemptionCodeRow, code) is not None:
                    duplicate += 1
                    continue
                s.add(
                    RedemptionCodeRow(
                        code=code,
                        face_value=face_value,
                        batch=batch,
                        status="unused",
                        created_at=stamp,
                    )
                )
                added += 1
        return {"added": added, "duplicate": duplicate, "received": len(rows)}

    def claim_redemption_code(
        self,
        account_id: str,
        *,
        batch: str | None = None,
        face_value: int | None = None,
        exclude_batches: list[str] | None = None,
    ) -> RedemptionCodeRecord | None:
        """取一枚未用的码并原子置为 claimed。

        并发下靠 `UPDATE ... WHERE status='unused'` 的 rowcount 判定谁抢到；
        抢不到就重选一枚，最多四轮（活动规模下几乎不会走到第二轮）。

        `exclude_batches` 是运营停发的批次，候选里直接排除——停发只拦「还没领走」的码。
        """
        stamp = _now()
        if self.code_of_account(account_id) is not None:
            return None
        for _ in range(4):
            with db_session() as s:
                query = select(RedemptionCodeRow.code).where(
                    RedemptionCodeRow.status == "unused"
                )
                if batch:
                    query = query.where(RedemptionCodeRow.batch == batch)
                if face_value:
                    query = query.where(RedemptionCodeRow.face_value == face_value)
                if exclude_batches:
                    query = query.where(RedemptionCodeRow.batch.notin_(exclude_batches))
                code = s.scalars(query.order_by(RedemptionCodeRow.created_at).limit(1)).first()
                if not code:
                    return None
                try:
                    result = s.execute(
                        update(RedemptionCodeRow)
                        .where(
                            RedemptionCodeRow.code == code,
                            RedemptionCodeRow.status == "unused",
                        )
                        .values(status="claimed", account_id=account_id, claimed_at=stamp)
                    )
                    s.flush()
                except IntegrityError:
                    s.rollback()
                    return None
                if result.rowcount == 1:
                    row = s.get(RedemptionCodeRow, code)
                    return None if row is None else self._code(row)
        return None

    # —— 观猹充值会话（本地镜像） ——

    @staticmethod
    def _td_payment(row: TokendancePaymentRow) -> TokendancePaymentRecord:
        return TokendancePaymentRecord(
            sessionId=row.session_id,
            accountId=row.account_id,
            amount=row.amount,
            status=row.status,
            createdAt=row.created_at,
            checkedAt=row.checked_at,
            paidAt=row.paid_at,
            polls=row.polls,
            note=row.note,
        )

    def put_tokendance_payment(self, record: TokendancePaymentRecord) -> None:
        """按 session_id upsert；`created_at` 只在首次落库时写，后来的状态更新不覆盖它。"""
        with db_session() as s:
            row = s.get(TokendancePaymentRow, record.sessionId)
            if row is None:
                row = TokendancePaymentRow(
                    session_id=record.sessionId,
                    created_at=record.createdAt,
                )
                s.add(row)
            row.account_id = record.accountId
            row.amount = record.amount
            row.status = record.status
            row.checked_at = record.checkedAt
            row.paid_at = record.paidAt
            row.polls = record.polls
            row.note = record.note
            s.flush()

    def tokendance_payment(self, session_id: str) -> TokendancePaymentRecord | None:
        with db_session() as s:
            row = s.get(TokendancePaymentRow, session_id)
            return None if row is None else self._td_payment(row)

    def list_tokendance_payments(
        self,
        *,
        account_id: str | None = None,
        status: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[TokendancePaymentRecord]:
        with db_session() as s:
            query = select(TokendancePaymentRow)
            if account_id:
                query = query.where(TokendancePaymentRow.account_id == account_id)
            if status:
                query = query.where(TokendancePaymentRow.status == status)
            query = query.order_by(TokendancePaymentRow.created_at.desc()).limit(limit).offset(offset)
            return [self._td_payment(row) for row in s.scalars(query)]

    def pending_tokendance_payments(
        self, *, older_than: str, limit: int = 100
    ) -> list[TokendancePaymentRecord]:
        """还没确认结果的单子：按创建时间从老到新，先对最可能被忘掉的。"""
        with db_session() as s:
            query = (
                select(TokendancePaymentRow)
                .where(
                    TokendancePaymentRow.status == "pending",
                    TokendancePaymentRow.created_at < older_than,
                )
                .order_by(TokendancePaymentRow.created_at.asc())
                .limit(limit)
            )
            return [self._td_payment(row) for row in s.scalars(query)]

    def redemption_code(self, code: str) -> RedemptionCodeRecord | None:
        with db_session() as s:
            row = s.get(RedemptionCodeRow, code)
            return None if row is None else self._code(row)

    def code_batches(self) -> list[dict[str, object]]:
        """按批次聚合码池：总量、余量、已发、面额区间。

        后台「批次」页用。没有单独的批次表——批次本身就是码上的一个字段，
        聚合出来即可，少一张表就少一处不一致。
        """
        with db_session() as s:
            rows = s.execute(
                select(
                    RedemptionCodeRow.batch,
                    func.min(RedemptionCodeRow.face_value),
                    func.max(RedemptionCodeRow.face_value),
                    func.count(),
                    func.coalesce(
                        func.sum(
                            case((RedemptionCodeRow.status == "unused", 1), else_=0)
                        ),
                        0,
                    ),
                )
                .group_by(RedemptionCodeRow.batch)
                .order_by(RedemptionCodeRow.batch)
            ).all()
        return [
            {
                "batch": batch,
                "faceValueMin": face_min,
                "faceValueMax": face_max,
                "total": total,
                "unused": unused,
            }
            for batch, face_min, face_max, total, unused in rows
        ]

    def mark_redemption_code(
        self,
        code: str,
        status: str,
        *,
        credits: int | None = None,
        note: str | None = None,
    ) -> None:
        stamp = _now()
        with db_session() as s:
            row = s.get(RedemptionCodeRow, code)
            if row is None:
                return
            row.status = status
            if credits is not None:
                row.credits = credits
            if note is not None:
                row.note = note[:200]
            if status == "redeemed":
                row.redeemed_at = stamp

    def code_of_account(self, account_id: str) -> RedemptionCodeRecord | None:
        with db_session() as s:
            row = s.scalars(
                select(RedemptionCodeRow)
                .where(
                    RedemptionCodeRow.account_id == account_id,
                    RedemptionCodeRow.status.in_(("claimed", "redeemed", "pending")),
                )
                .order_by(RedemptionCodeRow.created_at.desc())
            ).first()
            return None if row is None else self._code(row)

    def redemption_stats(self) -> dict[str, int]:
        with db_session() as s:
            rows = s.execute(
                select(RedemptionCodeRow.status, func.count())
                .group_by(RedemptionCodeRow.status)
            ).all()
            stats = {str(status): int(count) for status, count in rows}
        for status in ("unused", "claimed", "redeemed", "invalid", "pending"):
            stats.setdefault(status, 0)
        return stats

    def list_redemption_codes(
        self, *, status: str | None = None, limit: int = 200
    ) -> list[RedemptionCodeRecord]:
        with db_session() as s:
            query = select(RedemptionCodeRow)
            if status:
                query = query.where(RedemptionCodeRow.status == status)
            rows = s.scalars(query.order_by(RedemptionCodeRow.created_at.desc()).limit(limit)).all()
            return [self._code(row) for row in rows]

    @staticmethod
    def _usage(row: TokendanceUsageRow) -> TokendanceUsageRecord:
        return TokendanceUsageRecord(
            accountId=row.account_id,
            windowKey=row.window_key,
            calls=row.calls,
            cost=row.cost,
            models=dict(row.models_json or {}),
            appUrls=dict(row.app_urls_json or {}),
            lastCallAt=row.last_call_at,
            refreshedAt=row.refreshed_at,
        )

    def put_tokendance_usage(self, record: TokendanceUsageRecord) -> None:
        with db_session() as s:
            key = {"account_id": record.accountId, "window_key": record.windowKey}
            row = s.get(TokendanceUsageRow, key)
            if row is None:
                row = TokendanceUsageRow(
                    account_id=record.accountId,
                    window_key=record.windowKey,
                    refreshed_at=record.refreshedAt,
                )
                s.add(row)
            row.calls = record.calls
            row.cost = record.cost
            row.models_json = record.models
            row.app_urls_json = record.appUrls
            row.last_call_at = record.lastCallAt
            row.refreshed_at = record.refreshedAt

    def tokendance_usage(
        self, account_id: str, window_key: str = "7d"
    ) -> TokendanceUsageRecord | None:
        with db_session() as s:
            row = s.get(
                TokendanceUsageRow,
                {"account_id": account_id, "window_key": window_key},
            )
            return None if row is None else self._usage(row)

    def list_tokendance_usage(
        self, window_key: str = "7d", limit: int = 500
    ) -> list[TokendanceUsageRecord]:
        with db_session() as s:
            rows = s.scalars(
                select(TokendanceUsageRow)
                .where(TokendanceUsageRow.window_key == window_key)
                .order_by(TokendanceUsageRow.cost.desc())
                .limit(limit)
            ).all()
            return [self._usage(row) for row in rows]
