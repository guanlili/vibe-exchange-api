"""全链路演练：从开盘前一路走到放榜，一个用例把整场活动演一遍。

单点规则已经各自有测试了，这里只验「阶段切换时整个系统还闭不闭合」：
开盘前写不进去 → 投票期能投能评能分享 → 锁仓期改投被拦、榜单隐藏、快照照打
→ 收盘后一切写操作关闭 → 结算导出 → 放榜后 awards 才出内容。
"""

from __future__ import annotations

from app.config import runtime_flags
from app.domain.clock import set_clock
from tests.conftest import API, auth

ADMIN = auth("admin")
OPEN = "2026-12-22T10:00:00+08:00"
LOCK = "2026-12-29T13:00:00+08:00"
CLOSED = "2026-12-31T10:00:00+08:00"
AWARDS = "2026-12-31T20:30:00+08:00"


def _invest(client, account: str, work: str, amount: int, comment: str):
    return client.post(
        f"{API}/works/{work}/investments",
        headers=auth(account),
        json={"amount": amount, "comment": comment},
    )


def test_full_event_lifecycle(client) -> None:
    # —— 1. 开盘前：读得到，写不进 ——
    set_clock("2026-12-19T10:00:00+08:00")
    assert client.get(f"{API}/market").json()["data"]["phase"] == "before_open"
    blocked = _invest(client, "u-e2e-1", "w-001", 100, "开盘前先试试能不能投进去")
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "EVENT_NOT_OPEN"

    # —— 2. 开盘：投票、评语、分享发钞 ——
    set_clock(OPEN)
    first = _invest(client, "u-e2e-1", "w-001", 100, "这个作品的想法最有意思")
    assert first.status_code == 200, first.text
    second = _invest(client, "u-e2e-2", "w-001", 200, "我也看好这一件作品")
    assert second.status_code == 200, second.text
    third = _invest(client, "u-e2e-3", "w-002", 100, "另一件也值得支持一下")
    assert third.status_code == 200, third.text

    comment_only = client.post(
        f"{API}/works/w-003/reviews",
        headers=auth("u-e2e-4"),
        json={"comment": "只想说两句不打算投票"},
    )
    assert comment_only.status_code == 200, comment_only.text

    # 邀请好友：带邀请码注册的新号与邀请人各得 3 张（u-e2e-1 已投 100 → 200+300）
    code = client.get(f"{API}/investor-report", headers=auth("u-e2e-1")).json()["data"]["inviteCode"]
    invitee = client.post(
        f"{API}/auth/register",
        headers={"X-Device-Id": "e2e-invitee"},
        json={
            "email": "e2e-invitee@example.com",
            "password": "vibe2026abc",
            "inviteCode": f"http://test.local/vibe/?ref={code}&act=vibe-2026",
        },
    )
    assert invitee.status_code == 200, invitee.text
    assert invitee.json()["data"]["inviteGranted"] == 3
    assert invitee.json()["data"]["balance"] == 600
    assert client.get(f"{API}/wallet", headers=auth("u-e2e-1")).json()["data"]["balance"] == 500

    board = client.get(f"{API}/rankings").json()["data"]
    assert board["hidden"] is False
    assert [row["workId"] for row in board["items"]][0] == "w-001"

    # —— 3. 锁仓：还能投新票，不能改投，榜单隐藏，快照照打 ——
    set_clock(LOCK)
    assert client.get(f"{API}/rankings").json()["data"]["hidden"] is True

    locked_realloc = client.post(
        f"{API}/portfolio/reallocate",
        headers=auth("u-e2e-1"),
        json={"workId": "w-001", "targetWorkId": "w-002", "amount": 100, "comment": "锁仓期想换一件试试"},
    )
    assert locked_realloc.status_code == 409
    assert locked_realloc.json()["error"]["code"] == "REALLOCATE_LOCKED"

    still_ok = _invest(client, "u-e2e-1", "w-003", 100, "锁仓期新开一件还是可以的")
    assert still_ok.status_code == 200, still_ok.text

    snap = client.post(f"{API}/admin/snapshots", headers=ADMIN)
    assert snap.status_code == 200
    assert snap.json()["data"]["phase"] == "locked"

    # —— 4. 收盘：写操作全关，读还在 ——
    set_clock(CLOSED)
    closed = _invest(client, "u-e2e-5", "w-001", 100, "收盘之后再投应该被拒绝")
    assert closed.status_code == 409
    assert closed.json()["error"]["code"] == "EVENT_CLOSED"
    assert client.get(f"{API}/market").json()["data"]["phase"] == "closed"

    # —— 5. 结算预览与导出名单一致 ——
    preview = client.get(f"{API}/admin/settlement", headers=ADMIN).json()["data"]
    csv_text = client.get(
        f"{API}/admin/settlement/export", headers=ADMIN, params={"totalPool": 100000}
    ).content.decode("utf-8-sig")
    assert preview["ranked"][0]["workId"] == "w-001"
    assert "VIBE-001" in csv_text
    assert f'{preview["creators"][0]["share"]:.0%}' in csv_text

    # —— 6. 放榜：默认不出内容，开关打开后才公示 ——
    set_clock(AWARDS)
    assert client.get(f"{API}/awards").json()["data"]["published"] is False
    patched = client.patch(
        f"{API}/admin/event", headers=ADMIN, json={"awardsPublished": True}
    )
    assert patched.status_code == 200
    awards = client.get(f"{API}/awards").json()["data"]
    assert awards["published"] is True
    assert any("VIBE-001" in (item.get("detail") or "") for item in awards["items"])

    runtime_flags.reset()
