"""测试夹具：每个用例都用干净的 SQLite 库、固定的时钟。

单测故意走 SQL 存储（`VIBE_STORE=sql` + 内存 SQLite），而不是内存实现：
线上跑的是数据库，只有这样才能把「隐式改对象却忘了落库」这类问题挡在测试里。
`VIBE_STORE=memory` 仍可用于不接库的快速演示。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("VIBE_STORE", "sql")
os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///:memory:")
# 单测不要起后台快照循环：快照逻辑单独按函数测，不靠定时器
os.environ.setdefault("VIBE_SNAPSHOT_ENABLED", "0")
# 后台令牌带「运营密钥指纹」，测试里给一个固定密钥，免得每个用例都自己配
os.environ.setdefault("VIBE_ADMIN_SECRET", "test-admin-secret")

from app.config import runtime_flags  # noqa: E402
from app.domain import autofuse as autofuse_domain
from app.domain import awards as awards_domain  # noqa: E402
from app.domain import identity as identity_domain  # noqa: E402
from app.domain import limits as limits_domain  # noqa: E402
from app.domain import params as params_domain  # noqa: E402
from app.domain import rulecopy  # noqa: E402
from app.domain import window as window_domain  # noqa: E402
from app.domain.clock import set_clock  # noqa: E402
from app.main import create_app  # noqa: E402
from app.security.ratelimit import limiter  # noqa: E402
from app.store import store  # noqa: E402

API = "/api/v1/events/vibe-2026"
VOTING = "2026-12-22T10:00:00+08:00"
LOCKED = "2026-12-29T10:00:00+08:00"


@pytest.fixture(autouse=True)
def clean_state():
    store.reset()
    autofuse_domain.invalidate()
    identity_domain.invalidate()
    window_domain.invalidate()
    params_domain.invalidate()
    awards_domain.invalidate()
    limits_domain.invalidate()
    rulecopy.invalidate()
    limiter.reset()
    runtime_flags.reset()
    set_clock(VOTING)
    # 默认挂牌截止时间按「活动收盘」放宽，避免每个用例都要先改参数；
    # 挂牌窗口本身的拒绝逻辑在 test_event_params.py 里单独验。
    params_domain.apply({"submitUntil": LOCKED})
    yield
    set_clock(None)
    store.reset()
    autofuse_domain.invalidate()
    identity_domain.invalidate()
    window_domain.invalidate()
    params_domain.invalidate()
    awards_domain.invalidate()
    limits_domain.invalidate()
    rulecopy.invalidate()
    limiter.reset()
    runtime_flags.reset()


@pytest.fixture()
def client() -> TestClient:
    with TestClient(create_app()) as instance:
        yield instance


def auth(account_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer dev:{account_id}"}
