#!/usr/bin/env bash
# 仅用于专用实验节点。先用 create_guest.sh 新建隔离外层 vvp-tcgouter。
# ARM64 cloud image、离线 lab-node 镜像、Docker 静态包预先校验并放入 /tmp。
set -euo pipefail
outer=/evidence/tcg-outer
key=/var/lib/vvp-agent/keys/tcgouter/id_ed25519
ip=$(python3 -c "import json;print(json.load(open('$outer/create-response.json'))['ip'])")
echo "$ip $(cat /var/lib/vvp-agent/seed/vvp-tcgouter/host.pub)" >"$key.known"
opts=(-i "$key" -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$key.known" -o ConnectTimeout=8)
remote(){ ssh "${opts[@]}" "vvp@$ip" "$@"; }
scp "${opts[@]}" /tmp/{lab.tar,arm.img,docker.tgz} /usr/local/bin/{agent_ctl.sh,create_guest.sh,vvp-host-agent-linux-amd64,vvp-collector-linux-arm64,tcg_inner.sh} "vvp@$ip:/tmp/"
remote 'sudo bash -se' <<'INNER'
cd /tmp
uname -a
nproc
free -m
sha256sum arm.img docker.tgz lab.tar
if ! command -v docker >/dev/null; then
    tar -xzf docker.tgz --strip-components=1 -C /usr/local/bin
    systemd-run --unit=tcg-docker /usr/local/bin/dockerd --bridge=none --iptables=false
    for i in {1..30}; do docker info >/dev/null 2>&1 && break; sleep 1; done
    docker load -i lab.tar
    docker run -d --name arm-lab --network none --memory=3g --cpus=3 --privileged --cgroupns private --tmpfs /run --tmpfs /run/lock vvp/lab-node:local
fi
docker inspect --format 'net={{.HostConfig.NetworkMode}} memory={{.HostConfig.Memory}} nanocpus={{.HostConfig.NanoCpus}}' arm-lab
for file in agent_ctl.sh create_guest.sh vvp-host-agent-linux-amd64 vvp-collector-linux-arm64 tcg_inner.sh; do docker cp "$file" arm-lab:/usr/local/bin/; done
docker cp arm.img arm-lab:/var/lib/libvirt/images/jammy-server-cloudimg-arm64.img
docker exec arm-lab bash -c 'chmod +x /usr/local/bin/*; ip route; chmod 444 /var/lib/libvirt/images/*.img; systemctl is-active libvirtd; systemctl is-active --quiet agent || systemd-run --unit=agent --setenv=VVP_AGENT_TCG_ISOLATED=1 /usr/local/bin/vvp-host-agent-linux-amd64; sleep 2; agent_ctl.sh ping'
docker exec arm-lab tcg_inner.sh
INNER
remote 'sudo docker cp arm-lab:/evidence/. /tmp/tcg-results && sudo tar -C /tmp/tcg-results -cf - .' >"$outer/results.tar"
mkdir -p /evidence/p0-04-arm64-tcg
tar -xf "$outer/results.tar" -C /evidence/p0-04-arm64-tcg
rm "$outer/results.tar"
