"""Apply a signed-source Noble DEB in a measured Ubuntu 24.04 KVM Guest."""
import json
import os
import re
import time

import httpx

from browser_workbench import BASE, EVIDENCE
from guest_profile import wait_job
from managed_deployment import post
from offline_guest_packages import ASSETS, register_deb


def main():
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=45, trust_env=False) as client:
        access = post(client, "auth/login", username="admin", password=os.environ["VVP_ADMIN_PASSWORD"])
        client.headers["Authorization"] = "Bearer " + access["access_token"]
        original = next(image for image in client.get("projects/1/os-images").raise_for_status().json()
                        if image["name"] == "ubuntu-24.04-amd64")
        node = next(row for row in client.get("execution-nodes").raise_for_status().json() if row["name"] == "lab-node-1")
        project = post(client, "projects", name="Ubuntu Noble 离线依赖实测", key=f"offline-noble-{int(time.time())}")
        scope = f"projects/{project['id']}/"
        fields = ("name", "arch", "os_version", "backend", "source", "license", "path", "format", "sha256", "machine")
        image = post(client, scope + "os-images", **{key: original[key] for key in fields})
        probe = post(client, f"{scope}os-images/{image['id']}/probe", node_id=node["id"])
        assert wait_job(client, probe["job_id"], timeout=180)["status"] == "SUCCEEDED"
        registered = register_deb(client, scope, "tree-noble-index.txt", "https://archive.ubuntu.com/ubuntu/",
                                  "LicenseRef-Ubuntu-Package-Copyright")
        profile = {"version": 1, "ubuntu_release": "24.04", "packages": [registered]}
        template = post(client, scope + "sandbox-templates", name="Ubuntu 24.04 固定 tree", os_image_id=image["id"],
                        memory_mb=1024, vcpu=1, init={"offline_packages": profile})
        creation = post(client, scope + "sandboxes", name="noble-offline-deb", template_id=template["id"], ttl_hours=1)
        guest = creation["sandbox"]["id"]
        url = f"{scope}sandboxes/{guest}"
        evidence = {"project": project["id"], "probe_job": probe["job_id"], "guest": guest, "profile": profile}
        try:
            assert wait_job(client, creation["job_id"], timeout=240)["status"] == "SUCCEEDED"
            box = client.get(url).raise_for_status().json()
            config = box["environment_config"]
            application = config["offline_package_application"]
            evidence["configuration"] = config
            version = re.search(r"^Version: (.+)$", (ASSETS / "tree-noble-index.txt").read_text(encoding="utf8"), re.MULTILINE)[1]
            assert config["status"] == "APPLIED" and box["network_config"]["mode"] == "isolated"
            assert application["identity"] == ["ubuntu", "24.04", "amd64"]
            assert application["before"][0]["measured"]["state"] != "installed"
            assert application["after"][0]["measured"] == {"state": "installed", "version": version}
            assert application["staging_cleaned"] and all(action["exit_code"] == 0 for action in application["actions"])
        finally:
            removal = client.delete(url).raise_for_status().json()["job_id"]
            assert wait_job(client, removal)["status"] == "SUCCEEDED"
            evidence["cleanup_job"] = removal
            evidence["cleanup"] = client.get(url).raise_for_status().json()["cleanup_status"]
            assert evidence["cleanup"] == "DONE"
            (EVIDENCE / "offline-noble-deb.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(f"Noble Guest {guest} installed and measured fixed tree {version}; node resources cleared")


if __name__ == "__main__":
    main()
