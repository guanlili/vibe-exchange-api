"""一次性维护脚本：把历史账号昵称统一改成主题词名。

背景：2026-12-21 起新注册「不填昵称 → 随机主题词名」，但之前的老账号还留着
`投资人3f9a`（游客十六进制尾巴）和邮箱前缀（`guanhongli1921`）这类名字。
这些名字会出现在大厅作者名、作品页、榜单和钱包流水里，观感参差。

用法（在 api 容器里跑，读的是线上库）：

    python scripts/backfill_nicknames.py                 # 只打印计划，不写库
    python scripts/backfill_nicknames.py --apply         # 真写
    python scripts/backfill_nicknames.py --apply --only-auto
                                                        # 只改「投资人+hex / 邮箱前缀」这类自动名

约定：
- `admin` 不动（运营账号，大厅里不出现）；
- 新名字统一由 `app.domain.nicknames.pick` 生成，生成时把「保留的昵称 + 本次已分配」
  一起当占用集，所以不会撞名；
- 已经像主题词名（词表组合 + 可选编号）的昵称原地不动，跑多少遍都稳定。
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.db import session as db_session  # noqa: E402
from app.db.tables import UserRow  # noqa: E402
from app.domain import nicknames  # noqa: E402

THEME = re.compile(
    rf"^({'|'.join(nicknames.PREFIXES)})({'|'.join(nicknames.ROLES)})(\d{{2,4}})?$"
)
AUTO_HEX = re.compile(r"^投资人[0-9a-f]{4}$")


def looks_auto(nickname: str, email: str | None) -> bool:
    name = (nickname or "").strip()
    if not name:
        return True
    if AUTO_HEX.match(name):
        return True
    prefix = (email or "").split("@")[0].strip().lower()
    return bool(prefix) and name.strip().lower() == prefix


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真的写库（默认只打印）")
    ap.add_argument(
        "--only-auto",
        action="store_true",
        help="只改自动生成的昵称（投资人+hex / 邮箱前缀），保留用户自己填的",
    )
    args = ap.parse_args()

    with db_session() as s:
        rows = s.execute(select(UserRow.uid, UserRow.nickname, UserRow.email)).all()

    taken: set[str] = set()
    plan: list[tuple[str, str, str]] = []  # (uid, 旧名, 新名)
    keep: list[tuple[str, str]] = []

    for uid, nickname, email in rows:
        name = (nickname or "").strip()
        if uid == "admin" or THEME.match(name):
            taken.add(name)
            keep.append((uid, name))
            continue
        if args.only_auto and not looks_auto(name, email):
            taken.add(name)
            keep.append((uid, name))
            continue
        plan.append((uid, name, ""))

    for i, (uid, old, _) in enumerate(plan):
        new = nicknames.pick(lambda n: n in taken)
        taken.add(new)
        plan[i] = (uid, old, new)

    print(f"账号总数 {len(rows)}：保留 {len(keep)}，改名 {len(plan)}")
    for uid, old, new in plan:
        print(f"  {uid:<16} {old or '(空)':<20} → {new}")
    if keep:
        print("保留：")
        for uid, name in keep:
            print(f"  {uid:<16} {name}")

    if not args.apply:
        print("\n（dry-run，加 --apply 才写库）")
        return 0
    if not plan:
        print("没有需要改的")
        return 0

    with db_session() as s:
        for uid, old, new in plan:
            s.execute(
                UserRow.__table__.update().where(UserRow.uid == uid).values(nickname=new)
            )
    print(f"\n已写入 {len(plan)} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
