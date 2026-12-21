"""请求上下文：IP 哈希、网段哈希、设备指纹、UA、requestId。

原始 IP 不落库：只存 HMAC 后的短哈希，既能做「同 IP 多账号」比对，又不留个人信息。
网段哈希（IPv4 取 /24、IPv6 取 /64）用来挡「同一台云主机换 IP 批量开号」，
单机多拨号脚本骗不过网段这一层，也不需要知道具体地址。
设备指纹来自前端 `X-Device-Id`（localStorage 里生成的随机 id），拿不到就退化成 IP 哈希。
"""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, Request

from app.trace import current_request_id


def _salt() -> bytes:
    return os.getenv("VIBE_SESSION_SECRET", "dev-only-insecure-session-secret").encode()


def _client_ip(request: Request) -> str:
    """取真实客户端 IP。

    顺序很重要：**先看 X-Real-IP**——那是我们自己的 nginx 用 `$remote_addr` 覆盖写的，
    客户端伪造不了；X-Forwarded-For 取**最后一跳**，因为 `$proxy_add_x_forwarded_for`
    会把客户端自带的头追加在前面，取第一跳等于把「我是谁」交给调用方自己填，
    所有按 IP 的限流（登录、投票、开号）都能被一个请求头绕过去。

    `VIBE_TRUST_PROXY=0` 时两个头都不看，直接用 socket 地址。
    """
    trust = os.getenv("VIBE_TRUST_PROXY", "1").strip().lower() not in {"0", "false", "no"}
    if trust:
        real = request.headers.get("x-real-ip", "").strip()
        if real:
            return real
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
            if hops:
                return hops[-1]
    return request.client.host if request.client else "unknown"


def ip_hash(value: str) -> str:
    return hmac.new(_salt(), value.encode(), hashlib.sha256).hexdigest()[:16]


def subnet_of(value: str) -> str:
    """IPv4 取前三段（/24），IPv6 取前四组（/64）；解析不了就原样当一段。"""
    import ipaddress

    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return value
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped:
            parts = str(addr.ipv4_mapped).split(".")[:3]
            return ".".join(parts) + ".0"
        return ":".join(addr.exploded.split(":")[:4]) + "::"
    return ".".join(str(addr).split(".")[:3]) + ".0"


@dataclass(frozen=True, slots=True)
class RequestCtx:
    ipHash: str
    ipSubnet: str
    userAgent: str
    deviceId: str | None
    requestId: str
    # 邀请码：前端从 `?ref=` 里存下来，注册/一键进入时放进 `X-Invite-Code` 头。
    # 只用于「新账号第一次建号」的归因，老用户带过来不会重复发奖。
    inviteCode: str | None = None

    @property
    def device(self) -> str:
        """没有设备指纹时退化成 IP 哈希，保证聚类信号不会完全失效。"""
        return self.deviceId or f"ip:{self.ipHash}"


def request_ctx(
    request: Request,
    device_id: Annotated[str | None, Header(alias="X-Device-Id")] = None,
    invite_code: Annotated[str | None, Header(alias="X-Invite-Code")] = None,
) -> RequestCtx:
    device = (device_id or "").strip()[:64] or None
    client_ip = _client_ip(request)
    return RequestCtx(
        ipHash=ip_hash(client_ip),
        ipSubnet=ip_hash(subnet_of(client_ip)),
        userAgent=(request.headers.get("user-agent", "") or "")[:200],
        deviceId=device,
        requestId=current_request_id(),
        inviteCode=(invite_code or "").strip()[:120] or None,
    )


CtxDep = Annotated[RequestCtx, Depends(request_ctx)]
