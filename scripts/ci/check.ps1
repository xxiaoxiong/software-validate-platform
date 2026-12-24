# Unified local/CI check pipeline (P1-01)
# Usage:
#   powershell -ExecutionPolicy Bypass -File scripts/ci/check.ps1
#   powershell -ExecutionPolicy Bypass -File scripts/ci/check.ps1 -SkipFrontend
param(
    [switch]$SkipFrontend,
    [switch]$SkipGo
)

$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$python = Join-Path $root ".venv\Scripts\python.exe"

function Invoke-Step([string]$name, [scriptblock]$block) {
    Write-Host "==> $name" -ForegroundColor Cyan
    & $block
    if ($LASTEXITCODE -ne 0) { throw "$name failed (exit=$LASTEXITCODE)" }
}

if (-not (Test-Path $python)) { throw "missing virtualenv: $python" }

Push-Location $root
try {
    Invoke-Step "ruff" { & $python -m ruff check backend\app backend\tests scripts }

    Push-Location (Join-Path $root "backend")
    try {
        $env:PYTHONPATH = "."
        Invoke-Step "pytest" { & $python -m pytest -q }
    } finally { Pop-Location }

    if (-not $SkipGo) {
        $env:GOOS = "linux"
        $env:GOARCH = "amd64"
        Push-Location (Join-Path $root "agents\collector")
        try {
            Invoke-Step "collector go vet" { go vet ./... }
            Invoke-Step "collector go build" { go build ./... }
        } finally { Pop-Location }
        Push-Location (Join-Path $root "agents\host-agent")
        try {
            Invoke-Step "host-agent go vet" { go vet ./... }
            Invoke-Step "host-agent go build" { go build ./... }
        } finally { Pop-Location }
        Remove-Item Env:GOOS, Env:GOARCH -ErrorAction SilentlyContinue
    }

    if (-not $SkipFrontend) {
        Push-Location (Join-Path $root "frontend")
        try { Invoke-Step "frontend build" { npm run build } } finally { Pop-Location }
    }

    Write-Host "ALL CHECKS PASSED" -ForegroundColor Green
} finally {
    Pop-Location
}
