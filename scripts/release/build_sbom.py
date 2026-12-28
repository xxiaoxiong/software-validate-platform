#!/usr/bin/env python3
"""C10：生成 CycloneDX 1.5 SBOM（Python lock + hashes、npm lock integrity、Go go.mod），默认可复现。

可复现性：组件按 bom-ref 排序、serialNumber 由内容 UUID5 派生、timestamp 取 SOURCE_DATE_EPOCH 或 HEAD commit 时间，
相同输入重复运行生成字节完全相同的 JSON。
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import subprocess
import uuid


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def norm_pypi_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_pip_lock_with_hashes(text: str) -> dict[str, dict]:
    logical = text.replace("\\\r\n", " ").replace("\\\n", " ")
    out: dict[str, dict] = {}
    for raw in logical.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z0-9_.-]+)==([^\s;\\]+)", line)
        if not m:
            continue
        name, ver = m.group(1), m.group(2)
        hashes = [{"alg": "SHA-256", "content": h} for h in re.findall(r"--hash=sha256:([0-9a-fA-F]{64})", line)]
        out[norm_pypi_name(name)] = {"name": name, "version": ver, "hashes": hashes}
    return out


def parse_requirements_plain(text: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        m = re.match(r"^([A-Za-z0-9_.-]+)==([^\s;\\]+)", line)
        if m:
            out[norm_pypi_name(m.group(1))] = {"name": m.group(1), "version": m.group(2), "hashes": []}
    return out


def parse_go_mod(text: str) -> dict:
    module = ""
    go_ver = ""
    requires: list[tuple[str, str, bool]] = []
    in_block = False
    for raw in text.splitlines():
        line = raw.split("//", 1)[0].strip()
        comment = raw[raw.index("//") + 2 :] if "//" in raw else ""
        if not line:
            continue
        if line.startswith("module "):
            module = line.split(None, 1)[1].strip()
        elif line.startswith("go "):
            go_ver = line.split(None, 1)[1].strip()
        elif line.startswith("require ("):
            in_block = True
        elif in_block and line == ")":
            in_block = False
        elif in_block:
            parts = line.split()
            if len(parts) >= 2:
                requires.append((parts[0], parts[1], "indirect" in comment.lower()))
        elif line.startswith("require "):
            parts = line[len("require ") :].strip().split()
            if len(parts) >= 2:
                requires.append((parts[0], parts[1], "indirect" in comment.lower()))
    return {"module": module, "go_version": go_ver, "requires": requires}


def integrity_to_hashes(integrity: str) -> list[dict]:
    if not integrity:
        return []
    alg_map = {"sha512": "SHA-512", "sha384": "SHA-384", "sha256": "SHA-256", "sha1": "SHA-1"}
    if "-" not in integrity:
        return []
    alg, b64 = integrity.split("-", 1)
    alg_norm = alg.lower()
    if alg_norm not in alg_map:
        return []
    try:
        content = base64.b64decode(b64).hex()
    except Exception:
        return []
    return [{"alg": alg_map[alg_norm], "content": content}]


def deterministic_timestamp(root: Path) -> str:
    import os

    sde = os.environ.get("SOURCE_DATE_EPOCH")
    if sde and sde.isdigit():
        return dt.datetime.fromtimestamp(int(sde), tz=dt.timezone.utc).isoformat().replace("+00:00", "Z")
    try:
        p = subprocess.run(["git", "log", "-1", "--format=%cI"], cwd=str(root), capture_output=True, text=True, timeout=15)
        if p.returncode == 0 and p.stdout.strip():
            t = dt.datetime.fromisoformat(p.stdout.strip()).astimezone(dt.timezone.utc)
            return t.isoformat().replace("+00:00", "Z")
    except Exception:
        pass
    return "1970-01-01T00:00:00Z"


def build_sbom(root: Path, include_dev: bool = False, deterministic: bool = True, app_version: str = "4.1.0") -> dict:
    root = Path(root).resolve()
    components: dict[str, dict] = {}

    lock_py = root / "backend/requirements-container.lock"
    req_py = root / "backend/requirements.txt"
    if lock_py.is_file():
        pip_map = parse_pip_lock_with_hashes(lock_py.read_text(encoding="utf-8"))
        py_source = "backend/requirements-container.lock"
    elif req_py.is_file():
        pip_map = parse_requirements_plain(req_py.read_text(encoding="utf-8"))
        py_source = "backend/requirements.txt"
    else:
        pip_map = {}
        py_source = "none"

    for key in sorted(pip_map):
        item = pip_map[key]
        purl = f"pkg:pypi/{norm_pypi_name(key)}@{item['version']}"
        comp = {
            "type": "library",
            "bom-ref": purl,
            "purl": purl,
            "name": key,
            "version": item["version"],
            "scope": "required",
            "properties": [{"name": "vvp:manifest-source", "value": py_source}],
        }
        if item["hashes"]:
            comp["hashes"] = item["hashes"]
        components[purl] = comp

    pkg_lock_file = root / "frontend/package-lock.json"
    if pkg_lock_file.is_file():
        lock_data = json.loads(pkg_lock_file.read_text(encoding="utf-8"))
        for path_key, info in sorted((lock_data.get("packages") or {}).items()):
            if not path_key or "node_modules/" not in path_key or not isinstance(info, dict):
                continue
            name = path_key.split("node_modules/")[-1]
            ver = info.get("version")
            if not name or not ver:
                continue
            is_dev = bool(info.get("dev"))
            if is_dev and not include_dev:
                continue
            purl_name = name.replace("@", "%40", 1) if name.startswith("@") else name
            purl = f"pkg:npm/{purl_name}@{ver}"
            comp = {
                "type": "library",
                "bom-ref": purl,
                "purl": purl,
                "name": name,
                "version": ver,
                "scope": "optional" if is_dev else "required",
                "properties": [{"name": "vvp:npm-dev", "value": "true" if is_dev else "false"}],
            }
            hashes = integrity_to_hashes(info.get("integrity", ""))
            if hashes:
                comp["hashes"] = hashes
            components[purl] = comp

    for go_mod_rel in ("agents/collector/go.mod", "agents/host-agent/go.mod"):
        gm = root / go_mod_rel
        if not gm.is_file():
            continue
        parsed = parse_go_mod(gm.read_text(encoding="utf-8"))
        mod = parsed["module"] or Path(go_mod_rel).parent.as_posix()
        go_ver = parsed["go_version"] or "unknown"
        mod_ref = f"pkg:golang/{mod}@{app_version}"
        comp = {
            "type": "library",
            "bom-ref": mod_ref,
            "purl": mod_ref,
            "name": mod,
            "version": app_version,
            "scope": "required",
            "properties": [
                {"name": "vvp:go-module-source", "value": go_mod_rel},
                {"name": "go:version-directive", "value": go_ver},
                {"name": "note", "value": "Go 静态链接模块本体（该模块无外部 require 依赖时为纯标准库构建）"},
            ],
        }
        components[mod_ref] = comp

        std_ref = f"pkg:golang/stdlib@go{go_ver}"
        if go_ver != "unknown":
            components.setdefault(
                std_ref,
                {
                    "type": "library",
                    "bom-ref": std_ref,
                    "purl": std_ref,
                    "name": "go-stdlib",
                    "version": f"go{go_ver}",
                    "scope": "required",
                    "properties": [{"name": "vvp:go-version-directive-from", "value": go_mod_rel}],
                },
            )

        for dep_mod, dep_ver, indirect in parsed["requires"]:
            purl = f"pkg:golang/{dep_mod}@{dep_ver}"
            components[purl] = {
                "type": "library",
                "bom-ref": purl,
                "purl": purl,
                "name": dep_mod,
                "version": dep_ver,
                "scope": "optional" if indirect else "required",
                "properties": [{"name": "vvp:go-mod", "value": go_mod_rel}],
            }

    sorted_comps = [components[k] for k in sorted(components.keys())]
    ts = deterministic_timestamp(root) if deterministic else dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    canonical_material = json.dumps({"components": sorted_comps, "app_version": app_version, "timestamp": ts}, sort_keys=True, ensure_ascii=False)
    serial = "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL, sha256_text(canonical_material)))

    commit = "unknown"
    try:
        p = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(root), capture_output=True, text=True, timeout=10)
        if p.returncode == 0:
            commit = p.stdout.strip()
    except Exception:
        pass

    return {
        "$schema": "http://cyclonedx.org/schema/bom-1.5.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": serial,
        "version": 1,
        "metadata": {
            "timestamp": ts,
            "tools": [{"vendor": "vvp", "name": "scripts/release/build_sbom.py", "version": "1.0.0"}],
            "component": {
                "type": "application",
                "bom-ref": f"pkg:generic/software-validate-platform@{app_version}",
                "name": "software-validate-platform",
                "version": app_version,
                "purl": f"pkg:generic/software-validate-platform@{app_version}",
                "properties": [
                    {"name": "vvp:git-commit", "value": commit},
                    {"name": "vvp:python-source", "value": py_source},
                ],
            },
            "properties": [
                {"name": "vvp:include-dev", "value": "true" if include_dev else "false"},
                {"name": "vvp:deterministic", "value": "true" if deterministic else "false"},
            ],
        },
        "components": sorted_comps,
    }


def main(argv: list[str] | None = None) -> int:
    root_default = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description="CycloneDX 1.5 SBOM 生成器（可复现）")
    ap.add_argument("--root", type=Path, default=root_default)
    ap.add_argument("--output", type=Path, default=root_default / "artifacts/release/sbom.cdx.json")
    ap.add_argument("--include-dev", action="store_true", help="包含 npm devDependencies（scope=optional）")
    ap.add_argument("--app-version", default="4.1.0")
    ap.add_argument("--no-deterministic", action="store_true")
    args = ap.parse_args(argv)

    sbom = build_sbom(args.root, include_dev=args.include_dev, deterministic=not args.no_deterministic, app_version=args.app_version)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(sbom, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    args.output.write_text(text, encoding="utf-8", newline="\n")
    print(f"[sbom] wrote {args.output}: components={len(sbom['components'])} specVersion={sbom['specVersion']} serial={sbom['serialNumber']} sha256={sha256_text(text)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
