"""邀请好友：邀请码、一次性邀请链接、好友注册后的双向奖励。

口径（2026-12-21 定，运营群里 @outman lili 提的）：

- **邀请链接每个账号只生成一次**，生成后按钮置灰；链接本身长期有效，
  不再按「点了几次」发钞——那等于自己点按钮就能领，跟邀请没关系。
- 朋友点链接进来注册，邀请码自动带过来（`?ref=<code>`），
  注册成功后**邀请人和被邀请人各得 300 算力币**（1 算力币 = 1 票）。
- 一个新号只能被归属一次（`invited_by` 写了就不覆盖），自己邀自己不生效；
  邀请人每天最多领 `VIBE_INVITE_DAILY_LIMIT`（默认 20）次邀请奖励，
  超了照旧归因、只是不再加票——挡「脚本批量开小号给自己刷票」。
- 奖励只在投票期发：开盘前注册本来就能拿初始 3 张，邀请奖励再放开，
  等于给早到的人凭空叠加领先优势（与 `ensure_voting` 的理由一致）。
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass

from app.config import event_config

# 去掉 I / O / 0 / 1：这类码经常被人念出来、手输到手机上，混字符会白白丢一次邀请
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LEN = 8
DEFAULT_NOTES = 3
DEFAULT_DAILY_LIMIT = 20


@dataclass(frozen=True, slots=True)
class Outcome:
    """一次邀请归因的结果。"""

    attributed: bool
    inviteeNotes: int = 0
    inviterNotes: int = 0
    inviterCapped: bool = False


def invite_notes() -> int:
    raw = os.getenv("VIBE_INVITE_NOTES", "").strip()
    try:
        return max(0, int(raw)) if raw else DEFAULT_NOTES
    except ValueError:
        return DEFAULT_NOTES


def daily_limit() -> int:
    raw = os.getenv("VIBE_INVITE_DAILY_LIMIT", "").strip()
    try:
        return max(0, int(raw)) if raw else DEFAULT_DAILY_LIMIT
    except ValueError:
        return DEFAULT_DAILY_LIMIT


def new_code() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN))


def normalize(raw: str) -> str:
    """把用户粘进来的东西都还原成 8 位码。

    可能收到：整段链接（`?ref=ABC12345&act=...`）、`LG-` 前缀的旧码、
    大小写混写、带空格的码。认不出就返回空串，让调用方当作「没带邀请码」。
    """
    text = str(raw or "").strip()
    if "ref=" in text:
        text = text.split("ref=", 1)[1]
        for sep in ("&", "#", "?"):
            text = text.split(sep, 1)[0]
    text = text.strip().upper().replace(" ", "")
    if text.startswith("LG-"):
        text = text[3:]
    return "".join(ch for ch in text if ch in ALPHABET)


def web_base() -> str:
    """活动站对外地址：链接要能直接贴进微信，不能用相对路径。"""
    return os.getenv("VIBE_WEB_BASE", "").strip().rstrip("/")


def link_for(code: str) -> str:
    if not code:
        return ""
    base = web_base() or "/vibe"
    return f"{base}/?ref={code}&act={event_config.event_id}"
