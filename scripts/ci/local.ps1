# Existing project-local installation only. Does not install Docker or modify Windows.
param([ValidateSet('Status','Start','Check')][string]$Action='Status')
$ErrorActionPreference='Stop'
$root=(Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
Set-Location -LiteralPath $root
$work=Join-Path $root 'artifacts/work'
$py=Join-Path $work 'venv/Scripts/python.exe'
$env:TMP=$env:TEMP=Join-Path $work 'tmp'
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTHONUTF8='1'
$env:PYTHONPATH=Join-Path $root 'backend'
$env:npm_config_cache=Join-Path $work 'npm'
$env:Ruff_cache_dir=Join-Path $work 'ruff'
$dc=@('compose','--env-file',"$work/local.env",'-f','docker/docker-compose.yml','-f','docker/lab-node/compose.override.yml')
function Assert-LabCommand {
    if($LASTEXITCODE -ne 0){throw "Lab command failed ($LASTEXITCODE)"}
}
if($Action -eq 'Start') {
    $owner=docker inspect vvp-lab --format '{{index .Config.Labels "vvp.owner"}}'
    Assert-LabCommand
    if($owner -ne 'local'){throw 'Unexpected node owner'}
    if((docker inspect vvp-lab --format '{{.State.Running}}') -ne 'true'){
        docker start vvp-lab
        Assert-LabCommand
        Start-Sleep -Seconds 6
    }
    docker exec vvp-lab bash -ec 'systemctl is-active libvirtd; systemctl is-active --quiet vvp-agent || systemd-run --unit=vvp-agent /usr/local/bin/vvp-host-agent-linux-amd64 -tcp 0.0.0.0:22200 -token-file /etc/vvp/agent.token; sleep 2; agent_ctl.sh ping'
    Assert-LabCommand
    docker @dc up -d --no-build --wait --wait-timeout 150
    Assert-LabCommand
}
docker @dc ps
Assert-LabCommand
Invoke-RestMethod http://127.0.0.1:8000/readyz
if($Action -eq 'Check'){
    $line=Get-Content -LiteralPath "$work/local.env" | Where-Object { $_.StartsWith('POSTGRES_PASSWORD=') }
    if(-not $line){throw 'Missing local database password'}
    $env:VVP_TEST_DATABASE_URL="postgresql+psycopg://vvp:$(($line -split '=',2)[1])@127.0.0.1:55432/vvp_test"
    & $py -m ruff check --config backend/pyproject.toml backend/app backend/tests scripts
    Assert-LabCommand
    & $py -m pytest backend/tests -q -rs
    Assert-LabCommand
    foreach($module in @('agents/collector','agents/host-agent')){
        docker run --rm --network none -e CGO_ENABLED=0 -v "$root/${module}:/src:ro" -w /src golang:1.24-bookworm bash -ec 'go vet ./...; go test ./...'
        Assert-LabCommand
    }
    npm --prefix frontend run build -- --outDir "$work/frontend-dist"
    Assert-LabCommand
}
