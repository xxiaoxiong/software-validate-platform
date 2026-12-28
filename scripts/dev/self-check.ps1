# 开发者统一自检入口（Windows PowerShell，C03）：支持 -Action 或 -Scope（quick/full）。
# 安全约束：
# 1) 测试库名必须匹配 ^vvp_test(_[a-z0-9]+)?$，拒绝指向业务库；
# 2) 前端构建默认输出到 artifacts/selfcheck/dist-<pid>，不覆盖 frontend/dist（避免影响挂载中的 V3/运行栈）；
# 3) 本机无 go 时自动使用 golang:1.24-bookworm 容器跑 go vet/test。
param(
    [string]$Action = "",
    [string]$Scope = "",
    [string]$OutDir = "",
    [string]$DatabaseUrl = "",
    [string]$PythonExe = ""
)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path
Set-Location -LiteralPath $root

$effective = if ($Scope) { $Scope } elseif ($Action) { $Action } else { "quick" }
$effective = $effective.ToLowerInvariant()
if ($effective -notin @("quick", "full")) {
    Write-Host ("[self-check] 非法 scope/action '{0}'（可选 quick 或 full）" -f $effective) -ForegroundColor Red
    exit 2
}

if (-not $DatabaseUrl) { $DatabaseUrl = [string]$env:VVP_TEST_DATABASE_URL }
if (-not $DatabaseUrl) { $DatabaseUrl = "postgresql+psycopg://vvp:vvp@127.0.0.1:55432/vvp_test" }
$dbName = (($DatabaseUrl -split '\?')[0]).TrimEnd('/') -split '/' | Select-Object -Last 1
if ($dbName -notmatch '^vvp_test(_[a-z0-9]+)?$') {
    Write-Host ("[self-check] REFUSED: 数据库 '{0}' 不是一次性测试库（须匹配 ^vvp_test(_[a-z0-9]+)?$）" -f $dbName) -ForegroundColor Red
    exit 2
}
$env:VVP_TEST_DATABASE_URL = $DatabaseUrl
$env:VVP_DATABASE_URL = $DatabaseUrl

if (-not $OutDir) { $OutDir = Join-Path $root ("artifacts/selfcheck/dist-{0}-{1}" -f $PID, $effective) }
if (-not $PythonExe) {
    $pyGet = Get-Command python -ErrorAction SilentlyContinue
    if ($pyGet) { $PythonExe = $pyGet.Source } else { $PythonExe = "python" }
}
$pyArgsBase = @()
if ($PythonExe -like '*\py.exe' -or $PythonExe -eq 'py') { $pyArgsBase = @("-3") }

$results = New-Object System.Collections.Generic.List[string]
function Invoke-SelfStep {
    param([string]$Name, [scriptblock]$Body)
    Write-Host ("==> {0}" -f $Name) -ForegroundColor Cyan
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Body
        $code = $LASTEXITCODE
        if ($null -eq $code) { $code = 0 }
    } catch {
        Write-Host ("SELF-CHECK FAIL [{0}]: {1}" -f $Name, $_.Exception.Message) -ForegroundColor Red
        exit 1
    } finally {
        $ErrorActionPreference = $oldEap
    }
    if ($code -ne 0) {
        Write-Host ("SELF-CHECK FAIL [{0}] exit={1}" -f $Name, $code) -ForegroundColor Red
        exit $code
    }
    $script:results.Add("PASS $Name") | Out-Null
}
function Test-NpmScript {
    param([string]$ScriptName)
    $v = npm --prefix frontend pkg get "scripts.$ScriptName" 2>$null
    if ($null -eq $v) { return $false }
    return ("$v".Trim() -notin @("", "{}", '""', "null"))
}
function Invoke-GoSelf {
    $goCmd = Get-Command go -ErrorAction SilentlyContinue
    foreach ($module in @("agents/collector", "agents/host-agent")) {
        if ($goCmd) {
            Push-Location (Join-Path $root $module)
            try {
                & go vet ./...
                if ($LASTEXITCODE -ne 0) { throw "go vet failed ($module)" }
                if ($effective -eq "full") {
                    & go test ./...
                    if ($LASTEXITCODE -ne 0) { throw "go test failed ($module)" }
                }
            } finally { Pop-Location }
        } else {
            $modAbs = (($root -replace '\\', '/') + "/" + $module)
            $cmdStr = "go vet ./..."
            if ($effective -eq "full") { $cmdStr += " && go test ./..." }
            & docker run --rm --network none -e CGO_ENABLED=0 -e GOCACHE=/tmp/vvp-go-cache -v "${modAbs}:/src" -w /src golang:1.24-bookworm sh -c $cmdStr
            if ($LASTEXITCODE -ne 0) { throw "docker go check failed ($module)" }
        }
    }
}

Write-Host ("自检模式: {0} | 测试库: {1} | 前端输出目录: {2}" -f $effective, $dbName, $OutDir)
Invoke-SelfStep "ruff" {
    if ($effective -eq "quick") {
        & $PythonExe @pyArgsBase -m ruff check --config backend/pyproject.toml backend/app
    } else {
        & $PythonExe @pyArgsBase -m ruff check --config backend/pyproject.toml backend/app backend/tests scripts
    }
}
Invoke-SelfStep "pytest" {
    Push-Location (Join-Path $root "backend")
    try {
        $env:PYTHONPATH = "."
        if ($effective -eq "quick") {
            & $PythonExe @pyArgsBase -m pytest -q tests/test_auth_projects.py tests/test_runtime_guards.py
        } else {
            & $PythonExe @pyArgsBase -m pytest -q
        }
    } finally { Pop-Location }
}
Invoke-SelfStep "Go vet(/test)" { Invoke-GoSelf }
Invoke-SelfStep "前端 typecheck" { npm --prefix frontend run typecheck }

if (Test-NpmScript "lint") {
    Invoke-SelfStep "前端 lint" { npm --prefix frontend run lint }
} else {
    Write-Host "SKIPPED lint: package.json 无 scripts.lint（未执行不等于 PASS）" -ForegroundColor Yellow
    $results.Add("SKIPPED lint (script 不存在)") | Out-Null
}
if (Test-NpmScript "test:unit") {
    Invoke-SelfStep "前端 test:unit (vitest)" { npm --prefix frontend run test:unit }
} else {
    Write-Host "SKIPPED test:unit: package.json 无 scripts.test:unit" -ForegroundColor Yellow
    $results.Add("SKIPPED test:unit (script 不存在)") | Out-Null
}

Invoke-SelfStep "前端 build（隔离 outDir）" { npm --prefix frontend run build -- --outDir $OutDir --emptyOutDir }

Invoke-SelfStep "治理门禁" {
    if ($effective -eq "quick") {
        & $PythonExe @pyArgsBase scripts/ci/governance_scan.py --check --no-external-tools
    } else {
        & $PythonExe @pyArgsBase scripts/ci/governance_scan.py --check
    }
}
Invoke-SelfStep "诊断导出离线校验器可用性（--help）" { & $PythonExe @pyArgsBase scripts/ci/verify_diagnostic_export.py --help | Out-Null }
Invoke-SelfStep "证据采集器 self-test（capture_baseline self-test）" { & $PythonExe @pyArgsBase scripts/ci/capture_baseline.py self-test }

Write-Host ""
Write-Host ("自检完成（scope={0}），步骤结果汇总：" -f $effective) -ForegroundColor Green
$results | ForEach-Object { Write-Host ("  - {0}" -f $_) }
exit 0
