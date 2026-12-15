"""P3-05 / P3-07 真实能力驱动的兼容性判定与复现计划证据。

链路：平台 API → 已同步 /v1/capabilities 的执行节点 → 兼容性引擎 / 复现计划。
不使用静态假设的 CPU 基线与镜像清单：允许清单全部来自 Agent 实机查询结果。

用法：python scripts/p3/real_plan_evidence.py artifacts/test-evidence/p3-05-plan
"""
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
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else "artifacts/test-evidence/p3-05-plan")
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
    (EVID / name).write_text(
        json.dumps(data, ensure_ascii=False, indent=2) if not isinstance(data, str) else data,
        encoding="utf-8",
    )


def upload_script(client: httpx.Client, pid: int, version_id: int) -> dict:
    path = ROOT / "scripts" / "p0" / "preflight_linux.sh"
    content = path.read_bytes()
    sha = hashlib.sha256(content).hexdigest()
    session = client.post(
        f"{API}/projects/{pid}/artifacts/upload-sessions",
        json={"filename": "preflight_linux.sh", "size_bytes": len(content), "sha256": sha},
    ).json()
    chunk = session["chunk_size"]
    for index, offset in enumerate(range(0, len(content), chunk)):
        resp = client.put(
            f"{API}/projects/{pid}/artifacts/upload-sessions/{session['id']}/chunks/{index}",
            content=content[offset : offset + chunk],
            headers={"Content-Type": "application/octet-stream"},
        )
        resp.raise_for_status()
    resp = client.post(
        f"{API}/projects/{pid}/artifacts/upload-sessions/{session['id']}/complete",
        json={"kind": "script", "product_version_id": version_id, "deployment_mode": "native"},
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"制品上传失败 {resp.status_code}: {resp.text[:400]}")
    return resp.json()


def import_report(client: httpx.Client, pid: int, filename: str, content: bytes, alias: str) -> dict:
    resp = client.post(
        f"{API}/projects/{pid}/environment-reports/import",
        files={"file": (filename, content, "application/json")},
        data={"host_alias": alias},
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"快照导入失败 {resp.status_code}: {resp.text[:400]}")
    return resp.json()


def main() -> int:
    log(f"API={API} 证据目录={EVID}")
    TIMELINE.write_text("", encoding="utf-8")
    client = httpx.Client(timeout=120)
    login = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    login.raise_for_status()
    client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})

    pid = next(p["id"] for p in client.get(f"{API}/projects").json() if p["key"] == PROJECT_KEY)
    log(f"项目 {PROJECT_KEY} id={pid}")

    # 1) 节点真实能力：/v1/node + /v1/capabilities 双请求
    nodes = client.get(f"{API}/execution-nodes").json()
    node = next((n for n in nodes if n["name"] == "lab-node-1"), None)
    if node is None:
        log("未找到 lab-node-1，先运行 scripts/p4/e2e_sandbox.py 注册节点")
        return 1
    sync = client.post(f"{API}/execution-nodes/{node['id']}/sync")
    if sync.status_code >= 400:
        log(f"节点同步失败 {sync.status_code}: {sync.text[:400]}")
        return 1
    node = sync.json()
    save("node-sync.json", node)
    caps = node["capabilities"]
    log(
        f"节点能力 baselines={caps.get('allowed_cpu_baselines')} images={caps.get('allowed_images')} "
        f"max_domains={caps.get('max_domains')} synced_at={caps.get('capabilities_synced_at')}"
    )
    if "agent_token_sealed" in caps or "agent_token" in caps:
        log("严重问题：节点接口泄露 Agent 令牌")
        return 1
    if not caps.get("allowed_cpu_baselines") or not caps.get("allowed_images"):
        log("节点未上报允许清单，无法验证能力驱动逻辑")
        return 1

    # 2) 产品 / 版本 / 已发布契约
    stamp = time.strftime("%H%M%S")
    product = client.post(
        f"{API}/projects/{pid}/products", json={"name": f"P3证据产品-{stamp}", "description": "P3-05/P3-07 实机证据"}
    ).json()
    version = client.post(
        f"{API}/projects/{pid}/products/{product['id']}/versions", json={"version": "1.0.0"}
    ).json()
    contract = client.post(
        f"{API}/projects/{pid}/product-versions/{version['id']}/contracts", json={"rules": RULES}
    ).json()
    published = client.post(f"{API}/projects/{pid}/contracts/{contract['id']}/publish")
    if published.status_code != 200:
        log(f"契约发布失败 {published.status_code}: {published.text[:300]}")
        return 1
    save("contract-published.json", published.json())
    log(f"产品 id={product['id']} 版本 id={version['id']} 契约 id={contract['id']} 已发布")

    # 3) 真实制品（仓库内采集器预检脚本）上传并分析
    artifact = upload_script(client, pid, version["id"])
    save("artifact.json", artifact)
    log(f"制品 id={artifact['id']} kind={artifact['kind']} sha256={artifact['sha256'][:16]}…")

    # 4) 客户环境快照（真实 fixture）
    fixture = ROOT / "fixtures" / "environment" / "customer-a-ubuntu2204.json"
    snapshot = import_report(client, pid, fixture.name, fixture.read_bytes(), f"p3-customer-{stamp}")
    save("snapshot-customer.json", {"id": snapshot["id"], "host_alias": snapshot.get("host_alias")})
    log(f"客户快照 id={snapshot['id']}（x86-64-v3 目标）")

    run = client.post(
        f"{API}/projects/{pid}/compatibility-runs",
        json={
            "snapshot_id": snapshot["id"],
            "contract_version_id": contract["id"],
            "product_version_id": version["id"],
            "artifact_id": artifact["id"],
        },
    )
    if run.status_code >= 400:
        log(f"兼容性分析失败 {run.status_code}: {run.text[:400]}")
        return 1
    run_body = run.json()
    save("compatibility-run.json", run_body)
    log(f"兼容性结论={run_body['summary']['conclusion']} counts={run_body['summary']['counts']}")

    plan_resp = client.post(f"{API}/projects/{pid}/reproduction-plans", json={"run_id": run_body["id"]})
    if plan_resp.status_code >= 400:
        log(f"复现计划失败 {plan_resp.status_code}: {plan_resp.text[:400]}")
        return 1
    plan = plan_resp.json()
    save("plan-v3.json", plan)
    cpu = plan["plan"]["cpu"]
    log(
        f"计划 route={plan['route']} state={plan['state']} cpu.required={cpu['baseline_required']} "
        f"selected={cpu['baseline_selected']} exact={cpu['baseline_exact']} "
        f"image.registered_on_node={plan['plan']['image']['registered_on_node'] if plan['plan']['image'] else None} "
        f"max_domains={plan['plan']['capacity']['max_domains']} blocking={plan['plan']['blocking_reasons']}"
    )
    v3_ok = cpu["baseline_exact"] is True and not plan["plan"]["blocking_reasons"] and plan["state"] == "DRAFT"

    # 5) 能力门禁负向：构造 v4（AVX-512）目标，节点不支持时必须阻断精确结论
    report = json.loads(fixture.read_text(encoding="utf-8"))
    for fact in report["facts"]:
        if fact["fact_key"] == "cpu.flags":
            for flag in ["avx512f", "avx512bw", "avx512cd", "avx512dq", "avx512vl"]:
                if flag not in fact["value"]:
                    fact["value"].append(flag)
        if fact["fact_key"] == "cpu.baseline_candidate":
            fact["value"] = "x86-64-v4"
    report["report_id"] = f"p3-avx512-variant-{stamp}"
    variant = json.dumps(report, ensure_ascii=False).encode("utf-8")
    snap_v4 = import_report(client, pid, "customer-a-avx512-variant.json", variant, f"p3-customer-v4-{stamp}")
    run_v4 = client.post(
        f"{API}/projects/{pid}/compatibility-runs",
        json={
            "snapshot_id": snap_v4["id"],
            "contract_version_id": contract["id"],
            "product_version_id": version["id"],
            "artifact_id": artifact["id"],
        },
    ).json()
    save("compatibility-run-v4.json", run_v4)
    plan_v4 = client.post(f"{API}/projects/{pid}/reproduction-plans", json={"run_id": run_v4["id"]})
    if plan_v4.status_code >= 400:
        log(f"v4 计划失败 {plan_v4.status_code}: {plan_v4.text[:300]}")
        return 1
    plan_v4_body = plan_v4.json()
    save("plan-v4.json", plan_v4_body)
    cpu4 = plan_v4_body["plan"]["cpu"]
    log(
        f"v4 目标 plan state={plan_v4_body['state']} required={cpu4['baseline_required']} "
        f"selected={cpu4['baseline_selected']} exact={cpu4['baseline_exact']} "
        f"blocking={plan_v4_body['plan']['blocking_reasons']}"
    )
    v4_gated = (
        cpu4["baseline_required"] == "x86-64-v4"
        and cpu4["baseline_exact"] is False
        and "CPU_BASELINE_NOT_REPRODUCIBLE:x86-64-v4" in plan_v4_body["plan"]["blocking_reasons"]
        and plan_v4_body["state"] == "DRAFT_MANUAL_REVIEW"
    )

    result = {
        "node_allowed_baselines": caps.get("allowed_cpu_baselines"),
        "node_allowed_images": caps.get("allowed_images"),
        "v3_plan_exact": v3_ok,
        "v4_downgrade_gated": v4_gated,
        "passed": bool(v3_ok and v4_gated),
    }
    save("result.json", result)
    log(f"结果 v3_plan_exact={v3_ok} v4_downgrade_gated={v4_gated} passed={result['passed']}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
