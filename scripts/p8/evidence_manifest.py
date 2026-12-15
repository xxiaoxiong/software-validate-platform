"""Seal an evidence directory explicitly, or verify a previous SHA-256 manifest."""
import argparse
import hashlib
from pathlib import Path


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true", help="create a new manifest, refusing to replace an old one")
    parser.add_argument("directory", type=Path, nargs="?",
                        default=Path(__file__).resolve().parents[2] / "artifacts/test-evidence")
    args = parser.parse_args()
    root = args.directory.resolve(strict=True)
    manifest = root / "SHA256SUMS"
    entries = []
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        name = path.relative_to(root).as_posix()
        if (path.is_symlink() or not path.resolve().is_relative_to(root)
                or any(c in name for c in "\r\n\\")):
            raise SystemExit(f"Invalid evidence path: {name!r}")
        if path.is_file() and path != manifest:
            entries.append(f"{digest(path)}  {name}\n")
    if not entries:
        raise SystemExit("No evidence files")
    expected = "".join(entries).encode("utf8")
    if args.write:
        with manifest.open("xb") as stream:
            stream.write(expected)
    if manifest.read_bytes() != expected:
        raise SystemExit("Evidence missing, added, modified or manifest inconsistent")
    print(f"{len(entries)} files verified, manifest SHA-256 {digest(manifest)}")


if __name__ == "__main__":
    main()
