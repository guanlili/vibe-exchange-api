"""数据库连接：一个进程一个 Engine，一次请求一个 Session。

- `DATABASE_URL` 形如 `postgresql+psycopg://vibe:pass@db:5432/vibe`
- 测试用 SQLite（`sqlite+pysqlite:///:memory:`），靠 StaticPool 让多线程共用一个内存库，
  这样 FastAPI 的线程池与测试主线程看到的是同一份数据
- `pool_pre_ping=True`：活动期数据库重启/网络抖动时，连接池里的死连接会被换掉，
  而不是把 500 抛给用户
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

_engine: Engine | None = None
_factory: sessionmaker[Session] | None = None
_url: str | None = None


def database_url() -> str:
    """当前库地址。没配 `DATABASE_URL` 时返回内存 SQLite（仅用于单测/本地演示）。"""
    return os.getenv("DATABASE_URL", "").strip()


def _build(url: str) -> tuple[Engine, sessionmaker[Session]]:
    if url.startswith("sqlite"):
        engine = create_engine(
            url,
            future=True,
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
    else:
        engine = create_engine(
            url,
            future=True,
            pool_pre_ping=True,
            pool_size=int(os.getenv("DB_POOL_SIZE", "5")),
            max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "5")),
            pool_recycle=1800,
        )
    return engine, sessionmaker(bind=engine, expire_on_commit=False, future=True)


def engine() -> Engine:
    global _engine, _factory, _url
    url = database_url()
    if not url:
        raise RuntimeError("未配置 DATABASE_URL")
    if _engine is None or _url != url:
        _engine, _factory = _build(url)
        _url = url
    return _engine


def configure(url: str | None = None) -> Engine:
    """显式切换库（测试用）。传空串则清空，下次访问时重建。"""
    global _engine, _factory, _url
    target = (url or "").strip()
    if target:
        os.environ["DATABASE_URL"] = target
    _engine, _factory, _url = None, None, None
    return engine() if target else None  # type: ignore[return-value]


@contextmanager
def session() -> Iterator[Session]:
    """一次事务：正常提交，异常回滚。"""
    if _factory is None:
        engine()
    assert _factory is not None
    db = _factory()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@contextmanager
def read_only() -> Iterator[Session]:
    """只读一次：查完回滚，不产生提交。

    给「每个请求都要查一下账号」这类热路径用：`session()` 即使只做 SELECT 也会
    BEGIN/COMMIT 一次，双 worker + 每次轮询三次查询，等于白白多出一堆事务。
    注意：block 里必须把需要的字段全部取出来（本函数返回即回滚），
    回滚后再碰 ORM 对象会因过期而报 DetachedInstanceError。
    """
    if _factory is None:
        engine()
    assert _factory is not None
    db = _factory()
    try:
        yield db
    finally:
        db.rollback()
        db.close()


def reset_engine() -> None:
    global _engine, _factory, _url
    if _engine is not None:
        _engine.dispose()
    _engine, _factory, _url = None, None, None
