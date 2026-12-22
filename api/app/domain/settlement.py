"""收盘结算口径（12.14 会议结论，2026-12-18 起改为后台可配）。

    创作者池 = 总池的 creatorPoolShare（默认 70%），Top1–5 相对权重 25 / 15 / 12 / 10 / 8
    投资人池 = 总池剩下的部分（默认 30%），Top1–5 相对权重 40 / 30 / 15 / 10 / 5
    子池内按「个人对该作品的有效票数」占比分配

权重是**相对值**、按各自总和归一化：默认 25+15+12+10+8=70 恰好等于创作者池占比，
所以归一化后仍然一个名次 25%，改池子占比时不用连带改五个数。
配置来自 `domain/awards.py`（后台可改），这里只做计算，不读环境变量。
奖金总额定没定都不影响比例；金额只在导出时用 `split_amount` 换算。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from app.schemas import (
    CreatorAward,
    InvestorAward,
    InvestorHit,
    Settlement,
    SettlementRanked,
)

# 兜底默认值：只有拿不到配置（比如单测直接调计算函数）时才用到
CREATOR_WEIGHTS: tuple[float, ...] = (0.25, 0.15, 0.12, 0.10, 0.08)
INVESTOR_WEIGHTS: tuple[float, ...] = (0.40, 0.30, 0.15, 0.10, 0.05)
CREATOR_POOL_SHARE = 0.7
INVESTOR_POOL_SHARE = 0.3


@dataclass(frozen=True, slots=True)
class AwardSplit:
    """某一套结算口径：两池每个名次各占总池多少。"""

    creator: tuple[float, ...]
    investor: tuple[float, ...]

    @classmethod
    def configured(cls) -> AwardSplit:
        from app.domain import awards

        creator, investor = awards.pool_shares()
        return cls(creator=tuple(creator), investor=tuple(investor))

    @classmethod
    def legacy_default(cls) -> AwardSplit:
        return cls(creator=CREATOR_WEIGHTS, investor=tuple(
            INVESTOR_POOL_SHARE * w for w in INVESTOR_WEIGHTS
        ))


@dataclass(frozen=True, slots=True)
class RankedWork:
    workId: str
    votes: int


@dataclass(frozen=True, slots=True)
class HoldingRow:
    accountId: str
    workId: str
    amount: int


@dataclass(frozen=True, slots=True)
class SettlementInput:
    # 有效票数（已剔除异常票）
    works: list[RankedWork]
    holdings: list[HoldingRow]


def compute_settlement(
    payload: SettlementInput, split: AwardSplit | None = None
) -> Settlement:
    """split 不传就按后台当前配置算；单测可直接注入固定口径。"""
    split = split or AwardSplit.configured()
    # 同分规则未定：暂按「票数降序、workId 升序」稳定排序，上线前需产品确认
    ordered = sorted(
        (w for w in payload.works if w.votes > 0),
        key=lambda w: (-w.votes, w.workId),
    )[:5]
    ranked = [
        SettlementRanked(rank=index + 1, workId=row.workId, votes=row.votes)
        for index, row in enumerate(ordered)
    ]

    creators = [
        CreatorAward(
            workId=row.workId,
            rank=index + 1,
            votes=row.votes,
            share=round6(split.creator[index]) if index < len(split.creator) else 0.0,
        )
        for index, row in enumerate(ordered)
    ]

    investors: dict[str, InvestorAward] = {}
    for index, row in enumerate(ordered):
        sub_pool = split.investor[index] if index < len(split.investor) else 0.0
        rows = [h for h in payload.holdings if h.workId == row.workId and h.amount > 0]
        total_amount = sum(h.amount for h in rows)
        if total_amount <= 0:
            continue
        for holding in rows:
            sub_share = holding.amount / total_amount
            current = investors.get(holding.accountId) or InvestorAward(
                accountId=holding.accountId, share=0.0, hits=[]
            )
            current.share = round6(current.share + sub_pool * sub_share)
            current.hits.append(
                InvestorHit(
                    rank=index + 1,
                    workId=row.workId,
                    amount=holding.amount,
                    subShare=round6(sub_share),
                )
            )
            investors[holding.accountId] = current

    # 同额时按 accountId 兜底：否则两份并列的名单每次导出顺序可能不同，财务对不上号
    ordered_investors = sorted(investors.values(), key=lambda a: (-a.share, a.accountId))

    return Settlement(
        ranked=ranked,
        creators=creators,
        investors=ordered_investors,
        creatorTotal=round6(sum(c.share for c in creators)),
        investorTotal=round6(sum(i.share for i in ordered_investors)),
    )


def round6(value: float) -> float:
    return round(value * 1_000_000) / 1_000_000


def split_amount(share: float, total_pool: float) -> float:
    """奖金总额确定后，用比例换金额（单位元），保留 2 位。"""
    return round(share * total_pool * 100) / 100


def split_amounts(shares: list[float], total_pool: float) -> list[float]:
    """一批比例换成金额，且**逐行加起来正好等于「比例合计 × 总池」**。

    单条 `round(share * pool, 2)` 的问题是尾差：三个并列奖项按 1/3 分 1 万元，
    每行 3333.33，三行合起来 9999.99，跟财务那边「应发 10000」差一分钱；
    并列名次越多、总池越大，差得越多。
    这里用「最大余数法」：先按分向下取整，再把剩余的分币按小数部分从大到小补齐，
    这样每一行的金额仍是它应得的最近分钱，而总数与比例合计严格一致。
    """
    if not shares:
        return []
    total_cents = round(sum(shares) * total_pool * 100)
    raw = [share * total_pool * 100 for share in shares]
    base = [math.floor(value) for value in raw]
    remainder = total_cents - sum(base)
    if remainder > 0:
        order = sorted(
            range(len(raw)), key=lambda i: (-(raw[i] - base[i]), i)
        )
        for index in order[:remainder]:
            base[index] += 1
    elif remainder < 0:
        # 浮点误差把总分数算多了（极少），从余数最小的行里扣回来
        order = sorted(range(len(raw)), key=lambda i: (raw[i] - base[i], i))
        for index in order[: -remainder]:
            base[index] -= 1
    return [cents / 100 for cents in base]
