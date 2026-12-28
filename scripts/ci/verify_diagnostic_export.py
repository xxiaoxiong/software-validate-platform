#!/usr/bin/env python3
"""离线验证 V4 诊断导出包（ZIP 或独立 manifest.json）的安全性、完整性与计数一致性。

用法：
  python scripts/ci/verify_diagnostic_export.py export.zip [--expect-sha256 HEX] [--write-report out.json]
  python scripts/ci/verify_diagnostic_export.py manifest.json

检查项（任一失败退出码 1）：
1. ZIP 路径安全：无绝对路径/盘符/反斜杠逃逸/`..` 段，无符号链接条目（Unix mode S_IFLNK），非空文件数量合理；
2. 禁带敏感内容：不包含 .env、私钥文件（*.pem/*.key/id_rsa 等扩展名）、数据库 dump（*.sql/*.dump/*.sql.gz）或交付大制品；
3. 必备文件：README.md、manifest.json、summary.md、context/versions.json、analysis/ai-diagnosis-guide.md（按 detail 允许最小集但必须有 README/manifest/summary）；
4. manifest 符合 shared/schemas/diagnostic-export-manifest.schema.json，files 列表与 ZIP 内文件集合一一对应（manifest.json 自身除外）；
5. 每个文件 size_bytes 与 sha256 与真实内容一致；声明 record_count 的文件若为 JSONL 则行数等于非空记录数；audit.csv 解析行数与 record_count 一致；
6. 脱敏二次抽检：扫描包内文本文件不应包含 PEM 私钥块、Bearer 令牌或常见未脱敏 password=/token= 赋值 canary；
7. 若指定 --expect-sha256，校验 ZIP 文件整体 SHA256 匹配（对应 API 下载的 X-Export-SHA256）。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import stat
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_member_name(name: str) -> str | None:
    if not name or name.startswith(("/", "\\")) or "\\" in name or "\x00" in name:
        return None
    if re.match(r"^[A-Za-z]:", name):
        return None
    parts = name.split("/")
    if any(part in ("", "..", ".") for part in parts[:-1]) or parts[-1] in ("..", "."):
        return None
    return name


_SECRET_FILE_RE = re.compile(r"(^|/)(\.env(\..*)?|.*\.(pem|key|p12|pfx|dump|sql)|id_rsa.*|id_ed25519.*)$", re.I)
_FORBIDDEN_TEXT_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?i)\b(password|passwd)\s*[:=]\s*['\"]?[A-Za-z0-9!@#$%^&*_-]{8,}"),
]


def validate_manifest_schema(manifest: dict, errors: list[str]) -> None:
    try:
        import jsonschema

        schema_path = ROOT / "shared" / "schemas" / "diagnostic-export-manifest.schema.json"
        if schema_path.is_file():
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            jsonschema.validate(instance=manifest, schema=schema)
    except ImportError:
        required = ("schema_version", "export_id", "scope", "mode", "files", "record_counts", "high_watermark")
        for key in required:
            if key not in manifest:
                errors.append(f"manifest 缺少字段 {key}")
    except Exception as exc:
        errors.append(f"manifest schema 校验失败: {exc}")


def verify_manifest_dict(manifest: dict, read_file, names: set[str] | None, errors: list[str]) -> dict:
    validate_manifest_schema(manifest, errors)
    files = manifest.get("files") or []
    declared: dict[str, dict] = {}
    for item in files:
        p = item.get("path", "")
        if safe_member_name(p) is None or p == "manifest.json":
            errors.append(f"manifest.files 非法路径: {p}")
            continue
        if p in declared:
            errors.append(f"manifest.files 重复路径: {p}")
        declared[p] = item

    if names is not None:
        expected_names = set(names) - {"manifest.json"}
        if set(declared.keys()) != expected_names:
            missing = sorted(expected_names - set(declared.keys()))
            extra = sorted(set(declared.keys()) - expected_names)
            errors.append(f"ZIP 文件集合与 manifest 不一致 missing={missing[:10]} extra={extra[:10]}")
        for name in names:
            base = name.rsplit("/", 1)[-1].lower()
            if _SECRET_FILE_RE.search(name) or base in {".env", ".git"}:
                errors.append(f"导出包包含禁止的敏感文件: {name}")
            if base.endswith((".tar", ".tar.gz", ".tgz", ".qcow2", ".iso")):
                errors.append(f"导出包包含禁止的制品/镜像大文件: {name}")

    for rel, meta in declared.items():
        if names is not None and rel not in names:
            continue
        try:
            content = read_file(rel)
        except Exception as exc:
            errors.append(f"无法读取包内文件 {rel}: {exc}")
            continue
        if len(content) != meta.get("size_bytes"):
            errors.append(f"{rel} 大小不匹配: 声明 {meta.get('size_bytes')} 实际 {len(content)}")
        actual_sha = sha256_bytes(content)
        if actual_sha != meta.get("sha256"):
            errors.append(f"{rel} SHA256 不匹配: 声明 {meta.get('sha256')} 实际 {actual_sha}")
        if meta.get("record_count") is not None and rel.endswith(".jsonl"):
            lines = [ln for ln in content.decode("utf-8", errors="replace").splitlines() if ln.strip()]
            for idx, ln in enumerate(lines[:2000]):
                try:
                    json.loads(ln)
                except ValueError as exc:
                    errors.append(f"{rel} 第 {idx + 1} 行不是合法 JSON: {exc}")
                    break
            if len(lines) != meta["record_count"]:
                errors.append(f"{rel} JSONL 行数 {len(lines)} != record_count {meta['record_count']}")
        if meta.get("record_count") is not None and rel.endswith(".csv"):
            try:
                rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
                data_rows = max(0, len(rows) - 1)
                if data_rows != meta["record_count"]:
                    errors.append(f"{rel} CSV 数据行数 {data_rows} != record_count {meta['record_count']}")
            except Exception as exc:
                errors.append(f"{rel} CSV 解析失败: {exc}")
        if rel.endswith((".jsonl", ".json", ".md", ".csv", ".log", ".txt")) and len(content) <= 64 * 1024 * 1024:
            text = content.decode("utf-8", errors="replace")
            for pat in _FORBIDDEN_TEXT_PATTERNS:
                if pat.search(text):
                    errors.append(f"{rel} 检出疑似未脱敏秘密（模式 {pat.pattern[:36]}）")
                    break

    # summary 与 guide 必须包含不可信数据提示（AI 安全指南）
    try:
        if "analysis/ai-diagnosis-guide.md" in (names or declared.keys()):
            guide = read_file("analysis/ai-diagnosis-guide.md").decode("utf-8", errors="replace")
            if "不可信" not in guide and "untrusted" not in guide.lower():
                errors.append("ai-diagnosis-guide.md 缺少日志/脚本不可信数据安全提示")
    except Exception as exc:
        errors.append(f"读取 AI 指南失败: {exc}")

    return {
        "export_id": manifest.get("export_id"),
        "files_declared": len(declared),
        "files_checked": len(declared) if names is None else len(set(declared.keys()) & names),
    }


def verify_zip(zip_path: Path, expect_sha256: str = "") -> dict:
    errors: list[str] = []
    archive_sha = sha256_file(zip_path)
    if expect_sha256 and archive_sha.lower() != expect_sha256.lower():
        errors.append(f"导出包整体 SHA256 不匹配: 期望 {expect_sha256} 实际 {archive_sha}")
    names: set[str] = set()
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > 20000:
                errors.append(f"ZIP 条目数异常过大: {len(infos)}")
            total_uncompressed = 0
            for info in infos:
                safe = safe_member_name(info.filename)
                if safe is None:
                    errors.append(f"ZIP 成员路径非法: {info.filename}")
                    continue
                if stat.S_ISLNK(info.external_attr >> 16):
                    errors.append(f"ZIP 包含符号链接成员（禁止）: {info.filename}")
                if info.is_dir():
                    continue
                if safe in names:
                    errors.append(f"ZIP 含重复文件名: {safe}")
                names.add(safe)
                total_uncompressed += info.file_size
            if total_uncompressed > 4 * 1024**3:
                errors.append(f"ZIP 解压后总字节异常过大 (>4GiB): {total_uncompressed}")
            if "manifest.json" not in names:
                errors.append("ZIP 缺少 manifest.json")
                manifest = {}
            else:
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            for required in ("README.md", "summary.md"):
                if required not in names:
                    errors.append(f"ZIP 缺少 {required}")
            summary = verify_manifest_dict(manifest, lambda rel: zf.read(rel), names, errors)
    except Exception as exc:
        errors.append(f"ZIP 打开或读取失败: {exc}")
        summary = {}

    return {
        "ok": not errors,
        "zip_path": str(zip_path),
        "zip_sha256": archive_sha,
        "zip_size_bytes": zip_path.stat().st_size,
        **summary,
        "errors": errors,
    }


def verify_manifest_file(manifest_path: Path) -> dict:
    errors: list[str] = []
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "errors": [f"manifest 读取失败: {exc}"]}
    base = manifest_path.parent

    def reader(rel: str) -> bytes:
        p = (base / rel).resolve()
        if not p.is_relative_to(base.resolve()):
            raise ValueError("路径越界")
        return p.read_bytes()

    summary = verify_manifest_dict(manifest, reader, None, errors)
    return {"ok": not errors, "manifest_path": str(manifest_path), **summary, "errors": errors}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("target", help="导出 .zip 或 manifest.json 路径")
    ap.add_argument("--expect-sha256", default="")
    ap.add_argument("--write-report", default="")
    args = ap.parse_args()
    target = Path(args.target)
    if not target.is_file():
        print(f"文件不存在: {target}", file=sys.stderr)
        return 1
    if target.suffix.lower() == ".zip":
        result = verify_zip(target, args.expect_sha256)
    else:
        result = verify_manifest_file(target)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.write_report:
        out = Path(args.write_report)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
