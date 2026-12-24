package main

import (
	"crypto/rand"
	"fmt"
	"html"
	"os"
	"path/filepath"
	"strings"
	"time"
)

const (
	qemuX86   = "/usr/bin/qemu-system-x86_64"
	qemuARM64 = "/usr/bin/qemu-system-aarch64"
)

func randomMAC() string {
	buf := make([]byte, 3)
	if _, err := rand.Read(buf); err != nil {
		return "52:54:00:aa:bb:cc"
	}
	return fmt.Sprintf("52:54:00:%02x:%02x:%02x", buf[0], buf[1], buf[2])
}

func cpuXML(cpu CPUConfig, arch, virt string, node *nodeState) string {
	var b strings.Builder
	// TCG 跨架构时 libvirt 无法取得目标架构的 host CPU（会报 unknown host CPU），必须关闭兼容性检查。
	check := "partial"
	if virt == "tcg" {
		check = "none"
	}
	b.WriteString(fmt.Sprintf("  <cpu mode='custom' match='exact' check='%s'>\n", check))
	if arch == "arm64" {
		b.WriteString(fmt.Sprintf("    <model fallback='forbid'>%s</model>\n", html.EscapeString(cpu.Model)))
		b.WriteString("  </cpu>\n")
		return b.String()
	}
	if cpu.Mode == "model" {
		b.WriteString(fmt.Sprintf("    <model fallback='forbid'>%s</model>\n", html.EscapeString(cpu.Model)))
	} else {
		b.WriteString("    <model fallback='forbid'>kvm64</model>\n")
		required := map[string]bool{}
		for _, f := range qemuFeatureBaselines[cpu.Baseline] {
			required[f] = true
		}
		for _, f := range qemuFeatureBaselines[cpu.Baseline] {
			b.WriteString(fmt.Sprintf("    <feature policy='require' name='%s'/>\n", f))
		}
		for _, f := range higherFeatures {
			if !required[f] {
				b.WriteString(fmt.Sprintf("    <feature policy='disable' name='%s'/>\n", f))
			}
		}
	}
	for _, f := range cpu.ExtraFeatures {
		b.WriteString(fmt.Sprintf("    <feature policy='%s' name='%s'/>\n", f.Policy, f.Name))
	}
	b.WriteString("  </cpu>\n")
	return b.String()
}

func buildDomainXML(rec *domainRecord, cpu CPUConfig, node *nodeState) string {
	var b strings.Builder
	domainType := "kvm"
	if rec.Virt == "tcg" {
		domainType = "qemu"
	}
	b.WriteString(fmt.Sprintf("<domain type='%s'>\n", domainType))
	b.WriteString(fmt.Sprintf("  <name>%s</name>\n", rec.Name))
	b.WriteString(fmt.Sprintf("  <description>vvp sandbox %s</description>\n", html.EscapeString(rec.SandboxID)))
	b.WriteString(fmt.Sprintf("  <memory unit='MiB'>%d</memory>\n", rec.MemoryMiB))
	b.WriteString(fmt.Sprintf("  <currentMemory unit='MiB'>%d</currentMemory>\n", rec.MemoryMiB))
	b.WriteString(fmt.Sprintf("  <vcpu placement='static'>%d</vcpu>\n", rec.VCPU))
	if rec.Arch == "arm64" {
		b.WriteString("  <os>\n")
		b.WriteString("    <type arch='aarch64' machine='virt'>hvm</type>\n")
		if node.ARM64Firmware != "" {
			b.WriteString(fmt.Sprintf("    <loader readonly='yes' type='pflash'>%s</loader>\n", node.ARM64Firmware))
			if varsTemplate := strings.Replace(node.ARM64Firmware, "CODE", "VARS", 1); varsTemplate != node.ARM64Firmware {
				b.WriteString(fmt.Sprintf("    <nvram template='%s'>%s-nvram.fd</nvram>\n", varsTemplate, rec.OverlayPath))
			}
		}
		b.WriteString("    <boot dev='hd'/>\n")
		b.WriteString("  </os>\n")
		b.WriteString("  <features><acpi/></features>\n")
	} else {
		b.WriteString("  <os>\n")
		b.WriteString("    <type arch='x86_64' machine='q35'>hvm</type>\n")
		b.WriteString("    <boot dev='hd'/>\n")
		b.WriteString("  </os>\n")
		b.WriteString("  <features><acpi/><apic/></features>\n")
	}
	b.WriteString(cpuXML(cpu, rec.Arch, rec.Virt, node))
	b.WriteString("  <clock offset='utc'/>\n")
	b.WriteString("  <on_poweroff>destroy</on_poweroff>\n  <on_reboot>restart</on_reboot>\n  <on_crash>destroy</on_crash>\n")
	b.WriteString("  <devices>\n")
	if rec.Arch == "arm64" {
		b.WriteString(fmt.Sprintf("    <emulator>%s</emulator>\n", qemuARM64))
	} else {
		b.WriteString(fmt.Sprintf("    <emulator>%s</emulator>\n", qemuX86))
		// Some x86 BIOS images require a firmware video device before switching to serial.
		b.WriteString("    <video><model type='vga'/></video>\n")
	}
	b.WriteString("    <disk type='file' device='disk'>\n")
	b.WriteString("      <driver name='qemu' type='qcow2' discard='unmap'/>\n")
	b.WriteString(fmt.Sprintf("      <source file='%s'/>\n", html.EscapeString(rec.OverlayPath)))
	b.WriteString("      <target dev='vda' bus='virtio'/>\n")
	b.WriteString("    </disk>\n")
	if rec.SeedPath != "" {
		b.WriteString("    <disk type='file' device='disk'>\n")
		b.WriteString("      <driver name='qemu' type='raw'/>\n")
		b.WriteString(fmt.Sprintf("      <source file='%s'/>\n", html.EscapeString(rec.SeedPath)))
		b.WriteString("      <target dev='vdb' bus='virtio'/>\n")
		b.WriteString("      <readonly/>\n")
		b.WriteString("    </disk>\n")
	}
	if rec.DataDiskPath != "" {
		// 数据盘：空白 qcow2，文件系统与挂载点在 Guest 内由 cloud-init 初始化（P4-05）。
		b.WriteString("    <disk type='file' device='disk'>\n")
		b.WriteString("      <driver name='qemu' type='qcow2' discard='unmap'/>\n")
		b.WriteString(fmt.Sprintf("      <source file='%s'/>\n", html.EscapeString(rec.DataDiskPath)))
		b.WriteString("      <target dev='vdc' bus='virtio'/>\n")
		b.WriteString("      <serial>vvp-data</serial>\n")
		b.WriteString("    </disk>\n")
	}
	b.WriteString("    <interface type='network'>\n")
	b.WriteString(fmt.Sprintf("      <source network='%s'/>\n", rec.Network))
	b.WriteString(fmt.Sprintf("      <mac address='%s'/>\n", randomMAC()))
	b.WriteString("      <model type='virtio'/>\n")
	b.WriteString("    </interface>\n")
	if rec.SerialLog != "" {
		b.WriteString("    <serial type='file'>\n")
		b.WriteString(fmt.Sprintf("      <source path='%s'/>\n", html.EscapeString(rec.SerialLog)))
		b.WriteString("      <target port='0'/>\n")
		b.WriteString("    </serial>\n")
	}
	b.WriteString("    <channel type='unix'>\n      <target type='virtio' name='org.qemu.guest_agent.0'/>\n    </channel>\n")
	b.WriteString("    <memballoon model='none'/>\n")
	b.WriteString("    <rng model='virtio'><backend model='random'>/dev/urandom</backend></rng>\n")
	b.WriteString("  </devices>\n</domain>\n")
	return b.String()
}

func buildNetworkXML(rec *domainRecord, node *nodeState) string {
	subnet := fmt.Sprintf("%s.%d", node.Config.SubnetPrefix, rec.SubnetIndex)
	var b strings.Builder
	b.WriteString("<network>\n")
	b.WriteString(fmt.Sprintf("  <name>%s</name>\n", rec.Network))
	b.WriteString("  <forward mode='nat'/>\n")
	b.WriteString(fmt.Sprintf("  <bridge name='%s' stp='off' delay='0'/>\n", rec.Bridge))
	b.WriteString(fmt.Sprintf("  <ip address='%s.1' netmask='255.255.255.0'>\n", subnet))
	b.WriteString(fmt.Sprintf("    <dhcp><range start='%s.10' end='%s.200'/></dhcp>\n", subnet, subnet))
	b.WriteString("  </ip>\n")
	b.WriteString("</network>\n")
	return b.String()
}

func subnetCIDR(rec *domainRecord, node *nodeState) string {
	return fmt.Sprintf("%s.%d.0/24", node.Config.SubnetPrefix, rec.SubnetIndex)
}

func subnetGateway(rec *domainRecord, node *nodeState) string {
	return fmt.Sprintf("%s.%d.1", node.Config.SubnetPrefix, rec.SubnetIndex)
}

// ensureNetwork 创建每实例隔离网络（独立桥 + 独立子网）。
func ensureNetwork(rec *domainRecord, node *nodeState) error {
	xml := buildNetworkXML(rec, node)
	path := filepath.Join(node.Config.StateDir, "net-"+rec.Name+".xml")
	if err := os.WriteFile(path, []byte(xml), 0o600); err != nil {
		return err
	}
	if _, err := virsh(60*time.Second, "net-info", rec.Network); err != nil {
		if _, err := virsh(60*time.Second, "net-define", path); err != nil {
			return err
		}
	}
	if out, err := virsh(60*time.Second, "net-start", rec.Network); err != nil {
		if !strings.Contains(strings.ToLower(out), "already active") {
			return err
		}
	}
	return nil
}

func removeNetwork(rec *domainRecord) error {
	_, _ = virsh(60*time.Second, "net-destroy", rec.Network)
	_, undefineErr := virsh(60*time.Second, "net-undefine", rec.Network)
	networks, err := libvirtNames("net-list")
	if err != nil {
		return err
	}
	if networks[rec.Network] {
		return fmt.Errorf("网络 %s 清理后仍存在: %v", rec.Network, undefineErr)
	}
	return nil
}

func createOverlay(rec *domainRecord, node *nodeState) error {
	base := filepath.Join(node.Config.ImagesDir, rec.BaseImage)
	if _, err := runCmd(120*time.Second, "qemu-img", "create", "-f", "qcow2", "-b", base, "-F", "qcow2", rec.OverlayPath, fmt.Sprintf("%dG", rec.DiskGiB)); err != nil {
		return err
	}
	return nil
}

// createDataDisk 创建空白数据盘（P4-05）；文件系统由 Guest 内 cloud-init 初始化。
func createDataDisk(rec *domainRecord) error {
	if rec.DataDiskPath == "" {
		return nil
	}
	if _, err := runCmd(120*time.Second, "qemu-img", "create", "-f", "qcow2", rec.DataDiskPath, fmt.Sprintf("%dG", rec.DataDiskGiB)); err != nil {
		return err
	}
	return nil
}

func overlayInfo(path string) string {
	out, err := runCmd(30*time.Second, "qemu-img", "info", path)
	if err != nil {
		return ""
	}
	return strings.TrimSpace(out)
}

func startDomain(name string) error {
	_, err := virsh(120*time.Second, "start", name)
	return err
}

func shutdownDomain(name string, graceful bool) error {
	if graceful {
		if _, err := virsh(60*time.Second, "shutdown", name); err == nil {
			for i := 0; i < 60; i++ {
				state, err := domainState(name)
				if err != nil || strings.Contains(strings.ToLower(state), "shut off") {
					return nil
				}
				time.Sleep(time.Second)
			}
		}
	}
	_, err := virsh(120*time.Second, "destroy", name)
	return err
}

func undefineDomain(name string) error {
	_, err := virsh(120*time.Second, "undefine", name, "--nvram", "--managed-save", "--snapshots-metadata")
	if err != nil {
		_, err = virsh(120*time.Second, "undefine", name)
	}
	return err
}
