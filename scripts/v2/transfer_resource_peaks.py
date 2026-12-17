"""Measure real 1/5 GiB browser and Guest transfers in the dedicated Docker lab."""
import gzip
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import psutil

from managed_deployment import API, EVIDENCE, NODE, ROOT, STAGE, create_assets, post

BASE = "http://127.0.0.1:18188"
DEST = EVIDENCE / "transfer-resource-peaks"
CONTAINERS = {"backend": "vvpv2recovery-backend-1", "worker": "vvpv2recovery-worker-1", "agent": NODE}
CGROUP_METRICS = "awk '$1==\"anon\" || $1==\"file\" || $1==\"kernel\" {print $1, $2}' /sys/fs/cgroup/memory.stat; echo current $(cat /sys/fs/cgroup/memory.current)"
DISK_METRICS = {
    "backend": 'for name in uploads artifacts; do echo "$name $(du -s -B1 "/var/lib/vvp/storage/$name" | cut -f1)"; done',
    "agent": "find /var/lib/libvirt/images -maxdepth 1 -name 'vvp-*-overlay.qcow2' -type f -printf '%b\\n' | awk '{size+=$1} END {printf \"overlays %.0f\\n\", size*512}'",
}


def docker(*args):
    return subprocess.check_output(["docker", *args], cwd=ROOT, text=True, encoding="utf8", timeout=10).strip()


def container_sample(kind):
    commands = [CGROUP_METRICS, DISK_METRICS.get(kind)]
    output = docker("exec", CONTAINERS[kind], "sh", "-ec", "; ".join(command for command in commands if command))
    return {line.split()[0]: int(line.split()[1]) for line in output.splitlines()}


def chrome_sample(pid):
    browsers = []
    try:
        children = psutil.Process(pid).children(recursive=True)
    except psutil.NoSuchProcess:
        return {"processes": 0, "working_set_bytes": 0}
    for child in children:
        try:
            if child.name().lower() in {"chrome.exe", "chrome", "chromium", "msedge.exe"}:
                browsers.append(child.memory_info().rss)
        except psutil.NoSuchProcess:
            continue
    return {"processes": len(browsers), "working_set_bytes": sum(browsers)}


def measure(executor, script, size, env):
    phase = f"{script}-{size}gib"
    samples = []
    started = time.monotonic()
    baseline = dict(zip(CONTAINERS, executor.map(container_sample, CONTAINERS)))
    try:
        with (DEST / f"{phase}.log").open("w", encoding="utf8") as log:
            job = subprocess.Popen([sys.executable, "-u", str(ROOT / "scripts/v2" / f"{script}.py"), str(size)],
                                   env=env, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            while job.poll() is None:
                row = {"seconds": round(time.monotonic() - started, 3), "chrome": chrome_sample(job.pid)}
                try:
                    row.update(zip(CONTAINERS, executor.map(container_sample, CONTAINERS)))
                except (subprocess.SubprocessError, ValueError) as exc:
                    row["sample_error"] = type(exc).__name__
                samples.append(row)
                time.sleep(1)
        assert job.returncode == 0, f"See {phase}.log"
    finally:
        (DEST / f"{phase}-samples.json").write_text(json.dumps(samples, indent=2) + "\n", encoding="utf8")
    ending = dict(zip(CONTAINERS, executor.map(container_sample, CONTAINERS)))
    assert len(samples) > 5 and not any("sample_error" in row for row in samples)
    if script == "browser_transfer":
        assert max(row["chrome"]["processes"] for row in samples) > 1
        assert ending["backend"]["uploads"] == baseline["backend"]["uploads"]
        assert ending["backend"]["artifacts"] - baseline["backend"]["artifacts"] >= size * 1024**3
    else:
        assert ending["agent"]["overlays"] == baseline["agent"]["overlays"] == 0
        assert max(row["agent"]["overlays"] for row in samples) >= size * 1024**3
    peaks = {kind: {metric: max(row[kind][metric] for row in samples) for metric in samples[0][kind]}
             for kind in (*CONTAINERS, "chrome")}
    result = {"elapsed_seconds": round(time.monotonic() - started, 2), "samples": len(samples),
              "baseline": baseline, "peaks": peaks, "after": ending}
    print(f"{phase}: recorded {len(samples)} real samples in {result['elapsed_seconds']} seconds")
    return result


def abort_partial(client, scope):
    source = ROOT / "artifacts/v2/samples/transfer-1gib.bin"
    created = post(client, scope + "artifacts/upload-sessions", filename=source.name, size_bytes=source.stat().st_size)
    upload_id = created["id"]
    path = f"{scope}artifacts/upload-sessions/{upload_id}"
    with source.open("rb") as handle:
        chunk = handle.read(created["chunk_size"])
    acknowledged = client.put(path + "/chunks/0", content=chunk).raise_for_status().json()
    assert acknowledged["received_bytes"] == len(chunk)
    assert client.delete(path).status_code == 204
    assert client.get(path).raise_for_status().json()["state"] == "ABORTED"
    assert client.put(path + "/chunks/0", content=chunk).status_code == 409
    partials = docker("exec", CONTAINERS["backend"], "find", "/var/lib/vvp/storage/uploads", "-type", "f", "-print")
    assert not partials
    return {"session": upload_id, "acknowledged_bytes": len(chunk), "state": "ABORTED", "temp_files": 0}


def main():
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    assert docker("inspect", NODE, "--format", '{{ index .Config.Labels "vvp.owner" }}') == "vvp-v2-recovery"
    DEST.mkdir(parents=True, exist_ok=True)
    sizes = {}
    for gib in (1, 5):
        path = ROOT / f"artifacts/v2/samples/transfer-{gib}gib.bin"
        assert path.stat().st_size == gib * 1024**3
        with path.open("rb") as handle:
            head = handle.read(8 * 1024**2)
        sizes[gib] = {"bytes": path.stat().st_size, "sample_gzip_ratio": round(len(gzip.compress(head)) / len(head), 3)}
        assert sizes[gib]["sample_gzip_ratio"] > 0.98
    with httpx.Client(base_url=API, timeout=60, trust_env=False) as client:
        token = post(client, "auth/login", username="admin", password=credentials["admin"])
        client.headers["Authorization"] = "Bearer " + token["access_token"]
        scope, _, _, version_id, _, _ = create_assets(client, credentials)
        product = client.get(scope + "products").raise_for_status().json()[0]
        project_id = int(scope.split("/")[1])
        node_id = next(item["id"] for item in client.get("execution-nodes").raise_for_status().json() if item["name"] == NODE)
        binding = DEST / "binding.json"
        binding.write_text(json.dumps({"project_id": project_id, "product_id": product["id"], "version_id": version_id}) + "\n", encoding="utf8")
        env = {**os.environ, "VVP_ADMIN_PASSWORD": credentials["admin"], "VVP_V2_BASE": BASE,
               "VVP_V2_READ_PROJECT": str(project_id), "VVP_V2_TRANSFER_IMAGE_PROJECT": str(project_id),
               "VVP_V2_TRANSFER_NODE": str(node_id), "VVP_V2_TRANSFER_BINDING": str(binding),
               "VVP_V2_TRANSFER_EVIDENCE": str(DEST)}
        report = {"project": project_id, "node": node_id, "file_characteristics": sizes,
                  "sampling": "One-second intervals plus Docker exec overhead. Memory is cgroup anon/file/kernel/current or Chrome process working set; disk counts allocated blocks.",
                  "partial_upload_abort": abort_partial(client, scope), "phases": {}}
        with ThreadPoolExecutor(max_workers=len(CONTAINERS)) as executor:
            for gib in (1, 5):
                for script in ("browser_transfer", "guest_transfer"):
                    report["phases"][f"{script}-{gib}gib"] = measure(executor, script, gib, env)
        assert not docker("exec", NODE, "virsh", "list", "--all", "--name")
        report["all_guest_domains_removed"] = True
        (DEST / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
