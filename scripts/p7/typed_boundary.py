"""Verify the local agent and preview input contracts without running commands in a Guest."""
import json
import os
import subprocess
from pathlib import Path

import httpx

if (os.environ.get("VVP_COMPOSE_PROJECT"), os.environ.get("VVP_NODE_CONTAINER")) != ("vvplocal", "vvp-lab"):
    raise SystemExit("Requires dedicated vvplocal lab")


def lab(*args, data=None):
    return subprocess.check_output(["docker", "exec", "-i", "vvp-lab", *args],
                                   input=data, text=True, timeout=15).strip()


before = lab("virsh", "list", "--all", "--uuid")
results = {}
for field in ("command", "shell", "xml"):
    body, code = lab("curl", "--unix-socket", "/run/vvp/agent.sock", "-sS", "-w", "\\n%{http_code}",
                     "-H", "Content-Type: application/json", "-H", "X-VVP-Caller: local",
                     "--data-binary", "@-", "http://localhost/v1/domains",
                     data=json.dumps({field: None})).rsplit("\n", 1)
    results[field] = {"status": int(code), "body": json.loads(body)}
with httpx.Client(base_url="http://127.0.0.1:8000/api/v1/", trust_env=False) as client:
    auth = client.post("auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    client.headers["Authorization"] = "Bearer " + auth.raise_for_status().json()["access_token"]
    project = int(os.environ["VVP_PROJECT_ID"])
    response = client.post(f"projects/{project}/sandboxes/35/preview-sessions",
                           json={"port": 8080, "url": "http://localhost/"})
    results["preview"] = {"status": response.status_code, "body": response.json()}
results["unchanged"] = before == lab("virsh", "list", "--all", "--uuid")
out = Path(__file__).resolve().parents[2] / "artifacts/test-evidence/p7-01-security/typed.json"
out.parent.mkdir(exist_ok=True, parents=True)
out.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf8")
print(out)
if not (results["unchanged"] and response.status_code == 422 and "extra_forbidden" in response.text
        and all(results[k]["status"] == 400 and f'unknown field "{k}"' in str(results[k]["body"])
                for k in ("command", "shell", "xml"))):
    raise SystemExit("Input contract verification failed")
