#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
造测试账号 + 观猹赛道作品（真实链路验收用）

用法:
    python3 scripts/make_test_work.py
    python3 scripts/make_test_work.py --base http://127.0.0.1:4317 \
        --account td-test-user \
        --app-url https://demo.example.com/td-test-td-test-user \
        --model glm-4.5-air

前置条件:
    1. 已启动本地 dev 服务: bash scripts/dev.sh
       (api http://127.0.0.1:4317, web http://127.0.0.1:4318)
    2. dev 环境开启 VIBE_ALLOW_DEV_TOKENS=1（dev 默认开），
       Authorization: Bearer dev:<account> 才可用。
    3. 仅用 Python 3 标准库，无需安装依赖。

本脚本只做两件事（幂等）:
    - GET /me/works 检查该账号是否已有观猹赛道作品；有则复用，不重复提交。
    - 没有则 POST /works 提交一件（tokendanceTrack + appUrl + modelSlug）。
绑定观猹 Key 需要真人去 tokendance.space 授权拿到 code，本脚本不代做，
只在结尾打印下一步指引。
"""

import argparse
import json
import sys
import urllib.error
import urllib.request

API = "/api/v1/events/vibe-2026"


def die(msg):
    print(msg, file=sys.stderr)
    sys.exit(1)


def http(method, url, token=None, body=None, timeout=10):
    """发一个 JSON 请求；任何非 2xx / 网络失败都打印原始响应并非 0 退出。"""
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.getcode()
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace") if hasattr(e, "read") else ""
        die("HTTP 错误: {} {}\n状态码: {}\n原始响应: {}".format(method, url, e.code, raw))
    except urllib.error.URLError as e:
        die("网络失败: {} {}\n原因: {}".format(method, url, e.reason))
    except Exception as e:
        die("请求异常: {} {}\n{}: {}".format(method, url, type(e).__name__, e))
    if not (200 <= status < 300):
        die("非成功状态: {} {}\n状态码: {}\n原始响应: {}".format(method, url, status, raw))
    return status, raw


def parse_json(raw, what):
    try:
        return json.loads(raw) if raw.strip() else None
    except ValueError as e:
        die("{} 返回的不是合法 JSON: {}\n原始响应: {}".format(what, e, raw))


def extract_works(payload, depth=0):
    """兼容 /me/works 返回裸数组或 {works:[...]} / {data:{works:[...]}} 等常见形状。"""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and depth < 4:
        for key in ("works", "items", "data", "results", "list", "records"):
            if key in payload:
                found = extract_works(payload[key], depth + 1)
                if found:
                    return found
    return []


def field(work, camel, snake=None):
    if camel in work:
        return work[camel]
    if snake and snake in work:
        return work[snake]
    return None


def is_track_work(work):
    """观猹赛道三件套：tokendanceTrack + appUrl + modelSlug（兼容 snake_case）。"""
    if not isinstance(work, dict):
        return False
    track = field(work, "tokendanceTrack", "tokendance_track")
    app_url = field(work, "appUrl", "app_url")
    model_slug = field(work, "modelSlug", "model_slug")
    return bool(track) and bool(app_url) and bool(model_slug)


def work_label(work):
    ident = field(work, "id") or field(work, "workId", "work_id") or "?"
    no = field(work, "workNo", "work_no") or field(work, "number") or field(work, "no")
    label = "id={}".format(ident)
    if no:
        label += " 编号={}".format(no)
    if field(work, "title"):
        label += " title={!r}".format(field(work, "title"))
    return label


def print_next_steps(base, api, account, token):
    web = base.replace(":4317", ":4318") if ":4317" in base else base
    print("""
== 下一步（真人操作）==
1) 打开活动站 {web} ，用该账号登录（dev token: Bearer {token}）。
2) 打开 https://tokendance.space 授权，拿到授权 code。
3) 把 code 粘回平台完成绑定（脚本不代做，需要真人授权）：
     POST {base}{api}/tokendance/authorize?mode=headless   -> 取 state
     POST {base}{api}/tokendance/bind
          body: {{"code":"<上一步拿到的 code>","state":"<authorize 返回的 state>"}}
4) 码到位后，在 admin 后台点「批量代兑」，然后查余额是否到账：
     GET {base}{api}/tokendance/status   （带该账号 auth: Bearer {token}）

备注：作品默认 pending；如需公开展示可在后台审核为 listed，
      但不影响「有观猹赛道作品」的领奖资格。
""".format(web=web, base=base, api=api, token=token))


def main():
    parser = argparse.ArgumentParser(description="造测试账号 + 观猹赛道作品（真实链路验收）")
    parser.add_argument("--base", default="http://127.0.0.1:4317", help="API base URL")
    parser.add_argument("--account", default="td-test-user", help="测试账号 id（用 dev:<account> 认证）")
    parser.add_argument("--app-url", default=None, help="作品 appUrl（全站唯一）")
    parser.add_argument("--model", default="glm-4.5-air", help="modelSlug")
    args = parser.parse_args()

    base = args.base.rstrip("/")
    account = args.account
    app_url = args.app_url or "https://demo.example.com/td-test-{}".format(account)
    model = args.model
    token = "dev:" + account
    works_url = base + API + "/works"
    me_works_url = base + API + "/me/works"

    print("== 造测试账号 + 观猹赛道作品 ==")
    print("API base : {}".format(base))
    print("账号     : {}  (token: Bearer {})".format(account, token))
    print("appUrl   : {}".format(app_url))
    print("modelSlug: {}".format(model))

    # 1) 幂等检查：该账号是否已有观猹赛道作品
    _, raw = http("GET", me_works_url, token=token)
    payload = parse_json(raw, "GET /me/works")
    works = extract_works(payload)
    print("\n[1/2] 该账号已有 {} 件作品".format(len(works)))
    for w in works:
        print("      - {} [{}]".format(
            work_label(w), "观猹赛道" if is_track_work(w) else "普通作品"))

    track = next((w for w in works if is_track_work(w)), None)
    if track is not None:
        print("\n      已存在观猹赛道作品，跳过提交（复用）。")
        print("      复用作品: {}".format(work_label(track)))
    else:
        # 2) 提交一件观猹赛道作品
        body = {
            "title": "能跑的小工具",
            "description": "一个真的能调模型的 AI 小工具。",
            "category": "工具",
            "demoUrl": app_url,
            "tokenPay": True,
            "tokendanceTrack": True,
            "appUrl": app_url,
            "modelSlug": model,
        }
        _, raw = http("POST", works_url, token=token, body=body)
        created = parse_json(raw, "POST /works")
        print("\n      已提交观猹赛道作品。返回：")
        print("      {}".format(raw))
        if isinstance(created, dict):
            # 接口用 Envelope 包一层，取 data 里的作品信息
            inner = created.get("data", created)
            print("      作品: {}".format(work_label(inner)))

    print_next_steps(base, API, account, token)


if __name__ == "__main__":
    main()
