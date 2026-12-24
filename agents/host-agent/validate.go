package main

import (
	"crypto/sha256"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

// 具名 CPU 基线 -> 需要的 feature 集合。
// 说明：本节点 QEMU 6.2 / libvirt 8.0 未提供 x86-64-vN 具名 model，
// 因此基线通过 mode=custom + 显式 require/disable feature 生成，属于“经过校验的 custom feature 配置”。
// 注意：/proc/cpuinfo 与 QEMU 的 feature 命名不同（sse3/pni、sse4_1/sse4.1），
// 因此分别维护 hostFlagBaselines（宿主能力判定）与 qemuFeatureBaselines（XML 生成）。
var hostFlagBaselines = map[string][]string{
	"x86-64-v2": {
		"sse2", "pni", "ssse3", "sse4_1", "sse4_2", "popcnt", "cx16", "lahf_lm",
	},
	"x86-64-v3": {
		"sse2", "pni", "ssse3", "sse4_1", "sse4_2", "popcnt", "cx16", "lahf_lm",
		"avx", "avx2", "bmi1", "bmi2", "f16c", "fma", "movbe", "xsave", "abm",
	},
	"x86-64-v4": {
		"sse2", "pni", "ssse3", "sse4_1", "sse4_2", "popcnt", "cx16", "lahf_lm",
		"avx", "avx2", "bmi1", "bmi2", "f16c", "fma", "movbe", "xsave", "abm",
		"avx512f", "avx512bw", "avx512cd", "avx512dq", "avx512vl",
	},
}

var qemuFeatureBaselines = map[string][]string{
	"x86-64-v2": {
		"sse2", "pni", "ssse3", "sse4.1", "sse4.2", "popcnt", "cx16", "lahf_lm",
	},
	"x86-64-v3": {
		"sse2", "pni", "ssse3", "sse4.1", "sse4.2", "popcnt", "cx16", "lahf_lm",
		"avx", "avx2", "bmi1", "bmi2", "f16c", "fma", "movbe", "xsave", "abm",
	},
	"x86-64-v4": {
		"sse2", "pni", "ssse3", "sse4.1", "sse4.2", "popcnt", "cx16", "lahf_lm",
		"avx", "avx2", "bmi1", "bmi2", "f16c", "fma", "movbe", "xsave", "abm",
		"avx512f", "avx512bw", "avx512cd", "avx512dq", "avx512vl",
	},
}

// 基线之间需要显式关闭的高阶特性，保证“v2 的 Guest 确实没有 AVX2”。
var higherFeatures = []string{
	"avx", "avx2", "bmi1", "bmi2", "f16c", "fma", "movbe", "xsave", "abm",
	"avx512f", "avx512bw", "avx512cd", "avx512dq", "avx512vl",
}

// 校验基线名称是否登记。
func baselineExists(name string) bool {
	_, ok := qemuFeatureBaselines[name]
	return ok
}

var (
	reDomainName = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{2,45}$`)
	reSandboxID  = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{2,45}$`)
	reOpID       = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_-]{7,80}$`)
	reImageName  = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{2,80}\.(qcow2|img|raw)$`)
	rePkgName    = regexp.MustCompile(`^[a-z0-9][a-z0-9+.-]{0,60}$`)
	reSSHUser    = regexp.MustCompile(`^[a-z][a-z0-9_-]{0,30}$`)
	reHostname   = regexp.MustCompile(`^[a-z][a-z0-9-]{1,40}$`)
	reFeature    = regexp.MustCompile(`^[a-z0-9_]{2,40}$`)
	reSSHKey     = regexp.MustCompile(`^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp256|sk-ssh-ed25519@openssh.com) [A-Za-z0-9+/=]{20,1000}( [^\n]{0,200})?$`)
	reCrypt      = regexp.MustCompile(`^\$[0-9a-z]+\$[A-Za-z0-9./]{8,200}$`)
	reCIDR       = regexp.MustCompile(`^[0-9a-fA-F:.]{3,45}/[0-9]{1,3}$`)
	reMountPoint = regexp.MustCompile(`^/[A-Za-z0-9][A-Za-z0-9._-]{0,40}$`)
)

type validationError struct {
	Field   string
	Message string
}

func (e validationError) Error() string { return e.Field + ": " + e.Message }

func vErr(field, msg string) error { return validationError{Field: field, Message: msg} }

// validateCreate 校验请求；任何未登记的值都拒绝，而不是“尽量修正”。
func validateCreate(req *CreateDomainRequest, node *nodeState) error {
	if !reOpID.MatchString(req.OperationID) {
		return vErr("operation_id", "必须是 8-80 位字母数字/下划线/中划线")
	}
	if !reSandboxID.MatchString(req.SandboxID) {
		return vErr("sandbox_id", "非法沙箱标识")
	}
	if !reDomainName.MatchString(req.Name) {
		return vErr("name", "域名必须是 3-46 位小写字母/数字/中划线，且以字母数字开头")
	}
	if req.Name != "vvp-"+req.SandboxID && !strings.HasPrefix(req.Name, "vvp-") {
		return vErr("name", "域名必须以 vvp- 前缀开头")
	}
	switch req.Arch {
	case "amd64", "arm64":
	default:
		return vErr("arch", "只允许 amd64 或 arm64")
	}
	switch req.Virt {
	case "kvm", "tcg":
	default:
		return vErr("virt", "只允许 kvm 或 tcg")
	}
	if req.Virt == "kvm" && req.Arch != "amd64" && req.Arch != "arm64" {
		return vErr("virt", "不支持的组合")
	}
	if req.Virt == "kvm" && !node.KVMAvailable {
		return vErr("virt", "本节点没有可用的 /dev/kvm，不能使用 kvm")
	}
	if req.Virt == "kvm" && req.Arch != node.HostArch {
		return vErr("virt", "跨架构必须使用 tcg")
	}
	if req.Virt == "tcg" && (!node.Config.TCGIsolated || req.Network.Mode != "isolated" || req.Arch != "arm64") {
		return vErr("virt", "TCG 仅允许在经授权的外层隔离节点上使用独立断网沙箱")
	}
	if req.Virt == "tcg" && req.Arch == "arm64" && !node.ARM64Emulator {
		return vErr("arch", "本节点缺少 qemu-system-aarch64")
	}
	if req.VCPU < 1 || req.VCPU > node.Config.MaxVCPU {
		return vErr("vcpu", fmt.Sprintf("必须在 1-%d 之间", node.Config.MaxVCPU))
	}
	if req.MemoryMiB < 512 || req.MemoryMiB > node.Config.MaxMemoryMiB {
		return vErr("memory_mib", fmt.Sprintf("必须在 512-%d 之间", node.Config.MaxMemoryMiB))
	}
	if req.DiskGiB < 5 || req.DiskGiB > node.Config.MaxDiskGiB {
		return vErr("disk_gib", fmt.Sprintf("必须在 5-%d 之间", node.Config.MaxDiskGiB))
	}
	if req.Virt == "tcg" && req.Arch == "arm64" && node.ARM64Firmware == "" {
		return vErr("arch", "缺少 ARM64 UEFI 固件，无法启动 tcg arm64 Guest")
	}
	if !reImageName.MatchString(req.BaseImage) {
		return vErr("base_image", "基础镜像必须来自登记镜像目录（仅文件名，不含路径）")
	}
	if !node.HasImage(req.BaseImage) {
		return vErr("base_image", "基础镜像未在镜像目录登记: "+req.BaseImage)
	}
	if want := req.Metadata["base_sha256"]; want != "" {
		info, err := os.Lstat(filepath.Join(node.Config.ImagesDir, req.BaseImage))
		if err != nil || !info.Mode().IsRegular() {
			return vErr("base_image", "必须为已登记的普通文件")
		}
		f, err := os.Open(filepath.Join(node.Config.ImagesDir, req.BaseImage))
		if err != nil {
			return vErr("base_image", "无法读取镜像")
		}
		defer f.Close()
		digest := sha256.New()
		if _, err = io.Copy(digest, f); err != nil || fmt.Sprintf("%x", digest.Sum(nil)) != want {
			return vErr("base_image", "基础镜像校验与登记 SHA-256 不符")
		}
	}
	if guess := guessArchFromName(req.BaseImage); guess != "" && guess != req.Arch {
		return vErr("base_image", "镜像架构与请求架构不一致: "+guess)
	}
	if err := node.ValidateImageFile(req.BaseImage); err != nil {
		return vErr("base_image", err.Error())
	}
	if err := validateCPU(&req.CPU, req.Arch, req.Virt, node); err != nil {
		return err
	}
	if err := validateCloudInit(&req.CloudInit); err != nil {
		return err
	}
	if err := validateNetwork(&req.Network); err != nil {
		return err
	}
	if err := validateEnvironment(req, node); err != nil {
		return err
	}
	if len(req.Relays) > node.Config.MaxRelaysPerDomain {
		return vErr("relays", fmt.Sprintf("每个沙箱最多 %d 个预览 relay", node.Config.MaxRelaysPerDomain))
	}
	seen := map[int]bool{}
	for _, r := range req.Relays {
		if !inRange(r.HostPort, node.Config.RelayPortStart, node.Config.RelayPortEnd) {
			return vErr("relays", fmt.Sprintf("宿主端口必须在 relay 池 %d-%d 内", node.Config.RelayPortStart, node.Config.RelayPortEnd))
		}
		if r.GuestPort < 1 || r.GuestPort > 65535 {
			return vErr("relays", "Guest 端口非法")
		}
		if seen[r.HostPort] {
			return vErr("relays", "宿主端口重复")
		}
		seen[r.HostPort] = true
	}
	for k, v := range req.Metadata {
		if len(k) > 40 || len(v) > 200 {
			return vErr("metadata", "元数据键值过长")
		}
	}
	return nil
}

func validateCPU(cpu *CPUConfig, arch, virt string, node *nodeState) error {
	if arch == "arm64" {
		if cpu.Mode == "" {
			cpu.Mode = "model"
		}
		if cpu.Mode == "model" {
			if cpu.Model == "" {
				cpu.Model = "cortex-a72"
			}
			if !node.ARM64Models[cpu.Model] {
				return vErr("cpu.model", "未登记的 ARM64 model: "+cpu.Model)
			}
		} else {
			return vErr("cpu.mode", "ARM64 只支持 model 模式")
		}
		return nil
	}
	switch cpu.Mode {
	case "model":
		if cpu.Model == "" {
			return vErr("cpu.model", "mode=model 时必须提供 model")
		}
		if node.CPUNamedModels[cpu.Model] == false {
			return vErr("cpu.model", "未登记的 x86_64 具名 model: "+cpu.Model)
		}
	case "baseline":
		if !baselineExists(cpu.Baseline) {
			return vErr("cpu.baseline", "支持的基线只有 x86-64-v2/x86-64-v3/x86-64-v4")
		}
		if !node.BaselineSupported(cpu.Baseline) {
			return vErr("cpu.baseline", "本节点物理 CPU 缺少该基线所需的特性: "+strings.Join(node.MissingBaselineFeatures(cpu.Baseline), ","))
		}
	default:
		return vErr("cpu.mode", "只允许 model 或 baseline")
	}
	if len(cpu.ExtraFeatures) > 10 {
		return vErr("cpu.extra_features", "最多 10 条覆盖")
	}
	for _, f := range cpu.ExtraFeatures {
		if !reFeature.MatchString(f.Name) {
			return vErr("cpu.extra_features", "非法 feature 名称")
		}
		switch f.Policy {
		case "require", "disable", "optional", "forbid":
		default:
			return vErr("cpu.extra_features", "policy 只允许 require/disable/optional/forbid")
		}
		if !node.CPUFeatures[f.Name] {
			return vErr("cpu.extra_features", "QEMU/宿主未提供该 CPU feature: "+f.Name)
		}
	}
	return nil
}

func validateCloudInit(ci *CloudInitConfig) error {
	if !reHostname.MatchString(ci.Hostname) {
		return vErr("cloud_init.hostname", "非法主机名")
	}
	if ci.User == "" {
		ci.User = "vvp"
	}
	if !reSSHUser.MatchString(ci.User) {
		return vErr("cloud_init.user", "非法用户名")
	}
	if ci.User == "root" {
		return vErr("cloud_init.user", "不允许以 root 直接登录，请使用 sudo 用户")
	}
	if !reSSHKey.MatchString(strings.TrimSpace(ci.SSHAuthorizedKey)) {
		return vErr("cloud_init.ssh_authorized_key", "只接受 OpenSSH 公钥（不得包含私钥或命令）")
	}
	if strings.Contains(ci.SSHAuthorizedKey, "PRIVATE KEY") || strings.ContainsAny(ci.SSHAuthorizedKey, "\n\r") {
		return vErr("cloud_init.ssh_authorized_key", "公钥中包含非法内容")
	}
	if len(ci.Packages) > 20 {
		return vErr("cloud_init.packages", "最多 20 个包")
	}
	for _, p := range ci.Packages {
		if !rePkgName.MatchString(p) {
			return vErr("cloud_init.packages", "非法包名: "+p)
		}
	}
	if ci.PasswordHash != "" && !reCrypt.MatchString(ci.PasswordHash) {
		return vErr("cloud_init.password_hash", "只接受 crypt(3) 哈希，不接受明文密码")
	}
	return nil
}

func validateNetwork(n *NetworkConfig) error {
	if n.Mode == "" {
		n.Mode = "isolated"
	}
	switch n.Mode {
	case "isolated", "allowlist":
	default:
		return vErr("network.mode", "只允许 isolated 或 allowlist")
	}
	if n.Mode == "isolated" && len(n.Egress) > 0 {
		return vErr("network.egress", "isolated 模式不允许配置出站放行；如需放行请使用 allowlist")
	}
	if len(n.Egress) > 20 {
		return vErr("network.egress", "最多 20 条出站规则")
	}
	for _, r := range n.Egress {
		if !reCIDR.MatchString(r.CIDR) {
			return vErr("network.egress", "CIDR 格式非法: "+r.CIDR)
		}
		if len(r.Ports) > 12 {
			return vErr("network.egress", "单条规则最多 12 个端口")
		}
		for _, p := range r.Ports {
			if p < 1 || p > 65535 {
				return vErr("network.egress", "端口非法")
			}
		}
	}
	return nil
}

// validateEnvironment 校验 P4-05 的环境配置参数（数据盘文件系统、安全策略）。
// 只接受已实现的枚举值，避免把未验证的能力“声明”成已支持。
func validateEnvironment(req *CreateDomainRequest, node *nodeState) error {
	if req.DataDisk != nil {
		d := req.DataDisk
		switch d.FSType {
		case "ext4", "xfs":
		default:
			return vErr("data_disk.fs_type", "只允许 ext4 或 xfs")
		}
		if d.GiB < 1 || d.GiB > 100 {
			return vErr("data_disk.gib", "必须在 1-100 之间")
		}
		if req.DiskGiB+d.GiB > node.Config.MaxDiskGiB {
			return vErr("data_disk.gib", fmt.Sprintf("系统盘 + 数据盘不得超过节点上限 %d GiB", node.Config.MaxDiskGiB))
		}
		if !reMountPoint.MatchString(d.MountPoint) {
			return vErr("data_disk.mount_point", "必须是单层绝对路径（如 /data）")
		}
		for _, reserved := range []string{
			"/", "/boot", "/etc", "/usr", "/bin", "/sbin", "/lib", "/proc", "/sys",
			"/dev", "/var", "/home", "/root", "/opt", "/srv", "/run", "/tmp",
		} {
			if d.MountPoint == reserved {
				return vErr("data_disk.mount_point", "不能使用系统保留路径: "+reserved)
			}
		}
	}
	if req.Security != nil {
		switch req.Security.SELinuxMode {
		case "", "enforcing", "permissive", "disabled":
		default:
			return vErr("security.selinux_mode", "只允许 enforcing/permissive/disabled 或留空")
		}
		switch req.Security.AppArmor {
		case "", "enabled", "disabled":
		default:
			return vErr("security.apparmor", "只允许 enabled/disabled 或留空")
		}
	}
	return nil
}

func inRange(v, lo, hi int) bool { return v >= lo && v <= hi }

func guessArchFromName(name string) string {
	lower := strings.ToLower(name)
	switch {
	case strings.Contains(lower, "arm64"), strings.Contains(lower, "aarch64"):
		return "arm64"
	case strings.Contains(lower, "amd64"), strings.Contains(lower, "x86_64"):
		return "amd64"
	}
	return ""
}
