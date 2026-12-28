#!/usr/bin/env python3
"""V4.1 代码资产治理扫描与只读门禁（CG01/CG02/CG03/CG10/CG11/CG12，ADR-0005）。

纪律：
- 标准库实现核心扫描；Ruff / Vulture / Knip 仅作为可选外部候选源，缺失时如实记录 tool_available=False。
- 工具永不删除、移动或修改任何被扫描的源码文件；仅在显式非 --check 模式下把清单/报告写入 --out-dir。
- 分类枚举严格限定：LIVE / DUPLICATE / LEGACY_ACTIVE / DEAD_CONFIRMED / ARCHIVE / GENERATED/RUNTIME / UNKNOWN。
  未经人工六类复核的工具候选一律标 UNKNOWN 并放入 candidate_type，绝不直接标 DEAD_CONFIRMED。
"""
from __future__ import annotations

import argparse
import ast
import collections
import csv
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.parse

SCANNER_VERSION = "1.0.0"
CATEGORIES = {
    "LIVE",
    "DUPLICATE",
    "LEGACY_ACTIVE",
    "DEAD_CONFIRMED",
    "ARCHIVE",
    "GENERATED/RUNTIME",
    "UNKNOWN",
}
TOP_RUNTIME_DIRS = {"artifacts", "var", "log"}
ANY_DEPTH_IGNORED_DIRS = {
    ".git",
    "node_modules",
    "dist",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".venv",
    "venv",
    "htmlcov",
}
TEXT_SUFFIXES = {
    ".py",
    ".js",
    ".ts",
    ".vue",
    ".json",
    ".md",
    ".sh",
    ".ps1",
    ".yml",
    ".yaml",
    ".toml",
    ".html",
    ".css",
    ".go",
    ".conf",
    ".service",
    ".txt",
    ".cfg",
    ".ini",
}
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "options", "head", "websocket"}
PROTECTED_IMPLICIT_PY_DEPS = {
    "psycopg-binary": "PostgreSQL C 驱动二进制，由 psycopg 运行时加载",
    "python-multipart": "FastAPI Form/UploadFile 运行时动态导入",
    "uvicorn": "ASGI 服务器进程入口（uvicorn app.main:app / worker 启动器）",
}
PY_PKG_TO_IMPORTS = {
    "pyyaml": {"yaml"},
    "pyjwt": {"jwt"},
    "pydantic-settings": {"pydantic_settings"},
    "sqlalchemy": {"sqlalchemy"},
    "psycopg": {"psycopg"},
    "websockets": {"websockets"},
    "bcrypt": {"bcrypt"},
    "cryptography": {"cryptography"},
    "paramiko": {"paramiko"},
    "jsonschema": {"jsonschema"},
    "alembic": {"alembic"},
    "fastapi": {"fastapi"},
    "httpx": {"httpx"},
    "jinja2": {"jinja2"},
    "pydantic": {"pydantic"},
    "zstandard": {"zstandard"},
}
STRICT_LINK_PREFIXES = ("README.md", "AGENTS.md", "specs/", ".github/")
RUNTIME_ENV_NAMES = {"session", "user", "request", "db", "current_user", "response", "background_tasks"}
LINE_RE = re.compile(r"^(.*?):(\d+): (.*?) \((\d+)% confidence\)$")
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\n]+?)\)|<a\s+[^>]*href=[\"']([^\"']+)[\"']", re.IGNORECASE)
IMPORT_SPEC_RE = re.compile(r"(?:import\s+(?:[^'\"();]+?\s+from\s+)?|export\s+[^'\"]*?\s+from\s+|import\s*\(\s*)['\"]([^'\"]+)['\"]")
WORD_CACHE: dict[str, re.Pattern] = {}


def word_re(symbol: str) -> re.Pattern:
    if symbol not in WORD_CACHE:
        WORD_CACHE[symbol] = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(symbol) + r"(?![A-Za-z0-9_])")
    return WORD_CACHE[symbol]


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_ignored_rel(rel: str) -> bool:
    parts = rel.replace("\\", "/").split("/")
    if parts and parts[0] in TOP_RUNTIME_DIRS:
        return True
    if any(p in ANY_DEPTH_IGNORED_DIRS for p in parts[:-1]):
        return True
    name = parts[-1] if parts else ""
    if name in {".env"} or (name.startswith(".env.") and name != ".env.example"):
        return True
    return False


def run_cmd(args: list[str], cwd: Path, timeout: int = 30, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )


def git_lines(root: Path, args: list[str]) -> list[str] | None:
    try:
        proc = run_cmd(["git", *args], root, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return [x for x in proc.stdout.split("\x00") if x] if "-z" in args else proc.stdout.splitlines()


def list_repo_files(root: Path) -> list[str]:
    out = git_lines(root, ["ls-files", "--cached", "--others", "--exclude-standard", "-z"])
    files: list[str] = []
    if out is not None and (root / ".git").exists():
        for rel in out:
            rel_n = rel.replace("\\", "/")
            if not is_ignored_rel(rel_n) and (root / rel_n).is_file():
                files.append(rel_n)
        return sorted(set(files))
    result: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        dirnames[:] = [
            d
            for d in dirnames
            if d not in ANY_DEPTH_IGNORED_DIRS
            and not (str(rel_dir) in (".", "") and d in TOP_RUNTIME_DIRS)
        ]
        for name in filenames:
            rel = (rel_dir / name).as_posix()
            if rel.startswith("./"):
                rel = rel[2:]
            if not is_ignored_rel(rel) and (root / rel).is_file():
                result.append(rel)
    return sorted(set(result))


def load_text_corpus(root: Path, files: list[str], extra_exclude_prefixes: tuple[str, ...] = ()) -> dict[str, str]:
    corpus: dict[str, str] = {}
    excluded_prefixes = ("specs/governance/", "scripts/archive/README.md") + extra_exclude_prefixes
    for rel in files:
        if any(rel.startswith(p) or rel == p for p in excluded_prefixes):
            continue
        path = root / rel
        p_suffix = path.suffix.lower()
        if p_suffix not in TEXT_SUFFIXES and path.name != ".env.example":
            continue
        try:
            if path.stat().st_size > 5 * 1024 * 1024:
                continue
            corpus[rel] = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    return corpus


def count_outside_line(corpus: dict[str, str], rel: str, def_line_no: int, symbol: str) -> tuple[int, list[str]]:
    rx = word_re(symbol)
    total = 0
    files_with_ref: list[str] = []
    for fpath, text in corpus.items():
        if fpath == rel:
            cnt = 0
            for idx, line in enumerate(text.splitlines(), start=1):
                c = len(rx.findall(line))
                if idx == def_line_no and c > 0:
                    c -= 1  # 扣除定义/形参自身的标识符出现
                cnt += c
            if cnt:
                files_with_ref.append(fpath)
            total += cnt
        else:
            cnt = len(rx.findall(text))
            if cnt:
                files_with_ref.append(fpath)
            total += cnt
    return total, sorted(files_with_ref)


class ComplexityVisitor(ast.NodeVisitor):
    """圈复杂度近似：1 + If/For/While/BoolOp 分支/ExceptHandler/IfExp/comprehension if。"""

    def __init__(self) -> None:
        self.score = 1

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        self.score += max(0, len(node.values) - 1)
        self.generic_visit(node)

    def visit_If(self, node: ast.If) -> None:
        self.score += 1
        self.generic_visit(node)

    def visit_IfExp(self, node: ast.IfExp) -> None:
        self.score += 1
        self.generic_visit(node)

    def visit_For(self, node: ast.For) -> None:
        self.score += 1
        self.generic_visit(node)

    def visit_AsyncFor(self, node: ast.For) -> None:
        self.score += 1
        self.generic_visit(node)

    def visit_While(self, node: ast.While) -> None:
        self.score += 1
        self.generic_visit(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        self.score += 1
        self.generic_visit(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        self.score += len(node.ifs)
        self.generic_visit(node)


def function_complexity(fn: ast.AST) -> int:
    v = ComplexityVisitor()
    for stmt in fn.body:  # type: ignore[attr-defined]
        v.visit(stmt)
    return v.score


def tarjan_sccs(graph: dict[str, set[str]]) -> list[list[str]]:
    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    result: list[list[str]] = []
    sys.setrecursionlimit(max(20000, sys.getrecursionlimit()))

    def strongconnect(v: str) -> None:
        nonlocal index
        indices[v] = index
        lowlink[v] = index
        index += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(graph.get(v, ())):
            if w not in graph:
                continue
            if w not in indices:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])
        if lowlink[v] == indices[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1 or v in graph.get(v, set()):
                result.append(sorted(comp))

    for node in sorted(graph):
        if node not in indices:
            strongconnect(node)
    return sorted(result)


def cycle_fingerprint(cycle: list[str]) -> str:
    return "cycle:" + sha256_bytes("\n".join(sorted(cycle)).encode("utf-8"))[:20]


def scan_migrations(root: Path) -> dict:
    mdir = root / "backend/migrations/versions"
    if not mdir.is_dir():
        return {
            "present": False,
            "valid": True,
            "heads": [],
            "revisions": {},
            "errors": [],
            "files_count": 0,
        }
    revs: dict[str, list[str]] = {}
    files: dict[str, str] = {}
    errors: list[str] = []
    py_files = sorted(mdir.glob("*.py"))
    for p in py_files:
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"))
        except (SyntaxError, OSError) as exc:
            errors.append(f"{p.name}: 迁移文件 AST 解析失败: {exc}")
            continue
        vals: dict[str, object] = {}
        for node in tree.body:
            targets: list[ast.expr] = []
            value: ast.expr | None = None
            if isinstance(node, ast.Assign):
                targets = node.targets
                value = node.value
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
                value = node.value
            for t in targets:
                if isinstance(t, ast.Name) and t.id in ("revision", "down_revision") and value is not None:
                    try:
                        vals[t.id] = ast.literal_eval(value)
                    except Exception:
                        errors.append(f"{p.name}: 无法静态解析 {t.id}")
        rev = vals.get("revision")
        if not isinstance(rev, str) or not rev:
            errors.append(f"{p.name}: 缺少字符串 revision")
            continue
        if rev in revs:
            errors.append(f"重复 revision: {rev} ({files.get(rev)} 与 {p.name})")
        down = vals.get("down_revision")
        parents: list[str] = []
        if isinstance(down, str) and down:
            parents = [down]
        elif isinstance(down, (tuple, list)):
            parents = [str(x) for x in down if x]
        revs[rev] = parents
        files[rev] = p.name
    referenced_parents = {p for parents in revs.values() for p in parents}
    for parent in sorted(referenced_parents):
        if parent not in revs:
            errors.append(f"断链: down_revision {parent} 不存在对应迁移文件")
    heads = sorted(r for r in revs if r not in referenced_parents)
    if revs and len(heads) != 1:
        errors.append(f"迁移链不是单一 head（共 {len(heads)} 个）: {heads}")
    # 环检测（沿 down_revision 方向）
    graph = {r: {p for p in parents if p in revs} for r, parents in revs.items()}
    cycles = tarjan_sccs(graph)
    if cycles:
        errors.append(f"迁移链存在循环依赖: {cycles}")
    reachable: set[str] = set()
    if len(heads) == 1:
        stack = [heads[0]]
        while stack:
            cur = stack.pop()
            if cur in reachable:
                continue
            reachable.add(cur)
            stack.extend(graph.get(cur, ()))
        unreachable = sorted(set(revs) - reachable)
        if unreachable:
            errors.append(f"存在 head 不可达的分叉迁移: {unreachable}")
    return {
        "present": True,
        "valid": not errors,
        "heads": heads,
        "revisions": {r: {"down_revision": revs[r], "file": files[r]} for r in sorted(revs)},
        "files_count": len(py_files),
        "errors": errors,
    }


def decorator_label(dec: ast.expr) -> str:
    try:
        return ast.unparse(dec)
    except Exception:
        return type(dec).__name__


def scan_python_structure(root: Path) -> dict:
    app_dir = root / "backend/app"
    api_routes: list[dict] = []
    tables: list[str] = []
    pydantic_models: list[str] = []
    cli_scripts: list[str] = []
    argparse_commands: list[str] = []
    protected_lines: dict[str, dict[int, dict]] = {}
    module_defs: dict[str, set[str]] = {}
    module_imports: dict[str, set[str]] = {}
    module_importers: dict[str, set[str]] = collections.defaultdict(set)
    parse_errors: list[dict] = []
    py_metrics: list[dict] = []
    module_funcs: list[dict] = []
    graph: dict[str, set[str]] = {}
    all_modules: set[str] = set()
    file_mod: dict[str, str] = {}

    if not app_dir.is_dir():
        return {
            "api_routes": [],
            "sqlalchemy_tables": [],
            "pydantic_models": [],
            "cli_scripts": [],
            "argparse_commands": [],
            "import_graph": {},
            "modules": set(),
            "file_mod": {},
            "importers": {},
            "parse_errors": [],
            "py_metrics": [],
            "module_funcs": [],
            "protected_lines": {},
        }

    py_paths = sorted(app_dir.rglob("*.py"))
    for p in py_paths:
        rel = p.relative_to(root).as_posix()
        rel_inner = p.relative_to(app_dir).with_suffix("")
        parts = list(rel_inner.parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        mod = "app" + ("." + ".".join(parts) if parts else "")
        file_mod[rel] = mod
        all_modules.add(mod)
        if parts:
            all_modules.add(mod.rsplit(".", 1)[0])

    short_to_full = {m: m for m in all_modules}
    for m in sorted(all_modules):
        short = m[4:] if m.startswith("app.") else m
        short_to_full.setdefault(short, m)

    def resolve_internal(name: str) -> str | None:
        candidate = name
        while candidate:
            if candidate in all_modules and candidate != "app":
                return candidate
            if candidate in short_to_full:
                return short_to_full[candidate]
            if "." not in candidate:
                break
            candidate = candidate.rsplit(".", 1)[0]
        return None

    for p in py_paths:
        rel = p.relative_to(root).as_posix()
        text = p.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            parse_errors.append({"path": rel, "error": f"{type(exc).__name__}: {exc.msg} (line {exc.lineno})"})
            continue
        mod = file_mod[rel]
        graph.setdefault(mod, set())
        top_defs: set[str] = set()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                top_defs.add(node.name)
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        top_defs.add(t.id)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                top_defs.add(node.target.id)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    top_defs.add(alias.asname or alias.name.split(".")[0])
        module_defs[mod] = top_defs
        module_imports.setdefault(mod, set())

        if 'if __name__' in text and '"__main__"' in text or "__main__" in text and "__name__" in text:
            cli_scripts.append(rel)
        for m in re.finditer(r"add_parser\(\s*['\"]([^'\"]+)['\"]", text):
            argparse_commands.append(m.group(1))

        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id == "__tablename__" and isinstance(node.value, ast.Constant):
                        tables.append(str(node.value.value))
            if isinstance(node, ast.ClassDef):
                base_names = [decorator_label(b) for b in node.bases]
                if any("BaseModel" in b for b in base_names):
                    pydantic_models.append(node.name)

        # 导入边
        pkg_parts = mod.split(".")
        if not rel.endswith("/__init__.py"):
            pkg_parts = pkg_parts[:-1]
        deps: set[str] = set()
        for node in ast.walk(tree):
            targets_mods: list[str] = []
            if isinstance(node, ast.Import):
                targets_mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level and node.level > 0:
                    base_parts = pkg_parts[: max(0, len(pkg_parts) - (node.level - 1))]
                    base = ".".join(base_parts)
                    if node.module:
                        base = f"{base}.{node.module}" if base else node.module
                    targets_mods.append(base)
                    for a in node.names:
                        targets_mods.append(f"{base}.{a.name}" if base else a.name)
                elif node.module:
                    targets_mods.append(node.module)
                    for a in node.names:
                        targets_mods.append(f"{node.module}.{a.name}")
            for tname in targets_mods:
                if not tname:
                    continue
                resolved = resolve_internal(tname)
                if resolved and resolved != mod:
                    deps.add(resolved)
                    module_importers[resolved].add(mod)
                    if resolved.rsplit(".", 1)[0] in all_modules:
                        module_importers[resolved.rsplit(".", 1)[0]].add(mod)
        graph[mod] = deps
        module_imports[mod] = deps

        # 保护行上下文（FastAPI 路由 / 模型 / BaseModel）
        prot: dict[int, dict] = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                decs = [decorator_label(d) for d in node.decorator_list]
                is_route = any(
                    re.search(r"(?:^|\.)(?:get|post|put|patch|delete|options|head|websocket)\b", d) for d in decs
                ) or any("router" in d or d.startswith("app.") for d in decs)
                is_listen = any("listens_for" in d or "on_event" in d or "fixture" in d for d in decs)
                if is_route or is_listen or node.decorator_list:
                    info = {"decorated": True, "route": is_route, "name": node.name, "end": getattr(node, "end_lineno", node.lineno)}
                    for ln in range(node.lineno, int(info["end"]) + 1):
                        prot.setdefault(ln, {}).update(info)
                for dec in node.decorator_list:
                    dl = decorator_label(dec)
                    m_call = re.search(r"(?:^|\.)(get|post|put|patch|delete|options|head|websocket)\s*\(", dl)
                    if isinstance(dec, ast.Call) and dec.args and isinstance(dec.args[0], ast.Constant):
                        path_arg = dec.args[0].value
                    else:
                        path_arg = None
                    func_attr = dec.func.attr if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) else None
                    if m_call or func_attr in HTTP_METHODS:
                        method = (func_attr or (m_call.group(1) if m_call else "GET")).upper()
                        api_routes.append(
                            {
                                "method": method,
                                "path": path_arg,
                                "handler": node.name,
                                "file": rel,
                                "decorator": dl,
                            }
                        )

        # 模块级函数与复杂度
        max_fn_lines = 0
        max_cc = 1
        cc_sum = 0
        cc_count = 0
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                f_lines = (getattr(node, "end_lineno", node.lineno) or node.lineno) - node.lineno + 1
                cc = function_complexity(node)
                max_fn_lines = max(max_fn_lines, f_lines)
                max_cc = max(max_cc, cc)
                cc_sum += cc
                cc_count += 1
                protected_by_dec = bool(node.decorator_list)
                in_dunder = node.name.startswith("__") and node.name.endswith("__")
                is_special = node.name in {"upgrade", "downgrade", "main"} or node.name.startswith("pytest_")
                module_funcs.append(
                    {
                        "name": node.name,
                        "file": rel,
                        "line": node.lineno,
                        "lines": f_lines,
                        "cyclomatic": cc,
                        "decorated": protected_by_dec,
                        "dunder": in_dunder,
                        "protected_name": is_special,
                        "init_file": rel.endswith("/__init__.py"),
                    }
                )
        py_metrics.append(
            {
                "path": rel,
                "lines": len(lines),
                "max_function_lines": max_fn_lines,
                "max_cyclomatic": max_cc,
                "avg_cyclomatic": round(cc_sum / cc_count, 2) if cc_count else 0.0,
            }
        )
        protected_lines[rel] = prot

    # 额外解析 argparse 子命令在 app/cli.py 等文件中的调用
    return {
        "api_routes": sorted(api_routes, key=lambda x: (str(x["path"]), x["method"], x["handler"])),
        "sqlalchemy_tables": sorted(set(tables)),
        "pydantic_models": sorted(set(pydantic_models)),
        "cli_scripts": sorted(set(cli_scripts)),
        "argparse_commands": sorted(set(argparse_commands)),
        "import_graph": graph,
        "modules": all_modules,
        "file_mod": file_mod,
        "importers": {k: sorted(v) for k, v in sorted(module_importers.items())},
        "parse_errors": parse_errors,
        "py_metrics": sorted(py_metrics, key=lambda x: -x["lines"]),
        "module_funcs": module_funcs,
        "protected_lines": protected_lines,
    }


def resolve_import_spec(src_file: Path, spec: str, frontend_root: Path) -> Path | None:
    if spec.startswith("@/"):
        base = frontend_root / "src" / spec[2:]
    elif spec.startswith("."):
        base = (src_file.parent / spec).resolve()
    else:
        return None
    candidates = [base]
    for ext in (".vue", ".js", ".ts", ".mjs", ".css", ".json"):
        candidates.append(Path(str(base) + ext))
    for ext in (".vue", ".js", ".ts"):
        candidates.append(base / f"index{ext}")
    for c in candidates:
        if c.is_file():
            return c
    return None


def scan_frontend_structure(root: Path) -> dict:
    fsrc = root / "frontend/src"
    router_file = fsrc / "app/router.js"
    if not router_file.is_file():
        alt = fsrc / "router.js"
        if alt.is_file():
            router_file = alt
    routes: list[dict] = []
    router_imports: list[dict] = []
    dynamic_imports: list[dict] = []
    importers_of: dict[str, list[str]] = collections.defaultdict(list)
    src_files: list[str] = []
    src_texts: dict[str, str] = {}
    parse_errors: list[str] = []

    if not fsrc.is_dir():
        return {
            "routes": [],
            "router_dynamic_imports": [],
            "dynamic_imports": [],
            "importers_of": {},
            "src_files": [],
            "vue_metrics": [],
            "entry_files": [],
        }

    entry_candidates = [fsrc / "main.js", fsrc / "main.ts", fsrc / "app/router.js", fsrc / "router.js"]
    entries = [p.relative_to(root).as_posix() for p in entry_candidates if p.is_file()]
    if (root / "frontend/src/App.vue").is_file():
        entries.append("frontend/src/App.vue")

    for p in sorted(fsrc.rglob("*")):
        if not p.is_file() or "node_modules" in p.parts:
            continue
        rel = p.relative_to(root).as_posix()
        if p.suffix.lower() in {".vue", ".js", ".ts", ".css", ".json"}:
            src_files.append(rel)
        if p.suffix.lower() not in {".vue", ".js", ".ts"}:
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        src_texts[rel] = text
        for m in IMPORT_SPEC_RE.finditer(text):
            spec = m.group(1)
            resolved = resolve_import_spec(p, spec, root / "frontend")
            is_dyn = text[max(0, m.start() - 10) : m.start() + 20].find("import(") >= 0 or m.group(0).startswith("import(")
            target_rel = resolved.relative_to(root).as_posix() if resolved else None
            if target_rel:
                importers_of[target_rel].append(rel)
            if is_dyn:
                item = {
                    "from_file": rel,
                    "specifier": spec,
                    "target": target_rel,
                    "exists": bool(target_rel and (root / target_rel).is_file()),
                }
                dynamic_imports.append(item)
                if p == router_file:
                    item["router"] = True
                    router_imports.append(item)

    if router_file.is_file():
        rtext = router_file.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"\{[^{}]*path\s*:\s*['\"]([^'\"]+)['\"][^{}]*\}", rtext):
            block = m.group(0)
            nm = re.search(r"name\s*:\s*['\"]([^'\"]+)['\"]", block)
            imp = re.search(r"import\(\s*['\"]([^'\"]+)['\"]\s*\)", block)
            routes.append(
                {
                    "path": m.group(1),
                    "name": nm.group(1) if nm else "",
                    "component_import": imp.group(1) if imp else "",
                }
            )
        # router 中跨多行或 views 映射的路由 component
        for m in re.finditer(r"import\(\s*['\"]([^'\"]+)['\"]\s*\)", rtext):
            spec = m.group(1)
            resolved = resolve_import_spec(router_file, spec, root / "frontend")
            rec = {
                "from_file": router_file.relative_to(root).as_posix(),
                "specifier": spec,
                "target": resolved.relative_to(root).as_posix() if resolved else None,
                "exists": bool(resolved),
                "router": True,
            }
            if not any(r["specifier"] == spec for r in router_imports):
                router_imports.append(rec)

    vue_metrics = []
    for rel in src_files:
        if rel.endswith(".vue"):
            t = (root / rel).read_text(encoding="utf-8", errors="replace")
            vue_metrics.append({"path": rel, "lines": len(t.splitlines())})
    vue_metrics.sort(key=lambda x: -x["lines"])

    return {
        "routes": routes,
        "router_dynamic_imports": sorted(router_imports, key=lambda x: x["specifier"]),
        "dynamic_imports": dynamic_imports,
        "importers_of": {k: sorted(set(v)) for k, v in sorted(importers_of.items())},
        "src_files": sorted(src_files),
        "vue_metrics": vue_metrics,
        "entry_files": sorted(set(entries)),
        "parse_errors": parse_errors,
    }


def scan_handlers(root: Path) -> dict:
    hfile = root / "backend/app/jobs/handlers.py"
    if not hfile.is_file():
        return {"task_types": [], "handlers_ok": {}, "unresolved_handlers": [], "handlers_symbols": [], "present": False}
    text = hfile.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return {
            "task_types": [],
            "handlers_ok": {},
            "unresolved_handlers": [f"handlers.py AST 解析失败: {exc}"],
            "handlers_symbols": [],
            "present": True,
        }
    defined: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    defined.add(t.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                defined.add(a.asname or a.name.split(".")[0])
    task_types: list[str] = []
    ok: dict[str, str] = {}
    unresolved: list[str] = []
    handler_syms: list[str] = []
    for node in ast.walk(tree):
        targets = []
        value = None
        if isinstance(node, ast.Assign):
            targets = node.targets
            value = node.value
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
            value = node.value
        if any(isinstance(t, ast.Name) and t.id == "HANDLERS" for t in targets):
            if isinstance(value, ast.Dict):
                for k, v in zip(value.keys, value.values):
                    key = ast.literal_eval(k) if isinstance(k, ast.Constant) else ast.unparse(k)
                    task_types.append(str(key))
                    if isinstance(v, ast.Name):
                        sym = v.id
                    elif isinstance(v, ast.Attribute):
                        sym = v.attr
                    else:
                        sym = ast.unparse(v)
                    handler_syms.append(sym)
                    if sym in defined:
                        ok[str(key)] = sym
                    else:
                        unresolved.append(f"{key} -> {sym}")
    return {
        "task_types": sorted(task_types),
        "handlers_ok": ok,
        "unresolved_handlers": sorted(unresolved),
        "handlers_symbols": sorted(set(handler_syms)),
        "present": True,
    }


def find_python_module_tool(root: Path, module: str, extra_script: Path | None = None) -> list[str] | None:
    candidates: list[list[str]] = [[sys.executable, "-m", module]]
    if extra_script and extra_script.is_file():
        candidates.append([sys.executable, str(extra_script)])
    for venv_py in (
        root / "var/v4-venv/Scripts/python.exe",
        root / "var/v4-venv/bin/python",
        root / "artifacts/work/venv/Scripts/python.exe",
        root / "artifacts/work/venv/bin/python",
    ):
        if venv_py.is_file():
            candidates.append([str(venv_py), "-m", module])
    for cmd in candidates:
        try:
            p = run_cmd(cmd + ["--version"], root, timeout=15)
            if p.returncode == 0 and (p.stdout.strip() or p.stderr.strip()):
                return cmd
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


def run_ruff_candidates(root: Path) -> dict:
    cmd: list[str] | None = None
    for prefix in ([sys.executable, "-m", "ruff"], [str(root / "var/v4-venv/Scripts/python.exe"), "-m", "ruff"], ["ruff"]):
        try:
            p = run_cmd(prefix + ["--version"], root, timeout=15)
            if p.returncode == 0:
                cmd = prefix
                break
        except (OSError, subprocess.TimeoutExpired):
            continue
    if cmd is None:
        return {"tool_available": False, "reason": "ruff executable not found", "exit_code": None, "items": [], "raw_count": 0}
    try:
        p = run_cmd(
            cmd + ["check", "--config", "backend/pyproject.toml", "--select", "F401,F841", "--output-format", "json", "backend/app"],
            root,
            timeout=90,
        )
        items = json.loads(p.stdout) if p.stdout.strip() else []
        if not isinstance(items, list):
            raise ValueError("unexpected ruff json")
        return {
            "tool_available": True,
            "command": cmd + ["check", "--select", "F401,F841", "backend/app"],
            "exit_code": p.returncode,
            "items": [
                {
                    "file": str(x.get("filename", "")).replace("\\", "/"),
                    "line": x.get("location", {}).get("row", 0),
                    "code": x.get("code", ""),
                    "message": x.get("message", ""),
                }
                for x in items
            ],
            "raw_count": len(items),
        }
    except Exception as exc:
        return {"tool_available": False, "reason": f"{type(exc).__name__}: {exc}", "exit_code": None, "items": [], "raw_count": 0}


def run_vulture_candidates(
    root: Path,
    corpus: dict[str, str],
    py_struct: dict,
    handlers_info: dict,
) -> dict:
    cmd = find_python_module_tool(root, "vulture")
    if cmd is None or not (root / "backend/app").is_dir():
        return {"tool_available": False, "reason": "vulture not installed", "exit_code": None, "items": [], "raw_count": 0}
    try:
        p = run_cmd(cmd + ["backend/app", "--min-confidence", "80"], root, timeout=120)
    except Exception as exc:
        return {"tool_available": False, "reason": f"{type(exc).__name__}: {exc}", "exit_code": None, "items": [], "raw_count": 0}

    # Vulture 2.16 发现候选时退出码为 1/3（位掩码），无 stderr 且 stdout 符合格式即有效
    items = []
    stderr_txt = (p.stderr or "").strip()
    lines_out = [ln for ln in (p.stdout or "").splitlines() if ln.strip()]
    matched = 0
    for ln in lines_out:
        m = LINE_RE.match(ln.strip())
        if not m:
            continue
        matched += 1
        rel = m.group(1).replace("\\", "/")
        if not Path(rel).is_absolute():
            # vulture 相对 cwd（root）输出
            pass
        line_no = int(m.group(2))
        message = m.group(3)
        conf = int(m.group(4))
        sm = re.search(r"'([^']+)'", message)
        symbol = sm.group(1) if sm else message
        abs_cand = (root / rel)
        try:
            rel_norm = abs_cand.resolve().relative_to(root.resolve()).as_posix()
        except Exception:
            rel_norm = rel.lstrip("./")
        if (root / rel_norm).is_file():
            rel_norm = (Path(rel_norm)).as_posix()
        else:
            # 兼容相对 backend/ 目录形式
            alt = f"backend/app/{rel_norm.split('app/', 1)[-1]}" if "app/" in rel_norm else rel_norm
            if (root / alt).is_file():
                rel_norm = alt

        prot_ctx = py_struct["protected_lines"].get(rel_norm, {})
        ctx: dict = {}
        for ln in sorted(k for k in prot_ctx if k <= line_no):
            ctx = prot_ctx[ln]
        if line_no in prot_ctx:
            ctx = prot_ctx[line_no]
        is_model_or_mig = rel_norm.endswith("models.py") or "/migrations/" in f"/{rel_norm}"
        is_dunder = symbol.startswith("__") and symbol.endswith("__")
        is_init = rel_norm.endswith("/__init__.py")
        protected_reasons = []
        if is_model_or_mig:
            protected_reasons.append("SQLAlchemy 模型/Alembic 迁移文件受保护")
        if is_dunder:
            protected_reasons.append("魔术方法/dunder 名称受保护")
        if is_init:
            protected_reasons.append("__init__.py 导出门面")
        if ctx:
            if ctx.get("route"):
                protected_reasons.append("FastAPI 路由处理函数内部符号")
            elif ctx.get("decorated") and message.startswith("unused function"):
                protected_reasons.append("装饰器注册函数")
        if message.startswith("unused variable") and symbol in RUNTIME_ENV_NAMES:
            protected_reasons.append("FastAPI 依赖注入参数名")
        if symbol in handlers_info.get("handlers_symbols", []):
            protected_reasons.append("HANDLERS 注册引用")

        occ, ref_files = count_outside_line(corpus, rel_norm, line_no, symbol)
        str_ref = bool(re.search(r"['\"]" + re.escape(symbol) + r"['\"]", "\n".join(corpus.values()))) if occ == 0 else False
        protected = bool(protected_reasons)
        if protected:
            category = "UNKNOWN"
            candidate_type = "protected_dynamic_entry_candidate"
            review_label = "PROTECTED_DYNAMIC (需保留复核)"
        elif occ > 0:
            category = "LIVE"
            candidate_type = "vulture_false_positive_referenced"
            review_label = "LIVE (文本交叉复核发现引用，Vulture 误报)"
        elif str_ref:
            category = "UNKNOWN"
            candidate_type = "string_reference_only_candidate"
            review_label = "UNKNOWN (存在字符串形式动态引用)"
        else:
            category = "UNKNOWN"
            candidate_type = "dead_candidate_vulture_zero_ref"
            review_label = "DEAD_CONFIRMED 静态候选（未人工六类复核，禁止自动删除）"
        items.append(
            {
                "path": rel_norm,
                "line": line_no,
                "symbol": symbol,
                "message": message,
                "confidence": conf,
                "category": category,
                "candidate_type": candidate_type,
                "review_label": review_label,
                "protected": protected,
                "protected_reasons": protected_reasons,
                "reference_count_outside_def": occ,
                "reference_files_sample": ref_files[:5],
                "requires_review": category != "LIVE",
                "fingerprint": f"vulture:{rel_norm}::{symbol}",
                "gate_candidate": conf >= 90 and occ == 0 and not protected,
            }
        )
    tool_ok = (p.returncode in (0, 1, 2, 3) and not stderr_txt) or (matched > 0 and matched == len(lines_out))
    return {
        "tool_available": tool_ok,
        "command": cmd + ["backend/app", "--min-confidence", "80"],
        "exit_code": p.returncode,
        "raw_count": len(items),
        "stderr": stderr_txt[:500],
        "items": sorted(items, key=lambda x: (-x["confidence"], x["path"], x["symbol"])),
        "protected_count": sum(1 for x in items if x["protected"]),
        "live_false_positive_count": sum(1 for x in items if x["category"] == "LIVE"),
        "unknown_review_count": sum(1 for x in items if x["category"] == "UNKNOWN"),
    }


def run_knip_candidates(root: Path, f_struct: dict) -> dict:
    knip_js = root / "frontend/node_modules/knip/bin/knip.js"
    node_exe = shutil.which("node")
    if not knip_js.is_file() or not node_exe or not (root / "frontend/package.json").is_file():
        return {
            "tool_available": False,
            "reason": "node or frontend/node_modules/knip/bin/knip.js missing",
            "files_raw": [],
            "exports": [],
            "dependencies": [],
            "devDependencies": [],
            "reviewed_files": [],
            "reviewed_exports": [],
            "reviewed_dependencies": [],
        }
    cfg = root / "frontend/knip.json"
    cmd = [node_exe, str(knip_js), "--reporter", "json", "--no-progress"]
    if cfg.is_file():
        cmd += ["--config", "knip.json"]  # cwd 为 frontend，Knip 对相对配置名解析稳定（绝对路径在 Windows 上有解析缺陷）
    try:
        p = run_cmd(cmd, root / "frontend", timeout=180)
        raw_out = p.stdout or ""
        start_idx = raw_out.find("{")
        if p.returncode not in (0, 1) or start_idx < 0:
            raise ValueError(f"knip exit={p.returncode} stderr={(p.stderr or '')[:200]}")
        data = json.loads(raw_out[start_idx:])
    except Exception as exc:
        return {
            "tool_available": False,
            "reason": f"{type(exc).__name__}: {exc}",
            "files_raw": [],
            "exports": [],
            "dependencies": [],
            "devDependencies": [],
            "reviewed_files": [],
            "reviewed_exports": [],
            "reviewed_dependencies": [],
        }
    raw_files = [str(x).replace("\\", "/") for x in data.get("files", [])]
    issues = data.get("issues", []) if isinstance(data.get("issues"), list) else []
    exports: list[dict] = []
    deps: list[dict] = []
    dev_deps: list[dict] = []
    for iss in issues:
        if not isinstance(iss, dict):
            continue
        frel = iss.get("file", "")
        for e in iss.get("exports", []) or []:
            name = e.get("name", "") if isinstance(e, dict) else str(e)
            line = e.get("line", 0) if isinstance(e, dict) else 0
            exports.append({"file": frel, "name": name, "line": line})
        for d in iss.get("dependencies", []) or []:
            deps.append({"name": d.get("name") if isinstance(d, dict) else str(d), "file": frel})
        for d in iss.get("devDependencies", []) or []:
            dev_deps.append({"name": d.get("name") if isinstance(d, dict) else str(d), "file": frel})

    importers_of = f_struct.get("importers_of", {})
    entry_set = set(f_struct.get("entry_files", []))
    src_texts: dict[str, str] = {}
    for rel in f_struct.get("src_files", []):
        pth = root / rel
        if pth.is_file():
            src_texts[rel] = pth.read_text(encoding="utf-8", errors="replace")

    reviewed_files = []
    for rel_short in raw_files:
        full_rel = f"frontend/{rel_short}" if not rel_short.startswith("frontend/") else rel_short
        imps = [i for i in importers_of.get(full_rel, []) if i != full_rel]
        stem = Path(full_rel).stem
        name = Path(full_rel).name
        text_refs: list[str] = []
        if stem and len(stem) >= 3:
            rx = word_re(stem)
            for other, txt in src_texts.items():
                if other != full_rel and (name in txt or rx.search(txt)):
                    text_refs.append(other)
        if full_rel in entry_set or imps:
            cat = "LIVE"
            ctype = "knip_unused_file_cross_checked_live"
            ev = f"真实 import 引用方: {', '.join(imps[:5]) or '入口文件'}"
            refs = imps or [full_rel]
        elif text_refs:
            cat = "UNKNOWN"
            ctype = "knip_unused_file_string_ref_only"
            ev = f"未找到显式 import 解析边，但其他 src 文件出现名称引用: {', '.join(text_refs[:5])}"
            refs = text_refs
        else:
            cat = "UNKNOWN"
            ctype = "unused_file_tool_candidate"
            ev = "Knip 报未使用且 src import 图无引用方；需人工六类复核（禁止自动删除）"
            refs = []
        reviewed_files.append(
            {
                "path": full_rel,
                "category": cat,
                "candidate_type": ctype,
                "evidence_summary": ev,
                "entry_or_reference": "; ".join(refs[:6]),
                "requires_review": cat != "LIVE",
            }
        )

    reviewed_exports = []
    for e in exports:
        fshort = e["file"].replace("\\", "/")
        full_rel = f"frontend/{fshort}" if not fshort.startswith("frontend/") and (root / "frontend" / fshort).is_file() else fshort
        rx = word_re(e["name"])
        users = [o for o, txt in src_texts.items() if o != full_rel and rx.search(txt)]
        cat = "LIVE" if users else "UNKNOWN"
        reviewed_exports.append(
            {
                "path": full_rel,
                "symbol": e["name"],
                "line": e["line"],
                "category": cat,
                "candidate_type": "knip_export_cross_checked_live" if users else "unused_export_tool_candidate",
                "entry_or_reference": "; ".join(users[:5]),
                "evidence_summary": f"src 中其他文件引用该符号: {', '.join(users[:3])}" if users else "Knip 报未使用导出，需人工六类复核",
            }
        )

    # dev 配置/脚本引用来源
    config_blobs = {}
    for extra in ("vite.config.js", "tsconfig.json", "eslint.config.js", "eslint.config.mjs", "package.json"):
        ep = root / "frontend" / extra
        if ep.is_file():
            config_blobs[extra] = ep.read_text(encoding="utf-8", errors="replace")
    root_configs = []
    for pattern in ("eslint.config.*", "vitest.config.*", ".eslintrc*", "playwright.config.*"):
        root_configs.extend(root.glob(pattern))
    for ep in root_configs:
        if ep.is_file():
            config_blobs[ep.name] = ep.read_text(encoding="utf-8", errors="replace")

    def review_dep(d: dict, is_dev: bool) -> dict:
        name = d["name"]
        users = [o for o, txt in src_texts.items() if name in txt]
        cfg_users = [k for k, txt in config_blobs.items() if k != "package.json" and name in txt]
        if is_dev and re.search(r"(?:eslint|vitest|tsc|vue-tsc|knip|vite)", name):
            # 工具二进制依赖在 package.json scripts 中调用
            scripts = json.loads(config_blobs.get("package.json", "{}")).get("scripts", {})
            for sk, sv in scripts.items():
                if name.replace("@", "").split("/")[-1] in sv:
                    cfg_users.append(f"package.json#scripts.{sk}")
        used = bool(users or cfg_users)
        return {
            "name": name,
            "is_dev": is_dev,
            "category": "LIVE" if used else "UNKNOWN",
            "candidate_type": "dependency_referenced_false_positive" if used else "unused_dependency_tool_candidate",
            "evidence": f"源码引用: {', '.join(users[:3])}; 配置/脚本引用: {', '.join(cfg_users[:3])}" if used else "Knip 报未使用依赖，待人工复核",
        }

    return {
        "tool_available": True,
        "command": cmd,
        "exit_code": p.returncode,
        "files_raw": raw_files,
        "raw_files_count": len(raw_files),
        "exports": exports,
        "dependencies": deps,
        "devDependencies": dev_deps,
        "reviewed_files": reviewed_files,
        "reviewed_exports": reviewed_exports,
        "reviewed_dependencies": [review_dep(d, False) for d in deps] + [review_dep(d, True) for d in dev_deps],
        "note": "Knip 5.41.1 默认 .vue 编译器仅抽取 <script lang=\"ts\">；无 lang=ts 的 SFC 导入边由 src 显式 import 解析交叉复核。",
    }


def find_duplicates(root: Path, files: list[str]) -> list[dict]:
    by_hash: dict[str, list[str]] = collections.defaultdict(list)
    sizes: dict[str, int] = {}
    for rel in files:
        name = Path(rel).name
        if name in {"package-lock.json", "__init__.py", "SHA256SUMS"} or rel.endswith(".lock"):
            continue
        p = root / rel
        try:
            size = p.stat().st_size
            if size == 0 or size > 20 * 1024 * 1024:
                continue
            data = p.read_bytes()
        except OSError:
            continue
        if not data.strip():
            continue
        h = sha256_bytes(data)
        by_hash[h].append(rel)
        sizes[h] = size
    dups = []
    for h, paths in sorted(by_hash.items()):
        if len(paths) > 1:
            dups.append({"sha256": h, "size_bytes": sizes[h], "paths": sorted(paths)})
    return dups


def parse_requirements_pins(text: str) -> list[tuple[str, str]]:
    pins: list[tuple[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        m = re.match(r"^([A-Za-z0-9_.-]+)\s*==\s*([^\s;\\]+)", line)
        if m:
            pins.append((m.group(1), m.group(2)))
    return pins


def parse_lock_with_hashes(text: str) -> dict[str, dict]:
    logical = text.replace("\\\r\n", " ").replace("\\\n", " ")
    out: dict[str, dict] = {}
    for raw in logical.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z0-9_.-]+)==([^\s;\\]+)", line)
        if not m:
            continue
        hashes = re.findall(r"--hash=sha256:([0-9a-fA-F]{64})", line)
        out[m.group(1).lower()] = {"version": m.group(2), "hashes": hashes}
    return out


def scan_dependencies(root: Path, knip_info: dict) -> dict:
    req_file = root / "backend/requirements.txt"
    lock_file = root / "backend/requirements-container.lock"
    req_pins = parse_requirements_pins(req_file.read_text(encoding="utf-8")) if req_file.is_file() else []
    lock_map = parse_lock_with_hashes(lock_file.read_text(encoding="utf-8")) if lock_file.is_file() else {}

    imported_roots: set[str] = set()
    for base_rel in ("backend/app", "backend/tests"):
        bdir = root / base_rel
        if not bdir.is_dir():
            continue
        for p in bdir.rglob("*.py"):
            try:
                tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"))
            except (SyntaxError, OSError):
                continue
            for n in ast.walk(tree):
                if isinstance(n, ast.Import):
                    for a in n.names:
                        imported_roots.add(a.name.split(".")[0])
                elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0:
                    imported_roots.add(n.module.split(".")[0])

    py_deps = []
    lock_mismatches = []
    for name, ver in req_pins:
        key = name.lower()
        lock_entry = lock_map.get(key)
        if lock_entry is None or lock_entry["version"] != ver:
            lock_mismatches.append(
                {
                    "package": name,
                    "requirements_version": ver,
                    "lock_version": lock_entry["version"] if lock_entry else None,
                    "issue": "missing_in_container_lock" if lock_entry is None else "version_mismatch",
                }
            )
        imp_names = PY_PKG_TO_IMPORTS.get(key, {key.replace("-", "_")})
        imported_by = sorted(imp_names & imported_roots)
        if imported_by:
            status = "imported"
            cat = "LIVE"
            note = f"源码 AST import: {', '.join(imported_by)}"
        elif key in PROTECTED_IMPLICIT_PY_DEPS:
            status = "implicit_runtime_protected"
            cat = "LIVE"
            note = PROTECTED_IMPLICIT_PY_DEPS[key]
        else:
            status = "not_directly_imported_candidate"
            cat = "UNKNOWN"
            note = "未在 AST 直接 import 中匹配（可能为插件/CLI/框架动态加载）；需人工复核，禁止直接删依赖"
        py_deps.append({"name": name, "version": ver, "status": status, "category": cat, "note": note})

    npm_deps: list[dict] = []
    pkg_file = root / "frontend/package.json"
    if pkg_file.is_file():
        try:
            pkg = json.loads(pkg_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pkg = {}
        src_texts: dict[str, str] = {}
        fsrc = root / "frontend/src"
        if fsrc.is_dir():
            for p in fsrc.rglob("*"):
                if p.is_file() and p.suffix in {".vue", ".js", ".ts", ".css"}:
                    src_texts[p.relative_to(root).as_posix()] = p.read_text(encoding="utf-8", errors="replace")
        cfg_texts: dict[str, str] = {}
        for ep in (root / "frontend").glob("*"):
            if ep.is_file() and ep.suffix in {".js", ".mjs", ".cjs", ".json"} and ep.name != "package-lock.json":
                cfg_texts[ep.name] = ep.read_text(encoding="utf-8", errors="replace")
        scripts_txt = json.dumps(pkg.get("scripts", {}))
        knip_dep_map = {d["name"]: d for d in knip_info.get("reviewed_dependencies", [])}
        for section, is_dev in (("dependencies", False), ("devDependencies", True)):
            for name, ver in (pkg.get(section) or {}).items():
                users = [f for f, t in src_texts.items() if name in t]
                cfg_u = [k for k, t in cfg_texts.items() if name in t]
                in_scripts = name in scripts_txt or (name in {"eslint", "vitest", "vue-tsc", "knip", "vite"} and name in scripts_txt)
                used = bool(users or cfg_u or in_scripts)
                knip_rec = knip_dep_map.get(name, {})
                npm_deps.append(
                    {
                        "name": name,
                        "version_spec": ver,
                        "dev": is_dev,
                        "section": section,
                        "category": "LIVE" if used else "UNKNOWN",
                        "status": "referenced_in_src_or_config" if used else "unreferenced_dependency_candidate",
                        "evidence": (
                            f"src: {', '.join(users[:3])}; config: {', '.join(cfg_u[:3])}" if used else "src 与前端配置未找到包名引用"
                        ),
                        "knip_candidate": knip_rec,
                    }
                )

    # 真实漏洞扫描结果若存在则如实汇总（不编造、不修改锁文件）
    security_audit: dict = {"npm_prod": None, "npm_all": None, "pip_audit_runtime": None}
    art_dir = root / "artifacts/v4/governance"
    for key, fname in (
        ("npm_prod", "npm-audit-prod.json"),
        ("npm_all", "npm-audit-all.json"),
    ):
        fp = art_dir / fname
        if fp.is_file():
            try:
                d = json.loads(fp.read_text(encoding="utf-8", errors="replace"))
                sec = {"vulnerabilities": d.get("metadata", {}).get("vulnerabilities"), "packages": []}
                for pname, pv in (d.get("vulnerabilities") or {}).items():
                    sec["packages"].append(
                        {
                            "name": pname,
                            "severity": pv.get("severity"),
                            "is_direct": pv.get("isDirect"),
                            "fix_available": pv.get("fixAvailable"),
                        }
                    )
                security_audit[key] = sec
            except Exception as exc:
                security_audit[key] = {"error": str(exc)}
    pa = art_dir / "pip-audit-runtime.json"
    if pa.is_file():
        try:
            d = json.loads(pa.read_text(encoding="utf-8", errors="replace"))
            deps_list = d.get("dependencies", []) if isinstance(d, dict) else []
            vuln_list = []
            for dep in deps_list:
                for v in dep.get("vulns") or []:
                    vuln_list.append(
                        {"name": dep.get("name"), "version": dep.get("version"), "id": v.get("id"), "fix_versions": v.get("fix_versions")}
                    )
            security_audit["pip_audit_runtime"] = {
                "dependencies_checked": len(deps_list),
                "vulnerable_dependencies": len(vuln_list),
                "vulnerabilities": vuln_list,
            }
        except Exception as exc:
            security_audit["pip_audit_runtime"] = {"error": str(exc)}

    return {
        "python": py_deps,
        "npm": npm_deps,
        "lock_consistency": {
            "ok": not lock_mismatches,
            "requirements_count": len(req_pins),
            "container_lock_packages": len(lock_map),
            "mismatches": lock_mismatches,
            "note": "只读交叉检查；requirements-container.lock 为 --require-hashes 哈希锁文件，不得手工改版本。",
        },
        "security_audit": security_audit,
    }


def is_runtime_path(root: Path, doc_rel: str, url_path: str) -> bool:
    first = url_path.replace("\\", "/").lstrip("./")
    if first.startswith(("artifacts/", "var/", "log/", "node_modules/")):
        return True
    try:
        resolved = ((root / doc_rel).parent / urllib.parse.unquote(url_path)).resolve()
        rel_res = resolved.relative_to(root.resolve())
        parts = rel_res.parts
        if parts and parts[0] in TOP_RUNTIME_DIRS:
            return True
        if "node_modules" in parts:
            return True
    except (ValueError, OSError):
        pass
    return False


def scan_markdown_links(root: Path) -> dict:
    patterns = [
        "README.md",
        "AGENTS.md",
        ".github/**/*.md",
        "specs/**/*.md",
        "docs/**/*.md",
        "deploy/AGENTS.md",
        "backend/AGENTS.md",
        "frontend/AGENTS.md",
    ]
    md_files: set[Path] = set()
    for pat in patterns:
        for p in root.glob(pat):
            if p.is_file():
                md_files.add(p)

    broken: list[dict] = []
    checked = 0
    runtime_ignored = 0
    for p in sorted(md_files, key=lambda x: x.relative_to(root).as_posix()):
        rel = p.relative_to(root).as_posix()
        # 跳过未跟踪的外部原始 V4.1 任务书正文（非仓库发布规格，且含外部审查锚点）
        if rel.startswith("docs/software-validate-platform_V4.1"):
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        # 去除围栏代码块与行内代码，避免把示例中的 [x](y) 误判为真实链接
        text_no_code = re.sub(r"```.*?```", "", text, flags=re.S)
        text_no_code = re.sub(r"`[^`\n]*`", "", text_no_code)
        for m in LINK_RE.finditer(text_no_code):
            raw = (m.group(1) or m.group(2) or "").strip()
            if raw.startswith("<") and ">" in raw:
                url = raw[1 : raw.index(">")]
            else:
                url = raw.split()[0] if raw.split() else ""
            if not url:
                continue
            if re.match(r"^(https?:|mailto:|tel:|data:|computer:|file:|javascript:|#)", url, re.I):
                continue
            path_part = url.split("#", 1)[0]
            if not path_part:
                continue
            if re.match(r"^[A-Za-z]:[\\/]", path_part) or path_part.startswith("/"):
                # 非相对路径（站点绝对路径或宿主绝对路径）
                continue
            checked += 1
            if is_runtime_path(root, rel, path_part):
                runtime_ignored += 1
                continue
            target = ((p.parent / urllib.parse.unquote(path_part))).resolve()
            if not target.exists():
                broken.append(
                    {
                        "source": rel,
                        "url": url,
                        "id": f"{rel} -> {url}",
                        "strict": rel in ("README.md", "AGENTS.md") or rel.startswith(STRICT_LINK_PREFIXES[2:]) or rel.endswith("/AGENTS.md"),
                    }
                )
    return {"checked_count": checked, "runtime_ignored_count": runtime_ignored, "broken": broken}


def classify_scripts(root: Path, files: list[str], corpus: dict[str, str]) -> list[dict]:
    script_files = [f for f in files if f.startswith("scripts/") and Path(f).suffix in {".py", ".sh", ".ps1", ".js", ".mjs"}]
    ref_dirs_prefixes = (
        "README.md",
        "AGENTS.md",
        ".github/",
        "scripts/ci/",
        "scripts/p8/",
        "scripts/v3/",
        "scripts/release/",
        "scripts/dev/",
        "scripts/e2e/",
        "docker/",
        "deploy/",
        "backend/tests/",
        "docs/v3/",
        "specs/",
    )
    ref_texts = {k: v for k, v in corpus.items() if k.startswith(ref_dirs_prefixes)}

    rows = []
    for rel in sorted(script_files):
        name = Path(rel).name
        rel_parts = rel.split("/")
        sub = rel_parts[1] if len(rel_parts) > 2 else ""
        refs = []
        rel_posix = rel
        for other, txt in ref_texts.items():
            if other == rel or other == "scripts/ci/governance_scan.py":
                continue
            if rel_posix in txt or (len(name) >= 8 and name not in {"__init__.py", "README.md"} and name in txt):
                refs.append(other)
        refs = sorted(set(refs))

        if rel in ("scripts/p8/package_offline.py",):
            group, cat, disp, reason, risk = (
                "release",
                "LIVE",
                "保留原路径（KEEP_IN_PLACE）",
                "README 离线打包命令与外部离线部署流程直接调用；package_offline.py 只打包显式 allowlist。",
                "高：移动/改名会破坏外部离线打包与部署命令",
            )
        elif rel == "scripts/v3/acceptance_index.py":
            group, cat, disp, reason, risk = (
                "ci",
                "LEGACY_ACTIVE",
                "保留原路径与原退出码语义（KEEP_IN_PLACE）",
                "V3 历史验收索引，如实输出 26 PASS / 4 BLOCKED 并以退出码 2 退出；被 capture_baseline.py 调用。",
                "高：改动会掩盖历史 BLOCKED 或破坏基线自检",
            )
        elif sub in {"ci", "release", "dev", "e2e"}:
            group = sub
            cat = "LIVE"
            disp = "保留并纳入现行维护入口（KEEP_MAINTAINED）"
            reason = "位于 scripts/ci|release|dev|e2e 现行维护目录（F.2 入口边界），保留维护。"
            risk = "中：现行维护工具链入口"
        elif refs:
            is_e2e_name = any(k in name.lower() for k in ("browser", "e2e", "playwright"))
            if sub == "v3" and is_e2e_name:
                group = "e2e"
            elif is_e2e_name and sub in {"v2", "e2e"}:
                group = "e2e"
            else:
                group = "legacy_archive"
            cat = "LEGACY_ACTIVE"
            disp = "原位保留标 LEGACY_ACTIVE（不删除）"
            reason = "仍被测试/CI/部署/文档/验收证据引用，移动或删除会断裂引用。"
            risk = "中：存在活跃引用，变更前须同步引用并回归"
        else:
            if sub in {"p0", "p1", "p2", "p3", "p4", "p5", "p6", "p7"}:
                group = "legacy_archive"
            elif sub == "v2":
                group = "legacy_archive"
            elif sub == "v3":
                group = "e2e"
                cat = "ARCHIVE"
                disp = "原位保留标 ARCHIVE（不移动不删除，收录 scripts/archive/README.md 索引）"
                reason = "V3 轮次历史验收/取证脚本，未命中当前源码引用；保留历史重放追溯能力。"
                risk = "低（源码引用）/ 中（可能依赖历史硬编码端口与容器名）"
                rows.append(
                    {
                        "path": rel,
                        "category": cat,
                        "owner": "GOV/QA-history",
                        "group": group,
                        "referenced_by": "",
                        "entry_usage": "历史轮次手动/CLI 重放",
                        "risk": risk,
                        "disposition": disp,
                        "reason": reason,
                    }
                )
                continue
            else:
                group = "legacy_archive" if sub else "ci"
            cat = "ARCHIVE"
            disp = "原位保留标 ARCHIVE（不移动不删除，收录 scripts/archive/README.md 索引）"
            reason = "历史 p0-p7/v2 实验或单次取证脚本；当前引用扫描（README/.github/CI/部署/测试/打包/V3 文档）零活跃命中；按 ADR-0005 默认原位标 ARCHIVE，不机械搬移。"
            risk = "低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名）"
        rows.append(
            {
                "path": rel,
                "category": cat,
                "owner": "CI/GOV" if group == "ci" else ("Release" if group == "release" else "DEV/QA"),
                "group": group,
                "referenced_by": "; ".join(refs[:12]),
                "entry_usage": "CLI / python / bash / powershell / subprocess 调用" if refs or sub in {"ci", "dev", "release"} else "历史手动入口",
                "risk": risk,
                "disposition": disp,
                "reason": reason,
            }
        )
    return rows


def build_code_inventory(
    root: Path,
    commit: str,
    dirty: bool,
    files: list[str],
    corpus: dict[str, str],
    py_struct: dict,
    f_struct: dict,
    vulture_info: dict,
    knip_info: dict,
    duplicates: list[dict],
) -> list[dict]:
    rows: dict[str, dict] = {}
    ref_files_cache: dict[str, list[str]] = {}

    def related_tests(stem: str) -> str:
        if stem not in ref_files_cache:
            rx = word_re(stem) if len(stem) >= 5 else None
            hits = []
            for f, txt in corpus.items():
                if f.startswith("backend/tests/") or ".test." in f or ".spec." in f:
                    if f.endswith(".vue") or f.endswith(".js") or f.endswith(".ts") or f.endswith(".py"):
                        if rx.search(txt) if rx else stem in txt:
                            hits.append(f)
            ref_files_cache[stem] = sorted(hits)[:6]
        return "; ".join(ref_files_cache[stem])

    importers_of = f_struct.get("importers_of", {})
    entry_set = set(f_struct.get("entry_files", []))

    for rel in f_struct.get("src_files", []):
        if Path(rel).suffix.lower() not in {".vue", ".js", ".ts", ".css"}:
            continue
        imps = [i for i in importers_of.get(rel, []) if i != rel]
        name = Path(rel).name
        if rel.endswith("/Wizard.vue") or rel == "frontend/src/views/Wizard.vue":
            cat = "LEGACY_ACTIVE"
            ctype = "legacy_wizard_route_still_registered"
            ref_ev = "; ".join(imps) if imps else "frontend/src/app/router.js"
            risk = "高：历史 URL /projects/:projectId/wizard/:taskId（旧式 /wizard/:taskId）与书签可能外部可达"
            action = "原位保留；前端收敛后按 ADR-0005 将旧 wizard 路由改 redirect 到工作台并透传 query/attemptId，验证后退役"
            repl = "frontend/src/views/TaskWorkspace.vue"
            rstatus = "compatibility_hold"
            note = "当前 router.js 仍注册 wizard 路由并动态 import Wizard.vue；禁止未迁移即删除（D29）。"
        elif imps or rel in entry_set:
            cat = "LIVE"
            ctype = "entry_or_import_reachable"
            ref_ev = "; ".join(imps) if imps else f"应用入口 {rel}"
            risk = "中：路由/页面直接可达" if "/views/" in rel else "低-中：前端模块依赖"
            action = "保留" + ("；与 Workbench 共享列表/领域数据源（CG04/CG05）" if name in {"ValidationTasks.vue", "TaskWorkspace.vue"} else "（按领域复用组件）")
            repl = ""
            rstatus = "verified_reference"
            note = f"显式 import 图复核可达，引用方 {len(imps)} 个。"
        else:
            # 再查一次模板/字符串名称引用
            stem = Path(rel).stem
            txt_refs = [o for o, t in corpus.items() if o.startswith("frontend/src/") and o != rel and (name in t or (len(stem) > 3 and word_re(stem).search(t)))]
            if txt_refs:
                cat = "LIVE" if any("import" in corpus[o] and name in corpus[o] for o in txt_refs) else "UNKNOWN"
                ctype = "frontend_reference_cross_checked"
                ref_ev = "; ".join(txt_refs[:6])
                risk = "低" if cat == "LIVE" else "未知"
                action = "保留" if cat == "LIVE" else "保留待人工复核，禁止盲删"
                repl = ""
                rstatus = "verified_reference" if cat == "LIVE" else "unreviewed"
                note = "跨文件文本/动态引用复核发现引用。" if cat == "LIVE" else "仅字符串/名称出现，无显式 import 边，待人工复核。"
            else:
                cat = "UNKNOWN"
                ctype = "unreferenced_frontend_file_candidate"
                ref_ev = ""
                risk = "未知：可能存在运行时字符串注册或外部深链"
                action = "保留并登记复核（禁止盲删）"
                repl = ""
                rstatus = "unreviewed"
                note = "入口 import 图与文本搜索均未发现引用；标 UNKNOWN 而非 DEAD_CONFIRMED。"
        rows[rel] = {
            "path_or_symbol": rel,
            "category": cat,
            "owner": "Frontend",
            "candidate_type": ctype,
            "entry_or_reference": ref_ev,
            "evidence_summary": note,
            "external_compat_risk": risk,
            "related_tests": related_tests(Path(rel).stem),
            "action": action,
            "replacement_path": repl,
            "review_status": rstatus,
            "pr_or_commit": "",
            "review_note": "扫描器只读生成；分类符合 F.1 七枚举。",
        }

    # backend/app 模块级
    file_mod = py_struct.get("file_mod", {})
    importers_mod = py_struct.get("importers", {})
    for rel, mod in sorted(file_mod.items()):
        short_mod = mod[4:] if mod.startswith("app.") else mod
        imps = set(importers_mod.get(mod, [])) | set(importers_mod.get(short_mod, []))
        is_entry = rel.endswith(("app/main.py", "app/worker.py", "app/cli.py", "__init__.py", "app/worker_health.py")) or "/api/" in rel
        if imps or is_entry:
            cat = "LIVE"
            ctype = "python_module_import_reachable"
            ref_ev = "; ".join(sorted(imps)[:8]) if imps else f"框架/应用入口模块 {mod}"
            note = f"后端模块依赖图入度 {len(imps)} 或属于 FastAPI/Worker/CLI 入口边界。"
            rstatus = "verified_reference"
        else:
            cat = "UNKNOWN"
            ctype = "unreferenced_backend_module_candidate"
            ref_ev = ""
            note = "模块级 import 图未发现其他 backend/app 模块导入且非直接入口；可能经字符串导入/CLI/测试调用，待人工复核。"
            rstatus = "unreviewed"
        rows[rel] = {
            "path_or_symbol": rel,
            "category": cat,
            "owner": "Backend",
            "candidate_type": ctype,
            "entry_or_reference": ref_ev,
            "evidence_summary": note,
            "external_compat_risk": "中：外部脚本/CLI/import 路径或 Alembic 动态加载可能引用",
            "related_tests": related_tests(Path(rel).stem),
            "action": "保留" if cat == "LIVE" else "保留待人工复核，禁止盲删",
            "replacement_path": "",
            "review_status": rstatus,
            "pr_or_commit": "",
            "review_note": "AST import 图 + 入口保护复核。",
        }

    # AST 内置高置信死函数候选 → UNKNOWN
    for item in py_struct.get("ast_dead_candidates", []):
        key = f"{item['file']}::{item['name']}"
        rows[key] = {
            "path_or_symbol": key,
            "category": "UNKNOWN",
            "owner": "Backend/GOV",
            "candidate_type": "unused_private_function_ast_candidate" if item["name"].startswith("_") else "unreferenced_module_function_ast_candidate",
            "entry_or_reference": "",
            "evidence_summary": f"AST 定义于 {item['file']}:{item['line']}，无装饰器/非 dunder，全仓文本（排除治理报告自身）定义行外引用数 0。",
            "external_compat_risk": "中：未排除反射/外部插件按名称调用",
            "related_tests": related_tests(item["name"]),
            "action": "保留待人工六类复核；基线后新增且未豁免将触发 CI 门禁失败",
            "replacement_path": "",
            "review_status": "unreviewed",
            "pr_or_commit": "",
            "review_note": "高置信静态候选不等于 DEAD_CONFIRMED；只有六类复核批准后才可标 DEAD_CONFIRMED。",
        }

    # Vulture 候选复核结果
    for item in vulture_info.get("items", []):
        key = f"{item['path']}::{item['symbol']}"
        rows[key] = {
            "path_or_symbol": key,
            "category": item["category"],
            "owner": "Backend/GOV",
            "candidate_type": item["candidate_type"],
            "entry_or_reference": "; ".join(item.get("reference_files_sample", [])),
            "evidence_summary": f"Vulture {item['confidence']}%: {item['message']}；定义行外引用 {item['reference_count_outside_def']}；保护原因: {', '.join(item['protected_reasons']) or '无'}",
            "external_compat_risk": "低（已见引用）" if item["category"] == "LIVE" else "中（可能存在动态调用）",
            "related_tests": related_tests(item["symbol"]),
            "action": "保留（工具误报复核证据）" if item["category"] == "LIVE" else "保留待人工六类复核，禁止工具自动删除",
            "replacement_path": "",
            "review_status": "verified_reference" if item["category"] == "LIVE" else "unreviewed",
            "pr_or_commit": "",
            "review_note": item["review_label"],
        }

    # Knip 文件候选复核结果：文件已有主行时合并证据，不制造矛盾分类的重复行
    for item in knip_info.get("reviewed_files", []):
        if item["path"] in rows:
            base_row = rows[item["path"]]
            base_row["review_note"] = (base_row["review_note"] + f" | Knip 交叉复核：{item['evidence_summary']}").strip(" |")
            if item["candidate_type"] and item["candidate_type"] not in base_row["candidate_type"]:
                base_row["candidate_type"] = base_row["candidate_type"] + "+" + item["candidate_type"]
            continue
        key = f"knip::{item['path']}"
        rows[key] = {
            "path_or_symbol": item["path"],
            "category": item["category"],
            "owner": "Frontend/GOV",
            "candidate_type": item["candidate_type"],
            "entry_or_reference": item["entry_or_reference"],
            "evidence_summary": item["evidence_summary"],
            "external_compat_risk": "低" if item["category"] == "LIVE" else "中（Vue 路由/动态组件/外部深链）",
            "related_tests": related_tests(Path(item["path"]).stem),
            "action": "保留（Knip 候选经引用交叉复核为 LIVE）" if item["category"] == "LIVE" else "保留待人工六类复核",
            "replacement_path": "",
            "review_status": "verified_reference" if item["category"] == "LIVE" else "unreviewed",
            "pr_or_commit": "",
            "review_note": item["evidence_summary"],
        }
    for item in knip_info.get("reviewed_exports", []):
        key = f"{item['path']}::{item['symbol']}"
        if key not in rows:
            rows[key] = {
                "path_or_symbol": key,
                "category": item["category"],
                "owner": "Frontend/GOV",
                "candidate_type": item["candidate_type"],
                "entry_or_reference": item["entry_or_reference"],
                "evidence_summary": item["evidence_summary"],
                "external_compat_risk": "低" if item["category"] == "LIVE" else "中",
                "related_tests": "",
                "action": "保留",
                "replacement_path": "",
                "review_status": "verified_reference" if item["category"] == "LIVE" else "unreviewed",
                "pr_or_commit": "",
                "review_note": "Knip 原始候选经 src 引用交叉复核，未人工六类批准前绝不标 DEAD_CONFIRMED。",
            }

    # 当前完全重复文件
    for d in duplicates:
        for p in d["paths"]:
            key = f"dup::{d['sha256'][:12]}::{p}"
            rows[key] = {
                "path_or_symbol": p,
                "category": "DUPLICATE",
                "owner": "GOV",
                "candidate_type": "identical_sha256_file_candidate",
                "entry_or_reference": "; ".join(x for x in d["paths"] if x != p),
                "evidence_summary": f"内容 SHA-256={d['sha256']}，{d['size_bytes']} 字节，共 {len(d['paths'])} 份完全相同文件。",
                "external_compat_risk": "需评估外链与离线打包引用后再合并",
                "related_tests": "",
                "action": "确认唯一权威副本并迁移引用后小批次合并（保留替代路径）；本次未删除任何文件",
                "replacement_path": d["paths"][0] if d["paths"][0] != p else d["paths"][-1],
                "review_status": "candidate",
                "pr_or_commit": "",
                "review_note": "SHA-256 相等是重复证据，但是否可删仍须六类复核（测试 fixture/样例文件可能有意重复）。",
            }

    # CG08 V3 重复任务书治理历史（已实际执行指针化合并）
    dup_path = "docs/software-validate-platform_Codex第三轮_真实交付闭环与用户体验重构任务书_v3.0.md"
    rows[f"history::{dup_path}"] = {
        "path_or_symbol": dup_path,
        "category": "DUPLICATE",
        "owner": "GOV",
        "candidate_type": "exact_git_blob_duplicate_consolidated_to_pointer",
        "entry_or_reference": "docs/v3/TASKBOOK.md",
        "evidence_summary": "治理前实测与 docs/v3/TASKBOOK.md 字节完全相同：86170 字节，Git blob SHA-1 bb8f5eb22f700735053b3cbbad51b9302c58661a，SHA-256 0ea5b00aa687d9b5d456c89cef49d9e030ea21741fa230313d0dd5f5af3d56a8。",
        "external_compat_risk": "低：原路径保留为指针文件，已发表 URL/深链仍可跳转权威原文；docs/v3/TASKBOOK.md 未改动",
        "related_tests": "backend/tests/v4/test_governance_tools_v4.py",
        "action": "内容已替换为指向 docs/v3/TASKBOOK.md 的短指针说明文件（未删除路径、未触碰 docs/v3/TASKBOOK.md）",
        "replacement_path": "docs/v3/TASKBOOK.md",
        "review_status": "approved",
        "pr_or_commit": f"{commit[:12]}{'+worktree' if dirty else ''}",
        "review_note": "六类复核：1 源码无 import；2 无 CLI/子进程调用；3 git grep 仅 docs/v3/BASELINE.md 历史陈述与 ADR-0005 代码片段提及，路径仍存在；4 新 Markdown 相对链接已验证存在；5 API/离线包不受影响（package_offline.py allowlist 不含此文件）；6 相关测试覆盖原路径指针有效性及 V3 原文未改。",
    }
    rows["docs/v3/TASKBOOK.md"] = {
        "path_or_symbol": "docs/v3/TASKBOOK.md",
        "category": "LIVE",
        "owner": "GOV",
        "candidate_type": "canonical_historical_v3_taskbook",
        "entry_or_reference": dup_path + "（指针）",
        "evidence_summary": "V3 任务书唯一权威历史原文（ADR-0005 决策保留原全文不修改）。",
        "external_compat_risk": "保留原文以维持历史证据与外部链接真实性",
        "related_tests": "backend/tests/v4/test_governance_tools_v4.py",
        "action": "保留原全文不动（禁止改写历史 PASS/BLOCKED）",
        "replacement_path": "",
        "review_status": "approved",
        "pr_or_commit": "",
        "review_note": "现行规范唯一入口为 specs/。",
    }

    for r in rows.values():
        if r["category"] not in CATEGORIES:
            raise AssertionError(f"非法分类: {r['category']} in {r['path_or_symbol']}")
    return sorted(rows.values(), key=lambda x: x["path_or_symbol"])


def build_baseline_dict(report: dict) -> dict:
    non_strict_broken = [b["id"] for b in report["links"]["broken"] if not b["strict"]]
    dead_fps = sorted(
        set(report["dead_code"]["ast_candidate_fingerprints"])
        | set(report["dead_code"]["vulture_candidate_fingerprints"])
    )
    unresolved = sorted(
        [f"router_import::{x['from_file']}::{x['specifier']}" for x in report["unresolved_entries"]["router_imports"]]
        + [f"dynamic_import::{x['from_file']}::{x['specifier']}" for x in report["unresolved_entries"]["dynamic_imports"]]
        + [f"handler::{x}" for x in report["unresolved_entries"]["handlers"]]
    )
    return {
        "schema_version": 1,
        "scanner_version": SCANNER_VERSION,
        "generated_at": report["meta"]["scanned_at"],
        "commit": report["meta"]["commit"],
        "dirty": report["meta"]["dirty"],
        "repo_summary": report["meta"],
        "migrations": {
            "valid": report["entries"]["migrations"]["valid"],
            "heads": report["entries"]["migrations"]["heads"],
            "revisions_count": len(report["entries"]["migrations"].get("revisions", {})),
        },
        "dead_candidate_fingerprints": dead_fps,
        "import_cycle_fingerprints": [cycle_fingerprint(c) for c in report["complexity"]["import_cycles"]["cycles"]],
        "import_cycles": report["complexity"]["import_cycles"]["cycles"],
        "baseline_broken_links": non_strict_broken,
        "unresolved_entries_baseline": unresolved,
        "metrics_snapshot": {
            "vulture_raw_count": report["dead_code"]["vulture"].get("raw_count", 0),
            "vulture_tool_available": report["dead_code"]["vulture"]["tool_available"],
            "knip_raw_files_count": report["dead_code"]["knip"].get("raw_files_count", 0),
            "knip_tool_available": report["dead_code"]["knip"]["tool_available"],
            "ruff_raw_count": report["dead_code"]["ruff"].get("raw_count", 0),
            "import_cycle_count": report["complexity"]["import_cycles"]["count"],
            "largest_files_top20": report["complexity"]["largest_files_top20"],
            "max_cyclomatic_top20": sorted(
                report["complexity"]["python_files"], key=lambda x: (-x["max_cyclomatic"], -x["lines"])
            )[:20],
        },
        "duplicates_count": len(report["duplicates"]),
    }


def scan_repository(root: Path | str, run_external: bool = True, include_symbols: bool = True) -> dict:
    """只读扫描仓库并返回结构化报告（不写任何文件、不删除任何文件）。"""
    root = Path(root).resolve()
    files = list_repo_files(root)
    corpus = load_text_corpus(root, files)
    commit = "unknown"
    dirty = False
    gl = git_lines(root, ["rev-parse", "HEAD"])
    if gl:
        commit = gl[0].strip() or "unknown"
        st = git_lines(root, ["status", "--porcelain", "--untracked-files=no"])
        dirty = bool(st)
    tracked = git_lines(root, ["ls-files", "-z"])
    tracked_count = len(tracked) if tracked is not None else len(files)

    line_stats = collections.Counter()
    files_by_top = collections.Counter()
    dir_set: set[str] = set()
    all_line_sizes: list[dict] = []
    for rel in files:
        top = rel.split("/", 1)[0] if "/" in rel else "."
        files_by_top[top] += 1
        parts = rel.split("/")
        for i in range(1, len(parts)):
            dir_set.add("/".join(parts[:i]))
        suffix = Path(rel).suffix.lower().lstrip(".")
        key = suffix if suffix in {"py", "vue", "js", "ts", "go", "sh", "ps1", "md"} else "other"
        txt = corpus.get(rel)
        if txt is None:
            try:
                p = root / rel
                if p.stat().st_size < 10 * 1024 * 1024:
                    txt = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                txt = None
        if txt is not None:
            n = len(txt.splitlines())
            line_stats[key] += n
            all_line_sizes.append({"path": rel, "lines": n})

    migrations = scan_migrations(root)
    py_struct = scan_python_structure(root)
    f_struct = scan_frontend_structure(root)
    handlers_info = scan_handlers(root)

    # AST 内置高置信死函数检测（离线、确定性强，CI 无 vulture 也能拦截新增死代码）
    ast_dead = []
    ast_fps = []
    for fn in py_struct.get("module_funcs", []):
        if fn["decorated"] or fn["dunder"] or fn["protected_name"] or fn["init_file"]:
            continue
        if "/conftest.py" in f"/{fn['file']}" or fn["file"].endswith("/conftest.py"):
            continue
        occ, _refs = count_outside_line(corpus, fn["file"], fn["line"], fn["name"])
        if occ == 0:
            rec = {
                "file": fn["file"],
                "name": fn["name"],
                "line": fn["line"],
                "fingerprint": f"ast:{fn['file']}::{fn['name']}",
            }
            ast_dead.append(rec)
            ast_fps.append(rec["fingerprint"])
    py_struct["ast_dead_candidates"] = ast_dead

    cycles = tarjan_sccs(py_struct.get("import_graph", {}))

    ruff_info = run_ruff_candidates(root) if run_external else {"tool_available": False, "reason": "skipped by run_external=False", "items": [], "raw_count": 0}
    vulture_info = (
        run_vulture_candidates(root, corpus, py_struct, handlers_info)
        if run_external
        else {"tool_available": False, "reason": "skipped by run_external=False", "items": [], "raw_count": 0}
    )
    knip_info = run_knip_candidates(root, f_struct) if run_external else {
        "tool_available": False,
        "reason": "skipped by run_external=False",
        "files_raw": [],
        "reviewed_files": [],
        "reviewed_exports": [],
        "reviewed_dependencies": [],
        "raw_files_count": 0,
    }

    duplicates = find_duplicates(root, files)
    dependencies = scan_dependencies(root, knip_info)
    links = scan_markdown_links(root)

    # 未解析入口引用（router 动态 import、src 字面量动态 import 缺失目标、HANDLERS 值未定义）
    router_missing = [
        x for x in f_struct.get("router_dynamic_imports", []) if not x.get("exists")
    ]
    dyn_missing = [
        x for x in f_struct.get("dynamic_imports", [])
        if not x.get("exists") and not x.get("router") and (x["specifier"].endswith((".vue", ".js", ".ts")) or x["specifier"].startswith(("./", "../")))
    ]
    unresolved = {
        "router_imports": router_missing,
        "dynamic_imports": dyn_missing,
        "handlers": handlers_info.get("unresolved_handlers", []),
    }

    largest_all = sorted(all_line_sizes, key=lambda x: -x["lines"])[:20]
    code_inventory = build_code_inventory(
        root, commit, dirty, files, corpus, py_struct, f_struct, vulture_info, knip_info, duplicates
    )
    scripts_inventory = classify_scripts(root, files, corpus)

    report = {
        "meta": {
            "scanner_version": SCANNER_VERSION,
            "scanned_at": utcnow(),
            "commit": commit,
            "dirty": dirty,
            "root": str(root),
            "git_tracked_files": tracked_count,
            "scanned_files": len(files),
            "directory_nodes": len(dir_set),
            "files_by_top_dir": dict(sorted(files_by_top.items())),
            "physical_lines_by_language": dict(sorted(line_stats.items())),
        },
        "entries": {
            "frontend_routes": f_struct.get("routes", []),
            "router_dynamic_imports": f_struct.get("router_dynamic_imports", []),
            "backend_api_routes_count": len(py_struct.get("api_routes", [])),
            "backend_api_routes": py_struct.get("api_routes", []),
            "task_types": handlers_info.get("task_types", []),
            "handlers_count": len(handlers_info.get("task_types", [])),
            "cli_python_main_scripts": py_struct.get("cli_scripts", []),
            "argparse_commands": py_struct.get("argparse_commands", []),
            "script_entry_files_count": sum(1 for f in files if f.startswith("scripts/") and Path(f).suffix in {".py", ".sh", ".ps1"}),
            "sqlalchemy_tables": py_struct.get("sqlalchemy_tables", []),
            "pydantic_models_count": len(py_struct.get("pydantic_models", [])),
            "migrations": migrations,
            "python_parse_errors": py_struct.get("parse_errors", []),
        },
        "complexity": {
            "python_files": py_struct.get("py_metrics", []),
            "python_max_lines": max((m["lines"] for m in py_struct.get("py_metrics", [])), default=0),
            "vue_files": f_struct.get("vue_metrics", []),
            "files_over_800_lines": [m for m in py_struct.get("py_metrics", []) if m["lines"] > 800],
            "vue_over_500_lines": [m for m in f_struct.get("vue_metrics", []) if m["lines"] > 500],
            "largest_files_top20": largest_all,
            "import_cycles": {
                "cycles": cycles,
                "fingerprints": [cycle_fingerprint(c) for c in cycles],
                "count": len(cycles),
            },
        },
        "dead_code": {
            "ast_builtin": {
                "candidate_count": len(ast_dead),
                "candidates": ast_dead,
                "description": "模块级函数无装饰器、非 dunder/框架钩子、全仓定义行外文本引用为 0（离线内置门禁源）",
            },
            "ast_candidate_fingerprints": ast_fps,
            "vulture": vulture_info,
            "vulture_candidate_fingerprints": [i["fingerprint"] for i in vulture_info.get("items", []) if i.get("gate_candidate")],
            "ruff": ruff_info,
            "knip": knip_info,
        },
        "unresolved_entries": unresolved,
        "duplicates": duplicates,
        "links": links,
        "dependencies": dependencies,
        "inventories": {
            "code": code_inventory,
            "scripts": scripts_inventory,
        },
    }
    report["baseline"] = build_baseline_dict(report)
    return report


def load_exceptions(exceptions_path: Path | None, root: Path) -> list[dict]:
    p = exceptions_path or (root / "specs/governance/exceptions.json")
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        return [{"id": "__INVALID_JSON__", "reason": f"exceptions.json 解析失败: {exc}", "expires_at": "1970-01-01"}]
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("exceptions"), list):
        return data["exceptions"]
    return [{"id": "__INVALID_SCHEMA__", "reason": "exceptions.json 必须为列表或 {exceptions: []}", "expires_at": "1970-01-01"}]


def partition_exceptions(exceptions: list[dict], today: dt.date) -> tuple[list[dict], list[dict]]:
    active: list[dict] = []
    invalid: list[dict] = []
    for ex in exceptions:
        if not isinstance(ex, dict):
            invalid.append({"code": "INVALID_EXCEPTION", "exception": ex, "detail": "例外项不是对象"})
            continue
        missing = [k for k in ("id", "category", "target", "reason", "owner", "expires_at") if not ex.get(k)]
        exp_str = str(ex.get("expires_at", ""))
        try:
            exp_date = dt.date.fromisoformat(exp_str)
        except ValueError:
            invalid.append({"code": "INVALID_EXCEPTION", "exception": ex, "detail": f"expires_at 非 YYYY-MM-DD: {exp_str}"})
            continue
        if missing:
            invalid.append({"code": "INVALID_EXCEPTION", "exception": ex, "detail": f"缺少必填字段: {missing}"})
        if today > exp_date:
            invalid.append({"code": "EXPIRED_EXCEPTION", "exception": ex, "detail": f"例外 {ex.get('id')} 已于 {exp_str} 到期（今天 {today.isoformat()}）"})
        else:
            active.append(ex)
    return active, invalid


def _exception_covers(active: list[dict], category: str, identifiers: list[str]) -> bool:
    for ex in active:
        if ex.get("category") not in (category, "*"):
            continue
        target = str(ex.get("target", ""))
        if not target:
            continue
        if target in identifiers or any(ident == target or ident.endswith("::" + target) or target in ident for ident in identifiers):
            return True
    return False


def run_gate(
    root: Path | str,
    baseline_path: Path | str | None = None,
    exceptions_path: Path | str | None = None,
    run_external: bool = True,
    report_data: dict | None = None,
    baseline_data: dict | None = None,
    exceptions_data: list[dict] | None = None,
    today: dt.date | None = None,
) -> dict:
    """执行 CG12/D31 六项 CI 门禁；返回 {ok, exit_code, failures, summary}。纯只读。"""
    root = Path(root).resolve()
    rep = report_data if report_data is not None else scan_repository(root, run_external=run_external)
    baseline_error = ""
    if baseline_data is not None:
        base = baseline_data
    else:
        bp = Path(baseline_path) if baseline_path else root / "specs/governance/inventory-baseline.json"
        if bp.is_file():
            try:
                base = json.loads(bp.read_text(encoding="utf-8"))
            except Exception as exc:
                base = {}
                baseline_error = f"基线文件解析失败 {bp}: {exc}"
        else:
            base = {}

    if exceptions_data is not None:
        ex_list = exceptions_data
    else:
        ep = Path(exceptions_path) if exceptions_path else root / "specs/governance/exceptions.json"
        ex_list = load_exceptions(ep if ep.is_file() else None, root)
    today = today or dt.date.today()
    active_ex, invalid_ex = partition_exceptions(ex_list, today)
    failures: list[dict] = []

    if baseline_error:
        failures.append({"code": "BASELINE_INVALID", "items": [baseline_error]})
    if invalid_ex:
        failures.extend(invalid_ex)

    # 1. 迁移链单一 head / 无断链 / 无环
    mig = rep["entries"]["migrations"]
    if not mig["valid"]:
        failures.append({"code": "MIGRATION_CHAIN_INVALID", "items": mig["errors"]})

    # 2. 新增高置信死代码候选（AST 零引用 + Vulture >=90 且零引用未保护）
    known_dead = set(base.get("dead_candidate_fingerprints", []))
    new_dead_items = []
    for fp in rep["dead_code"]["ast_candidate_fingerprints"]:
        if fp not in known_dead and not _exception_covers(active_ex, "dead_code", [fp, fp.split("::", 1)[-1]]):
            new_dead_items.append(fp)
    for item in rep["dead_code"]["vulture"].get("items", []):
        fp = item["fingerprint"]
        if item.get("gate_candidate") and fp not in known_dead and not _exception_covers(active_ex, "dead_code", [fp, item["symbol"]]):
            new_dead_items.append(fp)
    if new_dead_items:
        failures.append(
            {
                "code": "NEW_HIGH_CONFIDENCE_DEAD_CODE",
                "items": sorted(set(new_dead_items)),
                "hint": "新增高置信死代码候选：先人工六类复核；确认误报/受保护则更新基线或登记带到期日的例外，确认死代码则走小批次审批删除流程。",
            }
        )

    # 3. 新增未解析入口引用（router 动态 import、动态 import、HANDLERS）
    unresolved_ids = sorted(
        [f"router_import::{x['from_file']}::{x['specifier']}" for x in rep["unresolved_entries"]["router_imports"]]
        + [f"dynamic_import::{x['from_file']}::{x['specifier']}" for x in rep["unresolved_entries"]["dynamic_imports"]]
        + [f"handler::{x}" for x in rep["unresolved_entries"]["handlers"]]
    )
    known_unres = set(base.get("unresolved_entries_baseline", []))
    new_unres = [
        u for u in unresolved_ids if u not in known_unres and not _exception_covers(active_ex, "unresolved_entry", [u])
    ]
    if new_unres:
        failures.append({"code": "UNRESOLVED_ENTRY_REFERENCE", "items": new_unres})

    # 4. 新增失效相对 Markdown 链接（严格目录基线也不能豁免；docs/ 非严格路径可比基线）
    base_broken = set(base.get("baseline_broken_links", []))
    new_broken = []
    for b in rep["links"]["broken"]:
        bid = b["id"]
        covered = _exception_covers(active_ex, "broken_link", [bid, b["url"]])
        if b["strict"]:
            if not covered:
                new_broken.append(bid)
        else:
            if bid not in base_broken and not covered:
                new_broken.append(bid)
    if new_broken:
        failures.append({"code": "NEW_BROKEN_DOC_LINK", "items": sorted(set(new_broken))})

    # 5. 新增模块导入环
    known_cycles = set(base.get("import_cycle_fingerprints", []))
    new_cycles = []
    for cyc in rep["complexity"]["import_cycles"]["cycles"]:
        fp = cycle_fingerprint(cyc)
        if fp not in known_cycles and not _exception_covers(active_ex, "import_cycle", [fp, *cyc]):
            new_cycles.append(f"{fp}: {' <-> '.join(cyc)}")
    if new_cycles:
        failures.append({"code": "NEW_IMPORT_CYCLE", "items": sorted(new_cycles)})

    cat_counts = collections.Counter(r["category"] for r in rep["inventories"]["code"])
    scat_counts = collections.Counter(r["category"] for r in rep["inventories"]["scripts"])
    summary = {
        "git_tracked_files": rep["meta"]["git_tracked_files"],
        "scanned_files": rep["meta"]["scanned_files"],
        "migration_valid": mig["valid"],
        "migration_heads": mig["heads"],
        "ast_dead_candidates_total": rep["dead_code"]["ast_builtin"]["candidate_count"],
        "vulture_tool_available": rep["dead_code"]["vulture"]["tool_available"],
        "vulture_raw_count": rep["dead_code"]["vulture"].get("raw_count", 0),
        "knip_tool_available": rep["dead_code"]["knip"]["tool_available"],
        "knip_raw_files": rep["dead_code"]["knip"].get("raw_files_count", 0),
        "import_cycles_total": rep["complexity"]["import_cycles"]["count"],
        "broken_links_total": len(rep["links"]["broken"]),
        "runtime_ignored_links": rep["links"]["runtime_ignored_count"],
        "code_inventory_categories": dict(sorted(cat_counts.items())),
        "scripts_inventory_categories": dict(sorted(scat_counts.items())),
    }
    return {
        "ok": not failures,
        "exit_code": 0 if not failures else 1,
        "checked_at": utcnow(),
        "failures": failures,
        "summary": summary,
    }


CODE_CSV_COLUMNS = [
    "path_or_symbol",
    "category",
    "owner",
    "candidate_type",
    "entry_or_reference",
    "evidence_summary",
    "external_compat_risk",
    "related_tests",
    "action",
    "replacement_path",
    "review_status",
    "pr_or_commit",
    "review_note",
]
SCRIPTS_CSV_COLUMNS = [
    "path",
    "category",
    "owner",
    "group",
    "referenced_by",
    "entry_usage",
    "risk",
    "disposition",
    "reason",
]


def _csv_text(columns: list[str], rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return buf.getvalue()


def _summary_md_code(report: dict, script_rows: list[dict]) -> str:
    cat_c = collections.Counter(r["category"] for r in report["inventories"]["code"])
    lines = [
        "# 代码资产治理清单摘要（CG01/CG02/CG11/CG12）",
        "",
        "> 由 `scripts/ci/governance_scan.py` 自动生成（扫描器版本 " + SCANNER_VERSION + "）。**只读扫描，永不删除文件；工具候选不等于删除批准。**",
        "",
        "## 1. 扫描快照与仓库规模",
        f"- 扫描时间（UTC）：`{report['meta']['scanned_at']}`；HEAD commit：`{report['meta']['commit']}`；dirty：`{report['meta']['dirty']}`",
        f"- Git 跟踪文件数：{report['meta']['git_tracked_files']}；本次纳入扫描文件数（含未忽略新文件）：{report['meta']['scanned_files']}；目录节点数：{report['meta']['directory_nodes']}",
        f"- 各主要目录文件数：`{json.dumps(report['meta']['files_by_top_dir'], ensure_ascii=False)}`",
        f"- 物理行数（含空行/注释，按后缀）：`{json.dumps(report['meta']['physical_lines_by_language'], ensure_ascii=False)}`",
        f"- 后端 app Python AST 解析异常文件数（并行写入容错记录）：{len(report['entries']['python_parse_errors'])}",
        "",
        "## 2. 入口与契约盘点",
        f"- 前端路由静态记录数：{len(report['entries']['frontend_routes'])}；router 动态 import 数：{len(report['entries']['router_dynamic_imports'])}；未解析 router import：{len(report['unresolved_entries']['router_imports'])}",
        f"- 后端 API 装饰器路由记录数（含方法+路径）：{report['entries']['backend_api_routes_count']}",
        f"- 后台任务类型 HANDLERS 数：{report['entries']['handlers_count']}（键：{', '.join('`'+x+'`' for x in report['entries']['task_types'][:30])}）",
        f"- SQLAlchemy 表数：{len(report['entries']['sqlalchemy_tables'])}；Pydantic 模型数：{report['entries']['pydantic_models_count']}；含 `__main__` 的 Python CLI 脚本数：{len(report['entries']['cli_python_main_scripts'])}",
        f"- Alembic 迁移：链有效 `{report['entries']['migrations']['valid']}`，head = `{report['entries']['migrations']['heads']}`，revision 数 `{len(report['entries']['migrations'].get('revisions', {}))}`",
        "",
        "## 3. code-inventory 分类统计（严格七枚举）",
    ]
    for c in sorted(CATEGORIES):
        lines.append(f"- `{c}`：{cat_c.get(c, 0)}")
    v = report["dead_code"]["vulture"]
    k = report["dead_code"]["knip"]
    r = report["dead_code"]["ruff"]
    lines += [
        "",
        "## 4. 工具原始候选 vs 引用复核后结论",
        f"- **内置 AST 零引用函数门禁源**：{report['dead_code']['ast_builtin']['candidate_count']} 个候选（指纹登记入 baseline；基线后新增未豁免即失败；当前 CSV 均标 `UNKNOWN` 待人工复核，绝不直接标 `DEAD_CONFIRMED`）。",
        f"- **Ruff F401/F841**：tool_available=`{r['tool_available']}`，原始候选 {r.get('raw_count', 0)} 条。",
        f"- **Vulture（min-confidence 80）**：tool_available=`{v['tool_available']}`，退出码 `{v.get('exit_code')}`，原始候选 {v.get('raw_count', 0)} 条 → 交叉复核为 `LIVE`（误报/已引用）{v.get('live_false_positive_count', 0)} 条、保护动态入口 `{v.get('protected_count', 0)}` 条、仍需人工复核 `UNKNOWN` {v.get('unknown_review_count', 0)} 条。",
        f"- **Knip 5.41.1**：tool_available=`{k['tool_available']}`，原始未使用文件候选 {k.get('raw_files_count', 0)} 个、导出候选 {len(k.get('exports', []))} 个 → 经 src 显式 import 解析与全文交叉复核后，文件候选判 `LIVE` {sum(1 for x in k.get('reviewed_files', []) if x['category'] == 'LIVE')} 个、仍 `UNKNOWN` 待复核 {sum(1 for x in k.get('reviewed_files', []) if x['category'] == 'UNKNOWN')} 个。",
        "  - 已知工具限制：Knip 5.41.1 内置 Vue 编译器 `tsScriptBodies` 只抽取 `<script lang=\"ts\">`，本仓大量 `<script setup>`（纯 JS）SFC 的 import 边被 Knip 漏抽，因此出现 `ValidationTasks.vue`、`AppShell.vue` 等被误报为未使用文件；本扫描器以 `frontend/src` 显式 import 解析复核纠正（例如 `ValidationTasks.vue` 被 `Workbench.vue` 导入，判 `LIVE`）。",
        "  - `Wizard.vue` 标 `LEGACY_ACTIVE`（`router.js` 仍注册 wizard 路由；按 ADR-0005 待前端收敛为兼容重定向后退役，当前绝不删除）。",
        "",
        "## 5. 循环依赖与规模/复杂度提醒（CG11）",
        f"- 后端 `app.*` 模块导入强连通分量（导入环）数量：**{report['complexity']['import_cycles']['count']}**（基线指纹登记；门禁只拦截基线外新增环，不谎报当前为 0）。",
    ]
    for cyc in report["complexity"]["import_cycles"]["cycles"]:
        lines.append(f"  - 环：`{'` ↔ `'.join(cyc)}`")
    lines.append("")
    lines.append("### 行数 Top 20 文件（全部扫描文件）")
    lines.append("")
    lines.append("| 文件 | 物理行数 |")
    lines.append("|---|---:|")
    for m in report["complexity"]["largest_files_top20"]:
        lines.append(f"| `{m['path']}` | {m['lines']} |")
    lines.append("")
    lines.append("### Python 最大函数圈复杂度 Top 15（AST 近似）")
    lines.append("")
    lines.append("| 文件 | 行数 | 最大函数行数 | 最大圈复杂度 | 平均圈复杂度 |")
    lines.append("|---|---:|---:|---:|---:|")
    for m in sorted(report["complexity"]["python_files"], key=lambda x: (-x["max_cyclomatic"], -x["lines"]))[:15]:
        lines.append(f"| `{m['path']}` | {m['lines']} | {m['max_function_lines']} | {m['max_cyclomatic']} | {m['avg_cyclomatic']} |")
    lines += [
        "",
        "## 6. 依赖与锁文件交叉复核（CG10）",
        f"- Python requirements 固定版本与 `requirements-container.lock` 一致性：`{report['dependencies']['lock_consistency']['ok']}`（不一致项 {len(report['dependencies']['lock_consistency']['mismatches'])}）。",
        f"- Python 依赖状态统计：imported={sum(1 for d in report['dependencies']['python'] if d['status'] == 'imported')}，隐式运行时受保护={sum(1 for d in report['dependencies']['python'] if d['status'] == 'implicit_runtime_protected')}，未直接 import 待复核={sum(1 for d in report['dependencies']['python'] if d['status'] == 'not_directly_imported_candidate')}。",
        f"- npm 依赖：package.json 声明项 LIVE（src/config 有引用）={sum(1 for d in report['dependencies']['npm'] if d['category'] == 'LIVE')}，待复核 UNKNOWN={sum(1 for d in report['dependencies']['npm'] if d['category'] == 'UNKNOWN')}；Knip 报出的 `@noble/hashes`、`@xterm/*` 均在源码找到显式 import（Knip 漏抽纯 JS SFC 边导致的误报），不修改 package.json/lock。",
        "- 详细依赖与漏洞扫描汇总见 `dependency-report.json`（本目录）。",
        "",
        "## 7. 失效 Markdown 相对链接（CG12）",
        f"- 检查相对链接数：{report['links']['checked_count']}；运行期路径（artifacts/var/log/node_modules）忽略计数：{report['links']['runtime_ignored_count']}（README/AGENTS 已说明 artifacts 证据需配套本地归档）。",
        f"- 当前非运行期失效链接：{len(report['links']['broken'])}（其中历史 `docs/` 基线豁免项登记在 inventory-baseline.json，基线后新增失效链接或未豁免严格文档失效链接将失败）。",
        "",
        "## 8. 已执行与建议治理动作（禁止盲删声明）",
        "- **已执行**：`docs/` 根目录与 `docs/v3/TASKBOOK.md` 字节完全相同的 V3 任务书合并——保留 `docs/v3/TASKBOOK.md` 原全文不动，另一路径改为指向它的短指针文件（保留外部深链可达性，证据记录于 code-inventory.csv `review_status=approved` 行）。",
        "- **未机械执行**：未物理删除任何 `DEAD_CONFIRMED` 项；未强删/强改 `Wizard.vue`；未物理搬移历史 `scripts/p0..p8`/`v2`/`v3`（原位标 `ARCHIVE`/`LEGACY_ACTIVE` 并在 `scripts/archive/README.md` 建索引）；未改 `requirements.txt`、`requirements-container.lock`、`package.json` 或锁文件。",
        "- **删除审批纪律（ADR-0005）**：任何删除必须走「小批次、列清单与替代路径、六类复核（源码/CLI 与脚本、动态调用与字符串引用、文档链接与外部 URL、API 兼容与离线打包 allowlist、测试/迁移/平台差异、独立回归验证）、独立小提交可回滚」。扫描器本身不提供 `--fix`/`--delete`。",
    ]
    return "\n".join(lines) + "\n"


def _summary_md_scripts(report: dict, script_rows: list[dict]) -> str:
    cat_c = collections.Counter(r["category"] for r in script_rows)
    grp_c = collections.Counter(r["group"] for r in script_rows)
    lines = [
        "# scripts 脚本资产治理摘要（CG09 / ADR-0005）",
        "",
        f"> 生成时间：`{report['meta']['scanned_at']}`，扫描器版本 `{SCANNER_VERSION}`，commit `{report['meta']['commit']}`。",
        "",
        "## 1. 数量与分类",
        f"- `scripts/` 下脚本文件总数（.py/.sh/.ps1/.js/.mjs）：**{len(script_rows)}**",
        "- 按分类：" + "，".join(f"`{k}`={cat_c.get(k, 0)}" for k in sorted(CATEGORIES) if cat_c.get(k)),
        "- 按分组：" + "，".join(f"`{k}`={grp_c[k]}" for k in sorted(grp_c)),
        "",
        "## 2. 分组口径",
        "- `ci`：CI、自检、治理与证据门禁工具（`scripts/ci/`、验收索引等）；现行检查保留并纳入 CI。",
        "- `release`：离线打包与发布相关（`scripts/p8/package_offline.py` 为 README 现行离线打包入口，标 `LIVE` 原路径保留；`scripts/release/` 为 V4 SBOM/provenance/迁移演练工具）。",
        "- `dev`：开发者自检与启动 wrappers（`scripts/dev/`）。",
        "- `e2e`：跨端浏览器/E2E 脚本（`scripts/e2e/` 及历史 browser/E2E 脚本）。",
        "- `legacy_archive`：历史 `p0`–`p7`、`v2` 及未归类的早期实验脚本。",
        "",
        "## 3. 为何默认原位标 ARCHIVE 而不物理搬移 181 个脚本",
        "1. 外部已发表离线手册、历史交付报告、CI 运行链接与外部运维笔记可能引用原相对/绝对路径；物理移动会静默打断外链。",
        "2. `scripts/p8/package_offline.py` 与 `scripts/v3/acceptance_index.py` 为活跃契约入口：前者被 README 离线命令引用，后者必须保持 26 PASS/4 BLOCKED → 退出码 2 语义，均保持原路径不动。",
        "3. 历史脚本中许多绑定特定阶段临时容器名、端口、WSL 路径或一次性实验参数，直接放入 CI/离线包会导致误执行；按 ADR-0005 默认原位标 `ARCHIVE`，不进离线运行包（`package_offline.py` 仅按显式 allowlist 打包运行必需文件，不打包 `scripts/p0..p7`/`v2`）。",
        "4. 完整 `ARCHIVE` 清单与重放前提索引见 `scripts/archive/README.md`（由本工具生成/同步）。",
        "",
        "## 4. 被引用保留的 LEGACY_ACTIVE 与 LIVE 代表项",
        "",
        "| 路径 | 分类 | 引用来源（部分） | 处理 |",
        "|---|---|---|---|",
    ]
    shown = 0
    for r in script_rows:
        if r["category"] in {"LIVE", "LEGACY_ACTIVE"} and shown < 30:
            ref = (r["referenced_by"][:90] + "…") if len(r["referenced_by"]) > 90 else r["referenced_by"]
            lines.append(f"| `{r['path']}` | {r['category']} | {ref} | {r['disposition']} |")
            shown += 1
    lines += [
        "",
        "## 5. 引用扫描范围与盲区说明",
        "- 引用搜索语料：`README.md`、`AGENTS.md`、`.github/`、`scripts/ci/`、`scripts/p8/`、`scripts/v3/`、`scripts/release/`、`scripts/dev/`、`scripts/e2e/`、`docker/`、`deploy/`、`backend/tests/`、`docs/v3/`、`specs/`（排除 `specs/governance/` 清单自身以防自证引用）。",
        "- 通过 `subprocess`、字符串拼接或外部人类手册调用的脚本若未被上述文本命中会落入 `ARCHIVE`（原位保留，无文件丢失风险）；后续确认活跃可改回 `LEGACY_ACTIVE`。",
    ]
    return "\n".join(lines) + "\n"


def _archive_index_md(script_rows: list[dict], report: dict) -> str:
    archive_rows = [r for r in script_rows if r["category"] == "ARCHIVE"]
    by_dir: dict[str, list[dict]] = collections.defaultdict(list)
    for r in archive_rows:
        parts = r["path"].split("/")
        grp = "/".join(parts[:2]) if len(parts) > 2 else "scripts"
        by_dir[grp].append(r)
    commit = report["meta"]["commit"]
    lines = [
        "# scripts/archive 索引（历史脚本原位保留清单与重放前提）",
        "",
        "> 本目录索引由 `scripts/ci/governance_scan.py` 依据 ADR-0005 保守治理原则生成。",
        f"> 基线 commit：`{commit}`；扫描时间：`{report['meta']['scanned_at']}`。",
        "",
        "## 为什么归档脚本保留在原位（`scripts/p0`–`p7`、`scripts/v2`、`scripts/v3` 等）而不是物理移动到这里？",
        "",
        "1. **零删除、防外链断裂**：脚本和文档 URL 一旦发表就可能被离线手册、历史验收报告或外部运维笔记引用；ADR-0005 明确允许“原位标 `ARCHIVE` 并带 `scripts/archive/README.md` 索引，不强制物理搬移”。",
        "2. **零活引用证据已核验**：下表每个 `ARCHIVE` 项均经过仓库文本引用扫描（范围：`README.md`、`AGENTS.md`、`.github/`、现行 `scripts/ci`、`scripts/p8`、`scripts/v3`、`docker/`、`deploy/`、`backend/tests`、`docs/v3`、`specs/`），未发现活跃源码/测试/打包引用。",
        "3. **不进离线运行包**：`scripts/p8/package_offline.py` 采用显式文件白名单（`docker/docker-compose.yml`、依赖锁文件、`deploy/host`、网关配置、`README.md`、部署/用户指南及构建二进制），**不会把 `scripts/p0..p7` 或历史实验脚本打入离线包**，原位保留不会污染交付运行环境。",
        "4. **活跃入口原位保护**：`scripts/p8/package_offline.py`（离线打包命令）与 `scripts/v3/acceptance_index.py`（V3 26 PASS / 4 BLOCKED → 退出码 2）标为 `LIVE` / `LEGACY_ACTIVE`，绝不移动或修改退出语义。",
        "",
        "## 重放前提与风险提示（重要）",
        "- 历史脚本可能硬编码特定阶段的容器名（如旧的实验 VM/容器）、固定端口、WSL/绝对路径、历史管理员口令或 V2/V3 路由文案；**重放前必须阅读脚本源码并隔离到一次性测试环境**，严禁指向业务数据库或正在运行的用户栈（如 `vvpv3`）。",
        "- 所有脚本对应的精确源码版本可通过基线 commit `git show <commit>:<path>` 追溯；当前工作区未改写其内容。",
        "- 若未来某批次要物理迁入 `scripts/archive/<phase>/`，必须再次跑六类引用复核、迁移所有引用并小批次独立提交。",
        "",
        f"## ARCHIVE 原位保留清单（共 {len(archive_rows)} 个）",
        "",
    ]
    for grp in sorted(by_dir):
        rows = by_dir[grp]
        lines.append(f"### `{grp}/`（{len(rows)} 个）")
        lines.append("")
        lines.append("| 原路径 | 来源轮次/目录 | 是否绝对路径/特定机器绑定（快速文本提示） | 重放前提与风险 | 索引 commit |")
        lines.append("|---|---|---|---|---|")
        # 重读少量内容判断绝对路径提示
        root = Path(report["meta"]["root"])
        for r in rows:
            abs_hint = "待人工核查（默认按可能含历史环境绑定处理）"
            p = root / r["path"]
            try:
                t = p.read_text(encoding="utf-8", errors="replace")[:200000]
                flags = []
                if re.search(r"[A-Za-z]:\\\\|[A-Za-z]:/", t):
                    flags.append("Windows 绝对盘符")
                if "/mnt/" in t or "/home/" in t or "/opt/" in t:
                    flags.append("Linux 绝对路径")
                if "127.0.0.1:" in t or "localhost:" in t:
                    flags.append("固定本机端口")
                if "docker" in t and "exec" in t:
                    flags.append("docker exec 指定容器")
                abs_hint = "、".join(flags) if flags else "未见明显硬编码盘符/固定端口（仍需核查参数）"
            except OSError:
                pass
            origin = grp.split("/", 1)[-1]
            lines.append(f"| `{r['path']}` | `{origin}` | {abs_hint} | {r['risk']} | `{commit[:12]}` |")
        lines.append("")
    lines += [
        "## 原位保留的 LEGACY_ACTIVE / LIVE 历史脚本（不归档、索引备查）",
        "",
        "- `scripts/p8/package_offline.py`：`LIVE`，离线打包入口（README 命令 `python scripts/p8/package_offline.py`）。",
        "- `scripts/v3/acceptance_index.py`：`LEGACY_ACTIVE`，V3 验收索引，如实返回退出码 2。",
        "- 其余被测试、CI、部署或 V3 文档引用的历史脚本：详见 `specs/governance/scripts-inventory.csv` 中 `category=LEGACY_ACTIVE` 行。",
        "",
    ]
    return "\n".join(lines)


def write_reports(report: dict, out_dir: Path, write_archive_index: bool = True) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    code_rows = report["inventories"]["code"]
    script_rows = report["inventories"]["scripts"]
    written = []
    targets = {
        "code-inventory.csv": _csv_text(CODE_CSV_COLUMNS, code_rows),
        "scripts-inventory.csv": _csv_text(SCRIPTS_CSV_COLUMNS, script_rows),
        "code-inventory-summary.md": _summary_md_code(report, script_rows),
        "scripts-inventory-summary.md": _summary_md_scripts(report, script_rows),
        "inventory-baseline.json": json.dumps(report["baseline"], ensure_ascii=False, indent=2) + "\n",
        "dependency-report.json": json.dumps(
            {
                "generated_at": report["meta"]["scanned_at"],
                "commit": report["meta"]["commit"],
                **report["dependencies"],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        "scan-report.json": json.dumps(
            {k: v for k, v in report.items() if k != "inventories"} | {"code_inventory_count": len(code_rows), "scripts_inventory_count": len(script_rows)},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
    }
    # 确保 exceptions.json 存在且结构合法（不覆盖已有内容）
    exc_path = out_dir / "exceptions.json"
    if not exc_path.is_file():
        targets["exceptions.json"] = json.dumps({"exceptions": []}, ensure_ascii=False, indent=2) + "\n"
    for name, content in targets.items():
        (out_dir / name).write_text(content, encoding="utf-8", newline="\n")
        written.append(str(out_dir / name))

    if write_archive_index and (out_dir.parent.parent / "scripts").is_dir():
        arch_dir = out_dir.parent.parent / "scripts/archive"
        arch_dir.mkdir(parents=True, exist_ok=True)
        (arch_dir / "README.md").write_text(_archive_index_md(script_rows, report), encoding="utf-8", newline="\n")
        written.append(str(arch_dir / "README.md"))
    return {"written": written, "out_dir": str(out_dir)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="只读代码资产治理扫描与 CG12/D31 CI 门禁（永不删除文件）")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2], help="仓库根目录（测试可指向临时目录）")
    parser.add_argument("--out-dir", type=Path, default=None, help="清单与基线输出目录（默认 <root>/specs/governance）")
    parser.add_argument("--check", action="store_true", help="只运行 CI 门禁检查，不覆盖清单或基线文件")
    parser.add_argument("--baseline", type=Path, default=None, help="inventory-baseline.json 路径（默认 <out-dir>/inventory-baseline.json）")
    parser.add_argument("--exceptions", type=Path, default=None, help="exceptions.json 路径（默认 <root>/specs/governance/exceptions.json）")
    parser.add_argument("--json-report", type=Path, default=None, help="将门禁结果 JSON 写入指定路径")
    parser.add_argument("--no-external-tools", action="store_true", help="跳过 Ruff/Vulture/Knip 外部子进程（内置 AST/引用/链接/迁移门禁仍运行）")
    parser.add_argument("--no-archive-index", action="store_true", help="生成报告时不更新 scripts/archive/README.md")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    out_dir = (args.out_dir or (root / "specs/governance")).resolve()
    baseline_path = args.baseline or (out_dir / "inventory-baseline.json")
    run_external = not args.no_external_tools

    report = scan_repository(root, run_external=run_external)
    if args.check:
        result = run_gate(
            root,
            baseline_path=baseline_path,
            exceptions_path=args.exceptions,
            run_external=run_external,
            report_data=report,
        )
        if args.json_report:
            args.json_report.parent.mkdir(parents=True, exist_ok=True)
            args.json_report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        s = result["summary"]
        print(
            f"[governance] ok={result['ok']} files={s['scanned_files']} tracked={s['git_tracked_files']} "
            f"migration_valid={s['migration_valid']} heads={s['migration_heads']} "
            f"import_cycles={s['import_cycles_total']} vulture={s['vulture_raw_count']}(avail={s['vulture_tool_available']}) "
            f"knip_files={s['knip_raw_files']}(avail={s['knip_tool_available']}) broken_links={s['broken_links_total']}"
        )
        if result["failures"]:
            print("[governance] GATE FAILED:")
            for f in result["failures"]:
                items = f.get("items", [f.get("detail", str(f.get("exception", "")))])
                print(f"  - {f['code']} ({len(items)}): {items[:8]}")
            return 1
        print("[governance] GATE PASSED (0 new violations)")
        return 0

    w = write_reports(report, out_dir, write_archive_index=not args.no_archive_index)
    gate = run_gate(
        root,
        baseline_path=out_dir / "inventory-baseline.json",
        exceptions_path=args.exceptions or (out_dir / "exceptions.json"),
        run_external=False,
        report_data=report,
    )
    print(f"[governance] wrote {len(w['written'])} files to {out_dir}")
    print(json.dumps(gate["summary"], ensure_ascii=False, indent=2))
    if report["entries"]["python_parse_errors"]:
        print(f"[governance] note: {len(report['entries']['python_parse_errors'])} 个 Python 文件 AST 解析失败（已容错记录，未中断扫描）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
