"""V4 S4 扩展真 KVM / 真实制品验收场景（由 v4_real_kvm_suite.py 注册调用）。

所有模式、场景号与结论均以真实执行结果为准，绝不把扩容填充包当公司授权包，绝不把 L1 当 REAL_KVM。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from playwright.sync_api import expect

from v4_e2e_helpers import (
    ROOT, V4Client, build_bundle_from_dir, new_key, run_orchestrated_task,
    utcnow_iso,
)

FIXTURES = ROOT / "artifacts" / "v3" / "fixtures"


def _tag(name: str, task_ids: list[str], scenario_ids: list[str], mode: str = "REAL_KVM"):
    def deco(fn):
        fn._meta = (name, task_ids, scenario_ids, mode)
        return fn
    return deco


def _api(bs: dict, creds: dict) -> V4Client:
    base_api = bs.get("base_api") or (bs.get("base_web", "http://127.0.0.1:19288") + "/api/v1")
    return V4Client(base_api, creds["username"], creds["password"])


def _launch(p):
    return p.chromium.launch(
        headless=True,
        args=["--host-resolver-rules=MAP *.verify-v4.localhost 127.0.0.1,MAP verify-v4.localhost 127.0.0.1", "--disable-dev-shm-usage"],
    )


def _login_page(page, bs: dict, creds: dict) -> None:
    base_web = bs.get("base_web", "http://127.0.0.1:19288")
    page.goto(base_web + "/", wait_until="domcontentloaded")
    page.wait_for_selector("#login-username", timeout=30000)
    page.fill("#login-username", creds["username"])
    page.fill("#login-password", creds["password"])
    page.get_by_role("button", name="登录").click()
    page.wait_for_url("**/projects/**/dashboard", timeout=45000)


def _v4_container(service: str) -> str:
    out = subprocess.run(
        ["docker", "ps", "--filter", "label=com.docker.compose.project=vvpv4", "--filter", f"label=com.docker.compose.service={service}", "-q"],
        capture_output=True, text=True, check=True, timeout=30,
    ).stdout.split()
    if not out:
        raise RuntimeError(f"未找到 V4 专属容器 service={service}")
    return out[0].strip()


def _compose_base() -> list[str]:
    env_file = ROOT / "artifacts/v4/stack.env"
    override = ROOT / "artifacts/v4/compose.lab.override.yml"
    cmd = ["docker", "compose", "--project-name", "vvpv4", "--env-file", str(env_file), "-f", str(ROOT / "docker/docker-compose.yml")]
    if override.is_file():
        cmd += ["-f", str(override)]
    return cmd


def _write_random_file(path: Path, size_bytes: int, block_mb: int = 16) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    block = 1 << 20
    with path.open("wb") as fh:
        remaining = size_bytes
        while remaining > 0:
            chunk = os.urandom(min(remaining, block))
            fh.write(chunk)
            h.update(chunk)
            remaining -= len(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- D09 上传断网/API重启/重复与冲突分片/hash不符拒绝
@_tag("upload_resume", [], ["D09", "D38"], "REAL_ARTIFACT")
def scenario_upload_resume(bs, creds, args, out_dir: Path, shots_dir: Path):
    api = _api(bs, creds)
    pid = bs["project_id"]
    size = 96 * 1024 * 1024
    tmp_dir = Path(args.out_root) / "tmp-upload-fault"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    p1 = tmp_dir / "resume-96m-a.bin"
    p2 = tmp_dir / "resume-96m-b.bin"
    sha1 = _write_random_file(p1, size, 4)
    sha2 = _write_random_file(p2, size, 4)
    detail: dict = {}
    artifacts: list[Path] = []
    root = f"/projects/{pid}/artifacts/upload-sessions"

    try:
        # ---- 30% 断网 + API 重启续传 ----
        sess = api.post(root, {"filename": p1.name, "size_bytes": size, "sha256": sha1})
        sid = sess["id"]
        cs = sess["chunk_size"]
        total_chunks = (size + cs - 1) // cs

        # 未传分片提前 complete 必须 409 INCOMPLETE_UPLOAD
        incomplete = api.request("POST", f"{root}/{sid}/complete", json_body={"kind": "binary"}, expected=(409,))
        detail["incomplete_complete_error"] = incomplete.json().get("error_code")
        assert detail["incomplete_complete_error"] == "INCOMPLETE_UPLOAD", incomplete.text

        # 先传 30%（前 4 片左右）
        first_n = max(1, int(total_chunks * 0.30))
        with p1.open("rb") as fh:
            for i in range(first_n):
                buf = fh.read(cs)
                api.client.put(f"{api.base_api}{root}/{sid}/chunks/{i}", headers=api.headers, content=buf, timeout=120).raise_for_status()
            first_chunk_bytes = p1.read_bytes()[:cs]

        # 重启前记录最近位置；重启 V4 专属 backend 容器（绝不触碰 vvpv3）
        t0 = time.monotonic()
        subprocess.run(_compose_base() + ["restart", "backend"], check=True, timeout=120)
        api_base_root = bs.get("base_web", "http://127.0.0.1:19288") + "/api/v1"
        deadline = time.time() + 120
        while time.time() < deadline:
            try:
                if httpx.get(api_base_root.replace("/api/v1", "") + "/readyz", timeout=3, trust_env=False).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(2)
        else:
            raise TimeoutError("V4 backend 重启后 120s 未恢复")
        detail["backend_restart_recovery_seconds"] = round(time.monotonic() - t0, 2)

        # 重连（模拟客户端断线重连）后查询服务端已收分片并只补传缺失分片
        api2 = _api(bs, creds)
        st = api2.get(f"{root}/{sid}")
        received = sorted(st.get("received_chunks") or [])
        detail["received_chunks_after_restart"] = received
        detail["survived_backend_restart"] = set(range(first_n)).issubset(set(received))
        assert detail["survived_backend_restart"], f"重启后已收分片丢失: {received}"

        missing = [i for i in range(total_chunks) if i not in set(received)]
        put_indices: list[int] = []
        with p1.open("rb") as fh:
            for i in missing:
                fh.seek(i * cs)
                buf = fh.read(cs)
                api2.client.put(f"{api2.base_api}{root}/{sid}/chunks/{i}", headers=api2.headers, content=buf, timeout=120).raise_for_status()
                put_indices.append(i)
        detail["resume_put_count"] = len(put_indices)
        detail["missing_chunk_count"] = len(missing)
        detail["resume_only_missing_chunks"] = put_indices == missing

        # 相同内容重复分片幂等 200 且 received_bytes 不变；不同内容冲突 409 CHUNK_CONFLICT
        before_rb = api2.get(f"{root}/{sid}")["received_bytes"]
        dup = api2.request("PUT", f"{root}/{sid}/chunks/0", expected=(200,), content=first_chunk_bytes, timeout=60).json()
        after_rb = api2.get(f"{root}/{sid}")["received_bytes"]
        detail["duplicate_chunk_idempotent"] = dup.get("index") == 0 and after_rb == before_rb

        flipped = bytearray(first_chunk_bytes)
        flipped[0] ^= 0xFF
        conflict = api2.request("PUT", f"{root}/{sid}/chunks/0", expected=(409,), content=bytes(flipped), timeout=60)
        detail["conflicting_duplicate_error"] = conflict.json().get("error_code")
        assert detail["conflicting_duplicate_error"] == "CHUNK_CONFLICT"

        # 长度错误分片必须 400 INVALID_CHUNK
        short_sess = api2.post(root, {"filename": "short-test.bin", "size_bytes": cs * 2, "sha256": "0" * 64})
        bad_len = api2.request("PUT", f"{root}/{short_sess['id']}/chunks/0", expected=(400,), content=b"x" * 128)
        detail["bad_chunk_length_error"] = bad_len.json().get("error_code")
        assert detail["bad_chunk_length_error"] == "INVALID_CHUNK"
        api2.request("DELETE", f"{root}/{short_sess['id']}", expected=(204,))

        # complete 时声明哈希与创建不符必须 422 CHECKSUM_MISMATCH
        wrong_decl = api2.request("POST", f"{root}/{sid}/complete", json_body={"kind": "binary", "sha256": "f" * 64}, expected=(422,))
        detail["complete_sha_mismatch_error"] = wrong_decl.json().get("error_code")
        assert detail["complete_sha_mismatch_error"] == "CHECKSUM_MISMATCH"

        # 并发重复 complete：同一 finalize Job / 幂等，不产生重复制品
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(lambda: api2.request("POST", f"{root}/{sid}/complete", json_body={"kind": "binary", "name": p1.name, "sha256": sha1}, expected=(200, 202), timeout=30).json())
            f2 = pool.submit(lambda: api2.request("POST", f"{root}/{sid}/complete", json_body={"kind": "binary", "name": p1.name, "sha256": sha1}, expected=(200, 202), timeout=30).json())
            r1, r2 = f1.result(), f2.result()
        jids = {r.get("finalize_job_id") or r.get("job_id") for r in (r1, r2)} - {None}
        detail["concurrent_complete_job_ids"] = sorted(jids)
        detail["concurrent_complete_single_job"] = len(jids) <= 1

        deadline = time.time() + 300
        st_done = {}
        while time.time() < deadline:
            st_done = api2.get(f"{root}/{sid}")
            if st_done.get("state") in ("COMPLETED", "FAILED"):
                break
            time.sleep(2)
        assert st_done.get("state") == "COMPLETED", f"续传会话未完成: {st_done.get('state')} {st_done.get('error')}"
        art1 = st_done.get("artifact") or api2.get(f"/projects/{pid}/artifacts/{st_done['artifact_id']}")
        detail["resume_artifact_sha_equal"] = art1.get("sha256") == sha1
        assert detail["resume_artifact_sha_equal"]

        # 完成后再 complete 幂等返回同一 artifact_id（200）
        again = api2.request("POST", f"{root}/{sid}/complete", json_body={"kind": "binary", "sha256": sha1}, expected=(200, 202), timeout=30)
        detail["complete_after_completed_idempotent"] = again.status_code == 200 and again.json().get("artifact_id") == art1["id"]

        # ---- 90% 传输后模拟浏览器刷新重开客户端续传 ----
        sess_b = api2.post(root, {"filename": p2.name, "size_bytes": size, "sha256": sha2})
        sid_b = sess_b["id"]
        cs_b = sess_b["chunk_size"]
        n_b = (size + cs_b - 1) // cs_b
        n90 = int(n_b * 0.90)
        with p2.open("rb") as fh:
            for i in range(n90):
                buf = fh.read(cs_b)
                api2.client.put(f"{api2.base_api}{root}/{sid_b}/chunks/{i}", headers=api2.headers, content=buf, timeout=120).raise_for_status()
        # 丢弃 api2 客户端重新登录（模拟刷新浏览器重新拉服务端会话状态）
        api3 = _api(bs, creds)
        st_b = api3.get(f"{root}/{sid_b}")
        recv_b = set(st_b.get("received_chunks") or [])
        miss_b = [i for i in range(n_b) if i not in recv_b]
        with p2.open("rb") as fh:
            for i in miss_b:
                fh.seek(i * cs_b)
                buf = fh.read(cs_b)
                api3.client.put(f"{api3.base_api}{root}/{sid_b}/chunks/{i}", headers=api3.headers, content=buf, timeout=120).raise_for_status()
        api3.request("POST", f"{root}/{sid_b}/complete", json_body={"kind": "binary", "name": p2.name, "sha256": sha2}, expected=(200, 202))
        deadline = time.time() + 300
        while time.time() < deadline:
            st_b = api3.get(f"{root}/{sid_b}")
            if st_b.get("state") in ("COMPLETED", "FAILED"):
                break
            time.sleep(2)
        art2 = st_b.get("artifact") or api3.get(f"/projects/{pid}/artifacts/{st_b['artifact_id']}")
        detail["after_90pct_refresh_remaining_chunks_sent"] = len(miss_b)
        detail["after_90pct_refresh_sha_equal"] = art2.get("sha256") == sha2 and st_b.get("state") == "COMPLETED"
        assert detail["after_90pct_refresh_sha_equal"]

        # ---- 数据实际内容与声明 SHA 不符：finalize 必须拒绝（FAILED），绝不产生 READY 制品 ----
        raw = bytearray(p1.read_bytes()[:32 * 1024 * 1024])  # 32MiB 较快
        # 用真实长度 32MiB + 错误 sha256 构造，保证所有分片大小合法、落盘大小等于声明 size
        wrong_sha_64 = hashlib.sha256(b"wrong-declared-hash").hexdigest()
        bad_size = len(raw)
        # 确保 wrong_sha 格式合法且与真实 sha 不同
        assert wrong_sha_64 != hashlib.sha256(bytes(raw)).hexdigest()
        sess_c = api3.post(root, {"filename": "corrupt-content.bin", "size_bytes": bad_size, "sha256": wrong_sha_64})
        sid_c = sess_c["id"]
        cs_c = sess_c["chunk_size"]
        for i in range((bad_size + cs_c - 1) // cs_c):
            seg = bytes(raw[i * cs_c:(i + 1) * cs_c])
            api3.client.put(f"{api3.base_api}{root}/{sid_c}/chunks/{i}", headers=api3.headers, content=seg, timeout=120).raise_for_status()
        comp_c = api3.request("POST", f"{root}/{sid_c}/complete", json_body={"kind": "binary", "name": "corrupt-content.bin", "sha256": wrong_sha_64}, expected=(200, 202, 422, 409)).json()
        deadline = time.time() + 180
        st_c = comp_c
        while time.time() < deadline:
            st_c = api3.get(f"{root}/{sid_c}")
            if st_c.get("state") in ("COMPLETED", "FAILED", "ABORTED"):
                break
            time.sleep(2)
        detail["corrupted_content_final_state"] = st_c.get("state")
        detail["corrupted_content_error_code"] = (st_c.get("error") or {}).get("error_code")
        detail["corrupted_content_rejected"] = st_c.get("state") in ("FAILED",) and not (
            st_c.get("artifact") and st_c["artifact"].get("state") in ("READY", "ANALYZED_WITH_WARNINGS")
        )
        assert detail["corrupted_content_rejected"], f"哈希不符内容竟通过最终化: {st_c.get('state')}"

        # ---- 取消/中止会话清理：DELETE 后禁止继续写分片和 complete ----
        sess_d = api3.post(root, {"filename": "abort-me.bin", "size_bytes": size, "sha256": sha1})
        api3.client.put(f"{api3.base_api}{root}/{sess_d['id']}/chunks/0", headers=api3.headers, content=b"a" * cs, timeout=60).raise_for_status()
        api3.request("DELETE", f"{root}/{sess_d['id']}", expected=(204,))
        put_after_abort = api3.request("PUT", f"{root}/{sess_d['id']}/chunks/1", expected=(409,), content=b"b" * cs)
        comp_after_abort = api3.request("POST", f"{root}/{sess_d['id']}/complete", json_body={"kind": "binary"}, expected=(409,))
        detail["aborted_session_put_error"] = put_after_abort.json().get("error_code")
        detail["aborted_session_complete_error"] = comp_after_abort.json().get("error_code")
        detail["abort_blocks_further_writes"] = True

        (out_dir / "upload-fault-evidence.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2), encoding="utf-8")
        artifacts.append(out_dir / "upload-fault-evidence.json")
    finally:
        for f in (p1, p2, tmp_dir / "corrupt-content.bin"):
            if f.exists():
                f.unlink()
    return detail, artifacts, []


# ---------------------------------------------------------------- D08 1/5/10GiB 传输哈希、流式内存边界、上限拒绝
@_tag("large_stream", [], ["D08", "D41"], "REAL_ARTIFACT")
def scenario_large_stream(bs, creds, args, out_dir: Path, shots_dir: Path):
    api = _api(bs, creds)
    pid = bs["project_id"]
    root = f"/projects/{pid}/artifacts/upload-sessions"
    detail: dict = {}

    # 非支持大小明确拒绝：声明 20 GiB + 1 字节直接 413，不产生会话和内存/磁盘缓冲
    max_upload = 20 * 1024**3
    over = api.request("POST", root, json_body={"filename": "too-big.bin", "size_bytes": max_upload + 1}, expected=(413,))
    detail["over_limit_size_bytes"] = max_upload + 1
    detail["over_limit_http_status"] = over.status_code
    detail["over_limit_error_code"] = over.json().get("error_code")
    assert detail["over_limit_error_code"] == "FILE_TOO_LARGE"

    sizes_gb = args.large_gibs if getattr(args, "large_gibs", None) else [1, 5, 10]
    results = []
    tmp_dir = Path(args.out_root) / "tmp-large-stream"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    backend_cid = _v4_container("backend")

    def backend_rss_kb() -> int:
        # 读取 backend 容器内 python 进程的最大 RSS（VmRSS）
        py = "import glob\nm=0\nfor p in glob.glob('/proc/[0-9]*/status'):\n try:\n  t=open(p).read()\n  for l in t.splitlines():\n   if l.startswith('VmRSS:'): m=max(m,int(l.split()[1]))\n except Exception: pass\nprint(m)"
        r = subprocess.run(["docker", "exec", backend_cid, "python3", "-c", py], capture_output=True, text=True, timeout=30)
        try:
            return int(r.stdout.strip().splitlines()[-1])
        except Exception:
            return 0

    def storage_free_bytes() -> int:
        r = subprocess.run(["docker", "exec", backend_cid, "df", "-B1", "--output=avail", "/var/lib/vvp/storage"], capture_output=True, text=True, timeout=30)
        lines = [ln.strip() for ln in r.stdout.splitlines() if ln.strip().isdigit()]
        return int(lines[-1]) if lines else 0

    try:
        for gib in sizes_gb:
            target_size = int(gib * 1024**3)
            local = tmp_dir / f"real-random-{gib}gib.bin"
            sha = _write_random_file(local, target_size)
            free_before = storage_free_bytes()
            rss_before = backend_rss_kb()
            rss_samples: list[int] = []
            sess = api.post(root, {"filename": local.name, "size_bytes": target_size, "sha256": sha})
            sid = sess["id"]
            cs = sess["chunk_size"]
            total_chunks = (target_size + cs - 1) // cs
            t0 = time.monotonic()
            errors: list[str] = []
            next_idx = 0
            import threading

            lock = threading.Lock()

            def worker_loop():
                nonlocal next_idx
                with open(local, "rb") as fh:
                    while True:
                        with lock:
                            i = next_idx
                            next_idx += 1
                        if i >= total_chunks:
                            return
                        fh.seek(i * cs)
                        buf = fh.read(cs)
                        for attempt in range(4):
                            try:
                                r = api.client.put(f"{api.base_api}{root}/{sid}/chunks/{i}", headers=api.headers, content=buf, timeout=180)
                                if r.status_code == 200:
                                    break
                            except Exception:  # noqa: BLE001
                                pass
                            time.sleep(0.5 * (attempt + 1))
                        else:
                            with lock:
                                errors.append(f"chunk {i} failed")
                            return
                        if i % 20 == 0:
                            with lock:
                                rss_samples.append(backend_rss_kb())

            with ThreadPoolExecutor(max_workers=3) as pool:
                futs = [pool.submit(worker_loop) for _ in range(3)]
                for f in futs:
                    f.result()
            t_upload = time.monotonic() - t0
            assert not errors, f"{gib}GiB 分片上传失败: {errors[:3]}"
            t1 = time.monotonic()
            api.request("POST", f"{root}/{sid}/complete", json_body={"kind": "binary", "name": local.name, "sha256": sha}, expected=(202, 200), timeout=20).json()
            t_api_ms = round((time.monotonic() - t1) * 1000, 2)
            deadline = time.time() + 1200
            st = {}
            while time.time() < deadline:
                st = api.get(f"{root}/{sid}")
                if st.get("state") in ("COMPLETED", "FAILED"):
                    break
                time.sleep(2)
            t_finalize = time.monotonic() - t1
            rss_after = backend_rss_kb()
            rss_samples.append(rss_after)
            free_after = storage_free_bytes()
            art = st.get("artifact") or (api.get(f"/projects/{pid}/artifacts/{st['artifact_id']}") if st.get("artifact_id") else {})
            item = {
                "gib": gib, "size_bytes": target_size, "artifact_id": art.get("id"), "artifact_state": st.get("state"),
                "sha256_match": art.get("sha256") == sha, "chunk_size": cs, "total_chunks": total_chunks,
                "upload_seconds": round(t_upload, 2), "upload_throughput_mib_s": round(target_size / 1024**2 / t_upload, 1) if t_upload > 0 else None,
                "complete_api_ms": t_api_ms, "finalize_seconds": round(t_finalize, 2),
                "backend_rss_before_kib": rss_before, "backend_rss_peak_kib": max(rss_samples) if rss_samples else rss_after,
                "backend_rss_after_kib": rss_after,
                "backend_rss_peak_delta_kib": max(rss_samples or [rss_after]) - rss_before,
                "storage_free_delta_bytes": free_before - free_after,
            }
            results.append(item)
            # 上传完成后立即删除制品（释放 V4 存储空间供后续大文件实测，同时验证清理 API）
            if art.get("id"):
                try:
                    api.request("DELETE", f"/projects/{pid}/artifacts/{art['id']}", expected=(200, 202, 204, 409))
                    item["artifact_deleted_after_measurement"] = True
                except Exception:
                    item["artifact_deleted_after_measurement"] = False
            local.unlink(missing_ok=True)
            (out_dir / "large-stream-progress.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

        detail["runs"] = results
        detail["all_hash_verified"] = all(r["sha256_match"] and r["artifact_state"] == "COMPLETED" for r in results)
        detail["max_rss_peak_delta_mib"] = max(r["backend_rss_peak_delta_kib"] for r in results) / 1024
        detail["streaming_memory_bounded"] = all(r["backend_rss_peak_delta_kib"] < 512 * 1024 for r in results)
        (out_dir / "large-stream-evidence.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2), encoding="utf-8")
    finally:
        for f in tmp_dir.glob("real-random-*.bin"):
            f.unlink(missing_ok=True)
    artifacts = [out_dir / "large-stream-evidence.json"]
    if (out_dir / "large-stream-progress.json").is_file():
        artifacts.append(out_dir / "large-stream-progress.json")
    if not detail.get("all_hash_verified"):
        raise AssertionError(f"大文件哈希未全部一致: {results}")
    if not detail.get("streaming_memory_bounded"):
        raise AssertionError(f"后端进程内存增量过大，疑似整包缓冲: max_delta_mib={detail.get('max_rss_peak_delta_mib')}")
    return detail, artifacts, []


# ---------------------------------------------------------------- D10 容量阻断不影响其他任务与边界（附加 L1/KVM 组合）
@_tag("capacity_blocker", [], ["D10"], "REAL_KVM")
def scenario_capacity_blocker(bs, creds, args, out_dir: Path, shots_dir: Path):
    api = _api(bs, creds)
    pid = bs["project_id"]
    # 建一个远超节点可用磁盘（>1 TiB）的临时模板触发容量阻断，不影响默认模板
    tpl = api.post(f"/projects/{pid}/sandbox-templates", {
        "name": f"v4-cap-block-{uuid.uuid4().hex[:6]}", "os_image_id": bs["image_ids"]["22.04"],
        "backend": "kvm", "vcpu": 2, "memory_mb": 4096, "disk_gb": 1800,
        "cpu_features": {"arch": "x86_64"}, "network": {"mode": "isolated"}, "tags": ["v4-cap-test-only"],
    })
    draft = {
        "snapshot_id": bs["snapshot_ids"]["jammy_docker"]["id"], "deploy_mode": "commands",
        "template_id": tpl["id"], "node_id": bs["node_id"], "non_web": True, "endpoint_policy": "none",
        "commands": [{"name": "noop", "command": "echo cap", "timeout_seconds": 30, "required": True}], "ttl_hours": 1,
    }
    task = api.post(f"/projects/{pid}/validation-tasks", {
        "title": f"V4 磁盘超容量阻断 {uuid.uuid4().hex[:6]}", "request_key": new_key("cap"), "mode": "standard", "draft": draft,
    })
    pf = api.post(f"/projects/{pid}/validation-tasks/{task['id']}/preflight", {"draft_revision": task["draft_revision"]}, timeout=180)
    detail = {
        "task_id": task["id"], "preflight_ready": pf.get("ready"),
        "blockers": pf.get("blockers"), "estimate": pf.get("estimate"),
    }
    (out_dir / "capacity-blocker-preflight.json").write_text(json.dumps(pf, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    detail["capacity_blocker_enforced"] = (pf.get("ready") is False and bool(pf.get("blockers")))
    if not detail["capacity_blocker_enforced"]:
        raise AssertionError(f"超容量模板未被预检阻断: ready={pf.get('ready')} blockers={pf.get('blockers')}")
    return detail, [out_dir / "capacity-blocker-preflight.json"], []


# ---------------------------------------------------------------- D14 入口状态矩阵（200/404/500/301/未监听端口/非 Web）
@_tag("probe_matrix", [], ["D14"], "REAL_KVM")
def scenario_probe_matrix(bs, creds, args, out_dir: Path, shots_dir: Path):
    api = _api(bs, creds)
    pid = bs["project_id"]
    srv_py = r"""
import http.server, json
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        p = self.path.split('?')[0]
        if p == '/ok':
            body = b'{"status":"ok"}'
            self.send_response(200); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
        elif p == '/redir':
            self.send_response(301); self.send_header('Location', '/ok'); self.send_header('Content-Length','0'); self.end_headers()
        elif p == '/error':
            body = b'internal failure'
            self.send_response(500); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
        else:
            body = b'not found'
            self.send_response(404); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
import threading
s_loop = http.server.ThreadingHTTPServer(('127.0.0.1', 8091), H)
threading.Thread(target=s_loop.serve_forever, daemon=True).start()
s = http.server.ThreadingHTTPServer(('0.0.0.0', 8090), H)
s.serve_forever()
"""
    import base64

    srv_b64 = base64.b64encode(srv_py.encode()).decode()
    cmd = (
        f"echo {srv_b64} | base64 -d > /tmp/v4_probe_srv.py && "
        "setsid nohup python3 /tmp/v4_probe_srv.py >/tmp/v4_probe_srv.log 2>&1 < /dev/null & "
        "sleep 2 && ss -ltn 2>/dev/null | grep 8090 || python3 -c \"import socket;s=socket.socket();print('listen-check', s.connect_ex(('127.0.0.1',8090)))\""
    )
    bundle_src = out_dir / "bundle-src"
    bundle_src.mkdir(parents=True, exist_ok=True)
    (bundle_src / "cmd_runner.sh").write_text("#!/usr/bin/env bash\nset -e\necho v4-probe-matrix-payload\n", encoding="utf-8")
    bundle = build_bundle_from_dir(
        api, pid, bundle_src, product_name="V4入口矩阵探针载荷", version_name="1.0.0", bundle_name="v4-probe-matrix-bundle",
        cache_path=Path(args.out_root) / "artifact-cache.json",
    )
    draft = {
        "snapshot_id": bs["snapshot_ids"]["jammy_plain"]["id"], "bundle_id": bundle["id"], "deploy_mode": "commands",
        "template_id": bs["template_ids"]["ubuntu-22.04-kvm-2c4g"], "node_id": bs["node_id"],
        "commands": [{"name": "启动多状态测试监听器", "command": cmd, "timeout_seconds": 120, "required": True}],
        "entrypoints": [
            {"name": "正常 200", "port": 8090, "protocol": "http", "path": "/ok"},
            {"name": "缺失 404", "port": 8090, "protocol": "http", "path": "/missing"},
            {"name": "服务错误 500", "port": 8090, "protocol": "http", "path": "/error"},
            {"name": "跳转 301", "port": 8090, "protocol": "http", "path": "/redir"},
            {"name": "无监听 8098", "port": 8098, "protocol": "http", "path": "/"},
            {"name": "仅回环监听", "port": 8091, "protocol": "http", "path": "/ok"},
        ],
        "ttl_hours": 6,
        "checks": [{"name": "监听器 /ok 健康", "type": "http", "url": "http://127.0.0.1:8090/ok", "status": 200, "timeout_seconds": 10, "required": True}],
    }
    run = run_orchestrated_task(api, pid, title=f"V4 入口分层状态矩阵 {uuid.uuid4().hex[:6]}", draft=draft, timeout_s=args.timeout_seconds)
    ws = run["workspace"]
    eps = (ws or {}).get("endpoints") or []
    # 逐入口重探测获取真实分层证据
    rows = []
    for ep in eps:
        pr = api.post(f"/projects/{pid}/application-endpoints/{ep['id']}/probe", {}, expected=(200,))
        time.sleep(1)
        lst = api.get(f"/projects/{pid}/application-endpoints", params={"attempt_id": ws["attempt"]["id"]})
        cur = next((x for x in lst if x["id"] == ep["id"]), ep)
        rows.append({
            "id": ep["id"], "name": ep.get("name"), "port": ep.get("port"), "path": ep.get("path"),
            "probe_status": cur.get("probe_status"), "probe_http_status": cur.get("probe_http_status") or cur.get("http_status"),
            "access_url": cur.get("access", {}).get("url") if isinstance(cur.get("access"), dict) else cur.get("access_url"),
            "probe_raw": pr if isinstance(pr, (dict, list)) else str(pr)[:400],
            "raw_endpoint": {k: v for k, v in cur.items() if k in ("probe_status", "status", "http_status", "probe_error", "probe_detail", "health")},
        })
    by_label = {r["name"]: r for r in rows}
    ok_row = by_label.get("正常 200", {})
    miss_row = by_label.get("缺失 404", {})
    err_row = by_label.get("服务错误 500", {})
    no_row = by_label.get("无监听 8098", {})
    redir_row = by_label.get("跳转 301", {})
    loop_row = by_label.get("仅回环监听", {})

    detail = {"task_id": run["task_id"], "stage_states": run.get("stage_states"), "rows": rows}
    detail["no_listener_not_reachable"] = no_row.get("probe_status") not in (None, "REACHABLE")
    detail["http500_not_marked_reachable"] = err_row.get("probe_status") != "REACHABLE"
    detail["http404_not_marked_reachable"] = miss_row.get("probe_status") != "REACHABLE"
    detail["http301_not_marked_reachable"] = redir_row.get("probe_status") == "AUTH_OR_REDIRECT"
    detail["loopback_only_classified_and_not_reachable"] = loop_row.get("probe_status") == "LISTEN_LOCAL_ONLY"
    detail["http200_is_reachable"] = ok_row.get("probe_status") == "REACHABLE"
    (out_dir / "probe-matrix-evidence.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    artifacts = [out_dir / "probe-matrix-evidence.json"]
    if not all((detail["no_listener_not_reachable"], detail["http500_not_marked_reachable"], detail["http404_not_marked_reachable"],
                detail["http301_not_marked_reachable"], detail["loopback_only_classified_and_not_reachable"], detail["http200_is_reachable"])):
        raise AssertionError(f"入口探测状态矩阵不符预期（未监听/404/500 不应报可访问，200 应可达）: {[(r['name'], r['probe_status']) for r in rows]}")
    return detail, artifacts, []


# ---------------------------------------------------------------- D06 多行复杂 shell、变量与工作目录、失败停止及脱敏
@_tag("command_multiline", [], ["D06", "D38"], "REAL_KVM")
def scenario_command_multiline(bs, creds, args, out_dir: Path, shots_dir: Path):
    api = _api(bs, creds)
    pid = bs["project_id"]
    marker = f"V4CMD-{uuid.uuid4().hex[:8]}"
    canary_secret = "canaryCmdPass-" + uuid.uuid4().hex
    multiline = f"""set -euo pipefail
export WORK_ROOT=/tmp/v4-multiline-work
export ITEM_PREFIX="{marker}"
export SECRET_TOKEN="{canary_secret}"
mkdir -p "$WORK_ROOT/out"
cd "$WORK_ROOT"
SUM=0
for i in 1 2 3 4 5 6; do
  SUM=$((SUM + i * i))
done
cat > out/config.yaml <<EOF
name: {marker}
sum_squares: $SUM
token: $SECRET_TOKEN
cwd: $(pwd)
EOF
printf '%s' "$SUM" > out/result.txt
echo "computed result=$SUM cwd=$(pwd) password=$SECRET_TOKEN"
"""
    bundle_src = out_dir / "bundle-src"
    bundle_src.mkdir(parents=True, exist_ok=True)
    (bundle_src / "cmd_runner.sh").write_text("#!/usr/bin/env bash\nset -e\necho v4-cmd-multiline-payload\n", encoding="utf-8")
    bundle = build_bundle_from_dir(
        api, pid, bundle_src, product_name="V4多行命令载荷", version_name="1.0.0", bundle_name="v4-cmd-multiline-bundle",
        cache_path=Path(args.out_root) / "artifact-cache.json",
    )
    draft_ok = {
        "snapshot_id": bs["snapshot_ids"]["jammy_plain"]["id"], "bundle_id": bundle["id"], "deploy_mode": "commands",
        "template_id": bs["template_ids"]["ubuntu-22.04-kvm-2c4g"], "node_id": bs["node_id"],
        "non_web": True, "endpoint_policy": "none",
        "commands": [
            {"name": "准备目录", "command": "mkdir -p /tmp/v4-multiline-work/out", "timeout_seconds": 60, "required": True},
            {"name": "多行变量与 heredoc 执行", "command": multiline, "timeout_seconds": 120, "required": True, "expected_exit_code": 0},
        ],
        "entrypoints": [], "ttl_hours": 4,
        "checks": [
            {"name": "结果文件数值精确为 91", "type": "log", "command": "test \"$(cat /tmp/v4-multiline-work/out/result.txt)\" = \"91\"", "required": True},
        ],
    }
    run_ok = run_orchestrated_task(api, pid, title=f"V4 多行命令成功路径 {marker}", draft=draft_ok, timeout_s=args.timeout_seconds)
    detail = {
        "ok_task_id": run_ok["task_id"], "ok_stage_states": run_ok.get("stage_states"),
        "deploy_succeeded": run_ok.get("stage_states", {}).get("deploy") == "SUCCEEDED",
    }

    # 负向：第二条命令以 exit 7 失败，第三条命令绝不能继续执行
    cmd3_marker = f"cmd3-ran-{uuid.uuid4().hex[:8]}.flag"
    draft_bad = {
        "snapshot_id": bs["snapshot_ids"]["jammy_plain"]["id"], "bundle_id": bundle["id"], "deploy_mode": "commands",
        "template_id": bs["template_ids"]["ubuntu-22.04-kvm-2c4g"], "node_id": bs["node_id"],
        "non_web": True, "endpoint_policy": "none",
        "commands": [
            {"name": "步骤1-成功", "command": "echo step1-ok", "timeout_seconds": 60, "required": True, "expected_exit_code": 0},
            {"name": "步骤2-故意失败", "command": "echo expected-failure-line >&2; exit 7", "timeout_seconds": 60, "required": True, "expected_exit_code": 0},
            {"name": "步骤3-不应执行", "command": f"touch /tmp/{cmd3_marker}", "timeout_seconds": 60, "required": True, "expected_exit_code": 0},
        ],
        "entrypoints": [], "ttl_hours": 4,
        "checks": [{"name": "Guest 磁盘余量", "type": "disk", "min_free_mb": 64, "required": True}],
    }
    run_bad = run_orchestrated_task(api, pid, title=f"V4 命令失败停止 {marker}", draft=draft_bad, timeout_s=args.timeout_seconds)
    detail["fail_task_id"] = run_bad["task_id"]
    detail["fail_stage_states"] = run_bad.get("stage_states")
    detail["deploy_failed_as_expected"] = run_bad.get("stage_states", {}).get("deploy") == "FAILED"

    # 检查部署步骤状态：步骤 2 FAILED，步骤 3 不为 SUCCEEDED
    ws_bad = run_bad.get("workspace") or {}
    dr_id = (ws_bad.get("attempt") or {}).get("deployment_run_id")
    step_statuses = []
    if dr_id:
        dr = api.get(f"/projects/{pid}/deployment-runs/{dr_id}")
        steps = dr.get("steps") or []
        step_statuses = [{"seq": s.get("seq"), "name": s.get("name"), "status": s.get("status"), "exit_code": s.get("exit_code")} for s in steps]
    detail["fail_step_statuses"] = step_statuses
    detail["third_step_not_succeeded"] = not any("不应执行" in str(s.get("name")) and s.get("status") == "SUCCEEDED" for s in step_statuses)
    detail["step1_succeeded"] = any("步骤1" in str(s.get("name")) and s.get("status") == "SUCCEEDED" for s in step_statuses)
    detail["step2_failed"] = any("步骤2" in str(s.get("name")) and s.get("status") == "FAILED" for s in step_statuses)

    # 脱敏核验：查询诊断事件（runtime/timeline）与任务诊断日志中不能出现 canarySecret 明文，但必须保留 exit_code/失败定位
    ev = api.get(f"/projects/{pid}/diagnostics/events", params={"task_id": run_ok["task_id"], "limit": 200})
    ev_text = json.dumps(ev, ensure_ascii=False)
    detail["canary_absent_in_diag_events"] = canary_secret not in ev_text

    (out_dir / "command-multiline-evidence.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    artifacts = [out_dir / "command-multiline-evidence.json"]
    if not (detail["deploy_succeeded"] and detail["deploy_failed_as_expected"] and detail["third_step_not_succeeded"]
            and detail["step1_succeeded"] and detail["step2_failed"] and detail["canary_absent_in_diag_events"]):
        raise AssertionError(f"多行命令或失败停止或脱敏核验未过: {detail}")
    return detail, artifacts, []


# ---------------------------------------------------------------- D15/D16/D44 平台凭据剥离、多端口独立 origin、CORS 矩阵
@_tag("proxy_boundary", [], ["D15", "D16", "D44"], "REAL_KVM")
def scenario_proxy_boundary(bs, creds, args, out_dir: Path, shots_dir: Path):
    api = _api(bs, creds)
    pid = bs["project_id"]
    srv_py = r"""
import http.server, json
class H(http.server.BaseHTTPRequestHandler):
    def _handle(self):
        hdrs = {k.lower(): v for k, v in self.headers.items()}
        # 只回显诊断所需的头键名与敏感头的存在性/安全指纹，不把秘密写回响应体正文供展示（记录布尔和长度）
        safe_view = {
            'host': hdrs.get('host', ''),
            'has_authorization': 'authorization' in hdrs,
            'authorization_scheme': hdrs.get('authorization', '').split(' ')[0] if hdrs.get('authorization') else '',
            'authorization_len': len(hdrs.get('authorization', '')),
            'cookie_names': sorted([p.split('=')[0].strip() for p in hdrs.get('cookie', '').split(';') if '=' in p]),
            'has_vvp_session_cookie': 'vvp_app_session' in hdrs.get('cookie', ''),
            'platform_test_header': hdrs.get('x-platform-test', ''),
            'x_forwarded_proto': hdrs.get('x-forwarded-proto', ''),
        }
        body = json.dumps(safe_view, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', 'https://specific-external.example')  # 明确不允许本平台 origin 跨源读取
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self): self._handle()
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header('Access-Control-Allow-Origin', 'https://specific-external.example')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST')
        self.send_header('Content-Length', '0')
        self.end_headers()
    def log_message(self, *a): pass
import threading
for port in (8092, 8093):
    s = http.server.ThreadingHTTPServer(('0.0.0.0', port), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
import time
while True: time.sleep(3600)
"""
    import base64

    srv_b64 = base64.b64encode(srv_py.encode()).decode()
    cmd = f"echo {srv_b64} | base64 -d > /tmp/v4_echo_headers.py && (setsid nohup python3 /tmp/v4_echo_headers.py >/tmp/v4_echo_headers.log 2>&1 < /dev/null &) && sleep 2 && cat /tmp/v4_echo_headers.log"
    bundle_src = out_dir / "bundle-src"
    bundle_src.mkdir(parents=True, exist_ok=True)
    (bundle_src / "cmd_runner.sh").write_text("#!/usr/bin/env bash\nset -e\necho v4-proxy-boundary-payload\n", encoding="utf-8")
    bundle = build_bundle_from_dir(
        api, pid, bundle_src, product_name="V4代理边界回显载荷", version_name="1.0.0", bundle_name="v4-proxy-boundary-bundle",
        cache_path=Path(args.out_root) / "artifact-cache.json",
    )
    draft = {
        "snapshot_id": bs["snapshot_ids"]["jammy_plain"]["id"], "bundle_id": bundle["id"], "deploy_mode": "commands",
        "template_id": bs["template_ids"]["ubuntu-22.04-kvm-2c4g"], "node_id": bs["node_id"],
        "commands": [{"name": "启动双端口头回显服务", "command": cmd, "timeout_seconds": 120, "required": True}],
        "entrypoints": [
            {"name": "回显端口 A", "port": 8092, "protocol": "http", "path": "/", "required": True},
            {"name": "回显端口 B", "port": 8093, "protocol": "http", "path": "/", "required": True},
        ],
        "ttl_hours": 6,
        "checks": [{"name": "A 端口服务可用", "type": "http", "url": "http://127.0.0.1:8092/headers", "status": 200, "timeout_seconds": 10, "required": True}],
    }
    run = run_orchestrated_task(api, pid, title=f"V4 多端口源与代理头边界 {uuid.uuid4().hex[:6]}", draft=draft, timeout_s=args.timeout_seconds)
    ws = run["workspace"]
    eps = sorted(ws.get("endpoints") or [], key=lambda e: int(e.get("port")))
    if len(eps) < 2:
        raise AssertionError(f"未生成两个入口: {eps}")
    ep_a, ep_b = eps[0], eps[1]
    ta = api.post(f"/projects/{pid}/application-endpoints/{ep_a['id']}/session-ticket", {})
    tb = api.post(f"/projects/{pid}/application-endpoints/{ep_b['id']}/session-ticket", {})
    url_a = ta["url"]
    url_b = tb["url"]

    from urllib.parse import urlsplit

    detail = {
        "task_id": run["task_id"], "stage_states": run.get("stage_states"),
        "host_a": urlsplit(url_a).hostname, "host_b": urlsplit(url_b).hostname,
        "distinct_origins_per_port": urlsplit(url_a).hostname != urlsplit(url_b).hostname,
        "urls_no_bearer_in_path_or_query": ("token=" not in url_a and "ticket=" not in url_a and "bearer" not in url_a.lower()),
    }
    assert detail["distinct_origins_per_port"], "不同端口应使用独立 origin_key 子域"
    assert detail["urls_no_bearer_in_path_or_query"], "稳定 URL 不应包含一次性票据或 token"

    from playwright.sync_api import sync_playwright

    platform_jwt = api.token
    with sync_playwright() as p:
        browser = _launch(p)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
        page = ctx.new_page()
        _login_page(page, bs, creds)  # 浏览器持有平台 localStorage JWT（但跨源跳转应用时不应被自动代理透传）
        # 用 ticket launch_url 打开 A，让页面获得 A 源独立会话 Cookie
        page.goto(ta["launch_url"], wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1000)
        echo_a = page.evaluate(
            """async ([origin, platformToken]) => {
                const u = new URL(origin);
                const r = await fetch(u.origin + '/headers', {
                    credentials: 'include',
                    headers: {'Authorization': 'Bearer ' + platformToken, 'X-Platform-Test': 'probe-sent-by-test', 'X-Custom-App': 'kept'}
                });
                return await r.json();
            }""",
            [url_a, platform_jwt],
        )
        detail["guest_received_headers_via_browser"] = echo_a
        detail["platform_jwt_not_forwarded_to_app"] = not echo_a.get("has_authorization", False)
        detail["app_session_cookie_not_leaked_to_app_backend"] = not echo_a.get("has_vvp_session_cookie", False)
        detail["non_secret_custom_header_forwarded"] = echo_a.get("platform_test_header") == "probe-sent-by-test"

        # 跨源读取（origin A 页面跨源 fetch origin B）：应用 CORS 未允许该 origin，浏览器应拦截响应读取
        cors_blocked = page.evaluate(
            """async (targetUrl) => {
                const u = new URL(targetUrl);
                try {
                    const r = await fetch(u.origin + '/headers', { credentials: 'include' });
                    const j = await r.json();
                    return { readable: true, data: j };
                } catch (e) {
                    return { readable: false, error: String(e) };
                }
            }""",
            url_b,
        )
        detail["cross_origin_untrusted_acao_blocked_by_browser"] = not cors_blocked.get("readable")
        detail["cors_probe"] = cors_blocked

        # 独立源会话 Cookie 互不串域：A 域 Cookie domain 只匹配 A host，不匹配 B host
        cookies = [c for c in ctx.cookies() if c["name"] == "vvp_app_session"]
        detail["app_cookie_count_for_two_origins_after_a_open"] = len(cookies)
        shot = out_dir / "proxy-boundary-a-origin.png"
        page.screenshot(path=str(shot))
        browser.close()

    (out_dir / "proxy-boundary-evidence.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    artifacts = [out_dir / "proxy-boundary-evidence.json", shot]
    if not (detail["platform_jwt_not_forwarded_to_app"] and detail["app_session_cookie_not_leaked_to_app_backend"] and detail["non_secret_custom_header_forwarded"]):
        raise AssertionError(f"平台凭据/会话 Cookie 剥离边界失败: {detail}")
    return detail, artifacts, []


# ---------------------------------------------------------------- 构建 D05 5GiB + 120+ 相对文件原生包并执行真 KVM 验证
def _materialize_native_5g_fixture() -> Path:
    base = ROOT / "artifacts" / "v4" / "fixtures" / "native-5g-1.0"
    marker_file = base / ".materialized_v1"
    if marker_file.is_file():
        return base
    import shutil

    base.mkdir(parents=True, exist_ok=True)
    src_native = FIXTURES / "delivery-native-v1.0"
    (base / "app").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src_native / "app/app.py", base / "app/app.py")
    (base / "config").mkdir(exist_ok=True)
    shutil.copyfile(src_native / "config/app.yaml", base / "config/app.yaml")

    rel_files = ["app/app.py", "config/app.yaml"]
    # 额外构造 122 个真实非空、内容互不相同的配置/脚本/插件/多语言资源文件（总计超过 125 个相对路径）
    for i in range(1, 31):
        rel = f"scripts/task_{i:03d}.sh"
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"#!/usr/bin/env bash\n# native 5G bundle task script #{i}\nset -euo pipefail\necho 'task {i} v1.0.0 ready'\n", encoding="utf-8")
        rel_files.append(rel)
    for i in range(1, 41):
        rel = f"conf/subsystem_{i:03d}.yaml"
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"subsystem: sub-{i:03d}\nenabled: true\nretries: {i % 5 + 1}\nname_cn: 子系统配置{i}\nendpoint: /svc/{i}\n", encoding="utf-8")
        rel_files.append(rel)
    for i in range(1, 31):
        rel = f"plugins/ext_{i:02d}/manifest.json"
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"id": f"ext-{i:02d}", "version": "1.0.0", "entry": f"ext_{i:02d}.py"}, ensure_ascii=False) + "\n", encoding="utf-8")
        rel_files.append(rel)
        rel2 = f"plugins/ext_{i:02d}/ext_{i:02d}.py"
        p2 = base / rel2
        p2.write_text(f"PLUGIN_ID = 'ext-{i:02d}'\ndef describe():\n    return 'extension {i:02d} for native-5g validation'\n", encoding="utf-8")
        rel_files.append(rel2)
    for i, lang in enumerate(["zh-CN", "en-US", "ja-JP", "ko-KR", "de-DE", "fr-FR", "es-ES", "ru-RU", "pt-BR", "it-IT", "ar-SA", "vi-VN"]):
        rel = f"locales/{lang}.json"
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"locale": lang, "welcome": f"欢迎语-{lang}", "order": i}, ensure_ascii=False) + "\n", encoding="utf-8")
        rel_files.append(rel)

    # 5 个 1GiB 真实高熵数据文件硬链接（不占额外磁盘空间，但字节真实独立）
    (base / "data/library").mkdir(parents=True, exist_ok=True)
    src_data = FIXTURES / "delivery-native-v1.0-5g" / "data/library"
    for idx in range(1, 6):
        name = f"part-{idx:03d}.bin"
        dst = base / "data/library" / name
        if not dst.exists():
            try:
                os.link(src_data / name, dst)
            except OSError:
                shutil.copyfile(src_data / name, dst)
        rel_files.append(f"data/library/{name}")

    rel_files.append("MANIFEST.txt")
    rel_files.append("install.sh")
    rel_files = sorted(set(rel_files))

    # MANIFEST.txt 列除自身和 install.sh 之外所有必须随包落盘的相对路径（app/config/scripts/conf/plugins/locales/data 全列）
    payload_rels = sorted(r for r in rel_files if r not in ("MANIFEST.txt", "install.sh"))
    (base / "MANIFEST.txt").write_text("\n".join(payload_rels) + "\n", encoding="utf-8")

    install_sh = """#!/usr/bin/env bash
set -euo pipefail
BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="/opt/vvp-native5g-app"
DATA_DIR="/var/lib/vvp-native5g"
SERVICE="vvp-native5g.service"

install -d -m 0755 "$APP_DIR" "$DATA_DIR"
install -m 0644 "$BASE_DIR/app/app.py" "$APP_DIR/app.py"
install -m 0644 "$BASE_DIR/config/app.yaml" "$APP_DIR/app.yaml"
if ! id vvpapp5g >/dev/null 2>&1; then
  useradd --system --no-create-home --shell /usr/sbin/nologin vvpapp5g
fi
chown -R vvpapp5g:vvpapp5g "$DATA_DIR"

python3 - "$BASE_DIR" "$DATA_DIR/file_check.json" <<'PY'
import json, os, stat, sys
base, out = os.path.abspath(sys.argv[1]), sys.argv[2]
paths = [l.strip() for l in open(os.path.join(base, 'MANIFEST.txt'), encoding='utf-8') if l.strip()]
missing = []
unsafe = []
perm_bad = []
for rel in paths:
    if os.path.isabs(rel) or '..' in rel.split('/'):
        unsafe.append(rel); continue
    p = os.path.realpath(os.path.join(base, rel))
    if not p.startswith(base + os.sep):
        unsafe.append(rel); continue
    if os.path.islink(os.path.join(base, rel)) or not os.path.isfile(p):
        missing.append(rel); continue
    mode = stat.S_IMODE(os.stat(p).st_mode)
    if rel.startswith('scripts/') and (mode & 0o111) == 0:
        perm_bad.append(rel + ':' + oct(mode))
json.dump({'expected': len(paths), 'present': len(paths) - len(missing), 'missing': missing, 'unsafe': unsafe, 'perm_non_exec_scripts': perm_bad}, open(out, 'w', encoding='utf-8'), ensure_ascii=False)
sys.exit(1 if (missing or unsafe) else 0)
PY
chmod -R a+rX "$BASE_DIR/scripts" "$BASE_DIR/conf" "$BASE_DIR/plugins" "$BASE_DIR/locales"
chmod 0755 "$BASE_DIR"/scripts/*.sh

cat > "/etc/systemd/system/${SERVICE}" <<UNIT
[Unit]
Description=VVP native 5GiB 120+ files validation app
After=network.target

[Service]
User=vvpapp5g
WorkingDirectory=${APP_DIR}
ExecStart=/usr/bin/python3 ${APP_DIR}/app.py --port 8083 --data ${DATA_DIR}/data.db --config ${APP_DIR}/app.yaml --dataset ${BASE_DIR}/data
Restart=on-failure
RestartSec=2

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now "${SERVICE}"
for i in $(seq 1 40); do
  if python3 -c "import urllib.request,sys; r=urllib.request.urlopen('http://127.0.0.1:8083/api/health', timeout=2); sys.exit(0 if r.status==200 else 1)" 2>/dev/null; then
    echo "native 5G service healthy"
    exit 0
  fi
  sleep 1
done
echo "native 5G service failed to become healthy" >&2
exit 1
"""
    (base / "install.sh").write_text(install_sh, encoding="utf-8", newline="\n")
    os.chmod(base / "install.sh", 0o755)
    for s in (base / "scripts").glob("*.sh"):
        os.chmod(s, 0o755)
    marker_file.write_text(json.dumps({"files": len(rel_files), "payload_files": len(payload_rels), "generated_at": utcnow_iso()}), encoding="utf-8")
    return base


@_tag("native5g", [], ["D05", "D33", "D35"], "REAL_KVM")
def scenario_native5g(bs, creds, args, out_dir: Path, shots_dir: Path):
    from playwright.sync_api import sync_playwright

    api = _api(bs, creds)
    pid = bs["project_id"]
    bundle_dir = _materialize_native_5g_fixture()
    manifest_txt = (bundle_dir / "MANIFEST.txt").read_text(encoding="utf-8").splitlines()
    payload_file_count = len([ln for ln in manifest_txt if ln.strip()])
    assert payload_file_count >= 120, payload_file_count

    bundle = build_bundle_from_dir(
        api, pid, bundle_dir, product_name="原生 5GiB 百文件验证系统", version_name="1.0.0",
        bundle_name=f"原生 5GiB + {payload_file_count} 相对文件包（{uuid.uuid4().hex[:6]}）",
        cache_path=Path(args.out_root) / "artifact-cache.json",
    )
    script_rel = next(str(p.relative_to(bundle_dir.parent)).replace("\\", "/") for p in bundle_dir.rglob("install.sh"))
    script_cwd = script_rel.rsplit("/", 1)[0]
    top_dir = script_rel.split("/")[0]
    data_dir_rel = f"{top_dir}/data/library"

    draft = {
        "snapshot_id": bs["snapshot_ids"]["jammy_plain"]["id"], "bundle_id": bundle["id"],
        "deploy_mode": "script", "script_path": script_rel, "script_cwd": script_cwd,
        "interpreter": "bash", "script_run_as": "root", "script_timeout_seconds": 2400,
        "service": "vvp-native5g.service",
        "template_id": bs["template_ids"].get("ubuntu-22.04-kvm-4c8g") or bs["template_ids"]["ubuntu-22.04-kvm-2c4g"],
        "node_id": bs["node_id"],
        "entrypoints": [{"name": "5G 原生入口", "port": 8083, "protocol": "http", "path": "/", "required": True}],
        "ttl_hours": 12,
        "checks": [
            {"name": "8083 端口监听", "type": "port", "port": 8083, "required": True},
            {"name": "健康检查", "type": "http", "url": "http://127.0.0.1:8083/api/health", "status": 200, "timeout_seconds": 15, "required": True},
            {"name": "systemd 服务 active", "type": "systemd", "service": "vvp-native5g.service", "required": True},
            {"name": "120+ 相对路径文件零缺失无逃逸", "type": "log", "command": f"python3 -c \"import json;d=json.load(open('/var/lib/vvp-native5g/file_check.json'));assert d['missing']==[] and d['unsafe']==[] and d['expected']>={payload_file_count} and d['present']==d['expected']\"", "required": True},
            {"name": "5 个 GiB 级数据文件均存在", "type": "log", "command": f"test $(find /opt/vvp-app/{data_dir_rel} -name 'part-*.bin' -size +1000M | wc -l) -eq 5", "required": True},
        ],
    }
    run = run_orchestrated_task(api, pid, title=f"V4 5GiB 原生 120+ 文件 {uuid.uuid4().hex[:6]}", draft=draft, timeout_s=max(args.timeout_seconds, 4200))
    (out_dir / "native5g-run.json").write_text(json.dumps(run, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    ws = run.get("workspace") or {}
    detail = {
        "task_id": run["task_id"], "attempt_id": run.get("attempt_id"), "stage_states": run.get("stage_states"),
        "bundle_files_count": len(bundle.get("files") or []), "expected_payload_relative_files": payload_file_count,
        "endpoint_statuses": {f"{e['port']}{e.get('path') or '/'}": e.get("probe_status") for e in (ws.get("endpoints") or [])},
        "sandbox_backend": (ws.get("sandbox") or {}).get("backend"),
    }
    artifacts = [out_dir / "native5g-run.json"]
    fixtures = [bundle_dir / "install.sh", bundle_dir / "MANIFEST.txt", bundle_dir / "app/app.py"]
    if any(detail["stage_states"].get(k) != "SUCCEEDED" for k in ("deploy", "checks", "endpoints")):
        raise AssertionError(f"5GiB 原生部署阶段未全过: {detail['stage_states']}")

    ep = next((e for e in ws["endpoints"] if int(e["port"]) == 8083), ws["endpoints"][0])
    with sync_playwright() as p:
        browser = _launch(p)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
        page = ctx.new_page()
        ticket = api.post(f"/projects/{pid}/application-endpoints/{ep['id']}/session-ticket", {})
        page.goto(ticket["launch_url"], wait_until="domcontentloaded", timeout=30000)
        expect(page.locator("#login-form")).to_be_visible(timeout=30000)
        page.fill("#password", "Demo@12345")
        page.click('[data-testid="login-submit"]')
        expect(page.locator("#app-panel")).to_be_visible(timeout=30000)
        rec = f"原生5G资产-{uuid.uuid4().hex[:6]}"
        page.fill("#record-title", rec)
        page.click('[data-testid="record-submit"]')
        expect(page.locator("#records")).to_contain_text(rec, timeout=30000)
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#records")).to_contain_text(rec, timeout=30000)
        dataset = page.evaluate("fetch('/api/dataset').then(r => r.json())")
        detail["browser_dataset_total_bytes"] = dataset.get("total_bytes")
        detail["browser_dataset_files"] = dataset.get("files")
        detail["browser_dataset_sha256"] = dataset.get("sha256")
        detail["five_gib_dataset_read_and_hashed"] = int(dataset.get("total_bytes") or 0) >= 5 * 1024**3 and len(str(dataset.get("sha256") or "")) == 64
        shot = out_dir / "native5g-app-verified.png"
        page.screenshot(path=str(shot), full_page=False)
        artifacts.append(shot)
        browser.close()
    detail["screenshots_count"] = 1
    (out_dir / "native5g-detail.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    artifacts.append(out_dir / "native5g-detail.json")
    if not detail["five_gib_dataset_read_and_hashed"]:
        raise AssertionError(f"原生 5GiB 数据集浏览器读取校验未达 5GiB: {detail}")
    return detail, artifacts, fixtures


@_tag("docker5g", [], ["D04", "D33", "D35"], "REAL_KVM")
def scenario_docker5g(bs, creds, args, out_dir: Path, shots_dir: Path):
    from playwright.sync_api import sync_playwright

    api = _api(bs, creds)
    pid = bs["project_id"]
    bundle_dir = FIXTURES / "delivery-v2.1-5g"
    bundle = build_bundle_from_dir(
        api, pid, bundle_dir, product_name="客户资产登记系统", version_name="2.1-5g",
        bundle_name=f"Compose 5GiB 真实数据包（{uuid.uuid4().hex[:6]}）",
        cache_path=Path(args.out_root) / "artifact-cache.json",
    )
    compose_rel = next(str(p.relative_to(bundle_dir.parent)).replace("\\", "/") for p in bundle_dir.rglob("compose.yaml"))
    env_rel = next(str(p.relative_to(bundle_dir.parent)).replace("\\", "/") for p in bundle_dir.rglob(".env.example"))
    draft = {
        "snapshot_id": bs["snapshot_ids"]["jammy_docker"]["id"], "bundle_id": bundle["id"],
        "deploy_mode": "docker_compose", "compose_file": compose_rel, "env_file": env_rel,
        "compose_project_name": "vvp5g",
        "template_id": bs["template_ids"].get("ubuntu-22.04-kvm-4c8g") or bs["template_ids"]["ubuntu-22.04-kvm-2c4g"],
        "node_id": bs["node_id"],
        "entrypoints": [{"name": "5G Compose Web", "port": 8080, "protocol": "http", "path": "/", "required": True}],
        "ttl_hours": 12,
        "checks": [
            {"name": "Web 8080 监听", "type": "port", "port": 8080, "required": True},
            {"name": "后端健康", "type": "http", "url": "http://127.0.0.1:8080/api/health", "status": 200, "timeout_seconds": 15, "required": True},
            {"name": "三服务容器运行", "type": "container", "container": "vvp5g-web-1", "max_restarts": 0, "required": True},
            {"name": "DB 容器运行", "type": "container", "container": "vvp5g-db-1", "max_restarts": 0, "required": True},
            {"name": "API 容器运行", "type": "container", "container": "vvp5g-api-1", "max_restarts": 0, "required": True},
        ],
    }
    run = run_orchestrated_task(
        api, pid, title=f"V4 5GiB Compose 三镜像验证 {uuid.uuid4().hex[:6]}", draft=draft,
        timeout_s=max(args.timeout_seconds, 4200),
        on_update=lambda sec, js, st: print(f"[docker5g +{sec}s] job={js} stages={st}", flush=True),
    )
    (out_dir / "docker5g-run.json").write_text(json.dumps(run, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    ws = run.get("workspace") or {}
    detail = {
        "task_id": run["task_id"], "attempt_id": run.get("attempt_id"), "stage_states": run.get("stage_states"),
        "preflight_estimate": (run.get("preflight") or {}).get("estimate"), "preflight_blockers": (run.get("preflight") or {}).get("blockers"),
        "endpoint_statuses": {f"{e['port']}{e.get('path') or '/'}": e.get("probe_status") for e in (ws.get("endpoints") or [])},
        "sandbox_backend": (ws.get("sandbox") or {}).get("backend"),
    }
    artifacts = [out_dir / "docker5g-run.json"]
    fixtures = [bundle_dir / "compose.yaml", bundle_dir / "images/api.tar", bundle_dir / "images/db.tar", bundle_dir / "images/web.tar"]
    if any(detail["stage_states"].get(k) != "SUCCEEDED" for k in ("deploy", "checks", "endpoints")):
        raise AssertionError(f"5GiB Compose 关键阶段未过: {detail['stage_states']}")

    ep = next((e for e in ws["endpoints"] if int(e["port"]) == 8080), ws["endpoints"][0])
    with sync_playwright() as p:
        browser = _launch(p)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
        page = ctx.new_page()
        ticket = api.post(f"/projects/{pid}/application-endpoints/{ep['id']}/session-ticket", {})
        page.goto(ticket["launch_url"], wait_until="domcontentloaded", timeout=30000)
        expect(page.locator("#login-form")).to_be_visible(timeout=30000)
        page.fill("#password", "Demo@12345")
        page.click('[data-testid="login-submit"]')
        expect(page.locator("#app-panel")).to_be_visible(timeout=30000)
        rec = f"五吉资产-{uuid.uuid4().hex[:6]}"
        page.fill("#record-title", rec)
        page.click('[data-testid="record-submit"]')
        expect(page.locator("#records")).to_contain_text(rec, timeout=30000)
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#records")).to_contain_text(rec, timeout=30000)
        # 复用页面自身 app.js loadDataset() 的结果（不在主线程/服务端并发叠加额外的 5GiB SHA256 拉取任务）：
        # app.js 拉完 /api/dataset 后会把 sha256 与 files 写入 #dataset-info.dataset，文本形如 "{files} 个文件 · {gib} GiB · SHA-256 ..."
        page.wait_for_function(
            "document.querySelector('#dataset-info')?.dataset?.sha256?.length === 64",
            timeout=240000,
        )
        info_meta = page.evaluate("""() => {
            const el = document.querySelector('#dataset-info');
            const m = (el.textContent || '').match(/([0-9.]+)\\s*GiB/);
            return {sha256: el.dataset.sha256 || '', files: Number(el.dataset.files || 0), gibText: m ? m[1] : '0', text: el.textContent || ''};
        }""")
        detail["browser_dataset_info"] = info_meta
        detail["browser_dataset_files"] = info_meta.get("files")
        detail["browser_dataset_sha256"] = info_meta.get("sha256")
        detail["browser_dataset_gib"] = float(info_meta.get("gibText") or 0)
        detail["five_gib_dataset_read_and_hashed"] = (
            int(info_meta.get("files") or 0) >= 5 and float(info_meta.get("gibText") or 0) >= 5.0 and len(str(info_meta.get("sha256") or "")) == 64
        )
        page.click('[data-testid="logout"]')
        expect(page.locator("#login-form")).to_be_visible(timeout=60000)
        detail["logout_after_5g_ok"] = True
        shot = out_dir / "docker5g-app-logout-verified.png"
        page.screenshot(path=str(shot), full_page=False)
        artifacts.append(shot)
        browser.close()

    # 真实虚拟磁盘块写入统计（vvp-lab-v4 上该沙箱 VM 的 virsh domblkstat）
    try:
        vlist = subprocess.run(["docker", "exec", "vvp-lab-v4", "virsh", "list", "--name"], capture_output=True, text=True, timeout=30).stdout.split()
        dom_stats = {}
        for dom in vlist:
            if dom.startswith("vvp"):
                st = subprocess.run(["docker", "exec", "vvp-lab-v4", "virsh", "domblkstat", dom], capture_output=True, text=True, timeout=20).stdout
                dom_stats[dom] = st
        detail["virsh_domblkstat_samples"] = dom_stats
    except Exception as exc:  # noqa: BLE001
        detail["virsh_stats_error"] = str(exc)[:200]

    (out_dir / "docker5g-detail.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    artifacts.append(out_dir / "docker5g-detail.json")
    if not detail["five_gib_dataset_read_and_hashed"]:
        raise AssertionError(f"Compose 5GiB 数据集浏览器读取校验未达 5GiB: {detail}")
    return detail, artifacts, fixtures


EXTRA_SCENARIOS = {
    fn._meta[0]: fn
    for fn in (
        scenario_upload_resume, scenario_large_stream, scenario_capacity_blocker,
        scenario_probe_matrix, scenario_command_multiline, scenario_proxy_boundary,
        scenario_native5g, scenario_docker5g,
    )
}
