"""接口级测试：主流程一条条跑通，错误码必须与前端约定一致。"""

from __future__ import annotations

import base64

from app.config import runtime_flags
from app.domain.clock import set_clock
from app.security.tokens import verify
from tests.conftest import API, LOCKED, auth

ADMIN = auth("admin")
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_health_reports_phase(client) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["data"]["phase"] == "voting"
    assert response.json()["data"]["eventId"] == "vibe-2026"


def test_event_id_alias_is_accepted(client) -> None:
    assert client.get("/api/v1/events/vibe2026/market").status_code == 200
    assert client.get("/api/v1/events/vibe-2026/market").status_code == 200
    assert client.get("/api/v1/events/other/market").status_code == 404


def test_wallet_requires_login(client) -> None:
    response = client.get(f"{API}/wallet")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "NEED_LOGIN"


def test_full_invest_flow(client) -> None:
    first = client.post(
        f"{API}/works/w-001/investments",
        headers=auth("u-api-1"),
        json={"amount": 100, "comment": "猫咪副驾的想法很可爱"},
    )
    assert first.status_code == 200, first.text
    assert first.json()["data"]["balance"] == 200
    assert first.json()["data"]["diversified"] is False

    again = client.post(
        f"{API}/works/w-001/investments",
        headers=auth("u-api-1"),
        json={"amount": 100, "comment": "再投一次试试看会不会被拦"},
    )
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "ALREADY_INVESTED"

    second = client.post(
        f"{API}/works/w-002/investments",
        headers=auth("u-api-1"),
        json={"amount": 200, "comment": "第二件也值得支持一下"},
    )
    assert second.status_code == 200, second.text
    assert second.json()["data"]["balance"] == 0
    assert second.json()["data"]["diversified"] is True

    wallet = client.get(f"{API}/wallet", headers=auth("u-api-1")).json()["data"]
    assert wallet["balance"] == 0
    assert wallet["investedWorks"] == 2
    assert {row["workId"] for row in wallet["holdings"]} == {"w-001", "w-002"}


def test_burning_whole_balance_on_first_vote_is_blocked(client) -> None:
    response = client.post(
        f"{API}/works/w-003/investments",
        headers=auth("u-api-2"),
        json={"amount": 300, "comment": "一次梭哈看会不会被拦住"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "POLICY_DIVERSIFY"


def test_comment_too_short_is_rejected(client) -> None:
    response = client.post(
        f"{API}/works/w-001/investments",
        headers=auth("u-api-5"),
        json={"amount": 100, "comment": "好看"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "COMMENT_TOO_SHORT"


def test_idempotency_key_prevents_double_spend(client) -> None:
    headers = {**auth("u-api-9"), "Idempotency-Key": "fixed-key-1"}
    body = {"amount": 100, "comment": "重试不应该扣两次钞票的"}
    first = client.post(f"{API}/works/w-001/investments", headers=headers, json=body)
    second = client.post(f"{API}/works/w-001/investments", headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    # requestId 每次请求都不同，比 data 就够
    assert first.json()["data"] == second.json()["data"]
    assert second.json()["data"]["balance"] == 200

    wallet = client.get(f"{API}/wallet", headers=auth("u-api-9")).json()["data"]
    assert wallet["balance"] == 200


def test_reallocate_moves_holding(client) -> None:
    client.post(
        f"{API}/works/w-001/investments",
        headers=auth("u-api-6"),
        json={"amount": 100, "comment": "第一件作品先投一百"},
    )
    client.post(
        f"{API}/works/w-002/investments",
        headers=auth("u-api-6"),
        json={"amount": 200, "comment": "第二件作品再投两百"},
    )

    moved = client.post(
        f"{API}/portfolio/reallocate",
        headers=auth("u-api-6"),
        json={"fromWorkId": "w-002", "toWorkId": "w-003", "amount": 100},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["data"]["reallocationsUsed"] == 1
    holdings = {row["workId"]: row["amount"] for row in moved.json()["data"]["holdings"]}
    assert holdings == {"w-001": 100, "w-002": 100, "w-003": 100}

    set_clock(LOCKED)
    locked = client.post(
        f"{API}/portfolio/reallocate",
        headers=auth("u-api-6"),
        json={"fromWorkId": "w-002", "toWorkId": "w-003", "amount": 100},
    )
    assert locked.status_code == 409
    assert locked.json()["error"]["code"] == "REALLOCATE_LOCKED"


def test_single_holding_cannot_reallocate_to_cash(client) -> None:
    client.post(
        f"{API}/works/w-001/investments",
        headers=auth("u-api-7"),
        json={"amount": 100, "comment": "只投一件作品试试看"},
    )
    response = client.post(
        f"{API}/portfolio/reallocate",
        headers=auth("u-api-7"),
        json={"fromWorkId": "w-001", "toWorkId": None, "amount": 100},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "POLICY_DIVERSIFY"


def test_invite_link_and_retired_share_claim(client) -> None:
    """发钞口换成「邀请链接 + 好友注册」：链接只生成一次，老的核销入口下线。"""
    first = client.post(f"{API}/share/intents", headers=auth("u-api-3"))
    assert first.status_code == 200, first.text
    assert first.json()["data"]["alreadyIssued"] is False
    again = client.post(f"{API}/share/intents", headers=auth("u-api-3")).json()["data"]
    assert again["alreadyIssued"] is True

    retired = client.post(
        f"{API}/share/claims", headers=auth("u-api-3"), json={"shareId": "stale"}
    )
    assert retired.status_code == 409
    assert retired.json()["error"]["code"] == "SHARE_CLAIM_RETIRED"
    wallet = client.get(f"{API}/wallet", headers=auth("u-api-3")).json()["data"]
    assert wallet["balance"] == 300  # 只在好友真的注册后才加票


def test_rankings_hidden_in_lock_period_but_voting_continues(client) -> None:
    set_clock(LOCKED)
    rankings = client.get(f"{API}/rankings?board=main").json()["data"]
    assert rankings["hidden"] is True
    assert rankings["items"] == []

    invest = client.post(
        f"{API}/works/w-004/investments",
        headers=auth("u-api-4"),
        json={"amount": 100, "comment": "锁仓期还能投新票对吧"},
    )
    assert invest.status_code == 200, invest.text


def test_public_work_hides_moderation_fields(client) -> None:
    data = client.get(f"{API}/works/w-001").json()["data"]
    assert "rejectReason" not in data
    assert "haltedReason" not in data
    assert data["status"] == "listed"


def test_create_work_then_limit_at_three(client) -> None:
    for index in range(3):
        response = client.post(
            f"{API}/works",
            headers=auth("creator-new"),
            json={
                "title": f"我的第 {index} 件作品",
                "description": "用一句话说清楚它解决什么问题。",
                "category": "工具",
                "demoUrl": "https://example.com/demo",
                "tokenPay": False,
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["data"]["status"] == "pending"

    blocked = client.post(
        f"{API}/works",
        headers=auth("creator-new"),
        json={"title": "第四件作品", "demoUrl": "https://example.com/fourth"},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "WORK_LIMIT"


def test_create_work_rejects_non_http_demo_url(client) -> None:
    response = client.post(
        f"{API}/works",
        headers=auth("creator-bad"),
        json={"title": "奇怪的作品", "demoUrl": "javascript:alert(1)"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "DEMO_URL_INVALID"


def test_category_must_be_one_of_preset(client) -> None:
    """分类只认活动既有那几类：自造分类（「AI 游戏」「办公」）以前能落库，
    导致大厅按分类筛选点了看不见作品，现在必须 400。"""
    bad = client.post(
        f"{API}/works",
        headers=auth("creator-cat"),
        json={
            "title": "自造分类的作品",
            "description": "用一句话说清楚它解决什么问题。",
            "category": "AI 游戏",
            "demoUrl": "https://example.com/cat",
        },
    )
    assert bad.status_code == 400, bad.text
    assert bad.json()["error"]["code"] == "INVALID_ARGUMENT"

    ok = client.post(
        f"{API}/works",
        headers=auth("creator-cat"),
        json={
            "title": "正经分类的作品",
            "description": "用一句话说清楚它解决什么问题。",
            "category": "音频",
            "demoUrl": "https://example.com/cat",
        },
    )
    assert ok.status_code == 200, ok.text
    work_id = ok.json()["data"]["workId"]

    edited = client.put(
        f"{API}/works/{work_id}",
        headers=auth("creator-cat"),
        json={"category": "办公"},
    )
    assert edited.status_code == 400, edited.text
    # 合法分类照常能改，证明拦的是自造名而不是整个编辑口
    fine = client.put(
        f"{API}/works/{work_id}", headers=auth("creator-cat"), json={"category": "音频"}
    )
    assert fine.status_code == 200, fine.text


def test_upload_returns_media_url(client) -> None:
    payload = base64.b64encode(PNG_BYTES).decode()
    response = client.post(
        f"{API}/uploads", headers=auth("u-api-1"), json={"data": payload, "type": "image"}
    )
    assert response.status_code == 200, response.text
    url = response.json()["data"]["url"]
    assert url.startswith("/media/") and url.endswith(".png")
    assert client.get(url).status_code == 200


def test_upload_requires_login(client) -> None:
    """匿名上传曾经是 200：等于对外开了个挂我们域名的免费图床。"""
    payload = base64.b64encode(PNG_BYTES).decode()
    response = client.post(f"{API}/uploads", json={"data": payload, "type": "image"})
    assert response.status_code == 401


def test_upload_rejects_wrong_signature(client) -> None:
    payload = base64.b64encode(b"not-an-image").decode()
    response = client.post(
        f"{API}/uploads", headers=auth("u-api-1"), json={"data": payload, "type": "image"}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "UPLOAD_TYPE_NOT_ALLOWED"


def test_admin_routes_need_admin(client) -> None:
    denied = client.get(f"{API}/admin/settlement", headers=auth("u-api-1"))
    assert denied.status_code == 403

    allowed = client.get(f"{API}/admin/settlement", headers=ADMIN)
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["data"]["creatorTotal"] <= 0.7


def test_trading_switch_blocks_money_operations(client) -> None:
    runtime_flags.trading_enabled = False
    invested = client.post(
        f"{API}/works/w-001/investments",
        headers=auth("u-api-8"),
        json={"amount": 100, "comment": "关盘之后应该投不进去"},
    )
    assert invested.status_code == 409
    assert invested.json()["error"]["code"] == "EVENT_CLOSED"

    voted = client.post(
        f"{API}/works/w-002/investments",
        headers=auth("u-api-8"),
        json={"amount": 100, "comment": "关盘之后也不该投得进去"},
    )
    assert voted.status_code == 409
    assert voted.json()["error"]["code"] == "EVENT_CLOSED"


def test_session_issues_signed_token(client) -> None:
    response = client.post(f"{API}/auth/session", headers=auth("u-session"), json={})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    # 不再是原样回显 dev token，而是签发的签名令牌
    assert data["token"].startswith("v1.")
    assert data["token"] != "dev:u-session"
    assert verify(data["token"])["sub"] == "u-session"
    assert data["balance"] == 300
    assert data["expiresAt"]

    # 签发的令牌可以直接当身份用
    wallet = client.get(f"{API}/wallet", headers=bearer(data["token"]))
    assert wallet.status_code == 200
    assert wallet.json()["data"]["balance"] == 300
