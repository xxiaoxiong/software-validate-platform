param([ValidateSet('Start','Stop','Status')][string]$Action = 'Status')
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
Set-Location -LiteralPath $repo
$state = Join-Path $repo 'artifacts/v2/recovery-lab'
$project = 'vvpv2recovery'
$network = 'vvp-v2-recovery-lab'
$node = 'vvp-v2-recovery-node'
$owner = 'vvp-v2-recovery'
$composeEnv = Join-Path $state 'compose.env'
$override = Join-Path $state 'lab.yml'
$credentials = Join-Path $state 'credentials.json'
$compose = @('compose','-p',$project,'--env-file',$composeEnv,'-f','docker/docker-compose.yml','-f',$override)

function Invoke-Docker {
    $output = docker @args
    if ($LASTEXITCODE -ne 0) { throw "Docker 命令未完成（$LASTEXITCODE）" }
    $output
}

function Assert-Owner($type, $name) {
    if ($type -eq 'network') {
        $known = Invoke-Docker network ls --filter "name=^$name$" --format '{{.Name}}'
    } else {
        $known = Invoke-Docker container ls -a --filter "name=^/$name$" --format '{{.Names}}'
    }
    if ($known -ne $name) { return $false }
    $labels = if ($type -eq 'network') { '.Labels' } else { '.Config.Labels' }
    $found = Invoke-Docker $type inspect $name --format ('{{index ' + $labels + ' "vvp.owner"}}')
    if ($found -ne $owner) { throw "资源归属不匹配 $name" }
    return $true
}

function New-Secret {
    [Convert]::ToHexString([System.Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant()
}

if ($Action -eq 'Stop') {
    if ((Test-Path -LiteralPath $composeEnv) -and (Test-Path -LiteralPath $override)) {
        Invoke-Docker @compose down -v --remove-orphans
    }
    if (Assert-Owner 'container' $node) { Invoke-Docker container rm -f -v $node }
    if (Assert-Owner 'network' $network) { Invoke-Docker network rm $network }
    foreach ($path in @($credentials, $composeEnv, (Join-Path $state 'agent.token'))) {
        if (Test-Path -LiteralPath $path -PathType Leaf) { Remove-Item -LiteralPath $path }
    }
    return
}

if ($Action -eq 'Start') {
    New-Item -Force -ItemType Directory -Path $state | Out-Null
    if (-not (Test-Path -LiteralPath $credentials -PathType Leaf)) {
        $settings = @{ admin = (New-Secret); agent = (New-Secret) }
        $settings | ConvertTo-Json -Compress | Set-Content -LiteralPath $credentials -Encoding utf8
        @(
            "VVP_JWT_SECRET=$(New-Secret)", "POSTGRES_PASSWORD=$(New-Secret)", 'POSTGRES_USER=vvp', 'POSTGRES_DB=vvp',
            'VVP_API_BIND=127.0.0.1', 'VVP_GATEWAY_BIND=127.0.0.1', 'VVP_API_PORT=18100', 'VVP_GATEWAY_PORT=18188',
            'VVP_PREVIEW_PORT=18189', 'VVP_PG_PORT=55435', "VVP_COMPOSE_PROJECT=$project",
            "VVP_PG_VOLUME=$project-pgdata", "VVP_STORAGE_VOLUME=$project-storage", "VVP_NETWORK_NAME=$project-control",
            'VVP_NET_SUBNET=172.29.147.0/24', 'VVP_BACKEND_IMAGE=vvp/platform-backend:v2-recovery-candidate',
            'VVP_PREVIEW_PUBLIC_BASE=http://127.0.0.1:18189', "VVP_PREVIEW_BACKEND_HOST=$node",
            "VVP_SANDBOX_SSH_HOST=$node", 'VVP_JOB_LEASE_SECONDS=20', 'VVP_JOB_HEARTBEAT_SECONDS=5',
            "VVP_ARTIFACTS_DIR=$($repo.Replace('\','/'))/artifacts/bin"
        ) | Set-Content -LiteralPath $composeEnv -Encoding utf8
    } else {
        $settings = Get-Content -LiteralPath $credentials -Raw | ConvertFrom-Json
    }
    @"
services:
  backend:
    networks: [vvp-net, recovery]
  worker:
    networks: [vvp-net, recovery]
    environment:
      VVP_RECIPE_CREDENTIALS_DIR: /run/vvp-recipe-credentials
    volumes:
      - test-recipe-credentials:/run/vvp-recipe-credentials
  gateway:
    networks: [vvp-net, recovery]
networks:
  recovery:
    external: true
    name: $network
volumes:
  test-recipe-credentials:
"@ | Set-Content -LiteralPath $override -Encoding utf8
    if (-not (Assert-Owner 'network' $network)) {
        Invoke-Docker network create --internal --label "vvp.owner=$owner" $network | Out-Null
    }
    if (-not (Assert-Owner 'container' $node)) {
        $image = Join-Path $repo 'artifacts/images/jammy-server-cloudimg-amd64.img'
        $sha = (Get-FileHash -LiteralPath $image -Algorithm SHA256).Hash
        if ($sha -ne '3b788f8261b332ecda073aae2d3eed458b54a824479c045a4902bc4861932143') { throw '实验镜像 SHA-256 与已验证镜像不符' }
        Invoke-Docker run -d --name $node --label "vvp.owner=$owner" --network $network --privileged `
            --device /dev/kvm --memory=4g --cpus=4 --cgroupns private --tmpfs /run --tmpfs /run/lock vvp/lab-node:local | Out-Null
    }
    $nodeStatus = Invoke-Docker inspect $node --format '{{.State.Running}}'
    if ($nodeStatus -ne 'true') { Invoke-Docker start $node | Out-Null }
    $unitState = Invoke-Docker exec $node systemctl show -p FragmentPath --value vvp-agent
    if ($unitState -ne '/etc/systemd/system/vvp-agent.service') {
        $image = Join-Path $repo 'artifacts/images/jammy-server-cloudimg-amd64.img'
        Invoke-Docker cp $image "${node}:/var/lib/libvirt/images/jammy-server-cloudimg-amd64.img" | Out-Null
        Invoke-Docker cp (Join-Path $repo 'artifacts/bin/vvp-host-agent-linux-amd64') "${node}:/usr/local/bin/vvp-host-agent-linux-amd64" | Out-Null
        Invoke-Docker exec $node install -d -m 0700 /etc/vvp | Out-Null
        $tokenPath = Join-Path $state 'agent.token'
        $settings.agent | Set-Content -LiteralPath $tokenPath -Encoding ascii
        Invoke-Docker cp $tokenPath "${node}:/etc/vvp/agent.token" | Out-Null
        Remove-Item -LiteralPath $tokenPath
        Invoke-Docker exec $node chmod 0600 /etc/vvp/agent.token | Out-Null
        Invoke-Docker exec $node chmod 0444 /var/lib/libvirt/images/jammy-server-cloudimg-amd64.img | Out-Null
        Invoke-Docker exec $node chmod 0755 /usr/local/bin/vvp-host-agent-linux-amd64 | Out-Null
        Invoke-Docker exec $node systemctl is-active libvirtd | Out-Null
        if ($unitState) { Invoke-Docker exec $node systemctl stop vvp-agent | Out-Null }
        $serviceFile = Join-Path $state 'vvp-agent.service'
        @'
[Unit]
Description=VVP isolated recovery Host Agent
After=libvirtd.service
Requires=libvirtd.service

[Service]
ExecStart=/usr/local/bin/vvp-host-agent-linux-amd64 -tcp 0.0.0.0:22200 -token-file /etc/vvp/agent.token
Restart=on-failure
'@ | Set-Content -LiteralPath $serviceFile -Encoding ascii
        Invoke-Docker cp $serviceFile "${node}:/etc/systemd/system/vvp-agent.service" | Out-Null
        Invoke-Docker exec $node systemctl daemon-reload | Out-Null
    }
    Invoke-Docker exec $node systemctl start vvp-agent | Out-Null
    Invoke-Docker @compose build backend
    Invoke-Docker @compose up -d --no-build --wait --wait-timeout 180
    $already = Invoke-Docker @compose exec -T postgres psql -U vvp -d vvp -tAc "select exists (select 1 from users where username='admin')"
    if ($already.Trim() -eq 'f') {
        $settings.admin | docker @compose exec -T backend python -m app.cli create-admin --username admin --password-stdin
        if ($LASTEXITCODE -ne 0) { throw '实验控制面管理员初始化失败' }
    }
}

Invoke-Docker @compose ps
Invoke-RestMethod 'http://127.0.0.1:18100/readyz'
