"""后台账号与角色：运营 / 超级管理员两档。

要挡住的四类错：

1. 运营能改奖池或导出结算——这是对外的钱，只给超管；
2. 账号停用后旧令牌还能用——停用要当场生效，不等 12 小时自然过期；
3. 把最后一个超管降级/停用——上线当天会把自己锁在门外；
4. 运营密钥兜底入口被关掉——超管自救通道不能因为账号体系上线而消失。
"""

from __future__ import annotations

import os

from app.security import password as pwd
from tests.conftest import API, auth

# conftest 统一配了这个密钥（后台令牌指纹绑在它上面），用例里不要再改
SECRET = os.environ.get("VIBE_ADMIN_SECRET", "test-admin-secret")
OWNER = {"email": "owner@vibe.test", "name": "李梨", "password": "OwnerPass123", "role": "owner"}
OPS = {"email": "ops@vibe.test", "name": "运营小王", "password": "OpsPass1234", "role": "ops"}


def _secret_token(client) -> dict[str, str]:
    res = client.post(f"{API}/admin/session", json={"secret": SECRET, "name": "李梨"})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['data']['token']}"}


def _create(client, owner_header, payload):
    res = client.post(f"{API}/admin/accounts", json=payload, headers=owner_header)
    assert res.status_code == 201, res.text
    return res.json()["data"]


def _login(client, email: str, password: str) -> dict[str, str]:
    res = client.post(f"{API}/admin/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['data']['token']}"}


def test_secret_login_is_owner(client) -> None:
    header = _secret_token(client)
    me = client.get(f"{API}/admin/me", headers=header)
    assert me.status_code == 200, me.text
    assert me.json()["data"] == {"id": None, "name": "李梨", "role": "owner", "via": "secret"}


def test_owner_can_create_and_ops_can_login(client) -> None:
    owner = _secret_token(client)
    created = _create(client, owner, OPS)
    assert created["role"] == "ops"
    assert created["status"] == "active"
    assert created["createdBy"] == "李梨"

    ops = _login(client, OPS["email"], OPS["password"])
    me = client.get(f"{API}/admin/me", headers=ops)
    assert me.json()["data"]["role"] == "ops"
    assert me.json()["data"]["via"] == "account"

    # 运营能进日常审稿
    assert client.get(f"{API}/admin/reviews", headers=ops).status_code == 200


def test_ops_cannot_touch_money_or_accounts(client) -> None:
    owner = _secret_token(client)
    _create(client, owner, OPS)
    ops = _login(client, OPS["email"], OPS["password"])

    assert client.get(f"{API}/admin/settlement/export", headers=ops).status_code == 403
    patch = client.patch(
        f"{API}/admin/awards/config", json={"totalPool": 100000}, headers=ops
    )
    assert patch.status_code == 403
    assert client.get(f"{API}/admin/accounts", headers=ops).status_code == 403
    assert (
        client.post(f"{API}/admin/accounts", json=OPS, headers=ops).status_code == 403
    )

    # 看可以，改不行：结算预览与奖池读接口对运营开放
    assert client.get(f"{API}/admin/awards/config", headers=ops).status_code == 200
    assert client.get(f"{API}/admin/settlement", headers=ops).status_code == 200


def test_disabling_account_kills_existing_token(client) -> None:
    owner = _secret_token(client)
    created = _create(client, owner, OPS)
    ops = _login(client, OPS["email"], OPS["password"])
    assert client.get(f"{API}/admin/reviews", headers=ops).status_code == 200

    res = client.patch(
        f"{API}/admin/accounts/{created['id']}", json={"status": "disabled"}, headers=owner
    )
    assert res.status_code == 200, res.text
    assert res.json()["data"]["status"] == "disabled"

    # 旧令牌立刻失效，不用等过期
    blocked = client.get(f"{API}/admin/reviews", headers=ops)
    assert blocked.status_code == 403, blocked.text
    # 停用后也登不进来
    again = client.post(
        f"{API}/admin/login", json={"email": OPS["email"], "password": OPS["password"]}
    )
    assert again.status_code == 403


def test_last_owner_cannot_be_demoted_or_disabled(client) -> None:
    owner = _secret_token(client)
    row = _create(client, owner, OWNER)
    owner_header = _login(client, OWNER["email"], OWNER["password"])

    demote = client.patch(
        f"{API}/admin/accounts/{row['id']}", json={"role": "ops"}, headers=owner_header
    )
    assert demote.status_code == 400, demote.text
    assert demote.json()["error"]["code"] == "LAST_OWNER"

    disable = client.patch(
        f"{API}/admin/accounts/{row['id']}", json={"status": "disabled"}, headers=owner_header
    )
    assert disable.status_code == 400

    # 有两个超管以后，降级其中一个就允许了
    _create(
        client,
        owner_header,
        {**OWNER, "email": "owner2@vibe.test", "name": "二把手"},
    )
    ok = client.patch(
        f"{API}/admin/accounts/{row['id']}", json={"role": "ops"}, headers=owner_header
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["data"]["role"] == "ops"


def test_bad_password_is_rejected_and_not_leaked(client) -> None:
    owner = _secret_token(client)
    _create(client, owner, OPS)
    wrong = client.post(
        f"{API}/admin/login", json={"email": OPS["email"], "password": "wrong-pass-1"}
    )
    assert wrong.status_code == 400
    assert wrong.json()["error"]["code"] == "BAD_ADMIN_LOGIN"
    # 账号不存在与密码错误给同一个错误码，不能让人试出哪些邮箱有后台
    unknown = client.post(
        f"{API}/admin/login", json={"email": "nobody@vibe.test", "password": "whatever1"}
    )
    assert unknown.status_code == 400
    assert unknown.json()["error"]["code"] == "BAD_ADMIN_LOGIN"


def test_duplicate_email_and_weak_password(client) -> None:
    owner = _secret_token(client)
    _create(client, owner, OPS)
    dup = client.post(f"{API}/admin/accounts", json=OPS, headers=owner)
    assert dup.status_code == 409

    weak = client.post(
        f"{API}/admin/accounts",
        json={**OPS, "email": "weak@vibe.test", "password": "12345678"},
        headers=owner,
    )
    assert weak.status_code == 400


def test_owner_can_reset_password_and_self_service_change(client) -> None:
    owner = _secret_token(client)
    created = _create(client, owner, OPS)

    reset = client.patch(
        f"{API}/admin/accounts/{created['id']}",
        json={"password": "NewOpsPass99"},
        headers=owner,
    )
    assert reset.status_code == 200, reset.text
    ops = _login(client, OPS["email"], "NewOpsPass99")

    # 自助改密：旧密码错要拦住，改完新密码生效
    bad = client.post(
        f"{API}/admin/password",
        json={"oldPassword": "nope", "newPassword": "ThirdPass123"},
        headers=ops,
    )
    assert bad.status_code == 400
    ok = client.post(
        f"{API}/admin/password",
        json={"oldPassword": "NewOpsPass99", "newPassword": "ThirdPass123"},
        headers=ops,
    )
    assert ok.status_code == 200, ok.text
    assert (
        client.post(
            f"{API}/admin/login",
            json={"email": OPS["email"], "password": "ThirdPass123"},
        ).status_code
        == 200
    )


def test_password_hash_is_scrypt_not_plaintext(client) -> None:
    owner = _secret_token(client)
    created = _create(client, owner, OPS)
    _ = client.app  # 只是保持依赖，真正校验走 store
    from app.store import store

    raw = store.admin_password_hash(created["id"])
    assert raw and raw.startswith("scrypt$")
    assert OPS["password"] not in raw
    assert pwd.verify_password(OPS["password"], raw)


def test_account_actions_are_audited(client) -> None:
    owner = _secret_token(client)
    created = _create(client, owner, OPS)
    client.patch(
        f"{API}/admin/accounts/{created['id']}", json={"role": "owner"}, headers=owner
    )
    rows = client.get(
        f"{API}/admin/audit", headers=owner, params={"limit": 20}
    ).json()["data"]["items"]
    actions = [row["action"] for row in rows]
    assert "admin.account.create" in actions
    assert "admin.account.update" in actions
    # 谁干的要能追到人：密钥登录署名 李梨
    assert any(row["actorId"] == "admin/李梨" for row in rows)


def test_activity_user_token_cannot_reach_admin(client) -> None:
    assert client.get(f"{API}/admin/me", headers=auth("u-normal")).status_code == 403


def test_clearing_secret_only_closes_fallback_login(client, monkeypatch) -> None:
    """抹掉运营密钥 = 只关掉兜底入口，不能把超管账号一起锁在门外。

    早先 kid 校验写成「密钥为空 → 一律失效」，运维照提议删掉密钥重启后，
    连账号登录签出的令牌也全 403，后台彻底进不去。
    """
    owner = _secret_token(client)
    created = _create(client, owner, {"email": "boss@vibe.test", "name": "老板", "password": "BossPass1234", "role": "owner"})

    monkeypatch.setenv("VIBE_ADMIN_SECRET", "")
    # 兜底入口关闭
    assert client.post(f"{API}/admin/session", json={"secret": "anything"}).status_code == 403
    # 账号登录照常，且令牌能改数据
    login = client.post(f"{API}/admin/login", json={"email": "boss@vibe.test", "password": "BossPass1234"})
    assert login.status_code == 200, login.text
    header = {"Authorization": f"Bearer {login.json()['data']['token']}"}
    me = client.get(f"{API}/admin/me", headers=header)
    assert me.status_code == 200, me.text
    assert me.json()["data"]["role"] == "owner"
    assert client.get(f"{API}/admin/users", headers=header).status_code == 200
    assert created["email"] == "boss@vibe.test"
