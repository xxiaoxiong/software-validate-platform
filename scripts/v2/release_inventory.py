"""Inventory the actual offline bundle, image digests, runtime packages and Go binaries."""
import argparse
import hashlib
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IMAGES = ("vvp/platform-backend:1.0.0", "postgres:16-alpine", "nginx:1.27-alpine")
BACKEND_INVENTORY = """
import importlib.metadata as metadata
import json
packages = []
for package in metadata.distributions():
    fields = package.metadata
    packages.append({
        'name': fields['Name'], 'version': package.version,
        'license_expression': fields.get('License-Expression'), 'license': fields.get('License'),
        'license_classifiers': [item for item in fields.get_all('Classifier', []) if item.startswith('License ::')],
    })
print(json.dumps(sorted(packages, key=lambda row: row['name'].lower())))
"""


def run(*args):
    return subprocess.check_output(args, cwd=ROOT, text=True, encoding="utf8", timeout=240).strip()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main(bundle, output):
    with tarfile.open(bundle / "platform-images.tar", mode="r") as archive:
        with archive.extractfile("manifest.json") as source:
            manifest = json.load(source)
    archived = {tag: "sha256:" + Path(entry["Config"]).stem for entry in manifest for tag in entry["RepoTags"]}
    images = []
    for name in IMAGES:
        fields = run("docker", "image", "inspect", "--format", "{{.Id}}|{{.Os}}/{{.Architecture}}|{{json .RepoDigests}}", archived[name])
        image_id, platform, repo_digests = fields.split("|", 2)
        assert image_id == archived[name] and platform == "linux/amd64"
        images.append({"image": name, "id": image_id, "platform": platform, "repo_digests": json.loads(repo_digests) or []})
    packages = json.loads(run("docker", "run", "--rm", "--network", "none", "--entrypoint", "python", images[0]["id"], "-c", BACKEND_INVENTORY))

    frontend = ROOT / "frontend"
    inputs = {}
    frontend_files = {}
    with tarfile.open(bundle / "platform-bundle.tar.gz", mode="r:gz") as archive:
        names = {"backend/requirements.txt", "backend/requirements-build.txt", "backend/requirements-container.lock", "frontend/package-lock.json"}
        for item in archive:
            if item.name in names:
                with archive.extractfile(item) as source:
                    inputs[item.name] = source.read()
            elif item.isfile() and item.name.startswith("frontend/dist/"):
                name = item.name.removeprefix("frontend/dist/")
                if name in frontend_files:
                    raise ValueError(f"Duplicate frontend file in bundle: {name}")
                with archive.extractfile(item) as source:
                    frontend_files[name] = hashlib.file_digest(source, "sha256").hexdigest()
    frontend_lock = inputs.get("frontend/package-lock.json") or (frontend / "package-lock.json").read_bytes()
    lock = json.loads(frontend_lock)
    runtime = []
    for path, locked in lock["packages"].items():
        if not path or locked.get("dev"):
            continue
        metadata_path = frontend / path / "package.json"
        if not metadata_path.is_file() and locked.get("optional"):
            continue
        metadata = json.loads(metadata_path.read_text(encoding="utf8"))
        assert metadata["version"] == locked["version"]
        runtime.append({"name": metadata["name"], "version": metadata["version"], "license": metadata.get("license"),
                        "integrity": locked.get("integrity")})

    assets = {}
    for line in (bundle / "SHA256SUMS").read_text(encoding="ascii").splitlines():
        expected, name = line.split("  ", 1)
        path = bundle / name
        assert path.parent == bundle and digest(path) == expected
        assets[name] = {"sha256": expected, "bytes": path.stat().st_size}
    commands = {}
    for name in ("vvp-host-agent-linux-amd64", "vvp-collector-linux-amd64", "vvp-collector-linux-arm64"):
        path = ROOT / "artifacts/bin" / name
        binary_name = str(path)
        if shutil.which("go"):
            version = run("go", "version", "-m", binary_name)
        else:
            binary_name = f"/binaries/{name}"
            version = run("docker", "run", "--rm", "--network", "none", "--mount",
                          f"type=bind,source={path.parent},target=/binaries,readonly", "golang:1.24-bookworm",
                          "go", "version", "-m", binary_name)
        commands[name] = {"sha256": digest(path), "build_info": version.replace(binary_name, name)}

    data = {"images": images, "backend_packages": packages, "frontend_runtime_packages": runtime,
            "go_binaries": commands, "artifacts": assets,
            "frontend_files_sha256": dict(sorted(frontend_files.items())),
            "lock_sha256": hashlib.sha256(frontend_lock).hexdigest(),
            "backend_requirements_sha256": hashlib.sha256(inputs["backend/requirements.txt"]).hexdigest(),
            "archived_dependency_input_sha256": {name: hashlib.sha256(data).hexdigest() for name, data in inputs.items()}}
    output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(f"Verified {len(assets)} bundle components, {len(images)} image IDs, {len(packages)} Python and {len(runtime)} JavaScript packages")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("output", type=Path)
    options = parser.parse_args()
    main(options.bundle, options.output)
