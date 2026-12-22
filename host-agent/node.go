package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

type Config struct {
	TCGIsolated        bool
	SocketPath         string
	TCPAddr            string
	TokenFile          string
	Token              string
	StateDir           string
	ImagesDir          string
	MaxDomains         int
	MaxVCPU            int
	MaxMemoryMiB       int
	MaxDiskGiB         int
	RelayPortStart     int
	RelayPortEnd       int
	MaxRelaysPerDomain int
	GuestSSHPort       int
	AllowedCallers     []string
	SubnetPrefix       string // 前两段，例如 10.200
}

type domainRecord struct {
	creating    bool
	Policy      NetworkConfig
	Name        string            `json:"name"`
	SandboxID   string            `json:"sandbox_id"`
	Arch        string            `json:"arch"`
	Virt        string            `json:"virt"`
	VCPU        int               `json:"vcpu"`
	MemoryMiB   int               `json:"memory_mib"`
	DiskGiB     int               `json:"disk_gib"`
	BaseImage   string            `json:"base_image"`
	CPUModel    string            `json:"cpu_model,omitempty"`
	CPUBaseline string            `json:"cpu_baseline,omitempty"`
	OverlayPath string            `json:"overlay_path"`
	SeedPath    string            `json:"seed_path,omitempty"`
	SerialLog   string            `json:"serial_log,omitempty"`
	Network     string            `json:"network"`
	Bridge      string            `json:"bridge"`
	SubnetIndex int               `json:"subnet_index"`
	GuestIP     string            `json:"guest_ip,omitempty"`
	Relays      []Relay           `json:"relays,omitempty"`
	Metadata    map[string]string `json:"metadata,omitempty"`
	CreatedAt   string            `json:"created_at"`

	// P4-05：按复现计划声明的数据盘文件系统/安全策略/运行库包。
	DataDiskPath   string   `json:"data_disk_path,omitempty"`
	DataDiskGiB    int      `json:"data_disk_gib,omitempty"`
	DataDiskFSType string   `json:"data_disk_fs_type,omitempty"`
	DataDiskMount  string   `json:"data_disk_mount,omitempty"`
	SELinuxMode    string   `json:"selinux_mode,omitempty"`
	AppArmor       string   `json:"apparmor,omitempty"`
	Packages       []string `json:"packages,omitempty"`
}

type nodeState struct {
	Config         Config
	NodeID         string
	HostArch       string
	KVMAvailable   bool
	KVMModule      string
	NestedKVMPath  string
	ARM64Emulator  bool
	ARM64Firmware  string
	CPUFeatures    map[string]bool
	HostCPUFlags   map[string]bool
	CPUNamedModels map[string]bool
	ARM64Models    map[string]bool

	mu      sync.Mutex
	Domains map[string]*domainRecord
	Ops     map[string][]byte
	OpOrder []string
}

func newState(cfg Config) *nodeState {
	st := &nodeState{
		Config:         cfg,
		HostArch:       runtime.GOARCH,
		CPUFeatures:    map[string]bool{},
		HostCPUFlags:   map[string]bool{},
		CPUNamedModels: map[string]bool{},
		ARM64Models:    map[string]bool{"max": true, "cortex-a72": true, "cortex-a57": true, "cortex-a53": true},
		Domains:        map[string]*domainRecord{},
		Ops:            map[string][]byte{},
	}
	st.NodeID = readOrCreateNodeID(filepath.Join(cfg.StateDir, "node-id"))
	st.detectHost()
	st.loadRecords()
	return st
}

func readOrCreateNodeID(path string) string {
	if data, err := os.ReadFile(path); err == nil {
		if v := strings.TrimSpace(string(data)); v != "" {
			return v
		}
	}
	id := fmt.Sprintf("node-%s-%d", runtime.GOARCH, time.Now().UnixNano()%1_000_000)
	_ = os.WriteFile(path, []byte(id+"\n"), 0o600)
	return id
}

// detectHost 采集本节点能力。所有“能力”都来自实际命令输出，不做假设。
func (st *nodeState) detectHost() {
	// Nested guests can have a static device node with no usable KVM driver.
	if dev, err := os.OpenFile("/dev/kvm", os.O_RDWR, 0); err == nil {
		const kvmGetAPIVersion = 0xAE00
		version, _, errno := syscall.Syscall(syscall.SYS_IOCTL, dev.Fd(), kvmGetAPIVersion, 0)
		st.KVMAvailable = errno == 0 && version == 12
		dev.Close()
	}
	if data, err := os.ReadFile("/sys/module/kvm_intel/parameters/nested"); err == nil {
		st.KVMModule = "kvm_intel"
		st.NestedKVMPath = "nested=" + strings.TrimSpace(string(data))
	} else if data, err := os.ReadFile("/sys/module/kvm_amd/parameters/nested"); err == nil {
		st.KVMModule = "kvm_amd"
		st.NestedKVMPath = "nested=" + strings.TrimSpace(string(data))
	} else if st.KVMAvailable {
		st.KVMModule = "kvm"
	}
	if _, err := exec.LookPath("qemu-system-aarch64"); err == nil {
		st.ARM64Emulator = true
	}
	for _, candidate := range []string{
		"/usr/share/AAVMF/AAVMF_CODE.fd",
		"/usr/share/qemu-efi-aarch64/QEMU_EFI.fd",
		"/usr/share/edk2/aarch64/QEMU_EFI-pflash.raw",
	} {
		if fi, err := os.Stat(candidate); err == nil && fi.Size() > 0 {
			st.ARM64Firmware = candidate
			break
		}
	}
	st.HostCPUFlags = readCPUFlags()
	out, err := runCmd(30*time.Second, "virsh", "-c", "qemu:///system", "domcapabilities", "--virttype", "kvm", "--machine", "q35")
	if err == nil {
		for _, m := range regexpFeatureNames.FindAllStringSubmatch(out, -1) {
			st.CPUFeatures[m[1]] = true
		}
	}
	models, err := runCmd(30*time.Second, "virsh", "-c", "qemu:///system", "cpu-models", "x86_64")
	if err == nil {
		for _, line := range strings.Split(models, "\n") {
			name := strings.TrimSpace(line)
			if name != "" {
				st.CPUNamedModels[name] = true
			}
		}
	}
}

func readCPUFlags() map[string]bool {
	flags := map[string]bool{}
	file, err := os.Open("/proc/cpuinfo")
	if err != nil {
		return flags
	}
	defer file.Close()
	scanner := bufio.NewScanner(file)
	scanner.Buffer(make([]byte, 0, 64*1024), 4*1024*1024)
	for scanner.Scan() {
		line := scanner.Text()
		if !strings.HasPrefix(line, "flags") && !strings.HasPrefix(line, "Features") {
			continue
		}
		parts := strings.SplitN(line, ":", 2)
		if len(parts) != 2 {
			continue
		}
		for _, f := range strings.Fields(strings.ToLower(strings.TrimSpace(parts[1]))) {
			flags[f] = true
		}
		break
	}
	// Linux 在 /proc/cpuinfo 中用 pni 表示 SSE3，与 libvirt/QEMU 的 sse3 命名不同。
	if flags["pni"] {
		flags["sse3"] = true
	}
	if flags["lm"] {
		flags["x86_64"] = true
	}
	return flags
}

func (st *nodeState) BaselineSupported(baseline string) bool {
	required, ok := hostFlagBaselines[baseline]
	if !ok {
		return false
	}
	return len(st.MissingBaselineFeatures(baseline)) == 0 && len(required) > 0
}

func (st *nodeState) MissingBaselineFeatures(baseline string) []string {
	missing := []string{}
	for _, f := range hostFlagBaselines[baseline] {
		if !st.HostCPUFlags[f] {
			missing = append(missing, f)
		}
	}
	return missing
}

func (st *nodeState) HasImage(name string) bool {
	info, err := os.Stat(filepath.Join(st.Config.ImagesDir, name))
	return err == nil && info.Mode().IsRegular()
}

// ValidateImageFile 在受限元数据读取范围内校验基础镜像：禁止符号链接与外部 backing chain。
// qemu-img info 只读取元数据，不启动 Guest、不执行镜像内容。
func (st *nodeState) ValidateImageFile(name string) error {
	path := filepath.Join(st.Config.ImagesDir, name)
	info, err := os.Lstat(path)
	if err != nil {
		return fmt.Errorf("镜像不存在或不可读: %v", err)
	}
	if info.Mode()&os.ModeSymlink != 0 {
		return fmt.Errorf("拒绝符号链接镜像: %s", name)
	}
	if !info.Mode().IsRegular() {
		return fmt.Errorf("镜像必须是普通文件: %s", name)
	}
	out, err := runCmd(30*time.Second, "qemu-img", "info", "--output=json", path)
	if err != nil {
		return fmt.Errorf("镜像元数据读取失败: %v", err)
	}
	var meta struct {
		Format          string `json:"format"`
		BackingFilename string `json:"backing-filename"`
		FullBacking     string `json:"full-backing-filename"`
	}
	if err := json.Unmarshal([]byte(out), &meta); err != nil {
		return fmt.Errorf("镜像元数据不可解析: %v", err)
	}
	backing := meta.BackingFilename
	if backing == "" {
		backing = meta.FullBacking
	}
	if backing != "" {
		imagesDir, err := filepath.Abs(st.Config.ImagesDir)
		if err != nil {
			return fmt.Errorf("镜像目录解析失败: %v", err)
		}
		backingPath := backing
		if !filepath.IsAbs(backingPath) {
			backingPath = filepath.Join(filepath.Dir(path), backingPath)
		}
		absBacking, err := filepath.Abs(backingPath)
		if err != nil {
			return fmt.Errorf("backing 路径解析失败: %v", err)
		}
		rel, err := filepath.Rel(imagesDir, absBacking)
		if err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) {
			return fmt.Errorf("拒绝外部 backing chain: %s", backing)
		}
	}
	return nil
}

func (st *nodeState) listImages() []ImageInfo {
	entries, err := os.ReadDir(st.Config.ImagesDir)
	if err != nil {
		return nil
	}
	out := []ImageInfo{}
	for _, e := range entries {
		if e.IsDir() {
			continue
		}
		name := e.Name()
		if !reImageName.MatchString(name) {
			continue
		}
		info, err := e.Info()
		if err != nil {
			continue
		}
		virtual := 0
		format := ""
		if out2, err := runCmd(30*time.Second, "qemu-img", "info", "--output=json", filepath.Join(st.Config.ImagesDir, name)); err == nil {
			var payload struct {
				Format      string `json:"format"`
				VirtualSize int64  `json:"virtual-size"`
			}
			if json.Unmarshal([]byte(out2), &payload) == nil {
				format = payload.Format
				virtual = int(payload.VirtualSize / (1024 * 1024 * 1024))
			}
		}
		out = append(out, ImageInfo{
			Name:       name,
			Path:       filepath.Join(st.Config.ImagesDir, name),
			SizeBytes:  info.Size(),
			Format:     format,
			VirtualGiB: virtual,
			ArchGuess:  guessArchFromName(name),
		})
	}
	return out
}

func (st *nodeState) recordsPath() string { return filepath.Join(st.Config.StateDir, "domains.json") }

func (st *nodeState) loadRecords() {
	data, err := os.ReadFile(st.recordsPath())
	if err != nil {
		return
	}
	var list []*domainRecord
	if json.Unmarshal(data, &list) != nil {
		return
	}
	for _, rec := range list {
		if rec != nil && rec.Name != "" {
			st.Domains[rec.Name] = rec
		}
	}
}

func (st *nodeState) persistRecordsLocked() error {
	list := make([]*domainRecord, 0, len(st.Domains))
	for _, rec := range st.Domains {
		list = append(list, rec)
	}
	data, err := json.MarshalIndent(list, "", "  ")
	if err != nil {
		return err
	}
	tmp := st.recordsPath() + ".tmp"
	if err := os.WriteFile(tmp, data, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, st.recordsPath())
}

func (st *nodeState) nextSubnetIndexLocked() int {
	used := map[int]bool{}
	for _, rec := range st.Domains {
		used[rec.SubnetIndex] = true
	}
	for i := 1; i < 250; i++ {
		if !used[i] {
			return i
		}
	}
	return 250
}

func (st *nodeState) domainCountLocked() int { return len(st.Domains) }

// saveOperation 以 operation_id 做幂等：同一个操作重放返回首次结果。
func (st *nodeState) saveOperation(opID string, payload []byte) {
	if opID == "" {
		return
	}
	st.mu.Lock()
	defer st.mu.Unlock()
	st.Ops[opID] = payload
	st.OpOrder = append(st.OpOrder, opID)
	for len(st.OpOrder) > 2000 {
		oldest := st.OpOrder[0]
		st.OpOrder = st.OpOrder[1:]
		delete(st.Ops, oldest)
	}
}

func (st *nodeState) loadOperation(opID string) ([]byte, bool) {
	if opID == "" {
		return nil, false
	}
	st.mu.Lock()
	defer st.mu.Unlock()
	data, ok := st.Ops[opID]
	return data, ok
}

func (st *nodeState) capabilities() CapabilityResponse {
	baselines := []string{}
	for name := range hostFlagBaselines {
		if st.BaselineSupported(name) {
			baselines = append(baselines, name)
		}
	}
	images := []string{}
	for _, img := range st.listImages() {
		images = append(images, img.Name)
	}
	models := []string{}
	for name := range st.CPUNamedModels {
		models = append(models, name)
	}
	virt := []string{}
	arches := []string{}
	if st.KVMAvailable {
		virt = append(virt, "kvm")
		arches = append(arches, st.HostArch)
	}
	if st.Config.TCGIsolated && st.ARM64Emulator && st.ARM64Firmware != "" {
		virt = append(virt, "tcg")
		if !st.KVMAvailable || st.HostArch != "arm64" {
			arches = append(arches, "arm64")
		}
	}
	return CapabilityResponse{
		TCGIsolated:         st.Config.TCGIsolated,
		NodeID:              st.NodeID,
		AllowedArch:         arches,
		AllowedVirt:         virt,
		AllowedCPUBaselines: baselines,
		AllowedCPUModels:    models,
		AllowedImages:       images,
		MaxDomains:          st.Config.MaxDomains,
		MaxVCPU:             st.Config.MaxVCPU,
		MaxMemoryMiB:        st.Config.MaxMemoryMiB,
		MaxDiskGiB:          st.Config.MaxDiskGiB,
		RelayPortRange:      []int{st.Config.RelayPortStart, st.Config.RelayPortEnd},
		MaxRelaysPerDomain:  st.Config.MaxRelaysPerDomain,
		GuestSSHPort:        st.Config.GuestSSHPort,
	}
}

func (st *nodeState) probeCommand(name string, args ...string) string {
	if out, err := runCmd(20*time.Second, name, args...); err == nil {
		return strings.TrimSpace(out)
	}
	return ""
}

func (st *nodeState) nodeCapabilities() NodeCapabilities {
	kernel := st.probeCommand("uname", "-r")
	hostname := st.probeCommand("hostname")
	libvirt := ""
	qemu := ""
	if out := st.probeCommand("virsh", "-c", "qemu:///system", "version"); out != "" {
		for _, line := range strings.Split(out, "\n") {
			line = strings.TrimSpace(line)
			if strings.HasPrefix(line, "Using library:") {
				libvirt = strings.TrimSpace(strings.TrimPrefix(line, "Using library:"))
			}
			if strings.HasPrefix(line, "Running hypervisor:") {
				qemu = strings.TrimSpace(strings.TrimPrefix(line, "Running hypervisor:"))
			}
		}
	}
	cpus := 0
	if out := st.probeCommand("nproc"); out != "" {
		cpus, _ = strconv.Atoi(strings.TrimSpace(out))
	}
	memTotal, memAvail := readMeminfo()
	diskFree := 0
	if out := st.probeCommand("df", "-Bg", st.Config.ImagesDir); out != "" {
		lines := strings.Split(strings.TrimSpace(out), "\n")
		if len(lines) > 1 {
			fields := strings.Fields(lines[len(lines)-1])
			if len(fields) >= 4 {
				v := strings.TrimSuffix(fields[3], "G")
				diskFree, _ = strconv.Atoi(v)
			}
		}
	}
	domainTypes := []string{}
	if st.KVMAvailable {
		domainTypes = append(domainTypes, "kvm")
	}
	if st.ARM64Emulator {
		domainTypes = append(domainTypes, "qemu(aarch64-tcg)")
	}
	baselines := map[string]bool{}
	for name := range hostFlagBaselines {
		baselines[name] = st.BaselineSupported(name)
	}
	modelSample := []string{}
	for _, name := range []string{"qemu64", "Skylake-Client", "Skylake-Server", "Cascadelake-Server", "EPYC", "EPYC-Rome", "Haswell", "Nehalem"} {
		if st.CPUNamedModels[name] {
			modelSample = append(modelSample, name)
		}
	}
	st.mu.Lock()
	domains := make([]DomainSummary, 0, len(st.Domains))
	for _, rec := range st.Domains {
		domains = append(domains, DomainSummary{
			Name: rec.Name, SandboxID: rec.SandboxID, Arch: rec.Arch, Virt: rec.Virt,
			VCPU: rec.VCPU, MemoryMiB: rec.MemoryMiB, OverlayPath: rec.OverlayPath,
			SeedPath: rec.SeedPath, SerialLog: rec.SerialLog, CPUModel: rec.CPUModel,
			CPUBaseline: rec.CPUBaseline, Relays: rec.Relays, CreatedAt: rec.CreatedAt,
			Network: rec.Network, IP: rec.GuestIP, Managed: true,
		})
	}
	st.mu.Unlock()
	networks := listNetworks()
	return NodeCapabilities{
		NodeID: st.NodeID, Hostname: hostname, Arch: st.HostArch, Kernel: kernel,
		Libvirt: libvirt, QEMU: qemu, KVMAvailable: st.KVMAvailable,
		KVMModule: st.KVMModule, NestedKVMPath: st.NestedKVMPath,
		CPUs: cpus, MemTotalMiB: memTotal, MemAvailMiB: memAvail, DiskFreeGiB: diskFree,
		DomainTypes: domainTypes, CPUBaselines: baselines, CPUNamedModel: modelSample,
		ARM64Emulator: st.ARM64Emulator, ARM64Firmware: st.ARM64Firmware,
		Domains: domains, Networks: networks, CollectedAt: time.Now().UTC().Format(time.RFC3339),
	}
}

func readMeminfo() (int, int) {
	total, avail := 0, 0
	data, err := os.ReadFile("/proc/meminfo")
	if err != nil {
		return 0, 0
	}
	for _, line := range strings.Split(string(data), "\n") {
		fields := strings.Fields(line)
		if len(fields) < 2 {
			continue
		}
		value, _ := strconv.Atoi(fields[1])
		switch fields[0] {
		case "MemTotal:":
			total = value / 1024
		case "MemAvailable:":
			avail = value / 1024
		}
	}
	return total, avail
}
