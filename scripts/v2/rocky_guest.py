"""Verify a checksum-bound Rocky image and SELinux on an isolated KVM node."""
import json

import httpx

from guest_profile import wait_job
from managed_deployment import API, EVIDENCE, NODE, ROOT, STAGE, post

SOURCE = ROOT / "artifacts/v2/images/rocky-9.9/verified.json"


def measured_snapshot(client, scope, snapshot_id):
    response = client.get(f"{scope}environment-snapshots/{snapshot_id}/raw").raise_for_status()
    return {entry["fact_key"]: entry.get("value") for entry in response.json()["facts"]}


def verify_selinux(client, scope, image_id, evidence):
    template = post(client, scope + "sandbox-templates", name="Rocky 9.9 SELinux Enforcing", os_image_id=image_id,
                    backend="kvm", network={"mode": "isolated"}, init={"security": {"selinux_mode": "enforcing"}})
    created = post(client, scope + "sandboxes", name="rocky-selinux-enforcing", template_id=template["id"], ttl_hours=1)
    guest = created["sandbox"]["id"]
    path = f"{scope}sandboxes/{guest}"
    evidence.update(guest=guest, template=template["id"], job=created["job_id"])
    try:
        outcome = wait_job(client, created["job_id"], timeout=720)
        evidence.update(status=outcome["status"], error=outcome["error"])
        assert outcome["status"] == "SUCCEEDED", evidence
        for phase in ("initial", "after_restart"):
            if phase == "after_restart":
                for action in ("stop", "start"):
                    requested = post(client, f"{path}/{action}")
                    assert wait_job(client, requested["job_id"])["status"] == "SUCCEEDED"
            current = client.get(path).raise_for_status().json()
            assert current["network_config"]["mode"] == "isolated"
            configuration = current["environment_config"]
            row = next(entry for entry in configuration["items"] if entry["key"] == "security.selinux_mode")
            evidence[phase] = row
            assert configuration["status"] == "APPLIED" and row["status"] == "MATCH" and row["measured"] == "enforcing"
    finally:
        cleanup = client.delete(path).raise_for_status().json()
        evidence["cleanup"] = wait_job(client, cleanup["job_id"])["status"]
        assert evidence["cleanup"] == "SUCCEEDED"


def main():
    source = json.loads(SOURCE.read_text(encoding="utf-8-sig"))
    credentials = json.loads(STAGE.read_text(encoding="utf-8-sig"))
    evidence = {"source": source}
    try:
        with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
            credential = post(client, "auth/login", username="admin", password=credentials["admin"])
            client.headers["Authorization"] = "Bearer " + credential["access_token"]
            nodes = client.get("execution-nodes").raise_for_status().json()
            node = next((row for row in nodes if row["name"] == NODE), None)
            if node is None:
                node = post(client, "execution-nodes", name=NODE, endpoint=f"tcp://{NODE}:22200",
                            relay_host=NODE, agent_token=credentials["agent"])
            node = post(client, f"execution-nodes/{node['id']}/sync")
            assert node["capabilities"]["kvm"] is True
            projects = client.get("projects").raise_for_status().json()
            project = next((row for row in projects if row["key"] == "rocky-lab"), None)
            if project is None:
                project = post(client, "projects", key="rocky-lab", name="Rocky 9.9 离线 KVM 验证")
            scope = f"projects/{project['id']}/"
            images = client.get(scope + "os-images").raise_for_status().json()
            image = next((row for row in images if row["path"] == source["image"] and row["sha256"] == source["sha256"]), None)
            if image is None:
                image = post(client, scope + "os-images", name="rocky-9.9-amd64", arch="x86_64", os_version="9.9",
                             path=source["image"], format="qcow2", sha256=source["sha256"], source=source["source"],
                             license="Rocky Linux Cloud Image", machine="q35")
            probe = post(client, f"{scope}os-images/{image['id']}/probe", node_id=node["id"])
            evidence.update(project=project["id"], node=node["id"], image=image["id"], probe=probe["job_id"])
            print(f"Rocky image probe {probe['job_id']}", flush=True)
            ended = wait_job(client, probe["job_id"], timeout=720)
            evidence.update(status=ended["status"], error=ended["error"], verification=ended["result"])
            assert ended["status"] == "SUCCEEDED", evidence
            snapshot = evidence["verification"]["guest_snapshot_id"]
            facts = measured_snapshot(client, scope, snapshot)
            evidence["facts"] = {key: facts[key] for key in ("os.id", "os.version_id", "os.kernel_release",
                                "cpu.flags", "security.selinux", "security.selinux_mode")}
            assert facts["os.id"] == "rocky" and facts["os.version_id"] == "9.9"
            assert facts["security.selinux_mode"] == "enforcing"
            assert {"lahf_lm", "abm"}.issubset(facts["cpu.flags"])
            assert all(evidence["verification"]["checks"].values())
            print(f"Rocky probe {probe['job_id']} collected snapshot {snapshot}", flush=True)
            evidence["selinux"] = {}
            verify_selinux(client, scope, image["id"], evidence["selinux"])
    finally:
        (EVIDENCE / "rocky-9.9-guest.json").write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
