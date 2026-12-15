#!/usr/bin/env bash
set -euo pipefail
cd /usr/local/bin
mkdir -p /evidence
exec > >(tee -a /evidence/test.log) 2>&1
date -u
ip route > /evidence/outer-routes.txt
ip -o addr
test -z "$(ip route show default)"
# udev 可能创建无驱动的静态设备文件。实际打开设备并检查 KVM API。
python3 - <<'PY'
import os,fcntl
try:
    fd=os.open('/dev/kvm',os.O_RDWR)
    version=fcntl.ioctl(fd,0xae00,0)
except OSError as exc:
    print('KVM unavailable:',exc)
else:
    raise SystemExit(f'Unexpected KVM access in outer VM: {version}')
PY
virsh -c qemu:///system version
qemu-system-aarch64 --version
name=vvp-armtest
if ! virsh -c qemu:///system dominfo "$name" >/dev/null 2>&1; then
    VIRT=tcg ARCH=arm64 CPU_MODE=model CPU_MODEL=cortex-a72 IMAGE=jammy-server-cloudimg-arm64.img create_guest.sh "$name" armtest /evidence >/dev/null
fi
cd /evidence
virsh -c qemu:///system dumpxml "$name" >domain.xml
grep -q "type='qemu'" domain.xml
grep -q 'qemu-system-aarch64' domain.xml
ip=$(python3 -c "import json; print(json.load(open('create-response.json'))['ip'])")
k=/var/lib/vvp-agent/keys/armtest/id_ed25519
echo "$ip $(cat /var/lib/vvp-agent/seed/$name/host.pub)" > "$k.known"
opts=(-i "$k" -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$k.known" -o ConnectTimeout=10)
guest(){ ssh "${opts[@]}" "vvp@$ip" "$@"; }
for i in {1..120}; do guest true 2>/dev/null && break; sleep 5; done
date -u
guest 'set -e; uname -a; test "$(uname -m)" = aarch64; test ! -e /dev/kvm; cat /etc/os-release; free -m; df -h /' | tee guest.txt
mkdir -p /tmp/package/{DEBIAN,usr/local/bin}
install -m755 /usr/local/bin/vvp-collector-linux-arm64 /tmp/package/usr/local/bin/vvp-collector
printf 'Package: vvp-collector\nVersion: 0.1.0\nArchitecture: arm64\nMaintainer: VVP Lab <lab@localhost>\nDescription: Offline Linux environment collector\n' >/tmp/package/DEBIAN/control
dpkg-deb --build /tmp/package /tmp/vvp.deb
sha256sum /tmp/vvp.deb
scp "${opts[@]}" /tmp/vvp.deb "vvp@$ip:/tmp/vvp.deb"
guest 'set -e; sudo dpkg -i /tmp/vvp.deb; vvp-collector version; vvp-collector probe-suite --output /tmp/probes.json; vvp-collector --offline --alias armtest --output /tmp/report.json'
guest 'cat /tmp/report.json' >guest-environment-report.json
guest 'cat /tmp/probes.json' >guest-probe-suite.json
guest 'nohup python3 -m http.server 18080 --bind 127.0.0.1 --directory /tmp >/tmp/http.log 2>&1 </dev/null & echo $! >/tmp/http.pid'
guest 'set -e; sleep 3; python3 -c "import urllib.request,json; r=urllib.request.urlopen(\"http://127.0.0.1:18080/report.json\"); print(r.status,len(json.load(r)[\"facts\"]))"; kill $(cat /tmp/http.pid)' | tee http.txt
iptables -S >isolation.txt
agent_ctl.sh delete "$name" | tee delete.json
virsh -c qemu:///system list --all
date -u
