"""安全与防作弊测试：身份、限流、审计、可疑投票、剔除。"""

from __future__ import annotations

import json
import time

from app.security import tokens
from tests.conftest import API, auth


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def register(client, nickname: str, device: str | None = None) -> tuple[str, dict]:
    headers = {"X-Device-Id": device} if device else {}
    response = client.post(
        f"{API}/auth/register", json={"nickname": nickname}, headers=headers
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    return data["token"], data


# —— 身份 ——


def test_token_is_signed_and_verifiable(client) -> None:
    token, data = register(client, "林小满", device="device-a")
    assert token.startswith("v1.")
    payload = tokens.verify(token)
    assert payload["sub"] == data["userId"]
    assert payload["exp"] > time.time()

    wallet = client.get(f"{API}/wallet", headers=bearer(token))
    assert wallet.status_code == 200


def test_forged_token_is_rejected(client) -> None:
    token, _ = register(client, "张三丰", device="device-b")
    _, body, sig = token.split(".")

    # 改 payload 不改签名：签名对不上
    forged_payload = tokens._b64(
        json.dumps({"adm": True, "exp": int(time.time()) + 999, "sub": "admin", "ver": 1}).encode()
    )
    assert client.get(f"{API}/wallet", headers=bearer(f"v1.{forged_payload}.{sig}")).status_code == 401
    # 直接瞎编
    assert client.get(f"{API}/wallet", headers=bearer("v1.abc.def")).status_code == 401
    assert client.get(f"{API}/wallet", headers=bearer(body)).status_code == 401


def test_expired_token_is_rejected(client) -> None:
    expired = tokens._b64(
        json.dumps({"adm": False, "exp": int(time.time()) - 60, "sub": "u-old", "ver": 1}).encode()
    )
    response = client.get(f"{API}/wallet", headers=bearer(f"v1.{expired}.{tokens._sign(expired)}"))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "NEED_LOGIN"


def test_dev_token_can_be_shut_off(client, monkeypatch) -> None:
    assert client.get(f"{API}/wallet", headers=auth("u-dev")).status_code == 200
    monkeypatch.setenv("VIBE_ALLOW_DEV_TOKENS", "false")
    blocked = client.get(f"{API}/wallet", headers=auth("u-dev"))
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "FORBIDDEN"


def test_admin_requires_admin_flag(client) -> None:
    token, _ = register(client, "普通用户", device="device-c")
    assert client.get(f"{API}/admin/audit", headers=bearer(token)).status_code == 403

    admin_token, _ = tokens.issue("admin", admin=True)  # type: ignore[misc]
    assert client.get(f"{API}/admin/audit", headers=bearer(admin_token)).status_code == 200


# —— 限流 ——


def test_review_rate_limit_returns_retry_after(client) -> None:
    statuses = []
    last = None
    for index in range(7):
        last = client.post(
            f"{API}/works/w-001/reviews",
            headers=auth("u-ratelimit"),
            json={"comment": f"这是我的第 {index} 条认真评语内容"},
        )
        statuses.append(last.status_code)
    assert statuses[:6] == [200] * 6
    assert last is not None and last.status_code == 429
    assert last.json()["error"]["code"] == "RATE_LIMITED"
    assert int(last.headers["Retry-After"]) > 0


def test_oversized_body_is_rejected(client) -> None:
    huge = "评" * (1100 * 1024)
    response = client.post(
        f"{API}/works/w-001/investments",
        headers=auth("u-big"),
        json={"amount": 100, "comment": huge},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


# —— 防作弊 ——


def test_same_device_multi_account_vote_is_flagged(client) -> None:
    first, first_data = register(client, "甲同学", device="device-farm")
    second, second_data = register(client, "乙同学", device="device-farm")

    r1 = client.post(
        f"{API}/works/w-001/investments",
        headers={**bearer(first), "X-Device-Id": "device-farm"},
        json={"amount": 100, "comment": "这件作品的分镜节奏我很喜欢"},
    )
    assert r1.status_code == 200, r1.text

    r2 = client.post(
        f"{API}/works/w-001/investments",
        headers={**bearer(second), "X-Device-Id": "device-farm"},
        json={"amount": 100, "comment": "同设备第二个人也来投一票试试"},
    )
    assert r2.status_code == 200, r2.text

    risk = client.get(f"{API}/admin/risk", headers=auth("admin")).json()["data"]
    flagged = [row for row in risk["items"] if row["accountId"] == second_data["userId"]]
    assert flagged, risk
    assert "DEVICE_CLUSTER" in flagged[0]["flags"]
    # 第一个账号不该被牵连
    assert not [
        row for row in risk["items"] if row["accountId"] == first_data["userId"]
    ] or "DEVICE_CLUSTER" not in [
        row["flags"] for row in risk["items"] if row["accountId"] == first_data["userId"]
    ][0]


def test_fresh_account_vote_is_flagged(client) -> None:
    token, data = register(client, "刚注册的人", device="device-new")
    client.post(
        f"{API}/works/w-002/investments",
        headers={**bearer(token), "X-Device-Id": "device-new"},
        json={"amount": 100, "comment": "刚领到钞票就来支持喜欢的作品"},
    )
    risk = client.get(f"{API}/admin/risk", headers=auth("admin")).json()["data"]
    row = next(row for row in risk["items"] if row["accountId"] == data["userId"])
    assert "FRESH_ACCOUNT" in row["flags"]


def test_copied_comment_is_flagged(client) -> None:
    same = "这个作品的交互设计让我想到小时候的玩具"
    for index, account in enumerate(["u-copy-1", "u-copy-2", "u-copy-3"]):
        response = client.post(
            f"{API}/works/w-003/investments",
            headers=auth(account),
            json={"amount": 100, "comment": same},
        )
        assert response.status_code == 200, response.text
        _ = index
    risk = client.get(f"{API}/admin/risk", headers=auth("admin")).json()["data"]
    assert any("COPIED_COMMENT" in row["flags"] for row in risk["items"])


def test_exclude_refunds_and_removes_votes(client) -> None:
    token, data = register(client, "被剔除的人", device="device-x")
    invest = client.post(
        f"{API}/works/w-004/investments",
        headers={**bearer(token), "X-Device-Id": "device-x"},
        json={"amount": 100, "comment": "这条投票之后会被运营剔除掉"},
    )
    assert invest.status_code == 200, invest.text
    assert invest.json()["data"]["balance"] == 200

    risk = client.get(f"{API}/admin/risk", headers=auth("admin")).json()["data"]
    row = next(row for row in risk["items"] if row["accountId"] == data["userId"])

    excluded = client.post(
        f"{API}/admin/investments/{row['investmentId']}/exclude",
        headers=auth("admin"),
        json={"reason": "同设备小号"},
    )
    assert excluded.status_code == 200, excluded.text
    assert excluded.json()["data"]["status"] == "excluded"

    wallet = client.get(f"{API}/wallet", headers=bearer(token)).json()["data"]
    assert wallet["balance"] == 300  # 钱原路退回
    assert wallet["holdings"] == []  # 持仓清空

    # 剔除后榜单里不再有这件作品的票
    rankings = client.get(f"{API}/rankings?board=main").json()["data"]
    assert all(item["workId"] != "w-004" for item in rankings["items"])


# —— 审计与响应头 ——


def test_admin_action_is_audited(client) -> None:
    client.post(
        f"{API}/admin/works/w-001/review",
        headers=auth("admin"),
        json={"approve": False, "reason": "演示地址打不开"},
    )
    audit = client.get(f"{API}/admin/audit?limit=10", headers=auth("admin")).json()["data"]
    row = next(item for item in audit["items"] if item["action"] == "work.decide")
    assert row["actorId"] == "admin"
    assert row["target"] == "w-001"
    assert "rejected" in row["detail"]
    assert row["requestId"]


def test_security_headers_are_set(client) -> None:
    response = client.get("/health")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert response.headers["Referrer-Policy"] == "no-referrer"


def test_retired_share_claim_does_not_pay(client) -> None:
    """老的两段式发钞下线后：谁来核销都只拿到一句人话，余额不动。"""
    owner = auth("u-share-owner")
    other = auth("u-share-other")
    before = client.get(f"{API}/wallet", headers=other).json()["data"]["balance"]
    claimed = client.post(f"{API}/share/claims", headers=other, json={"shareId": "anything"})
    assert claimed.status_code == 409
    assert claimed.json()["error"]["code"] == "SHARE_CLAIM_RETIRED"
    assert client.get(f"{API}/wallet", headers=other).json()["data"]["balance"] == before
    link = client.post(f"{API}/share/intents", headers=owner).json()["data"]["link"]
    assert link
