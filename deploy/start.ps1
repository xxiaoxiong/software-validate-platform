# 本地一键启动（供根目录 start.bat 调用，也可直接 powershell -File deploy/start.ps1 使用）
#
# 行为：
#   1. 检查 Docker CLI / 引擎与 docker compose；
#   2. 按优先级选择环境文件：显式参数 -> 上次成功启动记录 -> 正在运行的栈 -> backend/.env -> 由 .env.example 生成随机密钥；
#   3. 按需补全缺失的 VVP_JWT_SECRET / POSTGRES_PASSWORD，并自动识别实验节点 override；
#   4. 按 A02 构建指纹（commit + 前端源码哈希 + lock 哈希）校验前端 dist 与 node_modules：
#      不一致或 lock 变更时自动 npm ci 与临时目录安全构建（失败回滚保留旧 dist）；
#   5. 执行 docker compose up -d --build --wait，注入 VVP_COMMIT_SHA/VVP_BUILD_ID 并核对 /version，等待工作台就绪；
#   6. 启动日志写入 log/launcher/start-<时间戳>.log。
#
# 常用参数（不区分大小写，单双短横线均可）：
#   -EnvFile <path>       指定环境文件（也可用环境变量 VVP_ENV_FILE）
#   -Override <path>      追加 compose override 文件（也可用环境变量 VVP_COMPOSE_OVERRIDE）
#   -Lab                  强制使用 docker/lab-node/compose.override.yml
#   -NoBuild              不重新构建镜像（等价 --no-build，仅使用已有镜像）
#   -RebuildFrontend      强制重新构建 frontend/dist
#   -OfflineFrontend      离线前端依赖模式：npm ci 仅使用本地缓存（--offline --prefer-offline），无缓存可解释阻断
#   -AllowStaleFrontend   显式调试逃生门：指纹不匹配且已有 dist 时允许跳过重建（默认绝不静默运行旧 dist）
#   -ConfigOnly           仅校验环境文件与 compose 配置，不启动服务
#   -NoBrowser            启动后不自动打开浏览器
#   -TimeoutSeconds <n>   compose 健康等待超时秒数，默认 300
#   -NoPause              由 start.bat 透传，脚本内忽略
#   -Help                 显示本说明

$ErrorActionPreference = "Stop"

$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$logDir = Join-Path $root "log\launcher"
if (-not (Test-Path -LiteralPath $logDir -PathType Container)) {
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
}
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$logFile = Join-Path $logDir ("start-{0}.log" -f $stamp)
$statePath = Join-Path $logDir ".start-state.json"
$composeFile = Join-Path $root "docker\docker-compose.yml"
$labOverrideFile = Join-Path $root "docker\lab-node\compose.override.yml"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Write-Log {
    param([string]$Message, [string]$Level = "INFO")
    $line = "[{0}] [{1}] {2}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Level, $Message
    Write-Host $line
    Add-Content -LiteralPath $logFile -Value $line -Encoding UTF8
}

function Show-Usage {
    Write-Host @"
用法: start.bat [选项]

选项:
  -EnvFile <path>       指定环境文件（默认自动选择，可用环境变量 VVP_ENV_FILE）
  -Override <path>      追加 compose override 文件
  -Lab                  使用 docker/lab-node/compose.override.yml
  -NoBuild              不重建镜像，直接启动已有镜像
  -RebuildFrontend      强制重新构建前端静态资源
  -OfflineFrontend      离线模式：npm ci 只用本地缓存（无缓存则明确阻断，不去外网下载冒充离线）
  -AllowStaleFrontend   显式调试逃生门：指纹不匹配仍使用现有 dist（输出醒目 WARN，默认禁用）
  -ConfigOnly           仅校验环境文件与 compose 配置，不启动服务
  -NoBrowser            不自动打开浏览器
  -TimeoutSeconds <n>   compose 等待健康超时秒数（默认 300）
  -NoPause              结束时不暂停（供脚本调用）
  -Help                 显示本帮助
"@
}

function Read-EnvMap {
    param([string]$Path)
    $map = @{}
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $map }
    foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
        $trim = $line.Trim()
        if (-not $trim -or $trim.StartsWith("#")) { continue }
        if ($trim.StartsWith("export ")) { $trim = $trim.Substring(7).Trim() }
        $idx = $trim.IndexOf("=")
        if ($idx -lt 1) { continue }
        $key = $trim.Substring(0, $idx).Trim()
        $value = $trim.Substring($idx + 1).Trim()
        if ($value.Length -ge 2 -and (
                ($value.StartsWith('"') -and $value.EndsWith('"')) -or
                ($value.StartsWith("'") -and $value.EndsWith("'")))) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        $map[$key] = $value
    }
    return $map
}

function Get-EnvValue {
    param([hashtable]$Map, [string]$Key, [string]$Default)
    $processValue = [Environment]::GetEnvironmentVariable($Key)
    if (-not [string]::IsNullOrEmpty($processValue)) { return $processValue }
    if ($Map.ContainsKey($Key) -and -not [string]::IsNullOrEmpty([string]$Map[$Key])) {
        return [string]$Map[$Key]
    }
    return $Default
}

function New-RandomToken {
    param([int]$Bytes)
    $buffer = New-Object byte[] $Bytes
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($buffer) } finally { $rng.Dispose() }
    return [Convert]::ToBase64String($buffer).TrimEnd("=").Replace("+", "-").Replace("/", "_")
}

function Set-EnvLines {
    param([string[]]$Lines, [string]$Key, [string]$Value)
    $list = New-Object System.Collections.Generic.List[string]
    foreach ($line in $Lines) { $list.Add($line) }
    $pattern = "^\s*" + [regex]::Escape($Key) + "\s*="
    $found = $false
    for ($i = 0; $i -lt $list.Count; $i++) {
        if ($list[$i] -match $pattern) {
            $list[$i] = "{0}={1}" -f $Key, $Value
            $found = $true
        }
    }
    if (-not $found) { $list.Add(("{0}={1}" -f $Key, $Value)) }
    return $list.ToArray()
}

function Write-EnvLines {
    param([string]$Path, [string[]]$Lines)
    [System.IO.File]::WriteAllLines($Path, [string[]]$Lines, $utf8NoBom)
}

function Ensure-EnvSecrets {
    param([string]$Path)
    $map = Read-EnvMap $Path
    $lines = @(Get-Content -LiteralPath $Path -Encoding UTF8)
    $changed = $false

    $jwt = [string]$map["VVP_JWT_SECRET"]
    if ([string]::IsNullOrWhiteSpace($jwt) -or $jwt.Length -lt 32 -or $jwt -match "CHANGE_ME") {
        $lines = @(Set-EnvLines $lines "VVP_JWT_SECRET" (New-RandomToken 48))
        $changed = $true
        Write-Log ("环境文件缺少有效 VVP_JWT_SECRET，已生成随机密钥写入 {0}（不输出明文）" -f $Path)
    }

    $pgPassword = [string]$map["POSTGRES_PASSWORD"]
    if ([string]::IsNullOrWhiteSpace($pgPassword) -or $pgPassword -match "CHANGE_ME") {
        $lines = @(Set-EnvLines $lines "POSTGRES_PASSWORD" (New-RandomToken 24))
        $changed = $true
        Write-Log ("环境文件缺少有效 POSTGRES_PASSWORD，已生成随机密码写入 {0}（不输出明文）" -f $Path)
    }

    if ($changed) { Write-EnvLines $Path $lines }
}

function Get-EnvCandidates {
    $list = New-Object System.Collections.Generic.List[string]
    $backendEnv = Join-Path $root "backend\.env"
    if (Test-Path -LiteralPath $backendEnv -PathType Leaf) { $list.Add($backendEnv) }
    foreach ($pattern in @("artifacts\*.env", "artifacts\*\*.env", "deploy\*.env", "docker\*.env")) {
        Get-ChildItem -Path (Join-Path $root $pattern) -File -ErrorAction SilentlyContinue |
            ForEach-Object { $list.Add($_.FullName) }
    }
    return @($list | Select-Object -Unique)
}

function Get-RunningComposeProjects {
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = & docker compose ls --format json 2>$null
        if ($LASTEXITCODE -ne 0) { return @() }
        $raw = (@($out | ForEach-Object { "$_" }) -join "`n").Trim()
        if (-not $raw) { return @() }
        $parsed = $raw | ConvertFrom-Json
        return @(@($parsed) | ForEach-Object { [string]$_.Name } | Where-Object { $_ })
    } catch {
        return @()
    } finally {
        $ErrorActionPreference = $oldEap
    }
}

function Resolve-UserPath {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { return $null }
    if (-not [IO.Path]::IsPathRooted($Path)) { $Path = Join-Path $root $Path }
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw ("文件不存在: {0}" -f $Path)
    }
    return (Resolve-Path -LiteralPath $Path).Path
}

function Select-EnvFile {
    param([hashtable]$Options, [string[]]$RunningProjects)
    if ($Options.EnvFile) {
        $selected = Resolve-UserPath $Options.EnvFile
        Write-Log ("使用显式指定的环境文件: {0}" -f $selected)
        return $selected
    }

    if (Test-Path -LiteralPath $statePath -PathType Leaf) {
        try {
            $state = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
            $candidate = [string]$state.envFile
            if ($candidate -and -not [IO.Path]::IsPathRooted($candidate)) { $candidate = Join-Path $root $candidate }
            if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
                Write-Log ("沿用上次启动的环境文件: {0}" -f $candidate)
                return (Resolve-Path -LiteralPath $candidate).Path
            }
        } catch {
            Write-Log ("忽略无效的启动状态文件 {0}: {1}" -f $statePath, $_.Exception.Message) "WARN"
        }
    }

    if ($RunningProjects.Count -gt 0) {
        $matches = @()
        foreach ($file in Get-EnvCandidates) {
            $map = Read-EnvMap $file
            $project = [string]$map["VVP_COMPOSE_PROJECT"]
            if ([string]::IsNullOrWhiteSpace($project)) { $project = "vvp" }
            if ($RunningProjects -contains $project) {
                $matches += [pscustomobject]@{
                    Path = $file
                    Project = $project
                    Modified = (Get-Item -LiteralPath $file).LastWriteTimeUtc
                }
            }
        }
        if ($matches.Count -gt 0) {
            $best = $matches | Sort-Object Modified -Descending | Select-Object -First 1
            Write-Log ("检测到运行中的服务栈 {0}，复用环境文件: {1}" -f $best.Project, $best.Path)
            return $best.Path
        }
    }

    $backendEnv = Join-Path $root "backend\.env"
    if (Test-Path -LiteralPath $backendEnv -PathType Leaf) {
        Write-Log ("使用默认环境文件: {0}" -f $backendEnv)
        return $backendEnv
    }

    $template = Join-Path $root "backend\.env.example"
    if (-not (Test-Path -LiteralPath $template -PathType Leaf)) {
        throw ("既未找到 backend\.env，也未找到模板 {0}" -f $template)
    }
    Copy-Item -LiteralPath $template -Destination $backendEnv
    Write-Log ("未找到环境文件，已从 backend\.env.example 生成: {0}" -f $backendEnv)
    return $backendEnv
}

function Resolve-OverrideFile {
    param([hashtable]$Map, [hashtable]$Options)
    if ($Options.Override) {
        $selected = Resolve-UserPath $Options.Override
        Write-Log ("使用显式指定的 override: {0}" -f $selected)
        return $selected
    }
    if ($Options.Lab) {
        if (-not (Test-Path -LiteralPath $labOverrideFile -PathType Leaf)) {
            throw ("要求使用实验节点网络，但缺少 {0}" -f $labOverrideFile)
        }
        Write-Log ("启用实验节点网络 override: {0}" -f $labOverrideFile)
        return $labOverrideFile
    }
    $sshHost = [string]$Map["VVP_SANDBOX_SSH_HOST"]
    $previewHost = [string]$Map["VVP_PREVIEW_BACKEND_HOST"]
    $storedHosts = @(@($sshHost, $previewHost) | Where-Object {
        $_ -and $_ -ne "127.0.0.1" -and $_ -ne "localhost" -and $_ -ne "host.docker.internal"
    })
    if ($storedHosts.Count -gt 0 -and (Test-Path -LiteralPath $labOverrideFile -PathType Leaf)) {
        Write-Log ("环境文件指向容器网络节点 {0}，自动追加 override: {1}" -f ($storedHosts -join ","), $labOverrideFile)
        return $labOverrideFile
    }
    return $null
}

function Resolve-ArtifactsDir {
    param([string]$Value)
    if ([string]::IsNullOrWhiteSpace($Value)) { return $null }
    $absolute = [IO.Path]::GetFullPath($Value)
    if ([IO.Path]::IsPathRooted($Value)) { return $absolute }
    $fromCompose = [IO.Path]::GetFullPath((Join-Path (Join-Path $root "docker") $Value))
    $fromRoot = [IO.Path]::GetFullPath((Join-Path $root $Value))
    if (Test-Path -LiteralPath $fromCompose -PathType Container) { return $fromCompose }
    if (Test-Path -LiteralPath $fromRoot -PathType Container) { return $fromRoot }
    return $fromCompose
}

function Invoke-Native {
    param([string]$FilePath, [string[]]$Arguments, [string]$TeeFile = "")
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $FilePath @Arguments 2>&1 | ForEach-Object {
            $line = "$_"
            Write-Host $line
            if ($TeeFile) { Add-Content -LiteralPath $TeeFile -Value $line -Encoding UTF8 }
        }
        return $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $oldEap
    }
}

function Invoke-Capture {
    param([string]$FilePath, [string[]]$Arguments)
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = & $FilePath @Arguments 2>&1
        $code = $LASTEXITCODE
        return [pscustomobject]@{
            Code = $code
            Output = (@($out | ForEach-Object { "$_" }) -join "`n").Trim()
        }
    } finally {
        $ErrorActionPreference = $oldEap
    }
}

function Get-HttpStatus {
    param([string]$Url, [int]$TimeoutSeconds = 5)
    try {
        $request = [System.Net.HttpWebRequest]::Create($Url)
        $request.Method = "GET"
        $request.Timeout = $TimeoutSeconds * 1000
        $request.ReadWriteTimeout = $TimeoutSeconds * 1000
        $request.Proxy = $null
        $response = $request.GetResponse()
        try {
            return [int]$response.StatusCode
        } finally {
            $response.Close()
        }
    } catch {
        return 0
    }
}

$options = @{
    EnvFile = $env:VVP_ENV_FILE
    Override = $env:VVP_COMPOSE_OVERRIDE
    Lab = $false
    NoBrowser = $false
    NoBuild = $false
    RebuildFrontend = $false
    OfflineFrontend = $false
    AllowStaleFrontend = $false
    ConfigOnly = $false
    TimeoutSeconds = 300
    NoPause = $false
}

$argIndex = 0
while ($argIndex -lt $args.Count) {
    $current = [string]$args[$argIndex]
    $name = $current.ToLowerInvariant()
    $next = $null
    if ($argIndex + 1 -lt $args.Count) { $next = [string]$args[$argIndex + 1] }

    if ($name -match '^(--?help|-h|/\?)$') {
        Show-Usage
        exit 0
    } elseif ($name -match '^(--?env-?file)$') {
        if (-not $next) { throw "-EnvFile 需要一个文件路径" }
        $options.EnvFile = $next
        $argIndex += 2
    } elseif ($name -match '^(--?override)$') {
        if (-not $next) { throw "-Override 需要一个文件路径" }
        $options.Override = $next
        $argIndex += 2
    } elseif ($name -match '^(--?lab)$') {
        $options.Lab = $true
        $argIndex += 1
    } elseif ($name -match '^(--?no-?browser)$') {
        $options.NoBrowser = $true
        $argIndex += 1
    } elseif ($name -match '^(--?no-?build)$') {
        $options.NoBuild = $true
        $argIndex += 1
    } elseif ($name -match '^(--?rebuild-?frontend)$') {
        $options.RebuildFrontend = $true
        $argIndex += 1
    } elseif ($name -match '^(--?offline-?frontend)$') {
        $options.OfflineFrontend = $true
        $argIndex += 1
    } elseif ($name -match '^(--?allow-?stale-?frontend)$') {
        $options.AllowStaleFrontend = $true
        $argIndex += 1
    } elseif ($name -match '^(--?config-?only|--?check)$') {
        $options.ConfigOnly = $true
        $argIndex += 1
    } elseif ($name -match '^(--?no-?pause)$') {
        $options.NoPause = $true
        $argIndex += 1
    } elseif ($name -match '^(--?timeout(?:-?seconds)?)$') {
        if (-not $next) { throw "-TimeoutSeconds 需要一个正整数" }
        $options.TimeoutSeconds = [int]$next
        $argIndex += 2
    } else {
        throw ("未知参数: {0}（运行 start.bat -Help 查看用法）" -f $current)
    }
}

try {
    Set-Location -LiteralPath $root
    Write-Log ("启动项目根目录: {0}" -f $root)
    Write-Log ("日志文件: {0}" -f $logFile)

    $dockerCmd = Get-Command docker -ErrorAction SilentlyContinue
    if (-not $dockerCmd) {
        throw "未找到 Docker CLI。请先安装并启动 Docker Desktop（或 Docker Engine + Compose v2）。"
    }
    $info = Invoke-Capture "docker" @("info", "--format", "{{.ServerVersion}}")
    if ($info.Code -ne 0) {
        throw ("Docker 引擎未就绪，请先启动 Docker Desktop。$(if ($info.Output) { $info.Output })").Trim()
    }
    Write-Log ("Docker 引擎版本: {0}" -f $info.Output)

    $composeVersion = Invoke-Capture "docker" @("compose", "version", "--short")
    if ($composeVersion.Code -ne 0) {
        throw "未找到 docker compose v2 插件，请升级 Docker Desktop / Docker Compose。"
    }
    Write-Log ("Docker Compose 版本: {0}" -f $composeVersion.Output)

    if (-not (Test-Path -LiteralPath $composeFile -PathType Leaf)) {
        throw ("缺少编排文件: {0}" -f $composeFile)
    }

    $runningProjects = @(Get-RunningComposeProjects)
    $envPath = Select-EnvFile -Options $options -RunningProjects $runningProjects
    Ensure-EnvSecrets -Path $envPath
    $envMap = Read-EnvMap $envPath
    $overridePath = Resolve-OverrideFile -Map $envMap -Options $options

    # 兼容历史环境文件中相对仓库根的 VVP_ARTIFACTS_DIR（如 ./artifacts/bin）：
    # compose 文件已位于 docker/，以进程环境变量传入解析后的绝对路径，优先级高于 env 文件。
    if ($envMap.ContainsKey("VVP_ARTIFACTS_DIR") -and -not [string]::IsNullOrWhiteSpace([string]$envMap["VVP_ARTIFACTS_DIR"])) {
        $resolvedArtifacts = Resolve-ArtifactsDir ([string]$envMap["VVP_ARTIFACTS_DIR"])
        if ($resolvedArtifacts) {
            if (-not (Test-Path -LiteralPath $resolvedArtifacts -PathType Container)) {
                New-Item -ItemType Directory -Force -Path $resolvedArtifacts | Out-Null
            }
            $env:VVP_ARTIFACTS_DIR = $resolvedArtifacts
            Write-Log ("离线资产挂载目录: {0}" -f $resolvedArtifacts)
        }
    }

    $composeArgs = @("compose", "--env-file", $envPath, "-f", $composeFile)
    if ($overridePath) { $composeArgs += @("-f", $overridePath) }

    if ($options.ConfigOnly) {
        $checkArgs = @($composeArgs) + @("config", "--quiet")
        $checkCode = Invoke-Native "docker" $checkArgs $logFile
        if ($checkCode -ne 0) {
            throw ("compose 配置校验失败（退出码 {0}），详见日志 {1}" -f $checkCode, $logFile)
        }
        Write-Log "compose 配置校验通过（-ConfigOnly，未启动服务）"
        exit 0
    }

    # A02：统一调用 deploy/check_frontend_stamp.py ensure（与 deploy/start.sh 共用同一 Python 编排，消除逻辑漂移）
    $stampHelper = Join-Path $root "deploy\check_frontend_stamp.py"
    $pyExe = $null
    $pyPrefix = @()
    $pyGet = Get-Command python -ErrorAction SilentlyContinue
    if ($pyGet) {
        $pyExe = $pyGet.Source
    } else {
        $pyGet = Get-Command py -ErrorAction SilentlyContinue
        if ($pyGet) { $pyExe = $pyGet.Source; $pyPrefix = @("-3") }
    }
    if (-not $pyExe) {
        throw "未找到 Python（python 或 py -3），无法校验 A02 前端构建指纹。"
    }
    $ensureArgs = @($pyPrefix) + @($stampHelper, "ensure", "--root", $root)
    if ($options.RebuildFrontend) { $ensureArgs += "--rebuild" }
    if ($options.OfflineFrontend -or $env:VVP_NPM_OFFLINE -eq "1") { $ensureArgs += "--offline" }
    if ($options.AllowStaleFrontend) { $ensureArgs += "--allow-stale" }

    $frontendLog = Join-Path $logDir ("frontend-build-{0}.log" -f $stamp)
    $ensureErrFile = Join-Path $logDir ("frontend-ensure-stderr-{0}.log" -f $stamp)
    Write-Log ("校验前端依赖与构建指纹（日志: {0}）" -f $frontendLog)
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $ensureStdout = & $pyExe @ensureArgs 2>$ensureErrFile
        $ensureCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $oldEap
    }
    if (Test-Path -LiteralPath $ensureErrFile -PathType Leaf) {
        Get-Content -LiteralPath $ensureErrFile -Encoding UTF8 | ForEach-Object {
            Write-Log $_
            Add-Content -LiteralPath $frontendLog -Value $_ -Encoding UTF8
        }
    }
    $ensureJson = (@($ensureStdout | ForEach-Object { "$_" }) -join "`n").Trim()
    $ensureRes = $null
    try { $ensureRes = $ensureJson | ConvertFrom-Json } catch { $ensureRes = $null }
    if ($ensureCode -ne 0 -or -not $ensureRes -or -not $ensureRes.ok) {
        $errMsg = if ($ensureRes -and $ensureRes.error) { [string]$ensureRes.error } else { $ensureJson }
        throw ("前端依赖/构建保障失败（退出码 {0}）：{1}（详见 {2}；旧 dist 已受回滚保护）" -f $ensureCode, $errMsg, $ensureErrFile)
    }

    $env:VVP_COMMIT_SHA = [string]$ensureRes.env.VVP_COMMIT_SHA
    $env:VVP_BUILD_ID = [string]$ensureRes.env.VVP_BUILD_ID
    $env:VVP_APP_VERSION = if ($env:VVP_APP_VERSION) { $env:VVP_APP_VERSION } else { "4.1.0" }
    $env:VVP_BUILD_STAMP = [string]$ensureRes.env.VVP_BUILD_STAMP
    Write-Log ("前端指纹就绪: stamp={0} commit={1} build_id={2} ci_ran={3} build_ran={4} dist={5}" -f $ensureRes.stamp, $ensureRes.commit, $ensureRes.build_id, $ensureRes.ci_ran, $ensureRes.build_ran, $ensureRes.dist_dir)
    if ($ensureRes.skipped_stale) {
        Write-Log "WARN: 已显式使用 -AllowStaleFrontend，当前 frontend/dist 指纹与源码不一致，页面可能为旧版本！" "WARN"
    }

    $upArgs = @($composeArgs) + @("up", "-d")
    if (-not $options.NoBuild) { $upArgs += "--build" }
    $upArgs += @("--wait", "--wait-timeout", [string]$options.TimeoutSeconds)

    Write-Log ("启动服务: docker {0}" -f ($upArgs -join " "))
    $upCode = Invoke-Native "docker" $upArgs $logFile
    if ($upCode -ne 0) {
        throw ("docker compose up 失败（退出码 {0}）。请查看日志 {1} 或执行 docker ps 排查端口占用。" -f $upCode, $logFile)
    }

    $gatewayBind = Get-EnvValue $envMap "VVP_GATEWAY_BIND" "127.0.0.1"
    if ($gatewayBind -eq "0.0.0.0" -or $gatewayBind -eq "::") { $gatewayBind = "127.0.0.1" }
    $gatewayPort = Get-EnvValue $envMap "VVP_GATEWAY_PORT" "8088"
    $apiBind = Get-EnvValue $envMap "VVP_API_BIND" "127.0.0.1"
    if ($apiBind -eq "0.0.0.0" -or $apiBind -eq "::") { $apiBind = "127.0.0.1" }
    $apiPort = Get-EnvValue $envMap "VVP_API_PORT" "8000"
    $workbenchUrl = "http://{0}:{1}/" -f $gatewayBind, $gatewayPort
    $apiHealthUrl = "http://{0}:{1}/healthz" -f $apiBind, $apiPort

    Write-Log ("等待工作台就绪: {0}" -f $workbenchUrl)
    $waitSeconds = [Math]::Max(15, [Math]::Min([int]$options.TimeoutSeconds, 120))
    $deadline = (Get-Date).AddSeconds($waitSeconds)
    $ready = $false
    while ((Get-Date) -lt $deadline) {
        $status = Get-HttpStatus $workbenchUrl
        if ($status -ge 200 -and $status -lt 400) { $ready = $true; break }
        Start-Sleep -Seconds 2
    }
    if (-not $ready) {
        throw ("工作台未在 {0} 秒内就绪: {1}。请查看 {2} 或执行 docker compose logs gateway backend。" -f $waitSeconds, $workbenchUrl, $logFile)
    }

    $healthStatus = Get-HttpStatus $apiHealthUrl
    if ($healthStatus -ge 200 -and $healthStatus -lt 400) {
        Write-Log ("API 健康检查 {0}: HTTP {1}" -f $apiHealthUrl, $healthStatus)
    } else {
        Write-Log ("API 健康检查 {0} 返回 HTTP {1}" -f $apiHealthUrl, $healthStatus) "WARN"
    }

    $versionUrl = "http://{0}:{1}/version" -f $apiBind, $apiPort
    try {
        $verInfo = Invoke-RestMethod -Uri $versionUrl -TimeoutSec 8
        Write-Log ("后端 /version: version={0} commit={1} build_id={2} alembic={3}" -f $verInfo.version, $verInfo.commit, $verInfo.build_id, $verInfo.alembic_revision)
        if ($env:VVP_COMMIT_SHA -and $verInfo.commit -and ([string]$verInfo.commit -ne [string]$env:VVP_COMMIT_SHA)) {
            Write-Log ("WARN: 后端 /version commit ({0}) 与当前源码 commit ({1}) 不一致——若使用了 -NoBuild 旧镜像属预期，去掉 -NoBuild 重建镜像后一致" -f $verInfo.commit, $env:VVP_COMMIT_SHA) "WARN"
        }
        if ($env:VVP_BUILD_ID -and $verInfo.build_id -and ([string]$verInfo.build_id -ne [string]$env:VVP_BUILD_ID)) {
            Write-Log ("WARN: 后端 /version build_id ({0}) 与前端 stamp 派生 build_id ({1}) 不一致（镜像未按当前源码重建？）" -f $verInfo.build_id, $env:VVP_BUILD_ID) "WARN"
        }
    } catch {
        Write-Log ("读取后端 /version 失败: {0}" -f $_.Exception.Message) "WARN"
    }
    $stampUrl = "http://{0}:{1}/build-stamp.json" -f $gatewayBind, $gatewayPort
    try {
        $distStamp = Invoke-RestMethod -Uri $stampUrl -TimeoutSec 8
        Write-Log ("网关前端 build-stamp.json: stamp={0} commit={1}（内嵌源码哈希 source_hash={2}）" -f $distStamp.stamp, $distStamp.commit, $distStamp.source_hash)
        if ($distStamp.stamp -and ([string]$distStamp.stamp -ne [string]$env:VVP_BUILD_STAMP)) {
            Write-Log ("WARN: 网关提供的 build-stamp.json ({0}) 与本次本地计算 stamp ({1}) 不一致" -f $distStamp.stamp, $env:VVP_BUILD_STAMP) "WARN"
        }
    } catch {
        Write-Log ("读取网关 /build-stamp.json 失败（请确认网关已挂载最新 frontend/dist）: {0}" -f $_.Exception.Message) "WARN"
    }

    try {
        $stateJson = @{ envFile = $envPath } | ConvertTo-Json -Compress
        [System.IO.File]::WriteAllText($statePath, $stateJson, $utf8NoBom)
    } catch {
        Write-Log ("写入启动状态失败（不影响服务）: {0}" -f $_.Exception.Message) "WARN"
    }

    Write-Log "服务已启动"
    Write-Host ""
    Write-Host ("  工作台:   {0}" -f $workbenchUrl) -ForegroundColor Green
    Write-Host ("  API 健康: {0}" -f $apiHealthUrl)
    Write-Host ("  环境文件: {0}" -f $envPath)
    if ($overridePath) { Write-Host ("  追加编排: {0}" -f $overridePath) }
    Write-Host ("  启动日志: {0}" -f $logFile)
    Write-Host ("  停止服务: docker {0} down" -f ($composeArgs -join " "))

    if (-not $options.NoBrowser) {
        try {
            Start-Process $workbenchUrl | Out-Null
            Write-Log ("已打开浏览器: {0}" -f $workbenchUrl)
        } catch {
            Write-Log ("无法自动打开浏览器（请手动访问上面的地址）: {0}" -f $_.Exception.Message) "WARN"
        }
    }
    exit 0
} catch {
    Write-Log ("启动失败: {0}" -f $_.Exception.Message) "ERROR"
    if ($_.ScriptStackTrace) {
        Add-Content -LiteralPath $logFile -Value $_.ScriptStackTrace -Encoding UTF8
    }
    Write-Host ""
    Write-Host ("启动失败: {0}" -f $_.Exception.Message) -ForegroundColor Red
    Write-Host ("请查看日志: {0}" -f $logFile)
    exit 1
}
