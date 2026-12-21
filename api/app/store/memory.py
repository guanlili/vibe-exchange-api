"""Day 1 存储：进程内内存实现，接口形状与 db/schema.sql 对齐。

接真实数据库时只替换本文件的读写实现（保持方法签名），规则层与路由层不动。
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta

from app.config import beijing_day, event_config
from app.domain import invite as invite_domain
from app.domain.clock import iso, now
from app.errors import conflict, invalid
from app.models import (
    AccountRecord,
    AdminAccountRecord,
    AuditRecord,
    AwardGrantRecord,
    FeedRecord,
    InvestmentRecord,
    LedgerRecord,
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
from app.schemas import Holding, PublicWorkStatus, ReviewRow, Work, WorkAdmin

# 分类口径跟活动原型（samlaying/linkgen-vibe-demo）对齐：游戏 / 工具 / 视频 / 音频。
# 投「其他」时前端会让你再填一个自定义分类名。
# 运营想临时加一类（比如「网页」）不用改代码：VIBE_CATEGORIES="游戏,工具,网页,视频,音频,其他"
_DEFAULT_CATEGORIES: list[str] = ["游戏", "工具", "视频", "音频", "其他"]


def _categories_from_env() -> list[str]:
    raw = os.getenv("VIBE_CATEGORIES", "").strip()
    if not raw:
        return list(_DEFAULT_CATEGORIES)
    items = [item.strip() for item in raw.split(",") if item.strip()]
    return items or list(_DEFAULT_CATEGORIES)


categories: list[str] = _categories_from_env()

from app.store.seed import SEED_WORKS


def _initial_balance() -> int:
    """新用户初始额度：张数可在后台调，每张固定 100 元。"""
    from app.domain.params import initial_notes  # 延迟 import，避免 store ←→ domain 循环

    return initial_notes() * event_config.note_value


class Store:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.accounts: dict[str, AccountRecord] = {}
        # 自建账号凭据：uid -> {email, passwordHash, passwordUpdatedAt}
        self.credentials_by_uid: dict[str, dict] = {}
        self.works: dict[str, WorkRecord] = {}
        # key: (accountId, workId) -> amount
        self.holdings: dict[tuple[str, str], int] = {}
        self.investments: list[InvestmentRecord] = []
        self.reviews: list[ReviewRecord] = []
        self.feed: list[FeedRecord] = []
        self.share_claims: list[ShareClaimRecord] = []
        self.share_intents: dict[str, ShareIntentRecord] = {}
        # 邀请好友：uid → 邀请码 / 被谁邀请 / 邀请链接首次生成时间
        self.invite_codes: dict[str, str] = {}
        self.invited_by: dict[str, str] = {}
        self.invite_issued: dict[str, str] = {}
        self.audit: list[AuditRecord] = []
        # 设备指纹 → 账号集合，用于查「一台设备开了几个号」
        self.devices: dict[str, set[str]] = {}
        # 外部身份 (provider, external_id) → 绑定记录，指向我们自己的 uid
        self.identities: dict[tuple[str, str], UserIdentityRecord] = {}
        # 运行期可改配置（活动时间窗等），键 → 字符串值
        self.settings: dict[str, str] = {}
        self.user_events: list[UserEventRecord] = []
        # 邮箱验证码：(uid, purpose) -> 最新一条未用记录
        self.email_codes: dict[tuple[str, str], dict] = {}
        # 余额流水与发奖台账
        self.ledger: list[LedgerRecord] = []
        self.award_grants: list[AwardGrantRecord] = []
        self.idempotency: dict[str, object] = {}
        # 日期 → 当日 12:00 快照（内存实现只用于演示，重启即丢）
        self.rank_snapshots: dict[str, dict] = {}
        # 后台账号：id → 记录（邮箱密码登录，与活动用户完全分开）
        self.admin_accounts: dict[str, AdminAccountRecord] = {}
        self.admin_credentials: dict[str, str] = {}
        # 观猹：账号 → Key 绑定 / 兑换码 / 用量快照（快照 key=(accountId, windowKey)）
        self.td_keys: dict[str, TokendanceKeyRecord] = {}
        self.td_codes: dict[str, RedemptionCodeRecord] = {}
        # 观猹充值会话：session_id → 记录（本地镜像，状态只认观猹返回）
        self.td_payments: dict[str, TokendancePaymentRecord] = {}
        self.td_usage: dict[tuple[str, str], TokendanceUsageRecord] = {}
        self._seed()

    def _seed(self) -> None:
        stamp = iso(now())
        for index, (title, author, category, description, token_pay) in enumerate(SEED_WORKS, start=1):
            seq = f"{index:03d}"
            self.works[f"w-{seq}"] = WorkRecord(
                workId=f"w-{seq}",
                number=f"VIBE-{seq}",
                title=title,
                description=description,
                category=category,
                coverUrl=None,
                demoUrl="https://example.com/",
                videoUrl=None,
                tokenPay=token_pay,
                author=author,
                authorId=f"creator-{index}",
                avatarUrl=None,
                status="listed",
                createdAt=stamp,
            )

    # —— 账户 ——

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
        record = self.accounts.get(account_id)
        if record is None:
            record = AccountRecord(
                accountId=account_id,
                nickname=nickname or f"投资人{account_id[-4:]}",
                avatarUrl=avatar_url,
                balance=_initial_balance(),
                reallocationsUsed=0,
                createdAt=iso(now()),
                deviceId=device_id,
                ipHash=ip_hash,
                source=source,  # type: ignore[arg-type]
                lastSeenAt=iso(now()),
            )
            self.accounts[account_id] = record
            if device_id:
                self.devices.setdefault(device_id, set()).add(account_id)
            if record.balance:
                self.add_ledger(
                    account_id,
                    "grant.initial",
                    record.balance,
                    record.balance,
                    memo=f"登录即领 {record.balance // event_config.note_value} 张百元大钞",
                )
        else:
            if nickname and record.nickname != nickname:
                record.nickname = nickname
            if avatar_url and not record.avatarUrl:
                record.avatarUrl = avatar_url
            if device_id and record.deviceId is None:
                record.deviceId = device_id
                self.devices.setdefault(device_id, set()).add(account_id)
        return record

    # —— 邀请好友 ——

    def invite_code_of(self, uid: str) -> str:
        code = self.invite_codes.get(uid)
        if code:
            return code
        if uid not in self.accounts:
            return ""
        taken = set(self.invite_codes.values())
        while True:
            code = invite_domain.new_code()
            if code not in taken:
                break
        self.invite_codes[uid] = code
        return code

    def account_id_by_invite_code(self, code: str) -> str | None:
        if not code:
            return None
        for uid, known in self.invite_codes.items():
            if known == code:
                return uid
        return None

    def invite_link_issued_at(self, uid: str) -> str | None:
        return self.invite_issued.get(uid)

    def mark_invite_link_issued(self, uid: str) -> str:
        stamp = self.invite_issued.get(uid)
        if stamp:
            return stamp
        stamp = iso(now())
        self.invite_issued[uid] = stamp
        return stamp

    def invited_count(self, uid: str) -> int:
        return sum(1 for inviter in self.invited_by.values() if inviter == uid)

    def grant_invite_reward(
        self, *, inviter_id: str, invitee_id: str, notes: int, day_limit: int
    ) -> invite_domain.Outcome:
        invitee = self.accounts.get(invitee_id)
        inviter = self.accounts.get(inviter_id)
        if invitee is None or inviter is None:
            return invite_domain.Outcome(attributed=False)
        if invitee_id == inviter_id or invitee_id in self.invited_by:
            return invite_domain.Outcome(attributed=False)
        if inviter.status != "active":
            return invite_domain.Outcome(attributed=False)
        self.invited_by[invitee_id] = inviter_id
        amount = max(0, notes) * event_config.note_value
        if amount <= 0:
            return invite_domain.Outcome(attributed=True)
        invitee.balance += amount
        self.add_ledger(
            invitee_id,
            "grant.invite.invitee",
            amount,
            invitee.balance,
            memo=f"受邀注册奖励 {notes} 张",
        )
        day = beijing_day(now())
        used = sum(
            1
            for row in self.ledger
            if row.uid == inviter_id
            and row.kind == "grant.invite.inviter"
            and row.createdAt.startswith(day)
        )
        if used >= day_limit:
            return invite_domain.Outcome(
                attributed=True, inviteeNotes=notes, inviterNotes=0, inviterCapped=True
            )
        inviter.balance += amount
        self.add_ledger(
            inviter_id,
            "grant.invite.inviter",
            amount,
            inviter.balance,
            memo=f"邀请好友注册奖励 {notes} 张（今日第 {used + 1} 次）",
        )
        return invite_domain.Outcome(attributed=True, inviteeNotes=notes, inviterNotes=notes)

    def nickname_taken(self, nickname: str) -> bool:
        name = (nickname or "").strip()
        if not name:
            return False
        return any(a.nickname == name for a in self.accounts.values())

    def accounts_on_device(self, device_id: str) -> set[str]:
        return set(self.devices.get(device_id, set()))

    # —— 自建账号：邮箱 + 密码 ——

    def user_by_email(self, email: str) -> AccountRecord | None:
        email = (email or "").strip().lower()
        if not email:
            return None
        for uid, data in self.credentials_by_uid.items():
            if data.get("email") == email and uid in self.accounts:
                return self.accounts[uid]
        return None

    def password_hash(self, uid: str) -> str | None:
        data = self.credentials_by_uid.get(uid) or {}
        return data.get("passwordHash")

    def credentials(self, uid: str) -> dict:
        data = self.credentials_by_uid.get(uid) or {}
        return {
            "email": data.get("email"),
            "hasPassword": bool(data.get("passwordHash")),
            "passwordUpdatedAt": data.get("passwordUpdatedAt"),
        }

    def set_credentials(self, uid: str, email: str, password_hash: str) -> None:
        email = (email or "").strip().lower()
        for other, data in self.credentials_by_uid.items():
            if other != uid and data.get("email") == email:
                raise ValueError("EMAIL_TAKEN")
        if uid not in self.accounts:
            raise ValueError("NO_USER")
        self.credentials_by_uid[uid] = {
            "email": email,
            "passwordHash": password_hash,
            "passwordUpdatedAt": iso(now()),
        }

    def set_password(self, uid: str, password_hash: str) -> None:
        """只改密码不动邮箱（找回密码用）。"""
        data = self.credentials_by_uid.get(uid)
        if data is None:
            raise ValueError("NO_USER")
        data["passwordHash"] = password_hash
        data["passwordUpdatedAt"] = iso(now())

    def password_stamp(self, uid: str) -> str | None:
        """当前密码哈希：签发令牌时把它的摘要写进 payload，改密码后旧令牌即失效。"""
        data = self.credentials_by_uid.get(uid)
        return data.get("passwordHash") if data else None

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
        """写新码：同一 (uid, purpose) 旧记录整体作废，只留最新的这条。"""
        self.email_codes[(uid, purpose)] = {
            "email": (email or "").strip().lower(),
            "codeHash": code_hash,
            "attempts": 0,
            "expiresAt": expires_at,
            "ipHash": ip_hash,
            "usedAt": None,
            "createdAt": iso(now()),
        }

    def email_code_state(self, uid: str, purpose: str) -> dict | None:
        data = self.email_codes.get((uid, purpose))
        return dict(data) if data else None

    def note_email_code_attempt(self, uid: str, purpose: str, *, success: bool) -> None:
        data = self.email_codes.get((uid, purpose))
        if data is None:
            return
        data["attempts"] = int(data.get("attempts") or 0) + 1
        if success:
            data["usedAt"] = iso(now())

    # —— 用户身份（我们自己的 uid ←→ 外部身份）——

    def uid_for_identity(self, provider: str, external_id: str) -> str | None:
        record = self.identities.get((provider, external_id))
        if record is None:
            return None
        return record.uid if record.uid in self.accounts else None

    def bind_identity(
        self,
        uid: str,
        provider: str,
        external_id: str,
        nickname: str | None = None,
    ) -> UserIdentityRecord:
        stamp = iso(now())
        key = (provider, external_id)
        record = self.identities.get(key)
        if record is None:
            record = UserIdentityRecord(
                uid=uid,
                provider=provider,
                externalId=external_id,
                nickname=nickname,
                createdAt=stamp,
                lastUsedAt=stamp,
            )
            self.identities[key] = record
        else:
            record.lastUsedAt = stamp
            if nickname:
                record.nickname = nickname
        return record

    def identities_of(self, uid: str) -> list[UserIdentityRecord]:
        return [row for row in self.identities.values() if row.uid == uid]

    def ensure_user(
        self,
        *,
        nickname: str,
        source: str,
        device_id: str | None = None,
        ip_hash: str | None = None,
        avatar_url: str | None = None,
    ) -> AccountRecord:
        """开一个新用户：uid 由我们自己生成，与外部 id 无关。"""
        uid = f"u-{uuid.uuid4().hex[:12]}"
        return self.account(
            uid,
            nickname,
            device_id=device_id,
            ip_hash=ip_hash,
            source=source,  # type: ignore[arg-type]
            avatar_url=avatar_url,
        )

    def touch_user(self, uid: str) -> None:
        record = self.accounts.get(uid)
        if record is not None:
            record.lastSeenAt = iso(now())

    def merge_users(self, keep_uid: str, drop_uid: str) -> AccountRecord:
        """把 drop 合并进 keep：身份、持仓、投票、评语、发钞记录全部迁移。

        余额口径：两个人各自领过一份初始 3 张，合并后只保留一份，
        否则「先本地注册、再绑主站」就能白拿两份额度。
        """
        keep = self.accounts[keep_uid]
        drop = self.accounts[drop_uid]
        if keep_uid == drop_uid or drop_uid not in self.accounts:
            return keep

        grant = _initial_balance()
        duplicate_grant = grant if (keep.initialGranted and drop.initialGranted) else 0

        before = keep.balance
        keep.balance = max(0, keep.balance + drop.balance - duplicate_grant)
        if drop.balance and keep.balance != before:
            self.add_ledger(
                keep_uid,
                "merge",
                keep.balance - before,
                keep.balance,
                memo=f"合并账号余额（扣除重复初始额度 {duplicate_grant} 元）",
            )
        keep.reallocationsUsed = max(keep.reallocationsUsed, drop.reallocationsUsed)
        keep.riskFlags = sorted(set(keep.riskFlags) | set(drop.riskFlags))
        if drop.status == "frozen":
            keep.status = "frozen"
        keep.createdAt = min(keep.createdAt, drop.createdAt)
        keep.lastSeenAt = max(filter(None, [keep.lastSeenAt, drop.lastSeenAt]), default=None)

        for (owner, work_id), amount in list(self.holdings.items()):
            if owner != drop_uid:
                continue
            del self.holdings[(owner, work_id)]
            self.set_holding(keep_uid, work_id, self.holding(keep_uid, work_id) + amount)

        for record in self.investments:
            if record.accountId == drop_uid:
                record.accountId = keep_uid
        for record in self.reviews:
            if record.accountId == drop_uid:
                record.accountId = keep_uid
        for claim in self.share_claims:
            if claim.accountId == drop_uid:
                claim.accountId = keep_uid
        for intent in self.share_intents.values():
            if intent.accountId == drop_uid:
                intent.accountId = keep_uid
        for key, identity in self.identities.items():
            if identity.uid == drop_uid:
                identity.uid = keep_uid

        drop_devices = [device for device, uids in self.devices.items() if drop_uid in uids]
        for device in drop_devices:
            self.devices[device].discard(drop_uid)
            self.devices[device].add(keep_uid)

        del self.accounts[drop_uid]
        return keep

    # —— 用户事件（分析用）——

    def add_event(
        self,
        uid: str,
        event_type: str,
        *,
        payload: dict[str, object] | None = None,
        ctx=None,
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
            createdAt=iso(now()),
        )
        self.user_events.insert(0, record)
        if len(self.user_events) > 20000:
            del self.user_events[20000:]
        return record

    def user_stats_many(self, uids: list[str]) -> dict[str, dict[str, int]]:
        """内存实现没有查询开销，直接逐个复用已有口径即可。"""
        return {uid: self.user_stats(uid) for uid in uids}

    def user_stats(self, uid: str) -> dict[str, int]:
        return {
            "investedWorks": self.distinct_holdings(uid),
            "votesCast": sum(
                1 for inv in self.investments if inv.accountId == uid and inv.status == "valid"
            ),
            "notesSpent": sum(
                inv.amount for inv in self.investments if inv.accountId == uid and inv.status == "valid"
            ),
            "reviewsWritten": sum(1 for row in self.reviews if row.accountId == uid),
            "sharesClaimed": sum(1 for row in self.share_claims if row.accountId == uid),
            "worksSubmitted": sum(1 for work in self.works.values() if work.authorId == uid),
        }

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
            ledgerId=str(uuid.uuid4()),
            uid=uid,
            kind=kind,
            delta=delta,
            balanceAfter=balance_after,
            workId=work_id,
            memo=memo,
            createdAt=iso(now()),
        )
        self.ledger.insert(0, record)
        if len(self.ledger) > 50000:
            del self.ledger[50000:]
        return record

    def list_ledger(self, uid: str, limit: int = 50) -> list[LedgerRecord]:
        return [row for row in self.ledger if row.uid == uid][:limit]

    # —— 发奖台账 ——

    def add_award_grant(self, record: AwardGrantRecord) -> AwardGrantRecord:
        self.award_grants.insert(0, record)
        return record

    def list_award_grants(self, *, limit: int = 100) -> list[AwardGrantRecord]:
        return self.award_grants[:limit]

    def get_award_grant(self, grant_id: str) -> AwardGrantRecord | None:
        return next((row for row in self.award_grants if row.grantId == grant_id), None)

    def update_award_grant(
        self,
        grant_id: str,
        *,
        status: str | None = None,
        credential: str | None = None,
        note: str | None = None,
    ) -> AwardGrantRecord | None:
        record = self.get_award_grant(grant_id)
        if record is None:
            return None
        if status is not None:
            record.status = status
        if credential is not None:
            record.credential = credential
        if note is not None:
            record.note = note
        record.updatedAt = iso(now())
        return record

    # —— 后台账号 ——

    def admin_by_email(self, email: str) -> AdminAccountRecord | None:
        target = (email or "").strip().lower()
        if not target:
            return None
        for row in self.admin_accounts.values():
            if row.email.lower() == target:
                return row.model_copy()
        return None

    def admin_by_id(self, admin_id: str) -> AdminAccountRecord | None:
        row = self.admin_accounts.get((admin_id or "").strip())
        return row.model_copy() if row else None

    def admin_list(self) -> list[AdminAccountRecord]:
        rows = sorted(self.admin_accounts.values(), key=lambda r: r.createdAt)
        return [row.model_copy() for row in rows]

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
        record = AdminAccountRecord(
            id=f"a-{uuid.uuid4().hex[:10]}",
            email=email.strip().lower(),
            name=name.strip(),
            role=role,  # type: ignore[arg-type]
            status="active",
            createdAt=iso(now()),
            createdBy=created_by,
        )
        self.admin_accounts[record.id] = record.model_copy()
        self.admin_credentials[record.id] = password_hash
        return record

    def admin_password_hash(self, admin_id: str) -> str | None:
        return self.admin_credentials.get(admin_id)

    def admin_update(self, admin_id: str, fields: dict) -> AdminAccountRecord | None:
        row = self.admin_accounts.get(admin_id)
        if row is None:
            return None
        if "email" in fields and fields["email"]:
            email = str(fields["email"]).strip().lower()
            other = self.admin_by_email(email)
            if other and other.id != admin_id:
                raise ValueError("邮箱已被其他后台账号使用")
            row.email = email
        for key in ("name", "role", "status", "lastLoginAt"):
            if key in fields and fields[key] is not None:
                setattr(row, key, fields[key])
        if "password_hash" in fields and fields["password_hash"]:
            self.admin_credentials[admin_id] = fields["password_hash"]
        return row.model_copy()

    # —— 审计 ——

    def get_setting(self, key: str) -> str | None:
        return self.settings.get(key)

    def put_setting(self, key: str, value: str) -> None:
        self.settings[key] = value

    def delete_setting(self, key: str) -> None:
        self.settings.pop(key, None)

    def add_audit(self, record: AuditRecord) -> AuditRecord:
        self.audit.insert(0, record)
        if len(self.audit) > 5000:
            del self.audit[5000:]
        return record

    def audit_page(self, *, limit: int = 50, action: str | None = None) -> list[AuditRecord]:
        rows = [row for row in self.audit if not action or row.action == action]
        return rows[:limit]

    # —— 分享发钞凭证 ——

    def create_share_intent(self, *, account_id: str, ttl_seconds: int) -> ShareIntentRecord:
        stamp = now()
        record = ShareIntentRecord(
            intentId=str(uuid.uuid4()),
            accountId=account_id,
            createdAt=iso(stamp),
            expiresAt=iso(stamp + timedelta(seconds=ttl_seconds)),
        )
        self.share_intents[record.intentId] = record
        return record

    def redeem_share_intent(self, intent_id: str, account_id: str) -> ShareIntentRecord | None:
        record = self.share_intents.get(intent_id)
        if record is None or record.accountId != account_id or record.usedAt is not None:
            return None
        if record.expiresAt <= iso(now()):
            return None
        record.usedAt = iso(now())
        return record
    # —— 持仓 ——

    def holding(self, account_id: str, work_id: str) -> int:
        return self.holdings.get((account_id, work_id), 0)

    def holdings_of(self, account_id: str) -> list[Holding]:
        return [
            Holding(workId=work_id, amount=amount)
            for (owner, work_id), amount in self.holdings.items()
            if owner == account_id and amount > 0
        ]

    def distinct_holdings(self, account_id: str) -> int:
        return sum(1 for (owner, _), amount in self.holdings.items() if owner == account_id and amount > 0)

    def set_holding(self, account_id: str, work_id: str, amount: int) -> None:
        if amount > 0:
            self.holdings[(account_id, work_id)] = amount
        else:
            self.holdings.pop((account_id, work_id), None)

    def add_holding(self, account_id: str, work_id: str, delta: int) -> int:
        """原子增减持仓，返回变更后数量。"""
        key = (account_id, work_id)
        current = self.holdings.get(key, 0) + delta
        if current > 0:
            self.holdings[key] = current
            return current
        self.holdings.pop(key, None)
        return 0

    def try_take_holding(self, account_id: str, work_id: str, amount: int) -> bool:
        """条件撤出持仓：够才扣，返回是否成功。"""
        key = (account_id, work_id)
        current = self.holdings.get(key, 0)
        if amount <= 0 or current < amount:
            return False
        left = current - amount
        if left > 0:
            self.holdings[key] = left
        else:
            self.holdings.pop(key, None)
        return True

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
        """改投一步落地（内存版）：先把所有条件校验完，再一次性改状态。

        内存实现没有事务回滚，所以校验必须全部前置：任何一步不通过就抛错，
        此时还没有动过持仓/余额/次数，等价于 SQL 版的事务回滚。
        """
        if amount <= 0:
            raise invalid("改投金额必须大于 0", "REALLOCATE_INVALID")
        record = self.accounts.get(account_id)
        if record is None:
            raise conflict("账号状态异常，这次改投已取消")
        if record.reallocationsUsed >= limit:
            raise conflict(f"改投次数已用完（上限 {limit} 次）", "REALLOCATE_EXHAUSTED")
        key = (account_id, from_work_id)
        current = self.holdings.get(key, 0)
        if current < amount:
            raise invalid("改投金额超过该作品当前持仓", "REALLOCATE_OVER")

        left = current - amount
        if left > 0:
            self.holdings[key] = left
        else:
            self.holdings.pop(key, None)

        if to_work_id:
            target = (account_id, to_work_id)
            self.holdings[target] = self.holdings.get(target, 0) + amount
        else:
            record.balance += amount
        record.reallocationsUsed += 1
        balance = record.balance
        used = record.reallocationsUsed

        def ledger(kind: str, delta: int, work_id: str, memo: str | None) -> None:
            self.add_ledger(
                account_id, kind, delta, balance, work_id=work_id, memo=memo
            )

        if to_work_id:
            ledger("reallocate.out", -amount, from_work_id, memo_from)
            ledger("reallocate.in", amount, to_work_id, memo_to)
        else:
            ledger("reallocate.refund", amount, from_work_id, memo_from)
        return balance, used

    def votes_for(self, work_id: str) -> int:
        return sum(
            inv.amount
            for inv in self.investments
            if inv.workId == work_id and inv.status == "valid"
        )

    def votes_by_work(self) -> dict[str, int]:
        totals: dict[str, int] = {}
        for inv in self.investments:
            if inv.status == "valid":
                totals[inv.workId] = totals.get(inv.workId, 0) + inv.amount
        return totals

    def distinct_holdings_map(self) -> dict[str, int]:
        totals: dict[str, int] = {}
        for (owner, _work), amount in self.holdings.items():
            if amount > 0:
                totals[owner] = totals.get(owner, 0) + 1
        return totals

    # —— 写入 ——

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
        stamp = iso(now())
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
        self.investments.append(record)
        self.set_holding(account_id, work_id, self.holding(account_id, work_id) + amount)

        work = self.works.get(work_id)
        account = self.accounts.get(account_id)
        if work is not None and account is not None:
            self.feed.insert(
                0,
                FeedRecord(
                    workId=work.workId,
                    title=work.title,
                    number=work.number,
                    nickname=account.nickname,
                    avatarUrl=account.avatarUrl,
                    createdAt=stamp,
                ),
            )
            del self.feed[50:]
        return record

    def add_review(
        self, *, account_id: str, work_id: str, comment: str, idempotency_key: str | None = None
    ) -> ReviewRecord:
        if idempotency_key:
            cached = self.idempotency.get(f"review:{account_id}:{idempotency_key}")
            if isinstance(cached, ReviewRecord):
                return cached
        record = ReviewRecord(
            reviewId=str(uuid.uuid4()),
            accountId=account_id,
            workId=work_id,
            comment=comment,
            status="published",
            createdAt=iso(now()),
        )
        self.reviews.insert(0, record)
        if idempotency_key:
            self.idempotency[f"review:{account_id}:{idempotency_key}"] = record
        return record

    def add_share_claim(self, *, account_id: str, notes: int = 1) -> ShareClaimRecord:
        record = ShareClaimRecord(
            accountId=account_id,
            day=beijing_day(now()),
            notes=notes,
            createdAt=iso(now()),
        )
        self.share_claims.append(record)
        return record

    def claim_share_atomic(self, account_id: str, *, limit: int) -> int | None:
        """与 SQL 版同义：计数、记录、加钱、写流水一次做完，到上限返回 None。"""
        record = self.accounts.get(account_id)
        if record is None:
            return None
        today = beijing_day(now())
        used = sum(
            1 for c in self.share_claims if c.accountId == account_id and c.day == today
        )
        if used >= limit:
            return None
        self.share_claims.append(
            ShareClaimRecord(accountId=account_id, day=today, notes=1, createdAt=iso(now()))
        )
        record.balance += event_config.note_value
        self.add_ledger(
            account_id,
            "grant.share",
            event_config.note_value,
            record.balance,
            memo=f"分享有效点击奖励（今日第 {used + 1} 张）",
        )
        return record.balance

    def share_claims_today(self, account_id: str) -> int:
        today = beijing_day(now())
        return sum(
            1
            for claim in self.share_claims
            if claim.accountId == account_id and claim.day == today
        )

    # —— 访问器接口（与 SqlStore 同形，路由层只认这套） ——

    def get_account(self, account_id: str) -> AccountRecord | None:
        return self.accounts.get(account_id)

    def list_accounts(self) -> list[AccountRecord]:
        return list(self.accounts.values())

    def account_map(self) -> dict[str, AccountRecord]:
        return dict(self.accounts)

    def add_balance(self, uid: str, delta: int) -> int:
        record = self.accounts[uid]
        record.balance += delta
        return record.balance

    def try_spend(self, uid: str, amount: int) -> int | None:
        """条件扣款：余额够才扣，返回扣后余额；不够返回 None。与 SQL 版语义一致。"""
        record = self.accounts.get(uid)
        if record is None or amount <= 0 or record.balance < amount:
            return None
        record.balance -= amount
        return record.balance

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
    ) -> tuple[int, "InvestmentRecord"] | None:
        """一步注资（内存版）：单线程字典没有事务，按同样顺序串起来即可等价。"""
        balance = self.try_spend(account_id, amount)
        if balance is None:
            return None
        self.add_ledger(account_id, "vote", -amount, balance, work_id=work_id, memo=memo)
        record = self.add_investment(
            account_id=account_id,
            work_id=work_id,
            amount=amount,
            comment=comment,
            idempotency_key=idempotency_key,
            ip_hash=ip_hash,
            device_id=device_id,
            flags=flags,
        )
        return balance, record

    def add_flags(self, uid: str, flags: list[str]) -> list[str]:
        record = self.accounts[uid]
        record.riskFlags = sorted(set(record.riskFlags) | set(flags))
        return record.riskFlags

    def bump_reallocations(self, uid: str, delta: int = 1) -> int:
        record = self.accounts[uid]
        record.reallocationsUsed += delta
        return record.reallocationsUsed

    def set_reallocations(self, uid: str, value: int) -> None:
        self.accounts[uid].reallocationsUsed = value

    def set_user_status(self, uid: str, status: str) -> None:
        self.accounts[uid].status = status  # type: ignore[assignment]

    def get_work(self, work_id: str) -> WorkRecord | None:
        return self.works.get(work_id)

    def work_by_app_url(self, app_url: str) -> WorkRecord | None:
        for work in self.works.values():
            if work.appUrl and work.appUrl == app_url:
                return work
        return None

    def list_works(self, *, status: str | None = None) -> list[WorkRecord]:
        works = sorted(self.works.values(), key=lambda work: work.number)
        return [work for work in works if not status or work.status == status]

    def work_map(self) -> dict[str, WorkRecord]:
        return dict(self.works)

    def put_work(self, record: WorkRecord) -> WorkRecord:
        self.works[record.workId] = record
        return record

    def set_work_status(
        self,
        work_id: str,
        status: str,
        *,
        reject_reason: str | None = None,
        halted_reason: str | None = None,
    ) -> None:
        record = self.works[work_id]
        record.status = status  # type: ignore[assignment]
        record.rejectReason = reject_reason
        record.haltedReason = halted_reason

    def count_works(self, *, author_id: str | None = None, status: str | None = None) -> int:
        return sum(
            1
            for work in self.works.values()
            if (not author_id or work.authorId == author_id)
            and (not status or work.status == status)
        )

    def list_reviews(self, *, status: str | None = None, limit: int = 5000) -> list[ReviewRecord]:
        rows = [row for row in reversed(self.reviews) if not status or row.status == status]
        return rows[:limit]

    def get_review(self, review_id: str) -> ReviewRecord | None:
        return next((row for row in self.reviews if row.reviewId == review_id), None)

    def set_review_status(self, review_id: str, status: str) -> ReviewRecord | None:
        record = self.get_review(review_id)
        if record is not None:
            record.status = status  # type: ignore[assignment]
        return record

    def list_investments(
        self,
        *,
        work_id: str | None = None,
        account_id: str | None = None,
        since: str | None = None,
        limit: int = 2000,
    ) -> list[InvestmentRecord]:
        rows = [
            row
            for row in reversed(self.investments)
            if (not work_id or row.workId == work_id)
            and (not account_id or row.accountId == account_id)
            and (not since or row.createdAt >= since)
        ]
        return rows[:limit]

    def get_investment(self, investment_id: str) -> InvestmentRecord | None:
        return next(
            (row for row in self.investments if row.investmentId == investment_id), None
        )

    def exclude_investment(
        self, investment_id: str, reason: str
    ) -> tuple[InvestmentRecord, int] | None:
        record = self.get_investment(investment_id)
        if record is None:
            return None
        if record.status != "excluded":
            record.status = "excluded"
            record.excludedReason = reason
            held = self.holding(record.accountId, record.workId)
            # 与 SQL 版一致：只退还压在这件作品上的那部分，改投走的不重复退
            refund = min(record.amount, max(0, held))
            self.set_holding(record.accountId, record.workId, max(0, held - refund))
            balance = self.add_balance(record.accountId, refund)
            moved = record.amount - refund
            self.add_ledger(
                record.accountId,
                "refund.exclude",
                refund,
                balance,
                work_id=record.workId,
                memo=(
                    f"投票被人工剔除退回：{reason}"
                    + (f"（其中 {moved} 元已改投他处，不重复退）" if moved else "")
                ),
            )
            return record, balance
        return record, self.accounts[record.accountId].balance

    def list_user_events(
        self, *, uid: str | None = None, event_type: str | None = None, limit: int = 100
    ) -> list[UserEventRecord]:
        rows = [
            event
            for event in reversed(self.user_events)
            if (not uid or event.uid == uid) and (not event_type or event.type == event_type)
        ]
        return rows[:limit]

    def list_audit(self, *, limit: int = 50, action: str | None = None) -> list[AuditRecord]:
        return self.audit_page(limit=limit, action=action)

    def count_audit(self, action: str | None = None) -> int:
        return sum(1 for row in self.audit if not action or row.action == action)

    def holding_map(self) -> dict[tuple[str, str], int]:
        return dict(self.holdings)

    def recent_feed(self, limit: int = 50) -> list[FeedRecord]:
        return self.feed[:limit]

    def idem_get(self, key: str):
        return self.idempotency.get(key)

    def idem_set(self, key: str, value) -> None:
        self.idempotency[key] = value

    def purge_idempotency(self, keep_hours: int = 48) -> int:
        return 0

    # —— 榜单快照（每日 12:00）——

    def save_rank_snapshot(
        self, day: str, phase: str, payload: dict, taken_at: str | None = None
    ) -> dict:
        if day in self.rank_snapshots:
            return self.rank_snapshots[day]["payload"]
        self.rank_snapshots[day] = {
            "day": day,
            "takenAt": taken_at or iso(now()),
            "phase": phase,
            "payload": dict(payload),
        }
        return self.rank_snapshots[day]["payload"]

    def get_rank_snapshot(self, day: str) -> dict | None:
        row = self.rank_snapshots.get(day)
        return None if row is None else row["payload"]

    def list_rank_snapshots(self, limit: int = 30) -> list[dict]:
        rows = sorted(self.rank_snapshots.values(), key=lambda row: row["day"], reverse=True)
        return rows[:limit]

    # —— 观猹（TokenDance）：绑定 / 码池 / 用量快照 ——

    def tokendance_key(self, account_id: str) -> TokendanceKeyRecord | None:
        return self.td_keys.get(account_id)

    def tokendance_key_by_user(self, user_id: str) -> TokendanceKeyRecord | None:
        if not user_id:
            return None
        for record in self.td_keys.values():
            if record.userId == user_id:
                return record
        return None

    def put_tokendance_key(self, record: TokendanceKeyRecord) -> None:
        if record.userId:
            other = self.tokendance_key_by_user(record.userId)
            if other is not None and other.accountId != record.accountId:
                raise conflict("这个观猹账号已经绑定过别的活动账号，请用原账号登录")
        self.td_keys[record.accountId] = record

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
        record = self.td_keys.get(account_id)
        if record is None:
            return
        record.balance = balance
        record.credits = credits
        record.creditsUsed = credits_used
        record.checkedAt = checked_at
        record.status = "active" if status == "active" else "invalid"
        record.updatedAt = checked_at

    def mark_tokendance_invalid(self, account_id: str, *, at: str) -> None:
        record = self.td_keys.get(account_id)
        if record is None:
            return
        record.status = "invalid"
        record.updatedAt = at

    def drop_tokendance_key(self, account_id: str) -> None:
        self.td_keys.pop(account_id, None)

    def list_tokendance_keys(self, limit: int = 500) -> list[TokendanceKeyRecord]:
        rows = sorted(self.td_keys.values(), key=lambda row: row.createdAt, reverse=True)
        return rows[:limit]

    def import_redemption_codes(self, rows: list[tuple[str, int, str]]) -> dict[str, int]:
        stamp = iso(now())
        added = duplicate = 0
        for code, face_value, batch in rows:
            if code in self.td_codes:
                duplicate += 1
                continue
            self.td_codes[code] = RedemptionCodeRecord(
                code=code,
                faceValue=face_value,
                batch=batch,
                status="unused",
                createdAt=stamp,
            )
            added += 1
        return {"added": added, "duplicate": duplicate, "received": len(rows)}

    def put_tokendance_payment(self, record: TokendancePaymentRecord) -> None:
        existing = self.td_payments.get(record.sessionId)
        if existing is not None:
            record = record.model_copy(update={"createdAt": existing.createdAt})
        self.td_payments[record.sessionId] = record

    def tokendance_payment(self, session_id: str) -> TokendancePaymentRecord | None:
        return self.td_payments.get(session_id)

    def list_tokendance_payments(
        self,
        *,
        account_id: str | None = None,
        status: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[TokendancePaymentRecord]:
        rows = sorted(
            self.td_payments.values(), key=lambda item: item.createdAt, reverse=True
        )
        if account_id:
            rows = [item for item in rows if item.accountId == account_id]
        if status:
            rows = [item for item in rows if item.status == status]
        return rows[offset : offset + limit]

    def pending_tokendance_payments(
        self, *, older_than: str, limit: int = 100
    ) -> list[TokendancePaymentRecord]:
        rows = [
            item
            for item in self.td_payments.values()
            if item.status == "pending" and item.createdAt < older_than
        ]
        return sorted(rows, key=lambda item: item.createdAt)[:limit]

    def claim_redemption_code(
        self,
        account_id: str,
        *,
        batch: str | None = None,
        face_value: int | None = None,
        exclude_batches: list[str] | None = None,
    ) -> RedemptionCodeRecord | None:
        stamp = iso(now())
        if self.code_of_account(account_id) is not None:
            return None
        for code in sorted(self.td_codes, key=lambda key: self.td_codes[key].createdAt):
            record = self.td_codes[code]
            if record.status != "unused":
                continue
            if batch and record.batch != batch:
                continue
            if face_value and record.faceValue != face_value:
                continue
            if exclude_batches and record.batch in exclude_batches:
                continue
            record.status = "claimed"
            record.accountId = account_id
            record.claimedAt = stamp
            return record
        return None

    def redemption_code(self, code: str) -> RedemptionCodeRecord | None:
        return self.td_codes.get(code)

    def code_batches(self) -> list[dict[str, object]]:
        grouped: dict[str, list[RedemptionCodeRecord]] = {}
        for record in self.td_codes.values():
            grouped.setdefault(record.batch, []).append(record)
        rows: list[dict[str, object]] = []
        for batch in sorted(grouped):
            records = grouped[batch]
            faces = [record.faceValue for record in records]
            rows.append(
                {
                    "batch": batch,
                    "faceValueMin": min(faces),
                    "faceValueMax": max(faces),
                    "total": len(records),
                    "unused": sum(1 for record in records if record.status == "unused"),
                }
            )
        return rows

    def mark_redemption_code(
        self,
        code: str,
        status: str,
        *,
        credits: int | None = None,
        note: str | None = None,
    ) -> None:
        record = self.td_codes.get(code)
        if record is None:
            return
        record.status = status  # type: ignore[assignment]
        if credits is not None:
            record.credits = credits
        if note is not None:
            record.note = note[:200]
        if status == "redeemed":
            record.redeemedAt = iso(now())

    def code_of_account(self, account_id: str) -> RedemptionCodeRecord | None:
        rows = [
            record
            for record in self.td_codes.values()
            if record.accountId == account_id
            and record.status in ("claimed", "redeemed", "pending")
        ]
        rows.sort(key=lambda row: row.createdAt, reverse=True)
        return rows[0] if rows else None

    def redemption_stats(self) -> dict[str, int]:
        stats = {"unused": 0, "claimed": 0, "redeemed": 0, "invalid": 0, "pending": 0}
        for record in self.td_codes.values():
            stats[record.status] = stats.get(record.status, 0) + 1
        return stats

    def list_redemption_codes(
        self, *, status: str | None = None, limit: int = 200
    ) -> list[RedemptionCodeRecord]:
        rows = [
            record
            for record in self.td_codes.values()
            if status is None or record.status == status
        ]
        rows.sort(key=lambda row: row.createdAt, reverse=True)
        return rows[:limit]

    def put_tokendance_usage(self, record: TokendanceUsageRecord) -> None:
        self.td_usage[(record.accountId, record.windowKey)] = record

    def tokendance_usage(
        self, account_id: str, window_key: str = "7d"
    ) -> TokendanceUsageRecord | None:
        return self.td_usage.get((account_id, window_key))

    def list_tokendance_usage(
        self, window_key: str = "7d", limit: int = 500
    ) -> list[TokendanceUsageRecord]:
        rows = [row for (_, key), row in self.td_usage.items() if key == window_key]
        rows.sort(key=lambda row: row.cost, reverse=True)
        return rows[:limit]

    # —— 序列化 ——

    def next_number(self) -> str:
        return f"VIBE-{len(self.works) + 1:03d}"


def public_status(status: str) -> PublicWorkStatus:
    """内部四态 → 公开三态：rejected/halted 对外一律说 paused，不吐原因。"""
    if status == "listed":
        return "listed"
    if status == "pending":
        return "pending"
    return "paused"


def public_work(record: WorkRecord) -> Work:
    return Work(
        workId=record.workId,
        number=record.number,
        title=record.title,
        description=record.description,
        category=record.category,
        coverUrl=record.coverUrl,
        demoUrl=record.demoUrl,
        videoUrl=record.videoUrl,
        tokenPay=record.tokenPay,
        tokendanceTrack=record.tokendanceTrack,
        modelSlug=record.modelSlug,
        author=record.author,
        authorId=record.authorId,
        avatarUrl=record.avatarUrl,
        status=public_status(record.status),
        createdAt=record.createdAt,
    )


def admin_work(record: WorkRecord) -> WorkAdmin:
    return WorkAdmin(
        **public_work(record).model_dump(),
        appUrl=record.appUrl,
        rejectReason=record.rejectReason,
        haltedReason=record.haltedReason,
    )


def review_row(record: ReviewRecord, works: dict[str, WorkRecord], accounts: dict[str, AccountRecord]) -> ReviewRow:
    work = works.get(record.workId)
    account = accounts.get(record.accountId)
    return ReviewRow(
        reviewId=record.reviewId,
        workId=record.workId,
        title=work.title if work else "",
        number=work.number if work else "",
        nickname=account.nickname if account else "",
        avatarUrl=account.avatarUrl if account else None,
        comment=record.comment,
        createdAt=record.createdAt,
    )


store = Store()
