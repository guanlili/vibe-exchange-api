"""异动自动熔断：某件作品在短时间内的可疑票占比过高，自动停牌等人工复核。

为什么要有它：风控信号（`app/security/risk.py`）只标记不拦，正常活动里没问题；
但「一批小号在十分钟内集中给同一件作品投票」这种攻击，等人工盯到就已经刷完了。
所以加一层自动止血：命中阈值就把作品挂成「异动停牌复核中」，停止注资入口，
运营复核后要么恢复上架、要么保持停牌并逐条剔除。

刻意保守：样本不够不停、比例不够不停，宁可漏判也不要在开盘高峰误伤热门作品。
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime

from app.domain.clock import now as _now
from app.store import store

SETTINGS_KEY = "autofuse"
_TTL = 10.0
_cache: tuple[float, dict[str, object]] | None = None

# 默认值：观察窗口半小时、至少 6 票、可疑占比 60%、且来自 4 个以上账号。
# 后台「可疑投票 → 自动停牌」可改，改完 10 秒内生效，不用重启。
DEFAULTS: dict[str, object] = {
    "enabled": True,
    "windowMinutes": 30,
    "minSamples": 6,
    "ratio": 0.6,
    "minFlaggedAccounts": 4,
}

# 字段: (最小值, 最大值)——范围写死，后台只能在这个区间里调
BOUNDS: dict[str, tuple[float, float]] = {
    "windowMinutes": (5, 120),
    "minSamples": (3, 100),
    "ratio": (0.1, 0.95),
    "minFlaggedAccounts": (2, 20),
}


def _env_default_enabled() -> bool:
    raw = os.getenv("VIBE_AUTOFUSE")
    if raw is None or not raw.strip():
        return True
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _load() -> dict[str, object]:
    merged = dict(DEFAULTS)
    merged["enabled"] = _env_default_enabled()
    try:
        raw = store.get_setting(SETTINGS_KEY)
    except Exception:  # noqa: BLE001 - 读不到配置就用默认值，不能把投票打挂
        return merged
    if not raw:
        return merged
    try:
        saved = json.loads(raw)
    except ValueError:
        return merged
    if not isinstance(saved, dict):
        return merged
    if isinstance(saved.get("enabled"), bool):
        merged["enabled"] = saved["enabled"]
    for name, (low, high) in BOUNDS.items():
        value = saved.get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and low <= value <= high:
            merged[name] = value
    return merged


def current() -> dict[str, object]:
    global _cache
    if _cache is not None and time.monotonic() - _cache[0] < _TTL:
        return dict(_cache[1])
    value = _load()
    _cache = (time.monotonic(), value)
    return dict(value)


def overridden() -> bool:
    try:
        return bool(store.get_setting(SETTINGS_KEY))
    except Exception:  # noqa: BLE001
        return False


def enabled() -> bool:
    """总开关：关掉后风控信号照旧标记，只是不再自动停牌。"""
    try:
        return bool(current()["enabled"])
    except Exception:  # noqa: BLE001 - 配置层出错时保持默认行为（开着）
        return _env_default_enabled()


def save_settings(changes: dict[str, object | None]) -> dict[str, object]:
    """覆盖若干字段；传 None 表示回落到默认值。

    名字不能叫 `apply`：本模块末尾还有个「命中就停牌」的 `apply(work_id, store)`，
    同名会被后者覆盖，后台改配置就静默调到了停牌函数上。
    """
    merged = current()
    for name, value in changes.items():
        if name == "enabled":
            merged["enabled"] = bool(value) if value is not None else _env_default_enabled()
            continue
        if name not in BOUNDS:
            raise KeyError(name)
        low, high = BOUNDS[name]
        if value is None:
            merged[name] = DEFAULTS[name]
            continue
        number = float(value)  # type: ignore[arg-type]
        if not low <= number <= high:
            raise ValueError(f"{name} 必须在 {low:g}–{high:g} 之间")
        merged[name] = int(number) if name != "ratio" else round(number, 3)
    payload = {name: merged[name] for name in ("enabled", *BOUNDS)}
    store.put_setting(SETTINGS_KEY, json.dumps(payload, ensure_ascii=False, sort_keys=True))
    global _cache
    _cache = None
    return merged


def reset() -> dict[str, object]:
    store.delete_setting(SETTINGS_KEY)
    invalidate()
    return current()


def invalidate() -> None:
    """测试用：丢掉进程内缓存。"""
    global _cache
    _cache = None


def _stamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def evaluate(work_id: str, store, *, moment: datetime | None = None) -> tuple[bool, str]:
    """看这件作品最近的票是否异常，返回 (是否该停牌, 停牌原因)。"""
    moment = moment or _now()
    cfg = current()
    window_seconds = int(float(cfg["windowMinutes"])) * 60  # type: ignore[arg-type]
    min_samples = int(cfg["minSamples"])  # type: ignore[arg-type]
    ratio_limit = float(cfg["ratio"])  # type: ignore[arg-type]
    min_accounts = int(cfg["minFlaggedAccounts"])  # type: ignore[arg-type]

    since = (moment.timestamp() - window_seconds)
    # 统一成 UTC 的 "...Z"：库里 created_at 就是这种字符串，混时区写会按字符串比错
    since_iso = (
        datetime.fromtimestamp(since, tz=UTC).isoformat().replace("+00:00", "Z")
    )
    # 让数据库只吐窗口内的票：早先是把一件作品的全部历史拉回来在内存里筛，
    # 活动后期热门作品上千票时，每次投票都要扫一遍，越投越慢（O(n²)）。
    recent = []
    for inv in store.list_investments(work_id=work_id, since=since_iso):
        if inv.status != "valid":
            continue
        if (moment - _stamp(inv.createdAt)).total_seconds() > window_seconds:
            continue
        recent.append(inv)

    if len(recent) < min_samples:
        return False, ""

    flagged = [inv for inv in recent if inv.flags]
    flagged_accounts = {inv.accountId for inv in flagged}
    ratio = len(flagged) / len(recent)
    if ratio < ratio_limit or len(flagged_accounts) < min_accounts:
        return False, ""

    kinds = sorted({flag for inv in flagged for flag in inv.flags})
    reason = (
        f"异动停牌复核中：近 {window_seconds // 60} 分钟内 {len(recent)} 票中 "
        f"{len(flagged)} 票命中可疑信号（{', '.join(kinds)}），涉及 {len(flagged_accounts)} 个账号"
    )
    return True, reason


def apply(work_id: str, store) -> str | None:
    """命中就停牌，返回停牌原因；没命中返回 None。只处理「已上架」的作品。"""
    if not enabled():
        return None
    work = store.get_work(work_id)
    if work is None or work.status != "listed":
        return None
    should_halt, reason = evaluate(work_id, store)
    if not should_halt:
        return None
    store.set_work_status(work_id, "halted", halted_reason=reason)
    return reason
