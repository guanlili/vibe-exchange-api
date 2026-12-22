"""观猹投稿自检：要能把「为什么收不到消耗」提前说清楚。

关键在于**分级**：
- 阻断项（地址打不开、模型名写错、Key 没权限）必须让作者改；
- 提示项（没绑 Key、演示地址不同域、观猹暂时连不上）不能拦住已能跑的作品。
"""

from __future__ import annotations

from app.domain import linkcheck
from app.domain import tokendance as td
from tests.conftest import API, auth


def _works(client, account: str, **extra):
    body = {
        "title": "自检作品",
        "description": "用来验证投稿自检。",
        "category": "工具",
        "demoUrl": "https://demo.example.com/app",
        "tokenPay": True,
        "tokendanceTrack": True,
        "appUrl": "https://demo.example.com/app",
        "modelSlug": "glm-4.5-air",
        **extra,
    }
    return client.post(f"{API}/works", headers=auth(account), json=body)


def _bind(client, monkeypatch, account: str = "u-chk-1") -> None:
    monkeypatch.setattr(td, "exchange_key", lambda code, verifier: "sk-check-0123456789abcdef")
    monkeypatch.setattr(td, "key_info", lambda key: {"name": "check", "expiresAt": None})
    monkeypatch.setattr(
        td, "balance", lambda key: {"credits": 1_000_000, "creditsUsed": 0, "balance": 1_000_000}
    )
    monkeypatch.setattr(td, "usage", lambda key, **kwargs: [])
    state = client.post(
        f"{API}/tokendance/authorize", headers=auth(account), params={"mode": "headless"}
    ).json()["data"]["state"]
    bound = client.post(
        f"{API}/tokendance/bind",
        headers=auth(account),
        json={"code": "code-1234567890", "state": state},
    )
    assert bound.status_code == 200, bound.text


def _check(client, work_id: str, account: str = "u-chk-1"):
    return client.post(f"{API}/works/{work_id}/tokendance/check", headers=auth(account))


def test_check_requires_author(client, monkeypatch) -> None:
    created = _works(client, "u-chk-1")
    work_id = created.json()["data"]["workId"]
    response = _check(client, work_id, "u-chk-2")
    assert response.status_code == 403


def test_unbound_author_gets_soft_model_item(client, monkeypatch) -> None:
    monkeypatch.setattr(linkcheck, "check", lambda url, timeout=5.0: {"ok": True, "status": 200})
    work_id = _works(client, "u-chk-1").json()["data"]["workId"]
    data = _check(client, work_id).json()["data"]
    assert data["ok"] is True
    by_key = {item["key"]: item for item in data["items"]}
    assert by_key["reachable"]["ok"] is True
    assert by_key["same_domain"]["ok"] is True
    assert by_key["model"]["blocking"] is False
    assert "绑定" in by_key["model"]["detail"]


def test_no_registered_model_skips_probe_even_when_bound(client, monkeypatch) -> None:
    monkeypatch.setattr(linkcheck, "check", lambda url: {"ok": True, "status": 200})
    _bind(client, monkeypatch)
    work_id = _works(client, "u-chk-1", modelSlug=None).json()["data"]["workId"]

    def unexpected_call(*args, **kwargs):
        raise AssertionError("未登记模型时不应调用网关")

    monkeypatch.setattr(td, "model_ids", unexpected_call)
    monkeypatch.setattr(td, "probe_model", unexpected_call)
    data = _check(client, work_id).json()["data"]
    items = {item["key"]: item for item in data["items"]}
    assert data["ok"] is True
    assert items["reachable"]["ok"] is True
    assert items["model"]["blocking"] is False
    assert items["model"]["ok"] is False
    assert "跳过" in items["model"]["label"]
    assert "model_allowed" not in items


def test_bad_domain_is_hint_not_blocker(client, monkeypatch) -> None:
    monkeypatch.setattr(linkcheck, "check", lambda url, timeout=5.0: {"ok": True, "status": 200})
    work_id = _works(
        client, "u-chk-1", appUrl="https://app.other.com/x", demoUrl="https://demo.example.com/app"
    ).json()["data"]["workId"]
    data = _check(client, work_id).json()["data"]
    by_key = {item["key"]: item for item in data["items"]}
    assert by_key["same_domain"]["ok"] is False
    assert by_key["same_domain"]["blocking"] is False
    assert data["ok"] is True


def test_unreachable_app_url_blocks(client, monkeypatch) -> None:
    monkeypatch.setattr(
        linkcheck, "check", lambda url, timeout=5.0: {"ok": False, "status": 502, "error": "502"}
    )
    work_id = _works(client, "u-chk-1").json()["data"]["workId"]
    data = _check(client, work_id).json()["data"]
    assert data["ok"] is False


def test_model_missing_from_catalog_blocks(client, monkeypatch) -> None:
    monkeypatch.setattr(linkcheck, "check", lambda url, timeout=5.0: {"ok": True, "status": 200})
    monkeypatch.setattr(td, "model_ids", lambda key: {"seed-2.0-mini"})
    _bind(client, monkeypatch)
    work_id = _works(client, "u-chk-1", appUrl="https://demo.example.com/a2").json()["data"]["workId"]
    data = _check(client, work_id).json()["data"]
    by_key = {item["key"]: item for item in data["items"]}
    assert by_key["model"]["ok"] is False
    assert data["ok"] is False


def test_model_forbidden_by_key_blocks(client, monkeypatch) -> None:
    monkeypatch.setattr(linkcheck, "check", lambda url, timeout=5.0: {"ok": True, "status": 200})
    monkeypatch.setattr(td, "model_ids", lambda key: {"glm-4.5-air"})
    monkeypatch.setattr(td, "probe_model", lambda key, model, app_url="": False)
    _bind(client, monkeypatch)
    work_id = _works(client, "u-chk-1", appUrl="https://demo.example.com/a3").json()["data"]["workId"]
    data = _check(client, work_id).json()["data"]
    by_key = {item["key"]: item for item in data["items"]}
    assert by_key["model_allowed"]["ok"] is False
    assert data["ok"] is False


def test_all_green_when_key_has_permission(client, monkeypatch) -> None:
    monkeypatch.setattr(linkcheck, "check", lambda url, timeout=5.0: {"ok": True, "status": 200})
    monkeypatch.setattr(td, "model_ids", lambda key: {"glm-4.5-air"})
    monkeypatch.setattr(td, "probe_model", lambda key, model, app_url="": True)
    _bind(client, monkeypatch)
    work_id = _works(client, "u-chk-1", appUrl="https://demo.example.com/a4").json()["data"]["workId"]
    data = _check(client, work_id).json()["data"]
    assert data["ok"] is True
    assert all(item["ok"] for item in data["items"])
