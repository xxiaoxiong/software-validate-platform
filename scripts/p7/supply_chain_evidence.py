"""P7-08 供应链与构建产物取证：依赖许可证、requirements 锁定、构建产物哈希清单。

用法（backend 目录下）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p7\\supply_chain_evidence.py [证据目录]
"""
from __future__ import annotations

import hashlib
import importlib.metadata as md
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p7-08-supply-chain")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
REQUIREMENTS = BACKEND / "requirements.txt"
DEV_REQUIREMENTS = BACKEND / "requirements-dev.txt"

RUNTIME_DEPS = [
    "alembic",
    "bcrypt",
    "cryptography",
    "fastapi",
    "httpx",
    "jinja2",
    "jsonschema",
    "paramiko",
    "psycopg",
    "psycopg-binary",
    "pydantic",
    "pydantic-settings",
    "PyJWT",
    "PyYAML",
    "SQLAlchemy",
    "uvicorn",
    "websockets",
    "python-multipart",
]
DEV_DEPS = ["pytest", "pytest-asyncio", "pytest-timeout"]

COPYLEFT_DENY = ("AGPL", "GPL-3", "GPL-2", "GPLV3", "GPLV2", "GNU GENERAL PUBLIC")
COPYLEFT_REVIEW = ("LGPL", "MPL", "EPL", "CDDL")

CHECKS: dict[str, bool] = {}
FINDINGS: list[str] = []


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data: Any) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    (EVID / name).write_text(text, encoding="utf-8")


def check(name: str, ok: bool, note: str = "") -> bool:
    CHECKS[name] = bool(ok)
    log(f"{'PASS' if ok else 'FAIL'} {name} {note}")
    return bool(ok)


def hash_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(8 * 1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def python_licenses() -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for dist in md.distributions():
        name = (dist.metadata.get("Name") or "").strip()
        if not name:
            continue
        license_field = (dist.metadata.get("License") or "").strip()
        license_expr = (dist.metadata.get("License-Expression") or "").strip()
        classifiers = [
            item for item in (dist.metadata.get_all("Classifier") or []) if item.startswith("License ::")
        ]
        combined = " ".join([license_field, license_expr, *classifiers]).upper()
        if any(token in combined for token in COPYLEFT_REVIEW):
            level = "REVIEW"
        elif any(token in combined for token in COPYLEFT_DENY):
            level = "DENY"
        elif any(token in combined for token in ("MIT", "APACHE", "BSD", "PSF", "ISC", "PYTHON SOFTWARE FOUNDATION")):
            level = "OK"
        else:
            level = "UNKNOWN"
        seen[name.lower()] = {
            "name": name,
            "version": dist.version,
            "license": license_expr or license_field or "; ".join(classifiers) or "UNKNOWN",
            "level": level,
        }
    return sorted(seen.values(), key=lambda item: item["name"].lower())


def frontend_licenses() -> list[dict[str, Any]]:
    package_json = json.loads((ROOT / "frontend/package.json").read_text(encoding="utf-8"))
    names = sorted(set(list(package_json.get("dependencies", {})) + list(package_json.get("devDependencies", {}))))
    rows: list[dict[str, Any]] = []
    for name in names:
        meta_path = ROOT / "frontend/node_modules" / name / "package.json"
        if not meta_path.exists():
            rows.append({"name": name, "version": "not-installed", "license": "UNKNOWN", "level": "UNKNOWN"})
            continue
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        license_field = meta.get("license") or ""
        if isinstance(license_field, dict):
            license_field = license_field.get("type") or ""
        upper = str(license_field).upper()
        if any(token in upper for token in COPYLEFT_REVIEW):
            level = "REVIEW"
        elif any(token in upper for token in COPYLEFT_DENY):
            level = "DENY"
        elif any(token in upper for token in ("MIT", "ISC", "APACHE", "BSD", "0BSD")):
            level = "OK"
        else:
            level = "UNKNOWN"
        rows.append({"name": name, "version": str(meta.get("version") or ""), "license": license_field or "UNKNOWN", "level": level})
    return rows


def inventory() -> list[dict[str, Any]]:
    files: list[Path] = []
    files += sorted((ROOT / "artifacts/bin").glob("*"))
    files += sorted((ROOT / "artifacts/images").glob("*.img"))
    files += sorted((ROOT / "frontend/dist").rglob("*"))
    rows: list[dict[str, Any]] = []
    for path in files:
        if not path.is_file():
            continue
        rows.append(
            {
                "path": str(path.relative_to(ROOT)).replace("\\", "/"),
                "size_bytes": path.stat().st_size,
                "sha256": hash_file(path),
            }
        )
    return rows


def write_requirements() -> list[str]:
    lines = [
        "# P7-08：由实测 venv 直接依赖固定版本生成（完整传递依赖见证据 dependency-freeze.txt）",
        "# 安装：python -m pip install -r requirements.txt",
    ]
    for name in RUNTIME_DEPS:
        try:
            version = md.version(name)
        except md.PackageNotFoundError:
            continue
        lines.append(f"{name}=={version}")
    REQUIREMENTS.write_text("\n".join(lines) + "\n", encoding="utf-8")
    dev_lines = ["# 开发/测试依赖", "-r requirements.txt"]
    for name in DEV_DEPS:
        try:
            version = md.version(name)
        except md.PackageNotFoundError:
            continue
        dev_lines.append(f"{name}=={version}")
    DEV_REQUIREMENTS.write_text("\n".join(dev_lines) + "\n", encoding="utf-8")
    return lines


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    log(f"P7-08 开始，证据目录={EVID}")

    lines = write_requirements()
    check("requirements_txt_written", REQUIREMENTS.exists() and len(lines) > 5, f"{len(lines) - 2} pinned")
    check("requirements_dev_txt_written", DEV_REQUIREMENTS.exists())
    save("requirements.txt", REQUIREMENTS.read_text(encoding="utf-8"))
    freeze = sorted(f"{dist.metadata['Name']}=={dist.version}" for dist in md.distributions() if dist.metadata.get("Name"))
    save("dependency-freeze.txt", "\n".join(freeze) + "\n")

    py_rows = python_licenses()
    save("licenses-python.json", py_rows)
    denies = [row for row in py_rows if row["level"] == "DENY"]
    reviews = [row for row in py_rows if row["level"] == "REVIEW"]
    unknowns = [row for row in py_rows if row["level"] == "UNKNOWN"]
    check("python_no_strong_copyleft", not denies, str([row["name"] for row in denies]))
    check("python_licenses_identified", len(unknowns) <= max(2, int(len(py_rows) * 0.1)), f"unknown={len(unknowns)}/{len(py_rows)}")
    runtime_names = {name.lower().replace("_", "-") for name in RUNTIME_DEPS}
    runtime_rows = [row for row in py_rows if row["name"].lower().replace("_", "-") in runtime_names]
    check("runtime_dependency_licenses_ok", bool(runtime_rows) and all(row["level"] != "DENY" for row in runtime_rows), f"{len(runtime_rows)} runtime deps")

    fe_rows = frontend_licenses()
    save("licenses-frontend.json", fe_rows)
    fe_denies = [row for row in fe_rows if row["level"] == "DENY"]
    fe_unknown = [row for row in fe_rows if row["level"] == "UNKNOWN"]
    check("frontend_no_strong_copyleft", not fe_denies, str([row["name"] for row in fe_denies]))
    check("frontend_licenses_identified", not fe_unknown, str([row["name"] for row in fe_unknown]))

    files = inventory()
    save("artifacts-inventory.json", files)
    names = {Path(row["path"]).name for row in files}
    check(
        "binaries_present",
        {"vvp-collector-linux-amd64", "vvp-collector-linux-arm64", "vvp-host-agent-linux-amd64"} <= names,
        str(sorted(names))[:300],
    )
    check(
        "offline_bundles_present",
        {"docker-27.5.1.tgz", "docker-compose-linux-x86_64", "nginx-1.27-alpine.tar"} <= names,
        "",
    )
    check("frontend_dist_present", "index.html" in names and any("assets/" in row["path"] for row in files), "")

    size_total = sum(int(row["size_bytes"]) for row in files)
    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P7-08",
        "status": "PASS" if passed == total else "FAIL",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "license_summary": {
            "python_total": len(py_rows),
            "python_deny": len(denies),
            "python_review": len(reviews),
            "python_unknown": len(unknowns),
            "frontend_total": len(fe_rows),
        },
        "inventory": {"files": len(files), "bytes": size_total},
        "findings": FINDINGS,
        "artifacts": sorted(p.name for p in EVID.iterdir() if p.is_file()),
    }
    if reviews:
        FINDINGS.append("弱 copyleft（LGPL/MPL 等）依赖需在交付文档中保留许可证与动态链接说明：" + "、".join(row["name"] for row in reviews))
    FINDINGS.append("未引入 SCA 工具（如 Syft/Trivy）；本报告基于发行包元数据与真实文件哈希，二进制 SBOM 需在 CI 中补充。")
    save("result.json", result)
    log(f"P7-08 完成：{passed}/{total} 通过，状态 {result['status']}；产物 {len(files)} 个 / {size_total} 字节")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
