package main

import (
	"bufio"
	"context"
	"crypto/sha256"
	"fmt"
	"net"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
)

type Options struct {
	Mode         string
	Alias        string
	AuthorizedBy string
	Targets      []string
	Declared     []string
	PathProbe    []string
	Deep         bool
}

func normArch(goarch string) string {
	switch goarch {
	case "amd64":
		return "x86_64"
	case "arm64":
		return "aarch64"
	case "386":
		return "i386"
	case "loong64":
		return "loongarch64"
	default:
		return goarch
	}
}

func readFileLimited(path string, limit int64) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	buf := make([]byte, limit)
	n, err := f.Read(buf)
	if err != nil && n == 0 {
		return "", err
	}
	return string(buf[:n]), nil
}

func runCmd(timeout time.Duration, name string, args ...string) (string, string, int, error) {
	if _, err := exec.LookPath(name); err != nil {
		return "", "", -1, err
	}
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, name, args...)
	var out, errBuf strings.Builder
	cmd.Stdout = &out
	cmd.Stderr = &errBuf
	err := cmd.Run()
	code := 0
	if err != nil {
		if exitErr, ok := err.(*exec.ExitError); ok {
			code = exitErr.ExitCode()
		} else {
			code = -1
		}
	}
	return out.String(), errBuf.String(), code, err
}

func hasPermissionDenied(text string) bool {
	lower := strings.ToLower(text)
	return strings.Contains(lower, "permission denied") || strings.Contains(lower, "operation not permitted") || strings.Contains(lower, "access denied")
}

func parseOSRelease(content string) map[string]string {
	values := map[string]string{}
	for _, line := range strings.Split(content, "\n") {
		line = strings.TrimSpace(line)
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		parts := strings.SplitN(line, "=", 2)
		if len(parts) != 2 {
			continue
		}
		value := strings.Trim(strings.TrimSpace(parts[1]), `"'`)
		values[parts[0]] = value
	}
	return values
}

func collectOS(b *Builder, warnings *[]string) (map[string]string, string) {
	release, err := readFileLimited("/etc/os-release", 32*1024)
	values := map[string]string{}
	if err != nil {
		values["NAME"] = "unknown"
		b.Missing("os.name", StatusNoPermission, "/etc/os-release", err.Error())
	} else {
		values = parseOSRelease(release)
		b.OK("os.name", values["NAME"], "string", "", "/etc/os-release")
		if id, ok := values["ID"]; ok {
			b.OK("os.id", id, "string", "", "/etc/os-release")
		} else {
			b.Missing("os.id", StatusNotCollected, "/etc/os-release", "缺少 ID 字段")
		}
		if v, ok := values["VERSION_ID"]; ok {
			b.OK("os.version_id", v, "version", "", "/etc/os-release")
		}
		b.OK("os.pretty_name", values["PRETTY_NAME"], "string", "", "/etc/os-release")
		if v, ok := values["VERSION"]; ok {
			b.OK("os.version", v, "string", "", "/etc/os-release")
		}
	}

	var uts syscall.Utsname
	kernel, machine := "", ""
	if err := syscall.Uname(&uts); err == nil {
		kernel = utsToString(uts.Release[:])
		machine = utsToString(uts.Machine[:])
	}
	if kernel != "" {
		b.OK("os.kernel_release", kernel, "string", "", "uname -r")
		values["KERNEL"] = kernel
	}
	if procVersion, err := readFileLimited("/proc/version", 4096); err == nil {
		b.OK("os.kernel_version", strings.TrimSpace(procVersion), "string", "", "/proc/version")
	}

	// 包管理器：按可执行文件存在性判断，不执行安装动作
	pm := []string{}
	for _, candidate := range []struct{ bin, label string }{
		{"/usr/bin/dpkg", "dpkg"}, {"/usr/bin/apt", "apt"}, {"/usr/bin/rpm", "rpm"},
		{"/usr/bin/dnf", "dnf"}, {"/usr/bin/yum", "yum"}, {"/usr/bin/zypper", "zypper"}, {"/usr/bin/pacman", "pacman"},
	} {
		if _, err := os.Stat(candidate.bin); err == nil {
			pm = append(pm, candidate.label)
		}
	}
	if len(pm) > 0 {
		b.OK("os.package_manager", strings.Join(pm, "/"), "string", "", "包管理器可执行文件")
	} else {
		b.Missing("os.package_manager", StatusNotPresent, "包管理器可执行文件", "未检测到 rpm/dpkg 等")
	}

	if _, err := os.Stat("/run/systemd/system"); err == nil {
		out, _, code, _ := runCmd(3*time.Second, "systemctl", "--version")
		if code == 0 {
			fields := strings.Fields(out)
			if len(fields) > 1 {
				b.OK("os.systemd", fields[1], "string", "", "systemctl --version")
			}
		} else {
			b.OK("os.systemd", "present", "string", "", "/run/systemd/system")
		}
	} else {
		b.Missing("os.systemd", StatusNotPresent, "/run/systemd/system", "")
	}

	// cgroup 模式
	var st syscall.Statfs_t
	if err := syscall.Statfs("/sys/fs/cgroup", &st); err == nil {
		switch st.Type {
		case 0x63677270: // cgroup2fs
			b.OK("os.cgroup_mode", "v2", "string", "", "statfs /sys/fs/cgroup")
		case 0x27e0eb: // tmpfs
			if _, err := os.Stat("/sys/fs/cgroup/unified"); err == nil {
				b.OK("os.cgroup_mode", "hybrid", "string", "", "statfs /sys/fs/cgroup")
			} else {
				b.OK("os.cgroup_mode", "v1", "string", "", "statfs /sys/fs/cgroup")
			}
		default:
			b.Missing("os.cgroup_mode", StatusError, "statfs /sys/fs/cgroup", fmt.Sprintf("未知 fs type %x", st.Type))
		}
	}

	// namespace 支持
	nsDir, err := os.ReadDir("/proc/self/ns")
	if err == nil {
		names := []string{}
		for _, entry := range nsDir {
			names = append(names, entry.Name())
		}
		sort.Strings(names)
		b.OK("os.namespaces", names, "array", "", "/proc/self/ns")
	}

	// 关键内核能力（文件系统/特性）
	caps := map[string]any{}
	if filesystems, err := readFileLimited("/proc/filesystems", 32*1024); err == nil {
		caps["overlayfs"] = strings.Contains(filesystems, "overlay")
		caps["xfs"] = strings.Contains(filesystems, "xfs")
		caps["ext4"] = strings.Contains(filesystems, "ext4")
		caps["nfs"] = strings.Contains(filesystems, "nfs")
	}
	if v, err := readFileLimited("/proc/sys/kernel/unprivileged_userns_clone", 64); err == nil {
		caps["unprivileged_userns_clone"] = strings.TrimSpace(v)
	}
	if v, err := readFileLimited("/proc/sys/user/max_user_namespaces", 64); err == nil {
		caps["max_user_namespaces"] = strings.TrimSpace(v)
	}
	if len(caps) > 0 {
		b.OK("os.kernel_capabilities", caps, "object", "", "/proc/filesystems, /proc/sys")
	}

	// 关键模块（白名单，避免泄露完整模块清单）
	whitelist := map[string]bool{"overlay": true, "br_netfilter": true, "nf_conntrack": true, "vxlan": true, "ip_tables": true, "nfs": true, "xfs": true, "ext4": true, "kvm": true, "kvm_intel": true, "kvm_amd": true}
	if modules, err := readFileLimited("/proc/modules", 4*1024*1024); err == nil {
		loaded := map[string]bool{}
		for _, line := range strings.Split(modules, "\n") {
			fields := strings.Fields(line)
			if len(fields) > 0 {
				loaded[fields[0]] = true
			}
		}
		list := []map[string]any{}
		keys := make([]string, 0, len(whitelist))
		for name := range whitelist {
			keys = append(keys, name)
		}
		sort.Strings(keys)
		for _, name := range keys {
			list = append(list, map[string]any{"name": name, "loaded": loaded[name]})
		}
		b.OK("os.kernel_modules", list, "array", "", "/proc/modules")
	}

	if uptime, err := readFileLimited("/proc/uptime", 128); err == nil {
		fields := strings.Fields(uptime)
		if len(fields) > 0 {
			if v, err := strconv.ParseFloat(fields[0], 64); err == nil {
				b.OK("os.uptime_seconds", int64(v), "integer", "s", "/proc/uptime")
			}
		}
	}

	osName, osVersion := values["NAME"], values["VERSION_ID"]
	if osVersion == "" {
		osVersion = values["VERSION"]
	}
	return values, machine + "|" + osName + "|" + osVersion
}

func utsToString(bytes []int8) string {
	out := make([]byte, 0, len(bytes))
	for _, c := range bytes {
		if c == 0 {
			break
		}
		out = append(out, byte(c))
	}
	return string(out)
}

func collectCPU(b *Builder, warnings *[]string) []string {
	content, err := readFileLimited("/proc/cpuinfo", 8*1024*1024)
	if err != nil {
		b.Missing("cpu.flags", StatusNoPermission, "/proc/cpuinfo", err.Error())
		b.Missing("cpu.model", StatusNoPermission, "/proc/cpuinfo", err.Error())
		return nil
	}
	lines := strings.Split(content, "\n")
	vendor, model, flags, hwcap := "", "", []string{}, []string{}
	processors := 0
	coreIDs := map[string]bool{}
	for _, line := range lines {
		parts := strings.SplitN(line, ":", 2)
		if len(parts) != 2 {
			if strings.HasPrefix(strings.TrimSpace(line), "processor") {
				processors++
			}
			continue
		}
		key := strings.TrimSpace(parts[0])
		value := strings.TrimSpace(parts[1])
		switch key {
		case "processor":
			processors++
		case "vendor_id", "CPU implementer":
			if vendor == "" {
				vendor = value
			}
		case "model name", "Processor", "CPU part":
			if model == "" {
				model = value
			}
		case "flags", "Features":
			if len(flags) == 0 {
				fields := strings.Fields(strings.ToLower(value))
				if normArch(runtime.GOARCH) == "aarch64" {
					hwcap = fields
				} else {
					flags = fields
				}
			}
		case "core id":
			coreIDs[value] = true
		}
	}
	if processors == 0 {
		processors = runtime.NumCPU()
	}
	b.OK("cpu.arch", normArch(runtime.GOARCH), "string", "", "runtime.GOARCH/uname")
	if vendor != "" {
		b.OK("cpu.vendor", vendor, "string", "", "/proc/cpuinfo")
	}
	if model != "" {
		b.OK("cpu.model", model, "string", "", "/proc/cpuinfo")
	}
	b.OK("cpu.logical_count", processors, "integer", "count", "/proc/cpuinfo")
	if len(coreIDs) > 0 {
		b.OK("cpu.physical_count", len(coreIDs), "integer", "count", "/proc/cpuinfo core id")
	}
	if len(flags) > 0 {
		b.OK("cpu.flags", flags, "array", "", "/proc/cpuinfo")
	} else if normArch(runtime.GOARCH) == "x86_64" {
		b.Missing("cpu.flags", StatusNotCollected, "/proc/cpuinfo", "缺少 flags 字段")
	}
	if len(hwcap) > 0 {
		b.OK("cpu.hwcap", hwcap, "array", "", "/proc/cpuinfo Features")
	}
	topology := map[string]any{}
	if sockets, err := os.ReadDir("/sys/devices/system/cpu"); err == nil {
		seen := map[string]bool{}
		for _, entry := range sockets {
			if !strings.HasPrefix(entry.Name(), "cpu") || entry.Name() == "cpufreq" {
				continue
			}
			if data, err := readFileLimited("/sys/devices/system/cpu/"+entry.Name()+"/topology/physical_package_id", 32); err == nil {
				seen[strings.TrimSpace(data)] = true
			}
		}
		if len(seen) > 0 {
			topology["sockets"] = len(seen)
		}
	}
	if _, err := os.Stat("/proc/sys/kernel/osrelease"); err == nil && topology != nil {
		if threads, err := readFileLimited("/sys/devices/system/cpu/cpu0/topology/thread_siblings_list", 128); err == nil {
			if strings.Contains(threads, ",") || strings.Contains(threads, "-") {
				topology["threads_per_core"] = 2
			} else {
				topology["threads_per_core"] = 1
			}
		}
	}
	if len(topology) > 0 {
		b.OK("cpu.topology", topology, "object", "", "/sys/devices/system/cpu")
	}

	virt := map[string]any{}
	if len(flags) > 0 {
		for _, key := range []string{"vmx", "svm", "hypervisor"} {
			for _, flag := range flags {
				if flag == key {
					virt[key] = true
				}
			}
		}
	}
	if len(collectHints("/proc/cpuinfo")) > 0 {
		virt["hints"] = collectHints("/proc/cpuinfo")
	}
	if len(virt) > 0 {
		b.OK("cpu.virtualization", virt, "object", "", "/proc/cpuinfo")
	}

	// 内存
	if meminfo, err := readFileLimited("/proc/meminfo", 64*1024); err == nil {
		values := map[string]int64{}
		scanner := bufio.NewScanner(strings.NewReader(meminfo))
		for scanner.Scan() {
			fields := strings.Fields(scanner.Text())
			if len(fields) >= 2 {
				key := strings.TrimSuffix(fields[0], ":")
				if v, err := strconv.ParseInt(fields[1], 10, 64); err == nil {
					values[key] = v
				}
			}
		}
		if v, ok := values["MemTotal"]; ok {
			b.OK("mem.total_kb", v, "integer", "KiB", "/proc/meminfo")
		}
		if v, ok := values["MemAvailable"]; ok {
			b.OK("mem.available_kb", v, "integer", "KiB", "/proc/meminfo")
		}
		if v, ok := values["SwapTotal"]; ok {
			b.OK("mem.swap_total_kb", v, "integer", "KiB", "/proc/meminfo")
		}
	}
	return flags
}

// collectHints 读取虚拟化提示（容器内 hypervisor 标识）
func collectHints(path string) []string {
	content, err := readFileLimited(path, 2*1024*1024)
	if err != nil {
		return nil
	}
	hints := []string{}
	for _, key := range []string{"hypervisor", "kvm", "microsoft", "docker", "qemu"} {
		if strings.Contains(strings.ToLower(content), key) {
			hints = append(hints, key)
		}
	}
	return hints
}

var (
	glibcRe    = regexp.MustCompile(`GNU C Library[^\n]*release version ([0-9]+\.[0-9]+)`)
	glibcSymRe = regexp.MustCompile(`GLIBC_([0-9]+\.[0-9]+)`)
	glibcxxRe  = regexp.MustCompile(`GLIBCXX_([0-9]+\.[0-9]+\.[0-9]+)`)
	opensslRe  = regexp.MustCompile(`OpenSSL ([0-9]+\.[0-9]+\.[0-9]+[a-z]?)`)
)

func highest(re *regexp.Regexp, content string) string {
	best := ""
	bestParts := []int{}
	for _, match := range re.FindAllStringSubmatch(content, -1) {
		if len(match) < 2 {
			continue
		}
		parts := []int{}
		for _, p := range strings.Split(match[1], ".") {
			v, _ := strconv.Atoi(p)
			parts = append(parts, v)
		}
		if compareIntSlices(parts, bestParts) > 0 {
			best, bestParts = match[1], parts
		}
	}
	return best
}

func compareIntSlices(a, b []int) int {
	for i := 0; i < len(a) || i < len(b); i++ {
		var x, y int
		if i < len(a) {
			x = a[i]
		}
		if i < len(b) {
			y = b[i]
		}
		if x != y {
			if x > y {
				return 1
			}
			return -1
		}
	}
	return 0
}

func scanBinary(path string) (string, bool) {
	f, err := os.Open(path)
	if err != nil {
		return "", false
	}
	defer f.Close()
	buf := make([]byte, 32*1024*1024)
	n, _ := f.Read(buf)
	if n <= 0 {
		return "", false
	}
	return string(buf[:n]), true
}

func collectLibs(b *Builder, warnings *[]string) {
	arch := normArch(runtime.GOARCH)
	libcCandidates := []string{
		"/lib/x86_64-linux-gnu/libc.so.6", "/lib64/libc.so.6", "/lib/libc.so.6", "/usr/lib64/libc.so.6",
	}
	if arch == "aarch64" {
		libcCandidates = []string{"/lib/aarch64-linux-gnu/libc.so.6", "/lib64/libc.so.6", "/lib/libc.so.6", "/usr/lib64/libc.so.6"}
	}
	found := false
	for _, candidate := range libcCandidates {
		if content, ok := scanBinary(candidate); ok {
			if v := highest(glibcSymRe, content); v != "" {
				b.OK("lib.glibc", v, "version", "", candidate+" 符号版本")
				found = true
				break
			}
			if m := glibcRe.FindStringSubmatch(content); len(m) > 1 {
				b.OK("lib.glibc", m[1], "version", "", candidate)
				found = true
				break
			}
		}
	}
	if !found {
		if out, _, code, _ := runCmd(3*time.Second, "getconf", "GNU_LIBC_VERSION"); code == 0 {
			fields := strings.Fields(out)
			if len(fields) > 1 {
				b.OK("lib.glibc", fields[1], "version", "", "getconf GNU_LIBC_VERSION")
				found = true
			}
		}
	}
	if !found {
		b.Missing("lib.glibc", StatusNotSupported, "libc.so.6", "未找到 glibc 版本证据")
	}

	muslCandidates, _ := filepath.Glob("/lib/ld-musl-*.so.1")
	if len(muslCandidates) > 0 {
		b.OK("lib.musl", "present", "version", "", muslCandidates[0])
	} else {
		b.Missing("lib.musl", StatusNotPresent, "ld-musl", "")
	}

	libstdcxx := []string{"/usr/lib/x86_64-linux-gnu/libstdc++.so.6", "/usr/lib64/libstdc++.so.6", "/usr/lib/aarch64-linux-gnu/libstdc++.so.6"}
	verFound := false
	for _, candidate := range libstdcxx {
		if content, ok := scanBinary(candidate); ok {
			if v := highest(glibcxxRe, content); v != "" {
				b.OK("lib.libstdcpp", v, "version", "", candidate+" 符号版本")
				verFound = true
				break
			}
		}
	}
	if !verFound {
		b.Missing("lib.libstdcpp", StatusNotPresent, "libstdc++.so.6", "未找到或无法读取")
	}

	opensslFound := false
	for _, candidate := range []string{"/usr/lib/x86_64-linux-gnu/libssl.so.3", "/usr/lib64/libssl.so.3", "/usr/lib/x86_64-linux-gnu/libssl.so.1.1", "/lib64/libssl.so.3"} {
		if content, ok := scanBinary(candidate); ok {
			if m := opensslRe.FindStringSubmatch(content); len(m) > 1 {
				b.OK("lib.openssl", m[1], "version", "", candidate)
				opensslFound = true
				break
			}
		}
	}
	if !opensslFound {
		if out, _, code, _ := runCmd(3*time.Second, "openssl", "version"); code == 0 {
			if m := opensslRe.FindStringSubmatch(out); len(m) > 1 {
				b.OK("lib.openssl", m[1], "version", "", "openssl version")
				opensslFound = true
			}
		}
	}
	if !opensslFound {
		b.Missing("lib.openssl", StatusNotSupported, "libssl", "未找到 OpenSSL ABI 证据")
	}

	linker := ""
	for _, candidate := range []string{"/lib64/ld-linux-x86-64.so.2", "/lib/ld-linux-aarch64.so.1", "/lib64/ld-linux-aarch64.so.1", "/lib/ld-musl-x86_64.so.1"} {
		if _, err := os.Stat(candidate); err == nil {
			linker = candidate
			break
		}
	}
	if linker != "" {
		b.OK("lib.dynamic_linker", linker, "string", "", "文件存在性")
	} else {
		b.Missing("lib.dynamic_linker", StatusNotPresent, "ld-linux", "")
	}

	for _, rt := range []struct {
		name, bin string
		args      []string
	}{
		{"lib.runtime.python3", "python3", []string{"-V"}},
		{"lib.runtime.java", "java", []string{"-version"}},
		{"lib.runtime.node", "node", []string{"-v"}},
	} {
		if _, err := exec.LookPath(rt.bin); err != nil {
			b.Missing(rt.name, StatusNotPresent, rt.bin, "")
			continue
		}
		out, errText, code, _ := runCmd(4*time.Second, rt.bin, rt.args...)
		text := strings.TrimSpace(out + " " + errText)
		if code == 0 && text != "" {
			token := strings.Fields(text)
			version := ""
			for _, item := range token {
				if regexp.MustCompile(`^[0-9]+(\.[0-9]+)+`).MatchString(item) {
					version = strings.TrimPrefix(item, "v")
					break
				}
			}
			if version != "" {
				b.OK(rt.name, version, "version", "", rt.bin)
			} else {
				b.Missing(rt.name, StatusError, rt.bin, "无法解析版本输出")
			}
		} else if hasPermissionDenied(text) {
			b.Missing(rt.name, StatusNoPermission, rt.bin, text)
		} else {
			b.Missing(rt.name, StatusNotSupported, rt.bin, text)
		}
	}
}

func collectContainer(b *Builder, warnings *[]string) {
	dockerPath, dockerErr := exec.LookPath("docker")
	if dockerErr != nil {
		b.OK("container.docker.present", false, "boolean", "", "command -v docker")
		b.Missing("container.docker.version", StatusNotPresent, "docker", "未安装 docker")
	} else {
		b.OK("container.docker.present", true, "boolean", "", dockerPath)
		out, errText, code, _ := runCmd(8*time.Second, "docker", "version", "--format", "{{.Server.Version}}")
		if code == 0 {
			b.OK("container.docker.version", strings.TrimSpace(out), "version", "", "docker version")
			outAPI, _, codeAPI, _ := runCmd(8*time.Second, "docker", "version", "--format", "{{.Server.APIVersion}}")
			if codeAPI == 0 {
				b.OK("container.docker.api_version", strings.TrimSpace(outAPI), "string", "", "docker version")
			}
			outInfo, errInfo, codeInfo, _ := runCmd(8*time.Second, "docker", "info", "--format", "{{.Driver}}|{{.DockerRootDir}}|{{.CgroupDriver}}|{{.CgroupVersion}}")
			if codeInfo == 0 {
				parts := strings.Split(strings.TrimSpace(outInfo), "|")
				if len(parts) >= 3 {
					b.OK("container.docker.storage_driver", parts[0], "string", "", "docker info")
					b.OK("container.docker.root_dir", parts[1], "string", "", "docker info")
					b.OK("container.docker.cgroup_driver", parts[2], "string", "", "docker info")
				}
			} else if hasPermissionDenied(errInfo) {
				b.Missing("container.docker.storage_driver", StatusNoPermission, "docker info", errInfo)
			}
			if _, _, codeCompose, _ := runCmd(8*time.Second, "docker", "compose", "version", "--short"); codeCompose == 0 {
				outCompose, _, _, _ := runCmd(8*time.Second, "docker", "compose", "version", "--short")
				b.OK("container.docker.compose_version", strings.TrimSpace(outCompose), "version", "", "docker compose version")
			} else if outCompose2, _, code2, _ := runCmd(8*time.Second, "docker-compose", "--version"); code2 == 0 {
				fields := strings.Fields(outCompose2)
				b.OK("container.docker.compose_version", fields[len(fields)-1], "version", "", "docker-compose --version")
			} else {
				b.Missing("container.docker.compose_version", StatusNotPresent, "docker compose", "")
			}
			// 安全设置
			sec := map[string]any{}
			if outSec, _, codeSec, _ := runCmd(8*time.Second, "docker", "info", "--format", "{{json .SecurityOptions}}"); codeSec == 0 {
				sec["security_options"] = strings.TrimSpace(outSec)
			}
			if len(sec) > 0 {
				b.OK("container.docker.security", sec, "object", "", "docker info")
			}
		} else if hasPermissionDenied(errText) {
			b.Missing("container.docker.version", StatusNoPermission, "docker version", errText)
		} else {
			b.Missing("container.docker.version", StatusError, "docker version", errText)
			*warnings = append(*warnings, "docker CLI 存在但无法连接 daemon")
		}
	}

	for _, item := range []struct{ key, bin string }{
		{"container.containerd.version", "containerd"},
		{"container.runc.version", "runc"},
	} {
		if _, err := exec.LookPath(item.bin); err != nil {
			b.Missing(item.key, StatusNotPresent, item.bin, "")
			continue
		}
		out, errText, code, _ := runCmd(5*time.Second, item.bin, "--version")
		if code == 0 {
			version := ""
			for _, field := range strings.Fields(out) {
				field = strings.TrimPrefix(field, "v")
				if regexp.MustCompile(`^[0-9]+\.[0-9]+\.[0-9]+`).MatchString(field) {
					version = field
					break
				}
			}
			if version != "" {
				b.OK(item.key, version, "version", "", item.bin+" --version")
			} else {
				b.Missing(item.key, StatusError, item.bin, "无法解析版本")
			}
		} else if hasPermissionDenied(errText) {
			b.Missing(item.key, StatusNoPermission, item.bin, errText)
		} else {
			b.Missing(item.key, StatusError, item.bin, errText)
		}
	}
}

type mountEntry struct {
	MountPoint string
	FSType     string
	Options    []string
}

func readMounts() []mountEntry {
	content, err := readFileLimited("/proc/mounts", 2*1024*1024)
	if err != nil {
		return nil
	}
	entries := []mountEntry{}
	for _, line := range strings.Split(content, "\n") {
		fields := strings.Fields(line)
		if len(fields) < 4 {
			continue
		}
		entries = append(entries, mountEntry{
			MountPoint: strings.ReplaceAll(fields[1], `\040`, " "),
			FSType:     fields[2],
			Options:    strings.Split(fields[3], ","),
		})
	}
	return entries
}

func mountFor(path string, mounts []mountEntry) (mountEntry, bool) {
	best := mountEntry{}
	found := false
	for _, entry := range mounts {
		if path == entry.MountPoint || strings.HasPrefix(path, strings.TrimSuffix(entry.MountPoint, "/")+"/") || entry.MountPoint == "/" {
			if !found || len(entry.MountPoint) > len(best.MountPoint) {
				best = entry
				found = true
			}
		}
	}
	return best, found
}

func collectStorage(b *Builder, paths []string) {
	mounts := readMounts()
	// --paths adds application paths without removing baseline measurements.
	all := []string{"/", "/tmp", "/var", "/dev/shm"}
	if _, err := os.Stat("/var/lib/docker"); err == nil {
		all = append(all, "/var/lib/docker")
	}
	seen := make(map[string]bool)
	for _, path := range append(all, paths...) {
		clean := filepath.Clean(path)
		if !filepath.IsAbs(clean) || seen[clean] {
			continue
		}
		seen[clean] = true
		var st syscall.Statfs_t
		if err := syscall.Statfs(clean, &st); err != nil {
			b.Missing("storage.path."+clean+".fs", StatusError, clean, err.Error())
			continue
		}
		entry, ok := mountFor(clean, mounts)
		if ok {
			b.OK("storage.path."+clean+".fs", entry.FSType, "string", "", "/proc/mounts")
			b.OK("storage.path."+clean+".mount_options", entry.Options, "array", "", "/proc/mounts")
		} else {
			b.Missing("storage.path."+clean+".fs", StatusNotCollected, "/proc/mounts", "未匹配挂载点")
		}
		b.OK("storage.path."+clean+".free_bytes", int64(st.Frsize)*int64(st.Bavail), "bytes", "B", "statfs")
		b.OK("storage.path."+clean+".total_bytes", int64(st.Frsize)*int64(st.Blocks), "bytes", "B", "statfs")
		b.OK("storage.path."+clean+".inodes_free", int64(st.Ffree), "integer", "count", "statfs")
		// access(2) checks permission without creating a file in the customer's filesystem.
		const writeAndSearch = 3
		err := syscall.Access(clean, writeAndSearch)
		key := "storage.path." + clean + ".writable"
		if err == nil || err == syscall.EACCES || err == syscall.EROFS {
			b.OK(key, err == nil, "boolean", "", "access(W_OK|X_OK), 未执行写入")
		} else {
			b.Missing(key, StatusError, "access", err.Error())
		}
	}
}

func collectNetwork(b *Builder, targets []string, warnings *[]string) {
	ifaces, err := net.Interfaces()
	if err == nil {
		for _, iface := range ifaces {
			info := map[string]any{"mtu": iface.MTU, "flags": iface.Flags.String()}
			addrs, _ := iface.Addrs()
			for _, addr := range addrs {
				if ipnet, ok := addr.(*net.IPNet); ok && ipnet.IP.To4() != nil {
					info["ipv4_cidr"] = ipnet.String()
				}
			}
			state := "down"
			if iface.Flags&net.FlagUp != 0 {
				state = "up"
			}
			info["state"] = state
			b.OK("network.interface."+iface.Name, info, "object", "", "net.Interfaces")
		}
	}
	if content, err := readFileLimited("/proc/net/route", 256*1024); err == nil {
		routes := []map[string]any{}
		for i, line := range strings.Split(content, "\n") {
			if i == 0 || strings.TrimSpace(line) == "" {
				continue
			}
			fields := strings.Fields(line)
			if len(fields) < 8 {
				continue
			}
			dst, _ := strconv.ParseUint(fields[1], 16, 32)
			gw, _ := strconv.ParseUint(fields[2], 16, 32)
			mtu, _ := strconv.Atoi(fields[8-1])
			routes = append(routes, map[string]any{
				"interface": fields[0],
				"dst":       hexToIP(uint32(dst)).String(),
				"gateway":   hexToIP(uint32(gw)).String(),
				"metric":    fields[6],
				"mtu":       mtu,
			})
			if len(routes) >= 32 {
				break
			}
		}
		b.OK("network.routes", routes, "array", "", "/proc/net/route")
		if len(routes) > 0 {
			if mtu, ok := routes[0]["mtu"].(int); ok && mtu > 0 {
				b.OK("network.mtu", mtu, "integer", "bytes", "/proc/net/route")
			}
		}
	}
	if resolv, err := readFileLimited("/etc/resolv.conf", 64*1024); err == nil {
		dns := []string{}
		for _, line := range strings.Split(resolv, "\n") {
			fields := strings.Fields(line)
			if len(fields) == 2 && fields[0] == "nameserver" {
				dns = append(dns, fields[1])
			}
		}
		if len(dns) > 0 {
			b.OK("network.dns_servers", dns, "array", "", "/etc/resolv.conf")
		} else {
			b.Missing("network.dns_servers", StatusNotPresent, "/etc/resolv.conf", "无 nameserver")
		}
	}
	fw := map[string]any{}
	if _, err := os.Stat("/usr/bin/firewall-cmd"); err == nil {
		out, _, code, _ := runCmd(4*time.Second, "firewall-cmd", "--state")
		if code == 0 {
			fw["firewalld"] = strings.TrimSpace(out)
		} else {
			fw["firewalld"] = "inactive"
		}
	} else {
		fw["firewalld"] = "not-installed"
	}
	if _, err := os.Stat("/usr/sbin/ufw"); err == nil {
		out, _, code, _ := runCmd(4*time.Second, "ufw", "status")
		if code == 0 {
			fw["ufw"] = strings.SplitN(out, "\n", 2)[0]
		}
	} else {
		fw["ufw"] = "not-installed"
	}
	if rules, err := readFileLimited("/proc/net/ip_tables_names", 4096); err == nil {
		fw["iptables_tables"] = strings.Fields(rules)
	}
	b.OK("network.firewall", fw, "object", "", "firewall-cmd/ufw/iptables")

	proxy := map[string]any{}
	for _, key := range []string{"http_proxy", "https_proxy", "no_proxy"} {
		value := os.Getenv(key)
		if value == "" {
			value = os.Getenv(strings.ToUpper(key))
		}
		if value != "" {
			// 只保留主机与端口，避免凭据泄露
			if u, err := urlParseHost(value); err == nil {
				proxy[key+"_host"] = u
			}
		}
	}
	b.OK("network.proxy", proxy, "object", "", "环境变量白名单")

	for _, target := range targets {
		start := time.Now()
		conn, err := net.DialTimeout("tcp", target, 4*time.Second)
		latency := time.Since(start).Milliseconds()
		if err != nil {
			b.OK("network.connectivity."+target, map[string]any{"reachable": false, "error": err.Error()}, "object", "", "授权 TCP 探测")
			*warnings = append(*warnings, "目标不可达: "+target)
			continue
		}
		conn.Close()
		b.OK("network.connectivity."+target, map[string]any{"reachable": true, "latency_ms": latency}, "object", "", "授权 TCP 探测")
	}
}

func hexToIP(v uint32) net.IP {
	return net.IPv4(byte(v), byte(v>>8), byte(v>>16), byte(v>>24))
}

func urlParseHost(raw string) (string, error) {
	raw = strings.TrimSpace(raw)
	if !strings.Contains(raw, "://") {
		raw = "http://" + raw
	}
	parsed, err := url.Parse(raw)
	if err != nil {
		return "", err
	}
	return parsed.Host, nil
}

func collectSecurity(b *Builder) {
	selinux := "not-installed"
	mode := ""
	if _, err := os.Stat("/sys/fs/selinux"); err == nil {
		selinux = "present"
		if v, err := readFileLimited("/sys/fs/selinux/enforce", 16); err == nil {
			if strings.TrimSpace(v) == "1" {
				mode = "enforcing"
			} else {
				mode = "permissive"
			}
		}
	}
	b.OK("security.selinux", selinux, "string", "", "/sys/fs/selinux")
	if mode != "" {
		b.OK("security.selinux_mode", mode, "string", "", "/sys/fs/selinux/enforce")
	}
	apparmor := "not-installed"
	if v, err := readFileLimited("/sys/module/apparmor/parameters/enabled", 16); err == nil {
		if strings.TrimSpace(v) == "Y" {
			apparmor = "enabled"
		} else {
			apparmor = "disabled"
		}
	}
	b.OK("security.apparmor", apparmor, "string", "", "/sys/module/apparmor")

	uid, gid := os.Getuid(), os.Getgid()
	groups, _ := os.Getgroups()
	b.OK("security.uid_gid", map[string]any{"uid": uid, "gid": gid, "groups": groups}, "object", "", "os.Getuid/Getgroups")

	old := syscall.Umask(0)
	syscall.Umask(old)
	b.OK("security.umask", fmt.Sprintf("%04o", old), "string", "", "umask")

	if status, err := readFileLimited("/proc/self/status", 256*1024); err == nil {
		for _, line := range strings.Split(status, "\n") {
			if strings.HasPrefix(line, "CapEff:") {
				fields := strings.Fields(line)
				if len(fields) == 2 {
					caps := decodeCapabilities(fields[1])
					b.OK("security.capabilities", caps, "array", "", "/proc/self/status CapEff")
				}
			}
			if strings.HasPrefix(line, "Seccomp:") {
				fields := strings.Fields(line)
				if len(fields) == 2 {
					state := "disabled"
					if fields[1] != "0" {
						state = "enabled"
					}
					b.OK("security.seccomp", state, "string", "", "/proc/self/status Seccomp")
				}
			}
		}
	}
	sudo := false
	if _, err := exec.LookPath("sudo"); err == nil {
		sudo = true
	}
	b.OK("security.sudo_available", sudo, "boolean", "", "command -v sudo")
}

var capabilityNames = []string{
	"cap_chown", "cap_dac_override", "cap_dac_read_search", "cap_fowner", "cap_fsetid", "cap_kill",
	"cap_setgid", "cap_setuid", "cap_setpcap", "cap_linux_immutable", "cap_net_bind_service",
	"cap_net_broadcast", "cap_net_admin", "cap_net_raw", "cap_ipc_lock", "cap_ipc_owner",
	"cap_sys_module", "cap_sys_rawio", "cap_sys_chroot", "cap_sys_ptrace", "cap_sys_pacct",
	"cap_sys_admin", "cap_sys_boot", "cap_sys_nice", "cap_sys_resource", "cap_sys_time",
	"cap_sys_tty_config", "cap_mknod", "cap_lease", "cap_audit_write", "cap_audit_control",
	"cap_setfcap", "cap_mac_override", "cap_mac_admin", "cap_syslog", "cap_wake_alarm",
	"cap_block_suspend", "cap_audit_read", "cap_perfmon", "cap_bpf", "cap_checkpoint_restore",
}

func decodeCapabilities(hex string) []string {
	value, err := strconv.ParseUint(strings.TrimPrefix(hex, "0x"), 16, 64)
	if err != nil {
		return nil
	}
	out := []string{}
	for i, name := range capabilityNames {
		if value&(1<<uint(i)) != 0 {
			out = append(out, name)
		}
	}
	return out
}

func collectParams(b *Builder, deeper bool) {
	tz := ""
	if link, err := os.Readlink("/etc/localtime"); err == nil {
		if idx := strings.Index(link, "zoneinfo/"); idx >= 0 {
			tz = link[idx+len("zoneinfo/"):]
		}
	}
	if tz == "" {
		if v, err := readFileLimited("/etc/timezone", 256); err == nil {
			tz = strings.TrimSpace(v)
		}
	}
	if tz != "" {
		b.OK("param.timezone", tz, "string", "", "/etc/localtime")
		b.OK("os.timezone", tz, "string", "", "/etc/localtime")
	} else {
		b.Missing("param.timezone", StatusNotCollected, "/etc/localtime", "")
	}
	if locale := os.Getenv("LANG"); locale != "" {
		b.OK("param.locale", locale, "string", "", "LANG")
	}
	if out, _, code, _ := runCmd(3*time.Second, "locale", "-a"); code == 0 {
		list := strings.Fields(out)
		if len(list) > 100 {
			list = list[:100]
		}
		b.OK("param.locale_all", list, "array", "", "locale -a")
	}
	sync := []string{}
	for _, cmd := range []string{"chronyc", "ntpq", "timedatectl"} {
		if _, err := exec.LookPath(cmd); err == nil {
			sync = append(sync, cmd)
		}
	}
	if len(sync) > 0 {
		b.OK("param.time_sync", strings.Join(sync, ","), "string", "", "时间同步工具存在性")
	} else {
		b.Missing("param.time_sync", StatusNotPresent, "chrony/ntp/timesyncd", "")
	}

	limits := map[string]any{}
	for _, item := range []struct {
		name     string
		resource int
	}{{"nofile", syscall.RLIMIT_NOFILE}, {"nproc", 6}, {"core", syscall.RLIMIT_CORE}} {
		var rLimit syscall.Rlimit
		if err := syscall.Getrlimit(item.resource, &rLimit); err == nil {
			limits[item.name] = rLimit.Cur
		}
	}
	if len(limits) > 0 {
		b.OK("param.ulimit", limits, "object", "", "getrlimit")
	}

	sysctls := []string{
		"net.core.somaxconn", "net.ipv4.ip_local_port_range", "net.ipv4.tcp_tw_reuse",
		"net.ipv4.ip_forward", "vm.max_map_count", "vm.swappiness", "kernel.pid_max",
		"fs.file-max", "fs.inotify.max_user_watches",
	}
	for _, key := range sysctls {
		path := "/proc/sys/" + strings.ReplaceAll(key, ".", "/")
		if v, err := readFileLimited(path, 1024); err == nil {
			b.OK("param.sysctl."+key, strings.TrimSpace(v), "string", "", path)
		}
	}

	for _, item := range []struct{ key, path string }{
		{"param.shared_memory", "/dev/shm"}, {"param.tmp_dir", "/tmp"},
	} {
		var st syscall.Statfs_t
		if err := syscall.Statfs(item.path, &st); err == nil {
			mounts := readMounts()
			info := map[string]any{"size_bytes": int64(st.Blocks) * int64(st.Frsize)}
			if entry, ok := mountFor(item.path, mounts); ok {
				info["mount_options"] = entry.Options
				info["fs"] = entry.FSType
			}
			if fi, err := os.Stat(item.path); err == nil {
				info["mode"] = fmt.Sprintf("%04o", fi.Mode().Perm())
			}
			b.OK(item.key, info, "object", "", "statfs")
		}
	}
	_ = deeper
}

func collectExternal(b *Builder, declared []string) {
	if len(declared) == 0 {
		// 未声明时不得臆造外部依赖，也不写入占位事实键
		return
	}
	for _, item := range declared {
		parts := strings.SplitN(item, "=", 2)
		alias := strings.TrimSpace(parts[0])
		description := ""
		if len(parts) == 2 {
			description = parts[1]
		}
		if alias == "" {
			continue
		}
		b.OK("external."+alias, map[string]any{"declared": description}, "object", "", "客户声明")
	}
}

func collectSysInfo(b *Builder, opts Options) (string, string) {
	content, err := readFileLimited("/proc/sys/kernel/hostname", 256)
	hostname := ""
	if err == nil {
		hostname = strings.TrimSpace(content)
	}
	if hostname == "" {
		hostname, _ = os.Hostname()
	}
	sum := sha256.Sum256([]byte(hostname))
	alias := opts.Alias
	if alias == "" {
		alias = "host-" + fmt.Sprintf("%x", sum)[:8]
	}
	return alias, fmt.Sprintf("%x", sum)
}
