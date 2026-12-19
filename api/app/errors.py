"""统一错误码。

前端只消费 { error: { code, message } }，message 可直接展示给用户。
业务校验一律走这里，不要用 FastAPI 默认的 422 结构，否则前端提示会变成英文。
"""

from __future__ import annotations


class ApiError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status: int = 400,
        *,
        recovery: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.retry_after: int | None = None
        # 合作方在 `TokenDance-Recovery-Action` 里给的「下一步该做什么」，
        # 原样透给前端做不同引导（重新授权 / 换模型 / 稍后重试）。
        self.recovery = recovery


def need_login() -> ApiError:
    return ApiError("NEED_LOGIN", "请先用 LinkGen 主站账号登录", 401)


def forbidden(message: str = "没有权限") -> ApiError:
    return ApiError("FORBIDDEN", message, 403)


def not_found(message: str = "内容不存在") -> ApiError:
    return ApiError("NOT_FOUND", message, 404)


def invalid(message: str, code: str = "INVALID_ARGUMENT") -> ApiError:
    return ApiError(code, message, 400)


def conflict(message: str, code: str = "CONFLICT") -> ApiError:
    return ApiError(code, message, 409)


def closed(message: str = "本期活动已结束") -> ApiError:
    return ApiError("EVENT_CLOSED", message, 409)


def rate_limited(retry_after: int, message: str = "") -> ApiError:
    """限流。前端按 Retry-After 秒数退避，不要把秒数写进文案。"""
    error = ApiError("RATE_LIMITED", message or f"操作太频繁，请 {retry_after} 秒后再试", 429)
    error.retry_after = retry_after
    return error
