"""Verify real idle upload expiration and cleanup on the isolated control plane."""
import hashlib
import json
import subprocess
import time

import httpx

from managed_deployment import API, EVIDENCE, ROOT, STAGE, post

BACKEND = "vvpv2recovery-backend-1"


def backend(*args):
    return subprocess.check_output(["docker", "exec", BACKEND, *args], cwd=ROOT, timeout=25, text=True, encoding="utf8").strip()


def main():
    admin = json.loads(STAGE.read_text(encoding="utf8"))["admin"]
    ttl, interval = json.loads(backend("python", "-c", "import json; from app.config import get_settings; s=get_settings(); print(json.dumps([s.upload_session_ttl_seconds,s.reap_interval_seconds]))"))
    assert 18 <= ttl <= 60 and interval <= 3
    evidence = {"ttl_seconds": ttl, "reaper_interval_seconds": interval, "checks": {}}
    checks = evidence["checks"]
    with httpx.Client(base_url=API, timeout=30, trust_env=False) as client:
        token = post(client, "auth/login", username="admin", password=admin)
        client.headers["Authorization"] = "Bearer " + token["access_token"]
        project = post(client, "projects", key=f"upload-expiry-{int(time.time())}", name="制品上传回收测试")
        scope = f"projects/{project['id']}/"
        uploads = scope + "artifacts/upload-sessions"
        evidence["project"] = project["id"]
        chunk_bytes = 8 * 1024**2
        with (ROOT / "artifacts/v2/samples/transfer-1gib.bin").open("rb") as sample:
            first = sample.read(chunk_bytes)
            second = sample.read(chunk_bytes)
        digest = hashlib.sha256(first + second).hexdigest()
        expired = post(client, uploads, filename="idle.bin", size_bytes=len(first + second), sha256=digest)
        fresh = post(client, uploads, filename="refreshed.bin", size_bytes=len(first + second), sha256=digest)
        expired_url, fresh_url = [f"{uploads}/{row['id']}" for row in (expired, fresh)]
        assert expired["chunk_size"] == chunk_bytes
        for url in (expired_url, fresh_url):
            assert client.put(url + "/chunks/0", content=first).raise_for_status().json()["received_bytes"] == chunk_bytes
        expiry_started = time.monotonic()
        evidence["expired_session"] = expired["id"]
        time.sleep(ttl * 0.6)
        client.put(fresh_url + "/chunks/1", content=second).raise_for_status()
        while time.monotonic() - expiry_started < ttl + interval + 12:
            state = client.get(expired_url).raise_for_status().json()["state"]
            if state == "EXPIRED":
                exists = backend("sh", "-c", 'test ! -e "$1" && echo removed || true', "sh",
                                 f"/var/lib/vvp/storage/uploads/{expired['id']}.part")
                if exists == "removed":
                    break
            time.sleep(0.3)
        else:
            raise TimeoutError("Expired upload was not cleared by the live Worker")
        evidence["observed_expiry_seconds"] = round(time.monotonic() - expiry_started, 2)
        assert client.put(expired_url + "/chunks/1", content=second).status_code == 409
        checks["expired_partial_refuses_write_and_removes_staging"] = True
        assert client.get(fresh_url).raise_for_status().json()["state"] == "UPLOADING"
        published = post(client, fresh_url + "/complete", sha256=digest, kind="binary")
        assert published["sha256"] == digest
        checks["recent_chunk_keeps_session_resumable"] = True
        assert client.delete(fresh_url).status_code == 409
        assert client.get(fresh_url).raise_for_status().json()["state"] == "COMPLETED"
        downloaded = client.get(f"{scope}artifacts/{published['id']}/download").raise_for_status()
        assert hashlib.sha256(downloaded.content).hexdigest() == digest
        checks["published_artifact_survives_cancel_attempt"] = True
    (EVIDENCE / "upload-expiry.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print("Live Worker expired idle upload staging, preserved a refreshed session and protected completed content")


if __name__ == "__main__":
    main()
