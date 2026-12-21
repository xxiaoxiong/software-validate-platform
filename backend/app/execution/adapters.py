"""部署执行器（P5）。

- DockerAdapter：Guest 内安装/校验 Docker、导入离线镜像或授权拉取、执行 compose。
- NativeAdapter：Guest 内执行 rpm/deb/tar/脚本与 systemd 启动。
两条链路彼此独立，原生部署绝不暗中走 Docker。
"""
from __future__ import annotations

import shlex
import time
from dataclasses import dataclass, field
from typing import Any

from app.errors import ApiError
from app.models import Artifact, DeploymentRecipe, Sandbox
from app.sandbox.guest import GuestConnector

DOCKER_INSTALL_TIMEOUT = 900


def ensure_offline_network(sandbox: Sandbox, recipe: DeploymentRecipe) -> None:
    if (recipe.spec or {}).get("offline_only") and (sandbox.network_config or {}).get("mode") != "isolated":
        raise ApiError("OFFLINE_NETWORK_REQUIRED", "离线配方需要隔离网络模式的 Guest", status_code=409)


def ensure_diagnostic_scope(sandbox: Sandbox, diagnostic_mode: bool) -> None:
    if sandbox.backend == "tcg" and not diagnostic_mode:
        raise ApiError("TCG_DIAGNOSTIC_REQUIRED", "TCG 沙箱只允许明确选择诊断运行", status_code=409)


@dataclass
class StepResult:
    name: str
    command: str
    exit_code: int | None
    stdout: str
    stderr: str
    duration_seconds: float
    kind: str = "shell"
    required: bool = True
    expected_exit_code: int = 0
    run_as: str = "guest"

    @property
    def status(self) -> str:
        if self.exit_code == self.expected_exit_code:
            return "SUCCEEDED"
        return "FAILED" if self.required else "WARNING"


@dataclass
class ExecutionResult:
    success: bool
    steps: list[StepResult] = field(default_factory=list)
    facts: dict[str, Any] = field(default_factory=dict)
    error: str = ""


class DeploymentExecutor:
    mode: str = "abstract"

    def __init__(self, connector: GuestConnector, sandbox: Sandbox, recipe: DeploymentRecipe) -> None:
        self.connector = connector
        self.sandbox = sandbox
        self.recipe = recipe
        self.spec = recipe.spec or {}
        self.before_step = None
        self.on_step = None  # 由编排层注入，用于逐步持久化
        self.run_command = self._execute_command
        self.credentials: dict[str, bytes] = {}

    def run(self, context: dict[str, Any]) -> ExecutionResult:
        raise NotImplementedError

    # --- 公共步骤 ---------------------------------------------------------
    def _execute_command(self, name: str, command: str, *, timeout: int, run_as: str, credentials: dict[str, bytes]):
        if credentials:
            raise RuntimeError("项目凭据需要托管步骤执行器")
        if run_as == "root":
            command = shlex.join(["sudo", "-n", "/bin/bash", "-c", command])
        return self.connector.exec(command, timeout=timeout)

    def recipe_steps(self) -> list[StepResult]:
        variables = self.spec.get("variables") or {}
        exports = "".join(f"export {shlex.quote(name + '=' + value)}\n" for name, value in variables.items())
        return [
            self._run_step(str(step.get("name", "step")), exports + str(step["command"]), timeout=int(step.get("timeout_seconds", 600)),
                           required=step.get("required", True), run_as=step.get("run_as", "guest"),
                           expected_exit_code=step.get("expected_exit_code", 0),
                           credentials={name: self.credentials[name] for name in step.get("credential_refs", [])})
            for step in self.spec.get("steps", [])
        ]

    def _run_step(self, name: str, command: str, *, timeout: int = 600, required: bool = True,
                  run_as: str = "guest", expected_exit_code: int = 0, credentials: dict[str, bytes] | None = None) -> StepResult:
        if self.before_step:
            self.before_step()
        result = self.run_command(name, command, timeout=timeout, run_as=run_as, credentials=credentials or {})
        step = StepResult(
            name=name,
            command=command,
            exit_code=result.exit_code,
            stdout=result.stdout[-20000:],
            stderr=result.stderr[-20000:],
            duration_seconds=result.duration_seconds,
            required=required,
            expected_exit_code=expected_exit_code,
            run_as=run_as,
        )
        if self.on_step is not None:
            self.on_step(step)
        if required and step.status != "SUCCEEDED":
            raise StepFailure(step)
        return step

    def preflight(self) -> StepResult:
        return self._run_step(
            "preflight",
            "set -e; uname -a; cat /etc/os-release | head -5; id; df -h / /var 2>/dev/null | head -6",
            timeout=120,
        )


class StepFailure(Exception):
    def __init__(self, step: StepResult) -> None:
        super().__init__(f"步骤失败: {step.name} (exit={step.exit_code}, expected={step.expected_exit_code})")
        self.step = step


class DockerAdapter(DeploymentExecutor):
    mode = "docker"

    def run(self, context: dict[str, Any]) -> ExecutionResult:
        steps: list[StepResult] = []
        artifact: Artifact = context["artifact"]
        remote_dir = str(self.spec.get("remote_dir", "/opt/vvp-app"))
        artifact_path = str(self.spec.get("artifact_path", f"{remote_dir}/{artifact.name}"))
        compose_file = str(self.spec.get("compose_file", "docker-compose.yml"))
        docker = str(self.spec.get("docker_cmd") or "sudo docker")

        steps.append(self.preflight())
        steps.extend(self.recipe_steps())
        install = self.spec.get("install_docker")
        steps.append(
            self._run_step(
                "docker-presence",
                f"if command -v docker >/dev/null 2>&1; then {docker} version --format '{{{{.Server.Version}}}}'; "
                f"{docker} compose version --short 2>/dev/null || {docker}-compose --version; else echo DOCKER_ABSENT; exit 3; fi",
                timeout=120,
                required=not bool(install),
            )
        )
        if steps[-1].exit_code != 0:
            steps.append(self._run_step("install-docker", str(install), timeout=DOCKER_INSTALL_TIMEOUT))
            steps.append(self._run_step("verify-docker", f"{docker} version --format '{{{{.Server.Version}}}}'", timeout=180))

        steps.append(self._run_step("prepare-dir", f"sudo mkdir -p {shlex.quote(remote_dir)} && sudo chown $(id -u):$(id -g) {shlex.quote(remote_dir)}", timeout=120))
        steps.append(
            self._run_step(
                "load-image",
                f"set -e; cd {shlex.quote(remote_dir)}; sudo docker load -i {shlex.quote(artifact_path)}",
                timeout=1800,
                required=artifact.kind in {"docker-archive"} and not self.spec.get("skip_load", False),
            )
        )
        if self.spec.get("compose_content"):
            content = str(self.spec["compose_content"])
            if self.before_step:
                self.before_step()
            self.connector.write_text(f"{remote_dir}/{compose_file}", content)
            step = StepResult("write-compose", "write compose file", 0, f"{len(content.encode('utf-8'))} bytes", "", 0.0, "file")
            if self.on_step is not None:
                self.on_step(step)
            steps.append(step)
        steps.append(
            self._run_step(
                "compose-config",
                f"cd {shlex.quote(remote_dir)} && sudo docker compose -f {shlex.quote(compose_file)} config --quiet",
                timeout=180,
            )
        )
        # 在 up 前核对实际载入的每个镜像与 Guest ISA，禁止靠透明架构翻译通过。
        cfg = f"sudo docker compose -f {shlex.quote(compose_file)}"
        inspect = self._run_step(
            "image-architecture",
            f"set -e; cd {shlex.quote(remote_dir)}; images=$({cfg} config --images); test -n \"$images\"; "
            'arch=$(uname -m); case $arch in x86_64) arch=amd64;; aarch64) arch=arm64;; esac; '
            'for image in $images; do sudo docker image inspect --format "{{.Id}} {{.Os}}/{{.Architecture}}" "$image"; '
            'test "$(sudo docker image inspect --format "{{.Os}}/{{.Architecture}}" "$image")" = "linux/$arch"; done',
        )
        steps.append(inspect)
        offline_flags = " --pull never --no-build" if self.spec.get("offline_only") else ""
        up = self._run_step(
            "compose-up",
            f"cd {shlex.quote(remote_dir)} && sudo docker compose -f {shlex.quote(compose_file)} up -d --remove-orphans{offline_flags}",
            timeout=1800,
        )
        steps.append(up)
        time.sleep(int(self.spec.get("settle_seconds", 5)))
        steps.append(
            self._run_step(
                "container-state",
                "sudo docker ps --format '{{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}'",
                timeout=120,
            )
        )
        steps.append(
            self._run_step(
                "image-digest",
                "sudo docker images --digests --format '{{.Repository}}\t{{.Tag}}\t{{.Digest}}\t{{.ID}}'",
                timeout=120,
                required=False,
            )
        )
        docker_version = ""
        for step in steps:
            if step.name in {"docker-presence", "install-docker", "verify-docker"}:
                docker_version = _extract(step.stdout, r"\d+\.\d+\.\d+") or docker_version
        facts = {
            "docker_version": docker_version,
            "verified_images": inspect.stdout.strip().splitlines(),
            "containers": steps[-2].stdout.strip().splitlines(),
            "images": steps[-1].stdout.strip().splitlines(),
        }
        return ExecutionResult(success=True, steps=steps, facts=facts)


class NativeAdapter(DeploymentExecutor):
    mode = "native"

    def run(self, context: dict[str, Any]) -> ExecutionResult:
        steps: list[StepResult] = []
        artifact: Artifact = context["artifact"]
        remote_dir = str(self.spec.get("remote_dir", "/opt/vvp-app"))
        artifact_path = str(self.spec.get("artifact_path", f"{remote_dir}/{artifact.name}"))

        steps.append(self.preflight())
        steps.append(self._run_step("prepare-dir", f"sudo mkdir -p {shlex.quote(remote_dir)} && sudo chown $(id -u):$(id -g) {shlex.quote(remote_dir)}", timeout=120))
        if artifact.kind == "rpm":
            steps.append(self._run_step("install-rpm", f"sudo rpm -Uvh --replacepkgs {shlex.quote(artifact_path)}", timeout=1800))
        elif artifact.kind == "deb":
            fallback = "" if self.spec.get("offline_only") else " || sudo env DEBIAN_FRONTEND=noninteractive apt-get -f install -y"
            steps.append(
                self._run_step(
                    "install-deb",
                    f"sudo env DEBIAN_FRONTEND=noninteractive dpkg -i {shlex.quote(artifact_path)}{fallback}",
                    timeout=1800,
                )
            )
        elif artifact.kind == "offline-bundle":
            steps.append(self._run_step("unpack-bundle", f"sudo tar -xzf {shlex.quote(artifact_path)} -C {shlex.quote(remote_dir)}", timeout=900))
        steps.extend(self.recipe_steps())
        if self.spec.get("service"):
            service = str(self.spec["service"])
            steps.append(self._run_step("systemctl-start", f"sudo systemctl daemon-reload && sudo systemctl enable --now {shlex.quote(service)}", timeout=300))
            steps.append(self._run_step("systemctl-status", f"systemctl is-active {shlex.quote(service)} && systemctl status --no-pager -l {shlex.quote(service)} | head -30", timeout=120))
        facts = {
            "processes": self.connector.exec("ps -eo pid,comm --sort=-%cpu | head -15", timeout=60).stdout.strip().splitlines(),
            "listening": self.connector.exec("ss -lntp 2>/dev/null | head -30 || netstat -lntp 2>/dev/null | head -30", timeout=60).stdout.strip().splitlines(),
        }
        return ExecutionResult(success=True, steps=steps, facts=facts)

def adapter_for(mode: str, connector: GuestConnector, sandbox: Sandbox, recipe: DeploymentRecipe) -> DeploymentExecutor:
    if mode == "docker":
        return DockerAdapter(connector, sandbox, recipe)
    if mode == "native":
        return NativeAdapter(connector, sandbox, recipe)
    raise ApiError("INVALID_MODE", f"未知部署模式 {mode}", status_code=400)


def _extract(text: str, pattern: str) -> str:
    import re

    match = re.search(pattern, text)
    return match.group(0) if match else ""
