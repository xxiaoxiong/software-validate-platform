"""Record license evidence from the exact images and package files in an offline release."""
import argparse
import hashlib
import json
import subprocess
import tarfile
from pathlib import Path

from release_inventory import ROOT, digest

DEBIAN_INVENTORY = """
import hashlib
import json
import subprocess
from pathlib import Path

inventory = []
for line in subprocess.check_output(['dpkg-query', '-W', '-f=${Package}\\t${Version}\\n'], text=True).splitlines():
    package, version = line.split('\\t')
    path = Path('/usr/share/doc') / package / 'copyright'
    checksum = None
    identifiers = []
    if path.is_file():
        notice = path.read_bytes()
        checksum = hashlib.sha256(notice).hexdigest()
        identifiers = sorted({line.removeprefix('License:').strip() for line in notice.decode(errors='replace').splitlines()
                              if line.startswith('License:')})
    inventory.append({'package': package, 'version': version, 'notice': str(path) if checksum else None,
                      'notice_sha256': checksum, 'debian_license_fields': identifiers})
print(json.dumps(inventory))
"""


def container(image, command, *args):
    return subprocess.check_output(["docker", "run", "--rm", "--network", "none", "--entrypoint", command,
                                    image, *args], cwd=ROOT, timeout=70, text=True, encoding="utf8")


def alpine_packages(image):
    catalog = container(image, "cat", "/lib/apk/db/installed")
    packages = []
    for block in catalog.split("\n\n"):
        fields = dict(line.split(":", 1) for line in block.splitlines() if len(line) > 1 and line[1] == ":")
        if "P" in fields:
            packages.append({"package": fields["P"], "version": fields["V"], "license": fields.get("L"),
                             "origin": fields.get("o")})
    return sorted(packages, key=lambda package: package["package"])


def release_binaries(bundle):
    with tarfile.open(bundle / "platform-bundle.tar.gz", "r:gz") as archive:
        docker_package = "artifacts/bin/docker-27.5.1.tgz"
        with archive.extractfile(docker_package) as stream:
            engine_sha = hashlib.file_digest(stream, "sha256").hexdigest()
        with archive.extractfile(docker_package) as stream, tarfile.open(fileobj=stream, mode="r|gz") as engine:
            contents = [{"path": member.name, "bytes": member.size} for member in engine if member.isfile()]
        compose_package = "artifacts/bin/docker-compose-linux-x86_64"
        with archive.extractfile(compose_package) as stream:
            compose_sha = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"engine": {"version": "27.5.1", "sha256": engine_sha, "files": contents},
            "compose": {"sha256": compose_sha}}


def main(bundle, inventory, output):
    installed = json.loads(inventory.read_text(encoding="utf8"))
    images = {image["image"]: image["id"] for image in installed["images"]}
    debian, postgres, nginx = (images[tag] for tag in ("vvp/platform-backend:1.0.0", "postgres:16-alpine", "nginx:1.27-alpine"))
    system = {tag: {"image": images[tag], "packages": packages} for tag, packages in (
        ("vvp/platform-backend:1.0.0", json.loads(container(debian, "python", "-c", DEBIAN_INVENTORY))),
        ("postgres:16-alpine", alpine_packages(postgres)), ("nginx:1.27-alpine", alpine_packages(nginx)),
    )}
    assert all(report["packages"] for report in system.values())
    evidence = {"release_inventory_sha256": digest(inventory), "system_packages": system,
                "static_docker_components": release_binaries(bundle),
                "metadata_gaps": {
                    "python": [item["name"] for item in installed["backend_packages"] if not any(
                        item[key] for key in ("license_expression", "license", "license_classifiers"))],
                    "javascript": [item["name"] for item in installed["frontend_runtime_packages"] if not item["license"]],
                    "debian_notice": [item["package"] for item in system["vvp/platform-backend:1.0.0"]["packages"]
                                      if not item["notice_sha256"]],
                    "alpine_license": {tag: [item["package"] for item in system[tag]["packages"] if not item["license"]]
                                       for tag in ("postgres:16-alpine", "nginx:1.27-alpine")},
                }}
    output.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print("Recorded actual runtime metadata and binary membership for", sum(len(item["packages"]) for item in system.values()), "OS packages")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("output", type=Path)
    arguments = parser.parse_args()
    main(arguments.bundle, arguments.inventory, arguments.output)
