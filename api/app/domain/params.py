"""发钞与挂牌参数：env 给默认值，运营后台可覆盖，改完 10 秒内生效。

和 `domain/window.py` 一套机制（存 `event_settings` 表、进程内缓存），区别只是字段类型：
这里是整数与一个时间点。之所以允许改：

- 初始张数：开盘前想给种子用户多加一张，不该为这个重启容器；
- 每日分享上限：防刷压力大时临时收紧；
- 挂牌截止：12.20 收作品，实际排期挪一天也不该发版。

`note_value`（开局发放面额，1 张 = 100 算力币）刻意不可改：开局余额按「张数 × 面额」发放，
它已经写进历史持仓账目，活动期改动会让发放口径说不清，所以只在 env 里留死。
注资/改投自 #108 起不再按面额取整：1 算力币起任意整数（对齐规则页「1 币 = 1 票」）。
"""

from __future__ import annotations

import json
import time
from datetime import datetime

from app.config import CN, event_config
from app.store import store

SETTINGS_KEY = "params"
_TTL = 10.0
_cache: tuple[float, dict[str, object]] | None = None

INT_FIELDS: dict[str, tuple[str, int, int]] = {
    # 对外字段名: (config 字段名, 最小值, 最大值)
    "initialNotes": ("initial_notes", 0, 10),
    "shareDailyLimit": ("share_daily_bonus_limit", 0, 10),
}
DT_FIELDS: dict[str, str] = {
    # 挂牌截止：默认与开盘同一时刻，之后只接受审核通过的存量作品
    "submitUntil": "opens_at",
}


def _parse_dt(value: str | datetime) -> datetime:
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=CN)


def defaults() -> dict[str, object]:
    merged: dict[str, object] = {
        name: int(getattr(event_config, field)) for name, (field, _, _) in INT_FIELDS.items()
    }
    merged.update({name: getattr(event_config, field) for name, field in DT_FIELDS.items()})
    return merged


def _read_raw() -> str | None:
    try:
        return store.get_setting(SETTINGS_KEY)
    except Exception:  # noqa: BLE001 - 配置读失败降级成默认值，不能把接口打挂
        return None


def _load() -> dict[str, object]:
    merged = defaults()
    raw = _read_raw()
    if not raw:
        return merged
    try:
        saved = json.loads(raw)
    except ValueError:
        return merged
    if not isinstance(saved, dict):
        return merged
    for name, (_, low, high) in INT_FIELDS.items():
        value = saved.get(name)
        if isinstance(value, int) and low <= value <= high:
            merged[name] = value
    for name in DT_FIELDS:
        value = saved.get(name)
        if isinstance(value, str) and value:
            try:
                merged[name] = _parse_dt(value)
            except ValueError:
                continue
    return merged


def current() -> dict[str, object]:
    global _cache
    if _cache is not None and time.monotonic() - _cache[0] < _TTL:
        return dict(_cache[1])
    value = _load()
    _cache = (time.monotonic(), value)
    return dict(value)


def overridden() -> bool:
    return bool(_read_raw())


def initial_notes() -> int:
    return int(current()["initialNotes"])


def share_daily_limit() -> int:
    return int(current()["shareDailyLimit"])


def submit_until() -> datetime:
    return _parse_dt(current()["submitUntil"])  # type: ignore[arg-type]


def apply(changes: dict[str, object | None]) -> dict[str, object]:
    """覆盖若干参数；传 None 表示该字段回落到 env 默认值。"""
    merged = current()
    for name, value in changes.items():
        if name in INT_FIELDS:
            _, low, high = INT_FIELDS[name]
            if value is None:
                merged[name] = getattr(event_config, INT_FIELDS[name][0])
            else:
                number = int(value)  # type: ignore[arg-type]
                if not low <= number <= high:
                    raise ValueError(f"{name} 必须在 {low}–{high} 之间")
                merged[name] = number
        elif name in DT_FIELDS:
            merged[name] = (
                getattr(event_config, DT_FIELDS[name]) if value is None else _parse_dt(value)  # type: ignore[arg-type]
            )
        else:
            raise KeyError(name)

    payload = {
        name: (value.isoformat() if isinstance(value, datetime) else int(value))  # type: ignore[arg-type]
        for name, value in merged.items()
    }
    store.put_setting(SETTINGS_KEY, json.dumps(payload, ensure_ascii=False, sort_keys=True))
    global _cache
    _cache = None
    return merged


def reset() -> dict[str, object]:
    store.delete_setting(SETTINGS_KEY)
    global _cache
    _cache = None
    return current()


def invalidate() -> None:
    """测试用：丢掉进程内缓存。"""
    global _cache
    _cache = None
