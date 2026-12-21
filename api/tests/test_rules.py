"""规则层单测：对应 12.14 口径，一条规则一个用例。"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest

from app.config import CN, event_config
from app.domain.rules import (
    InvestContext,
    ReallocateContext,
    assert_comment,
    assert_demo_url,
    assert_invest,
    assert_reallocate,
)
from app.errors import ApiError
from app.models import AccountRecord, WorkRecord

VOTING = datetime(2026, 12, 22, 10, 0, tzinfo=CN)
LOCKED = datetime(2026, 12, 29, 10, 0, tzinfo=CN)


def account(**over) -> AccountRecord:
    data = {
        "accountId": "u1",
        "nickname": "投资人",
        "balance": 300,
        "reallocationsUsed": 0,
        "createdAt": "2026-12-21T00:00:00.000Z",
    }
    return AccountRecord(**{**data, **over})


def work(**over) -> WorkRecord:
    data = {
        "workId": "w-1",
        "number": "VIBE-001",
        "title": "猫猫驾驶舱",
        "category": "游戏",
        "demoUrl": "https://example.com",
        "author": "阿木",
        "authorId": "creator-1",
        "status": "listed",
        "createdAt": "2026-12-21T00:00:00.000Z",
    }
    return WorkRecord(**{**data, **over})


def ctx(**over) -> InvestContext:
    base = InvestContext(
        account=account(),
        work=work(),
        amount=100,
        comment="这个作品真的很有意思",
        distinct_holdings=0,
        now=VOTING,
        once_per_work=True,
        already_invested=False,
    )
    return replace(base, **over) if over else base


def code(fn) -> str:
    try:
        fn()
        return "ok"
    except ApiError as exc:
        return exc.code


def test_comment_counts_without_whitespace() -> None:
    assert code(lambda: assert_comment("  好 看 ")) == "COMMENT_TOO_SHORT"
    assert code(lambda: assert_comment("这个作品真的很好看")) == "ok"


def test_amount_must_be_multiple_of_100_and_within_balance() -> None:
    assert code(lambda: assert_invest(ctx(amount=150))) == "INVALID_ARGUMENT"
    assert code(lambda: assert_invest(ctx(amount=400))) == "INSUFFICIENT_BALANCE"
    assert code(lambda: assert_invest(ctx(amount=100))) == "ok"


def test_cannot_invest_in_own_work() -> None:
    assert code(lambda: assert_invest(ctx(work=work(authorId="u1")))) == "FORBIDDEN"


def test_spending_whole_balance_needs_two_distinct_works() -> None:
    # 首投就花光 300：只持 1 件，拦截
    assert code(lambda: assert_invest(ctx(amount=300, account=account(balance=300)))) == "POLICY_DIVERSIFY"
    # 已持 1 件，再投 200 花光：共 2 件，放行
    assert (
        code(
            lambda: assert_invest(
                ctx(amount=200, distinct_holdings=1, account=account(balance=200))
            )
        )
        == "ok"
    )


def test_repeated_invest_rejected_when_once_per_work() -> None:
    assert code(lambda: assert_invest(ctx(already_invested=True))) == "ALREADY_INVESTED"
    # 口径改成允许重复投票时，同一个上下文应当放行
    assert code(lambda: assert_invest(ctx(already_invested=True, once_per_work=False))) == "ok"


def test_phase_gates() -> None:
    before = datetime(2026, 12, 20, 10, 0, tzinfo=CN)
    after = datetime(2026, 12, 31, 10, 0, tzinfo=CN)
    assert code(lambda: assert_invest(ctx(now=before))) == "EVENT_NOT_OPEN"
    assert code(lambda: assert_invest(ctx(now=after))) == "EVENT_CLOSED"
    # 锁仓期仍可投新票
    assert code(lambda: assert_invest(ctx(now=LOCKED))) == "ok"


def test_reallocate_rules() -> None:
    def reallocate(**over):
        base = dict(
            account=account(),
            from_work_id="w-1",
            to_work_id="w-2",
            amount=100,
            from_amount=200,
            to_work=work(workId="w-2"),
            now=VOTING,
        )
        return assert_reallocate(ReallocateContext(**{**base, **over}))

    assert code(reallocate) == "ok"
    assert code(lambda: reallocate(now=LOCKED)) == "REALLOCATE_LOCKED"
    assert (
        code(lambda: reallocate(account=account(reallocationsUsed=event_config.reallocation_limit)))
        == "REALLOCATE_EXHAUSTED"
    )
    assert code(lambda: reallocate(amount=300)) == "INVALID_ARGUMENT"
    assert code(lambda: reallocate(to_work_id="w-1")) == "INVALID_ARGUMENT"
    assert code(lambda: reallocate(to_work=work(workId="w-2", authorId="u1"))) == "FORBIDDEN"


@pytest.mark.parametrize(
    "url",
    ["javascript:alert(1)", "ftp://example.com/a", "example.com", ""],
)
def test_demo_url_must_be_http(url: str) -> None:
    assert code(lambda: assert_demo_url(url)) in {"DEMO_URL_INVALID", "INVALID_ARGUMENT"}


def test_demo_url_accepts_https() -> None:
    assert code(lambda: assert_demo_url("https://linkgen.cc/vibe/")) == "ok"
