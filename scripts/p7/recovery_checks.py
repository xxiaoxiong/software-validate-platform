"""Real fault drill on the disposable vvplocal Compose project."""
import hashlib
import os
import time

import httpx


def check_recovery(lab):
    docker, get, test, admin = lab.docker, lab.get, lab.test, lab.admin
    worker, db = lab.lab_service("worker"), lab.lab_service("postgres")

    def node(*args):
        return docker("exec", "vvp-lab", *args)

    def ready():
        return httpx.get("http://127.0.0.1:8000/readyz", timeout=8, trust_env=False).status_code

    def done(job):
        return lab.wait_job(admin, job, timeout=250)

    def reconcile():
        job = admin.post(f"execution-nodes/{lab.N}/reconcile").raise_for_status().json()["job_id"]
        return done(job)

    if (docker("inspect", "vvp-lab", "--format", '{{index .Config.Labels "vvp.owner"}}') != "local"
            or node("virsh", "list", "--all", "--name") or ready() != 200
            or any(j["status"] in {"QUEUED", "CLAIMED", "RUNNING"} for j in get(lab.prefix+"jobs")["items"])):
        raise RuntimeError("Requires an idle, healthy isolated lab")
    lab.log("Stopping only the dedicated worker during sandbox.create")
    url, job = lab.create("lease")
    for _ in range(50):
        row = get(url)
        if row["domain_name"] and row["domain_name"] in node("virsh", "list", "--name"):
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("No live domain for interruption test")
    name = row["domain_name"]
    before = get(f"jobs/{job}")
    test("running_before_kill", before["status"] == "RUNNING", before["status"])
    try:
        docker("kill", worker)
        test("worker_stopped", docker("inspect", worker, "--format", "{{.State.Running}}") == "false")
        other, queued = lab.create("cancel")
        test("queued", get(f"jobs/{queued}")["status"] == "QUEUED")
        response = admin.post(f"jobs/{queued}/cancel")
        test("cancel_accepted", response.status_code == 200)
        test("cancelled", get(f"jobs/{queued}")["status"] == "CANCELLED")
        test("no_side_effect", not get(other)["domain_name"])
        lab.save("cancel.json", get(f"jobs/{queued}/events"))
    finally:
        docker("start", worker)
    test("worker_restarted", docker("inspect", worker, "--format", "{{.State.Running}}") == "true")
    lab.log("Testing upload interruption and resumption with real nginx archive")
    src = lab.ROOT / "artifacts/bin/nginx-1.27-alpine.tar"
    payload = src.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    path = lab.prefix+"artifacts/upload-sessions"
    upload = admin.post(path, json=dict(filename=src.name, size_bytes=len(payload), sha256=digest)).raise_for_status().json()
    path += "/"+upload["id"]
    chunk = upload["chunk_size"]
    headers = {"Content-Type": "application/octet-stream"}
    admin.put(path+"/chunks/0", content=payload[:chunk], headers=headers).raise_for_status()
    test("incomplete_rejected", admin.post(path+"/complete", json={"kind":"docker-archive"}).status_code == 409)
    test("resume_index", get(path)["received_chunks"] == [0])
    for index, offset in enumerate(range(chunk, len(payload), chunk), 1):
        admin.put(f"{path}/chunks/{index}", content=payload[offset:offset+chunk], headers=headers).raise_for_status()
    completed = admin.post(path+"/complete", json={"kind":"docker-archive"}).raise_for_status().json()
    test("archive_sha", completed["sha256"] == digest, digest)
    test("download_equal", admin.get(lab.prefix+f"artifacts/{completed['id']}/download").content == payload)
    test("complete_idempotent", admin.post(path+"/complete", json={"kind":"docker-archive"}).json()["id"] == completed["id"])
    lab.log("Waiting for actual lease expiration")
    recovered = done(job)
    events = get(f"jobs/{job}/events")
    lab.save("interrupted.json", {"before":before,"after":recovered,"events":events})
    test("manual_recovery", recovered["status"] == "NEEDS_MANUAL_RECOVERY", recovered["status"])
    test("lease_expired", recovered["error"].get("error_code") == "LEASE_EXPIRED")
    test("one_attempt", recovered["attempts"] == 1)
    test("recovery_event", any(e["type"] == "lease_recovered" for e in events["items"]))
    test("domain_survived", name in node("virsh","list","--name"))
    node("systemctl", "restart", "vvp-agent")
    time.sleep(3)
    test("agent_active", node("systemctl","is-active","vvp-agent") == "active")
    test("agent_ping", '"ok":true' in node("agent_ctl.sh","ping"))
    live = reconcile()
    lab.save("reconcile-live.json", live)
    test("live_reconcile", live["status"] == "SUCCEEDED")
    test("no_missing", live["result"].get("missing") == [])
    lab.clean(url)
    lab.clean(other)
    test("no_domain", name not in node("virsh","list","--all","--name"))
    lab.log("Verifying disk admission and cleanup")
    tpl = admin.post(lab.prefix+"sandbox-templates", json={"name":"disk-"+lab.stamp,
        "os_image_id":int(os.environ["VVP_IMAGE_ID"]), "disk_gb":200,"backend":"kvm"}).raise_for_status().json()
    denied, jid = lab.create("disk",tpl["id"])
    failed = done(jid)
    lab.save("disk.json", failed)
    test("disk_rejected",failed["status"] == "FAILED")
    test("disk_reason","磁盘" in str(failed["error"]), failed["error"])
    test("disk_no_domain",not get(denied)["domain_name"])
    lab.clean(denied)
    lab.log("Checking readiness during dedicated database downtime")
    try:
        docker("stop", db)
        test("postgres_down", docker("inspect",db,"--format","{{.State.Running}}") == "false")
        test("liveness_up",httpx.get("http://127.0.0.1:8000/healthz").status_code == 200)
        code = ready()
        test("readiness_down",code == 503,code)
    finally:
        docker("start",db)
    for _ in range(60):
        if ready() == 200:
            break
        time.sleep(1)
    test("readiness_back",ready() == 200)
    test("history_persisted",get(f"jobs/{job}")["status"] == recovered["status"])
    final = reconcile()
    lab.save("reconcile-final.json",final)
    test("worker_back",final["status"] == "SUCCEEDED")
    for k in ("orphans","missing","orphan_overlays","orphan_networks"):
        test(k,final["result"].get(k) == [], final["result"].get(k))
    test("resources_released",not any(r["state"] == "RESERVED" for r in get(lab.prefix+"resources")["reservations"]))
    for label, args in {"domains":["virsh","list","--all","--name"], "networks":["virsh","net-list","--all","--name"],
                        "ports":["iptables","-t","nat","-S"],"overlays":["ls","-1","/var/lib/libvirt/images"]}.items():
        value = node(*args)
        lab.save(label+".txt",value)
        test(label+"_clean",name not in value and "vvp-" not in value and (label!="ports" or "22000" not in value))
    test("clean_end", not lab.active)
