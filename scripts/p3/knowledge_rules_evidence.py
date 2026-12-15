"""P3-08 组合规则知识库实机证据。

用真实快照与真实制品重跑兼容性分析，核对：
  1) 知识库版本记录到 summary 与规则 evidence；
  2) Docker/内核、cgroup、存储驱动、后端文件系统规则被求值；
  3) 外部依赖未声明时为 NOT_APPLICABLE，而不是默认通过；
  4) 结论仍由 blocker 决定（真实 amd64 快照 PASS，arm64 + amd64 制品 BLOCKED）。

用法（backend 目录下）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p3\\knowledge_rules_evidence.py [证据目录]
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
PROJECT_ID = int(os.environ.get("VVP_PROJECT_ID", "1"))
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p3-08-knowledge")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
CORE = ROOT / "artifacts/test-evidence/p8-acceptance/compatibility.json"
KB_RULES = [
    "KB-DOCKER-KERNEL",
    "KB-DOCKER-CGROUP",
    "KB-DOCKER-STORAGE-DRIVER",
    "KB-DOCKER-BACKING-FS",
    "KB-SELINUX-VISIBILITY",
    "KB-DNS-RESOLVER",
    "KB-EXTERNAL-API",
]
CHECKS: dict[str, bool] = {}


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data: Any) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    (EVID / name).write_text(text, encoding="utf-8")


def check(name: str, ok: bool, note: str = "") -> bool:
    CHECKS[name] = bool(ok)
    log(f"{'PASS' if ok else 'FAIL'} {name} {note}")
    return bool(ok)


def upload_docker_archive(client: httpx.Client, version_id: int) -> dict:
    path = ROOT / "artifacts/bin/nginx-1.27-alpine.tar"
    if not path.is_file():
        raise RuntimeError(f"缺少真实 docker 制品: {path}")
    content = path.read_bytes()
    session = client.post(
        f"{API}/projects/{PROJECT_ID}/artifacts/upload-sessions",
        json={"filename": path.name, "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()},
    ).json()
    chunk = int(session["chunk_size"])
    for index, offset in enumerate(range(0, len(content), chunk)):
        resp = client.put(
            f"{API}/projects/{PROJECT_ID}/artifacts/upload-sessions/{session['id']}/chunks/{index}",
            content=content[offset : offset + chunk],
            headers={"Content-Type": "application/octet-stream"},
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"上传分片失败 {resp.status_code}: {resp.text[:300]}")
    done = client.post(
        f"{API}/projects/{PROJECT_ID}/artifacts/upload-sessions/{session['id']}/complete",
        json={"kind": "docker-archive", "product_version_id": version_id, "deployment_mode": "docker"},
    )
    if done.status_code != 201:
        raise RuntimeError(f"完成上传失败 {done.status_code}: {done.text[:400]}")
    return done.json()


def main() -> int:
    log(f"P3-08 开始，证据目录={EVID}")
    if not CORE.is_file():
        raise RuntimeError(f"缺少真实快照/制品引用: {CORE}")
    core = json.loads(CORE.read_text(encoding="utf-8"))
    client = httpx.Client(timeout=120)
    login = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    login.raise_for_status()
    client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})

    amd = core["amd_vs_amd"]
    arm = core["amd_vs_arm"]
    docker_artifact = upload_docker_archive(client, int(amd["product_version_id"]))
    save("docker-artifact.json", docker_artifact)
    log(f"docker 制品 id={docker_artifact['id']} sha={docker_artifact['sha256'][:12]}")

    def run_compat(snapshot_id: int) -> dict:
        resp = client.post(
            f"{API}/projects/{PROJECT_ID}/compatibility-runs",
            json={
                "snapshot_id": snapshot_id,
                "contract_version_id": amd["contract_version_id"],
                "product_version_id": amd["product_version_id"],
                "artifact_id": docker_artifact["id"],
            },
        )
        if resp.status_code != 201:
            raise RuntimeError(f"兼容性分析失败 {resp.status_code}: {resp.text[:400]}")
        return resp.json()

    runs = {"amd_vs_amd": run_compat(int(amd["snapshot_id"])), "amd_vs_arm": run_compat(int(arm["snapshot_id"]))}
    for label, data in runs.items():
        log(f"[{label}] conclusion={(data['summary'] or {}).get('conclusion')}")
    save("runs.json", runs)

    first = runs["amd_vs_amd"]
    summary = first["summary"]
    items = {item["rule_id"]: item for item in first["items"]}
    check("knowledge_version_recorded", summary.get("knowledge_version") == "1.0", str(summary.get("knowledge_version")))
    check("knowledge_rules_present", all(rule_id in items for rule_id in KB_RULES), str([r for r in KB_RULES if r not in items]))
    check(
        "knowledge_rule_evidence_versioned",
        items["KB-DOCKER-KERNEL"]["evidence"].get("kb_version") == "1.0"
        and items["KB-DOCKER-KERNEL"]["evidence"].get("rule_source") == "knowledge",
        json.dumps(items["KB-DOCKER-KERNEL"]["evidence"], ensure_ascii=False)[:200],
    )
    check(
        "docker_rules_evaluated",
        items["KB-DOCKER-KERNEL"]["result"] == "PASS" and items["KB-DOCKER-CGROUP"]["result"] == "PASS",
        f"kernel={items['KB-DOCKER-KERNEL']['result']} cgroup={items['KB-DOCKER-CGROUP']['result']}",
    )
    check(
        "external_api_not_applicable_when_undeclared",
        items["KB-EXTERNAL-API"]["result"] == "NOT_APPLICABLE",
        items["KB-EXTERNAL-API"]["result"],
    )
    check("blocker_still_decides", summary.get("conclusion") == "PASS", str(summary.get("conclusion")))
    blocked = runs["amd_vs_arm"]["summary"] or {}
    check(
        "blocked_conclusion_preserved",
        blocked.get("conclusion") == "BLOCKED",
        str(blocked.get("conclusion")),
    )
    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P3-08",
        "status": "PASS" if passed == total else "FAIL",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "kb_version": summary.get("knowledge_version"),
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "artifacts": sorted(p.name for p in EVID.iterdir() if p.is_file()),
    }
    save("result.json", result)
    log(f"P3-08 完成：{passed}/{total} 通过，状态 {result['status']}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
