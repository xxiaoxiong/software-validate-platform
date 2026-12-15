"""CPU 能力模型（P3-05 / 3.3 节）。

自研范围是能力描述、标准化、后端匹配与配置生成；不实现指令集执行引擎。
可见 flags 只代表“Guest 感知到的能力”，与实际指令是否被禁止必须分开判定。
"""
from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from app.environment.normalize import schemas_dir

ARCH_ALIASES = {
    "x86_64": "x86_64",
    "amd64": "x86_64",
    "x86-64": "x86_64",
    "aarch64": "aarch64",
    "arm64": "aarch64",
    "loongarch64": "loongarch64",
    "loong64": "loongarch64",
    "sw64": "sw64",
    "mips64": "mips64",
    "ppc64le": "ppc64le",
    "s390x": "s390x",
    "i386": "i386",
}


def normalize_arch(value: str | None) -> str:
    if not value:
        return ""
    return ARCH_ALIASES.get(str(value).strip().lower(), str(value).strip().lower())


@lru_cache
def load_cpu_dict() -> dict:
    return json.loads((schemas_dir() / "cpu-capabilities.json").read_text(encoding="utf-8"))


@lru_cache
def host_flag_aliases() -> dict[str, str]:
    """宿主机 /proc/cpuinfo 命名 → 字典规范命名（如 pni → sse3）。"""
    naming = load_cpu_dict().get("feature_naming", {}).get("host_cpuinfo", {})
    return {str(v).strip().lower(): str(k).strip().lower() for k, v in naming.items()}


def normalize_flags(flags: list[str]) -> set[str]:
    aliases = host_flag_aliases()
    return {aliases.get(str(f).strip().lower(), str(f).strip().lower()) for f in flags}


def isa_entry(arch: str) -> dict | None:
    key = normalize_arch(arch)
    entry = load_cpu_dict()["isa"].get(key)
    return entry


def baselines(arch: str) -> dict[str, dict]:
    entry = isa_entry(arch)
    return entry.get("baselines", {}) if entry else {}


def baseline_flags(arch: str, baseline: str) -> list[str]:
    return list(baselines(arch).get(baseline, {}).get("required_flags", []))


def detect_baseline(arch: str, visible_flags: list[str]) -> str | None:
    """按已验证基线计算 Guest 可见能力属于哪一档。

    采集器输出的是 /proc/cpuinfo 命名（例如 SSE3 记为 pni），必须先按字典别名归一，
    否则真实机器会被误判成低基线并导致复现计划错误阻断。
    """
    flags = normalize_flags(visible_flags)
    best: str | None = None
    for name, spec in sorted(baselines(arch).items()):
        if set(spec.get("required_flags", [])) <= flags:
            best = name
    return best


def missing_flags_for_baseline(arch: str, baseline: str, visible_flags: list[str]) -> list[str]:
    flags = normalize_flags(visible_flags)
    return sorted(set(baseline_flags(arch, baseline)) - flags)


def qemu_cpu_config(
    arch: str,
    *,
    baseline: str | None = None,
    model: str | None = None,
    hide_features: list[str] | None = None,
) -> dict[str, Any]:
    """生成虚拟 CPU 配置描述（交给 Host Agent 转成 libvirt XML）。

    禁止静默 host-passthrough：必须显式给出 model；host-passthrough 仅在调用方明确要求并记录风险时使用。
    """
    isa = isa_entry(arch)
    warnings: list[str] = []
    if isa is None:
        return {
            "arch": normalize_arch(arch),
            "model": model or "",
            "features": [],
            "supported": False,
            "warnings": [f"未登记的 ISA: {arch}"],
        }
    chosen_model = model
    if not chosen_model and baseline:
        chosen_model = isa.get("baselines", {}).get(baseline, {}).get("qemu_model")
    if not chosen_model:
        chosen_model = isa.get("named_models", {}).get("v2", {}).get("model") or ""
    if chosen_model == "host-passthrough":
        warnings.append("host-passthrough 暴露宿主机全部能力，无法复现低能力目标环境；仅用于对照实验")
    features = []
    for feature in hide_features or []:
        features.append({"name": feature, "policy": "disable"})
        warnings.append(
            f"隐藏 {feature} 只改变 Guest 可见能力与代码分支选择，不能保证该指令必触发 SIGILL；需指令探针实测"
        )
    if baseline and normalize_arch(arch) == "x86_64":
        required = baseline_flags(arch, baseline)
        missing_in_model = []  # 运行时由 Host Agent 查询 QEMU 实际支持情况
        warnings.append(f"目标基线 {baseline} 需要 {len(required)} 项能力，需在 Guest 内实测确认")
        if missing_in_model:
            warnings.append(f"model 缺少: {missing_in_model}")
    return {
        "arch": normalize_arch(arch),
        "model": chosen_model,
        "features": features,
        "baseline": baseline or "",
        "supported": True,
        "warnings": warnings,
    }


def parse_hwcap(hwcap_text: str) -> list[str]:
    return [token.strip().lower() for token in hwcap_text.replace(",", " ").split() if token.strip()]


def probe_definitions(arch: str) -> dict[str, dict]:
    isa = isa_entry(arch)
    return (isa or {}).get("probe_instructions", {})
