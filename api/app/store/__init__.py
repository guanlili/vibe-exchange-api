"""存储层出口。

一个进程只实例化一种存储，路由层拿到的永远是同一个 `store`：

- `VIBE_STORE=sql` 或配了 `DATABASE_URL` → `SqlStore`（Postgres 生产 / SQLite 单测）
- 否则 → `MemoryStore`（最快，跑规则单测和不接库的演示）

`store` 是个代理对象，`__getattr__` 转给当前实现，所以 `from app.store import store`
在两种实现下写法完全一样；测试里 `configure_store()` 可以在用例之间切换。
"""

from __future__ import annotations

import os

from app.store.memory import Store as MemoryStore
from app.store.memory import (
    admin_work,
    categories,
    public_status,
    public_work,
    review_row,
)
from app.store.sql import SqlStore

Impl = MemoryStore | SqlStore


def _wanted() -> str:
    raw = os.getenv("VIBE_STORE", "").strip().lower()
    if raw in {"sql", "memory"}:
        return raw
    return "sql" if os.getenv("DATABASE_URL", "").strip() else "memory"


class _StoreProxy:
    """把属性访问转给当前实现；切换实例时不需要重新 import。"""

    _impl: Impl

    def __init__(self) -> None:
        self._impl = self._build()

    @staticmethod
    def _build() -> Impl:
        return SqlStore() if _wanted() == "sql" else MemoryStore()

    def reconfigure(self) -> Impl:
        self._impl = self._build()
        return self._impl

    def __getattr__(self, name: str):
        return getattr(self._impl, name)


store = _StoreProxy()


def configure_store(kind: str | None = None) -> Impl:
    """测试/运维用：切换存储实现并重置。"""
    if kind:
        os.environ["VIBE_STORE"] = kind
    impl = store.reconfigure()
    impl.reset()
    return impl


__all__ = [
    "store",
    "configure_store",
    "categories",
    "public_work",
    "public_status",
    "admin_work",
    "review_row",
]
