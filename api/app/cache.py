"""进程内 60 秒缓存：只给「所有人看到同一份」的聚合接口用。

缓存什么、不缓存什么：
- 只缓存 `/market`、`/rankings`（大盘与榜单）。这两支要遍历全部账号和持仓，
  是活动期最贵、也最不怕 60 秒延迟的接口。
- 绝不缓存带身份的数据（钱包、我的持仓、我的评语）——那会把 A 的余额给到 B。

失效方式：任何写操作调 `bump()`，版本号加一，旧 key 自然取不到；两个 worker
各自持有一份缓存，所以跨 worker 最坏情况是 60 秒的最终一致，这个代价可接受。
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Any

DEFAULT_TTL = float(os.getenv("VIBE_CACHE_SECONDS", "60"))


class TTLCache:
    def __init__(self, ttl: float = DEFAULT_TTL) -> None:
        self.ttl = ttl
        self._version = 0
        self._items: dict[str, tuple[float, Any]] = {}

    @property
    def version(self) -> int:
        return self._version

    def bump(self) -> None:
        self._version += 1
        self._items.clear()

    def get(self, key: str) -> Any | None:
        item = self._items.get(key)
        if item is None:
            return None
        expires_at, value = item
        if expires_at < time.monotonic():
            self._items.pop(key, None)
            return None
        return value

    def set(self, key: str, value: Any) -> None:
        if self.ttl <= 0:
            return
        self._items[key] = (time.monotonic() + self.ttl, value)

    def get_or_build(self, key: str, producer: Callable[[], Any]) -> Any:
        cached = self.get(key)
        if cached is not None:
            return cached
        value = producer()
        self.set(key, value)
        return value

    def reset(self) -> None:
        self.bump()


cache = TTLCache()


def bump() -> None:
    cache.bump()
