"""Use actual Ubuntu/Debian container and KVM/TCG captures for the reproduction gate."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
PROJECT_KEY = os.environ.get("VVP_PROJECT_KEY", "demo")
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else "artifacts/test-evidence/p4-07-gate")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"

RULES = [
    {
        "id": "R-GLIBC",
        "title": "glibc 最低版本",
        "fact_key": "lib.glibc",
        "operator": "version_gte",
        "expected": "2.31",
        "scheme": "deb",
        "severity": "blocker",
        "fidelity": "EXACT",
        "remediation": "升级目标系统或提供兼容构建",
    },
    {
        "id": "R-AVX2",
        "title": "CPU 需具备 AVX2",
        "fact_key": "cpu.flags",
        "operator": "contains_all",
        "expected": ["avx2", "fma"],
        "severity": "warn",
        "fidelity": "EXACT",
    },
]


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    (EVID / name).write_text(text, encoding="utf-8")


def login() -> tuple[httpx.Client, int]:
    client = httpx.Client(timeout=180)
    resp = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    resp.raise_for_status()
    client.headers.update({"Authorization": f"Bearer {resp.json()['access_token']}"})
    pid = next(p["id"] for p in client.get(f"{API}/projects").json() if p["key"] == PROJECT_KEY)
    return client, pid


def sync_node(client: httpx.Client) -> dict:
    nodes = client.get(f"{API}/execution-nodes").json()
    node = next((n for n in nodes if n["name"] == "lab-node-1"), None)
    if node is None:
        raise RuntimeError("未登记 lab-node-1，请先运行 scripts/p4/e2e_sandbox.py")
    resp = client.post(f"{API}/execution-nodes/{node['id']}/sync")
    resp.raise_for_status()
    body = resp.json()
    save("node-sync.json", body)
    log(
        f"节点 {body['name']} ONLINE arch={body['arch']} kvm={body['capabilities'].get('kvm')} "
        f"baselines={body['capabilities'].get('allowed_cpu_baselines')}"
    )
    return body


def ensure_image_and_template(client: httpx.Client, pid: int) -> dict:
    images = client.get(f"{API}/projects/{pid}/os-images").json()
    image = next((i for i in images if i["name"] == "ubuntu-22.04-amd64"), None)
    if image is None:
        raise RuntimeError("缺少镜像 ubuntu-22.04-amd64，请先运行 scripts/p4/e2e_sandbox.py")
    if not image["verified"]:
        raise RuntimeError("需要已登记并验证的 Ubuntu 22.04 镜像")
    templates = client.get(f"{API}/projects/{pid}/sandbox-templates").json()
    template = next((t for t in templates if t["name"] == "ubuntu2204-2c2g"), None)
    if template is None:
        raise RuntimeError("缺少模板 ubuntu2204-2c2g，请先运行 scripts/p4/e2e_sandbox.py")
    save("image-template.json", {"image": image, "template": template})
    log(f"镜像 {image['name']} verified={image['verified']} 模板 {template['name']} backend={template['backend']}")
    return {"image": image, "template": template}


def setup_product(client: httpx.Client, pid: int) -> dict:
    stamp = time.strftime("%H%M%S")
    product = client.post(f"{API}/projects/{pid}/products", json={"name": f"P4-07门禁产品-{stamp}"}).json()
    version = client.post(f"{API}/projects/{pid}/products/{product['id']}/versions", json={"version": "1.0.0"}).json()
    contract = client.post(
        f"{API}/projects/{pid}/product-versions/{version['id']}/contracts", json={"rules": RULES}
    ).json()
    published = client.post(f"{API}/projects/{pid}/contracts/{contract['id']}/publish")
    if published.status_code != 200:
        raise RuntimeError(f"契约发布失败 {published.status_code}: {published.text[:300]}")

    content = (ROOT / "scripts" / "p0" / "preflight_linux.sh").read_bytes()
    session = client.post(
        f"{API}/projects/{pid}/artifacts/upload-sessions",
        json={"filename": "preflight_linux.sh", "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()},
    ).json()
    chunk = session["chunk_size"]
    for index, offset in enumerate(range(0, len(content), chunk)):
        client.put(
            f"{API}/projects/{pid}/artifacts/upload-sessions/{session['id']}/chunks/{index}",
            content=content[offset : offset + chunk],
            headers={"Content-Type": "application/octet-stream"},
        ).raise_for_status()
    artifact = client.post(
        f"{API}/projects/{pid}/artifacts/upload-sessions/{session['id']}/complete",
        json={"kind": "script", "product_version_id": version["id"], "deployment_mode": "native"},
    )
    if artifact.status_code >= 400:
        raise RuntimeError(f"制品上传失败 {artifact.status_code}: {artifact.text[:400]}")
    log(f"产品 id={product['id']} 版本 id={version['id']} 契约 id={contract['id']} 制品 id={artifact.json()['id']}")
    return {
        "product": product,
        "version": version,
        "contract": contract,
        "artifact": artifact.json(),
    }


def import_report(client: httpx.Client, pid: int, name: str, content: bytes, alias: str) -> dict:
    resp = client.post(
        f"{API}/projects/{pid}/environment-reports/import",
        files={"file": (name, content, "application/json")},
        data={"host_alias": alias},
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"快照导入失败 {resp.status_code}: {resp.text[:400]}")
    return resp.json()


def create_plan(client: httpx.Client, pid: int, ctx: dict, snapshot_id: int, *, note: str = "") -> dict:
    run = client.post(
        f"{API}/projects/{pid}/compatibility-runs",
        json={
            "snapshot_id": snapshot_id,
            "contract_version_id": ctx["contract"]["id"],
            "product_version_id": ctx["version"]["id"],
            "artifact_id": ctx["artifact"]["id"],
        },
    )
    if run.status_code >= 400:
        raise RuntimeError(f"兼容性分析失败 {run.status_code}: {run.text[:400]}")
    plan = client.post(f"{API}/projects/{pid}/reproduction-plans", json={"run_id": run.json()["id"]})
    if plan.status_code >= 400:
        raise RuntimeError(f"复现计划失败 {plan.status_code}: {plan.text[:400]}")
    body = plan.json()
    confirmed = client.post(
        f"{API}/projects/{pid}/reproduction-plans/{body['id']}/confirm",
        json={"note": note or ("存在阻断项，明确用于诊断；门禁仍需阻断合格结论" if body["plan"]["blocking_reasons"] else "按计划复现")},
    )
    if confirmed.status_code >= 400:
        raise RuntimeError(f"计划确认失败 {confirmed.status_code}: {confirmed.text[:400]}")
    return {"run": run.json(), "plan": confirmed.json()}


def wait_job(client: httpx.Client, job_id: int, timeout: float = 900) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"{API}/jobs/{job_id}").json()
        if job["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            return job
        time.sleep(3)
    return job


def run_gate_scenario(
    client: httpx.Client, pid: int, *, label: str, snapshot_id: int, name: str, template_id: int
) -> dict:
    plan_bundle = create_plan(client, pid, SCENARIO_CTX, snapshot_id)
    plan = plan_bundle["plan"]
    save(f"{label}-plan.json", plan)
    log(
        f"[{label}] 计划 id={plan['id']} state={plan['state']} route={plan['route']} "
        f"blocking={plan['plan']['blocking_reasons']} image_os_match={plan['plan']['image']['os_match'] if plan['plan']['image'] else None}"
    )
    created = client.post(
        f"{API}/projects/{pid}/sandboxes", json={"name": name, "template_id": template_id, "plan_id": plan["id"], "ttl_hours": 2}
    )
    if created.status_code >= 400:
        raise RuntimeError(f"[{label}] 创建沙箱失败 {created.status_code}: {created.text[:600]}")
    body = created.json()
    sandbox_id = body["sandbox"]["id"]
    log(f"[{label}] 沙箱 id={sandbox_id} job={body['job_id']} ssh_port={body['sandbox']['ssh_port']}")
    job = wait_job(client, body["job_id"])
    save(f"{label}-job.json", job)
    detail = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    save(f"{label}-sandbox.json", detail)
    repro = (detail.get("detail") or {}).get("reproduction") or {}
    log(
        f"[{label}] job={job['status']} state={detail['state']} repro={detail['repro_status']} "
        f"blocked={repro.get('blocked_facts')} degraded={repro.get('degraded_facts')} unverified={repro.get('unverified_facts')}"
    )
    return {"sandbox_id": sandbox_id, "job": job, "detail": detail, "plan": plan, "reproduction": repro}


def delete_sandbox(client: httpx.Client, pid: int, sandbox_id: int, label: str) -> dict:
    resp = client.delete(f"{API}/projects/{pid}/sandboxes/{sandbox_id}")
    if resp.status_code >= 400:
        return {"status": resp.status_code, "body": resp.text[:400]}
    job = wait_job(client, resp.json()["job_id"], timeout=300)
    detail = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    log(f"[{label}] 删除 job={job['status']} state={detail['state']} cleanup={detail['cleanup_status']}")
    save(f"{label}-after-delete.json", {"job": job, "sandbox": detail})
    return {"job": job, "sandbox": detail}


SCENARIO_CTX: dict = {}


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    log(f"API={API} 证据目录={EVID}")
    client, pid = login()
    log(f"项目 {PROJECT_KEY} id={pid}")
    sync_node(client)
    env = ensure_image_and_template(client, pid)
    ctx = setup_product(client, pid)
    SCENARIO_CTX.update(ctx)
    template_id = env["template"]["id"]

    sources = ROOT / "artifacts/test-evidence"
    stamp = time.strftime("%H%M%S")
    results: dict[str, dict] = {}

    def actual(source, label):
        path = sources / source
        captured = import_report(client, pid, path.name, path.read_bytes(), f"gate-{label}-{stamp}")
        save(f"snapshot-{label}.json", {"id": captured["id"], "report_id": captured["report_id"], "source": source})
        return captured

    real = actual("p0-collector/report-amd64.json", "real")
    degraded = run_gate_scenario(client, pid, label="degraded", snapshot_id=real["id"], name=f"gate-degraded-{stamp}", template_id=template_id)
    results["degraded"] = {
        "repro_status": degraded["detail"]["repro_status"],
        "vm_state": degraded["detail"]["state"],
        "blocked_facts": degraded["reproduction"].get("blocked_facts"),
        "degraded_facts": degraded["reproduction"].get("degraded_facts"),
    }
    delete_sandbox(client, pid, degraded["sandbox_id"], "degraded")

    debian = actual("p0-collector/debian12.json", "debian")
    blocked = run_gate_scenario(client, pid, label="blocked", snapshot_id=debian["id"], name=f"gate-blocked-{stamp}", template_id=template_id)
    results["blocked"] = {
        "repro_status": blocked["detail"]["repro_status"],
        "vm_state": blocked["detail"]["state"],
        "plan_blocking": blocked["plan"]["plan"]["blocking_reasons"],
        "blocked_facts": blocked["reproduction"].get("blocked_facts"),
    }
    delete_sandbox(client, pid, blocked["sandbox_id"], "blocked")

    ref = actual("p0-02-kvm-v3/guest-environment-report.json", "reference")
    verified = run_gate_scenario(client, pid, label="verified", snapshot_id=ref["id"], name=f"gate-verified-{stamp}", template_id=template_id)
    results["verified"] = {
        "repro_status": verified["detail"]["repro_status"],
        "vm_state": verified["detail"]["state"],
        "degraded_facts": verified["reproduction"].get("degraded_facts"),
        "differences": verified["reproduction"].get("differences"),
    }
    delete_sandbox(client, pid, verified["sandbox_id"], "verified")

    # 4) ARCH_MISMATCH：目标架构 aarch64，禁止用 x86_64 镜像冒充
    snap_arm = actual("p0-04-arm64-tcg/guest-environment-report.json", "arm64")
    plan_bundle = create_plan(client, pid, ctx, snap_arm["id"])
    save("arch-plan.json", plan_bundle["plan"])
    log(f"[arch] 计划 id={plan_bundle['plan']['id']} route={plan_bundle['plan']['route']} blocking={plan_bundle['plan']['plan']['blocking_reasons']}")
    arm_create = client.post(
        f"{API}/projects/{pid}/sandboxes",
        json={"name": f"gate-arm-{stamp}", "template_id": template_id, "plan_id": plan_bundle["plan"]["id"], "ttl_hours": 2},
    )
    save("arch-create-response.json", {"status": arm_create.status_code, "body": arm_create.text[:800]})
    log(f"[arch] 用 x86_64 镜像创建 aarch64 目标沙箱 -> {arm_create.status_code} {arm_create.text[:160]}")
    results["arch_mismatch"] = {
        "status": arm_create.status_code,
        "error_code": arm_create.json().get("error_code") if arm_create.status_code < 500 else None,
        "plan_blocking": plan_bundle["plan"]["plan"]["blocking_reasons"],
    }

    checks = {
        "degraded_real_container": results["degraded"]["repro_status"] == "DEGRADED"
        and results["degraded"]["vm_state"] == "RUNNING",
        "blocked_os_mismatch": results["blocked"]["repro_status"] == "BLOCKED"
        and "os.id" in (results["blocked"]["blocked_facts"] or [])
        and results["blocked"]["vm_state"] == "RUNNING",
        "plan_flags_os_mismatch": "OS_IMAGE_OS_MISMATCH" in results["blocked"]["plan_blocking"],
        "verified_reference_env": results["verified"]["repro_status"] == "VERIFIED"
        and not results["verified"]["differences"],
        "arch_mismatch_rejected": results["arch_mismatch"]["status"] == 409
        and results["arch_mismatch"]["error_code"] in {"ARCH_MISMATCH", "PLAN_BACKEND_MISMATCH"},
    }
    result = {"scenarios": results, "checks": checks, "passed": all(checks.values())}
    save("result.json", result)
    log(f"结果 {json.dumps(checks, ensure_ascii=False)} passed={result['passed']}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
