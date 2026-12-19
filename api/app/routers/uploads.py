"""封面 / 演示视频上传。

前端 client.ts 里已经在调 POST /uploads（body: { data: base64, type: "image"|"video" }，
期望 { data: { url } }），但原契约和旧骨架都没有这个接口——没有它挂牌表单第 4 步走不下去。

当前实现落本地磁盘并挂 /media 静态目录，够联调用；
上线前替换 _persist：改传 COS / OSS，并把 MEDIA_BASE_URL 指到 CDN 域名。
"""

from __future__ import annotations

import base64
import binascii
import os
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends

from app.deps import API_PREFIX, ERROR_RESPONSES, AccountDep, require_event
from app.errors import ApiError, invalid
from app.schemas import Envelope, UploadRequest, UploadResult
from app.security.context import CtxDep
from app.security.ratelimit import limiter

router = APIRouter(
    prefix=API_PREFIX,
    tags=["上传"],
    dependencies=[Depends(require_event)],
    responses=ERROR_RESPONSES,
)

MEDIA_DIR = Path(os.getenv("MEDIA_DIR") or (Path(__file__).resolve().parents[2] / "var" / "media"))
MEDIA_BASE_URL = os.getenv("MEDIA_BASE_URL", "").rstrip("/")

MAX_IMAGE_BYTES = 3 * 1024 * 1024
MAX_VIDEO_BYTES = 25 * 1024 * 1024

_IMAGE_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"GIF8", ".gif"),
)
_VIDEO_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\x1a\x45\xdf\xa3", ".webm"),
)


def _sniff(blob: bytes, kind: str) -> str:
    if kind == "image":
        for signature, suffix in _IMAGE_SIGNATURES:
            if blob.startswith(signature):
                return suffix
        if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
            return ".webp"
        raise invalid("只支持 PNG / JPG / WebP / GIF 图片", "UPLOAD_TYPE_NOT_ALLOWED")
    for signature, suffix in _VIDEO_SIGNATURES:
        if blob.startswith(signature):
            return suffix
    if blob[4:8] == b"ftyp":
        return ".mp4"
    raise invalid("只支持 MP4 / WebM 视频", "UPLOAD_TYPE_NOT_ALLOWED")


@router.post("/uploads", response_model=Envelope[UploadResult], summary="上传封面或演示视频（base64）")
def upload_asset(
    payload: UploadRequest, account: AccountDep, ctx: CtxDep
) -> Envelope[UploadResult]:
    # 必须登录：早先只按 IP 限流，匿名就能往 /media 落 25MB 视频。
    # 这台机器同时兼着活动站点，等于对外开了一个免费图床（还带我们的域名）。
    limiter.hit("upload", account_id=account.accountId, ip_hash=ctx.ipHash)
    kind = payload.type if payload.type in {"image", "video"} else "image"
    raw = payload.data.strip()
    if raw.startswith("data:"):
        _, _, raw = raw.partition(",")
    if not raw:
        raise invalid("上传内容为空", "UPLOAD_INVALID")

    limit = MAX_IMAGE_BYTES if kind == "image" else MAX_VIDEO_BYTES
    # 先按 base64 长度估体积，避免把超大请求整个解码进内存
    if len(raw) * 3 // 4 > limit + 1024:
        raise ApiError(
            "UPLOAD_TOO_LARGE",
            f"{'图片' if kind == 'image' else '视频'}超出大小上限"
            f"（{'3MB' if kind == 'image' else '25MB'}）",
            413,
        )

    try:
        blob = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise invalid("上传内容不是合法的 base64", "UPLOAD_INVALID") from None
    if len(blob) > limit:
        raise ApiError("UPLOAD_TOO_LARGE", "文件超出大小上限", 413)

    suffix = _sniff(blob, kind)
    name = f"{uuid.uuid4().hex}{suffix}"
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    (MEDIA_DIR / name).write_bytes(blob)

    url = f"{MEDIA_BASE_URL}/{name}" if MEDIA_BASE_URL else f"/media/{name}"
    return Envelope(data=UploadResult(url=url))
