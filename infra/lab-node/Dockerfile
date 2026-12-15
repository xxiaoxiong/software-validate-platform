# 实验执行节点（Linux x86_64）：libvirt + QEMU（KVM/TCG）
# 用途：在无独立 Linux 服务器时，提供一个真实 Linux 内核 + /dev/kvm 的执行节点，
# 用于 P0 可行性预研与后续沙箱后端联调。宿主机需暴露 /dev/kvm 并授予特权。
FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive
ENV container=docker

RUN apt-get update && apt-get install -y --no-install-recommends \
        systemd systemd-sysv dbus \
        qemu-system-x86 qemu-system-arm qemu-utils qemu-efi-aarch64 \
        libvirt-daemon-system libvirt-clients virtinst dnsmasq-base ebtables \
        genisoimage cloud-image-utils \
        openssh-client sshpass \
        iproute2 iptables iputils-ping procps psmisc curl ca-certificates \
        python3 python3-jinja2 python3-yaml \
        tcpdump netcat-openbsd uuid-runtime \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*

# libvirt 在容器内以 systemd 拉起；关闭不必要的默认网络服务
RUN systemctl enable libvirtd.service \
    && systemctl mask systemd-udevd.service systemd-udevd-control.socket systemd-udevd-kernel.socket \
    && mkdir -p /var/lib/libvirt/images /var/lib/libvirt/boot

# 允许 root 通过 libvirt 默认 URI 操作；容器内无 polkit 会话
RUN sed -i 's/^#\?auth_unix_rw.*/auth_unix_rw = "none"/' /etc/libvirt/libvirtd.conf || true \
    && sed -i 's/^#\?unix_sock_group.*/unix_sock_group = "root"/' /etc/libvirt/libvirtd.conf || true \
    && sed -i 's/^#\?unix_sock_ro_perms.*/unix_sock_ro_perms = "0777"/' /etc/libvirt/libvirtd.conf || true \
    && sed -i 's/^#\?unix_sock_rw_perms.*/unix_sock_rw_perms = "0777"/' /etc/libvirt/libvirtd.conf || true

VOLUME ["/var/lib/libvirt/images", "/var/lib/libvirt/boot"]
EXPOSE 22

STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
