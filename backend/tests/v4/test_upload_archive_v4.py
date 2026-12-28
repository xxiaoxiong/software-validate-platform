from __future__ import annotations

import hashlib
import io
import stat
import tarfile
import uuid
import zipfile

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Artifact, AuditLog
from app.product.analysis import analyze_file
from app.product.finalize import _archive_rejection_reason
from app.storage.local import storage
from tests.upload_finalize_helper import complete_and_finalize


def _write_zip(entries: list[tuple]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for entry in entries:
            if len(entry) == 2:
                name, data = entry
                zf.writestr(name, data)
            else:
                info, data = entry
                zf.writestr(info, data)
    return buf.getvalue()


def _make_bomb_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        info = zipfile.ZipInfo("bomb-zeros.bin")
        info.compress_type = zipfile.ZIP_DEFLATED
        with zf.open(info, mode="w") as stream:
            chunk = b"\x00" * (5 * 1024 * 1024)
            for _ in range(54):  # 270 MiB 展开量 > 256 MiB 阈值且压缩比 > 500
                stream.write(chunk)
    return buf.getvalue()


def test_zip_slip_and_absolute_paths_rejected_without_touching_disk(tmp_path):
    escape_name = f"escape-{uuid.uuid4().hex[:8]}.txt"
    raw = _write_zip([(f"../{escape_name}", b"pwned"), (f"sub/../../{escape_name}", b"pwned2"), ("/etc/evil.conf", b"x")])
    path = tmp_path / "slip.zip"
    path.write_bytes(raw)
    result = analyze_file(str(path), "zip", "slip.zip")
    assert result["status"] == "UNVERIFIED"
    assert result["safety"]["safe_to_deploy"] is False and result["safety"]["violations"]
    assert any("路径" in v for v in result["safety"]["violations"])
    assert not (tmp_path / escape_name).exists()
    assert not (tmp_path.parent / escape_name).exists()
    # kind="binary"（.zip 默认推断类型）也必须走 ZIP 安全扫描而非普通二进制路径
    result_bin = analyze_file(str(path), "binary", "slip.zip")
    assert result_bin["safety"]["safe_to_deploy"] is False and result_bin["status"] == "UNVERIFIED"


def test_zip_symlink_and_special_device_rejected(tmp_path):
    link = zipfile.ZipInfo("links/run.sh")
    link.create_system = 3
    link.external_attr = 0o120777 << 16
    link.compress_type = zipfile.ZIP_STORED
    raw = _write_zip([(link, b"/etc/passwd")])
    path = tmp_path / "link.zip"
    path.write_bytes(raw)
    result = analyze_file(str(path), "zip", "link.zip")
    assert result["status"] == "UNVERIFIED" and result["safety"]["safe_to_deploy"] is False
    assert any("符号链接" in v for v in result["safety"]["violations"])

    fifo = zipfile.ZipInfo("special/fifo")
    fifo.create_system = 3
    fifo.external_attr = (stat.S_IFIFO | 0o644) << 16
    raw_fifo = _write_zip([(fifo, b"")])
    fifo_path = tmp_path / "fifo.zip"
    fifo_path.write_bytes(raw_fifo)
    fifo_res = analyze_file(str(fifo_path), "offline-bundle", "fifo.zip")
    assert fifo_res["safety"]["safe_to_deploy"] is False and fifo_res["status"] == "UNVERIFIED"


def test_zip_compression_bomb_rejected_metadata_only(tmp_path):
    raw = _make_bomb_zip()
    assert len(raw) * 500 < 270 * 1024 * 1024
    path = tmp_path / "bomb.zip"
    path.write_bytes(raw)
    result = analyze_file(str(path), "tar", "bomb.zip")
    assert result["safety"]["safe_to_deploy"] is False and result["status"] == "UNVERIFIED"
    assert any("压缩比" in v or "展开体积" in v for v in result["safety"]["violations"])
    assert list(tmp_path.iterdir()) == [path]


def test_safe_zip_passes_safety_check(tmp_path):
    raw = _write_zip([("app/readme.txt", b"hello world"), ("app/config.ini", b"a=1")])
    path = tmp_path / "safe.zip"
    path.write_bytes(raw)
    result = analyze_file(str(path), "offline-bundle", "safe.zip")
    assert result["status"] == "OK" and result["safety"]["safe_to_deploy"] is True


def test_archive_rejection_reason_helper():
    assert _archive_rejection_reason({"safety": {"safe_to_deploy": False, "violations": ["bad path"]}}, "tar")
    assert _archive_rejection_reason({"security": {"safe": False, "violations": ["bad symlink"]}}, "tar")
    assert _archive_rejection_reason({"status": "REJECTED"}, "tar")
    assert _archive_rejection_reason({"status": "OK", "safety": {"safe_to_deploy": True, "violations": []}}, "tar") == ""
    assert _archive_rejection_reason({"status": "UNVERIFIED", "errors": ["缺少 manifest"]}, "docker-archive") == ""


def _upload_raw(client, auth, project_id: int, filename: str, content: bytes) -> str:
    sess = client.post(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions",
        json={"filename": filename, "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()},
        headers=auth,
    ).json()
    put = client.put(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{sess['id']}/chunks/0",
        content=content, headers={**auth, "Content-Type": "application/octet-stream"},
    )
    assert put.status_code == 200, put.text
    return sess["id"]


def _tar_bytes_with_symlink(target: str, member_name: str = "escape-link") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo(member_name)
        info.type = tarfile.SYMTYPE
        info.linkname = target
        tar.addfile(info)
    return buf.getvalue()


def _tar_slip_bytes(name: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo(name)
        info.size = 4
        tar.addfile(info, io.BytesIO(b"pwn!"))
    return buf.getvalue()


def test_finalize_rejects_zip_slip_via_async_job(client, auth, project_id):
    filename = f"evil-{uuid.uuid4().hex[:6]}.zip"
    raw = _write_zip([("../escape.txt", b"pwn")])
    sid = _upload_raw(client, auth, project_id, filename, raw)
    upload = complete_and_finalize(client, auth, project_id, sid, {}, expect_success=False)
    assert upload["state"] == "ABORTED"
    assert upload["error"]["error_code"] == "UNSAFE_ARCHIVE"
    assert upload["artifact"] is None and upload["artifact_id"] is None
    assert upload["phases"]["analysis"]["status"] == "FAILED"
    target_rel = storage.artifact_relative(project_id, filename, upload_id=sid)
    assert not storage.object_path(target_rel).exists()
    assert not storage.object_path(f"uploads/{sid}.part").exists()
    with SessionLocal() as session:
        assert session.scalar(select(func.count(Artifact.id)).where(Artifact.sha256 == hashlib.sha256(raw).hexdigest())) == 0
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "artifact.finalize_failed", AuditLog.object_id == sid)
        ).all()
        assert any(a.detail.get("error_code") == "UNSAFE_ARCHIVE" for a in audits)


def test_finalize_rejects_tar_slip_and_escaping_symlink(client, auth, project_id):
    for idx, raw in enumerate([
        _tar_slip_bytes("../escape-from-tar.txt"),
        _tar_bytes_with_symlink("/etc/shadow"),
    ]):
        filename = f"bad-tar-{idx}-{uuid.uuid4().hex[:6]}.tar"
        sid = _upload_raw(client, auth, project_id, filename, raw)
        upload = complete_and_finalize(client, auth, project_id, sid, {"kind": "offline-bundle"}, expect_success=False)
        assert upload["state"] == "ABORTED" and upload["error"]["error_code"] == "UNSAFE_ARCHIVE"
        assert upload["artifact"] is None
        assert not storage.object_path(storage.artifact_relative(project_id, filename, upload_id=sid)).exists()


def test_finalize_allows_safe_relative_tar_symlink_and_nonfatal_warnings(client, auth, project_id):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        data = b"readme\n"
        info = tarfile.TarInfo("docs/readme.txt")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("docs/readme-link")
        link.type = tarfile.SYMTYPE
        link.linkname = "readme.txt"
        tar.addfile(link)
    raw = buf.getvalue()
    sid = _upload_raw(client, auth, project_id, f"safe-tar-{uuid.uuid4().hex[:6]}.tar", raw)
    art = complete_and_finalize(client, auth, project_id, sid, {"kind": "offline-bundle"})
    assert art["sha256"] == hashlib.sha256(raw).hexdigest()
    assert art["analysis"]["safety"]["safe_to_deploy"] is True
