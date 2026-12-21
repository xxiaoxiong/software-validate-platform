param([ValidateSet('Start', 'Stop')][string]$Action = 'Start')
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
Set-Location -LiteralPath (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$node = 'vvp-v2-plan-node'
$network = 'vvp-v2-recovery-lab'
$owner = 'vvp-v2-plan-candidate'
$lab = 'artifacts/v2/plan-node-lab'
$token = "$lab/agent.token"

function Test-OwnedNode {
    if (!(docker container ls -a --filter "name=^/$node$" -q)) { return $false }
    if ((docker inspect --format '{{index .Config.Labels "vvp.owner"}}' $node) -ne $owner) {
        throw 'The candidate node name is owned by another resource.'
    }
    return $true
}

if ($Action -eq 'Stop') {
    if (Test-OwnedNode) { docker container rm -f -v $node | Out-Null }
    if (Test-Path -LiteralPath $token -PathType Leaf) { Remove-Item -LiteralPath $token }
    return
}

if ((docker network inspect --format '{{.Internal}}|{{index .Labels "vvp.owner"}}' $network) -ne 'true|vvp-v2-recovery') {
    throw 'The isolated recovery network is missing or belongs to another resource.'
}
if (Test-OwnedNode) { throw 'The candidate node is already present.' }
$image = 'artifacts/images/jammy-server-cloudimg-amd64.img'
if ((Get-FileHash -LiteralPath $image -Algorithm SHA256).Hash -ne '3b788f8261b332ecda073aae2d3eed458b54a824479c045a4902bc4861932143') {
    throw 'The image digest differs from the verified lab release.'
}
New-Item -ItemType Directory -Path $lab -Force | Out-Null
[Convert]::ToHexString([System.Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant() | Set-Content -LiteralPath $token -Encoding ascii
Copy-Item -LiteralPath 'artifacts/v2/recovery-lab/vvp-agent.service' -Destination "$lab/vvp-agent.service" -Force

try {
    docker run -d --name $node --label "vvp.owner=$owner" --network $network --privileged --device /dev/kvm `
        --memory=3g --cpus=3 --cgroupns private --tmpfs /run --tmpfs /run/lock vvp/lab-node:local | Out-Null
    docker cp $image "${node}:/var/lib/libvirt/images/jammy-server-cloudimg-amd64.img"
    docker cp artifacts/bin/vvp-host-agent-linux-amd64 "${node}:/usr/local/bin/vvp-host-agent-linux-amd64"
    docker exec $node install -d -m 0700 /etc/vvp
    docker cp $token "${node}:/etc/vvp/agent.token"
    docker cp "$lab/vvp-agent.service" "${node}:/etc/systemd/system/vvp-agent.service"
    docker exec $node chmod 0600 /etc/vvp/agent.token
    docker exec $node chmod 0444 /var/lib/libvirt/images/jammy-server-cloudimg-amd64.img
    docker exec $node chmod 0755 /usr/local/bin/vvp-host-agent-linux-amd64
    docker exec $node systemctl start vvp-agent
    docker exec $node systemctl is-active libvirtd vvp-agent
} catch {
    if (Test-OwnedNode) { docker container rm -f -v $node | Out-Null }
    Remove-Item -LiteralPath $token -ErrorAction SilentlyContinue
    throw
}
