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

    def _exports(self) -> str:
        variables = self.spec.get("variables") or {}
        return "".join(f"export {shlex.quote(name + '=' + value)}\n" for name, value in variables.items())

    def run(self, context: dict[str, Any]) -> ExecutionResult:
        steps: list[StepResult] = []
        artifact: Artifact = context["artifact"]
        bundle_files: list[dict[str, Any]] = context.get("bundle_files") or []
        remote_dir = str(self.spec.get("remote_dir", "/opt/vvp-app"))
        artifact_path = str(self.spec.get("artifact_path", f"{remote_dir}/{artifact.name}"))
        work_dir = str(self.spec.get("work_dir") or "").strip("/")
        workdir = f"{remote_dir}/{work_dir}" if work_dir else remote_dir
        compose_file = str(self.spec.get("compose_file", "docker-compose.yml"))
        env_file = str(self.spec.get("env_file") or "")
        project_name = str(self.spec.get("project_name") or "")
        docker = str(self.spec.get("docker_cmd") or "sudo docker")
        exports = self._exports()
        strategy = str(self.spec.get("install_strategy") or "compose")
        if strategy != "compose":
            # 非内置 Compose 策略：仅执行声明的前置/自定义步骤，不偷偷执行内置 Docker 流程
            steps.append(self.preflight())
            steps.extend(self.recipe_steps())
            return ExecutionResult(success=True, steps=steps, facts={"strategy": strategy})

        steps.append(self.preflight())
        install = self.spec.get("install_docker")
        presence = self._run_step(
            "docker-presence",
            f"if command -v docker >/dev/null 2>&1; then {docker} version --format '{{{{.Server.Version}}}}'; "
            f"{docker} compose version --short 2>/dev/null || {docker}-compose --version; else echo DOCKER_ABSENT; exit 3; fi",
            timeout=120,
            required=not bool(install),
        )
        steps.append(presence)
        if presence.exit_code != 0:
            steps.append(self._run_step("install-docker", str(install), timeout=DOCKER_INSTALL_TIMEOUT))
            steps.append(self._run_step("verify-docker", f"{docker} version --format '{{{{.Server.Version}}}}'", timeout=180))

        steps.append(self._run_step("prepare-dir", f"sudo mkdir -p {shlex.quote(remote_dir)} && sudo chown $(id -u):$(id -g) {shlex.quote(remote_dir)}", timeout=120))
        if bundle_files:
            image_files = [entry for entry in bundle_files if entry.get("kind") in {"docker-archive", "oci-image"}]
            if not image_files and not self.spec.get("skip_load", False):
                steps.append(self._run_step("load-images", "echo NO_DOCKER_IMAGE_ARCHIVE; exit 3", timeout=30, required=False))
            for index, entry in enumerate(image_files, start=1):
                steps.append(self._run_step(
                    f"load-image-{index}",
                    f"set -e; cd {shlex.quote(remote_dir)}; {exports}{docker} load -i {shlex.quote(entry['remote_path'])}",
                    timeout=1800,
                    required=not self.spec.get("skip_load", False),
                ))
        else:
            steps.append(
                self._run_step(
                    "load-image",
                    f"set -e; cd {shlex.quote(remote_dir)}; {exports}{docker} load -i {shlex.quote(artifact_path)}",
                    timeout=1800,
                    required=artifact.kind in {"docker-archive"} and not self.spec.get("skip_load", False),
                )
            )
        steps.extend(self.recipe_steps())
        if self.spec.get("compose_content"):
            content = str(self.spec["compose_content"])
            if self.before_step:
                self.before_step()
            self.connector.write_text(f"{remote_dir}/{compose_file}", content)
            step = StepResult("write-compose", "write compose file", 0, f"{len(content.encode('utf-8'))} bytes", "", 0.0, "file")
            if self.on_step is not None:
                self.on_step(step)
            steps.append(step)
        if not self.spec.get("compose_content") and bundle_files:
            compose_target = f"{workdir}/{compose_file}"
            exists = self.connector.exec(f"test -f {shlex.quote(compose_target)} && echo EXISTS || echo MISSING", timeout=30)
            if "EXISTS" not in exists.stdout:
                steps.append(self._run_step("compose-file", f"test -f {shlex.quote(compose_target)}", timeout=30))
                raise StepFailure(steps[-1])
        compose_parts = [docker, "compose"]
        if project_name:
            compose_parts += ["-p", shlex.quote(project_name)]
        compose_parts += ["-f", shlex.quote(compose_file)]
        if env_file:
            compose_parts += ["--env-file", shlex.quote(env_file)]
        cfg = " ".join(compose_parts)
        steps.append(
            self._run_step(
                "compose-config",
                f"cd {shlex.quote(workdir)} && {exports}{cfg} config --quiet",
                timeout=180,
            )
        )
        # 在 up 前核对实际载入的每个镜像与 Guest ISA，禁止靠透明架构翻译通过。
        inspect = self._run_step(
            "image-architecture",
            f"set -e; cd {shlex.quote(workdir)}; images=$({exports}{cfg} config --images); test -n \"$images\"; "
            'arch=$(uname -m); case $arch in x86_64) arch=amd64;; aarch64) arch=arm64;; esac; '
            'for image in $images; do sudo docker image inspect --format "{{.Id}} {{.Os}}/{{.Architecture}}" "$image"; '
            'test "$(sudo docker image inspect --format "{{.Os}}/{{.Architecture}}" "$image")" = "linux/$arch"; done',
        )
        steps.append(inspect)
        offline_flags = " --pull never --no-build" if self.spec.get("offline_only") else ""
        up = self._run_step(
            "compose-up",
            f"cd {shlex.quote(workdir)} && {exports}{cfg} up -d --remove-orphans{offline_flags}",
            timeout=1800,
        )
        steps.append(up)
        time.sleep(int(self.spec.get("settle_seconds", 5)))
        state_step = self._run_step(
            "container-state",
            "sudo docker ps --format '{{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}'",
            timeout=120,
        )
        steps.append(state_step)
        logs_step = self._run_step(
            "compose-logs",
            f"cd {shlex.quote(workdir)} && {exports}{cfg} logs --tail=120 --no-color 2>&1 | tail -120",
            timeout=120,
            required=False,
        )
        steps.append(logs_step)
        digest_step = self._run_step(
            "image-digest",
            "sudo docker images --digests --format '{{.Repository}}\t{{.Tag}}\t{{.Digest}}\t{{.ID}}'",
            timeout=120,
            required=False,
        )
        steps.append(digest_step)
        docker_version = ""
        for step in steps:
            if step.name in {"docker-presence", "install-docker", "verify-docker"}:
                docker_version = _extract(step.stdout, r"\d+\.\d+\.\d+") or docker_version
        facts = {
            "docker_version": docker_version,
            "verified_images": inspect.stdout.strip().splitlines(),
            "containers": state_step.stdout.strip().splitlines(),
            "images": digest_step.stdout.strip().splitlines(),
            "compose_logs_tail": logs_step.stdout[-4000:],
        }
        return ExecutionResult(success=True, steps=steps, facts=facts)


class NativeAdapter(DeploymentExecutor):
    mode = "native"

    def run(self, context: dict[str, Any]) -> ExecutionResult:
        steps: list[StepResult] = []
        artifact: Artifact = context["artifact"]
        bundle_files: list[dict[str, Any]] = context.get("bundle_files") or []
        remote_dir = str(self.spec.get("remote_dir", "/opt/vvp-app"))
        artifact_path = str(self.spec.get("artifact_path", f"{remote_dir}/{artifact.name}"))
        strategy = str(self.spec.get("install_strategy") or "")

        steps.append(self.preflight())
        steps.append(self._run_step("prepare-dir", f"sudo mkdir -p {shlex.quote(remote_dir)} && sudo chown $(id -u):$(id -g) {shlex.quote(remote_dir)}", timeout=120))
        if self.spec.get("ensure_docker"):
            # 自管 Docker 脚本：只保障运行时，不加载镜像、不启动 Compose（由安装脚本唯一执行）
            docker = str(self.spec.get("docker_cmd") or "sudo docker")
            install = self.spec.get("install_docker")
            presence = self._run_step(
                "docker-presence",
                f"if command -v docker >/dev/null 2>&1; then {docker} version --format '{{{{.Server.Version}}}}'; "
                f"{docker} compose version --short 2>/dev/null || {docker}-compose --version; else echo DOCKER_ABSENT; exit 3; fi",
                timeout=120, required=not bool(install),
            )
            steps.append(presence)
            if presence.exit_code != 0:
                steps.append(self._run_step("install-docker-runtime", str(install), timeout=DOCKER_INSTALL_TIMEOUT))
                steps.append(self._run_step("verify-docker", f"{docker} version --format '{{{{.Server.Version}}}}'", timeout=180))
        if not strategy:
            # 历史单制品配方：沿用按类型自动安装/解包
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
        # 脚本/命令模式由安装脚本或用户命令自行管理安装（包括 dpkg/rpm/docker），不重复安装
        steps.extend(self.recipe_steps())
        if self.spec.get("service"):
            service = str(self.spec["service"])
            steps.append(self._run_step("systemctl-start", f"sudo systemctl daemon-reload && sudo systemctl enable --now {shlex.quote(service)}", timeout=300))
            steps.append(self._run_step("systemctl-status", f"systemctl is-active {shlex.quote(service)} && systemctl status --no-pager -l {shlex.quote(service)} | head -30", timeout=120))
        facts = {
            "processes": self.connector.exec("ps -eo pid,comm --sort=-%cpu | head -15", timeout=60).stdout.strip().splitlines(),
            "listening": self.connector.exec("ss -lntp 2>/dev/null | head -30 || netstat -lntp 2>/dev/null | head -30", timeout=60).stdout.strip().splitlines(),
        }
        if strategy in {"script", "commands"} or bundle_files:
            containers = self.connector.exec(
                "if command -v docker >/dev/null 2>&1; then sudo docker ps --format '{{.Names}}\\t{{.Status}}\\t{{.Ports}}' 2>/dev/null | head -20; fi",
                timeout=30,
            )
            facts["containers"] = containers.stdout.strip().splitlines()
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
