"""复现计划生成（P3-07）。

依据客户事实、契约规则结果与执行节点能力，选择 L1-L4 路由，
逐项给出目标配置、复现等级、探针、后端、镜像来源、不可复现项与预期变更。
关键不满足只能进入另行标注的诊断/整改任务，不能作为目标通过。
"""
from __future__ import annotations

import os
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.compatibility.cpu import detect_baseline, normalize_arch, qemu_cpu_config
from app.errors import ApiError
from app.models import (
    CompatibilityRun,
    EnvironmentFact,
    EnvironmentSnapshot,
    ExecutionNode,
    OSImage,
    ProductVersion,
    ReproductionPlan,
    SandboxTemplate,
)

FIDELITY_BY_KIND = {
    "arch": "EXACT",
    "kernel": "EXACT",
    "glibc": "EXACT",
    "docker": "EXACT",
    "cgroup": "EXACT",
    "storage": "EQUIVALENT",
    "network": "EQUIVALENT",
    "sysctl": "CONTROLLED",
    "locale": "CONTROLLED",
    "timezone": "CONTROLLED",
    "device": "EXCLUDED",
}


def _key_fact(facts: list[EnvironmentFact], key: str) -> EnvironmentFact | None:
    for fact in facts:
        if fact.fact_key == key and fact.scope == "host" and not fact.subject_id:
            return fact
    return None


def _node_capabilities(nodes: list[ExecutionNode]) -> dict[str, Any]:
    """汇总 ONLINE 节点通过 /v1/capabilities 上报的真实允许清单。

    未同步 capabilities 的节点不参与基线/镜像允许清单，避免用静态假设冒充节点能力。
    """
    merged: dict[str, Any] = {
        "arch": "",
        "kvm": False,
        "tcg_arches": [],
        "libvirt": False,
        "allowed_cpu_baselines": [],
        "allowed_cpu_models": [],
        "allowed_images": [],
        "max_domains": 0,
        "capacity_nodes": 0,
        "capabilities_synced_at": "",
        "nodes": [],
    }
    for node in nodes:
        caps = node.capabilities or {}
        safe_caps = {k: v for k, v in caps.items() if k not in {"agent_token", "agent_token_sealed"}}
        merged["nodes"].append({"id": node.id, "name": node.name, "status": node.status, "capabilities": safe_caps})
        if node.status != "ONLINE":
            continue
        merged["arch"] = merged["arch"] or caps.get("arch", node.arch)
        merged["kvm"] = merged["kvm"] or bool(caps.get("kvm", False))
        merged["libvirt"] = merged["libvirt"] or bool(caps.get("libvirt", False))
        for arch in caps.get("tcg_arches", []) or []:
            if arch not in merged["tcg_arches"]:
                merged["tcg_arches"].append(arch)
        for baseline in caps.get("allowed_cpu_baselines", []) or []:
            if baseline not in merged["allowed_cpu_baselines"]:
                merged["allowed_cpu_baselines"].append(str(baseline))
        for model in caps.get("allowed_cpu_models", []) or []:
            if model not in merged["allowed_cpu_models"]:
                merged["allowed_cpu_models"].append(str(model))
        for image in caps.get("allowed_images", []) or []:
            if image not in merged["allowed_images"]:
                merged["allowed_images"].append(str(image))
        merged["max_domains"] += int(caps.get("max_domains") or 0)
        merged["capacity_nodes"] += 1
        synced = str(caps.get("capabilities_synced_at") or "")
        if synced > merged["capabilities_synced_at"]:
            merged["capabilities_synced_at"] = synced
    return merged


def _pick_image(
    session: Session, project_id: int, arch: str, target: dict[str, str],
    allowed_images: list[str] | None = None, node_id: int | None = None,
) -> tuple[OSImage | None, bool | None]:
    """选择系统镜像；第二个返回值表示该镜像是否已登记在节点（None 表示节点未上报允许清单）。"""
    rows = session.scalars(
        select(OSImage).where(
            (OSImage.project_id == project_id) | (OSImage.project_id.is_(None)),
        )
    ).all()
    candidates = [img for img in rows if normalize_arch(img.arch) == normalize_arch(arch)]
    candidates.sort(key=lambda image: _image_rank(image, target, node_id))
    if not candidates:
        return None, None
    if allowed_images:
        for image in candidates:
            if os.path.basename(image.path) in allowed_images:
                return image, True
        return candidates[0], False
    return candidates[0], None


def _baseline_rank(name: str) -> int:
    match = re.search(r"v(\d+)$", name or "")
    return int(match.group(1)) if match else 0


def _image_matches_os(image: OSImage, os_id: str) -> bool:
    probe = os_id.strip().lower()
    if not probe:
        return True
    measured_os = _measured_image_facts(image).get("os.id")
    if measured_os:
        return str(measured_os).lower() == probe
    name = f"{image.name or ''} {image.os_version or ''}".lower()
    return re.search(rf"(?<![a-z0-9]){re.escape(probe)}(?![a-z0-9])", name) is not None


def _measured_image_facts(image: OSImage) -> dict[str, Any]:
    proof = image.verification or {}
    if image.verified and proof.get("method") == "agent_boot" and proof.get("actual_sha256") == image.sha256:
        return proof.get("guest_facts") or {}
    return {}


def _image_match(image: OSImage, target: dict[str, str], node_id: int | None) -> dict[str, Any]:
    proof = image.verification or {}
    measured = _measured_image_facts(image)
    observed = {key: str(measured.get(f"os.{key}") or "") for key in target}
    release_mismatch = bool(target["version_id"] and observed["version_id"] and target["version_id"] != observed["version_id"])
    if not _image_matches_os(image, target["id"]) or release_mismatch:
        grade = "MISMATCH"
    elif all(target.values()) and target == observed and node_id is not None and proof.get("node_id") == node_id:
        grade = "EXACT"
    elif observed["kernel_release"] and target["kernel_release"] and observed["kernel_release"] != target["kernel_release"]:
        grade = "APPROXIMATE"
    else:
        grade = "UNVERIFIED"
    return {"grade": grade, "target": target, "measured": observed,
            "verified_node_id": proof.get("node_id") if measured else None, "release_mismatch": release_mismatch}


def _image_rank(image: OSImage, target: dict[str, str], node_id: int | None) -> tuple:
    match = _image_match(image, target, node_id)
    declared_version = (image.os_version or "").strip()
    wanted = target["version_id"]
    declared_match = not wanted or declared_version == wanted or declared_version.startswith(f"{wanted}.")
    return (match["grade"] == "MISMATCH", not image.verified, match["grade"] != "EXACT",
            node_id is not None and match["verified_node_id"] != node_id,
            not declared_match, match["grade"] == "APPROXIMATE", image.id)


def _node_backend(node: ExecutionNode, arch: str) -> str:
    capabilities = node.capabilities or {}
    if node.status != "ONLINE" or not arch:
        return ""
    if capabilities.get("kvm") and normalize_arch(str(capabilities.get("arch") or node.arch)) == arch:
        return "kvm"
    if capabilities.get("tcg_isolated") is True and arch in {
        normalize_arch(str(value)) for value in capabilities.get("tcg_arches", [])
    }:
        return "tcg"
    return ""


def _node_routes(session, nodes, project_id, arch, target, required_baseline, *, chosen_image=None):
    """Pair each node with a bootable image and CPU capability reported by that same node."""
    routes = []
    for node in nodes:
        backend = _node_backend(node, arch)
        if not backend:
            continue
        capabilities = node.capabilities or {}
        allowed_images = capabilities.get("allowed_images") or []
        if chosen_image:
            image = chosen_image
            registered = os.path.basename(image.path) in allowed_images
        else:
            image, registered = _pick_image(session, project_id, arch, target, allowed_images, node.id)
        baseline = resolve_cpu_baseline(arch, required_baseline, capabilities.get("allowed_cpu_baselines", []))
        grade = _image_match(image, target, node.id)["grade"] if image else "UNVERIFIED"
        feasible = bool(image and normalize_arch(image.arch) == arch and image.verified and registered and
                        grade != "MISMATCH" and baseline["exact"] is not False)
        routes.append((node, backend, image, registered, baseline, feasible, grade))
    return sorted(routes, key=lambda row: (not row[5], row[1] != "kvm", row[6] != "EXACT", row[0].id))


def _image_verified_on(image: OSImage | None, node: ExecutionNode) -> bool:
    proof = (image.verification or {}) if image else {}
    return bool(image and image.verified and proof.get("method") == "agent_boot"
                and proof.get("actual_sha256") == image.sha256 and proof.get("node_id") == node.id)


def _template_network(template: SandboxTemplate) -> str:
    config = template.network or {}
    if config.get("allowlist") or config.get("egress"):
        return "allowlist"
    return str(config.get("mode") or "isolated")


def _template_fits(template: SandboxTemplate, node: ExecutionNode, mode: str, image: OSImage | None) -> bool:
    if image is None or mode != template.backend or image.id != template.os_image_id or not _image_verified_on(image, node):
        return False
    network = _template_network(template)
    if network not in {"isolated", "allowlist"} or (mode == "tcg" and network != "isolated"):
        return False
    caps = node.capabilities or {}
    limits = caps.get("limits") or {}
    return all(not limit or requested <= limit for limit, requested in (
        (limits.get("max_vcpu"), template.vcpu),
        (limits.get("max_memory_mb"), template.memory_mb),
        (limits.get("max_disk_gb") or caps.get("disk_free_gib"), template.disk_gb),
        (caps.get("max_disk_gib"), template.disk_gb),
    ))


def _plan_templates(session, project_id, nodes, arch, target, baseline):
    templates = session.scalars(select(SandboxTemplate).where(SandboxTemplate.project_id == project_id).order_by(SandboxTemplate.id)).all()
    images = {image.id: image for image in session.scalars(select(OSImage).where(
        OSImage.id.in_({template.os_image_id for template in templates}),
        (OSImage.project_id == project_id) | (OSImage.project_id.is_(None)),
    ))}
    routes = {image.id: _node_routes(session, nodes, project_id, arch, target, baseline, chosen_image=image) for image in images.values()}
    return [{"id": template.id, "name": template.name, "image_id": template.os_image_id, "backend": template.backend,
             "vcpu": template.vcpu, "memory_mb": template.memory_mb, "disk_gb": template.disk_gb,
             "network": _template_network(template),
             "node_ids": [node.id for node, mode, image, _, _, feasible, _ in routes.get(template.os_image_id, [])
                          if feasible and _template_fits(template, node, mode, image)]} for template in templates]


def resolve_cpu_baseline(arch: str, required: str | None, allowed: list[str]) -> dict[str, Any]:
    """按节点真实允许基线解析目标基线。

    - required 在 allowed 中：精确复现；
    - 不在：降级为不高于 required 的最高可用基线（降级不能宣称基线等价）；
    - 节点未上报或目标基线未识别：返回 exact=None，交由人工复核。
    """
    if normalize_arch(arch) != "x86_64":
        return {
            "required": required or "",
            "selected": "",
            "exact": None,
            "reason": "非 x86-64 目标不适用 x86-64-vN 基线",
        }
    allowed_sorted = sorted({str(b) for b in allowed}, key=_baseline_rank)
    if not allowed_sorted:
        return {
            "required": required or "",
            "selected": required or "",
            "exact": None,
            "reason": "执行节点未上报 CPU 基线能力（需先同步节点 /v1/capabilities）",
        }
    if not required:
        return {
            "required": "",
            "selected": allowed_sorted[0],
            "exact": None,
            "reason": "目标基线未识别（CPU flags 缺失或不完整），仅按节点最低可用基线生成",
        }
    if required in allowed_sorted:
        return {"required": required, "selected": required, "exact": True, "reason": "节点已确认支持目标基线"}
    lower = [b for b in allowed_sorted if _baseline_rank(b) <= _baseline_rank(required)]
    selected = lower[-1] if lower else allowed_sorted[0]
    return {
        "required": required,
        "selected": selected,
        "exact": False,
        "reason": f"目标基线 {required} 不在节点允许基线 {allowed_sorted} 中；降级为 {selected}，不得宣称基线等价",
    }


def _measured(fact: EnvironmentFact | None) -> str | None:
    """返回实测事实值；NOT_PRESENT/NOT_APPLICABLE 返回空串（确认不存在/不适用），未实测返回 None。"""
    if fact is None:
        return None
    if fact.status == "COLLECTED":
        return str(fact.value)
    if fact.status in {"NOT_PRESENT", "NOT_APPLICABLE"}:
        return ""
    return None


def build_environment_spec(facts: list[EnvironmentFact]) -> dict[str, Any]:
    """从客户事实推导沙箱目标环境配置（P4-05）。

    只声明有事实依据、且平台已实现的配置项：数据盘文件系统、SELinux/AppArmor 安全策略、
    运行库目标版本与内核版本。没有客户证据的项目不猜测，交由 Guest 实测与门禁判定。
    """
    storage: list[dict[str, str]] = []
    for f in facts:
        if not f.fact_key.startswith("storage.path.") or not f.fact_key.endswith(".fs"):
            continue
        path = f.fact_key[len("storage.path.") : -len(".fs")]
        if f.status != "COLLECTED" or path == "/":
            continue
        storage.append({"mount_point": path, "fs_type": str(f.value), "source_fact": f.fact_key})
    preferred = {"/data", "/opt", "/var/lib/docker", "/home"}
    data_disk = None
    for item in sorted(
        storage, key=lambda i: (0 if i["mount_point"] in preferred else 1, i["mount_point"])
    ):
        if item["fs_type"] not in {"xfs", "ext4"}:
            continue
        data_disk = {
            "fs_type": item["fs_type"],
            "mount_point": "/data",
            "gib": 5,
            "source_mount": item["mount_point"],
            "source_fact": item["source_fact"],
            "fidelity": "EQUIVALENT",
            "note": f"客户 {item['mount_point']} 为 {item['fs_type']}；沙箱用独立数据盘 /data 复现同一文件系统",
        }
        break

    selinux_present = _measured(_key_fact(facts, "security.selinux"))
    selinux_mode = _measured(_key_fact(facts, "security.selinux_mode"))
    apparmor = _measured(_key_fact(facts, "security.apparmor"))
    security = {
        "selinux_mode": selinux_mode if (selinux_present == "present" and selinux_mode) else "",
        "apparmor": apparmor if apparmor in {"enabled"} else "",
        "source": {
            "selinux": "security.selinux/security.selinux_mode",
            "apparmor": "security.apparmor",
        },
        "fidelity": "CONTROLLED",
        "note": "安全策略按客户实测状态配置；是否真正生效必须由 Guest 内 getenforce/aa-status 实测确认",
    }
    if not security["selinux_mode"] and not security["apparmor"]:
        security["note"] = "客户快照未实测到可复现的 SELinux/AppArmor 状态，不做猜测配置"

    runtime_facts = {
        key: _measured(_key_fact(facts, key))
        for key in ("lib.glibc", "lib.libstdcpp", "lib.openssl", "lib.runtime.python3", "lib.runtime.java", "lib.runtime.node")
    }
    runtime = {
        "packages": [],
        "targets": {k: v for k, v in runtime_facts.items() if v},
        "fidelity": "EXACT",
        "note": "运行库目标版本以客户事实为准；平台不预装依赖，安装仅来自交付包离线制品并在 Guest 内复核",
    }
    kernel = {
        "release": _measured(_key_fact(facts, "os.kernel_release")) or "",
        "fidelity": "EXACT",
        "note": "内核由镜像选择决定；不一致时门禁标记差异，不修改客户目标结论",
    }
    system_profile = {}
    timezone = _measured(_key_fact(facts, "param.timezone"))
    if timezone and re.fullmatch(r"[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+)*", str(timezone)) and len(str(timezone)) <= 100:
        system_profile["timezone"] = str(timezone)
    swappiness = _measured(_key_fact(facts, "param.sysctl.vm.swappiness"))
    if re.fullmatch(r"[0-9]{1,3}", str(swappiness)) and int(swappiness) <= 100:
        system_profile["vm_swappiness"] = int(swappiness)
    return {
        "filesystem": data_disk,
        "security": security,
        "runtime": runtime,
        "kernel": kernel,
        "storage": storage,
        "system_profile": {"version": 1, **system_profile} if system_profile else {},
    }


def build_plan(
    session: Session,
    *,
    project_id: int,
    run: CompatibilityRun,
    snapshot: EnvironmentSnapshot,
    product_version: ProductVersion,
    created_by: int | None,
    preferred_node_id: int | None = None,
    template: SandboxTemplate | None = None,
    adjustments: dict[str, Any] | None = None,
    adjustment_reason: str = "",
) -> ReproductionPlan:
    facts = list(session.scalars(select(EnvironmentFact).where(EnvironmentFact.snapshot_id == snapshot.id)).all())
    arch_fact = _key_fact(facts, "cpu.arch")
    target_arch = normalize_arch(str(arch_fact.value)) if arch_fact and arch_fact.status == "COLLECTED" else ""
    os_id_fact = _key_fact(facts, "os.id")
    os_version_fact = _key_fact(facts, "os.version_id")
    os_id = str(os_id_fact.value) if os_id_fact and os_id_fact.status == "COLLECTED" else ""
    os_version = str(os_version_fact.value) if os_version_fact and os_version_fact.status == "COLLECTED" else ""
    target_os = {"id": os_id, "version_id": os_version,
                 "kernel_release": str(_measured(_key_fact(facts, "os.kernel_release")) or "")}

    nodes = list(session.scalars(select(ExecutionNode).where(ExecutionNode.enabled.is_(True))).all())
    caps = _node_capabilities(nodes)
    image, image_on_node = _pick_image(
        session, project_id, target_arch, target_os, caps["allowed_images"]
    )
    flags = _key_fact(facts, "cpu.flags")
    visible_flags = flags.value if flags and isinstance(flags.value, list) else []
    required_baseline = detect_baseline(target_arch, visible_flags) if target_arch else None
    candidates = _node_routes(session, nodes, project_id, target_arch, target_os, required_baseline)
    selected = candidates[0] if candidates else None
    if template is not None:
        template_image = session.get(OSImage, template.os_image_id)
        routes = _node_routes(session, nodes, project_id, target_arch, target_os, required_baseline, chosen_image=template_image)
        selected = next((row for row in routes if row[5] and (preferred_node_id is None or row[0].id == preferred_node_id)
                         and _template_fits(template, row[0], row[1], row[2])), None)
    elif preferred_node_id is not None:
        selected = next((row for row in candidates if row[0].id == preferred_node_id and row[5] and _image_verified_on(row[2], row[0])), None)
    if (template is not None or preferred_node_id is not None) and not selected:
        raise ApiError("PLAN_CANDIDATE_UNAVAILABLE", "节点与模板的组合未能同时满足镜像实测、架构、后端、网络与资源要求", status_code=409)
    if selected:
        node, backend, image, image_on_node, baseline_info, feasible, _ = selected
        route = "L2" if backend == "kvm" else "L3"
        route_reason = "同架构 KVM 运行真实内核" if route == "L2" else "授权隔离节点可进行跨架构 TCG 诊断"
        node_caps = node.capabilities or {}
    else:
        route, backend = "L4", ""
        route_reason = "缺少满足架构及隔离条件的执行节点，需人工补充真实资源"
        baseline_info = resolve_cpu_baseline(target_arch, required_baseline, [])
        node_caps = {}
        feasible = False

    items: list[dict[str, Any]] = []
    blocking: list[str] = []
    deviations: list[dict[str, str]] = []
    for item in run.items:
        if item.result in {"PASS", "NOT_APPLICABLE"}:
            continue
        fidelity = (item.evidence or {}).get("fidelity", "EXACT")
        entry: dict[str, Any] = {
            "rule_id": item.rule_id,
            "title": item.title,
            "result": item.result,
            "severity": item.severity,
            "expected": item.expected,
            "actual": item.actual,
            "fidelity": fidelity,
            "probe": (item.evidence or {}).get("probe_ref", ""),
            "target_value": item.expected,
            "expected_change": "部署前后需重新采集并确认该事实未被安装脚本意外改变",
            "remediation": item.remediation,
            "reason": item.reason,
        }
        if item.severity == "blocker" and item.result == "FAIL":
            entry["not_reproducible"] = "关键硬性不满足：不得在本目标环境宣称合格，仅可另建诊断/整改任务"
            blocking.append(item.rule_id)
        elif item.severity == "blocker" and item.result == "UNVERIFIED":
            entry["not_reproducible"] = "关键事实缺少实测证据，需人工复核"
            blocking.append(item.rule_id)
        elif fidelity == "EXCLUDED":
            entry["not_reproducible"] = "经论证不适用的硬件特性，记录为不适用/未验证"
        items.append(entry)

    if selected and not feasible:
        blocking.append("NO_SINGLE_COMPATIBLE_NODE")
    selected_baseline = baseline_info["selected"] or None
    cpu_config = qemu_cpu_config(target_arch or "x86_64", baseline=selected_baseline)
    cpu_config["mode"] = "baseline"
    # baseline 模式下由 Agent 生成 custom 特性模型，不发送具名 model；避免把字典里的示例 model 当成已选型号。
    cpu_config["dictionary_model"] = cpu_config.get("model", "")
    cpu_config["model"] = ""
    if target_arch == "aarch64":
        cpu_config.update(mode="model", model="cortex-a72" if backend == "tcg" else "",
                          capability_source="cpu.hwcap + cpu.instruction_probe.*")
    cpu_config["baseline_required"] = baseline_info["required"]
    cpu_config["baseline_selected"] = baseline_info["selected"]
    cpu_config["baseline_exact"] = baseline_info["exact"]
    cpu_config["baseline_reason"] = baseline_info["reason"]
    cpu_config["allowed_baselines"] = node_caps.get("allowed_cpu_baselines", [])
    named_models = node_caps.get("allowed_cpu_models", [])
    cpu_config["allowed_named_models"] = named_models[:20]
    cpu_config["allowed_named_model_count"] = len(named_models)
    if target_arch == "aarch64":
        cpu_config.update(allowed_baselines=[], allowed_named_models=[], allowed_named_model_count=0)

    if baseline_info["exact"] is False and baseline_info["required"]:
        blocking.append(f"CPU_BASELINE_NOT_REPRODUCIBLE:{baseline_info['required']}")
        deviations.append({"id": "CPU_BASELINE", "severity": "blocker", "message": baseline_info["reason"]})
    elif baseline_info["exact"] is None:
        deviations.append({"id": "CPU_BASELINE", "severity": "warn", "message": baseline_info["reason"]})

    image_os_match = _image_matches_os(image, os_id) if image else None
    image_match = _image_match(image, target_os, selected[0].id if selected else None) if image else None
    if not image:
        blocking.append("NO_OS_IMAGE")
    elif image_on_node is False:
        blocking.append("IMAGE_NOT_REGISTERED_ON_NODE")
        deviations.append(
            {
                "id": "OS_IMAGE",
                "severity": "blocker",
                "message": f"镜像 {os.path.basename(image.path)} 不在节点允许镜像列表 {caps['allowed_images']} 中",
            }
        )
    elif image_on_node is None:
        deviations.append({"id": "OS_IMAGE", "severity": "warn", "message": "执行节点未上报镜像允许清单，镜像可用性未确认"})
    if image and image_os_match is False:
        blocking.append("OS_IMAGE_OS_MISMATCH")
        deviations.append(
            {
                "id": "OS_IMAGE_OS",
                "severity": "blocker",
                "message": f"目标 OS 为 {os_id}，但已登记镜像 {image.name} 与之不匹配；不得用其他发行版镜像冒充目标环境",
            }
        )
    if image_match and image_match["release_mismatch"]:
        blocking.append("OS_IMAGE_RELEASE_MISMATCH")
        measured_version = image_match["measured"]["version_id"]
        deviations.append({"id": "OS_IMAGE_RELEASE", "severity": "blocker",
                           "message": f"目标系统版本 {os_version}，镜像实测版本 {measured_version}。请准备该版本的合规镜像。"})
    if image_match and image_match["grade"] in {"APPROXIMATE", "UNVERIFIED"}:
        deviations.append({"id": "OS_IMAGE_FIDELITY", "severity": "warn", "message":
                           "镜像实测内核与目标有差异，启动后必须按契约重新核验。" if image_match["grade"] == "APPROXIMATE"
                           else "缺少该节点上同时匹配目标系统版本与内核的实测，镜像精确性需要复核。"})
    if route == "L4":
        blocking.append("NO_EXECUTION_BACKEND")

    environment = build_environment_spec(facts)
    if adjustments:
        critical = {(item.evidence or {}).get("fact_key") for item in run.items if item.severity == "blocker" and item.result != "NOT_APPLICABLE"}
        keys = {"timezone": "param.timezone", "vm_swappiness": "param.sysctl.vm.swappiness"}
        if any(keys[key] in critical for key in adjustments):
            raise ApiError("PLAN_CRITICAL_OVERRIDE", "部署契约中的关键目标值不允许调整", status_code=409)
        deviations.append({"id": "CONTROLLED_PROFILE", "severity": "warn", "message": adjustment_reason})
        environment["source_system_profile"] = environment["system_profile"]
        environment["system_profile"] = {"version": 1, **environment["system_profile"], **adjustments}

    plan_payload = {
        "route": route,
        "route_reason": route_reason,
        "backend": backend,
        "target_arch": target_arch,
        "target_os": target_os,
        "cpu": cpu_config,
        "image": (
            {
                "id": image.id,
                "name": image.name,
                "arch": image.arch,
                "verified": image.verified,
                "source": image.source,
                "sha256": image.sha256,
                "registered_on_node": image_on_node,
                "os_match": image_os_match,
                "match": image_match,
            }
            if image
            else None
        ),
        "capacity": {
            "max_domains": caps["max_domains"],
            "online_nodes": caps["capacity_nodes"],
            "capabilities_synced_at": caps["capabilities_synced_at"],
        },
        "node_capabilities": caps,
        "selected_node_id": selected[0].id if selected else None,
        "fixed_node": preferred_node_id is not None or template is not None,
        "selected_template_id": template.id if template else None,
        "node_candidates": [{"id": node.id, "name": node.name, "backend": mode, "image_id": disk.id if disk else None,
                             "image_grade": grade, "eligible": fits and _image_verified_on(disk, node), "baseline": cpu.get("selected", "")}
                            for node, mode, disk, _, cpu, fits, grade in candidates],
        "template_candidates": _plan_templates(session, project_id, nodes, target_arch, target_os, required_baseline),
        "controlled_adjustments": adjustments or {},
        "adjustment_reason": adjustment_reason if adjustments else "",
        "compatible_node_ids": [
            candidate.id for candidate, mode, node_image, _, _, fits, _ in candidates
            if fits and mode == backend and node_image is not None and image is not None and node_image.id == image.id
        ] if preferred_node_id is None and template is None else [selected[0].id],
        "environment_spec": environment,
        "deviations": deviations,
        "items": items,
        "blocking_reasons": sorted(set(blocking)),
        "pre_deploy_probes": [
            "在 Guest 内运行同一采集器并生成 Guest 快照",
            "执行 CPU advertised_features 与 instruction_probe 两类探针",
            "比较客户快照与 Guest 快照的关键事实",
        ],
        "post_deploy_probes": [
            "重新采集关键事实，区分预期变更与意外漂移",
            "自动检查服务、端口、HTTP 响应与磁盘",
        ],
        "excluded": [
            "GPU/NPU 仿真、物理设备直通与固件行为",
            "真实性能指标与硬件认证（TCG 不用于性能结论）",
        ],
        "notes": "计划配置不能替代 Guest 实测；未实测组合不得标注为已支持",
    }

    plan = ReproductionPlan(
        project_id=project_id,
        run_id=run.id,
        snapshot_id=snapshot.id,
        product_version_id=product_version.id,
        os_image_id=image.id if image else None,
        route=route,
        state="DRAFT_MANUAL_REVIEW" if blocking or adjustments else "DRAFT",
        plan=plan_payload,
        items=items,
        created_by=created_by,
    )
    session.add(plan)
    session.flush()
    return plan
