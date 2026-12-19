"""定时刷新已绑定用户的观猹余额与用量快照。

为什么要它：观猹没有平台级汇总接口，后台的「全部用户」是我们逐个拉回来的镜像。
没有这条 cron，数字会永远停在"绑定的那一刻"，运营看到的就是陈旧数据。

限流：官方「同一用户 1 秒 1 次」，所以串行、每人 2 个请求（balance + usage），
中间不 sleep 也基本安全；某个人失败只记一笔，不中断整批。

用法（服务器 cron）：
    */30 * * * * cd /srv/vibe-exchange && docker compose -f compose.yml exec -T api \
        python scripts/refresh_tokendance.py >> /var/log/vibe-tokendance.log 2>&1
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.domain import tokendance as td
from app.routers.admin_tokendance import _refresh_one
from app.routers.tokendance import _audit, _pay_session, _remember_payment
from app.security import secretbox
from app.store import store


def reconcile_payments(limit: int = 20) -> tuple[int, int]:
    """把「创建了但我们不知道付没付」的充值单再查一遍。

    用户扫码后直接关页面就不会再触发 `GET /pay/{id}`，本地记录会永远停在 pending。
    钱是进了用户自己的观猹账户（不经我们），但运营必须能答出「这单到底付没付」，
    所以每次 cron 都捞几条最老的 pending 去对账，状态以观猹返回为准。
    """
    from datetime import timedelta

    from app.domain.clock import iso, now

    # 必须用 iso() 输出 UTC-Z，和其他写入 created_at 的地方同一格式；
    # 用 datetime.isoformat() 会得到 +08:00 本地串，字符串比较会整体串位 8 小时。
    cutoff = iso(now() - timedelta(minutes=2))
    rows = store.pending_tokendance_payments(older_than=cutoff, limit=limit)
    paid = failed = 0
    for row in rows:
        record = store.tokendance_key(row.accountId)
        if record is None or record.status != "active":
            continue
        try:
            key = secretbox.decrypt(record.keyEnc)
            session = td.payment_status(key, row.sessionId)
        except (td.TokendanceError, ValueError):
            failed += 1
            continue
        view = _pay_session(session)
        _remember_payment(row.accountId, view)
        if view.status == "paid":
            paid += 1
            _audit(
                "tokendance.pay.paid",
                row.accountId,
                row.sessionId[:12],
                f"对账确认到账 {view.amount} 元",
            )
    return paid, failed


def main() -> int:
    if not td.enabled():
        print("观猹通道未开启（VIBE_TOKENDANCE_ENABLED=0），跳过")
        return 0
    rows = store.list_tokendance_keys(limit=500)
    ok = failed = 0
    for record in rows:
        try:
            if _refresh_one(record.accountId):
                ok += 1
        except (td.TokendanceError, ValueError) as exc:
            failed += 1
            print(f"refresh failed account={record.accountId} err={exc}")
    print(f"tokendance refresh done: total={len(rows)} ok={ok} failed={failed}")
    paid, pay_failed = reconcile_payments()
    print(f"tokendance payment reconcile: paid={paid} failed={pay_failed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
