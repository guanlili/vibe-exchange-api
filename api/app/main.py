"""应用装配：错误包、日志、CORS、健康检查、路由挂载。"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__
from app.cache import cache
from app.config import event_config, phase_at
from app.domain.clock import iso, now
from app.domain.snapshot import snapshot_enabled, snapshot_loop
from app.errors import ApiError
from app.routers import all_routers
from app.routers.uploads import MEDIA_DIR
from app.schemas import Envelope, Health
from app.security import tokens
from app.trace import new_request_id

logger = logging.getLogger("vibe.api")

DESCRIPTION = (
    "LinkGen 主站负责账号与会话，本服务只做活动能力："
    "挂牌、百元大钞投票、改投、评语、分享发钞、榜单与结算。"
    "百元大钞只计票，TokenPay 算力另算，两者不混账。"
)

DEFAULT_ORIGINS = (
    "http://127.0.0.1:4318",
    "http://localhost:4318",
    "http://127.0.0.1:5173",
    "http://localhost:5173",
)

JSON_BODY_LIMIT = 1 * 1024 * 1024
# 25MB 视频走 base64，编码后约 33.4MB，再留 2MB 给 JSON 外壳
UPLOAD_BODY_LIMIT = 36 * 1024 * 1024

# 前端用 operations["getWork"]、Data<"getMarket"> 这类名字引用类型，
# 所以 operationId 必须锁死成原契约那套，不能让 FastAPI 自动生成。
OPERATION_IDS: dict[tuple[str, str], str] = {
    ("GET", "/health"): "health",
    ("POST", "/api/v1/events/{eventId}/auth/session"): "authSession",
    ("POST", "/api/v1/events/{eventId}/auth/sso"): "ssoLogin",
    ("POST", "/api/v1/events/{eventId}/auth/bind"): "bindIdentity",
    ("POST", "/api/v1/events/{eventId}/auth/register"): "registerAccount",
    ("GET", "/api/v1/events/{eventId}/me"): "me",
    ("GET", "/api/v1/events/{eventId}/admin/users"): "adminUsers",
    ("GET", "/api/v1/events/{eventId}/admin/events"): "adminEvents",
    ("POST", "/api/v1/events/{eventId}/share/intents"): "createShareIntent",
    ("GET", "/api/v1/events/{eventId}/admin/audit"): "auditLog",
    ("GET", "/api/v1/events/{eventId}/admin/risk"): "riskList",
    ("POST", "/api/v1/events/{eventId}/admin/investments/{investmentId}/exclude"): "excludeInvestment",
    ("GET", "/api/v1/events/{eventId}/market"): "getMarket",
    ("GET", "/api/v1/events/{eventId}/feed"): "getFeed",
    ("GET", "/api/v1/events/{eventId}/rankings"): "getRankings",
    ("GET", "/api/v1/events/{eventId}/works"): "listWorks",
    ("POST", "/api/v1/events/{eventId}/works"): "createWork",
    ("GET", "/api/v1/events/{eventId}/works/random"): "randomWork",
    ("GET", "/api/v1/events/{eventId}/works/{workId}"): "getWork",
    ("PUT", "/api/v1/events/{eventId}/works/{workId}"): "editWork",
    ("GET", "/api/v1/events/{eventId}/works/{workId}/report"): "workReport",
    ("POST", "/api/v1/events/{eventId}/works/{workId}/investments"): "invest",
    ("GET", "/api/v1/events/{eventId}/wallet"): "wallet",
    ("GET", "/api/v1/events/{eventId}/wallet/ledger"): "walletLedger",
    ("GET", "/api/v1/events/{eventId}/me/works"): "myWorks",
    ("POST", "/api/v1/events/{eventId}/portfolio/reallocate"): "reallocate",
    ("POST", "/api/v1/events/{eventId}/works/{workId}/reviews"): "commentOnly",
    ("POST", "/api/v1/events/{eventId}/share/claims"): "claimShare",
    ("GET", "/api/v1/events/{eventId}/awards"): "getAwards",
    ("GET", "/api/v1/events/{eventId}/investor-report"): "investorReport",
    ("GET", "/api/v1/events/{eventId}/admin/reviews"): "reviews",
    ("POST", "/api/v1/events/{eventId}/admin/works/{workId}/review"): "approveWork",
    ("POST", "/api/v1/events/{eventId}/admin/reviews/{reviewId}"): "reviewRisk",
    ("GET", "/api/v1/events/{eventId}/admin/event"): "eventConfig",
    ("PATCH", "/api/v1/events/{eventId}/admin/event"): "configure",
    ("GET", "/api/v1/events/{eventId}/admin/works"): "adminWorks",
    ("POST", "/api/v1/events/{eventId}/admin/works/{workId}/status"): "setWorkStatus",
    ("POST", "/api/v1/events/{eventId}/admin/users/{accountId}/status"): "setUserStatus",
    ("GET", "/api/v1/events/{eventId}/admin/settlement"): "settlement",
    ("GET", "/api/v1/events/{eventId}/admin/settlement/export"): "exportSettlement",
    ("GET", "/api/v1/events/{eventId}/admin/window"): "adminWindow",
    ("PATCH", "/api/v1/events/{eventId}/admin/window"): "setEventWindow",
    ("GET", "/api/v1/events/{eventId}/admin/audit/export"): "exportAudit",
    ("GET", "/api/v1/events/{eventId}/admin/params"): "adminParams",
    ("PATCH", "/api/v1/events/{eventId}/admin/params"): "setEventParams",
    ("GET", "/api/v1/events/{eventId}/admin/comments/export"): "exportComments",
    ("GET", "/api/v1/events/{eventId}/admin/broadcast"): "adminBroadcast",
    ("GET", "/api/v1/events/{eventId}/admin/awards"): "adminAwards",
    ("POST", "/api/v1/events/{eventId}/admin/awards"): "createAwardGrant",
    ("PATCH", "/api/v1/events/{eventId}/admin/awards/{grantId}"): "updateAwardGrant",
    ("GET", "/api/v1/events/{eventId}/admin/snapshots"): "listSnapshots",
    ("POST", "/api/v1/events/{eventId}/admin/snapshots"): "takeSnapshot",
    ("GET", "/api/v1/events/{eventId}/admin/works/{workId}/link-check"): "checkWorkLink",
    ("POST", "/api/v1/events/{eventId}/admin/session"): "adminLogin",
    ("POST", "/api/v1/events/{eventId}/uploads"): "uploadAsset",
}


def operation_id_for(route) -> str:
    methods = sorted(route.methods or [])
    method = methods[0] if methods else "GET"
    return OPERATION_IDS.get((method, route.path)) or f"{method.lower()}_{route.name}"


@asynccontextmanager
async def lifespan(_: FastAPI):
    """常驻任务：每日 12:00 榜单快照。

    `VIBE_SNAPSHOT_ENABLED=0` 可关（单测里关掉，避免测试环境起后台循环）。
    """
    task: asyncio.Task | None = None
    if snapshot_enabled():
        task = asyncio.create_task(snapshot_loop(), name="vibe-snapshot")
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


def create_app() -> FastAPI:
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=os.getenv("LOG_LEVEL", "INFO").upper(),
            format="%(asctime)s %(levelname)s %(name)s %(message)s",
        )
    logger.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())

    # 启动自检：生产没配密钥直接起不来；开着 dev token 就大声告警
    try:
        warning = tokens.assert_configured()
    except RuntimeError as exc:
        logger.error("启动自检失败：%s", exc)
        raise
    if warning:
        logger.warning("⚠️  %s", warning)

    # 启动时把「真正在用的底座」喊出来：出问题第一眼看日志就知道连的哪个库、限流是不是 Redis
    from app.security.ratelimit import limiter as _limiter
    from app.store import store as _store

    logger.info(
        "底座：存储=%s（%s）限流=%s env=%s phase=%s",
        type(_store._impl).__name__,  # noqa: SLF001
        os.getenv("DATABASE_URL", "").split("@")[-1] or "无 DATABASE_URL",
        getattr(_limiter, "backend", "?"),
        os.getenv("VIBE_ENV", "dev"),
        phase_at(now()),
    )

    # 生产不对外挂 Swagger 与 openapi.json：它会把后台路由、参数口径全摊开，
    # 而这份契约本来就是给本仓前端用的（contracts/openapi.json 是唯一来源）。
    # 需要在线调试时把 VIBE_DOCS=1 打开，或在非 prod 环境跑。
    is_prod = os.getenv("VIBE_ENV", "dev") == "prod"
    docs_on = os.getenv("VIBE_DOCS", "0" if is_prod else "1") == "1"
    app = FastAPI(
        title="2026 Vibe 年度小赏 · 活动后端",
        version=__version__,
        description=DESCRIPTION,
        openapi_url="/openapi.json" if docs_on else None,
        docs_url="/docs" if docs_on else None,
        redoc_url=None,
        generate_unique_id_function=operation_id_for,
        lifespan=lifespan,
    )

    origins = [
        item.strip()
        for item in os.getenv("CORS_ORIGINS", ",".join(DEFAULT_ORIGINS)).split(",")
        if item.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-Id"],
    )

    # —— 统一错误包 ——

    @app.exception_handler(ApiError)
    async def handle_api_error(_: Request, exc: ApiError) -> JSONResponse:
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
        error: dict[str, object] = {"code": exc.code, "message": exc.message}
        if exc.recovery:
            error["recovery"] = exc.recovery
        return JSONResponse(status_code=exc.status, content={"error": error}, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def handle_validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        # 不用 FastAPI 默认的 422 + 英文数组，前端只认 { error: { code, message } }
        logger.info("参数校验失败: %s", exc.errors()[:2])
        return JSONResponse(
            status_code=400,
            content={"error": {"code": "INVALID_ARGUMENT", "message": "请求参数格式不正确，请检查后重试"}},
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "NOT_FOUND" if exc.status_code == 404 else "HTTP_ERROR"
        message = "接口不存在" if exc.status_code == 404 else str(exc.detail)
        return JSONResponse(status_code=exc.status_code, content={"error": {"code": code, "message": message}})

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("未捕获异常 %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={"error": {"code": "INTERNAL_ERROR", "message": "服务开小差了，请稍后重试"}},
        )

    @app.middleware("http")
    async def harden(request: Request, call_next):
        """请求体上限 + 安全响应头。

        富文本/HTML 一律不在这台服务上渲染，所以 CSP 收紧到 default-src 'none'，
        静态媒体单独给 img/media 的 self 权限。
        """
        limit = UPLOAD_BODY_LIMIT if request.url.path.endswith("/uploads") else JSON_BODY_LIMIT
        raw_length = request.headers.get("content-length", "")
        if raw_length.isdigit() and int(raw_length) > limit:
            return JSONResponse(
                status_code=413,
                content={
                    "error": {
                        "code": "PAYLOAD_TOO_LARGE",
                        "message": f"请求体超过 {limit // (1024 * 1024)}MB 上限",
                    }
                },
            )
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-site")
        response.headers.setdefault(
            "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
        )
        if request.url.path.startswith("/media/"):
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'none'; img-src 'self'; media-src 'self'; sandbox",
            )
        return response

    # —— 写操作自动失效大盘/榜单缓存 ——

    @app.middleware("http")
    async def revalidate_cache(request: Request, call_next):
        """任何成功的非 GET 请求都让 60 秒缓存整批失效。

        比在每个路由里手写 `cache.bump()` 靠谱：新增写接口不用记得加，
        而且一个请求改了多张表也只需要失效一次。
        """
        response = await call_next(request)
        if request.method not in {"GET", "HEAD", "OPTIONS"} and response.status_code < 400:
            cache.bump()
        return response

    # —— 访问日志 ——
    @app.middleware("http")
    async def access_log(request: Request, call_next):
        started = time.perf_counter()
        request_id = new_request_id()
        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        cost = (time.perf_counter() - started) * 1000
        logger.info(
            "%s %s -> %s %.1fms rid=%s",
            request.method,
            request.url.path,
            response.status_code,
            cost,
            request_id,
        )
        return response

    # —— 健康检查（不在活动前缀下）——

    @app.get("/health", response_model=Envelope[Health], tags=["运维"], summary="健康检查")
    def health() -> Envelope[Health]:
        current = now()
        return Envelope(
            data=Health(
                ok=True,
                eventId=event_config.event_id,
                phase=phase_at(current),
                version=__version__,
            )
        )

    for router in all_routers:
        app.include_router(router)

    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/media", StaticFiles(directory=MEDIA_DIR), name="media")

    return app


app = create_app()


def main() -> None:
    import uvicorn

    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "info").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    uvicorn.run(
        "app.main:app",
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "4317")),
        reload=os.getenv("RELOAD", "") == "1",
    )


if __name__ == "__main__":
    main()
