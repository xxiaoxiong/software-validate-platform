"""Check section 13.1 against the live local OpenAPI document and real project lists."""
import datetime as dt
import json
import os
import re
from pathlib import Path

import httpx

EXPECTED = {
    "get": """environment-profiles/{id}/snapshots compatibility-runs/{id} reproduction-plans/{id}
              sandboxes/{id} sandboxes/{id}/files deployment-runs/{id} jobs/{id} jobs/{id}/events
              reports/{id} reports/{id}/download execution-nodes resources audit-logs""",
    "post": """environment-reports/import environment-diffs products products/{id}/versions
               artifacts/upload-sessions product-versions/{id}/contracts contracts/{id}/publish
               product-versions/{id}/recipes compatibility-runs reproduction-plans/{id}/confirm
               os-images sandbox-templates sandboxes sandboxes/{id}/start sandboxes/{id}/stop
               sandboxes/{id}/reset sandboxes/{id}/snapshots sandboxes/{id}/files/upload
               sandboxes/{id}/terminal-sessions sandboxes/{id}/preview-sessions deployment-runs
               deployment-runs/{id}/checks deployment-runs/{id}/acceptance deployment-runs/{id}/reports
               jobs/{id}/cancel""",
    "delete": "sandboxes/{id}",
}


def main():
    project = int(os.environ["VVP_PROJECT_ID"])
    with httpx.Client(base_url="http://127.0.0.1:8000/api/", trust_env=False, timeout=30) as client:
        paths = client.get("openapi.json").raise_for_status().json()["paths"]
        prefix = "/api/v1/projects/{project_id}/"
        actual = {(method, re.sub(r"\{[^}]+\}", "{id}", path.removeprefix(prefix).removeprefix("/api/v1/")))
                  for path, ops in paths.items() for method in ops}
        required = {(method, name) for method, names in EXPECTED.items() for name in names.split()}
        login = client.post("v1/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
        client.headers["Authorization"] = "Bearer " + login.raise_for_status().json()["access_token"]
        lists = {}
        for path, ops in paths.items():
            name = path.removeprefix(prefix)
            if not path.startswith(prefix) or "/" in name or "get" not in ops:
                continue
            params = {p["name"] for p in ops["get"].get("parameters", []) if p["in"] == "query"}
            paged = {"page", "page_size"} <= params
            url = f"v1/projects/{project}/{name}"
            row = lists[name] = {"paged": paged, "methods": sorted(ops), "http": []}
            for page in ([1, 2] if paged else [1]):
                response = client.get(url, params={"page": page, "page_size": 1} if paged else {})
                row["http"].append(response.status_code)
                if paged:
                    data = response.raise_for_status().json()
                    count = len(data["items"])
                    row.setdefault("page_checks", []).append(
                        data["page"] == page and data["page_size"] == 1 and count == int(data["total"] >= page))
            if paged:
                row["zero_size"] = client.get(url, params={"page_size": 0}).status_code
        ok = bool(lists) and required <= actual and all(
            all(x == 200 for x in r["http"]) and all(r.get("page_checks", []))
            and (not r["paged"] or r["zero_size"] == 422) for r in lists.values())
        report = {"time": dt.datetime.now().astimezone().isoformat(), "project": project, "paths": len(paths),
                  "expected_operations": len(required), "missing": sorted(required - actual),
                  "file_post_mapping": "files/upload", "collections": lists, "observations_ok": ok}
        dest = Path(__file__).resolve().parents[2] / "artifacts/api-review"
        dest.mkdir(exist_ok=True, parents=True)
        (dest / "inventory.json").write_text(json.dumps(report, indent=2), encoding="utf8")
        print(len(paths), len(required), len(lists), sum(r["paged"] for r in lists.values()), report["missing"], ok)
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
