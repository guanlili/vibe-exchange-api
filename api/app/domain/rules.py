"""纯规则校验：不读存储、不写库，只吃上下文，抛 ApiError。

对应 12.14 会议锁死的口径。改规则只改本文件，路由与测试都要跟着过一遍。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlparse

from app.config import event_config, phase_at, runtime_flags
from app.domain.clock import now
from app.domain.moderation import assert_clean, assert_length
from app.errors import ApiError, closed, conflict, forbidden, invalid
from app.models import AccountRecord, WorkRecord

_WHITESPACE = re.compile(r"\s+")


def assert_work_copy(title: str, description: str) -> None:
    """挂牌文案：长度 + 内容安全（作品名会出现在公开榜单上）。"""
    assert_length(title, 40, "作品名")
    assert_length(description, 800, "作品介绍")
    assert_clean(title, "作品名")
    assert_clean(description, "作品介绍")


def comment_chars(comment: str) -> int:
    """评语字数：去掉所有空白后按字符计（与前端 maxLength 口径一致）。"""
    return len(_WHITESPACE.sub("", str(comment or "")))


def ensure_trading() -> None:
    """运营总开关：演练或熔断时关掉，所有写操作一律拒绝。"""
    if not runtime_flags.trading_enabled:
        raise closed("活动当前已暂停交易，请稍后再试")


def ensure_voting(moment: datetime | None = None) -> None:
    """只在投票期（开盘 ~ 锁仓前）放行。

    分享发钞这类「能凭空加票」的动作必须卡在这里：开盘前注册能拿初始 3 张，
    若分享也放开，攒到 12/21 开盘就比后来者多十几张票，等于提前抢跑。
    """
    ensure_trading()
    phase = phase_at(moment or now())
    if phase == "before_open":
        raise conflict("活动还没开盘", "EVENT_NOT_OPEN")
    if phase != "voting":
        raise closed("已封榜锁仓，不能再领票或投票")


def assert_comment(comment: str, minimum: int | None = None) -> None:
    limit = event_config.min_comment_chars if minimum is None else minimum
    size = comment_chars(comment)
    if size < limit:
        raise invalid(f"评语至少 {limit} 字，现在是 {size} 字", "COMMENT_TOO_SHORT")


def assert_demo_url(url: str) -> None:
    """演示地址是不可信外链：只收 http/https，挡住 javascript: 与相对路径。"""
    raw = str(url or "").strip()
    if not raw:
        raise invalid("缺少演示链接")
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise invalid("演示地址必须是 http:// 或 https:// 开头的完整链接", "DEMO_URL_INVALID")


def assert_app_url(url: str | None) -> None:
    """观猹 App URL：TokenPay 按完整地址归集调用，所以必须是稳定、唯一的完整地址。

    比演示地址更严一点：不允许带用户名密码、不允许带 #片段——归因是按字符串
    匹配的，带 # 的地址用户复制时极易少一段，统计会悄悄丢。
    """
    raw = str(url or "").strip()
    if not raw:
        raise invalid("参评「2026 Token 老吃家」需要填写 App URL", "APP_URL_MISSING")
    if len(raw) > 300:
        raise invalid("App URL 太长（≤300 字符）", "APP_URL_INVALID")
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise invalid("App URL 必须是 http:// 或 https:// 开头的完整地址", "APP_URL_INVALID")
    if parsed.username or parsed.password:
        raise invalid("App URL 里不要带账号密码", "APP_URL_INVALID")
    if parsed.fragment:
        raise invalid("App URL 不要带 # 片段，复制时容易丢，统计会对不上", "APP_URL_INVALID")


def assert_model_slug(model: str | None) -> None:
    """作品指定的模型名：玩家看到的就是这个，不能空着让人猜。"""
    raw = str(model or "").strip()
    if not raw:
        raise invalid("参评「2026 Token 老吃家」需要填写作品指定的模型", "MODEL_MISSING")
    if len(raw) > 64:
        raise invalid("模型名太长（≤64 字符）", "MODEL_INVALID")


def assert_note_amount(amount: int, balance: int) -> None:
    if not isinstance(amount, int) or amount <= 0:
        raise invalid("注资金额必须是正整数")
    if amount % event_config.note_value != 0:
        raise invalid(
            f"每次注资 {event_config.note_value} 算力币起，金额必须是 {event_config.note_value} 的整数倍"
        )
    if amount > balance:
        raise invalid("算力币余额不足", "INSUFFICIENT_BALANCE")


@dataclass(frozen=True, slots=True)
class InvestContext:
    account: AccountRecord
    work: WorkRecord
    amount: int
    comment: str
    # 已持有的不同作品数
    distinct_holdings: int
    now: datetime
    # 是否允许对同一作品重复投票（口径待确认，见 config.once_per_work）
    once_per_work: bool
    already_invested: bool


def assert_invest(ctx: InvestContext) -> None:
    ensure_trading()

    phase = phase_at(ctx.now)
    if phase == "before_open":
        raise conflict("活动还没开盘", "EVENT_NOT_OPEN")
    if phase == "closed":
        raise closed("本期活动已结束，12 月 31 日揭晓结果")

    if ctx.work.status == "halted":
        raise conflict("该作品异动停牌复核中，暂停注资", "WORK_HALTED")
    if ctx.work.status != "listed":
        raise invalid("该作品未上架", "WORK_NOT_LISTED")
    if ctx.work.authorId == ctx.account.accountId:
        raise forbidden("不能给自己的作品注资")

    assert_note_amount(ctx.amount, ctx.account.balance)
    assert_comment(ctx.comment)
    assert_clean(ctx.comment, "评语")

    if ctx.once_per_work and ctx.already_invested:
        raise conflict("同一件作品只能投一次，想调整请用改投", "ALREADY_INVESTED")

    # 把余额一次花光时，必须累计支持过 ≥2 件不同作品（本次计入）
    if ctx.amount == ctx.account.balance:
        projected = ctx.distinct_holdings + (0 if ctx.already_invested else 1)
        if projected < 2:
            raise invalid("余额花到 0 前，至少要支持 2 件不同作品", "POLICY_DIVERSIFY")


@dataclass(frozen=True, slots=True)
class ReallocateContext:
    account: AccountRecord
    from_work_id: str
    to_work_id: str | None
    amount: int
    from_amount: int
    to_work: WorkRecord | None
    now: datetime


def assert_reallocate(ctx: ReallocateContext) -> None:
    ensure_trading()

    if phase_at(ctx.now) != "voting":
        raise ApiError("REALLOCATE_LOCKED", "12 月 28 日起已锁仓，不能再改投", 409)
    if ctx.account.reallocationsUsed >= event_config.reallocation_limit:
        raise conflict(
            f"改投次数已用完（上限 {event_config.reallocation_limit} 次）",
            "REALLOCATE_EXHAUSTED",
        )
    if ctx.from_amount <= 0:
        raise invalid("这件作品没有可改投的持仓")
    if (
        not isinstance(ctx.amount, int)
        or ctx.amount <= 0
        or ctx.amount % event_config.note_value != 0
    ):
        raise invalid(f"改投金额必须是 {event_config.note_value} 算力币的整数倍")
    if ctx.amount > ctx.from_amount:
        raise invalid("改投金额超过该作品持仓")
    if ctx.to_work_id == ctx.from_work_id:
        raise invalid("请选择另一件作品")
    if ctx.to_work_id:
        if ctx.to_work is None or ctx.to_work.status != "listed":
            raise invalid("目标作品未上架", "WORK_NOT_LISTED")
        if ctx.to_work.authorId == ctx.account.accountId:
            raise forbidden("不能改投到自己的作品")


def assert_refund_keeps_diversification(distinct_holdings: int) -> None:
    """改投退回余额时，仍要守住「只有 1 件作品时不能把余额腾空」的分批原则。"""
    if distinct_holdings < 2:
        raise invalid("只持有 1 件作品时，改投不能退回余额", "POLICY_DIVERSIFY")
