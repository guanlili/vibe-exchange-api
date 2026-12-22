"""奖池与分配口径：后台可配，结算和导出都跟着变。

守的底线：
1. 默认口径和 12.14 会议结论一致（创作者 70%，25/15/12/10/8）
2. 改创作者池占比只改一个数，名次比例不变（权重是相对值，归一化）
3. 权重个数不对、负数、池占比越界都拒绝
4. 结算预览和导出都用后台配置，别再靠 query 参数传总池
5. 一键回滚能回到默认
"""

from __future__ import annotations

from app.store import store
from tests.conftest import API, auth


def bearer() -> dict[str, str]:
    return auth("admin")


def test_default_split_matches_meeting_conclusion(client):
    r = client.get(f"{API}/admin/awards/config", headers=bearer())
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["totalPool"] == 0
    assert data["creatorPoolShare"] == 0.7
    assert [round(w, 4) for w in data["creatorWeights"]] == [0.25, 0.15, 0.12, 0.10, 0.08]
    assert data["overridden"] is False


def test_patch_total_pool_and_read_back(client):
    r = client.patch(
        f"{API}/admin/awards/config",
        headers=bearer(),
        json={"totalPool": 100000},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["totalPool"] == 100000
    assert r.json()["data"]["overridden"] is True


def test_changing_pool_share_keeps_rank_proportions(client):
    """把创作者池从 70% 调到 60%，Top1 仍是「池子里的 25/70」，不是硬编码 25%。"""
    from app.domain import awards
    from app.domain.settlement import AwardSplit

    awards.apply({"creatorPoolShare": 0.6})
    creator, investor = AwardSplit.configured().creator, AwardSplit.configured().investor
    assert round(sum(creator), 6) == 0.6
    assert round(sum(investor), 6) == 0.4
    assert round(creator[0] / sum(creator), 6) == round(0.25 / 0.70, 6)


def test_bad_weights_are_rejected(client):
    r = client.patch(
        f"{API}/admin/awards/config",
        headers=bearer(),
        json={"creatorWeights": [0.5, 0.5]},
    )
    assert r.status_code in (400, 422), r.text

    r2 = client.patch(
        f"{API}/admin/awards/config",
        headers=bearer(),
        json={"creatorWeights": [-1, 1, 1, 1, 1]},
    )
    assert r2.status_code in (400, 422), r2.text


def test_out_of_range_pool_share_is_rejected(client):
    r = client.patch(
        f"{API}/admin/awards/config",
        headers=bearer(),
        json={"creatorPoolShare": 1.2},
    )
    assert r.status_code in (400, 422), r.text


def test_reset_falls_back_to_defaults(client):
    client.patch(f"{API}/admin/awards/config", headers=bearer(), json={"totalPool": 88888})
    r = client.patch(
        f"{API}/admin/awards/config", headers=bearer(), json={"reset": True}
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["totalPool"] == 0
    assert r.json()["data"]["overridden"] is False


def test_export_uses_configured_pool_when_query_missing(client):
    """后台把总池定成 10 万，导出不带参数也应该有金额。"""
    from app.domain import awards
    from app.domain.settlement import AwardSplit, compute_settlement

    awards.apply({"totalPool": 100000})

    split = AwardSplit.configured()
    settlement = compute_settlement(
        __import__("app.domain.settlement", fromlist=["SettlementInput"]).SettlementInput(
            works=[], holdings=[]
        ),
        split=split,
    )
    assert settlement.ranked == []

    # 导出口径：不带 ?totalPool 时读取配置
    from app.domain.settlement import split_amount

    assert split_amount(split.creator[0], awards.total_pool()) == 25000.0


def test_audit_records_award_config_change(client):
    client.patch(f"{API}/admin/awards/config", headers=bearer(), json={"totalPool": 66666})
    rows = client.get(f"{API}/admin/audit", headers=bearer()).json()["data"]["items"]
    assert any(row["action"] == "awards.config" for row in rows), rows[:3]


def test_settings_survive_store_roundtrip(client):
    """配置落库，进程换一份缓存也读得回来。"""
    from app.domain import awards

    client.patch(f"{API}/admin/awards/config", headers=bearer(), json={"totalPool": 12345})
    awards.invalidate()
    assert awards.total_pool() == 12345
    assert store.get_setting("awards")
