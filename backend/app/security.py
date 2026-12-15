from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import jwt

from app.config import get_settings

if TYPE_CHECKING:
    from cryptography.fernet import Fernet

_PBKDF2_ROUNDS = 240_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ROUNDS)
    return "pbkdf2_sha256${}${}${}".format(
        _PBKDF2_ROUNDS, base64.b64encode(salt).decode(), base64.b64encode(digest).decode()
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, rounds, salt_b64, digest_b64 = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(rounds))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def create_access_token(*, user_id: int, username: str, role: str) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "username": username,
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=settings.access_token_ttl_seconds)).timestamp()),
        "jti": secrets.token_hex(8),
    }
    return jwt.encode(payload, settings.validated_secret(), algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict:
    settings = get_settings()
    return jwt.decode(token, settings.validated_secret(), algorithms=[settings.jwt_algorithm])


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# --- 执行节点凭据（需要可逆） -------------------------------------------------
# Agent 的 Bearer token 由节点侧生成、平台必须原样出示，因此不能只存哈希。
# 这里用平台密钥派生的 Fernet 密钥加密后存库，避免明文落库。
def _credential_fernet() -> "Fernet":
    from cryptography.fernet import Fernet

    key = hashlib.sha256(b"vvp-node-credential:v1:" + get_settings().validated_secret().encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def seal_secret(value: str) -> str:
    return _credential_fernet().encrypt(value.encode("utf-8")).decode("ascii")


def open_secret(sealed: str) -> str:

    return _credential_fernet().decrypt(sealed.encode("ascii")).decode("utf-8")



def sha256_file(path: str, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk_size)
            if not block:
                break
            h.update(block)
    return h.hexdigest()
