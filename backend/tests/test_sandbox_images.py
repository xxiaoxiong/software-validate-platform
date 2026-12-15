"""P4-03 镜像导入路径校验：只允许镜像目录下的文件名。"""
from __future__ import annotations


def _payload(path: str) -> dict:
    return {
        "name": "p4-03-image-check",
        "arch": "x86_64",
        "os_version": "ubuntu-22.04",
        "source": "test",
        "license": "test",
        "path": path,
        "format": "qcow2",
        "sha256": "",
        "boot_mode": "uefi",
        "machine": "q35",
        "firmware": "",
        "init_method": "cloud-init",
        "backend": "kvm",
    }


def test_image_path_rejects_traversal_and_absolute(client, auth, project_id):
    for bad in ("../evil.img", "/var/lib/libvirt/images/evil.img", "https://x/evil.img", "a/b.img", ".."):
        resp = client.post(f"/api/v1/projects/{project_id}/os-images", json=_payload(bad), headers=auth)
        assert resp.status_code == 400, (bad, resp.text)
        assert resp.json()["error_code"] == "INVALID_IMAGE_PATH"


def test_image_path_accepts_plain_filename(client, auth, project_id):
    resp = client.post(f"/api/v1/projects/{project_id}/os-images", json=_payload("ubuntu-22.04-check.qcow2"), headers=auth)
    assert resp.status_code == 201, resp.text
    assert resp.json()["path"] == "ubuntu-22.04-check.qcow2"
