"""可拨动的时钟。

用途有两个：单测里固定到某个阶段；开盘前演练用 VIBE_CLOCK 模拟 12/28 锁仓、
12/31 收盘，不用改系统时间。
"""

from __future__ import annotations

import os
from datetime import UTC, datetime

from app.config import CN

_override: datetime | None = None


def _parse(value: str | datetime) -> datetime:
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=CN)


def set_clock(value: str | datetime | None) -> None:
    global _override
    _override = None if value is None else _parse(value)


def now() -> datetime:
    if _override is not None:
        return _override
    return datetime.now(CN)


def iso(value: datetime) -> str:
    """统一输出 UTC 的 ISO8601（带 Z），前端 new Date() 可直接解析。"""
    utc = value.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


_boot = os.getenv("VIBE_CLOCK", "").strip()
if _boot:
    set_clock(_boot)
