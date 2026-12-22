"""Verify the frontend actually served by a gateway against an offline inventory."""
import argparse
import hashlib
import json
import re
from pathlib import Path, PurePosixPath

import httpx


def verify(inventory, gateway):
    expected = inventory["frontend_files_sha256"]
    if "index.html" not in expected:
        raise ValueError("The release inventory has no frontend entry")
    actual = {}
    with httpx.Client(base_url=gateway, trust_env=False, timeout=30) as client:
        for name, digest in expected.items():
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts or not re.fullmatch(r"[a-zA-Z0-9_./-]+", name):
                raise ValueError(f"Unsafe frontend inventory path: {name}")
            response = client.get("/" if name == "index.html" else f"/{name}").raise_for_status()
            received = hashlib.sha256(response.content).hexdigest()
            if received != digest:
                raise ValueError(f"Gateway frontend content differs from the release: {name}")
            actual[name] = received
            if name == "index.html":
                match = re.search(rb'src="(/assets/index-[^"]+\.js)"', response.content)
                if not match:
                    raise ValueError("Gateway did not serve a compiled frontend entry")
                entry = match.group(1).decode("ascii")
    if entry.removeprefix("/") not in actual:
        raise ValueError("The running frontend entry is absent from the release inventory")
    return {
        "status": "PASS", "gateway": gateway, "frontend_entry": entry,
        "bundle_sha256": inventory["artifacts"]["platform-bundle.tar.gz"]["sha256"],
        "bound_file_count": len(actual), "files": actual,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--gateway", default="http://127.0.0.1:8088")
    args = parser.parse_args()
    result = verify(json.loads(args.inventory.read_text(encoding="utf8")), args.gateway)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    print(f"Verified {result['bound_file_count']} frontend files served by {args.gateway}")


if __name__ == "__main__":
    main()
