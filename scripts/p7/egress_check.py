"""Test one real, authorised HTTP dependency within the internal project network."""
import ipaddress
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/p8"))
sys.argv.append(str(ROOT / "artifacts/test-evidence/p0-06-isolation"))
from at14_clean_guest_deploy import API, Guest, log, save, wait_job  # noqa: E402
import httpx  # noqa: E402
import subprocess  # noqa: E402


def docker(*args):
    return subprocess.check_output(["docker", *args], timeout=80, text=True).strip()


def main():
    assert os.environ["VVP_COMPOSE_PROJECT"] == "vvplocal" and API == "http://127.0.0.1:8000/api/v1"
    network = "vvp-local-lab"
    assert docker("network", "inspect", network, "--format", "{{.Internal}}") == "true"
    client = httpx.Client(base_url=API+"/", trust_env=False, timeout=60)
    token = client.post("auth/login", json={"username":"admin","password":os.environ["VVP_ADMIN_PASSWORD"]}).raise_for_status().json()["access_token"]
    client.headers["Authorization"] = "Bearer "+token
    base = "projects/"+str(int(os.environ["VVP_PROJECT_ID"]))+"/"
    service = docker("run", "-d", "--rm", "--network", network, "--read-only", "--cap-drop=ALL",
                     "--tmpfs", "/opt/vvp-app:uid=10001,mode=0700", "-v", f"{ROOT}/testdata/smoke:/sample:ro",
                     "vvp/platform-backend:1.0.0", "python", "/sample/app.py", "18080")
    results = {}
    try:
        addr = ipaddress.ip_address(docker("inspect",service,"--format","{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}"))
        assert addr.is_private and not addr.is_loopback
        for mode in ["isolated", "allowlist"]:
            config = {"mode": mode}
            if mode == "allowlist":
                config["allowlist"] = [{"cidr": str(addr)+"/32", "ports":[18080]}]
            template = client.post(base+"sandbox-templates",json={"name":"egress-"+mode+"-"+service[:8],
                "network":config, "backend":"kvm", "os_image_id":int(os.environ["VVP_IMAGE_ID"]),
                "vcpu":1, "memory_mb":1024,"disk_gb":15}).raise_for_status().json()
            created = client.post(base+"sandboxes",json={"name":"egress-"+mode+"-"+service[:8],
                "template_id":template["id"],"ttl_hours":1}).raise_for_status().json()
            url = base+f"sandboxes/{created['sandbox']['id']}"
            guest = None
            try:
                job = wait_job(client, created["job_id"])
                if job["status"] != "SUCCEEDED":
                    raise RuntimeError(job["error"])
                box = client.get(url).raise_for_status().json()
                guest = Guest(box)
                cmd = ("python3 - <<'PY'\nimport urllib.request as u\n"
                       f"req=u.Request('http://{addr}:18080/requests',method='POST')\n"
                       "with u.urlopen(req, timeout=5) as r: print(r.status,r.read().decode())\nPY")
                rc, out = guest.try_run(cmd)
                results[mode] = {"exit":rc,"response":out,"network":box["network_config"],"sandbox":box["id"]}
                save(mode+".txt",out)
                save(mode+"-rules.txt",docker("exec","vvp-lab","iptables-save"))
                log(f"{mode}: {rc} {out[-90:]}")
            finally:
                if guest:
                    guest.close()
                job = wait_job(client, client.delete(url).raise_for_status().json()["job_id"])
                assert job["status"] == "SUCCEEDED" and client.get(url).json()["cleanup_status"] == "DONE"
        ok = (results["isolated"]["exit"] != 0 and "timed out" in results["isolated"]["response"]
              and results["allowlist"]["exit"] == 0 and '200 {"count": 1}' in results["allowlist"]["response"])
        save("result.json",{"passed":ok,"observations":results})
        return int(not ok)
    finally:
        docker("stop",service)


if __name__ == "__main__":
    sys.exit(main())
