"""观猹（TokenPay）专项赛道的作品登记口径。

这几条不是「接口能不能通」，而是**消耗统计会不会串**：
- App URL 是 TokenPay 的归因键，两个作品填同一地址 = 两件作品的消耗并成一笔
- 登记后改地址，历史调用不会迁移 → 评奖数据凭空少一半
- 视频类作品没有可调用的 AI 交互，不该出现在赛道里
"""

from __future__ import annotations

from tests.conftest import API, auth

ADMIN = auth("admin")


def _submit(client, account: str, **extra):
    body = {
        "title": "观猹赛道作品",
        "description": "一个能实际玩的 AI 小工具。",
        "category": "工具",
        "demoUrl": "https://example.com/demo",
        "tokenPay": True,
        **extra,
    }
    return client.post(f"{API}/works", headers=auth(account), json=body)


def test_track_requires_app_url_but_model_is_optional(client) -> None:
    missing = _submit(client, "u-td-1", tokendanceTrack=True)
    assert missing.status_code == 400
    assert missing.json()["error"]["code"] == "APP_URL_MISSING"

    no_model = _submit(
        client, "u-td-1", tokendanceTrack=True, appUrl="https://demo.example.com/app"
    )
    assert no_model.status_code == 200, no_model.text
    work_id = no_model.json()["data"]["workId"]
    work = client.get(f"{API}/works/{work_id}", headers=auth("u-td-1")).json()["data"]
    assert work["tokendanceTrack"] is True
    assert work["modelSlug"] is None


def test_track_still_validates_provided_model(client) -> None:
    response = _submit(
        client, "u-td-model", tokendanceTrack=True,
        appUrl="https://demo.example.com/app", modelSlug="x" * 65,
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "MODEL_INVALID"


def test_track_rejects_hash_and_credentials(client) -> None:
    hashed = _submit(
        client,
        "u-td-2",
        tokendanceTrack=True,
        appUrl="https://demo.example.com/#/play",
        modelSlug="deepseek-v3.2",
    )
    assert hashed.status_code == 400
    assert hashed.json()["error"]["code"] == "APP_URL_INVALID"

    creds = _submit(
        client,
        "u-td-2",
        tokendanceTrack=True,
        appUrl="https://user:pass@demo.example.com/",
        modelSlug="deepseek-v3.2",
    )
    assert creds.status_code == 400


def test_video_work_cannot_join_track(client) -> None:
    response = _submit(
        client,
        "u-td-3",
        category="视频",
        tokendanceTrack=True,
        appUrl="https://video.example.com/",
        modelSlug="deepseek-v3.2",
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "TOKENDANCE_VIDEO"


def test_public_work_exposes_track_but_not_app_url(client) -> None:
    created = _submit(
        client,
        "u-td-4",
        tokendanceTrack=True,
        appUrl="https://td4.example.com/play",
        modelSlug="deepseek-v3.2",
    )
    assert created.status_code == 200, created.text
    work_id = created.json()["data"]["workId"]

    # 待审作品不再对匿名/他人公开：拿到 id 也读不到内容
    assert client.get(f"{API}/works/{work_id}").status_code == 404
    assert (
        client.get(f"{API}/works/{work_id}", headers=auth("u-td-other")).status_code == 404
    )

    public = client.get(f"{API}/works/{work_id}", headers=auth("u-td-4")).json()["data"]
    assert public["tokendanceTrack"] is True
    assert public["modelSlug"] == "deepseek-v3.2"
    assert "appUrl" not in public  # 归因地址只给后台看，不对外

    admin = client.get(f"{API}/admin/works", headers=ADMIN, params={"status": "pending"})
    items = admin.json()["data"]["items"]
    row = next(item for item in items if item["workId"] == work_id)
    assert row["appUrl"] == "https://td4.example.com/play"


def test_same_app_url_cannot_be_registered_twice(client) -> None:
    first = _submit(
        client,
        "u-td-5",
        tokendanceTrack=True,
        appUrl="https://one.example.com/app",
        modelSlug="deepseek-v3.2",
    )
    assert first.status_code == 200, first.text

    second = _submit(
        client,
        "u-td-6",
        tokendanceTrack=True,
        appUrl="https://one.example.com/app",
        modelSlug="glm-4.6",
    )
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "APP_URL_TAKEN"


def test_app_url_is_locked_after_registration(client) -> None:
    created = _submit(
        client,
        "u-td-7",
        tokendanceTrack=True,
        appUrl="https://locked.example.com/app",
        modelSlug="deepseek-v3.2",
    )
    work_id = created.json()["data"]["workId"]

    changed = client.put(
        f"{API}/works/{work_id}",
        headers=auth("u-td-7"),
        json={"appUrl": "https://moved.example.com/app"},
    )
    assert changed.status_code == 409
    assert changed.json()["error"]["code"] == "APP_URL_LOCKED"

    # 模型名可以改（写死在哪版代码里由创作者自己维护），地址不行
    renamed = client.put(
        f"{API}/works/{work_id}",
        headers=auth("u-td-7"),
        json={"modelSlug": "glm-4.6"},
    )
    assert renamed.status_code == 200, renamed.text


def test_leaving_track_clears_app_url(client) -> None:
    created = _submit(
        client,
        "u-td-8",
        tokendanceTrack=True,
        appUrl="https://leave.example.com/app",
        modelSlug="deepseek-v3.2",
    )
    work_id = created.json()["data"]["workId"]

    left = client.put(
        f"{API}/works/{work_id}", headers=auth("u-td-8"), json={"tokendanceTrack": False}
    )
    assert left.status_code == 200, left.text

    admin = client.get(f"{API}/admin/works", headers=ADMIN, params={"status": "pending"})
    items = admin.json()["data"]["items"]
    row = next(item for item in items if item["workId"] == work_id)
    assert row["tokendanceTrack"] is False
    assert row["appUrl"] is None
    assert row["modelSlug"] is None


def test_edit_cannot_bypass_copy_limits(client) -> None:
    """改稿要和首次提交同一套文案口径。

    早先 edit 只校验「作品名 ≥2 字」，于是可以：先交一份合规稿过审，
    再改稿把介绍写成 900 字（提交时上限 800）——审核页和详情页排版会被顶坏，
    内容安全那一条也绕过去了。
    """
    created = _submit(client, "u-td-9")
    work_id = created.json()["data"]["workId"]

    too_long = client.put(
        f"{API}/works/{work_id}",
        headers=auth("u-td-9"),
        json={"description": "长" * 900},
    )
    assert too_long.status_code == 400

    too_long_title = client.put(
        f"{API}/works/{work_id}",
        headers=auth("u-td-9"),
        json={"title": "标题" * 30},
    )
    assert too_long_title.status_code == 400

    # 合规改稿仍然能过，别把正常改稿一起挡了
    ok = client.put(
        f"{API}/works/{work_id}",
        headers=auth("u-td-9"),
        json={"description": "改了一版介绍，说明更清楚了。"},
    )
    assert ok.status_code == 200, ok.text
