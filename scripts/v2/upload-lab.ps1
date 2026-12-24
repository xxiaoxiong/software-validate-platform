$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$repo = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
Set-Location -LiteralPath $repo
$lab = 'artifacts/v2/upload-lab'
$evidence = 'artifacts/v2/test-evidence'
$project = 'vvpuploadreliability'
$envFile = "$lab/compose.env"
$override = "$lab/limited-volume.yml"
$compose = @('compose', '-p', $project, '--env-file', $envFile, '-f', 'docker/docker-compose.yml', '-f', $override)
New-Item -ItemType Directory -Path $lab, $evidence -Force | Out-Null

if (docker ps -a --filter "label=com.docker.compose.project=$project" -q) {
    throw 'A Docker project with the upload lab name is already present.'
}
foreach ($name in @("$project-pgdata", "$project-tmpfs")) {
    if (docker volume ls --filter "name=^$name$" -q) { throw "A volume named $name already exists." }
}
if (docker network ls --filter "name=^$project-control$" -q) { throw 'The upload lab network name is in use.' }

function New-LabSecret {
    [Convert]::ToHexString([System.Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant()
}

$adminPassword = New-LabSecret
$adminPassword | Set-Content "$lab/admin.password" -Encoding ascii
@(
    "VVP_JWT_SECRET=$(New-LabSecret)", "POSTGRES_PASSWORD=$(New-LabSecret)", 'VVP_ENV=dev',
    "VVP_COMPOSE_PROJECT=$project", 'VVP_API_PORT=18200', 'VVP_PG_PORT=55436',
    "VVP_PG_VOLUME=$project-pgdata", "VVP_STORAGE_VOLUME=$project-tmpfs",
    "VVP_NETWORK_NAME=$project-control", 'VVP_NET_SUBNET=172.29.151.0/24',
    'VVP_BACKEND_IMAGE=vvp/platform-backend:upload-observability-candidate',
    'VVP_MAX_UPLOAD_BYTES=6291456', 'VVP_PROJECT_UPLOAD_PENDING_BYTES=7340032',
    'VVP_CHUNK_SIZE=1048576', 'VVP_UPLOAD_SESSION_TTL_SECONDS=20', 'VVP_REAP_INTERVAL_SECONDS=2',
    'VVP_DISK_ALERT_FREE_BYTES=2097152'
) | Set-Content $envFile -Encoding ascii
@'
volumes:
  vvp-storage:
    driver: local
    driver_opts:
      type: tmpfs
      device: tmpfs
      o: "size=8m,uid=10001,gid=10001,mode=0750"
'@ | Set-Content $override -Encoding ascii

try {
    docker @compose build backend *> "$evidence/upload-reliability-build.log"
    docker @compose up -d --no-build --wait --wait-timeout 145 backend worker *> "$evidence/upload-reliability-compose.log"
    $adminPassword | docker @compose exec -T backend python -m app.cli create-admin --username admin --password-stdin | Out-Null
    docker @compose exec -T backend df -k /var/lib/vvp/storage
    python -u scripts/v2/upload_reliability.py *> "$evidence/upload-reliability-http.log"
    Get-Content "$evidence/upload-reliability-http.log"
} finally {
    try {
        docker @compose logs --no-color --tail 160 backend worker *> "$evidence/upload-reliability-services.log"
        docker @compose down -v *> "$evidence/upload-reliability-cleanup.log"
    } finally {
        Remove-Item -LiteralPath "$lab/admin.password", $envFile -ErrorAction SilentlyContinue
    }
}
