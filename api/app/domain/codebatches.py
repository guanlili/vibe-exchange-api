"""兑换码批次开关：运营可一键停发某一批码。

2026-12-20 加。开工前的问题是「某批码出问题、或者在别的渠道发过了，怎么立刻停」——
之前只能去数据库改 status，或者删码，容易误伤已领的人。

做法：把「停发批次名」存进 `event_settings`（与 `domain/params.py`、`domain/window.py`
同一套 KV + 进程内 10 秒缓存），领码时把停发批次排除在候选之外。

边界：
- 只影响**还没被领走**的码，已经领走的照旧；
- 读配置失败降级成「没有停发的批次」，不能因为一个 KV 读失败把领码打挂。
"""

from __future__ import annotations

import json
import time

from app.store import store

SETTING_KEY = "tokendance.closed_batches"
_TTL = 10.0
_cache: tuple[float, frozenset[str]] | None = None


def _load() -> frozenset[str]:
    global _cache
    now = time.monotonic()
    if _cache is not None and now - _cache[0] < _TTL:
        return _cache[1]
    try:
        raw = store.get_setting(SETTING_KEY) or "[]"
        parsed = json.loads(raw)
        closed = frozenset(str(item) for item in parsed if str(item).strip())
    except Exception:  # noqa: BLE001 - 配置读失败按「全部开放」处理
        closed = frozenset()
    _cache = (now, closed)
    return closed


def closed() -> frozenset[str]:
    """当前停发的批次名集合。"""
    return _load()


def set_closed(batch: str, is_closed: bool) -> frozenset[str]:
    """停发 / 恢复一个批次，返回变更后的集合。"""
    global _cache
    current = set(_load())
    if is_closed:
        current.add(batch)
    else:
        current.discard(batch)
    store.put_setting(SETTING_KEY, json.dumps(sorted(current), ensure_ascii=False))
    _cache = (time.monotonic(), frozenset(current))
    return frozenset(current)
