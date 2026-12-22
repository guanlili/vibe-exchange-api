"""奖池与分配口径：env/常量给默认值，后台可改，改完 10 秒内生效。

活动期间真正会被临时改动的，是「奖金池总额定成多少」和「几个名次怎么分」。
原先是环境里写死、导名单时还要手动带 `?totalPool=`，很容易导出一份口径不一致的账；
这里统一收进配置：后台点一下，结算预览和导出立刻用新口径。

两类字段的意义：

- `totalPool`：奖金总额（元）。为 0 表示「还没定」，此时预览只出比例、导出金额列留空。
- `creatorPoolShare`：创作者池占总池的比例（默认 0.7），投资人池自动拿剩下的部分。
- `creatorWeights` / `investorWeights`：各池内 Top1–5 的**相对权重**，按总和归一化。

为什么权重是「相对」而不是「绝对百分比」：默认值 25/15/12/10/8 加起来正好 70，
如果当成绝对值，改了创作者池占比就要同时改五个数，很容易改出 70+30≠100 的账。
归一化之后，改池子占比只改一个数，名次比例保持不变。

`note_value`（开局发放面额，1 张 = 100 算力币）不在这里，也不可改：它写进了历史持仓账目，
改了就说不清账。注资/改投自 #108 起不再按面额取整，结算按实际注资金额计，与本字段无关。
"""

from __future__ import annotations

import json
import time

from app.store import store

SETTINGS_KEY = "awards"
_TTL = 10.0
_cache: tuple[float, dict[str, object]] | None = None

DEFAULTS: dict[str, object] = {
    "totalPool": 0.0,
    "creatorPoolShare": 0.7,
    "creatorWeights": [0.25, 0.15, 0.12, 0.10, 0.08],
    "investorWeights": [0.40, 0.30, 0.15, 0.10, 0.05],
}

RANKS = 5


def defaults() -> dict[str, object]:
    return {
        "totalPool": float(DEFAULTS["totalPool"]),  # type: ignore[arg-type]
        "creatorPoolShare": float(DEFAULTS["creatorPoolShare"]),  # type: ignore[arg-type]
        "creatorWeights": list(DEFAULTS["creatorWeights"]),  # type: ignore[arg-type]
        "investorWeights": list(DEFAULTS["investorWeights"]),  # type: ignore[arg-type]
    }


def _clean(data: object) -> dict[str, object] | None:
    """把库里的 JSON 校验成合法配置；任何一项不合法就整份丢掉，用默认值。"""
    if not isinstance(data, dict):
        return None
    try:
        total = float(data.get("totalPool", DEFAULTS["totalPool"]))
        share = float(data.get("creatorPoolShare", DEFAULTS["creatorPoolShare"]))
        creator = [float(x) for x in data.get("creatorWeights", [])]
        investor = [float(x) for x in data.get("investorWeights", [])]
    except (TypeError, ValueError):
        return None
    if total < 0 or not 0 < share < 1:
        return None
    if len(creator) != RANKS or len(investor) != RANKS:
        return None
    if any(w < 0 for w in creator + investor) or sum(creator) <= 0 or sum(investor) <= 0:
        return None
    return {
        "totalPool": round(total, 2),
        "creatorPoolShare": round(share, 4),
        "creatorWeights": creator,
        "investorWeights": investor,
    }


def _read_raw() -> str | None:
    try:
        return store.get_setting(SETTINGS_KEY)
    except Exception:  # noqa: BLE001 - 配置读失败降级为默认值，不能把结算打挂
        return None


def _load() -> dict[str, object]:
    raw = _read_raw()
    if not raw:
        return defaults()
    try:
        cleaned = _clean(json.loads(raw))
    except ValueError:
        return defaults()
    return cleaned or defaults()


def current() -> dict[str, object]:
    global _cache
    if _cache is not None and time.monotonic() - _cache[0] < _TTL:
        return dict(_cache[1])
    value = _load()
    _cache = (time.monotonic(), value)
    return dict(value)


def overridden() -> bool:
    return bool(_read_raw())


def total_pool() -> float:
    return float(current()["totalPool"])  # type: ignore[arg-type]


def pool_shares() -> tuple[list[float], list[float]]:
    """返回（创作者每个名次占总池的比例、投资人每个名次占总池的比例）。"""
    cfg = current()
    creator_share = float(cfg["creatorPoolShare"])  # type: ignore[arg-type]
    creator = [float(x) for x in cfg["creatorWeights"]]  # type: ignore[union-attr]
    investor = [float(x) for x in cfg["investorWeights"]]  # type: ignore[union-attr]
    creator_sum = sum(creator) or 1.0
    investor_sum = sum(investor) or 1.0
    return (
        [creator_share * w / creator_sum for w in creator],
        [(1 - creator_share) * w / investor_sum for w in investor],
    )


def apply(changes: dict[str, object | None]) -> dict[str, object]:
    """覆盖若干字段；传 None 表示该字段回落到默认值。"""
    merged = current()
    for name, value in changes.items():
        if name not in DEFAULTS:
            raise KeyError(name)
        merged[name] = defaults()[name] if value is None else value
    cleaned = _clean(merged)
    if cleaned is None:
        raise ValueError("奖池配置不合法：金额需 >= 0，创作者池占比在 0–1 之间，两池各 5 个非负权重")
    store.put_setting(
        SETTINGS_KEY, json.dumps(cleaned, ensure_ascii=False, sort_keys=True)
    )
    global _cache
    _cache = None
    return cleaned


def reset() -> dict[str, object]:
    store.delete_setting(SETTINGS_KEY)
    global _cache
    _cache = None
    return current()


def invalidate() -> None:
    """测试用：丢掉进程内缓存。"""
    global _cache
    _cache = None
