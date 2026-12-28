# V4.1 Windows PowerShell 对等 CI 检查流水线（与 scripts/ci/check.sh 对等，C03）。
# 前置：已安装 Python 依赖（requirements-dev.txt）与 Node/npm；数据库名必须为一次性测试库 vvp_test[_slice]。
param(
    [string]$OutDir = "frontend/dist",
    [switch]$SkipNpmCi,
    [string]$DatabaseUrl = "",
    [string]$PythonExe = "",
    [string]$CoverageJson = ""
)
$ErrorActionPreference = "Stop"

$root = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path
Set-Location -LiteralPath $root

if (-not $DatabaseUrl) { $DatabaseUrl = [string]$env:VVP_TEST_DATABASE_URL }
if (-not $DatabaseUrl) {
    Write-Host "[check.ps1] FAIL: 请设置 VVP_TEST_DATABASE_URL（或 -DatabaseUrl）指向一次性 vvp_test 数据库" -ForegroundColor Red
    exit 2
}
$dbName = (($DatabaseUrl -split '\?')[0]).TrimEnd('/') -split '/' | Select-Object -Last 1
if ($dbName -notmatch '^vvp_test(_[a-z0-9]+)?$') {
    Write-Host ("[check.ps1] REFUSED: 数据库名 '{0}' 不匹配 ^vvp_test(_[a-z0-9]+)?$，拒绝执行破坏性测试" -f $dbName) -ForegroundColor Red
    exit 2
}
$env:VVP_TEST_DATABASE_URL = $DatabaseUrl
$env:VVP_DATABASE_URL = $DatabaseUrl

if (-not $PythonExe) {
    $pyGet = Get-Command python -ErrorAction SilentlyContinue
    if ($pyGet) { $PythonExe = $pyGet.Source }
    else {
        $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
        if ($pyLauncher) { $PythonExe = $pyLauncher.Source }
    }
}
if (-not $PythonExe) {
    Write-Host "[check.ps1] FAIL: 未找到 python 或 py" -ForegroundColor Red
    exit 2
}
$pyArgsBase = @()
if ($PythonExe -like '*\py.exe' -or $PythonExe -eq 'py') { $pyArgsBase = @("-3") }

function Invoke-Step {
    param([string]$Name, [scriptblock]$Body)
    Write-Host ""
    Write-Host ("==> {0}" -f $Name) -ForegroundColor Cyan
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Body
        $code = $LASTEXITCODE
        if ($null -eq $code) { $code = 0 }
    } catch {
        Write-Host ("[check.ps1] EXCEPTION in step '{0}': {1}" -f $Name, $_.Exception.Message) -ForegroundColor Red
        exit 1
    } finally {
        $ErrorActionPreference = $oldEap
    }
    if ($code -ne 0) {
        Write-Host ("[check.ps1] FAIL step '{0}' (exit code {1})" -f $Name, $code) -ForegroundColor Red
        exit $code
    }
}

function Invoke-GoChecks {
    $goCmd = Get-Command go -ErrorAction SilentlyContinue
    foreach ($module in @("agents/collector", "agents/host-agent")) {
        Write-Host ("-- go vet/test: {0}" -f $module)
        if ($goCmd) {
            Push-Location (Join-Path $root $module)
            try {
                & go vet ./...
                if ($LASTEXITCODE -ne 0) { throw "go vet failed in $module" }
                & go test ./...
                if ($LASTEXITCODE -ne 0) { throw "go test failed in $module" }
            } finally { Pop-Location }
        } else {
            Write-Host "-- 本机 PATH 无 go，使用 Docker golang:1.24-bookworm 隔离执行"
            $modAbs = (($root -replace '\\', '/') + "/" + $module)
            & docker run --rm --network none -e CGO_ENABLED=0 -e GOCACHE=/tmp/vvp-go-cache -v "${modAbs}:/src" -w /src golang:1.24-bookworm sh -c "go vet ./... && go test ./..."
            if ($LASTEXITCODE -ne 0) { throw "docker go vet/test failed in $module" }
        }
    }
}

Invoke-Step "ruff 静态检查" {
    & $PythonExe @pyArgsBase -m ruff check --config backend/pyproject.toml backend/app backend/tests scripts
}
Invoke-Step "pytest（独立测试库 $dbName）" {
    Push-Location (Join-Path $root "backend")
    try {
        $env:PYTHONPATH = "."
        & $PythonExe @pyArgsBase -m pytest -q
    } finally { Pop-Location }
}
Invoke-Step "Go vet/test" { Invoke-GoChecks }

if (-not $SkipNpmCi) {
    Invoke-Step "npm ci（锁定安装）" { npm --prefix frontend ci --no-audit --no-fund }
}
Invoke-Step "前端 typecheck" { npm --prefix frontend run typecheck }
Invoke-Step "前端 ESLint（若 script 存在）" {
    $lintVal = npm --prefix frontend pkg get scripts.lint 2>$null
    if ($lintVal -and ("$lintVal".Trim()) -notin @("", "{}", '""', "null")) {
        npm --prefix frontend run lint
        if ($LASTEXITCODE -ne 0) { throw "npm run lint failed" }
    } else {
        Write-Host "SKIPPED: package.json 无 lint script"
        $global:LASTEXITCODE = 0
    }
}
Invoke-Step "前端 Vitest（若 test:unit script 存在）" {
    $testVal = npm --prefix frontend pkg get "scripts.test:unit" 2>$null
    if ($testVal -and ("$testVal".Trim()) -notin @("", "{}", '""', "null")) {
        npm --prefix frontend run test:unit
        if ($LASTEXITCODE -ne 0) { throw "npm run test:unit failed" }
    } else {
        Write-Host "SKIPPED: package.json 无 test:unit script"
        $global:LASTEXITCODE = 0
    }
}
Invoke-Step "前端 build（输出 $OutDir）" { npm --prefix frontend run build -- --outDir $OutDir --emptyOutDir }

Invoke-Step "代码资产治理门禁" { & $PythonExe @pyArgsBase scripts/ci/governance_scan.py --check }
Invoke-Step "证据防篡改 self-test（D27）" { & $PythonExe @pyArgsBase scripts/ci/capture_baseline.py self-test }

$hasGenScript = Test-Path -LiteralPath (Join-Path $root "scripts/dev/generate_openapi_types.py")
$hasGenTypes = Test-Path -LiteralPath (Join-Path $root "frontend/src/api/openapi-types.ts")
if ($hasGenScript -and $hasGenTypes) {
    Invoke-Step "OpenAPI TypeScript 类型漂移检查" { & $PythonExe @pyArgsBase scripts/dev/generate_openapi_types.py --check }
} else {
    Write-Host "==> OpenAPI TS 检查 SKIPPED（尚未生成 frontend/src/api/openapi-types.ts）"
}

if ($CoverageJson -and (Test-Path -LiteralPath $CoverageJson)) {
    Invoke-Step "覆盖率基线防退化检查" { & $PythonExe @pyArgsBase scripts/ci/check_coverage_baseline.py $CoverageJson }
}

Write-Host ""
Write-Host "[check.ps1] 全部 CI 检查通过" -ForegroundColor Green
exit 0
