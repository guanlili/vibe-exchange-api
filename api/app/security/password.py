"""账号密码哈希（只用标准库，不引入新依赖）。

- 算法：scrypt（N=16384, r=8, p=1），16 字节随机盐，32 字节摘要
- 存储格式：`scrypt$<n>$<r>$<p>$<salt_b64>$<hash_b64>`，算法参数跟着密文走，
  以后要调参不会让老密码失效
- 校验用 `hmac.compare_digest`，避免逐字节比较的时序泄露
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets

_ALGO = "scrypt"
_N, _R, _P = 16384, 8, 1
_SALT_BYTES = 16
_KEY_LEN = 32

MIN_LENGTH = 8
MAX_LENGTH = 128


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def hash_password(password: str) -> str:
    salt = os.urandom(_SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=_N, r=_R, p=_P, dklen=_KEY_LEN
    )
    return f"{_ALGO}${_N}${_R}${_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str | None) -> bool:
    """密文为空或格式不对一律判失败，不抛异常，调用方只管 0/1。"""
    if not stored:
        return False
    try:
        algo, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if algo != _ALGO:
            return False
        salt = _unb64(salt_b64)
        expected = _unb64(hash_b64)
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except Exception:
        return False
    return hmac.compare_digest(digest, expected)


def check_strength(password: str) -> str | None:
    """返回错误文案，合格返回 None。规则：8–128 位，至少一个字母和一个数字。"""
    if len(password) < MIN_LENGTH:
        return f"密码至少 {MIN_LENGTH} 位"
    if len(password) > MAX_LENGTH:
        return f"密码最多 {MAX_LENGTH} 位"
    if not any(ch.isalpha() for ch in password) or not any(ch.isdigit() for ch in password):
        return "密码要同时包含字母和数字"
    return None


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def check_email(email: str) -> str | None:
    email = normalize_email(email)
    if not email:
        return "请填写邮箱"
    if len(email) > 190 or email.count("@") != 1:
        return "邮箱格式不对"
    local, _, domain = email.partition("@")
    if not local or "." not in domain or domain.startswith(".") or domain.endswith("."):
        return "邮箱格式不对"
    return None


# —— 邮箱验证码（找回密码）——

CODE_DIGITS = 6


def new_code(digits: int = CODE_DIGITS) -> str:
    """`secrets` 取随机数，不用 random（后者可预测，能被反推出下一串码）。"""
    return f"{secrets.randbelow(10**digits):0{digits}d}"


def code_digest(uid: str, code: str) -> str:
    """验证码摘要。绑 uid 一起哈希：换了个账号，同一个码也算不对。"""
    return hashlib.sha256(f"{uid}:{code.strip()}".encode()).hexdigest()


def code_matches(code: str, uid: str, stored: str | None) -> bool:
    if not stored:
        return False
    return hmac.compare_digest(code_digest(uid, code), stored)
