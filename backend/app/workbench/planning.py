"""草稿校验、候选契约/检查/清单生成、就绪检查（preflight）与服务端部署方案生成。

所有推荐值都由真实快照、交付文件分析与现有兼容性引擎/复现计划推导；未知保持未知，
不把建议值当作按事实通过。预检只读：临时兼容性运行与计划在保存点内计算后回滚。
"""
from __future__ import annotations

import copy
import posixpath
import re
import shlex
import shutil
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.compatibility.cpu import normalize_arch
from app.compatibility.engine import run_compatibility, validate_rules
from app.compatibility.plan import build_plan
from app.config import get_settings
from app.errors import ApiError
from app.execution.checks import CHECK_TYPES, validate_check_definition
from app.models import (
    Artifact,
    DeliveryBundle,
    DeploymentContractVersion,
    DeploymentRecipe,
    EnvironmentFact,
    EnvironmentSnapshot,
    ExecutionNode,
    OSImage,
    ProductVersion,
    SandboxTemplate,
    ValidationTask,
)
from app.workbench.bundles import bundle_artifacts, infer_role, normalize_logical_path, resolve_bundle

DEPLOY_MODES = {"docker_compose", "script", "commands", "manual"}
ARCH_SPECIFIC_KINDS = {"docker-archive", "oci-image", "deb", "rpm", "binary"}
DENIED_ENDPOINT_PORTS = {22, 111, 135, 139, 445, 2049, 2375, 2376, 5432, 6379, 16509, 22200}
INTERPRETERS = {"bash", "sh", "python3", "direct"}
RUN_AS = {"guest", "root"}
KEY_FACT_KEYS = [
    "cpu.arch", "cpu.baseline_candidate", "os.id", "os.version_id", "os.kernel_release",
    "lib.glibc", "lib.libstdcpp", "container.docker.present", "container.docker.version",
    "os.cgroup_mode", "os.package_manager",
]
MAX_DRAFT_BYTES = 256 * 1024
DEFAULT_TTL_HOURS = 12
ACTION_BY_BLOCKER = {
    "environment_missing": "select_environment",
    "environment_diagnostic": "confirm_diagnostic",
    "bundle_missing": "import_bundle",
    "bundle_incomplete": "complete_bundle",
    "bundle_unsafe": "fix_bundle",
    "deploy_mode_missing": "choose_deploy_mode",
    "compose_file_missing": "choose_compose_file",
    "script_missing": "choose_script",
    "commands_missing": "define_commands",
    "recipe_invalid": "fix_deploy_plan",
    "contract_missing": "review_contract",
    "contract_invalid": "review_contract",
    "checks_missing": "declare_entrypoint",
    "endpoint_port_denied": "change_port",
    "arch_mismatch": "provide_target_artifact",
    "bundle_artifact_arch_mismatch": "review_bundle_arch",
    "image_missing": "admin_images",
    "node_unavailable": "admin_nodes",
    "template_missing": "admin_templates",
    "disk_insufficient": "adjust_template",
    "storage_low": "free_storage",
    "cpu_baseline_unsupported": "needs_review",
    "precheck_blocked": "review_precheck",
    "platform_not_ready": "admin_setup",
    "contract_rule_unverified": "needs_review",
    "docker_missing": "provide_docker_runtime",
}

# 授权离线 Docker 运行时安装（与 V2 受控配方一致）：仅在 Guest 未安装 Docker 时由适配器执行；
# 资产来自 Worker 受控目录（runtime_assets_dir），不联网下载。
DOCKER_OFFLINE_INSTALL = (
    "set -e; "
    "sudo tar -xzf /opt/vvp-assets/docker-27.5.1.tgz -C /usr/local/bin --strip-components=1 --wildcards 'docker/*'; "
    "sudo mkdir -p /usr/local/lib/docker/cli-plugins; "
    "sudo install -m 0755 /opt/vvp-assets/docker-compose-linux-x86_64 /usr/local/lib/docker/cli-plugins/docker-compose; "
    "sudo mkdir -p /etc/docker; "
    "echo '{\"log-driver\":\"json-file\",\"log-opts\":{\"max-size\":\"10m\"}}' | sudo tee /etc/docker/daemon.json >/dev/null; "
    "sudo sh -c 'nohup dockerd --host=unix:///var/run/docker.sock >/var/log/dockerd.log 2>&1 &'; "
    "for i in $(seq 1 40); do sudo docker info >/dev/null 2>&1 && break; sleep 2; done; "
    "sudo docker version --format '{{.Server.Version}}'"
)


def empty_draft() -> dict[str, Any]:
    return {
        "snapshot_id": None,
        "diagnostic": False,
        "bundle_id": None,
        "deploy_mode": "",
        "compose_file": "",
        "env_file": "",
        "compose_project_name": "",
        "entrypoints": [],
        "script_path": "",
        "interpreter": "bash",
        "script_args": "",
        "script_cwd": "",
        "script_run_as": "guest",
        "script_timeout_seconds": 1800,
        "commands": [],
        "variables": {},
        "checks": None,
        "service": "",
        "template_id": None,
        "node_id": None,
        "contract_version_id": None,
        "ttl_hours": DEFAULT_TTL_HOURS,
        "non_web": False,
        "endpoint_policy": "required",
    }


def _str_field(draft: dict, key: str, max_len: int = 512) -> str:
    value = draft.get(key)
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > max_len or "\x00" in value:
        raise ApiError("INVALID_DRAFT", f"草稿字段 {key} 需要不超过 {max_len} 字符的文本", status_code=422)
    return value


def validate_relative_subpath(value: str, field: str) -> str:
    text = (value or "").strip().replace("\\", "/").strip("/")
    if not text:
        return ""
    if ".." in text.split("/") or text.startswith("/") or len(text) > 256 or "\x00" in text:
        raise ApiError("INVALID_DRAFT", f"{field} 必须是交付包内的相对目录", status_code=422)
    return posixpath.normpath(text)


def validate_entrypoint(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ApiError("INVALID_ENDPOINT", f"应用入口 [{index}] 需要对象", status_code=422)
    try:
        port = int(raw.get("port"))
    except (TypeError, ValueError):
        raise ApiError("INVALID_ENDPOINT", f"应用入口 [{index}] 端口无效", status_code=422) from None
    if not 1 <= port <= 65535:
        raise ApiError("INVALID_ENDPOINT", f"应用入口 [{index}] 端口超出范围", status_code=422)
    if port in DENIED_ENDPOINT_PORTS:
        raise ApiError("ENDPOINT_PORT_DENIED", f"端口 {port} 属于管理/数据库端口，不允许作为应用入口暴露", status_code=422)
    name = str(raw.get("name") or f"应用 {port}").strip()[:80]
    protocol = str(raw.get("protocol") or "http").lower()
    if protocol not in {"http", "https"}:
        raise ApiError("INVALID_ENDPOINT", f"应用入口 [{index}] 仅支持 http/https", status_code=422)
    path = str(raw.get("path") or "/").strip() or "/"
    if not path.startswith("/") or len(path) > 256 or any(ch.isspace() or ord(ch) < 32 for ch in path):
        raise ApiError("INVALID_ENDPOINT", f"应用入口 [{index}] 路径无效", status_code=422)
    required = raw.get("required", True)
    if not isinstance(required, bool):
        raise ApiError("INVALID_ENDPOINT", f"应用入口 [{index}] required 需要布尔值", status_code=422)
    raw_expect = raw.get("expect_status")
    if raw_expect is None:
        expect_status: list[int] = []
    else:
        if not isinstance(raw_expect, list) or len(raw_expect) > 16 or any(
            type(code) is not int or not 100 <= code <= 599 for code in raw_expect
        ):
            raise ApiError("INVALID_ENDPOINT", f"应用入口 [{index}] expect_status 需要不超过 16 个 100–599 的整数", status_code=422)
        expect_status = list(dict.fromkeys(raw_expect))
    health_path = str(raw.get("health_path") or "").strip()
    if health_path:
        if (
            not health_path.startswith("/") or len(health_path) > 256
            or ".." in health_path.split("/")
            or any(ch.isspace() or ord(ch) < 32 for ch in health_path)
        ):
            raise ApiError("INVALID_ENDPOINT", f"应用入口 [{index}] health_path 无效", status_code=422)
    return {
        "name": name, "protocol": protocol, "port": port, "path": path,
        "guest_host": str(raw.get("guest_host") or "127.0.0.1")[:64],
        "required": required, "expect_status": expect_status, "health_path": health_path,
    }


def normalize_check_specs(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or len(raw) > 50:
        raise ApiError("INVALID_CHECKS", "检查项需要最多 50 项的数组", status_code=422)
    result: list[dict[str, Any]] = []
    names: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict) or item.get("type") not in CHECK_TYPES:
            raise ApiError("INVALID_CHECKS", f"检查项 [{index}] 类型不受支持", status_code=422)
        spec = copy.deepcopy(item)
        name = str(spec.get("name") or f"{spec.get('type')}-{index}").strip()[:128]
        if not name or name in names:
            raise ApiError("INVALID_CHECKS", f"检查项名称重复或为空：{name}", status_code=422)
        names.add(name)
        spec["name"] = name
        spec["required"] = bool(spec.get("required", True))
        try:
            validate_check_definition(spec)
        except ValueError as exc:
            raise ApiError("INVALID_CHECKS", f"检查项 {name}：{exc}", status_code=422) from exc
        result.append(spec)
    return result


def validate_draft(draft: Any) -> dict[str, Any]:
    if not isinstance(draft, dict):
        raise ApiError("INVALID_DRAFT", "草稿必须是对象", status_code=422)
    import json

    if len(json.dumps(draft, ensure_ascii=False).encode()) > MAX_DRAFT_BYTES:
        raise ApiError("INVALID_DRAFT", "草稿超过 256 KiB 上限", status_code=422)
    normalized = empty_draft()
    for key in ("snapshot_id", "bundle_id", "template_id", "node_id", "contract_version_id", "recipe_id"):
        value = draft.get(key)
        if value in (None, "", 0):
            normalized[key] = None
        else:
            try:
                parsed = int(value)
            except (TypeError, ValueError):
                raise ApiError("INVALID_DRAFT", f"草稿字段 {key} 应为编号", status_code=422) from None
            if parsed <= 0:
                raise ApiError("INVALID_DRAFT", f"草稿字段 {key} 应为正整数", status_code=422)
            normalized[key] = parsed
    normalized["diagnostic"] = bool(draft.get("diagnostic", False))
    non_web = draft.get("non_web", False)
    if not isinstance(non_web, bool):
        raise ApiError("INVALID_DRAFT", "non_web 需要布尔值", status_code=422)
    normalized["non_web"] = non_web
    raw_policy = draft.get("endpoint_policy")
    if raw_policy in (None, ""):
        normalized["endpoint_policy"] = "none" if non_web else "required"
    elif isinstance(raw_policy, str) and raw_policy in {"required", "optional", "none"}:
        normalized["endpoint_policy"] = raw_policy
    else:
        raise ApiError("INVALID_DRAFT", "endpoint_policy 仅支持 required、optional 或 none", status_code=422)
    deploy_mode = str(draft.get("deploy_mode") or "")
    if deploy_mode and deploy_mode not in DEPLOY_MODES:
        raise ApiError("INVALID_DRAFT", "安装方式仅支持 Docker Compose、安装脚本/命令或手动安装", status_code=422)
    normalized["deploy_mode"] = deploy_mode
    normalized["compose_file"] = normalize_logical_path(draft["compose_file"]) if str(draft.get("compose_file") or "").strip() else ""
    normalized["env_file"] = normalize_logical_path(draft["env_file"]) if str(draft.get("env_file") or "").strip() else ""
    normalized["compose_project_name"] = re.sub(r"[^a-z0-9_-]", "", str(draft.get("compose_project_name") or "").lower())[:48]
    normalized["entrypoints"] = [validate_entrypoint(item, i) for i, item in enumerate((draft.get("entrypoints") or [])[:10])]
    normalized["script_path"] = normalize_logical_path(draft["script_path"]) if str(draft.get("script_path") or "").strip() else ""
    interpreter = str(draft.get("interpreter") or "bash")
    if interpreter not in INTERPRETERS:
        raise ApiError("INVALID_DRAFT", "脚本解释器仅支持 bash/sh/python3/direct", status_code=422)
    normalized["interpreter"] = interpreter
    normalized["script_args"] = _str_field(draft, "script_args", 1000)
    normalized["script_cwd"] = validate_relative_subpath(str(draft.get("script_cwd") or ""), "script_cwd")
    run_as = str(draft.get("script_run_as") or "guest")
    if run_as not in RUN_AS:
        raise ApiError("INVALID_DRAFT", "执行身份仅支持 guest 或 root", status_code=422)
    normalized["script_run_as"] = run_as
    timeout = draft.get("script_timeout_seconds", 1800)
    if type(timeout) is not int or not 1 <= timeout <= 7200:
        raise ApiError("INVALID_DRAFT", "脚本超时需为 1–7200 秒整数", status_code=422)
    normalized["script_timeout_seconds"] = timeout
    commands: list[dict[str, Any]] = []
    raw_commands = draft.get("commands") or []
    if not isinstance(raw_commands, list) or len(raw_commands) > 50:
        raise ApiError("INVALID_DRAFT", "命令步骤最多 50 项", status_code=422)
    for index, item in enumerate(raw_commands):
        if not isinstance(item, dict):
            raise ApiError("INVALID_DRAFT", f"命令步骤 [{index}] 需要对象", status_code=422)
        command = str(item.get("command") or "").strip()
        if not command or len(command) > 8000 or "\x00" in command:
            raise ApiError("INVALID_DRAFT", f"命令步骤 [{index}] 需要有效命令", status_code=422)
        step_run_as = str(item.get("run_as") or "guest")
        if step_run_as not in RUN_AS:
            raise ApiError("INVALID_DRAFT", f"命令步骤 [{index}] 执行身份无效", status_code=422)
        step_timeout = item.get("timeout_seconds", 600)
        if type(step_timeout) is not int or not 1 <= step_timeout <= 7200:
            raise ApiError("INVALID_DRAFT", f"命令步骤 [{index}] 超时无效", status_code=422)
        expected = item.get("expected_exit_code", 0)
        if type(expected) is not int or not 0 <= expected <= 255:
            raise ApiError("INVALID_DRAFT", f"命令步骤 [{index}] 预期退出码无效", status_code=422)
        commands.append({
            "name": str(item.get("name") or f"步骤 {index + 1}").strip()[:128],
            "command": command,
            "cwd": validate_relative_subpath(str(item.get("cwd") or ""), f"commands[{index}].cwd"),
            "run_as": step_run_as,
            "timeout_seconds": step_timeout,
            "expected_exit_code": expected,
            "required": bool(item.get("required", True)),
        })
    normalized["commands"] = commands
    variables = draft.get("variables") or {}
    if not isinstance(variables, dict) or len(variables) > 50:
        raise ApiError("INVALID_DRAFT", "变量需要最多 50 项的对象", status_code=422)
    clean_vars: dict[str, str] = {}
    for key, value in variables.items():
        if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", key)
                or not isinstance(value, str) or len(value) > 2000 or "\x00" in value):
            raise ApiError("INVALID_DRAFT", "变量需要有效的环境变量名和文本值", status_code=422)
        clean_vars[key] = value
    normalized["variables"] = clean_vars
    normalized["checks"] = normalize_check_specs(draft["checks"]) if draft.get("checks") not in (None, []) else None
    normalized["service"] = re.sub(r"[^A-Za-z0-9_.@-]", "", str(draft.get("service") or ""))[:120]
    ttl = draft.get("ttl_hours", DEFAULT_TTL_HOURS)
    if type(ttl) is not int or not 1 <= ttl <= 720:
        raise ApiError("INVALID_DRAFT", "环境有效期需为 1–720 小时整数", status_code=422)
    normalized["ttl_hours"] = ttl
    return normalized


# --- 真实事实读取 ----------------------------------------------------------
def snapshot_facts(session: Session, snapshot_id: int) -> list[EnvironmentFact]:
    return list(session.scalars(select(EnvironmentFact).where(EnvironmentFact.snapshot_id == snapshot_id)).all())


def fact_map(facts: list[EnvironmentFact]) -> dict[str, EnvironmentFact]:
    return {f.fact_key: f for f in facts if not f.subject_id and f.scope in {"host", ""}}


def facts_summary(facts: list[EnvironmentFact]) -> dict[str, Any]:
    index = fact_map(facts)
    key_facts: dict[str, dict[str, Any]] = {}
    for key in KEY_FACT_KEYS:
        fact = index.get(key)
        if fact is None:
            key_facts[key] = {"value": None, "status": "NOT_COLLECTED"}
        elif fact.status == "COLLECTED":
            key_facts[key] = {"value": fact.value, "status": fact.status}
        else:
            key_facts[key] = {"value": None, "status": fact.status}
    return key_facts


def _fact_value(index: dict[str, EnvironmentFact], key: str) -> Any:
    fact = index.get(key)
    if fact is not None and fact.status == "COLLECTED":
        return fact.value
    return None


def artifact_architectures(artifact: Artifact) -> list[str]:
    analysis = artifact.analysis or {}
    values = analysis.get("architectures") or []
    if not values and artifact.arch:
        values = [artifact.arch]
    return sorted({normalize_arch(value) for value in values if value})


# --- 候选规则/检查/清单 ----------------------------------------------------
def candidate_contract_rules(
    facts: list[EnvironmentFact], artifacts: list[Artifact], deploy_mode: str,
) -> list[dict[str, Any]]:
    index = fact_map(facts)
    target_arch = normalize_arch(str(_fact_value(index, "cpu.arch") or ""))
    os_id = str(_fact_value(index, "os.id") or "")
    glibc = str(_fact_value(index, "lib.glibc") or "")
    kinds = {artifact.kind for artifact in artifacts}
    rules: list[dict[str, Any]] = []
    arch_specific = [artifact for artifact in artifacts
                     if artifact.kind in ARCH_SPECIFIC_KINDS or artifact_architectures(artifact)]
    if target_arch and arch_specific:
        rules.append({
            "id": "candidate-arch", "title": "交付物架构与客户目标 CPU 架构一致", "fact_key": "cpu.arch",
            "operator": "eq", "expected": target_arch, "severity": "blocker", "fidelity": "EXACT",
            "rationale": "交付物分析得到的架构必须与客户主机一致，否则无法直接运行",
            "remediation": "提供目标架构的交付文件，或改用跨架构诊断范围（不等同实机认证）",
        })
    if "deb" in kinds:
        rules.append({
            "id": "candidate-pkg-deb", "title": "目标环境支持 DEB 包安装", "fact_key": "os.package_manager",
            "operator": "regex", "expected": "(?i)(dpkg|apt)", "severity": "blocker", "fidelity": "EXACT",
            "rationale": "交付包含 .deb 包，需要 dpkg/apt 生态",
            "remediation": "改用目标发行版对应的 RPM/脚本交付，或提供同生态目标环境",
        })
    if "rpm" in kinds:
        rules.append({
            "id": "candidate-pkg-rpm", "title": "目标环境支持 RPM 包安装", "fact_key": "os.package_manager",
            "operator": "regex", "expected": "(?i)rpm", "severity": "blocker", "fidelity": "EXACT",
            "rationale": "交付包含 .rpm 包，需要 rpm 生态",
            "remediation": "改用目标发行版对应的 DEB/脚本交付，或提供同生态目标环境",
        })
    native_pkg = bool(kinds & {"deb", "rpm"})
    if os_id:
        rules.append({
            "id": "candidate-os", "title": "Guest 操作系统与客户目标一致", "fact_key": "os.id",
            "operator": "eq", "expected": os_id, "severity": "blocker" if native_pkg else "warn", "fidelity": "EXACT",
            "rationale": "客户环境画像中的发行版作为候选基础约束" + ("（原生包依赖发行版生态）" if native_pkg else ""),
            "remediation": "为目标发行版准备合法镜像；不能以其它发行版镜像冒充目标环境",
        })
    if glibc and any(artifact.kind in {"binary", "deb", "rpm"} for artifact in artifacts):
        rules.append({
            "id": "candidate-glibc", "title": "Guest glibc 与客户目标一致", "fact_key": "lib.glibc",
            "operator": "eq", "expected": glibc, "severity": "warn", "fidelity": "EXACT",
            "rationale": "原生二进制/包对 glibc ABI 敏感；客户 glibc 版本作为候选参考",
            "remediation": "安装缺失运行库或使用与目标 glibc 匹配的构建产物",
        })
    return rules


def rule_provenance(
    rules: list[dict[str, Any]],
    facts: list[EnvironmentFact] | None = None,
    artifacts: list[Artifact] | None = None,
    *,
    source: str = "candidate",
) -> list[dict[str, Any]]:
    """规则来源/适用范围/置信度元数据（与 JSON Schema 约束的 rule.scope 分离，规则字典保持兼容）。"""
    facts = facts or []
    artifacts = artifacts or []
    timestamps = [f.collected_at for f in facts if getattr(f, "collected_at", None) is not None]
    collected_at = max(timestamps).isoformat() if timestamps else None
    kinds = {artifact.kind for artifact in artifacts}
    native_pkg = bool(kinds & {"deb", "rpm"})
    rows: list[dict[str, Any]] = []
    for rule in rules:
        rid = str(rule.get("id") or "")
        severity = rule.get("severity", "warn")
        required = bool(rule.get("required", severity == "blocker"))
        if source != "candidate":
            rows.append({
                "rule_id": rid,
                "source": "existing_contract",
                "scope": rule.get("scope") or "contract_declared",
                "required": required,
                "confidence": 0.9 if severity == "blocker" else 0.7,
                "collected_at": None,
                "basis": "已发布契约规则（来源以契约发布版本为准）",
            })
            continue
        if rid == "candidate-arch":
            entry = {
                "rule_id": rid, "source": "artifact_analysis+customer_profile",
                "scope": "delivery_target_compatibility", "required": True, "confidence": 0.98,
                "basis": "交付制品分析架构与客户目标 CPU 架构的交付兼容性约束，不代表软件声明依赖客户 CPU",
            }
        elif rid in {"candidate-pkg-deb", "candidate-pkg-rpm"}:
            entry = {
                "rule_id": rid, "source": "artifact_analysis", "scope": "software_declared_runtime",
                "required": required, "confidence": 0.95,
                "basis": "软件交付包格式本身要求目标包管理器生态（deb→dpkg/apt、rpm→rpm）",
            }
        elif rid == "candidate-os":
            entry = {
                "rule_id": rid,
                "source": "artifact_analysis+customer_profile" if native_pkg else "customer_profile",
                "scope": "software_declared_runtime" if native_pkg else "reproduction_target_consistency",
                "required": required, "confidence": 0.85 if native_pkg else 0.65,
                "basis": (
                    "原生 deb/rpm 包依赖发行版包生态，客户发行版作为目标环境生态约束"
                    if native_pkg
                    else "来自客户环境画像的复现目标一致性参考（非软件声明最低 OS 要求），不反推为软件硬依赖"
                ),
            }
        elif rid == "candidate-glibc":
            entry = {
                "rule_id": rid, "source": "customer_profile", "scope": "customer_profile_reference",
                "required": required, "confidence": 0.6,
                "basis": "客户环境 glibc 实测值仅作 ABI 兼容参考；未经 ELF 符号版本证明的最低需求不从客户值反推",
            }
        else:
            entry = {
                "rule_id": rid, "source": "rule_engine_builtin", "scope": "software_declared_runtime",
                "required": required, "confidence": 0.7, "basis": "内置候选规则生成器",
            }
        entry["collected_at"] = collected_at
        rows.append(entry)
    return rows


def confirm_rule_list(rules: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    errors = validate_rules(rules)
    return rules, errors


def parse_compose_ports(compose_artifact: Artifact | None) -> list[dict[str, Any]]:
    """从 Compose 分析结果提取发布到 Guest 的端口候选（推荐值，不自动暴露）。"""
    if compose_artifact is None:
        return []
    details = (compose_artifact.analysis or {}).get("details") or {}
    ports: list[dict[str, Any]] = []
    seen: set[int] = set()
    for raw in details.get("ports") or []:
        text = str(raw)
        service, _, mapping = text.partition(":")
        if not mapping:
            continue
        mapping = mapping.split("/", 1)[0]
        pieces = mapping.split(":")
        host_port = pieces[-2] if len(pieces) >= 2 else pieces[-1]
        if "-" in host_port:
            host_port = host_port.split("-", 1)[0]
        if not host_port.isdigit():
            continue
        port = int(host_port)
        if not 1 <= port <= 65535 or port in seen or port in DENIED_ENDPOINT_PORTS:
            continue
        seen.add(port)
        ports.append({"name": f"{service} ({port})", "protocol": "http", "port": port, "path": "/",
                      "guest_host": "127.0.0.1", "source": "compose"})
    return ports


def _script_rank(path: str) -> tuple[int, str]:
    base = posixpath.basename(path).lower()
    if re.match(r"(install|setup|deploy|bootstrap)[^/]*\.(sh|bash)$", base):
        return (0, path)
    if base.endswith((".sh", ".bash")):
        return (1, path)
    if re.match(r"(start|run|entrypoint)[^/]*\.(sh|py|bash)$", base):
        return (2, path)
    return (3, path)


def discover_bundle_paths(session: Session, bundle: DeliveryBundle | None) -> dict[str, list[dict[str, Any]]]:
    if bundle is None:
        return {"compose": [], "scripts": [], "env": []}
    pairs = bundle_artifacts(session, bundle)
    compose, scripts, env = [], [], []
    for artifact, item in pairs:
        path = item["logical_path"]
        role = item.get("role") or infer_role(artifact.kind, path)
        lower = path.lower()
        entry = {"artifact_id": artifact.id, "logical_path": path, "role": role, "kind": artifact.kind, "name": artifact.name,
                 "sha256": artifact.sha256, "size_bytes": artifact.size_bytes}
        if role == "compose" or artifact.kind == "compose" or lower.endswith(("compose.yml", "compose.yaml", "docker-compose.yml", "docker-compose.yaml")):
            compose.append(entry)
        if role == "script" or artifact.kind == "script" or lower.endswith((".sh", ".py", ".bash")):
            scripts.append(entry)
        if role == "env" or lower.endswith((".env", ".env.example")) or posixpath.basename(lower).startswith(".env"):
            env.append(entry)
    compose.sort(key=lambda row: (posixpath.dirname(row["logical_path"]) != "", row["logical_path"]))
    scripts.sort(key=lambda row: _script_rank(row["logical_path"]))
    return {"compose": compose, "scripts": scripts, "env": env}


def candidate_checks(draft: dict[str, Any], *, service: str = "") -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for ep in draft.get("entrypoints") or []:
        name = ep.get("name") or str(ep["port"])
        checks.append({"name": f"端口 {name} 监听", "type": "port", "port": ep["port"], "required": True})
        if ep.get("protocol", "http") == "http":
            path = ep.get("path") or "/"
            checks.append({"name": f"HTTP {name} 响应", "type": "http", "url": f"http://127.0.0.1:{ep['port']}{path}",
                           "status": 200, "timeout_seconds": 10, "required": True})
    if draft.get("deploy_mode") == "script" and (service or draft.get("service")):
        checks.append({"name": f"系统服务 {service or draft.get('service')}", "type": "systemd",
                       "service": service or draft.get("service"), "required": True})
    if draft.get("deploy_mode") in {"docker_compose", "script", "commands"}:
        checks.append({"name": "Guest 磁盘余量", "type": "disk", "min_free_mb": 128, "required": True})
    return checks


def candidate_checklist(draft: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for index, ep in enumerate(draft.get("entrypoints") or []):
        name = ep.get("name") or f"端口 {ep['port']}"
        items.append({
            "id": f"app-{index + 1}",
            "title": f"{name} 业务入口可用",
            "procedure": f"通过任务工作区的应用入口打开 {name}（Guest 端口 {ep['port']}，路径 {ep.get('path') or '/'}），完成一次真实业务操作。",
            "expected": "应用页面可打开、可登录或进入业务页面，实际操作得到预期响应。",
            "required": True,
            "evidence_required": False,
        })
    mode = draft.get("deploy_mode")
    if mode == "docker_compose":
        items.append({
            "id": "containers", "title": "Compose 服务容器运行正常",
            "procedure": "核对部署日志中容器状态，确认 web/api/db 等声明服务均为运行或健康状态。",
            "expected": "Compose 服务全部处于运行或健康状态，无反复重启。", "required": True, "evidence_required": False,
        })
    elif mode in {"script", "commands"}:
        items.append({
            "id": "install-step", "title": "安装与启动步骤成功",
            "procedure": "核对安装步骤退出码与启动检查结果，确认声明的服务或进程在运行。",
            "expected": "安装/启动步骤实际退出码符合预期，服务进程或端口可用。", "required": True, "evidence_required": False,
        })
    items.append({
        "id": "business-data", "title": "业务写入与刷新读回",
        "procedure": "在应用中写入一条可识别的测试记录，刷新页面或重新查询，确认数据被真实保存。",
        "expected": "刷新后仍能读回刚写入的记录，数据持久化正常。", "required": True, "evidence_required": False,
    })
    items.append({
        "id": "deploy-evidence", "title": "环境差异与部署证据核对",
        "procedure": "查看环境复现差异、部署步骤日志与自动检查结果，确认无未处理的关键阻断。",
        "expected": "关键事实已复核，自动检查通过，不存在未解决的阻断项。", "required": True, "evidence_required": False,
    })
    return items


# --- 部署方案（复用 DeploymentRecipe）--------------------------------------
def find_bundle_entry(bundle_pairs: list[tuple[Artifact, dict[str, Any]]], logical_path: str) -> Artifact | None:
    if not logical_path:
        return None
    for artifact, item in bundle_pairs:
        if item["logical_path"] == logical_path:
            return artifact
    return None


def primary_artifact(deploy_mode: str, draft: dict[str, Any], bundle_pairs: list[tuple[Artifact, dict[str, Any]]]) -> Artifact | None:
    if deploy_mode == "docker_compose":
        compose = find_bundle_entry(bundle_pairs, draft.get("compose_file") or "")
        if compose is not None:
            return compose
    if deploy_mode == "commands":
        # 命令模式主证据文件优先取脚本/入口脚本（解释器脚本不属 ELF 二进制，避免误挑无架构元数据的 .py helper）
        if draft.get("script_path"):
            declared_script = find_bundle_entry(bundle_pairs, draft.get("script_path") or "")
            if declared_script is not None:
                return declared_script
        for artifact, _ in bundle_pairs:
            if artifact.kind == "script":
                return artifact
    if deploy_mode == "script":
        script = find_bundle_entry(bundle_pairs, draft.get("script_path") or "")
        if script is not None:
            return script
    for kind in ("docker-archive", "oci-image", "deb", "rpm", "binary", "script", "compose"):
        for artifact, _ in bundle_pairs:
            if artifact.kind == kind:
                return artifact
    return bundle_pairs[0][0] if bundle_pairs else None


def build_recipe_spec(
    draft: dict[str, Any], bundle_pairs: list[tuple[Artifact, dict[str, Any]]], checks: list[dict[str, Any]],
) -> tuple[str, dict[str, Any]] | None:
    """把用户确认的最小字段转换成现有 DeploymentRecipe(mode, spec)。"""
    mode = draft.get("deploy_mode")
    if mode == "manual":
        return None
    compose_entry = None
    script_entry = None
    if mode == "docker_compose":
        compose_entry = find_bundle_entry(bundle_pairs, draft.get("compose_file") or "")
        if compose_entry is None:
            raise ApiError("COMPOSE_FILE_MISSING", "交付包中找不到所选 compose 文件", status_code=409)
        if compose_entry.kind != "compose" and not (compose_entry.analysis or {}).get("details", {}).get("services"):
            raise ApiError("INVALID_RECIPE", "所选文件不是可解析的 Compose 文件", status_code=422)
        env_file = draft.get("env_file") or ""
        if env_file and find_bundle_entry(bundle_pairs, env_file) is None:
            raise ApiError("ENV_FILE_MISSING", "交付包中找不到所选环境变量文件", status_code=409)
        compose_logical = draft.get("compose_file") or "compose.yaml"
        work_rel = posixpath.dirname(compose_logical) or ""
        compose_name = posixpath.basename(compose_logical)
        env_rel = ""
        if env_file:
            base_dir = posixpath.join("/opt/vvp-app", work_rel) if work_rel else "/opt/vvp-app"
            env_abs = posixpath.join("/opt/vvp-app", env_file)
            env_rel = posixpath.relpath(env_abs, base_dir)
        spec: dict[str, Any] = {
            "install_strategy": "compose",
            "offline_only": True,
            "bundle_layout": True,
            "remote_dir": "/opt/vvp-app",
            "work_dir": work_rel,
            "compose_file": compose_name,
            "env_file": env_rel,
            "project_name": draft.get("compose_project_name") or "",
            "artifact_path": f"/opt/vvp-app/{compose_logical}",
            "variables": draft.get("variables") or {},
            "steps": [],
            "checks": checks,
            "settle_seconds": 5,
            "observe_seconds": 5,
            "ready_timeout_seconds": 60,
            "check_interval_seconds": 2,
            "expected_environment_changes": ["container.docker.version"],
        }
        assets_dir = Path(get_settings().runtime_assets_dir)
        if (assets_dir / "docker-27.5.1.tgz").is_file() and (assets_dir / "docker-compose-linux-x86_64").is_file():
            spec["assets"] = ["docker-27.5.1.tgz", "docker-compose-linux-x86_64"]
            spec["install_docker"] = DOCKER_OFFLINE_INSTALL
        return "docker", spec
    if mode == "script":
        script_entry = find_bundle_entry(bundle_pairs, draft.get("script_path") or "")
        if script_entry is None:
            raise ApiError("SCRIPT_MISSING", "交付包中找不到所选脚本文件", status_code=409)
        workdir = "/opt/vvp-app"
        if draft.get("script_cwd"):
            workdir = f"/opt/vvp-app/{draft['script_cwd']}"
        script_path = f"/opt/vvp-app/{draft['script_path']}"
        interpreter = draft.get("interpreter") or "bash"
        try:
            arg_list = shlex.split(draft.get("script_args") or "")
        except ValueError as exc:
            raise ApiError("INVALID_RECIPE", f"脚本参数引号无效：{exc}", status_code=422) from exc
        if interpreter == "direct":
            command = f"chmod +x {shlex.quote(script_path)} && {shlex.join([script_path, *arg_list])}"
        else:
            command = shlex.join([interpreter, script_path, *arg_list])
        step = {
            "name": f"运行安装脚本 {posixpath.basename(draft['script_path'])}",
            "command": f"cd {shlex.quote(workdir)} && {command}",
            "timeout_seconds": draft.get("script_timeout_seconds") or 1800,
            "run_as": draft.get("script_run_as") or "guest",
            "expected_exit_code": 0,
            "required": True,
        }
        spec = {
            "install_strategy": "script",
            "offline_only": True,
            "bundle_layout": True,
            "remote_dir": "/opt/vvp-app",
            "artifact_path": script_path,
            "variables": draft.get("variables") or {},
            "steps": [step],
            "checks": checks,
            "settle_seconds": 5,
            "observe_seconds": 5,
            "ready_timeout_seconds": 60,
            "check_interval_seconds": 2,
        }
        # 脚本自管 Docker：平台只准备 Guest Docker 运行时，不执行镜像加载/Compose 启动（由脚本唯一执行）。
        if any(artifact.kind in {"docker-archive", "oci-image"} for artifact, _ in bundle_pairs):
            assets_dir = Path(get_settings().runtime_assets_dir)
            if (assets_dir / "docker-27.5.1.tgz").is_file() and (assets_dir / "docker-compose-linux-x86_64").is_file():
                spec["assets"] = ["docker-27.5.1.tgz", "docker-compose-linux-x86_64"]
                spec["install_docker"] = DOCKER_OFFLINE_INSTALL
                spec["ensure_docker"] = True
                spec["expected_environment_changes"] = ["container.docker.version"]
        return "native", spec
    if mode == "commands":
        raw_commands = draft.get("commands") or []
        if not raw_commands:
            raise ApiError("COMMANDS_MISSING", "命令模式至少需要一条命令步骤", status_code=409)
        steps = []
        for index, command in enumerate(raw_commands):
            text = command["command"]
            if command.get("cwd"):
                text = f"cd {shlex.quote('/opt/vvp-app/' + command['cwd'])} && {text}"
            steps.append({
                "name": command["name"], "command": text, "timeout_seconds": command["timeout_seconds"],
                "run_as": command["run_as"], "expected_exit_code": command["expected_exit_code"],
                "required": command["required"],
            })
        spec = {
            "install_strategy": "commands",
            "offline_only": True,
            "bundle_layout": True,
            "remote_dir": "/opt/vvp-app",
            "variables": draft.get("variables") or {},
            "steps": steps,
            "checks": checks,
            "settle_seconds": 5,
            "observe_seconds": 5,
            "ready_timeout_seconds": 60,
            "check_interval_seconds": 2,
        }
        return "native", spec
    raise ApiError("DEPLOY_MODE_MISSING", "请选择安装方式", status_code=409)


def validate_generated_spec(mode: str, spec: dict[str, Any]) -> None:
    from app.api.products import validate_recipe_spec

    validate_recipe_spec(spec, mode)


# --- 就绪检查 --------------------------------------------------------------
def _item(key: str, label: str, status: str, detail: str = "", action: str = "", extra: dict | None = None) -> dict[str, Any]:
    return {"key": key, "label": label, "status": status, "detail": detail, "action": action, **(extra or {})}


def _blocker(code: str, message: str, *, action: str = "", detail: dict | None = None) -> dict[str, Any]:
    return {"code": code, "message": message, "action": action or ACTION_BY_BLOCKER.get(code, ""), "detail": detail or {}}


def _reason_blockers(reasons: list[str], run_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    blockers: list[dict[str, Any]] = []
    mapping = [
        ("NO_OS_IMAGE", "image_missing", "缺少可用的系统镜像", "admin_images"),
        ("IMAGE_NOT_REGISTERED_ON_NODE", "image_missing", "执行节点未登记目标系统镜像", "admin_images"),
        ("OS_IMAGE_OS_MISMATCH", "image_missing", "已登记镜像与客户操作系统不匹配，需准备目标系统合法镜像", "admin_images"),
        ("OS_IMAGE_RELEASE_MISMATCH", "image_missing", "镜像实测版本与客户目标版本不一致，需准备对应版本镜像", "admin_images"),
        ("NO_SINGLE_COMPATIBLE_NODE", "node_unavailable", "没有同时满足架构、镜像证明和资源限制的执行节点", "admin_nodes"),
        ("NO_EXECUTION_BACKEND", "node_unavailable", "缺少可用执行节点/KVM 能力", "admin_nodes"),
        ("CPU_BASELINE_NOT_REPRODUCIBLE", "cpu_baseline_unsupported", "执行节点无法复现客户 CPU 基线，需要人工复核范围", "needs_review"),
    ]
    for reason in reasons:
        matched = False
        for prefix, code, message, action in mapping:
            if reason == prefix or reason.startswith(prefix + ":"):
                blockers.append(_blocker(code, message, action=action, detail={"reason": reason}))
                matched = True
                break
        if matched:
            continue
        item = next((row for row in run_items if row.get("rule_id") == reason), None)
        if item is not None:
            result = item.get("result")
            code = "precheck_blocked" if result == "FAIL" else "contract_rule_unverified"
            message = f"{item.get('title') or reason}：{item.get('reason') or item.get('remediation') or result}"
            blockers.append(_blocker(code, message, detail={"rule_id": reason, "result": result}))
        else:
            blockers.append(_blocker("precheck_blocked", f"复现计划仍存在阻断项：{reason}", detail={"reason": reason}))
    # 去重
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for blocker in blockers:
        unique.setdefault((blocker["code"], blocker["message"]), blocker)
    return list(unique.values())


def _dry_plan(
    session: Session, project_id: int, snapshot: EnvironmentSnapshot, version: ProductVersion,
    contract_rules: list[dict[str, Any]], primary: Artifact | None, created_by: int | None,
) -> dict[str, Any]:
    """在保存点内执行真实兼容性引擎与复现计划，返回摘要后回滚，不留下临时记录。"""
    savepoint = session.begin_nested()
    result: dict[str, Any]
    try:
        contract = DeploymentContractVersion(
            project_id=project_id, product_version_id=version.id, version=0, state="draft",
            rules=contract_rules, content_sha256="", created_by=created_by,
        )
        session.add(contract)
        session.flush()
        run = run_compatibility(
            session, project_id=project_id, snapshot=snapshot, contract=contract, artifact=primary,
            product_version=version, created_by=created_by,
        )
        conclusion = run.summary.get("conclusion", "UNKNOWN")
        items = [
            {"rule_id": item.rule_id, "title": item.title, "result": item.result, "severity": item.severity,
             "expected": item.expected, "actual": item.actual, "reason": item.reason, "remediation": item.remediation}
            for item in run.items
        ]
        if conclusion == "BLOCKED":
            result = {"conclusion": conclusion, "items": items, "plan": None}
        else:
            plan = build_plan(session, project_id=project_id, run=run, snapshot=snapshot,
                              product_version=version, created_by=created_by)
            reasons = sorted({reason for reason in (plan.plan or {}).get("blocking_reasons", [])} |
                             {item["rule_id"] for item in (plan.items or [])
                              if item.get("severity") == "blocker" and item.get("result") == "UNVERIFIED" and item.get("rule_id")})
            result = {
                "conclusion": conclusion,
                "items": items,
                "plan": {
                    "route": plan.route,
                    "state": "DRAFT_MANUAL_REVIEW" if reasons else plan.state,
                    "backend": (plan.plan or {}).get("backend", ""),
                    "target_arch": (plan.plan or {}).get("target_arch", ""),
                    "target_os": (plan.plan or {}).get("target_os", {}),
                    "selected_node_id": (plan.plan or {}).get("selected_node_id"),
                    "selected_template_id": (plan.plan or {}).get("selected_template_id"),
                    "compatible_node_ids": (plan.plan or {}).get("compatible_node_ids", []),
                    "template_candidates": (plan.plan or {}).get("template_candidates", []),
                    "node_candidates": (plan.plan or {}).get("node_candidates", []),
                    "image": (plan.plan or {}).get("image"),
                    "cpu": (plan.plan or {}).get("cpu", {}),
                    "deviations": (plan.plan or {}).get("deviations", []),
                    "blocking_reasons": reasons,
                    "environment_spec": (plan.plan or {}).get("environment_spec", {}),
                },
            }
    except ApiError as exc:
        result = {"conclusion": "ERROR", "items": [], "plan": None, "error": {"code": exc.error_code, "message": exc.message}}
    finally:
        savepoint.rollback()
    session.expire_all()
    return result


def build_preflight(session: Session, project_id: int, task: ValidationTask, user_id: int | None = None) -> dict[str, Any]:
    draft = validate_draft(task.draft or {}) if task.draft else empty_draft()
    diagnostic = bool(draft.get("diagnostic")) or task.mode == "explore"
    if diagnostic:
        draft["diagnostic"] = True
    blockers: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []

    # 平台就绪
    nodes = list(session.scalars(select(ExecutionNode).where(ExecutionNode.enabled.is_(True))).all())
    online = [node for node in nodes if node.status == "ONLINE"]
    images = list(session.scalars(select(OSImage).where((OSImage.project_id == project_id) | (OSImage.project_id.is_(None)))).all())
    verified_images = [image for image in images if image.verified]
    templates = list(session.scalars(select(SandboxTemplate).where(
        SandboxTemplate.project_id == project_id)).all())
    platform = {
        "online_nodes": len(online), "verified_images": len(verified_images), "templates": len(templates),
        "ready": bool(online and verified_images and templates),
    }
    if not platform["ready"]:
        missing = []
        if not online:
            missing.append("在线执行节点")
        if not verified_images:
            missing.append("已实测系统镜像")
        if not templates:
            missing.append("环境模板")
        blockers.append(_blocker("platform_not_ready", f"平台尚未就绪：缺少{'、'.join(missing)}；请联系管理员在系统管理中准备", action="admin_setup"))
        items.append(_item("platform", "平台执行资源", "blocked", f"在线节点 {len(online)} · 已验证镜像 {len(verified_images)} · 模板 {len(templates)}", "admin_setup"))

    # 1. 客户环境
    snapshot: EnvironmentSnapshot | None = None
    facts: list[EnvironmentFact] = []
    env_info: dict[str, Any] = {"snapshot_id": None, "diagnostic": draft.get("diagnostic", False)}
    if draft.get("snapshot_id"):
        snapshot = session.get(EnvironmentSnapshot, draft["snapshot_id"])
        if snapshot is None or snapshot.project_id != project_id:
            blockers.append(_blocker("environment_missing", "所选客户环境快照不存在或不属于当前项目", action="select_environment"))
            items.append(_item("environment", "目标环境", "missing", "快照不存在", "select_environment"))
        else:
            facts = snapshot_facts(session, snapshot.id)
            summary = facts_summary(facts)
            keys = {k: v for k, v in summary.items()}
            env_info = {
                "snapshot_id": snapshot.id, "diagnostic": draft.get("diagnostic", False),
                "alias": snapshot.anonymous_host_alias, "collected_at": snapshot.collected_at.isoformat(),
                "report_id": snapshot.report_id, "origin": snapshot.origin,
                "os": (keys.get("os.id") or {}).get("value") or "", "os_version": (keys.get("os.version_id") or {}).get("value") or "",
                "arch": (keys.get("cpu.arch") or {}).get("value") or "", "kernel": (keys.get("os.kernel_release") or {}).get("value") or "",
                "cpu_baseline": (keys.get("cpu.baseline_candidate") or {}).get("value") or "",
                "key_facts": keys,
            }
            missing_facts = [k for k in ("cpu.arch", "os.id", "os.version_id") if (keys.get(k) or {}).get("status") != "COLLECTED"]
            if missing_facts:
                blockers.append(_blocker("environment_missing", f"客户环境画像缺少关键事实：{'、'.join(missing_facts)}；无法可靠推荐环境", action="select_environment"))
                items.append(_item("environment", "目标环境", "blocked", f"缺少关键事实：{'、'.join(missing_facts)}", "select_environment"))
            elif snapshot.origin != "customer":
                blockers.append(_blocker("environment_missing", "所选快照不是客户环境采集报告，请重新导入客户报告", action="select_environment"))
            else:
                items.append(_item("environment", "目标环境", "ready",
                                   f"{env_info['os']} {env_info['os_version']} · {env_info['arch']} · 采集于 {snapshot.collected_at.isoformat()[:19]}"))
    elif diagnostic:
        env_info = {"snapshot_id": None, "diagnostic": True}
        items.append(_item("environment", "目标环境", "needs_review", "诊断模式：未绑定客户环境画像，不能签发正式结论", "confirm_diagnostic"))
    else:
        blockers.append(_blocker("environment_missing", "请选择客户环境画像或导入采集报告", action="select_environment"))
        items.append(_item("environment", "目标环境", "missing", "尚未选择客户环境", "select_environment"))

    # 2. 软件交付
    bundle: DeliveryBundle | None = None
    pairs: list[tuple[Artifact, dict[str, Any]]] = []
    artifacts: list[Artifact] = []
    bundle_info: dict[str, Any] = {"bundle_id": None, "files": [], "manifest_sha256": "", "state": "", "total_bytes": 0}
    if draft.get("bundle_id"):
        try:
            bundle = resolve_bundle(session, project_id, draft["bundle_id"])
            pairs = bundle_artifacts(session, bundle)
            artifacts = [artifact for artifact, _ in pairs]
            bundle_info = {
                "bundle_id": bundle.id, "name": bundle.name, "version": bundle.version, "state": bundle.state,
                "manifest_sha256": bundle.manifest_sha256 if bundle.state == "published" else "",
                "total_bytes": sum(int(item.get("size_bytes") or 0) for item in bundle.files or []),
                "files": [{
                    "artifact_id": artifact.id, "logical_path": item["logical_path"], "role": item.get("role"),
                    "kind": artifact.kind, "name": artifact.name, "sha256": artifact.sha256, "size_bytes": artifact.size_bytes,
                    "arch": artifact.arch, "architectures": artifact_architectures(artifact),
                    "analysis_status": (artifact.analysis or {}).get("status", ""),
                    "analysis_errors": (artifact.analysis or {}).get("errors", [])[:5],
                } for artifact, item in pairs],
                "deploy_hints": discover_bundle_paths(session, bundle),
            }
            if not pairs:
                blockers.append(_blocker("bundle_incomplete", "交付包没有文件", action="complete_bundle"))
                items.append(_item("bundle", "软件交付", "missing", "交付包为空", "import_bundle"))
            elif bundle.product_version_id is None:
                blockers.append(_blocker("bundle_incomplete", "交付包尚未绑定产品与版本；请填写产品名称与版本后重试", action="complete_bundle"))
                items.append(_item("bundle", "软件交付", "needs_review", "交付包尚未绑定产品与版本", "complete_bundle"))
            else:
                problems = []
                for artifact, item in pairs:
                    analysis = artifact.analysis or {}
                    if (analysis.get("safety") or {}).get("safe_to_deploy") is False:
                        problems.append(f"{item['logical_path']} 未通过归档安全检查")
                    elif analysis.get("status") == "UNVERIFIED" and artifact.kind in {"docker-archive", "oci-image", "tar", "offline-bundle", "rpm", "deb", "compose"}:
                        problems.append(f"{item['logical_path']} 分析未通过")
                    elif artifact.state not in {"READY", "ANALYZED_WITH_WARNINGS"}:
                        problems.append(f"{item['logical_path']} 尚未分析完成")
                if problems:
                    blockers.append(_blocker("bundle_unsafe", "交付包存在问题：" + "；".join(problems[:4]), action="fix_bundle", detail={"problems": problems}))
                    items.append(_item("bundle", "软件交付", "blocked", "；".join(problems[:4]), "fix_bundle"))
                elif bundle.state == "draft":
                    items.append(_item("bundle", "软件交付", "needs_review",
                                       f"{bundle.name} · {len(pairs)} 个文件（草稿，共 {bundle_info['total_bytes']} 字节；确认时冻结摘要）", "review_bundle"))
                else:
                    items.append(_item("bundle", "软件交付", "ready",
                                       f"{bundle.name} v{bundle.version} · {len(pairs)} 个文件 · manifest {bundle.manifest_sha256[:16]}…"))
        except ApiError as exc:
            blockers.append(_blocker("bundle_incomplete", exc.message, action="complete_bundle"))
            items.append(_item("bundle", "软件交付", "blocked", exc.message, "complete_bundle"))
    else:
        blockers.append(_blocker("bundle_missing", "请导入交付包或选择已有已发布交付版本", action="import_bundle"))
        items.append(_item("bundle", "软件交付", "missing", "尚未导入交付包", "import_bundle"))

    # 3. 安装方式与部署方案
    hints = bundle_info.get("deploy_hints") or {"compose": [], "scripts": [], "env": []}
    selected_recipe: DeploymentRecipe | None = None
    if draft.get("recipe_id"):
        candidate_recipe = session.get(DeploymentRecipe, draft["recipe_id"])
        recipe_problem = ""
        if candidate_recipe is None or candidate_recipe.project_id != project_id:
            recipe_problem = "所选部署方案不存在或不属于当前项目"
        elif candidate_recipe.state != "published":
            recipe_problem = "所选部署方案仍是草稿，需工程师审阅并发布后才能在干净 Guest 重放"
        elif bundle is not None and bundle.product_version_id and candidate_recipe.product_version_id != bundle.product_version_id:
            recipe_problem = "所选部署方案与交付包的产品版本不一致"
        if recipe_problem:
            blockers.append(_blocker("recipe_invalid", recipe_problem, action="fix_deploy_plan"))
            items.append(_item("deploy", "安装方式", "blocked", recipe_problem, "fix_deploy_plan"))
        else:
            selected_recipe = candidate_recipe
    recipe_mode = ""
    recipe_spec: dict[str, Any] | None = None
    effective_checks: list[dict[str, Any]] = []
    if selected_recipe is not None:
        strategy = str((selected_recipe.spec or {}).get("install_strategy") or "")
        if selected_recipe.mode == "docker":
            recipe_derived_mode = "docker_compose"
        elif strategy == "script":
            recipe_derived_mode = "script"
        else:
            recipe_derived_mode = "commands"
    else:
        recipe_derived_mode = ""
    mode = draft.get("deploy_mode") or recipe_derived_mode
    suggestion = ""
    if selected_recipe is not None:
        mode_for_rules = mode
    elif mode == "":
        if hints["compose"]:
            suggestion = "docker_compose"
        elif hints["scripts"]:
            suggestion = "script"
        mode_for_rules = suggestion or "commands"
        items.append(_item("deploy", "安装方式", "needs_review", "尚未选择安装方式" + (f"；根据交付文件建议：{suggestion}" if suggestion else ""), "choose_deploy_mode"))
        blockers.append(_blocker("deploy_mode_missing", "请选择安装方式（使用 Docker Compose / 运行安装脚本或命令 / 手动安装）", action="choose_deploy_mode"))
    else:
        mode_for_rules = mode
    compose_entry = find_bundle_entry(pairs, draft.get("compose_file") or "") if pairs else None
    compose_ports = parse_compose_ports(compose_entry) if compose_entry is not None else []

    if mode:
        try:
            if selected_recipe is not None:
                recipe_mode = selected_recipe.mode
                recipe_spec = copy.deepcopy(selected_recipe.spec or {})
                raw_recipe_checks = recipe_spec.get("checks") or []
                if not isinstance(raw_recipe_checks, list) or not raw_recipe_checks:
                    raise ApiError("CHECKS_MISSING", "已发布部署方案缺少自动检查项；请先在产品页为配方添加检查并发布新版本", status_code=409)
                effective_checks = normalize_check_specs(raw_recipe_checks)
                items.append(_item(
                    "deploy", "安装方式", "ready",
                    f"复用已发布部署方案「{selected_recipe.name}」v{selected_recipe.version}（{recipe_spec.get('install_strategy') or selected_recipe.mode}）；确认时不再生成新方案",
                    "review_deploy"))
            else:
                check_entrypoints = draft.get("entrypoints") or (compose_ports if mode == "docker_compose" else [])
                candidate_checks_list = draft.get("checks") if draft.get("checks") is not None else candidate_checks(
                    {**draft, "deploy_mode": mode, "entrypoints": check_entrypoints}, service=draft.get("service") or "")
                if draft.get("checks") is None and mode in {"docker_compose", "script", "commands"} and not candidate_checks_list:
                    raise ApiError("CHECKS_MISSING", "缺少可自动检查的业务入口或服务；请声明应用端口或 systemd 服务", status_code=409)
                effective_checks = normalize_check_specs(candidate_checks_list) if candidate_checks_list else []
                if mode != "manual" and not effective_checks:
                    raise ApiError("CHECKS_MISSING", "正式部署至少需要一项可执行检查（应用端口/HTTP 或服务）", status_code=409)
                if mode == "docker_compose":
                    for image_artifact, image_item in pairs:
                        if image_artifact.kind in {"docker-archive", "oci-image"}:
                            fmt = ((image_artifact.analysis or {}).get("details") or {}).get("format")
                            if fmt and fmt != "docker-archive":
                                raise ApiError(
                                    "UNSUPPORTED_IMAGE_FORMAT",
                                    f"{image_item['logical_path']} 是 {fmt}，不能直接 docker load；请转换为 docker save 归档或改用手工安装",
                                    status_code=409,
                                )
                built = build_recipe_spec({**draft, "deploy_mode": mode}, pairs, effective_checks)
                if built is not None:
                    recipe_mode, recipe_spec = built
                    validate_generated_spec(recipe_mode, recipe_spec)
                items.append(_item("deploy", "安装方式", "ready",
                                   {
                                       "docker_compose": "使用 Docker Compose（离线加载交付包内镜像）",
                                       "script": f"运行安装脚本 {draft.get('script_path') or ''}",
                                       "commands": f"执行 {len(draft.get('commands') or [])} 条命令步骤",
                                       "manual": "手动安装：确认后进入终端与文件工作区，结果不直接签正式结论",
                                   }[mode], "review_deploy"))
        except ApiError as exc:
            code = exc.error_code
            code_map = {"COMPOSE_FILE_MISSING": "compose_file_missing", "SCRIPT_MISSING": "script_missing",
                        "COMMANDS_MISSING": "commands_missing", "CHECKS_MISSING": "checks_missing",
                        "ENDPOINT_PORT_DENIED": "endpoint_port_denied", "INVALID_ENDPOINT": "endpoint_port_denied",
                        "UNSUPPORTED_IMAGE_FORMAT": "recipe_invalid"}
            blockers.append(_blocker(code_map.get(code, "recipe_invalid"), exc.message, action=code_map.get(code, "fix_deploy_plan")))
            items.append(_item("deploy", "安装方式", "blocked", exc.message, code_map.get(code, "fix_deploy_plan")))

    # 4. 架构与文件约束（逐个交付文件）
    index = fact_map(facts)
    target_arch = normalize_arch(str(_fact_value(index, "cpu.arch") or ""))
    script_managed_docker = mode_for_rules in {"script", "commands"} and bool(
        artifacts) and any(artifact.kind in {"docker-archive", "oci-image"} for artifact in artifacts)
    if (mode_for_rules == "docker_compose" or script_managed_docker) and snapshot is not None:
        docker_fact = index.get("container.docker.present")
        docker_version = index.get("container.docker.version")
        origin_note = ("脚本自管 Docker：平台仅确保 Guest 有 Docker 运行时，镜像加载与 Compose 启动由安装脚本唯一执行"
                       if script_managed_docker else "Compose 离线方案需要目标环境 Docker 运行时")
        if docker_fact is not None and ((docker_fact.status == "COLLECTED" and docker_fact.value is False)
                                        or docker_fact.status == "NOT_PRESENT"):
            blockers.append(_blocker("docker_missing", f"客户目标环境未安装 Docker；{origin_note}", action="provide_docker_runtime"))
            items.append(_item("docker", "Docker 运行时", "blocked", "客户环境未安装 Docker", "provide_docker_runtime"))
        elif docker_fact is not None and docker_fact.status == "COLLECTED":
            version_text = str(docker_version.value) if docker_version is not None and docker_version.status == "COLLECTED" else "版本未采集"
            items.append(_item("docker", "Docker 运行时", "ready", f"客户环境 Docker {version_text}；{origin_note}"))
        else:
            items.append(_item("docker", "Docker 运行时", "needs_review", f"客户环境未确认 Docker 状态；{origin_note}"))
        assets_dir = Path(get_settings().runtime_assets_dir)
        if not ((assets_dir / "docker-27.5.1.tgz").is_file() and (assets_dir / "docker-compose-linux-x86_64").is_file()):
            items.append(_item("docker_assets", "离线 Docker 运行时", "needs_review", "Worker 未提供授权离线 Docker 运行时资产；目标 Guest 必须已内置 Docker", "admin_setup"))
    unverified_facts: list[dict[str, Any]] = []
    if snapshot is not None and target_arch and artifacts:
        for artifact, item in pairs:
            archs = artifact_architectures(artifact)
            logical_path = item.get("logical_path") or artifact.name
            if artifact.kind in ARCH_SPECIFIC_KINDS and archs and target_arch not in archs:
                message = f"{logical_path} 架构 {', '.join(archs)} 与客户目标 {target_arch} 不一致"
                blockers.append(_blocker(
                    "arch_mismatch", message, action="provide_target_artifact",
                    detail={"artifact_id": artifact.id, "architectures": archs, "archs": archs,
                            "target": target_arch, "target_arch": target_arch},
                ))
                items.append(_item("arch", "架构匹配", "blocked", message, "provide_target_artifact"))
            elif archs and target_arch not in archs:
                message = f"交付文件 {logical_path} 架构 {archs} 与客户目标架构 {target_arch} 不一致"
                blockers.append(_blocker(
                    "bundle_artifact_arch_mismatch", message, action="review_bundle_arch",
                    detail={"artifact_id": artifact.id, "archs": archs, "target_arch": target_arch},
                ))
                items.append(_item("arch", "架构匹配", "blocked", message, "review_bundle_arch"))
            elif not archs and (artifact.kind in {"binary", "docker-archive", "oci-image", "rpm", "deb"}
                               or (item.get("role") or "") in {"image", "binary", "package"}):
                unverified_facts.append({
                    "code": "artifact_arch_unverified",
                    "artifact_id": artifact.id,
                    "logical_path": logical_path,
                    "kind": artifact.kind,
                    "reason": "未解析到二进制/镜像/包的架构信息，与目标架构兼容性未确认",
                })
                items.append(_item(
                    "arch_unverified", f"{logical_path} 架构未确认", "needs_review",
                    "未解析到制品架构，需确认与客户目标架构兼容（不静默视为匹配）", "needs_review",
                ))

    # 5. 候选契约规则
    contract_info: dict[str, Any] = {"source": "candidate", "rules": [], "contract_version_id": None, "issues": []}
    contract_rules: list[dict[str, Any]] = []
    contract_id = None if diagnostic else draft.get("contract_version_id")
    if diagnostic:
        contract_info = {"source": "none", "rules": [], "contract_version_id": None, "issues": []}
        items.append(_item("contract", "兼容性规则", "needs_review", "诊断模式：不发布正式契约，结果不能签发正式结论", "confirm_diagnostic"))
    elif contract_id:
        contract = session.get(DeploymentContractVersion, contract_id)
        if contract is None or contract.project_id != project_id or contract.state != "published":
            blockers.append(_blocker("contract_invalid", "所选契约版本不存在或未发布", action="review_contract"))
            items.append(_item("contract", "兼容性规则", "blocked", "契约不存在或未发布", "review_contract"))
        elif bundle is not None and bundle.product_version_id and contract.product_version_id != bundle.product_version_id:
            blockers.append(_blocker("contract_invalid", "契约与交付包的产品版本不一致", action="review_contract"))
            items.append(_item("contract", "兼容性规则", "blocked", "契约与产品版本不一致", "review_contract"))
        else:
            contract_info = {"source": "existing", "contract_version_id": contract.id, "rules": contract.rules,
                             "version": contract.version, "content_sha256": contract.content_sha256, "issues": []}
            items.append(_item("contract", "兼容性规则", "ready", f"使用已发布契约 v{contract.version}（{len(contract.rules)} 条规则）"))
    else:
        candidate = candidate_contract_rules(facts, artifacts, mode_for_rules) if snapshot is not None and artifacts else []
        _, errors = confirm_rule_list(candidate) if candidate else ([], ["缺少客户事实或交付文件，无法生成候选规则"])
        contract_rules = candidate
        contract_info = {"source": "candidate", "rules": candidate, "contract_version_id": None, "issues": errors}
        if errors:
            blockers.append(_blocker("contract_missing", "无法生成候选兼容性规则：" + "；".join(errors[:3]), action="review_contract"))
            items.append(_item("contract", "兼容性规则", "missing", "；".join(errors[:3]), "review_contract"))
        else:
            items.append(_item("contract", "兼容性规则", "needs_review",
                               f"将按候选规则生成 {len(candidate)} 条基础规则（仅来自客户画像与文件分析可证明内容；确认时发布）",
                               "review_contract"))

    # 6. 资源与复现计划预览（只在环境/规则齐备时执行真实引擎）
    plan_info: dict[str, Any] | None = None
    run_info: dict[str, Any] | None = None
    version: ProductVersion | None = None
    if bundle is not None and bundle.product_version_id:
        version = session.get(ProductVersion, bundle.product_version_id)
    if diagnostic:
        # 诊断模式：不发布契约与正式复现计划，只按平台已有模板选择
        if templates:
            items.append(_item("plan", "诊断环境", "needs_review",
                               f"诊断模式将使用平台模板 {templates[0].name}；不支持正式签验", "review_plan"))
        else:
            blockers.append(_blocker("template_missing", "没有可用环境模板", action="admin_templates"))
    elif snapshot is not None and version is not None and (contract_rules or contract_id):
        rules_for_dry = contract_rules
        if contract_id and contract_info.get("rules"):
            rules_for_dry = contract_info["rules"]
        primary = primary_artifact(mode_for_rules, draft, pairs) if pairs else None
        if rules_for_dry and primary is not None:
            dry = _dry_plan(session, project_id, snapshot, version, rules_for_dry, primary, user_id)
            run_info = {"conclusion": dry.get("conclusion"), "items": dry.get("items", []), "error": dry.get("error")}
            plan = dry.get("plan")
            if dry.get("error"):
                blockers.append(_blocker("precheck_blocked", f"兼容性分析未完成：{dry['error']['message']}", action="review_precheck"))
                items.append(_item("precheck", "兼容性预检", "blocked", dry["error"]["message"], "review_precheck"))
            elif dry.get("conclusion") == "BLOCKED":
                failed = [row for row in dry.get("items", []) if row.get("severity") == "blocker" and row.get("result") in {"FAIL", "UNVERIFIED"}]
                detail = "；".join(f"{row.get('title') or row.get('rule_id')}：{row.get('result')}" for row in failed[:4]) or "存在阻断项"
                blockers.append(_blocker("precheck_blocked", f"静态预检阻断：{detail}", action="review_precheck", detail={"items": failed[:10]}))
                items.append(_item("precheck", "兼容性预检", "blocked", detail, "review_precheck"))
            elif plan is not None:
                plan_info = plan
                if plan["blocking_reasons"]:
                    reason_blockers = _reason_blockers(plan["blocking_reasons"], dry.get("items", []))
                    blockers.extend(reason_blockers)
                    for reason_blocker in reason_blockers:
                        items.append(_item("plan", "复现计划", "blocked" if reason_blocker["code"] not in {"contract_rule_unverified", "cpu_baseline_unsupported", "precheck_blocked"} else "needs_review",
                                           reason_blocker["message"], reason_blocker["action"]))
                else:
                    items.append(_item("plan", "复现计划", "ready",
                                       f"路线 {plan['route']} · 后端 {plan['backend'] or '—'} · 节点 #{plan['selected_node_id']} · 镜像 {(plan.get('image') or {}).get('name', '—')}",
                                       "review_plan"))
            if run_info and not items_has_key(items, "precheck") and dry.get("conclusion") in {"PASS", "PASS_WITH_RISK"}:
                risk = dry.get("conclusion") == "PASS_WITH_RISK"
                items.append(_item("precheck", "兼容性预检", "needs_review" if risk else "ready",
                                   "静态预检存在建议项风险，确认时需说明" if risk else "静态预检通过（仅代表预检，不等于部署通过）", "review_precheck"))
    else:
        items.append(_item("plan", "复现计划", "needs_review", "补齐环境、交付版本与规则后生成推荐计划"))

    # 7. 容量估算（展示真实依据，不声称固定倍率）
    estimate = estimate_capacity(pairs, mode_for_rules)
    storage_free = estimate.get("host_free_bytes")
    estimate["platform_storage_free_bytes"] = storage_free
    settings = get_settings()
    host_threshold = max(2 * 1024**3, int(getattr(settings, "disk_alert_free_bytes", 5 * 1024**3) or 0))
    if storage_free is not None and storage_free < host_threshold:
        blockers.append(_blocker(
            "storage_low",
            f"平台存储剩余空间 {round(storage_free / 1024**3, 2)} GiB 低于安全水位 {round(host_threshold / 1024**3, 2)} GiB，可能影响解包、传输与报告归档",
            action="free_storage",
            detail={"free_bytes": storage_free, "threshold_bytes": host_threshold,
                    "disk_alert_free_bytes": getattr(settings, "disk_alert_free_bytes", None),
                    "required_host_free_bytes": estimate.get("required_host_free_bytes")},
        ))
        items.append(_item("capacity", "容量估算", "needs_review", "平台存储剩余低于安全水位", "free_storage"))
    chosen_template_id = draft.get("template_id")
    candidate_templates = (plan_info or {}).get("template_candidates") or []
    if plan_info and candidate_templates:
        online_by_id = {int(n.id): n for n in online}
        plan_spec = plan_info.get("environment_spec") or (plan_info.get("plan") or {}).get("environment_spec") or {}
        plan_data_disk = plan_spec.get("filesystem") or None

        def fit_row(row: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
            t_obj = session.get(SandboxTemplate, int(row["id"]))
            data_disk = (dict(t_obj.init or {}).get("data_disk") if t_obj is not None else None) or plan_data_disk
            data_disk_gib = int(data_disk.get("gib", 5)) if data_disk else 0
            t_vcpu = int(getattr(t_obj, "vcpu", 0) or row.get("vcpu") or 0)
            t_mem = int(getattr(t_obj, "memory_mb", 0) or row.get("memory_mb") or 0)
            t_disk_total = int(getattr(t_obj, "disk_gb", 0) or row.get("disk_gb") or 0) + data_disk_gib
            ok_nodes: list[int] = []
            for nid in row.get("node_ids") or []:
                n_obj = online_by_id.get(int(nid))
                if n_obj is None:
                    continue
                caps = n_obj.capabilities or {}
                lim = caps.get("limits") or {}
                max_vcpu = int(caps.get("max_vcpu") or lim.get("max_vcpu") or 0)
                max_mem = int(caps.get("max_memory_mib") or lim.get("max_memory_mib") or lim.get("max_memory_mb") or 0)
                max_disk = int(caps.get("max_disk_gib") or lim.get("max_disk_gib") or lim.get("max_disk_gb") or 0)
                fits = not (
                    (max_vcpu and t_vcpu > max_vcpu)
                    or (max_mem and t_mem > max_mem)
                    or (max_disk and t_disk_total > max_disk)
                )
                if fits:
                    ok_nodes.append(int(nid))
            info = {
                "vcpu": t_vcpu, "memory_mb": t_mem, "data_disk_gib": data_disk_gib,
                "total_disk_gb_with_data": t_disk_total, "per_instance_fit_node_ids": ok_nodes,
            }
            return bool(ok_nodes), info

        fit_cache: dict[int, tuple[bool, dict[str, Any]]] = {}

        def row_fit(row: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
            rid = int(row["id"])
            if rid not in fit_cache:
                fit_cache[rid] = fit_row(row)
            return fit_cache[rid]

        def eligible_template(row: dict[str, Any]) -> bool:
            return bool(row.get("node_ids")) and (row.get("backend") != "tcg" or diagnostic) and row_fit(row)[0]

        eligible_rows = [row for row in candidate_templates if eligible_template(row)
                         and int(row.get("disk_gb") or 0) * 1024**3 >= estimate["estimated_guest_need_bytes"]]
        estimate["template_candidates"] = [
            {**row, "eligible": eligible_template(row),
             "disk_ok": int(row.get("disk_gb") or 0) * 1024**3 >= estimate["estimated_guest_need_bytes"],
             "per_instance_ok": row_fit(row)[0], "per_instance_detail": row_fit(row)[1]}
            for row in candidate_templates
        ]
        estimate["per_instance_limits_note"] = "模板资源加计划数据盘必须同时不超过所选节点单实例 max_vcpu/max_memory_mib/max_disk_gib 上限"
        if chosen_template_id:
            chosen = next((row for row in eligible_rows if row["id"] == chosen_template_id), None)
            if chosen is None:
                sel_row = next((row for row in candidate_templates if int(row["id"]) == int(chosen_template_id)), None)
                fit_info = row_fit(sel_row)[1] if sel_row else {}
                detail = {**estimate, "chosen_template_per_instance": fit_info}
                if sel_row and not row_fit(sel_row)[0]:
                    msg = (
                        f"所选模板含数据盘总盘 {fit_info.get('total_disk_gb_with_data')}GiB / 内存 {fit_info.get('memory_mb')}MiB"
                        f" / vCPU {fit_info.get('vcpu')} 超出节点单实例上限（含数据盘 {fit_info.get('data_disk_gib')}GiB）"
                    )
                else:
                    msg = "所选环境模板不满足推荐条件或磁盘容量不足"
                blockers.append(_blocker("disk_insufficient", msg, action="adjust_template", detail=detail))
                items.append(_item("capacity", "容量估算", "blocked", "所选模板不可用、容量不足或超节点单实例上限", "adjust_template"))
            else:
                estimate["selected_template_id"] = chosen["id"]
        elif eligible_rows:
            estimate["selected_template_id"] = eligible_rows[0]["id"]
        elif candidate_templates:
            has_disk = any(eligible_template(row) for row in candidate_templates)
            if has_disk:
                blockers.append(_blocker("disk_insufficient",
                                         f"预计 Guest 至少需要 {round(estimate['estimated_guest_need_bytes'] / 1024**3, 1)} GiB（估算），现有候选模板磁盘不足",
                                         action="adjust_template", detail=estimate))
                items.append(_item("capacity", "容量估算", "blocked", "候选模板磁盘不足", "adjust_template"))
            else:
                tcg_only = all(row.get("backend") == "tcg" for row in candidate_templates)
                if tcg_only and not diagnostic:
                    message = "仅有隔离 TCG 环境模板；TCG 只能用于诊断/探索，不能签发正式结论，请管理员准备 KVM 模板或改用探索模式"
                    blockers.append(_blocker("template_missing", message, action="admin_templates"))
                    items.append(_item("capacity", "容量估算", "blocked", message, "admin_templates"))
                else:
                    message = "候选环境模板没有兼容执行节点（核对镜像实测证明、CPU 基线、架构与节点资源）"
                    blockers.append(_blocker("node_unavailable", message, action="admin_nodes"))
                    items.append(_item("capacity", "容量估算", "blocked", message, "admin_nodes"))

    # 8. 应用入口与检查候选
    declared_eps = draft.get("entrypoints") or []
    endpoints_candidate = declared_eps or compose_ports
    endpoint_policy = "none" if draft.get("non_web") else (draft.get("endpoint_policy") or "required")
    endpoints_info: dict[str, Any] = {
        "declared": declared_eps,
        "suggested": [ep for ep in compose_ports if ep["port"] not in {d["port"] for d in declared_eps}] if declared_eps else compose_ports,
        "source": "declared" if declared_eps else ("compose" if compose_ports else ""),
        "policy": endpoint_policy,
        "non_web": bool(draft.get("non_web")),
    }
    if endpoint_policy != "none" and selected_recipe is None and mode in {"docker_compose", "script", "commands"} and not endpoints_candidate and not draft.get("service") and not draft.get("non_web"):
        if not any(b["code"] == "checks_missing" for b in blockers):
            blockers.append(_blocker("checks_missing", "请声明应用端口或服务，以便平台部署后自动探测并生成应用入口", action="declare_entrypoint"))
            items.append(_item("endpoint", "应用入口", "missing", "尚未声明业务端口", "declare_entrypoint"))
    elif endpoint_policy == "none" or draft.get("non_web"):
        if not any(b["code"] == "checks_missing" for b in blockers):
            items.append(_item("endpoint", "应用入口", "ready", "非 Web 应用：以自动检查/命令结果与业务验收为准，不要求 Web 入口", "review_endpoints"))
    elif endpoints_candidate:
        items.append(_item("endpoint", "应用入口", "ready" if declared_eps else "needs_review",
                           "；".join(f"{ep.get('name') or ep['port']} → 127.0.0.1:{ep['port']}{ep.get('path') or '/'}" for ep in endpoints_candidate[:4]),
                           "review_endpoints"))

    checks_final = effective_checks or (draft.get("checks") or [])
    checklist = candidate_checklist({**draft, "deploy_mode": mode_for_rules, "entrypoints": endpoints_candidate})
    if mode and mode != "manual" and checks_final:
        items.append(_item("checks", "自动检查", "ready", f"已准备 {len(checks_final)} 项 Guest 自动检查", "review_checks"))
    elif mode == "manual":
        items.append(_item("checks", "自动检查", "needs_review", "手工模式：部署后通过真实探测与复采检查", "review_checks"))

    return {
        "task_id": task.id,
        "draft_revision": task.draft_revision,
        "mode": task.mode,
        "draft": draft,
        "ready": not blockers,
        "can_confirm": not blockers,
        "confirm_requires": "engineer",
        "platform": platform,
        "environment": env_info,
        "bundle": bundle_info,
        "deploy": {
            "mode": mode, "suggested_mode": suggestion, "recipe_mode": recipe_mode,
            "reuse_recipe": selected_recipe.id if selected_recipe is not None else None,
            "recipe_name": selected_recipe.name if selected_recipe is not None else "",
            "recipe_version": selected_recipe.version if selected_recipe is not None else None,
            "compose_ports": compose_ports, "checks": checks_final,
            "checks_source": "recipe" if selected_recipe is not None else ("declared" if draft.get("checks") is not None else "candidate"),
        },
        "contract": contract_info,
        "rule_provenance": rule_provenance(
            contract_info.get("rules") or [],
            facts,
            artifacts,
            source="candidate" if contract_info.get("source") == "candidate" else "existing",
        ),
        "unverified_facts": unverified_facts,
        "endpoint_policy": endpoint_policy,
        "precheck": run_info,
        "plan": plan_info,
        "estimate": estimate,
        "endpoints": endpoints_info,
        "checklist": checklist,
        "checks": items,
        "blockers": blockers,
        "actions": sorted({b["action"] for b in blockers if b.get("action")}),
    }


def items_has_key(items: list[dict[str, Any]], key: str) -> bool:
    return any(item.get("key") == key for item in items)


def estimate_capacity(pairs: list[tuple[Artifact, dict[str, Any]]], mode: str) -> dict[str, Any]:
    total = sum(int(item.get("size_bytes") or 0) for _, item in pairs)
    images = sum(int(item.get("size_bytes") or 0) for artifact, item in pairs if artifact.kind in {"docker-archive", "oci-image"})
    other = total - images
    gib = 1024**3
    if mode == "docker_compose":
        base_reserve = 4 * gib
        expanded_images = int(images * 3)
        overlay = int(other * 1.5)
        lower_need = expanded_images + overlay + base_reserve
    elif mode in {"script", "commands"}:
        base_reserve = 2 * gib
        expanded_images = int(images * 2.5)
        overlay = int(other * 2.5)
        lower_need = int(total * 2.5) + base_reserve
    else:
        base_reserve = int(1 * gib)
        expanded_images = int(images * 2)
        overlay = int(other * 2)
        lower_need = int(total * 2) + base_reserve
    expanded_images = max(expanded_images, images)
    estimated_expanded = expanded_images + overlay
    guest_ingress = total
    snapshot_delta = int(estimated_expanded * 0.25)
    log_reserve = max(256 * 1024**2, int(total * 0.05))
    breakdown_sum = guest_ingress + estimated_expanded + snapshot_delta + log_reserve + base_reserve
    headroom = int(breakdown_sum * 0.2)
    upper_need = breakdown_sum + headroom
    lower_need = min(lower_need, upper_need)

    settings = get_settings()
    host_threshold = max(2 * gib, int(getattr(settings, "disk_alert_free_bytes", 5 * gib) or 0))
    required_host_free = total + int(total * 0.2) + host_threshold
    try:
        host_free = int(shutil.disk_usage(settings.storage_path).free)
    except OSError:
        host_free = None

    return {
        "bundle_bytes": total,
        "image_archive_bytes": images,
        "other_bytes": other,
        "estimated_expanded_bytes": estimated_expanded,
        "estimated_guest_need_bytes": upper_need,
        "basis_version": 2,
        "breakdown": {
            "host_staging_bytes": total,
            "guest_ingress_bytes": guest_ingress,
            "image_layers_expanded_bytes": expanded_images,
            "overlay_writable_and_data_bytes": overlay,
            "snapshot_delta_bytes": snapshot_delta,
            "log_reserve_bytes": log_reserve,
            "runtime_and_os_reserve_bytes": base_reserve,
            "concurrency_headroom_bytes": headroom,
        },
        "lower_bytes": lower_need,
        "upper_bytes": upper_need,
        "unknown_factors": [
            "压缩镜像层真实展开倍率取决于分层内容与压缩算法",
            "运行时数据写入、Overlay 可写层与 qcow2 快照增量未知",
            "业务与部署日志增长取决于实际输出量与保留策略",
        ],
        "confidence": "medium",
        "host_free_bytes": host_free,
        "required_host_free_bytes": required_host_free,
        "host_headroom_ok": (host_free >= required_host_free) if host_free is not None else None,
        "note": "分项估算区间（lower_bytes~upper_bytes，非精确承诺）+ 未知因子与实时 Host 水位；estimated_guest_need_bytes 取保守上界供模板选型，实际以 Guest 内 df 实测为准",
    }


def _parse_df_available_bytes(output: str) -> int | None:
    lines = [line.strip() for line in (output or "").splitlines() if line.strip()]
    if not lines:
        return None
    header_text = " ".join(line.lower() for line in lines if "filesystem" in line.lower() or "avail" in line.lower())
    has_avail_header = any("avail" in line.lower() for line in lines)
    # df -Pk 回退输出为 1024 字节块；df -B1 为 1 字节块——按表头块单位换算成字节，避免把 38GiB 误读成 37MiB。
    block_multiplier = 1024 if ("1024-blocks" in header_text or "1k-blocks" in header_text) else 1
    for line in reversed(lines):
        lower = line.lower()
        if "avail" in lower or "filesystem" in lower:
            continue
        tokens = line.split()
        for idx, token in enumerate(tokens):
            if token.endswith("%") and idx >= 1 and tokens[idx - 1].isdigit():
                return int(tokens[idx - 1]) * block_multiplier
        if has_avail_header and tokens and tokens[-1].isdigit():
            return int(tokens[-1]) * block_multiplier
    return None


def check_guest_free_space(
    connector: Any,
    required_bytes: int,
    reserve_bytes: int = 512 * 1024 * 1024,
    path: str = "/opt/vvp-app",
) -> dict[str, Any]:
    """启动/传输前实测 Guest 可用空间；仅明确解析到字节数且不足时阻断，解析失败标 unknown 不误伤。"""
    target = path if isinstance(path, str) and path.startswith("/") and ".." not in path.split("/") else "/opt/vvp-app"
    qtarget = shlex.quote(target)
    # 首次部署 /opt/vvp-app 可能尚不存在：向上回溯最近存在的父目录再测其所在文件系统；优先 1B 块输出。
    command = (
        f'P={qtarget}; while [ ! -d "$P" ] && [ "$P" != "/" ]; do P=$(dirname "$P"); done; '
        'df -B1 --output=avail "$P" 2>/dev/null || df -B1 "$P" 2>/dev/null || df -Pk "$P"'
    )
    try:
        result = connector.exec(command, timeout=20)
        output = getattr(result, "stdout", "") or ""
    except Exception:
        output = ""
    available = _parse_df_available_bytes(output)
    payload = {
        "available_bytes": available,
        "required_bytes": int(required_bytes),
        "reserve_bytes": int(reserve_bytes),
        "path": target,
    }
    if available is None:
        return {**payload, "ok": None, "unknown": True}
    needed = int(required_bytes) + int(reserve_bytes)
    if available < needed:
        raise ApiError(
            "INSUFFICIENT_GUEST_SPACE",
            f"Guest 磁盘可用空间不足：可用 {available} 字节，需要 {needed} 字节（含 {reserve_bytes} 字节预留）",
            status_code=409,
            details={
                "available_bytes": available,
                "required_bytes": int(required_bytes),
                "reserve_bytes": int(reserve_bytes),
                "recoverable": True,
                "action": "free_guest_space_or_resize",
                "path": target,
            },
        )
    return {**payload, "ok": True, "unknown": False}


def candidate_recipe_for_reverify(recipe: DeploymentRecipe) -> dict[str, Any]:
    spec = recipe.spec or {}
    return {
        "recipe_id": recipe.id, "name": recipe.name, "mode": recipe.mode, "version": recipe.version,
        "checks": spec.get("checks", []),
    }
