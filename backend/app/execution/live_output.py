"""Create bounded, redacted previews from raw deployment output."""
from __future__ import annotations

import re

_PRIVATE_KEY = re.compile(r"(?is)-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)")
_SECRET_FIELD = re.compile(
    r"""(?i)([\w-]*(?:password|passwd|token|secret|api[_-]?key)["']?\s*(?:[:=]|\s)\s*)("[^"]*"|'[^']*'|[^\s,;]+)"""
)
_MULTILINE_SECRET = re.compile(
    r"""(?i)(?:[\w-]*(?:password|passwd|token|secret|api[_-]?key)["']?\s*[:=]\s*(?:[|>][+-]?|"[^"]*|'[^']*)?|\bBearer)\s*$"""
)
_CONTROL_SEQUENCE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f]")


def redact_log(value: str) -> str:
    value = _PRIVATE_KEY.sub("[REDACTED]", value)
    value = re.sub(r"(?i)(\bBearer\s+)\S+", r"\1[REDACTED]", value)
    value = re.sub(r"(?i)(://[^:\s/]+:)[^@\s]+@", r"\1[REDACTED]@", value)
    return _SECRET_FIELD.sub(r"\1[REDACTED]", value)


class LiveDeploymentOutput:
    """Emit complete UTF-8 lines after redaction, keeping partial lines private."""

    limit = 8192

    def __init__(self) -> None:
        self.pending = {"stdout": b"", "stderr": b""}
        self.suppressed: set[str] = set()
        self.consumed = 0
        self.displayed = 0
        self.truncated = False

    def receive(self, stdout: bytes, stderr: bytes, *, final: bool = False) -> dict[str, str]:
        if self.truncated:
            return {}
        result = {}
        for stream, raw in (("stdout", stdout), ("stderr", stderr)):
            if stream in self.suppressed:
                continue
            self.consumed += len(raw)
            if self.consumed > 4 * self.limit:
                self.truncated = True
                break
            complete = (self.pending[stream] + raw).split(b"\n")
            self.pending[stream] = b"" if final else complete.pop()
            if final and complete[-1] == b"":
                complete.pop()
            sanitized = []
            for line in complete:
                text = _CONTROL_SEQUENCE.sub("", line.decode("utf-8", "replace"))
                upper = text.upper()
                opens_key = "-----BEGIN " in upper and "PRIVATE KEY-----" in upper
                if opens_key or _MULTILINE_SECRET.search(text):
                    self.pending[stream] = b""
                    self.suppressed.add(stream)
                    sanitized.append("[已隐藏潜在的多行凭据]\n")
                    break
                safe = redact_log(text) + "\n"
                self.displayed += len(safe.encode("utf-8"))
                if self.displayed > self.limit:
                    self.truncated = True
                    break
                sanitized.append(safe)
            if sanitized:
                result[stream] = "".join(sanitized)
            if self.truncated:
                break
        if self.truncated:
            result["notice"] = "实时预览达到上限，可在步骤结束后查看归档日志。"
        return result
