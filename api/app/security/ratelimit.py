"""限流：内存滑动窗口（单进程）/ Redis 固定窗口（多 worker 生产）。

为什么要两套：

- 内存版最快，`VIBE_STORE=memory` 的本地演示和单测用它；
- 线上 API 跑 2+ 个 uvicorn worker，各进程各算一份额度等于额度乘了 worker 数，
  防刷直接失效。所以生产用 `RATE_LIMIT_BACKEND=redis` + `REDIS_URL`，
  计数放在 Redis 里，多进程/多容器共享同一份窗口。

Redis 版是「固定窗口 + INCR + EXPIRE」，一次 pipeline 往返。窗口边界最坏放宽到
2 倍额度（可接受，活动投票不是抢购）。Redis 不可用时**降级为进程内限流**并打告警：
宁可少拦几票，也不能因为缓存挂了把投票全停。
"""

from __future__ import annotations

import logging
import os
import time
from collections import deque
from dataclasses import dataclass

from fastapi import HTTPException

from app.errors import ApiError, rate_limited

logger = logging.getLogger("vibe.ratelimit")


@dataclass(frozen=True, slots=True)
class Rule:
    limit: int
    window: int
    label: str


# 按动作分类：普通读放开，写操作收紧，涉及发钞/上传的更紧
RULES: dict[str, Rule] = {
    "read": Rule(180, 60, "读取"),
    "auth": Rule(30, 300, "登录/注册"),
    "invest": Rule(20, 60, "投票"),
    "reallocate": Rule(10, 60, "改投"),
    "review": Rule(6, 60, "评语"),
    "work": Rule(10, 3600, "投稿/改稿"),
    "upload": Rule(10, 3600, "上传"),
    "share": Rule(10, 3600, "分享发钞"),
    # 观猹那几个端点每次都要打远端（绑定/领码/建支付/查支付），本地不拦的话
    # 一个人狂刷就能把上游的「同用户 1 秒 1 次」撞满，用户自己先被上游限流。
    # 支付状态前端 3 秒轮询一次（20 次/分），给到 60 留足余量。
    "tokendance": Rule(60, 60, "观猹操作"),
    "admin": Rule(120, 60, "后台"),
}

# 同一 IP 的总闸，防止换账号绕过单账号额度
IP_RULE = Rule(600, 60, "同 IP 总请求")

# 窗口固定在代码里（改窗口等于改口径，审计会对不上），次数由后台「限流额度」决定
def _rules() -> dict[str, Rule]:
    from app.domain import limits as limits_domain

    live = limits_domain.current()
    rules = {
        kind: Rule(live.get(kind, rule.limit), rule.window, rule.label)
        for kind, rule in RULES.items()
    }
    rules["ip_total"] = Rule(live.get("ipTotal", IP_RULE.limit), IP_RULE.window, IP_RULE.label)
    return rules


class WindowLimiter:
    """进程内滑动窗口。多 worker 下每进程独立计数，只适合单进程/本地。"""

    backend = "memory"

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}

    def reset(self) -> None:
        self._hits.clear()

    def _allow(self, key: str, limit: int, window: int, stamp: float) -> tuple[bool, int]:
        bucket = self._hits.setdefault(key, deque())
        while bucket and stamp - bucket[0] >= window:
            bucket.popleft()
        if len(bucket) >= limit:
            retry = int(window - (stamp - bucket[0])) + 1
            return False, max(1, retry)
        bucket.append(stamp)
        return True, 0

    def allowance(self, key: str, limit: int, window: int) -> tuple[bool, int]:
        """按自定义 key 计数：给了 signup 这类不走 RULES 的场景用。"""
        return self._allow(key, limit, window, time.monotonic())

    def bump(self, key: str, window: int) -> int:
        """只计数不拦截，返回当前窗口内的累计次数。"""
        ok, _ = self._allow(key, 10**9, window, time.monotonic())
        bucket = self._hits.get(key)
        return len(bucket) if bucket else 0

    def hit(self, kind: str, *, account_id: str | None, ip_hash: str) -> None:
        """计数并校验；超限抛 429，带 Retry-After。"""
        live = _rules()
        rule = live.get(kind)
        if rule is None:
            return
        stamp = time.monotonic()
        ip_rule = live["ip_total"]
        ok, retry = self._allow(f"ip:{ip_hash}", ip_rule.limit, ip_rule.window, stamp)
        if not ok:
            raise rate_limited(retry, "请求过于频繁，请稍后再试")
        if account_id:
            ok, retry = self._allow(
                f"{kind}:{account_id}", rule.limit, rule.window, stamp
            )
            if not ok:
                raise rate_limited(retry, f"{rule.label}太频繁，请 {retry} 秒后再试")
            return
        ok, retry = self._allow(f"{kind}:ip:{ip_hash}", rule.limit, rule.window, stamp)
        if not ok:
            raise rate_limited(retry, f"{rule.label}太频繁，请 {retry} 秒后再试")

    def snapshot(self) -> dict[str, int]:
        return {key: len(bucket) for key, bucket in self._hits.items() if bucket}


class RedisLimiter:
    """Redis 固定窗口计数，多 worker / 多容器共享同一份额度。"""

    backend = "redis"

    def __init__(self, url: str, prefix: str = "vibe:rl:") -> None:
        import redis  # 延迟导入：不用 Redis 时不强依赖

        self._client = redis.Redis.from_url(url, socket_timeout=0.5, socket_connect_timeout=0.5)
        self._prefix = prefix
        self._fallback = WindowLimiter()
        self._degraded = False

    def reset(self) -> None:
        """单测/本地用。生产不清 Redis——清空等于给刷票的人重置额度。"""
        self._fallback.reset()

    def _allow(self, key: str, limit: int, window: int) -> tuple[bool, int]:
        slot = int(time.time() // window)
        full = f"{self._prefix}{key}:{slot}"
        pipe = self._client.pipeline()
        pipe.incr(full, 1)
        pipe.expire(full, window + 1)
        count, _ = pipe.execute()
        retry = int(window - (time.time() % window)) + 1
        return int(count) <= limit, max(1, retry)

    def allowance(self, key: str, limit: int, window: int) -> tuple[bool, int]:
        try:
            return self._allow(key, limit, window)
        except Exception as exc:  # Redis 挂了：降级到进程内，别把注册流程卡死
            if not self._degraded:
                logger.warning("Redis 限流不可用，降级为进程内限流：%s", exc)
                self._degraded = True
            return self._fallback.allowance(key, limit, window)

    def bump(self, key: str, window: int) -> int:
        try:
            slot = int(time.time() // window)
            full = f"{self._prefix}{key}:{slot}"
            pipe = self._client.pipeline()
            pipe.incr(full, 1)
            pipe.expire(full, window + 1)
            count, _ = pipe.execute()
            return int(count)
        except Exception:
            return self._fallback.bump(key, window)

    def hit(self, kind: str, *, account_id: str | None, ip_hash: str) -> None:
        live = _rules()
        rule = live.get(kind)
        if rule is None:
            return
        try:
            ip_rule = live["ip_total"]
            ok, retry = self._allow(f"ip:{ip_hash}", ip_rule.limit, ip_rule.window)
            if not ok:
                raise rate_limited(retry, "请求过于频繁，请稍后再试")
            if account_id:
                ok, retry = self._allow(f"{kind}:{account_id}", rule.limit, rule.window)
                if not ok:
                    raise rate_limited(retry, f"{rule.label}太频繁，请 {retry} 秒后再试")
                return
            ok, retry = self._allow(f"{kind}:ip:{ip_hash}", rule.limit, rule.window)
            if not ok:
                raise rate_limited(retry, f"{rule.label}太频繁，请 {retry} 秒后再试")
        except (ApiError, HTTPException):
            # 429 是正常业务结果，不能当「Redis 挂了」降级——降级会把额度翻成每 worker 一份
            raise
        except Exception as exc:  # Redis 挂了：降级到进程内限流，不阻断投票
            if not self._degraded:
                logger.warning("Redis 限流不可用，降级为进程内限流：%s", exc)
                self._degraded = True
            self._fallback.hit(kind, account_id=account_id, ip_hash=ip_hash)

    def snapshot(self) -> dict[str, int]:
        return {}


def build_limiter() -> WindowLimiter | RedisLimiter:
    backend = os.getenv("RATE_LIMIT_BACKEND", "").strip().lower()
    url = os.getenv("REDIS_URL", "").strip()
    if backend == "redis":
        if not url:
            raise RuntimeError("RATE_LIMIT_BACKEND=redis 但未配置 REDIS_URL")
        logger.info("限流后端：Redis")
        return RedisLimiter(url)
    logger.info("限流后端：进程内（多 worker 部署请设 RATE_LIMIT_BACKEND=redis）")
    return WindowLimiter()


limiter = build_limiter()
