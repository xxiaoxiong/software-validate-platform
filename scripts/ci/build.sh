#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
out="$PWD/artifacts/bin"
mkdir -p "$out"
export CGO_ENABLED=0 GOOS=linux
for arch in amd64 arm64; do
  (cd agents/collector && GOARCH="$arch" go build -trimpath -o "$out/vvp-collector-linux-$arch" .)
done
python3 scripts/ci/collector_manifest.py
(cd agents/host-agent && GOARCH=amd64 go build -trimpath -o "$out/vvp-host-agent-linux-amd64" .)
npm --prefix frontend ci --no-audit --no-fund
npm --prefix frontend run build
test -s frontend/dist/index.html
