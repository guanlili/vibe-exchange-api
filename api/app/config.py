"""活动规则与时间口径。

数值来源：《2026 Vibe 年度小赏｜百万算力投资人计划｜开发拆解》12.14 会议结论。
所有时间按北京时间（UTC+8）理解，与服务器所在时区无关。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

CN = timezone(timedelta(hours=8))

# 前端 client.ts 里 eventId 写死为 "vibe-2026"，历史文档写作 "vibe2026"。
# 两个都收，规范值取带横线的那个，新代码别再写死另一种写法。
EVENT_ID = "vibe-2026"
EVENT_ID_ALIASES: frozenset[str] = frozenset({"vibe-2026", "vibe2026"})


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_dt(name: str, default: datetime) -> datetime:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    parsed = datetime.fromisoformat(raw)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=CN)


@dataclass(frozen=True, slots=True)
class EventConfig:
    event_id: str = EVENT_ID
    # 登录即领 300 算力币（1 算力币 = 1 票），不可提现
    initial_notes: int = 3
    note_value: int = 100
    # 每自然日分享拉新有效点击最多再发 300 算力币；不做签到
    share_daily_bonus_limit: int = 3
    max_works_per_creator: int = 3
    # 每次投票或改投都要带评语，去空白后至少 8 字
    min_comment_chars: int = 8
    reallocation_limit: int = 3

    opens_at: datetime = datetime(2026, 12, 21, 0, 0, tzinfo=CN)
    # 12/28 起锁仓：禁改投，但仍可投新票
    reallocate_until: datetime = datetime(2026, 12, 28, 0, 0, tzinfo=CN)
    # 12/30 24:00 截止，未投出的钞票作废
    close_at: datetime = datetime(2026, 12, 31, 0, 0, tzinfo=CN)
    awards_at: datetime = datetime(2026, 12, 31, 20, 0, tzinfo=CN)

    # 口径待确认：12.14 结论只说「每次投票用 1 张」，没限制同一作品多次投票；
    # 但前端 mock 与散户直觉都是「每件投一次，想改就改投」。先按 true 跑，
    # 产品拍板后改这一行（或 VIBE_ONCE_PER_WORK=false）即可。
    once_per_work: bool = _env_bool("VIBE_ONCE_PER_WORK", True)


def _load_config() -> EventConfig:
    # slots=True 的默认值挂在描述符上，必须先从实例取出来再用
    base = EventConfig()
    return EventConfig(
        opens_at=_env_dt("VIBE_OPENS_AT", base.opens_at),
        reallocate_until=_env_dt("VIBE_REALLOCATE_UNTIL", base.reallocate_until),
        close_at=_env_dt("VIBE_CLOSE_AT", base.close_at),
        awards_at=_env_dt("VIBE_AWARDS_AT", base.awards_at),
    )


event_config = _load_config()

Phase = Literal["before_open", "voting", "locked", "closed"]


def phase_at(now: datetime) -> Phase:
    """阶段判定；时间点以 `app.domain.window` 为准（env 默认 + 后台覆盖）。

    这里延迟 import，避免 config ←→ window ←→ store 的循环依赖。
    """
    from app.domain.window import current as current_window

    window = current_window()
    if now < window["opensAt"]:
        return "before_open"
    if now < window["reallocateUntil"]:
        return "voting"
    if now < window["closeAt"]:
        return "locked"
    return "closed"


def rankings_hidden_at(now: datetime) -> bool:
    """12/28–12/30 隐藏排名，12/31 放榜后才公开。"""
    from app.domain.window import current as current_window

    window = current_window()
    return window["reallocateUntil"] <= now < window["awardsAt"]


def beijing_day(now: datetime) -> str:
    """自然日（北京时间），用于分享发钞的每日封顶。"""
    return now.astimezone(CN).strftime("%Y-%m-%d")


@dataclass(slots=True)
class RuntimeFlags:
    """运行期开关，运营后台 PATCH /admin/event 可改。"""

    # 关掉后所有写操作返回 EVENT_CLOSED，用于开盘前演练与异常熔断
    trading_enabled: bool = True
    awards_published: bool = False
    headline: str = "挂牌大厅开放中，年度榜单将在 12 月 31 日揭晓。"
    pick_of_the_day: str = ""

    def reset(self) -> None:
        default = RuntimeFlags()
        self.trading_enabled = default.trading_enabled
        self.awards_published = default.awards_published
        self.headline = default.headline
        self.pick_of_the_day = default.pick_of_the_day


runtime_flags = RuntimeFlags()
