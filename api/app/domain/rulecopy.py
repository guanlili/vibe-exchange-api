"""公开规则页的文案：代码给默认值，运营后台可改，10 秒内生效。

为什么文案值得做成可配：规则页是唯一对外承诺的地方，活动期间最容易变的就是
「截止时间」「奖项名额」「防刷判罚」，每改一个标点就发一次版不现实。
但也不能整页放开成富文本：网上挂 HTML 等于开了个 XSS 后门，所以这里只允许
**结构化纯文本**（时间线条目、键值条目、句子列表），前端按固定版式渲染。

结构刻意和前端版式对齐：
- `timeline`：时间线三条信息（时间 / 阶段 / 说明）
- `voting` / `fairPlay`：两列定义列表
- `settlement` / `privacy`：句子列表

数量上限按页面能承载的排版给：超过就截断，避免有人塞 200 条把页面撑坏。
"""

from __future__ import annotations

import json
import time

from app.store import store

SETTINGS_KEY = "rulesCopy"
_TTL = 10.0
_cache: tuple[float, dict[str, object]] | None = None

MAX_ITEMS = 12
MAX_SENTENCES = 10

DEFAULTS: dict[str, object] = {
    "lead": (
        "一句话：拿算力币投你看好的 AI 作品，收盘按有效票数结算奖金；"
        "算力体验（TokenPay）是另一套系统，不折算成票。"
    ),
    "note": (
        "异常只标记、不当场拦截——正常用户也可能命中（比如同事共用一台电脑）。"
        "命中的票进后台复核，结算时按有效票计算。"
    ),
    "timeline": [
        {"when": "12.21 – 12.27", "title": "公开投票", "detail": "每日 12:00 午间大盘播报，投票与改投开放"},
        {"when": "12.28 – 12.30", "title": "封榜锁仓", "detail": "隐藏排名，禁止改投，仍可投新票"},
        {"when": "12.31", "title": "收盘结算", "detail": "剔除异常票后按有效票数定榜，公布 Vibe 王 Top 5 与最佳投资人"},
        {"when": "2027.1.9", "title": "北京颁奖", "detail": "Top 5 现场 Demo 与自由试玩"},
    ],
    "voting": [
        {"key": "开局额度", "value": "登录即领 300 算力币（1 算力币 = 1 票）；虚拟计票，不可提现、不可交易"},
        {"key": "邀请好友", "value": "发出专属邀请链接，好友点链接来注册后，你和好友各得 300 算力币；链接只生成一次"},
        {"key": "每投必评", "value": "每次投票都要写不少于 8 字的真实体验评语；改投只调整仓位，不另写评语"},
        {"key": "同一作品", "value": "同一件作品只能投一次，想加注请投给其他作品"},
        {"key": "分散原则", "value": "余额花到 0 之前，必须已投过至少 2 件不同作品"},
        {"key": "改投上限", "value": "最多改投 3 次；12.28 起锁仓，禁止改投但仍可投新票"},
        {"key": "自投限制", "value": "创作者不能给自己的作品注资"},
        {"key": "截止作废", "value": "12.30 24:00 截止，未投出的算力币作废"},
        {"key": "顺序随机", "value": "作品展示顺序每次刷新、切换分类都会随机换牌，仅影响浏览，不代表票数与排名"},
    ],
    "fairPlay": [
        {"key": "同设备多号", "value": "同一台设备上的其他账号也投过同一件作品，该票标记待复核"},
        {"key": "同 IP 聚集", "value": "同一 IP 下有 3 个以上账号投同一件作品，该票标记待复核"},
        {"key": "评语雷同", "value": "评语与其他账号高度重复（去标点后比对），标记待复核"},
        {"key": "新号突击", "value": "注册 15 分钟内开始投票、或 10 分钟内连投 3 件以上，标记待复核"},
        {"key": "自动熔断", "value": "某件作品近 30 分钟内的票有六成以上命中上述信号，自动停牌「异动停牌复核中」"},
        {"key": "人工复核", "value": "运营逐条判定：有效保留、无效剔除并把本金退回投票人"},
        {"key": "邀请防刷", "value": "自己邀自己不生效；同一个新号只归因一次，邀请人每天最多领 20 次邀请奖励"},
    ],
    "tokendance": [
        {"key": "参评方式", "value": "作品完成 TokenPay 接入后，报名时提交作品 App URL 与指定模型；主办方按该地址归集的真实调用核对成绩"},
        {"key": "接入可选", "value": "接入 TokenPay、参评「2026 Token 老吃家」都是可选的；不参评不影响作品进主赛道，也不影响 Vibe 王与投资人奖"},
        {"key": "模型写死", "value": "作品用哪个模型由创作者决定并写进代码，玩家不能切换；所有人面对同一模型，成绩才有可比性"},
        {"key": "与票无关", "value": "算力体验是另一套系统：Token 消耗不折算成算力币，也不影响主赛道的票数与排名"},
        {"key": "地址唯一", "value": "一个 App URL 只能登记一件作品，登记后不可更换——观猹按完整地址统计调用，换地址历史数据不会迁移"},
        {"key": "统计口径", "value": "评奖看有效调用次数还是消耗金额，以主办方与观猹确认后的公示为准"},
        {"key": "自测消耗", "value": "创作者自己调试产生的消耗是否计入成绩，以双方确认后的公示为准"},
    ],
    "settlement": [
        "活动中不公开具体票数、金额与热度；12.28–12.30 隐藏排名，12.31 统一揭晓。",
        "创作者奖金池占总池 70%，Top 1–5 权重 25 / 15 / 12 / 10 / 8。",
        "投资人奖金池占总池 30%，按 Top 5 名次子池 40 / 30 / 15 / 10 / 5，再按个人在该作品上的当前持仓占比分配（改投后以持仓为准）。",
        "奖项：「2026 年度 Vibe 王」Top 5、「2026 最佳投资人」、「2026 Token 老吃家」。",
    ],
    "privacy": [
        "活动账号用邮箱注册登录，也可先用游客身份参与，之后在「我的」补邮箱密码升格为正式账号。",
        "反作弊只保存 IP 的哈希与设备指纹，不留明文 IP。",
    ],
}


def defaults() -> dict[str, object]:
    """深拷贝一份默认文案，避免调用方改到模块常量。"""
    return json.loads(json.dumps(DEFAULTS, ensure_ascii=False))


def _clean(data: object) -> dict[str, object] | None:
    if not isinstance(data, dict):
        return None
    base = defaults()

    lead = data.get("lead", base["lead"])
    note = data.get("note", base["note"])
    if not isinstance(lead, str) or not isinstance(note, str):
        return None

    def pairs(name: str) -> list[dict[str, str]] | None:
        raw = data.get(name, base[name])
        if not isinstance(raw, list) or not raw:
            return None
        rows: list[dict[str, str]] = []
        for item in raw[:MAX_ITEMS]:
            if not isinstance(item, dict):
                return None
            key = str(item.get("key", "")).strip()
            value = str(item.get("value", "")).strip()
            if not key or not value:
                return None
            rows.append({"key": key[:40], "value": value[:400]})
        return rows

    def timeline() -> list[dict[str, str]] | None:
        raw = data.get("timeline", base["timeline"])
        if not isinstance(raw, list) or not raw:
            return None
        rows: list[dict[str, str]] = []
        for item in raw[:MAX_ITEMS]:
            if not isinstance(item, dict):
                return None
            when = str(item.get("when", "")).strip()
            title = str(item.get("title", "")).strip()
            detail = str(item.get("detail", "")).strip()
            if not when or not title:
                return None
            rows.append({"when": when[:40], "title": title[:40], "detail": detail[:400]})
        return rows

    def sentences(name: str) -> list[str] | None:
        raw = data.get(name, base[name])
        if not isinstance(raw, list) or not raw:
            return None
        rows = [str(item).strip()[:400] for item in raw[:MAX_SENTENCES] if str(item).strip()]
        return rows or None

    voting = pairs("voting")
    fair_play = pairs("fairPlay")
    tokendance = pairs("tokendance")
    settle = sentences("settlement")
    privacy = sentences("privacy")
    line = timeline()
    if not (voting and fair_play and tokendance and settle and privacy and line):
        return None

    return {
        "lead": lead[:400],
        "note": note[:400],
        "timeline": line,
        "voting": voting,
        "fairPlay": fair_play,
        "tokendance": tokendance,
        "settlement": settle,
        "privacy": privacy,
    }


def _read_raw() -> str | None:
    try:
        return store.get_setting(SETTINGS_KEY)
    except Exception:  # noqa: BLE001 - 读不到就用默认文案，规则页不能白屏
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
        return json.loads(json.dumps(_cache[1], ensure_ascii=False))
    value = _load()
    _cache = (time.monotonic(), value)
    return json.loads(json.dumps(value, ensure_ascii=False))


def overridden() -> bool:
    return bool(_read_raw())


def apply(changes: dict[str, object | None]) -> dict[str, object]:
    merged = current()
    for name, value in changes.items():
        if name not in DEFAULTS:
            raise KeyError(name)
        merged[name] = defaults()[name] if value is None else value
    cleaned = _clean(merged)
    if cleaned is None:
        raise ValueError("文案不合法：时间线要「时间+阶段」，条目要「名字+说明」，且不能留空")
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
    global _cache
    _cache = None
