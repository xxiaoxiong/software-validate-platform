"""Versioned, allowlisted Guest profile actions and independent measurements."""
from __future__ import annotations

import shlex
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.sandbox.guest import GuestConnector


class SystemProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(default=1, ge=1, le=1)
    timezone: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+)*$", max_length=100)
    vm_swappiness: int | None = Field(default=None, ge=0, le=100)
    startup_repairs: int | None = Field(default=None, ge=1, le=2)


def profile_targets(profile: SystemProfile) -> tuple[tuple[str, str, str], ...]:
    targets = []
    if profile.timezone:
        targets.append(("param.timezone", profile.timezone, "timedatectl show -p Timezone --value"))
    if profile.vm_swappiness is not None:
        targets.append(("param.sysctl.vm.swappiness", str(profile.vm_swappiness), "sysctl -n vm.swappiness"))
    return tuple(targets)


def apply_system_profile(connector: GuestConnector, profile: SystemProfile) -> list[dict[str, Any]]:
    commands = {}
    if profile.timezone:
        zone = shlex.quote(profile.timezone)
        commands["param.timezone"] = f"test -f /usr/share/zoneinfo/{zone} && sudo -n timedatectl set-timezone {zone}"
    if profile.vm_swappiness is not None:
        setting = shlex.quote(f"vm.swappiness={profile.vm_swappiness}")
        commands["param.sysctl.vm.swappiness"] = (
            f"printf '%s\n' {setting} | sudo -n tee /etc/sysctl.d/90-vvp-system-profile.conf >/dev/null"
            f" && sudo -n sysctl -w {setting}"
        )
    rows = []
    for key, requested, probe in profile_targets(profile):
        before = connector.exec(probe, timeout=30)
        configured = connector.exec(commands[key], timeout=60)
        after = connector.exec(probe, timeout=30)
        rows.append({
            "key": key, "requested": requested, "before": before.stdout.strip() if before.exit_code == 0 else None,
            "applied": configured.exit_code == 0, "measured": after.stdout.strip() if after.exit_code == 0 else None,
            "command": commands[key], "exit_code": configured.exit_code, "probe_exit_code": after.exit_code,
            "error": configured.stderr[-500:],
        })
    return rows


def measure_system_profile(connector: GuestConnector, profile: SystemProfile) -> list[dict[str, Any]]:
    result = []
    for key, target, command in profile_targets(profile):
        check = connector.exec(command, timeout=30)
        current = check.stdout.strip() if check.exit_code == 0 else None
        result.append({
            "key": key, "enforced": True, "requested": target, "measured": current, "command": command,
            "exit_code": check.exit_code, "status": "MATCH" if current == target else "MISMATCH",
        })
    return result
