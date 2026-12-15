package main

// Host Executor Agent 的类型化协议定义。
// 约束（任务书 P4-02）：不接受任意 shell、绝对路径、libvirt XML、QEMU 参数、宿主机设备直通。
// 所有参数均为枚举/受限字符串/受限数值，Agent 内部生成 XML 与命令行。

type ErrorBody struct {
	ErrorCode string         `json:"error_code"`
	Message   string         `json:"message"`
	Details   map[string]any `json:"details,omitempty"`
	Operation string         `json:"operation_id,omitempty"`
}

type PingResponse struct {
	OK          bool   `json:"ok"`
	Version     string `json:"version"`
	NodeID      string `json:"node_id"`
	Time        string `json:"time"`
	Caller      string `json:"caller"`
	OperationID string `json:"operation_id,omitempty"`
}

type NodeCapabilities struct {
	NodeID        string          `json:"node_id"`
	Hostname      string          `json:"hostname"`
	Arch          string          `json:"arch"`
	Kernel        string          `json:"kernel"`
	Libvirt       string          `json:"libvirt"`
	QEMU          string          `json:"qemu"`
	KVMAvailable  bool            `json:"kvm_available"`
	KVMModule     string          `json:"kvm_module,omitempty"`
	NestedKVMPath string          `json:"nested_kvm,omitempty"`
	CPUs          int             `json:"logical_cpus"`
	MemTotalMiB   int             `json:"mem_total_mib"`
	MemAvailMiB   int             `json:"mem_available_mib"`
	DiskFreeGiB   int             `json:"disk_free_gib"`
	DomainTypes   []string        `json:"domain_types"`
	CPUBaselines  map[string]bool `json:"cpu_baselines_supported"`
	CPUNamedModel []string        `json:"cpu_named_models_sample"`
	ARM64Emulator bool            `json:"arm64_emulator_available"`
	ARM64Firmware string          `json:"arm64_firmware,omitempty"`
	Domains       []DomainSummary `json:"domains"`
	Networks      []string        `json:"networks"`
	Uptime        string          `json:"uptime,omitempty"`
	CollectedAt   string          `json:"collected_at"`
}

type CPUFeature struct {
	Name   string `json:"name"`
	Policy string `json:"policy"`
}

type CPUConfig struct {
	// Mode: "model"（具名 model）| "baseline"（x86-64-vN 基线，Agent 生成 custom feature 配置）
	Mode          string       `json:"mode"`
	Model         string       `json:"model,omitempty"`
	Baseline      string       `json:"baseline,omitempty"`
	ExtraFeatures []CPUFeature `json:"extra_features,omitempty"`
}

type CloudInitConfig struct {
	Hostname         string   `json:"hostname"`
	User             string   `json:"user"`
	SSHAuthorizedKey string   `json:"ssh_authorized_key"`
	Packages         []string `json:"packages,omitempty"`
	// PasswordHash 必须是 /etc/shadow 风格 crypt(3) 哈希，不接受明文。
	PasswordHash string `json:"password_hash,omitempty"`
}

// DataDiskConfig 复现目标数据盘（P4-05）：独立空白 qcow2 + 指定文件系统与挂载点。
// 文件系统类型只允许登记过的实现，挂载点由 Agent 校验，调用方不能传任意脚本。
type DataDiskConfig struct {
	GiB        int    `json:"gib"`
	FSType     string `json:"fs_type"`
	MountPoint string `json:"mount_point"`
}

// SecurityConfig 复现目标安全策略（P4-05）：SELinux 模式与 AppArmor 服务状态。
// 这里描述“要求”，实际是否生效必须由 Guest 实测（getenforce / aa-status）确认。
type SecurityConfig struct {
	SELinuxMode string `json:"selinux_mode,omitempty"`
	AppArmor    string `json:"apparmor,omitempty"`
}

type EgressRule struct {
	CIDR  string `json:"cidr"`
	Ports []int  `json:"ports,omitempty"`
}

type NetworkConfig struct {
	// Mode: "isolated"（默认拒绝出站，仅 DHCP/DNS/预览 relay）| "allowlist"（仅放行 egress）
	Mode   string       `json:"mode"`
	Egress []EgressRule `json:"egress,omitempty"`
}

type Relay struct {
	GuestPort int `json:"guest_port"`
	HostPort  int `json:"host_port"`
}

type CreateDomainRequest struct {
	OperationID string            `json:"operation_id"`
	SandboxID   string            `json:"sandbox_id"`
	Name        string            `json:"name"`
	Arch        string            `json:"arch"` // amd64 | arm64
	Virt        string            `json:"virt"` // kvm | tcg
	VCPU        int               `json:"vcpu"`
	MemoryMiB   int               `json:"memory_mib"`
	DiskGiB     int               `json:"disk_gib"`
	BaseImage   string            `json:"base_image"`
	CPU         CPUConfig         `json:"cpu"`
	CloudInit   CloudInitConfig   `json:"cloud_init"`
	Network     NetworkConfig     `json:"network"`
	Relays      []Relay           `json:"relays,omitempty"`
	Metadata    map[string]string `json:"metadata,omitempty"`
	DataDisk    *DataDiskConfig   `json:"data_disk,omitempty"`
	Security    *SecurityConfig   `json:"security,omitempty"`
}

type DomainSummary struct {
	SSHHostKey  string   `json:"ssh_host_key,omitempty"`
	Name        string   `json:"name"`
	SandboxID   string   `json:"sandbox_id,omitempty"`
	State       string   `json:"state"`
	Arch        string   `json:"arch,omitempty"`
	Virt        string   `json:"virt,omitempty"`
	VCPU        int      `json:"vcpu,omitempty"`
	MemoryMiB   int      `json:"memory_mib,omitempty"`
	IP          string   `json:"ip,omitempty"`
	Network     string   `json:"network,omitempty"`
	OverlayPath string   `json:"overlay_path,omitempty"`
	SeedPath    string   `json:"seed_path,omitempty"`
	SerialLog   string   `json:"serial_log,omitempty"`
	CPUModel    string   `json:"cpu_model,omitempty"`
	CPUBaseline string   `json:"cpu_baseline,omitempty"`
	Relays      []Relay  `json:"relays,omitempty"`
	CreatedAt   string   `json:"created_at,omitempty"`
	Orphan      bool     `json:"orphan,omitempty"`
	Managed     bool     `json:"managed"`
	Notes       []string `json:"notes,omitempty"`
	// P4-05 环境配置（数据盘文件系统 / 安全策略 / 运行库包），实际生效由平台在 Guest 内实测。
	DataDiskPath   string   `json:"data_disk_path,omitempty"`
	DataDiskGiB    int      `json:"data_disk_gib,omitempty"`
	DataDiskFSType string   `json:"data_disk_fs_type,omitempty"`
	DataDiskMount  string   `json:"data_disk_mount,omitempty"`
	SELinuxMode    string   `json:"selinux_mode,omitempty"`
	AppArmor       string   `json:"apparmor,omitempty"`
	Packages       []string `json:"packages,omitempty"`
}

type DomainDetail struct {
	DomainSummary
	XML       string   `json:"xml"`
	SeedISO   string   `json:"seed_iso,omitempty"`
	DiskInfo  string   `json:"disk_info,omitempty"`
	GuestIPs  []string `json:"guest_ips,omitempty"`
	DomainTyp string   `json:"domain_type,omitempty"`
	UUID      string   `json:"uuid,omitempty"`
}

type SnapshotRequest struct {
	OperationID string `json:"operation_id"`
	Name        string `json:"snapshot_name"`
	Description string `json:"description,omitempty"`
}

type RelayRequest struct {
	OperationID string  `json:"operation_id"`
	Add         []Relay `json:"add,omitempty"`
	RemovePorts []int   `json:"remove_ports,omitempty"`
}

type ImageInfo struct {
	Name       string `json:"name"`
	Path       string `json:"path"`
	SizeBytes  int64  `json:"size_bytes"`
	Format     string `json:"format"`
	VirtualGiB int    `json:"virtual_gib"`
	ArchGuess  string `json:"arch_guess"`
	SHA256     string `json:"sha256,omitempty"`
}

type ImageVerifyRequest struct {
	OperationID string `json:"operation_id"`
	Name        string `json:"name"`
	ExpectedSHA string `json:"expected_sha256"`
}

type ImageVerifyResponse struct {
	Name   string `json:"name"`
	Actual string `json:"actual_sha256"`
	Match  bool   `json:"match"`
}

type ReconcileResponse struct {
	OperationID    string          `json:"operation_id"`
	Domains        []DomainSummary `json:"domains"`
	Missing        []string        `json:"missing"`
	OrphanDomains  []string        `json:"orphan_domains"`
	OrphanOverlays []string        `json:"orphan_overlays"`
	OrphanNetworks []string        `json:"orphan_networks"`
	ImagesDir      string          `json:"images_dir"`
	StateDir       string          `json:"state_dir"`
	CollectedAt    string          `json:"collected_at"`
}

type SerialTailResponse struct {
	Name  string   `json:"name"`
	Lines []string `json:"lines"`
	Path  string   `json:"path"`
}

type GuestIPResponse struct {
	Name   string   `json:"name"`
	IP     string   `json:"ip"`
	All    []string `json:"all"`
	Waited float64  `json:"waited_seconds"`
}

type CapabilityResponse struct {
	TCGIsolated         bool     `json:"tcg_isolated"`
	NodeID              string   `json:"node_id"`
	AllowedArch         []string `json:"allowed_arch"`
	AllowedVirt         []string `json:"allowed_virt"`
	AllowedCPUBaselines []string `json:"allowed_cpu_baselines"`
	AllowedCPUModels    []string `json:"allowed_cpu_models"`
	AllowedImages       []string `json:"allowed_images"`
	MaxDomains          int      `json:"max_domains"`
	MaxVCPU             int      `json:"max_vcpu"`
	MaxMemoryMiB        int      `json:"max_memory_mib"`
	MaxDiskGiB          int      `json:"max_disk_gib"`
	RelayPortRange      []int    `json:"relay_port_range"`
	MaxRelaysPerDomain  int      `json:"max_relays_per_domain"`
	GuestSSHPort        int      `json:"guest_ssh_port"`
}
