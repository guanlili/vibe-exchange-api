"""开盘前加固的回归：这三条都是实测能打的洞，不是纸面推断。

1. 匿名上传：不登录就能往 /media 落 25MB 视频（挂我们域名的免费图床）
2. 幂等键跨账号共享：B 拿 A 的 key 投票，200 返回 A 的余额，B 这一票静默落空
3. 待审作品匿名可读：拿到 id 就能看没过审、甚至被驳回的内容
"""

from __future__ import annotations

from tests.conftest import API, auth


def _invest(client, account: str, work: str, amount: int, extra: dict | None = None):
    headers = {**auth(account), **(extra or {})}
    return client.post(
        f"{API}/works/{work}/investments",
        headers=headers,
        json={"amount": amount, "comment": "加固回归用例的评语要够八个字"},
    )


def test_idempotency_key_is_scoped_per_account(client) -> None:
    shared = {"Idempotency-Key": "same-key-two-users"}
    a = _invest(client, "u-hard-a", "w-001", 100, shared)
    b = _invest(client, "u-hard-b", "w-002", 100, shared)
    assert a.status_code == 200, a.text
    assert b.status_code == 200, b.text

    # B 必须拿到自己的余额，而不是 A 的缓存结果
    assert a.json()["data"]["balance"] == 200
    assert b.json()["data"]["balance"] == 200

    wa = client.get(f"{API}/wallet", headers=auth("u-hard-a")).json()["data"]
    wb = client.get(f"{API}/wallet", headers=auth("u-hard-b")).json()["data"]
    assert [h["workId"] for h in wa["holdings"]] == ["w-001"]
    assert [h["workId"] for h in wb["holdings"]] == ["w-002"]


def test_idempotent_replay_same_account_still_free(client) -> None:
    """同一个账号重放同一个 key 仍然只扣一次——作用域改动不能把幂等本身弄坏。"""
    headers = {"Idempotency-Key": "replay-once"}
    first = _invest(client, "u-hard-c", "w-003", 100, headers)
    second = _invest(client, "u-hard-c", "w-003", 100, headers)
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["data"]["balance"] == second.json()["data"]["balance"] == 200


def test_rankings_batch_aggregation(client) -> None:
    """票数与持仓改成 GROUP BY 批量取之后，顺序和分数必须和逐条算一致。"""
    assert _invest(client, "u-hard-r1", "w-001", 100).status_code == 200
    assert _invest(client, "u-hard-r1", "w-002", 100).status_code == 200
    assert _invest(client, "u-hard-r2", "w-001", 200).status_code == 200

    data = client.get(f"{API}/rankings").json()["data"]
    assert data["hidden"] is False
    assert [row["workId"] for row in data["items"]] == ["w-001", "w-002"]
    scores = {row["accountId"]: row["score"] for row in data["investors"]}
    assert scores["u-hard-r1"] == 2
    assert scores["u-hard-r2"] == 1


def test_rankings_query_count_does_not_grow_with_users(client) -> None:
    """榜单的 SQL 次数必须和用户数无关。

    改之前是「每个账号 2 次 distinct_holdings + 每件作品 1 次 votes_for」：
    300 个用户就是 600+ 次查询，而 /rankings 是公开接口，谁都能刷。
    """
    from sqlalchemy import event

    from app.cache import cache
    from app.db.session import engine as get_engine

    # 每人投一件不同作品：同一件作品集中来一批零历史新号会触发自动熔断，
    # 那是风控在正常工作，不该混进这个用例里。
    from app.store import store

    works = [row.workId for row in store.list_works(status="listed")][:8]
    assert len(works) >= 6
    for index, work_id in enumerate(works):
        row = _invest(client, f"u-qc-{index}", work_id, 100)
        assert row.status_code == 200, row.text

    cache.bump()
    counted = {"selects": 0}

    def before(conn, cursor, statement, parameters, context, many):  # noqa: ANN001
        if statement.lstrip()[:6].upper() == "SELECT":
            counted["selects"] += 1

    bound = get_engine()
    event.listen(bound, "before_cursor_execute", before)
    try:
        assert client.get(f"{API}/rankings").status_code == 200
    finally:
        event.remove(bound, "before_cursor_execute", before)

    assert counted["selects"] <= 15, counted
