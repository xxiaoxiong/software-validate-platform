"""统一脱敏与日志注入防护（redaction_version = "1"）。

约束：
- 纯标准库实现，不导入 app 其他模块，避免循环依赖；
- 写入前、输出前、导出前均可重复调用（幂等：已脱敏占位符不重复破坏文本）；
- 失败关闭：内部异常绝不原样返回输入；
- 保留 SHA-256 / git SHA 证据哈希、error_code、关联 ID、退出码与耗时。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
from typing import Any

REDACTION_VERSION = "1"
REDACTED = "<redacted>"

# 精确安全字段（不含秘密，即使子串包含敏感词如 session_id 也不误杀）
_EXACT_SAFE_KEYS = frozenset({
    "id", "event_id", "request_id", "trace_id", "span_id", "operation_id", "client_request_id",
    "session_id", "preview_id", "endpoint_id", "sandbox_id", "task_id", "attempt_id", "job_id",
    "node_id", "run_id", "deployment_run_id", "check_run_id", "object_id", "user_id", "initiator_user_id",
    "actor_id", "project_id", "stage_id", "worker_id", "exit_code", "status_code", "http_status",
    "error_code", "code", "status", "state", "outcome", "severity", "sha256", "digest", "manifest_sha256",
    "content_sha256", "raw_sha256", "report_sha256", "log_sha256", "artifact_sha256", "bundle_manifest_sha256",
})

_SECRET_KEY_PARTS = (
    "password", "passwd", "secret", "token", "authorization", "cookie", "apikey", "api_key",
    "privatekey", "private_key", "sshkey", "credential", "clientsecret", "client_secret",
    "bearer", "jwt", "signingkey", "signing_key", "encryptionkey", "sessionkey",
)

_PEM_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{6,}")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}(?:\.[A-Za-z0-9_-]{4,})?")
_USERINFO_RE = re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.-]*)://([^/\s:@]+):([^/\s@]+)@")
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:access_token|refresh_token|id_token|token|ticket|api_key|apikey|password|passwd|secret|signature|sig)=)([^&#\s]+)"
)
_COOKIE_HEADER_RE = re.compile(r"(?im)^([ \t]*(?:Set-Cookie|Cookie)[ \t]*:[ \t]*).+$")
_KV_SECRET_RE = re.compile(
    r"(?i)(?:\b|['\"])(password|passwd|secret|token|access_token|refresh_token|api_key|apikey|client_secret|authorization)(?:\b|['\"])"
    r"(\s*[:=]\s*)(\"[^\"\r\n]{1,512}\"|'[^'\r\n]{1,512}'|[^\s,;}\]]{3,512})"
)
_ANSI_RE = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")

# 属性键白名单：英文字母/下划线开头，允许字母数字与 ._-
_ATTR_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")
REDACT_KEY = "<redacted>"
_KEY_MARKERS = (REDACT_KEY, "<redacted-jwt>", "<redacted-private-key>", "<redacted-cookie>")


def pseudonymize_ip(value: str, secret: str = "") -> str:
    key = (secret or "vvp-local-ip-alias").encode("utf-8")
    digest = hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()[:12]
    return f"ip-{digest}"


def redact_text(text: str, *, pseudonymize_ips: bool = False, ip_secret: str = "", max_length: int = 32768) -> str:
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    if len(text) > max_length:
        text = text[:max_length] + "…[truncated]"
    try:
        out = _ANSI_RE.sub("", text)
        out = out.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\\r")
        out = _CONTROL_RE.sub("", out)
        out = _PEM_RE.sub("<redacted-private-key>", out)
        out = _BEARER_RE.sub("Bearer " + REDACT_KEY, out)
        out = _JWT_RE.sub("<redacted-jwt>", out)
        out = _USERINFO_RE.sub(lambda m: f"{m.group(1)}://{REDACT_KEY}@", out)
        out = _QUERY_SECRET_RE.sub(lambda m: m.group(1) + REDACT_KEY, out)
        out = _COOKIE_HEADER_RE.sub(lambda m: m.group(1) + "<redacted-cookie>", out)
        out = _KV_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACT_KEY}", out)
        if pseudonymize_ips:
            out = _IP_RE.sub(lambda m: pseudonymize_ip(m.group(0), ip_secret) if _is_ipv4(m.group(0)) else m.group(0), out)
        return out
    except Exception:
        return "<redaction-failed>"


def _is_ipv4(value: str) -> bool:
    parts = value.split(".")
    return len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts)


def is_sensitive_key(key: str) -> bool:
    k = str(key or "").strip().lower()
    if not k:
        return False
    if k in _EXACT_SAFE_KEYS:
        return False
    compact = k.replace("-", "").replace("_", "").replace(".", "")
    for part in _SECRET_KEY_PARTS:
        if part in k or part.replace("_", "") in compact:
            return True
    return False


def sanitize_attributes(attrs: Any, *, max_keys: int = 64, max_bytes: int = 32768) -> dict[str, Any]:
    """诊断事件 attributes 字段白名单与体积约束。"""
    if not isinstance(attrs, dict):
        return {}
    out: dict[str, Any] = {}
    for key in list(attrs.keys())[: max_keys * 2]:
        skey = str(key)
        if not _ATTR_KEY_RE.match(skey):
            continue
        if is_sensitive_key(skey):
            out[skey] = REDACT_KEY
        else:
            out[skey] = _redact_inner(attrs[key], depth=0)
        if len(out) >= max_keys:
            break
    try:
        encoded = json.dumps(out, ensure_ascii=False, default=str)
        while len(encoded.encode("utf-8")) > max_bytes and out:
            last = next(reversed(out))
            out.pop(last, None)
            out["_truncated_attributes"] = True
            encoded = json.dumps(out, ensure_ascii=False, default=str)
    except Exception:
        return {"_redaction_failed": True}
    return out


def _redact_inner(value: Any, *, depth: int, pseudonymize_ips: bool = False, ip_secret: str = "") -> Any:
    if depth > 8:
        return "<max-depth>"
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        return redact_text(value, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret, max_length=8192)
    if isinstance(value, (list, tuple)):
        return [_redact_inner(v, depth=depth + 1, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret) for v in list(value)[:100]]
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for k, v in list(value.items())[:80]:
            sk = str(k)[:80]
            result[sk] = REDACT_KEY if is_sensitive_key(sk) else _redact_inner(
                v, depth=depth + 1, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret
            )
        return result
    return redact_text(str(value), max_length=2048)


def redact_value(value: Any, *, pseudonymize_ips: bool = False, ip_secret: str = "") -> Any:
    try:
        return _redact_inner(value, depth=0, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret)
    except Exception:
        return {"_redaction_failed": True}


def csv_safe_cell(value: Any) -> str:
    """防 CSV 公式注入；None 输出空串，布尔/数字保持可读字符串。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (int, float)):
        return str(value)
    else:
        text = str(value)
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    stripped = text.lstrip(" \t")
    if text.startswith(("=", "+", "-", "@", "\t")) or stripped.startswith(("=", "+", "-", "@")):
        return "'" + text
    return text
