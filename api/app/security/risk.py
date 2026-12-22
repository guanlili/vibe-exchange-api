"""投票可疑信号：只标记、不当场拦。

为什么只标记：正常用户也可能命中（比如同事同一台电脑看活动），当场拦会误伤口碑；
标记后进后台复核，结算时可一键把整条投票剔除（`status=excluded`），票与钱都不进榜。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from app.domain.clock import now
from app.models import AccountRecord

if TYPE_CHECKING:  # pragma: no cover
    from app.store import MemoryStore as Store

FLAG_LABELS: dict[str, str] = {
    "FRESH_ACCOUNT": "注册 15 分钟内就开始投票",
    "DEVICE_CLUSTER": "同一台设备上的其他账号也投过这件作品",
    "IP_CLUSTER": "同一 IP 下已有 3 个以上账号投过这件作品",
    "COPIED_COMMENT": "评语与其他账号高度重复",
    "NEW_ACCOUNT_RUSH": "单账号 10 分钟内连投 3 件以上",
    "ACCOUNT_FARM": "同设备或同 IP 注册的账号明显偏多",
    "MERGE_DUP_SHORTFALL": "账号合并时重复初始额度未扣净（现金不足，需人工复核持仓）",
}

FRESH_ACCOUNT_SECONDS = 15 * 60
RUSH_WINDOW_SECONDS = 10 * 60
RUSH_LIMIT = 3
IP_CLUSTER_LIMIT = 3
COPIED_COMMENT_LIMIT = 2
DEVICE_ACCOUNT_LIMIT = 2
IP_ACCOUNT_LIMIT = 5

_STRIP = re.compile(r"[\s，。！？、,.!?~～…\-—_\W]+", re.UNICODE)


def normalize_comment(comment: str) -> str:
    """去掉标点与空白后比对，绕开「加个句号就是新评语」这种糊弄。"""
    return _STRIP.sub("", comment).lower()


def _seconds_since(stamp: str) -> float:
    try:
        return (now() - _parse(stamp)).total_seconds()
    except (TypeError, ValueError):
        return 1e9


def _parse(stamp: str):
    from datetime import datetime

    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def assess_registration(*, device_id: str | None, ip_hash: str, store: Store) -> list[str]:
    flags: list[str] = []
    if device_id and len(store.accounts_on_device(device_id)) >= DEVICE_ACCOUNT_LIMIT:
        flags.append("ACCOUNT_FARM")
    same_ip = sum(
        1 for account in store.list_accounts() if account.ipHash and account.ipHash == ip_hash
    )
    if same_ip >= IP_ACCOUNT_LIMIT:
        flags.append("ACCOUNT_FARM")
    return flags


def assess_invest(
    *,
    account: AccountRecord,
    work_id: str,
    ip_hash: str,
    device_id: str | None,
    comment: str,
    store: Store,
) -> list[str]:
    flags: list[str] = []

    if _seconds_since(account.createdAt) < FRESH_ACCOUNT_SECONDS:
        flags.append("FRESH_ACCOUNT")

    if device_id:
        peers = store.accounts_on_device(device_id) - {account.accountId}
        if any(store.holding(peer, work_id) > 0 for peer in peers):
            flags.append("DEVICE_CLUSTER")

    same_ip_accounts = {
        inv.accountId
        for inv in store.list_investments(work_id=work_id)
        if inv.status == "valid" and inv.ipHash == ip_hash
    }
    if len(same_ip_accounts) >= IP_CLUSTER_LIMIT:
        flags.append("IP_CLUSTER")

    normalized = normalize_comment(comment)
    if normalized:
        users = {
            inv.accountId
            for inv in store.list_investments()
            if inv.accountId != account.accountId and normalize_comment(inv.comment) == normalized
        }
        if len(users) >= COPIED_COMMENT_LIMIT:
            flags.append("COPIED_COMMENT")

    recent = [
        inv
        for inv in store.list_investments()
        if inv.accountId == account.accountId
        and inv.status == "valid"
        and _seconds_since(inv.createdAt) < RUSH_WINDOW_SECONDS
    ]
    if len({inv.workId for inv in recent} | {work_id}) > RUSH_LIMIT:
        flags.append("NEW_ACCOUNT_RUSH")

    return flags
