"""Guest 连接（P4-06）：临时 SSH key、SFTP、受控命令执行。

QEMU Guest Agent 仅作为辅助；没有 Agent 时使用 SSH 与 relay 端口。
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import posixpath
import re
import shlex
import stat
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

import paramiko
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from app.config import get_settings
from app.errors import ApiError
from app.storage.local import storage

FILE_ALLOWED_PREFIXES = ("/home/", "/opt/", "/srv/", "/tmp/", "/var/log/", "/var/tmp/", "/data/", "/root/")
FILE_DENIED = ("/etc/shadow", "/etc/sudoers", "/boot/", "/dev/", "/proc/", "/sys/", "/run/secrets/")
GUEST_TEXT_LIMIT = 1024 * 1024
_BINARY_CONTROLS = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def check_guest_path(path: str) -> str:
    if not path.startswith("/") or any(ord(character) < 32 or ord(character) == 127 for character in path):
        raise ApiError("INVALID_PATH", "必须使用绝对路径", status_code=400)
    normalized = posixpath.normpath(path)
    if normalized != path:
        raise ApiError("INVALID_PATH", "路径必须已规范化", status_code=400)
    if any(normalized.startswith(prefix) for prefix in FILE_DENIED):
        raise ApiError("FORBIDDEN_PATH", "该路径被策略禁止访问", status_code=403)
    if not any(normalized == prefix.rstrip("/") or normalized.startswith(prefix) for prefix in FILE_ALLOWED_PREFIXES):
        raise ApiError("FORBIDDEN_PATH", "仅允许在授权目录内操作文件", status_code=403)
    return normalized


def guest_directory_breadcrumbs(path: str) -> list[dict[str, str]]:
    root = next(prefix.rstrip("/") for prefix in FILE_ALLOWED_PREFIXES if path == prefix.rstrip("/") or path.startswith(prefix))
    ancestors = [{"path": root, "name": root}]
    remainder = path.removeprefix(root).strip("/")
    if remainder:
        for name in remainder.split("/"):
            root += "/" + name
            ancestors.append({"path": root, "name": name})
    return ancestors


@dataclass
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str
    duration_seconds: float


def generate_keypair(sandbox_id: int) -> tuple[str, str]:
    """生成实例专属 ed25519 密钥；私钥仅存于本地受控存储。"""
    key = ed25519.Ed25519PrivateKey.generate()
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.OpenSSH,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_ssh = key.public_key().public_bytes(
        encoding=serialization.Encoding.OpenSSH, format=serialization.PublicFormat.OpenSSH
    ).decode()
    rel = f"keys/sandbox-{sandbox_id}/id_ed25519"
    path = storage.object_path(rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(private_pem)
    os.chmod(path, 0o600)
    return rel, public_ssh


def private_key_path(sandbox_id: int, rel: str | None = None) -> Path:
    return storage.object_path(rel or f"keys/sandbox-{sandbox_id}/id_ed25519")


def pin_host_key(client: paramiko.SSHClient, host: str, port: int, public_key: str) -> None:
    """只接受从创建实例的受信 Agent 通道得到的公钥。旧实例须重建。"""
    try:
        kind, data, *_ = public_key.split()
        if kind != "ssh-ed25519":
            raise ValueError(kind)
        key = paramiko.Ed25519Key(data=base64.b64decode(data, validate=True))
    except (ValueError, paramiko.SSHException, EOFError) as exc:
        raise ApiError("SSH_HOST_KEY_REQUIRED", "缺少有效实例主机公钥，请核对 Agent 版本并重建实例", status_code=409) from exc
    client.get_host_keys().add(host if port == 22 else f"[{host}]:{port}", kind, key)
    client.set_missing_host_key_policy(paramiko.RejectPolicy())


def _check_remote_file(sftp: paramiko.SFTPClient, path: str, *, directory: bool = False) -> None:
    """Reject indirect paths and devices on Guest file endpoints before data transfer."""
    current = ""
    components = path.strip("/").split("/")
    for idx, part in enumerate(components):
        if part in {"", ".", ".."}:
            raise ApiError("INVALID_PATH", "非法文件路径", status_code=400)
        current += "/" + part
        try:
            attr = sftp.lstat(current)
        except FileNotFoundError:
            return
        mode = attr.st_mode or 0
        if directory or idx < len(components) - 1:
            safe = stat.S_ISDIR(mode)
        else:
            safe = stat.S_ISREG(mode)
        if not safe:
            raise ApiError("FORBIDDEN_PATH", "文件接口禁止符号链接和特殊设备", status_code=403)


def _decode_guest_text(data: bytes) -> str:
    if len(data) > GUEST_TEXT_LIMIT:
        raise ApiError("FILE_TOO_LARGE", "文件超过 1 MiB 在线编辑上限", status_code=413)
    if _BINARY_CONTROLS.search(data):
        raise ApiError("NOT_TEXT_FILE", "在线编辑仅支持 UTF-8 文本文件", status_code=415)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ApiError("NOT_TEXT_FILE", "在线编辑仅支持 UTF-8 文本文件", status_code=415) from exc


class GuestConnector:
    def __init__(
        self,
        *,
        host: str,
        port: int,
        username: str,
        key_path: Path,
        host_public_key: str,
        timeout: float = 20.0,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.key_path = key_path
        self.host_public_key = host_public_key
        self.settings = get_settings()
        self._client: paramiko.SSHClient | None = None

    def _connect(self) -> paramiko.SSHClient:
        client = paramiko.SSHClient()
        pin_host_key(client, self.host, self.port, self.host_public_key)
        key = paramiko.Ed25519Key.from_private_key_file(str(self.key_path))
        client.connect(
            hostname=self.host,
            port=self.port,
            username=self.username,
            pkey=key,
            timeout=15,
            banner_timeout=20,
            auth_timeout=20,
            allow_agent=False,
            look_for_keys=False,
        )
        transport = client.get_transport()
        if transport is not None:
            transport.set_keepalive(15)
        self._client = client
        return client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def exec(self, command: str, *, timeout: int = 300, sudo: bool = False,
             checkpoint: Callable[[], None] | None = None, input_data: bytes | None = None,
             capture_output: bool = True, on_output: Callable[[bytes, bytes], None] | None = None) -> CommandResult:
        """执行命令并返回真实退出码；超时会中断并报告。"""
        client = self._client or self._connect()
        if sudo:
            command = f"sudo -n bash -lc {_shell_quote(command)}"
        if checkpoint:
            checkpoint()
        started = time.time()
        stdin, stdout, stderr = client.exec_command(command, timeout=timeout, get_pty=False)
        channel = stdout.channel
        out, err = bytearray(), bytearray()
        limit = get_settings().job_log_max_bytes
        deadline = time.monotonic() + timeout
        next_checkpoint = time.monotonic() + 1
        next_update = time.monotonic()
        out_cursor = err_cursor = 0
        try:
            if input_data is not None:
                channel.sendall(input_data)
            stdin.channel.shutdown_write()
            while True:
                now = time.monotonic()
                if now >= deadline:
                    raise TimeoutError(f"Guest 执行超过 {timeout}s，需核对实际进程状态")
                if checkpoint and now >= next_checkpoint:
                    checkpoint()
                    next_checkpoint = now + 2
                if channel.recv_ready():
                    block = channel.recv(65536)
                    if capture_output:
                        out.extend(block)
                if channel.recv_stderr_ready():
                    block = channel.recv_stderr(65536)
                    if capture_output:
                        err.extend(block)
                if len(out) + len(err) > limit:
                    raise ApiError("OUTPUT_LIMIT", "Guest 命令输出超过上限，需核对实际进程状态", status_code=413)
                if on_output and now >= next_update and (len(out) > out_cursor or len(err) > err_cursor):
                    on_output(bytes(out[out_cursor:]), bytes(err[err_cursor:]))
                    out_cursor, err_cursor = len(out), len(err)
                    next_update = now + 1
                if not channel.recv_ready() and not channel.recv_stderr_ready():
                    if channel.exit_status_ready():
                        if channel.recv_ready() or channel.recv_stderr_ready():
                            continue
                        break
                    time.sleep(0.02)
            exit_code = channel.recv_exit_status()
        finally:
            channel.close()
        if exit_code < 0:
            raise ApiError("GUEST_SSH_RESULT_LOST", "SSH 会话已关闭，未收到 Guest 命令退出状态", status_code=502)
        if on_output and (len(out) > out_cursor or len(err) > err_cursor):
            on_output(bytes(out[out_cursor:]), bytes(err[err_cursor:]))
        return CommandResult(
            exit_code=exit_code,
            stdout=out.decode("utf-8", "replace"),
            stderr=err.decode("utf-8", "replace"),
            duration_seconds=round(time.time() - started, 3),
        )

    def exec_deployment_step(self, run_id: int, command: str, *, timeout: int,
                             checkpoint: Callable[[], None], run_as: str = "guest",
                             credentials: dict[str, bytes] | None = None,
                             on_unit: Callable[[str], None] | None = None,
                             on_output: Callable[[bytes, bytes], None] | None = None) -> CommandResult:
        unit = f"vvp-deploy-{run_id}-{uuid.uuid4().hex[:16]}"
        path = f"/tmp/{unit}.sh"
        private_path = f"/run/{unit}.sh" if run_as == "root" else ""
        credential_dir = f"/run/{unit}.inputs"
        payload = command.encode("utf-8")
        checkpoint()
        if on_unit:
            on_unit(unit)
        self.upload_bytes(payload, path, mode=0o600)
        arguments = [
            "sudo", "-n", "systemd-run", "--quiet", "--wait", "--pipe", "--collect", f"--unit={unit}",
            f"--uid={'0' if private_path else self.username}", f"--working-directory=/home/{self.username}",
            "--slice=system.slice", f"--property=KillMode={'control-group' if credentials else 'process'}",
            f"--property=RuntimeMaxSec={timeout + 15}s", "--property=TimeoutStopSec=5s",
        ]
        try:
            if private_path:
                install = shlex.join(["sudo", "-n", "install", "-m", "0600", "--", path, private_path])
                verify = shlex.join(["sudo", "-n", "sha256sum", "--", private_path])
                staged = self.exec(f"{install} && {verify}", timeout=20, checkpoint=checkpoint)
                expected = hashlib.sha256(payload).hexdigest()
                if staged.exit_code != 0 or staged.stdout.split(maxsplit=1)[0:1] != [expected]:
                    raise ApiError("DEPLOYMENT_SCRIPT_STAGING_FAILED", "Guest root 步骤脚本暂存校验失败", status_code=409)
            if credentials:
                self._stage_deployment_credentials(unit, credential_dir, credentials, timeout, checkpoint)
                arguments.extend(f"--property=LoadCredential={name}:{credential_dir}/{name}" for name in credentials)
            arguments.extend(("/bin/bash", private_path or path))
            result = self.exec(shlex.join(arguments), timeout=timeout, checkpoint=checkpoint,
                               capture_output=not credentials, on_output=None if credentials else on_output)
            if credentials:
                result.stdout = "已隐藏项目凭据步骤的命令输出"
            return result
        except Exception as failure:
            # A job may have lost SSH or its lease after making changes. Stop the named unit and
            # leave the deployment blocked for reconciliation even when termination can be verified.
            if isinstance(failure, (OSError, paramiko.SSHException)) or getattr(failure, "error_code", "") == "GUEST_SSH_RESULT_LOST":
                self.close()
            try:
                verified = self._stop_deployment_unit(unit)
            except (ApiError, OSError, paramiko.SSHException):
                verified = False
            if getattr(failure, "error_code", "") == "FENCED":
                raise
            status = "已停止并复核执行单元" if verified else "无法确认执行单元是否完全停止"
            raise ApiError("DEPLOYMENT_RECOVERY_REQUIRED", f"{status}（{unit}），请核对安装副作用", status_code=409,
                           details={"unit": unit, "unit_stopped": verified,
                                    "cause": getattr(failure, "error_code", type(failure).__name__)}) from failure
        finally:
            try:
                cleanup = ["sudo", "-n", "rm", "-f", "--", path, private_path] if private_path else ["rm", "-f", "--", path]
                if credentials:
                    self.exec(
                        shlex.join(["sudo", "-n", "rm", "-rf", "--", credential_dir]) + " && " +
                        shlex.join(["sudo", "-n", "systemctl", "stop", f"{unit}-inputs.timer"]), timeout=10,
                    )
                self.exec(shlex.join(cleanup), timeout=10)
            except (ApiError, OSError, paramiko.SSHException):
                pass

    def _stage_deployment_credentials(self, unit: str, directory: str, credentials: dict[str, bytes], timeout: int,
                                      checkpoint: Callable[[], None]) -> None:
        # The cleanup timer also covers worker process loss after the upload to Guest tmpfs.
        stage = [
            "umask 077",
            shlex.join(["systemd-run", "--quiet", "--collect", f"--unit={unit}-inputs",
                        f"--on-active={timeout + 90}s", "--timer-property=AccuracySec=1s", "/usr/bin/rm", "-rf", "--", directory]),
            shlex.join(["mkdir", "--", directory]),
        ]
        for name, data in credentials.items():
            destination = shlex.quote(f"{directory}/{name}")
            stage.extend((f"head -c {len(data)} > {destination}", f"test \"$(wc -c < {destination})\" -eq {len(data)}"))
        staged = self.exec(" && ".join(stage), timeout=25, sudo=True, checkpoint=checkpoint,
                           input_data=b"".join(credentials.values()), capture_output=False)
        if staged.exit_code:
            raise ApiError("DEPLOYMENT_CREDENTIAL_STAGING_FAILED", "Guest 项目凭据暂存失败", status_code=409)

    def deployment_unit_state(self, run_id: int, unit: str) -> str:
        if not re.fullmatch(rf"vvp-deploy-{run_id}-[0-9a-f]{{16}}", unit):
            return "unverified"
        service = shlex.quote(f"{unit}.service")
        events = shlex.quote(f"/sys/fs/cgroup/system.slice/{unit}.service/cgroup.events")
        result = self.exec(
            f"systemctl show --property=LoadState,ActiveState {service} && "
            f"test -r /sys/fs/cgroup/cgroup.controllers && "
            f"if test -e {events}; then cat {events}; else echo 'populated 0'; fi",
            timeout=8,
        )
        if result.exit_code != 0:
            return "unverified"
        lines = set(result.stdout.splitlines())
        if "populated 1" in lines or any(f"ActiveState={state}" in lines for state in
                                        ("active", "activating", "reloading", "deactivating")):
            return "active"
        if "populated 0" in lines and lines & {"ActiveState=inactive", "ActiveState=failed"}:
            return "not_present" if "LoadState=not-found" in lines else "stopped"
        return "unverified"

    def _stop_deployment_unit(self, unit: str) -> bool:
        service = shlex.quote(f"{unit}.service")
        events = shlex.quote(f"/sys/fs/cgroup/system.slice/{unit}.service/cgroup.events")
        check = self.exec(
            f"sudo -n systemctl kill --kill-who=all --signal=TERM {service} 2>/dev/null || true; "
            "sleep 1; "
            f"sudo -n systemctl kill --kill-who=all --signal=KILL {service} 2>/dev/null || true; "
            f"sudo -n systemctl stop {service} 2>/dev/null || true; "
            f"if test -e {events}; then grep -qx 'populated 0' {events} || exit 1; fi; "
            f"sudo -n systemctl show -p ActiveState --value {service}", timeout=20,
        )
        return check.exit_code == 0 and check.stdout.strip() in {"inactive", "failed"}

    def upload(self, local_path: Path, remote_path: str) -> None:
        client = self._client or self._connect()
        sftp = client.open_sftp()
        try:
            _check_remote_file(sftp, remote_path)
            sftp.put(str(local_path), remote_path)
            sftp.chmod(remote_path, 0o755)
        finally:
            sftp.close()

    def upload_bytes(self, data: bytes, remote_path: str, mode: int = 0o644) -> None:
        client = self._client or self._connect()
        sftp = client.open_sftp()
        try:
            _check_remote_file(sftp, remote_path)
            with sftp.open(remote_path, "wb") as fh:
                fh.write(data)
            sftp.chmod(remote_path, mode)
        finally:
            sftp.close()

    def download(self, remote_path: str, local_path: Path) -> None:
        client = self._client or self._connect()
        sftp = client.open_sftp()
        try:
            local_path.parent.mkdir(parents=True, exist_ok=True)
            sftp.get(remote_path, str(local_path))
        finally:
            sftp.close()

    def download_bytes(self, remote_path: str) -> bytes:
        client = self._client or self._connect()
        sftp = client.open_sftp()
        buf = io.BytesIO()
        try:
            _check_remote_file(sftp, remote_path)
            with sftp.open(remote_path, "rb") as fh:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    if buf.tell() + len(chunk) > 64 * 1024 * 1024:
                        raise ApiError("FILE_TOO_LARGE", "下载超过 64MiB 上限", status_code=413)
                    buf.write(chunk)
        finally:
            sftp.close()
        return buf.getvalue()

    def publish_file(self, source: BinaryIO, remote_path: str, size: int, digest: str, *, overwrite: bool,
                     checkpoint: Callable[[], None] | None = None, mode: int = 0o640,
                     on_progress: Callable[[int, int], None] | None = None) -> str:
        """Stage a file in the Guest and rename it after independent size and digest checks."""
        if checkpoint:
            checkpoint()
        parent = posixpath.dirname(remote_path)
        self.mkdir_p(parent)
        free = self.exec(f"df -Pk -- {shlex.quote(parent)}", timeout=30)
        try:
            free_bytes = int(free.stdout.strip().splitlines()[-1].split()[3]) * 1024
        except (ValueError, IndexError):
            free_bytes = -1
        if free.exit_code != 0 or free_bytes < size:
            raise ApiError("INSUFFICIENT_GUEST_SPACE", "Guest 文件系统空间不足或无法确认", status_code=409)
        temporary = posixpath.join(parent, ".vvp-transfer-" + uuid.uuid4().hex)
        client = self._client or self._connect()
        sftp = client.open_sftp()
        try:
            _check_remote_file(sftp, remote_path)
            if not overwrite:
                try:
                    sftp.lstat(remote_path)
                except FileNotFoundError:
                    pass
                else:
                    raise ApiError("FILE_EXISTS", "目标文件已存在，须先确认覆盖", status_code=409)
            sftp.get_channel().settimeout(45)
            processed = 0
            next_checkpoint = time.monotonic()
            with sftp.open(temporary, "wx", bufsize=256 * 1024) as target:
                target.set_pipelined()
                while block := source.read(256 * 1024):
                    if checkpoint and time.monotonic() >= next_checkpoint:
                        checkpoint()
                        next_checkpoint = time.monotonic() + 1
                    target.write(block)
                    processed += len(block)
                    if on_progress:
                        on_progress(processed, size)
            if sftp.lstat(temporary).st_size != size:
                raise ApiError("GUEST_TRANSFER_MISMATCH", "Guest 文件长度与登记值不一致", status_code=502)
            check = self.exec(f"sha256sum -- {shlex.quote(temporary)}", timeout=600, checkpoint=checkpoint)
            actual = check.stdout.split()[0] if check.exit_code == 0 and check.stdout.strip() else ""
            if actual != digest:
                raise ApiError("GUEST_TRANSFER_MISMATCH", "Guest 文件摘要与登记值不一致", status_code=502,
                               details={"expected": digest, "remote": actual})
            sftp.chmod(temporary, mode)
            _check_remote_file(sftp, remote_path)
            if checkpoint:
                checkpoint()
            if overwrite:
                sftp.posix_rename(temporary, remote_path)
            else:
                sftp.rename(temporary, remote_path)
            return actual
        finally:
            try:
                sftp.remove(temporary)
            except OSError:
                pass
            sftp.close()

    def open_file_stream(self, remote_path: str):
        client = self._client or self._connect()
        sftp = client.open_sftp()
        try:
            sftp.get_channel().settimeout(45)
            _check_remote_file(sftp, remote_path)
            handle = sftp.open(remote_path, "rb", bufsize=256 * 1024)
            info = handle.stat()
            if not stat.S_ISREG(info.st_mode or 0):
                handle.close()
                raise ApiError("FORBIDDEN_PATH", "文件接口禁止特殊设备", status_code=403)
            return sftp, handle, info.st_size
        except Exception:
            sftp.close()
            raise

    def listdir(self, path: str) -> list[dict[str, Any]]:
        client = self._client or self._connect()
        sftp = client.open_sftp()
        try:
            _check_remote_file(sftp, path, directory=True)
            entries = []
            for attr in sftp.listdir_attr(path):
                entries.append(
                    {
                        "name": attr.filename,
                        "path": path.rstrip("/") + "/" + attr.filename,
                        "is_dir": attr.st_mode is not None and (attr.st_mode & 0o040000) != 0,
                        "size": attr.st_size or 0,
                        "mode": oct(attr.st_mode or 0),
                        "mtime": attr.st_mtime,
                    }
                )
            return sorted(entries, key=lambda e: (not e["is_dir"], e["name"]))
        finally:
            sftp.close()

    def read_text(self, path: str) -> str:
        client = self._client or self._connect()
        sftp = client.open_sftp()
        try:
            sftp.get_channel().settimeout(45)
            _check_remote_file(sftp, path)
            with sftp.open(path, "rb") as fh:
                if not stat.S_ISREG(fh.stat().st_mode or 0):
                    raise ApiError("FORBIDDEN_PATH", "文件接口禁止特殊设备", status_code=403)
                return _decode_guest_text(fh.read(GUEST_TEXT_LIMIT + 1))
        finally:
            sftp.close()

    def write_text(self, path: str, content: str, expected_sha256: str | None = None) -> dict:
        data = content.encode("utf-8")
        _decode_guest_text(data)
        digest = hashlib.sha256(data).hexdigest()
        temporary = posixpath.join(posixpath.dirname(path), ".vvp-text-" + uuid.uuid4().hex)
        client = self._client or self._connect()
        sftp = client.open_sftp()
        staged = False
        try:
            sftp.get_channel().settimeout(45)
            _check_remote_file(sftp, path)
            with sftp.open(temporary, "wx") as output:
                staged = True
                output.chmod(0o600)
                output.write(data)
            sftp.chmod(temporary, 0o640)
            _check_remote_file(sftp, path)
            try:
                current = sftp.open(path, "r+b")
            except FileNotFoundError as exc:
                if expected_sha256 is not None:
                    raise ApiError("GUEST_FILE_CHANGED", "文件已移除，请重新打开目录", status_code=409) from exc
                sftp.rename(temporary, path)
            else:
                with current:
                    original = current.stat()
                    if not stat.S_ISREG(original.st_mode or 0):
                        raise ApiError("FORBIDDEN_PATH", "文件接口禁止特殊设备", status_code=403)
                    previous = current.read(GUEST_TEXT_LIMIT + 1)
                _decode_guest_text(previous)
                if expected_sha256 is not None and expected_sha256 != hashlib.sha256(previous).hexdigest():
                    raise ApiError("GUEST_FILE_CHANGED", "文件内容已变化，请重新打开文件再保存", status_code=409)
                proposed = sftp.stat(temporary)
                if (original.st_uid, original.st_gid) != (proposed.st_uid, proposed.st_gid):
                    sftp.chown(temporary, original.st_uid, original.st_gid)
                sftp.chmod(temporary, original.st_mode & 0o777)
                _check_remote_file(sftp, path)
                sftp.posix_rename(temporary, path)
            staged = False
            return {"bytes": len(data), "sha256": digest}
        finally:
            if staged:
                with suppress(OSError):
                    sftp.remove(temporary)
            sftp.close()

    def mkdir_p(self, path: str) -> None:
        client = self._client or self._connect()
        sftp = client.open_sftp()
        try:
            _check_remote_file(sftp, path, directory=True)
            parts = [p for p in path.strip("/").split("/") if p]
            current = ""
            for part in parts:
                current += "/" + part
                try:
                    sftp.stat(current)
                except IOError:
                    sftp.mkdir(current)
        finally:
            sftp.close()

    def wait_ready(self, *, timeout: float = 300, interval: float = 3.0) -> None:
        deadline = time.time() + timeout
        last_error = ""
        while time.time() < deadline:
            try:
                result = self.exec("echo ready", timeout=15)
                if result.exit_code == 0 and "ready" in result.stdout:
                    return
            except Exception as exc:  # 连接失败继续等待（cloud-init 可能未完成）
                last_error = str(exc)
            finally:
                self.close()
            time.sleep(interval)
        raise ApiError(
            "GUEST_SSH_TIMEOUT",
            "Guest SSH 在超时时间内不可用",
            status_code=504,
            details={"last_error": last_error, "host": self.host, "port": self.port},
        )


def _shell_quote(value: str) -> str:
    return "'" + value.replace("'", "'\"'\"'") + "'"
