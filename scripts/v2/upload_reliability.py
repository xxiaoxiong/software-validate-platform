"""Exercise uploads over HTTP with PostgreSQL, a live Worker and a capped Linux tmpfs."""
import hashlib
import json
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
LAB = ROOT / "artifacts/v2/upload-lab"
EVIDENCE = ROOT / "artifacts/v2/test-evidence/upload-reliability.json"
BASE = "http://127.0.0.1:18200/api/v1/"
BACKEND = "vvpuploadreliability-backend-1"
HOST = "http://127.0.0.1:18200"
MIB = 1024**2


def run_backend(*args):
    return subprocess.check_output(["docker", "exec", BACKEND, *args], cwd=ROOT, timeout=20, text=True).strip()


def assert_error(response, status, code):
    assert response.status_code == status and response.json()["error_code"] == code, response.text[:300]
    return response.json().get("details")


def check_active_chunks(client, path, indices, bytes_count):
    state = client.get(path).raise_for_status().json()
    assert state["state"] == "UPLOADING" and state["received_chunks"] == indices, state
    assert state["received_bytes"] == bytes_count, state


def metrics(client):
    response = client.get(HOST + "/metrics").raise_for_status()
    return dict(line.rsplit(" ", 1) for line in response.text.splitlines())


def check_disconnected_chunk(client, path, payload):
    headers = (f"PUT /api/v1/{path}/chunks/0 HTTP/1.1\r\nHost: 127.0.0.1:18200\r\n"
               f"Authorization: {client.headers['Authorization']}\r\nContent-Length: {len(payload)}\r\n\r\n")
    with socket.create_connection(("127.0.0.1", 18200), timeout=3) as connection:
        connection.sendall(headers.encode("ascii") + payload[:8192])
        # Complete must be able to acquire the row while the first body is still incomplete.
        response = client.post(path + "/complete", json={"kind": "binary"}, timeout=3)
        missing = assert_error(response, 409, "INCOMPLETE_UPLOAD")
        assert 0 in missing["missing"]
    check_active_chunks(client, path, [], 0)


def check_space_failure(client, path, payload):
    before = metrics(client)
    assert before["vvp_storage_alert_threshold_bytes"] == str(2 * MIB)
    assert before["vvp_storage_low_space"] == "0"
    code = """
import json, os
from pathlib import Path
root = Path('/var/lib/vvp/storage')
space = os.statvfs(root)
assert space.f_blocks * space.f_frsize == 8 * 1024**2
free = space.f_bavail * space.f_frsize
filler = root / 'upload-reliability-filler'
with filler.open('xb') as out:
    os.posix_fallocate(out.fileno(), 0, free - 512 * 1024)
space = os.statvfs(root)
print(json.dumps({'mount_bytes': space.f_blocks * space.f_frsize, 'free_bytes': space.f_bavail * space.f_frsize}))
"""
    disk = json.loads(run_backend("python", "-c", code))
    try:
        low = metrics(client)
        assert low["vvp_storage_low_space"] == "1" and int(low["vvp_storage_volume_free_bytes"]) == disk["free_bytes"]
        assert metrics(client)["vvp_storage_low_space"] == "1"
        assert client.get(HOST + "/readyz").raise_for_status().json()["status"] == "ready"
        response = client.put(path + "/chunks/1", content=payload)
        assert_error(response, 507, "UPLOAD_STORAGE_FULL")
        check_active_chunks(client, path, [0], MIB)
        disk["failed_http_status"] = response.status_code
        disk["staging_bytes_after_failure"] = int(run_backend(
            "stat", "-c", "%s", "/var/lib/vvp/storage/uploads/" + path.rsplit("/", 1)[1] + ".part"))
    finally:
        run_backend("rm", "/var/lib/vvp/storage/upload-reliability-filler")
    retry = client.put(path + "/chunks/1", content=payload).raise_for_status().json()
    assert retry["received_chunks"] == [0, 1] and retry["received_bytes"] == 2 * MIB
    recovered = metrics(client)
    assert recovered["vvp_storage_low_space"] == "0"
    timestamp = "vvp_storage_objects_sample_timestamp_seconds"
    assert before[timestamp] == low[timestamp] == recovered[timestamp]
    assert any(key.startswith("vvp_worker_up{") and value == "1" for key, value in recovered.items())
    logs = subprocess.check_output(["docker", "logs", BACKEND], cwd=ROOT, timeout=20, text=True, stderr=subprocess.STDOUT)
    warnings = [json.loads(line) for line in logs.splitlines() if '"message": "storage.low_space"' in line]
    assert len(warnings) == 1 and warnings[0]["free_bytes"] == disk["free_bytes"] and warnings[0]["threshold_bytes"] == 2 * MIB
    disk["low_space_metrics"] = [int(row["vvp_storage_low_space"]) for row in (before, low, recovered)]
    disk["object_sample_timestamp_seconds"] = float(before[timestamp])
    disk["warning_count"] = len(warnings)
    return disk


def check_failed_publish(client, uploads, project, name, payload):
    digest = hashlib.sha256(payload).hexdigest()
    session = client.post(uploads, json={"filename": name, "size_bytes": len(payload), "sha256": digest})
    session_id = session.raise_for_status().json()["id"]
    endpoint = f"{uploads}/{session_id}"
    client.put(endpoint + "/chunks/0", content=payload).raise_for_status()
    staging = f"/var/lib/vvp/storage/uploads/{session_id}.part"
    target = f"/var/lib/vvp/storage/artifacts/p{project}/{session_id.replace('-', '')}-{name}"
    psql = ("docker", "exec", "vvpuploadreliability-postgres-1", "psql", "-U", "vvp", "-d", "vvp", "-v", "ON_ERROR_STOP=1", "-c")
    subprocess.run([*psql, "ALTER TABLE artifacts ADD CONSTRAINT upload_lab_reject_file "
                    "CHECK (name <> 'upload-lab-rejected-commit') NOT VALID"], check=True, stdout=subprocess.DEVNULL)
    try:
        failure = client.post(endpoint + "/complete", json={"kind": "binary"}, headers={"Connection": "close"})
        assert failure.status_code == 500
        assert client.get(endpoint).raise_for_status().json()["artifact_id"] is None
        assert client.get(uploads.removesuffix("/upload-sessions")).raise_for_status().json()["total"] == 0
        run_backend("test", staging, "-ef", target)
    finally:
        subprocess.run([*psql, "ALTER TABLE artifacts DROP CONSTRAINT upload_lab_reject_file"],
                       check=True, stdout=subprocess.DEVNULL)
    assert client.delete(endpoint).status_code == 204
    run_backend("sh", "-c", 'test ! -e "$1" && test ! -e "$2"', "sh", staging, target)
    return {"failed_http_status": failure.status_code, "staging_removed": True, "uncommitted_link_removed": True}


def exercise(client, content, digest, evidence):
    project = client.post("projects", json={"key": f"upload-reliability-{time.time_ns()}",
                                            "name": "上传并发与磁盘限额验证"}).raise_for_status().json()
    scope = f"projects/{project['id']}/artifacts"
    uploads = scope + "/upload-sessions"
    init = {"filename": "vvp-collector-linux-amd64", "size_bytes": len(content), "sha256": digest}

    def started(response):
        return f"{uploads}/{response.raise_for_status().json()['id']}"

    checks = evidence["checks"]
    evidence["project"] = project["id"]
    limits = client.get("system/settings").raise_for_status().json()["storage"]
    maximum, quota, chunk, ttl = [limits[key] for key in ("max_upload_bytes", "project_upload_pending_bytes",
                                                        "chunk_size", "upload_session_ttl_seconds")]
    assert (maximum, quota, chunk, ttl) == (6 * MIB, 7 * MIB, MIB, 20), limits
    assert_error(client.post(uploads, json={**init, "size_bytes": maximum + 1}), 413, "FILE_TOO_LARGE")
    checks["configured_file_limit"] = maximum

    first, second = content[:MIB], content[MIB:2 * MIB]
    checks["postgres_rejection_never_publishes_artifact"] = check_failed_publish(
        client, uploads, project["id"], "upload-lab-rejected-commit", first)

    with ThreadPoolExecutor(max_workers=2) as parallel:
        simultaneous = threading.Barrier(2)

        def admit():
            simultaneous.wait(timeout=5)
            return client.post(uploads, json=init)

        outcomes = sorted([parallel.submit(admit) for _ in range(2)], key=lambda future: future.result().status_code)
        idle = started(outcomes[0].result())
        rejection = assert_error(outcomes[1].result(), 409, "UPLOAD_QUOTA_EXCEEDED")
        assert rejection == {"reserved_bytes": len(content), "requested_bytes": len(content), "limit_bytes": quota}
        checks["concurrent_project_quota_admits_one"] = rejection

    client.put(idle + "/chunks/0", content=first).raise_for_status()
    expires_by = time.monotonic() + ttl + 10
    staging_file = "/var/lib/vvp/storage/uploads/" + idle.rsplit("/", 1)[1] + ".part"
    while time.monotonic() < expires_by:
        state = client.get(idle).raise_for_status().json()["state"]
        if state == "EXPIRED" and run_backend("sh", "-c", 'test ! -e "$1" && echo cleared || true', "sh", staging_file) == "cleared":
            break
        time.sleep(0.3)
    else:
        raise TimeoutError("Worker did not expire the upload and remove its staging file")
    path = started(client.post(uploads, json=init))
    checks["expired_partial_releases_project_reservation"] = idle.rsplit("/", 1)[1]

    check_disconnected_chunk(client, path, first)
    checks["disconnected_body_leaves_no_acknowledgement"] = True
    with ThreadPoolExecutor(max_workers=2) as parallel:
        duplicates = [parallel.submit(client.put, path + "/chunks/0", content=first) for _ in range(2)]
        for response in duplicates:
            data = response.result().raise_for_status().json()
            assert data["received_chunks"] == [0] and data["received_bytes"] == len(first), data
    changed = bytes((first[0] ^ 1,)) + first[1:]
    assert_error(client.put(path + "/chunks/0", content=changed), 409, "CHUNK_CONFLICT")
    assert client.put(path + "/chunks/0", content=first).raise_for_status().json()["received_bytes"] == MIB
    checks["duplicate_chunk_counted_once_and_conflict_refused"] = True

    checks["isolated_tmpfs_write_failure_and_recovery"] = check_space_failure(client, path, second)
    for index, offset in enumerate(range(2 * MIB, len(content), MIB), 2):
        client.put(path + f"/chunks/{index}", content=content[offset:offset + MIB]).raise_for_status()
    wrong = "0" * 64
    assert_error(client.post(path + "/complete", json={"kind": "binary", "sha256": wrong}), 422, "CHECKSUM_MISMATCH")
    completion = {"kind": "binary", "sha256": digest}
    simultaneous = threading.Barrier(2)

    def complete():
        simultaneous.wait(timeout=5)
        response = client.post(path + "/complete", json=completion).raise_for_status()
        assert response.status_code == 201
        return response.json()

    with ThreadPoolExecutor(max_workers=2) as parallel:
        pending = [parallel.submit(complete) for _ in range(2)]
        artifact, duplicate = (request.result() for request in pending)
    assert artifact == duplicate and artifact["sha256"] == digest and artifact["size_bytes"] == len(content)
    listing = client.get(scope).raise_for_status().json()
    assert listing["total"] == 1 and listing["items"][0]["id"] == artifact["id"]
    downloaded = client.get(scope + f"/{artifact['id']}/download").raise_for_status().content
    assert hashlib.sha256(downloaded).hexdigest() == digest
    checks["concurrent_completion_single_immutable_artifact"] = {"id": artifact["id"], "sha256": digest}

    mismatch = started(client.post(uploads, json={**init, "size_bytes": len(first), "sha256": wrong}))
    client.put(mismatch + "/chunks/0", content=first).raise_for_status()
    assert_error(client.post(mismatch + "/complete", json={"kind": "binary"}), 422, "CHECKSUM_MISMATCH")
    aborted = client.get(mismatch).raise_for_status().json()
    assert aborted["state"] == "ABORTED" and aborted["artifact_id"] is None
    assert client.get(scope).raise_for_status().json()["total"] == 1
    checks["wrong_content_digest_never_published"] = True


def main():
    password = (LAB / "admin.password").read_text(encoding="ascii").strip()
    content = (ROOT / "artifacts/bin/vvp-collector-linux-amd64").read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    evidence = {"status": "INCOMPLETE", "checks": {}}
    try:
        with httpx.Client(base_url=BASE, timeout=12, trust_env=False) as client:
            login = client.post("auth/login", json={"username": "admin", "password": password}).raise_for_status().json()
            client.headers["Authorization"] = "Bearer " + login["access_token"]
            for _ in range(10):
                observed = metrics(client)
                if "vvp_storage_objects_sample_timestamp_seconds" in observed:
                    assert time.time() - float(observed["vvp_storage_objects_sample_timestamp_seconds"]) < 10
                    break
                time.sleep(0.2)
            else:
                raise TimeoutError("The object storage sample did not complete in the background")
            exercise(client, content, digest, evidence)
        evidence["status"] = "PASS"
    finally:
        EVIDENCE.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print("PASS concurrent quota and completion, disconnected and duplicate chunks, real ENOSPC recovery, digest and expiry")


if __name__ == "__main__":
    main()
