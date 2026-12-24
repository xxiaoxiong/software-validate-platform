package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// writeSeed 生成 cloud-init NoCloud seed ISO。
// 注意：user-data 的内容全部由 Agent 依据类型化参数渲染，调用方不能提供任意脚本。
func writeSeed(rec *domainRecord, ci *CloudInitConfig, node *nodeState) (string, error) {
	dir := filepath.Join(node.Config.StateDir, "seed", rec.Name)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return "", err
	}
	// 目录必须可被 qemu 用户穿过（libvirt 动态属主只处理文件本身）。
	if err := os.Chmod(filepath.Dir(dir), 0o755); err != nil {
		return "", err
	}
	if err := os.Chmod(dir, 0o755); err != nil {
		return "", err
	}
	// 注入实例独有的主机密钥。仅公钥通过受信 Agent 通道返回，首次 SSH 即校验。
	hostPath := filepath.Join(dir, "host")
	if _, err := runCmd(15*time.Second, "ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", rec.Name, "-f", hostPath); err != nil {
		return "", err
	}
	defer os.Remove(hostPath)
	priv, err := os.ReadFile(hostPath)
	if err != nil {
		return "", err
	}
	pub, err := os.ReadFile(hostPath + ".pub")
	if err != nil {
		return "", err
	}
	var b strings.Builder
	b.WriteString("#cloud-config\nssh_keys:\n  ed25519_private: |\n")
	for _, line := range strings.Split(strings.TrimSpace(string(priv)), "\n") {
		b.WriteString("    " + line + "\n")
	}
	b.WriteString("  ed25519_public: " + yamlQuote(strings.TrimSpace(string(pub))) + "\n")
	b.WriteString(fmt.Sprintf("hostname: %s\n", ci.Hostname))
	b.WriteString("manage_etc_hosts: true\n")
	b.WriteString("preserve_hostname: false\n")
	b.WriteString("users:\n")
	b.WriteString(fmt.Sprintf("  - name: %s\n", ci.User))
	b.WriteString("    gecos: VVP Sandbox User\n")
	b.WriteString("    groups: [adm, sudo]\n")
	b.WriteString("    sudo: \"ALL=(ALL) NOPASSWD:ALL\"\n")
	b.WriteString("    shell: /bin/bash\n")
	b.WriteString("    lock_passwd: true\n")
	b.WriteString("    ssh_authorized_keys:\n")
	b.WriteString(fmt.Sprintf("      - %s\n", yamlQuote(strings.TrimSpace(ci.SSHAuthorizedKey))))
	b.WriteString("ssh_pwauth: false\n")
	b.WriteString("disable_root: true\n")
	installOnline := rec.Policy.Mode == "allowlist" && len(ci.Packages) > 0
	b.WriteString(fmt.Sprintf("package_update: %t\n", installOnline))
	b.WriteString("package_upgrade: false\n")
	if ci.PasswordHash != "" {
		b.WriteString("chpasswd:\n  expire: false\n  list: |\n")
		b.WriteString(fmt.Sprintf("    %s:%s\n", ci.User, ci.PasswordHash))
	}
	if installOnline {
		b.WriteString("packages:\n")
		for _, p := range ci.Packages {
			b.WriteString(fmt.Sprintf("  - %s\n", yamlQuote(p)))
		}
	}
	provision := buildProvisionScript(rec)
	if provision != "" {
		b.WriteString("write_files:\n")
		b.WriteString("  - path: /usr/local/sbin/vvp-provision.sh\n")
		b.WriteString("    permissions: '0755'\n")
		b.WriteString("    content: |\n")
		for _, line := range strings.Split(strings.TrimRight(provision, "\n"), "\n") {
			b.WriteString("      " + line + "\n")
		}
	}
	b.WriteString("runcmd:\n")
	b.WriteString("  - [systemctl, enable, --now, serial-getty@ttyS0.service]\n")
	b.WriteString("  - [sh, -c, \"date -u +%Y-%m-%dT%H:%M:%SZ > /var/log/vvp-ready\"]\n")
	if provision != "" {
		b.WriteString("  - [sh, -c, \"sh /usr/local/sbin/vvp-provision.sh\"]\n")
	}
	b.WriteString("final_message: \"vvp sandbox ready after $UPTIME seconds\"\n")
	userData := filepath.Join(dir, "user-data")
	metaData := filepath.Join(dir, "meta-data")
	defer os.Remove(userData)
	if err := os.WriteFile(userData, []byte(b.String()), 0o600); err != nil {
		return "", err
	}
	meta := fmt.Sprintf("instance-id: %s\nlocal-hostname: %s\n", rec.SandboxID, ci.Hostname)
	if err := os.WriteFile(metaData, []byte(meta), 0o644); err != nil {
		return "", err
	}
	seed := filepath.Join(dir, "seed.iso")
	f, err := os.OpenFile(seed, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err != nil {
		return "", err
	}
	f.Close()
	if _, err := runCmd(120*time.Second, "cloud-localds", seed, userData, metaData); err != nil {
		return "", err
	}
	if err := os.Chmod(seed, 0o600); err != nil {
		return "", err
	}
	return seed, nil
}

func removeSeed(node *nodeState, name string) error {
	if !reDomainName.MatchString(name) || !strings.HasPrefix(name, "vvp-") {
		return fmt.Errorf("非法 seed 目录")
	}
	return os.RemoveAll(filepath.Join(node.Config.StateDir, "seed", name))
}

func yamlQuote(value string) string {
	if strings.ContainsAny(value, ":#'\"\n\\") || strings.HasPrefix(value, " ") {
		replacer := strings.NewReplacer("\\", "\\\\", "\"", "\\\"")
		return "\"" + replacer.Replace(value) + "\""
	}
	return value
}

// mkfsForceFlag 返回不同文件系统“强制覆盖”的正确参数。
// mke2fs 用 -F，mkfs.xfs 用 -f（实测 mkfs.xfs 不识别 -F，会导致数据盘初始化失败）。
func mkfsForceFlag(fsType string) string {
	if fsType == "xfs" {
		return "-f"
	}
	return "-F"
}

// buildProvisionScript 生成 Guest 内的环境初始化脚本（P4-05）。
// 内容完全由 Agent 依据校验过的枚举参数生成，调用方不能注入任意命令。
// 所有失败都写入 /var/log/vvp-provision.log，实际是否生效由平台在 Guest 内实测确认。
func buildProvisionScript(rec *domainRecord) string {
	needDisk := rec.DataDiskPath != "" && rec.DataDiskMount != ""
	needSecurity := rec.SELinuxMode != "" || rec.AppArmor != ""
	if !needDisk && !needSecurity {
		return ""
	}
	var b strings.Builder
	b.WriteString("#!/bin/bash\n")
	b.WriteString("# 由 VVP Host Agent 生成：复现目标环境初始化（P4-05）。\n")
	b.WriteString("LOG=/var/log/vvp-provision.log\n")
	b.WriteString("echo \"=== vvp provision $(date -u +%Y-%m-%dT%H:%M:%SZ) ===\" >> \"$LOG\"\n")
	if needDisk {
		b.WriteString("DEV=/dev/disk/by-id/virtio-vvp-data\n")
		b.WriteString("MOUNT=" + rec.DataDiskMount + "\n")
		b.WriteString("FS=" + rec.DataDiskFSType + "\n")
		b.WriteString("for i in $(seq 1 90); do [ -b \"$DEV\" ] && break; sleep 1; done\n")
		b.WriteString("if [ ! -b \"$DEV\" ]; then echo \"DATA_DISK_MISSING $DEV\" >> \"$LOG\"; exit 10; fi\n")
		b.WriteString("CURRENT_FS=$(blkid -o value -s TYPE \"$DEV\")\n")
		b.WriteString("if [ -n \"$CURRENT_FS\" ] && [ \"$CURRENT_FS\" != \"$FS\" ]; then echo \"DATA_DISK_FILESYSTEM_MISMATCH $CURRENT_FS $FS\" >> \"$LOG\"; exit 14; fi\n")
		b.WriteString("if [ -z \"$CURRENT_FS\" ]; then\n")
		b.WriteString("  if [ \"$FS\" = xfs ] && ! command -v mkfs.xfs >/dev/null 2>&1; then\n")
		b.WriteString("    echo \"XFS_TOOL_REQUIRED\" >> \"$LOG\"; exit 15\n")
		b.WriteString("  fi\n")
		b.WriteString("  if ! mkfs -t \"$FS\" " + mkfsForceFlag(rec.DataDiskFSType) + " \"$DEV\" >> \"$LOG\" 2>&1; then echo \"MKFS_FAILED $FS\" >> \"$LOG\"; exit 11; fi\n")
		b.WriteString("fi\n")
		b.WriteString("mkdir -p \"$MOUNT\"\n")
		b.WriteString("UUID=$(blkid -o value -s UUID \"$DEV\")\n")
		b.WriteString("if [ -n \"$UUID\" ] && ! grep -q \"$UUID\" /etc/fstab; then echo \"UUID=$UUID $MOUNT $FS defaults,nofail 0 2\" >> /etc/fstab; fi\n")
		b.WriteString("if ! mountpoint -q \"$MOUNT\"; then mount \"$MOUNT\" >> \"$LOG\" 2>&1 || { echo \"MOUNT_FAILED $MOUNT\" >> \"$LOG\"; exit 12; }; fi\n")
		b.WriteString("SOURCE=$(findmnt -n -o SOURCE --mountpoint \"$MOUNT\")\n")
		b.WriteString("if [ \"$(readlink -f \"$SOURCE\")\" != \"$(readlink -f \"$DEV\")\" ]; then echo \"DATA_DISK_DEVICE_MISMATCH $SOURCE\" >> \"$LOG\"; exit 16; fi\n")
		b.WriteString("echo \"DATA_DISK_READY $DEV $FS $MOUNT\" >> \"$LOG\"\n")
	}
	if rec.SELinuxMode != "" {
		b.WriteString("if command -v getenforce >/dev/null 2>&1; then\n")
		b.WriteString("  if [ -f /etc/selinux/config ]; then sed -i 's/^SELINUX=.*/SELINUX=" + rec.SELinuxMode + "/' /etc/selinux/config; fi\n")
		if rec.SELinuxMode == "disabled" {
			b.WriteString("  echo \"SELINUX_DISABLE_REQUIRES_REBOOT\" >> \"$LOG\"\n")
		} else {
			b.WriteString("  setenforce " + rec.SELinuxMode + " >> \"$LOG\" 2>&1 || echo \"SELINUX_SETENFORCE_FAILED\" >> \"$LOG\"\n")
		}
		b.WriteString("else\n")
		b.WriteString("  echo \"SELINUX_NOT_AVAILABLE\" >> \"$LOG\"\n")
		b.WriteString("fi\n")
	}
	if rec.AppArmor != "" {
		b.WriteString("if [ -d /sys/module/apparmor ]; then\n")
		if rec.AppArmor == "enabled" {
			b.WriteString("  systemctl enable --now apparmor >> \"$LOG\" 2>&1 || echo \"APPARMOR_ENABLE_FAILED\" >> \"$LOG\"\n")
		} else {
			b.WriteString("  systemctl disable --now apparmor >> \"$LOG\" 2>&1 || echo \"APPARMOR_DISABLE_FAILED\" >> \"$LOG\"\n")
		}
		b.WriteString("else\n")
		b.WriteString("  echo \"APPARMOR_NOT_AVAILABLE\" >> \"$LOG\"\n")
		b.WriteString("fi\n")
	}
	b.WriteString("echo VVP_PROVISION_DONE >> \"$LOG\"\n")
	return b.String()
}
