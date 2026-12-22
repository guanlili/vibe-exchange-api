"""注册昵称：不填就随机给一个「主题词」名字。

以前不填昵称会拿邮箱 `@` 前那截当名字，问题有三个：

- 邮箱前缀会出现在大厅作者名、作品页、榜单和钱包流水里，等于公开半个账号；
- 前缀五花八门（`zhangwei1993`、`lili`），跟活动气质不搭；
- 前缀不足 2 字（`a@x.com`）直接 400 注册不了——纯属自家规则把自己拦住。

现在的口径（2026-12-21 用户拍板）：不填就「主题词随机组合」，形如
「竹林观察员」「霓虹投资人」「云上小队长」；重名再加 2 位编号（10–99）。
游客「一键进入」也用同一个生成器，不再出现 `投资人3f9a` 这种十六进制尾巴。
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import Protocol

# 前缀词：能跟后面角色词自由拼，读起来都通
PREFIXES = (
    "竹林",
    "霓虹",
    "云上",
    "深夜",
    "山间",
    "海边",
    "极光",
    "雾都",
    "纸上",
    "薄荷",
    "屋顶",
    "旧港",
    "雨林",
    "雪原",
    "灯下",
    "风里",
)

# 角色词：活动语境里的「人」，别用太正经的职称
ROLES = (
    "观察员",
    "投资人",
    "小队长",
    "摆渡人",
    "记账员",
    "旅行家",
    "潜水员",
    "邮差",
    "灯匠",
    "鼓手",
    "捕手",
    "诗人",
    "养猫人",
    "放映员",
    "寻宝人",
    "守夜人",
)

NICKNAME_MAX = 16


class _Rng(Protocol):
    def choice(self, seq): ...
    def randrange(self, start: int, stop: int) -> int: ...


def _compose(rng: _Rng) -> str:
    return f"{rng.choice(PREFIXES)}{rng.choice(ROLES)}"


def pick(taken: Callable[[str], bool], rng: _Rng | None = None) -> str:
    """生成一个当前还没人用的昵称；`taken(name)` 为真表示撞名。"""
    rng = rng or secrets
    for _ in range(12):
        name = _compose(rng)
        if not taken(name):
            return name
    # 组合空间 16×16=256，活动量级下很少走到这里；真撞了就挂 2 位编号，
    # 还撞就把编号拉长到 4 位（依然带查重，最后才是无条件兜底）
    for low, high in ((10, 100), (1000, 10000)):
        for _ in range(48):
            name = f"{_compose(rng)}{rng.randrange(low, high)}"
            if not taken(name):
                return name
    return f"{_compose(rng)}{rng.randrange(1000, 10000)}"[:NICKNAME_MAX]
