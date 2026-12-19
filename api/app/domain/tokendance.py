"""观猹（TokenDance / TokenPay）官方接口的薄客户端。

只做三件事：把我们需要的几个端点包成函数、把 HTTP 错误翻译成业务可读的
`TokendanceError`、把微元/时间这些格式差异收敛在一处。**不碰存储、不碰业务规则**，
方便单测里用 `httpx.MockTransport` 直接替换。

口径（2026-12-19 实测，别再凭文档猜）：
- 授权是 OAuth 2.0 授权码 + S256 PKCE，但换出来的是**一把 API Key**，没有用户身份
- `usage` 记录里才有 `user_id` 和 `app_url`（`X-App-URL` 请求头原样回填）
- `usage` 的 `total` 恒为 0，分页只能靠 `end_id`
- 兑换码一次性，重复兑换返回 400 `invalid_request`「无效兑换码」
- 余额单位是微元，1 元 = 1,000,000
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
from typing import Any
from urllib.parse import quote

import httpx

DEFAULT_BASE = "https://tokendance.space"
# 额度单位：1 元 = 100 万微元
MICRO_PER_YUAN = 1_000_000


def base_url() -> str:
    return os.getenv("VIBE_TOKENDANCE_BASE", DEFAULT_BASE).strip().rstrip("/") or DEFAULT_BASE


def enabled() -> bool:
    """没配置就整块功能关闭（前端不显示入口，接口返回 503），不影响投票主流程。"""
    raw = os.getenv("VIBE_TOKENDANCE_ENABLED", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


class TokendanceError(Exception):
    """把远端错误收敛成四类，路由层据此给不同文案与状态码。

    kind:
    - `unauthorized`：Key 无效/被删/过期 → 让用户重新绑定
    - `forbidden`：Key 无权访问该模型，或应用被禁用 → 提示换个模型/找客服
    - `rate_limited`：429 → 稍后重试，后台任务要退避
    - `bad_request`：参数或兑换码无效（含「已使用」）
    - `unavailable`：网络/5xx → 可重试，但**兑换码不能盲目重试**，要落待对账
    """

    def __init__(
        self,
        kind: str,
        message: str,
        *,
        status: int | None = None,
        recovery: str | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.status = status
        self.recovery = recovery

    def __str__(self) -> str:  # pragma: no cover - 仅日志用
        return f"{self.kind}: {self.message}"


def _classify(status: int, body: Any, recovery: str | None) -> TokendanceError:
    message = ""
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or error.get("code") or "")
        elif isinstance(error, str):
            message = error
        message = message or str(body.get("message") or "")
    message = message.strip() or f"HTTP {status}"
    if status == 401:
        return TokendanceError("unauthorized", message, status=status, recovery=recovery)
    if status == 403:
        return TokendanceError("forbidden", message, status=status, recovery=recovery)
    if status == 429:
        return TokendanceError("rate_limited", message, status=status, recovery=recovery)
    if 400 <= status < 500:
        return TokendanceError("bad_request", message, status=status, recovery=recovery)
    return TokendanceError("unavailable", message, status=status, recovery=recovery)


def _request(
    method: str,
    path: str,
    *,
    key: str | None = None,
    json: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    app_url: str | None = None,
    timeout: float = 12.0,
) -> Any:
    url = f"{base_url()}{path}"
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if app_url:
        headers["X-App-URL"] = app_url
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request(method, url, headers=headers, json=json, params=params)
    except httpx.HTTPError as exc:  # 连接失败、超时、DNS
        raise TokendanceError("unavailable", f"观猹接口不可达：{exc.__class__.__name__}") from exc
    if response.status_code >= 400:
        try:
            body = response.json()
        except ValueError:
            body = None
        raise _classify(
            response.status_code,
            body,
            response.headers.get("TokenDance-Recovery-Action"),
        )
    if not response.content:
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise TokendanceError("unavailable", "观猹返回了非 JSON 内容") from exc


# —— PKCE ——


def new_verifier() -> str:
    """43–128 个 `[A-Za-z0-9-._~]`；token_urlsafe(48) 给 64 个字符，落在区间中间。"""
    return secrets.token_urlsafe(48)


def challenge_for(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def auth_url(
    *,
    challenge: str,
    callback_url: str | None = None,
    key_name: str | None = None,
    limit: int | None = None,
    quota_period: str | None = None,
    expiration: str | None = None,
    app_url: str | None = None,
) -> str:
    """拼授权页链接。

    `callback_url` 留空即 headless 模式（用户在授权页复制授权码粘回来）——
    线上是 http + hash 路由，官方要求回调必须 HTTPS 且不能带 `#`，所以这模式是兜底。
    """
    params: list[tuple[str, str]] = [("code_challenge", challenge), ("code_challenge_method", "S256")]
    if callback_url:
        params.insert(0, ("callback_url", callback_url))
    if key_name:
        params.append(("key_name", key_name))
    if limit:
        params.append(("limit", str(limit)))
    if quota_period:
        params.append(("quota_period", quota_period))
    if expiration:
        params.append(("expiration", expiration))
    # 注意：这里**不传 app_url**。app_url 决定 Key 的归因归属，应该是创作者作品地址，
    # 不该被"领钱用的 Key"污染成活动站地址。
    return f"{base_url()}/auth?{httpx.QueryParams(params)}"


def exchange_key(code: str, verifier: str) -> str:
    """授权码换 Key。授权码 10 分钟有效、只能用一次。"""
    body = _request(
        "POST",
        "/portal/api/v1/auth/keys",
        json={"code": code, "code_verifier": verifier, "code_challenge_method": "S256"},
    )
    key = ""
    if isinstance(body, dict):
        key = str(body.get("key") or "").strip()
    if not key:
        raise TokendanceError("bad_request", "授权码换 Key 失败：返回里没有 key")
    return key


# —— 账户 ——


def balance(key: str) -> dict[str, int]:
    body = _request("GET", "/portal/api/v1/user/balance", key=key)
    raw = (body or {}).get("balance") if isinstance(body, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    return {
        "credits": int(raw.get("credits") or 0),
        "creditsUsed": int(raw.get("credits_used") or 0),
        "balance": int(raw.get("balance") or 0),
    }


def key_info(key: str) -> dict[str, Any]:
    body = _request("GET", "/portal/api/v1/key", key=key)
    if not isinstance(body, dict):
        return {}
    return {
        "name": body.get("name"),
        "expiresAt": body.get("expires_at"),
        "quotaLimit": body.get("quota_limit"),
        "quotaPeriod": body.get("quota_period"),
        "effectiveRpm": body.get("effective_rpm"),
    }


def usage(
    key: str,
    *,
    limit: int = 500,
    end_id: str | None = None,
    window: str | None = None,
) -> list[dict[str, Any]]:
    """拉调用明细（新的在前）。`total` 恒为 0，别用它分页。"""
    params: dict[str, Any] = {"limit": max(1, min(int(limit), 500))}
    if end_id:
        params["end_id"] = end_id
    if window:
        params["window"] = window
    body = _request("GET", "/portal/api/v1/usage", key=key, params=params)
    items = (body or {}).get("items") if isinstance(body, dict) else None
    return [row for row in (items or []) if isinstance(row, dict)]


def redeem(key: str, code: str) -> int:
    """兑换码兑到「该 Key 所属用户」账上，返回到账微元。

    同一用户不能重复兑同一个码；重复调用返回 400「无效兑换码」，
    所以调用方必须在库里先占位（claimed），失败再回滚，不能并发发同一枚。
    """
    body = _request(
        "POST",
        "/portal/api/v1/redemption/redeem",
        key=key,
        json={"code": code},
    )
    credits = 0
    if isinstance(body, dict):
        try:
            credits = int(body.get("credits") or 0)
        except (TypeError, ValueError):
            credits = 0
    return credits


def _session_view(body: Any) -> dict[str, Any]:
    item = (body or {}).get("session") if isinstance(body, dict) else None
    item = item if isinstance(item, dict) else {}
    return {
        "id": item.get("id"),
        "amount": item.get("amount"),
        "status": item.get("status"),
        "paymentUrl": item.get("payment_url"),
        "alipayUrl": item.get("alipay_url"),
        "expiredAt": item.get("expired_at"),
        "createdAt": item.get("created_at"),
        "paidAt": item.get("paid_at"),
    }


def create_payment_session(key: str, amount: int) -> dict[str, Any]:
    """用本人的 Key 给他自己的观猹账户充值。

    钱由用户直接付给观猹（扫码 / 唤起支付宝），**不经过我们**，所以我们不碰资金、
    也不需要商户资质。`amount` 单位为元，官方只收 1–100000 的整数。
    """
    body = _request(
        "POST",
        "/portal/api/v1/payment/sessions",
        key=key,
        json={"amount": int(amount)},
    )
    return _session_view(body)


def payment_status(key: str, session_id: str) -> dict[str, Any]:
    body = _request(
        "GET", f"/portal/api/v1/payment/sessions/{quote(str(session_id), safe='')}", key=key
    )
    return _session_view(body)


def usage_all(
    key: str,
    *,
    window: str | None = None,
    page: int = 500,
    max_pages: int = 3,
) -> tuple[list[dict[str, Any]], bool]:
    """把 7 天明细翻页拉全（单页上限 500，官方没有 `total`）。

    返回 `(rows, truncated)`：`truncated=True` 表示翻到 `max_pages` 还是满页，
    说明这位用户调用量已经超过我们愿意在一次刷新里承担的量级。
    """
    rows: list[dict[str, Any]] = []
    end_id: str | None = None
    for _ in range(max(1, max_pages)):
        batch = usage(key, limit=page, end_id=end_id, window=window)
        rows.extend(batch)
        if len(batch) < page:
            return rows, False
        last = batch[-1].get("id") if batch else None
        if not last or str(last) == (end_id or ""):
            # 没有 id 就没法再往后翻；宁可停在已拿到的部分，也不要死循环
            return rows, True
        end_id = str(last)
    return rows, True


def model_ids(key: str) -> set[str]:
    body = _request("GET", "/gateway/v1/models", key=key)
    items = (body or {}).get("data") if isinstance(body, dict) else None
    ids: set[str] = set()
    for item in items or []:
        if isinstance(item, dict) and item.get("id"):
            ids.add(str(item["id"]))
    return ids


def probe_model(key: str, model: str, *, app_url: str = "https://linkgen.local/probe") -> bool:
    """发一次最小请求，确认这把 Key 真的有该模型权限（403 很常见，`/models` 不按 Key 过滤）。"""
    try:
        _request(
            "POST",
            "/gateway/v1/chat/completions",
            key=key,
            app_url=app_url,
            json={
                "model": model,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 1,
            },
        )
        return True
    except TokendanceError as exc:
        if exc.kind in {"forbidden", "bad_request"}:
            return False
        raise


def yuan(credits: int) -> float:
    """微元 → 元，保留两位（展示用）。"""
    return round(credits / MICRO_PER_YUAN, 2)
