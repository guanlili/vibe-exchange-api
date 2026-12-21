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
from app.security import secretbox
from app.store import store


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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
