package main

// 环境事实与报告结构，字段与 shared/schemas/environment-report.schema.json 严格对应。
// 注意：不要向 JSON 增加 Schema 未声明的字段。

type Tool struct {
	Name    string `json:"name"`
	Version string `json:"version"`
	Commit  string `json:"commit,omitempty"`
}

type Host struct {
	AnonymousAlias  string `json:"anonymous_alias"`
	HostnameSHA256  string `json:"hostname_sha256,omitempty"`
	HostFingerprint string `json:"host_fingerprint,omitempty"`
	Arch            string `json:"arch"`
	KernelRelease   string `json:"kernel_release,omitempty"`
	OSName          string `json:"os_name,omitempty"`
	OSVersion       string `json:"os_version,omitempty"`
	CollectedBy     string `json:"collected_by,omitempty"`
}

type Authorization struct {
	DeclaredBy         string   `json:"declared_by"`
	Scope              []string `json:"scope"`
	DeepModeAuthorized bool     `json:"deep_mode_authorized"`
	Notes              string   `json:"notes,omitempty"`
}

type Fact struct {
	FactKey     string `json:"fact_key"`
	Scope       string `json:"scope,omitempty"`
	SubjectID   string `json:"subject_id,omitempty"`
	Value       any    `json:"value,omitempty"`
	ValueType   string `json:"value_type,omitempty"`
	Unit        string `json:"unit,omitempty"`
	Status      string `json:"status"`
	Source      string `json:"source,omitempty"`
	CollectedAt string `json:"collected_at,omitempty"`
	EvidenceRef string `json:"evidence_ref,omitempty"`
	Sensitivity string `json:"sensitivity,omitempty"`
	Note        string `json:"note,omitempty"`
}

type Report struct {
	SchemaVersion string        `json:"schema_version"`
	ReportID      string        `json:"report_id"`
	Tool          Tool          `json:"tool"`
	CollectedAt   string        `json:"collected_at"`
	Mode          string        `json:"mode"`
	Host          Host          `json:"host"`
	Authorization Authorization `json:"authorization"`
	Facts         []Fact        `json:"facts"`
	Warnings      []string      `json:"warnings,omitempty"`
}

const (
	StatusCollected     = "COLLECTED"
	StatusNotPresent    = "NOT_PRESENT"
	StatusNotSupported  = "NOT_SUPPORTED"
	StatusNoPermission  = "NO_PERMISSION"
	StatusError         = "ERROR"
	StatusNotApplicable = "NOT_APPLICABLE"
	StatusNotCollected  = "NOT_COLLECTED"
)

type Builder struct {
	facts []Fact
	now   string
}

func NewBuilder(now string) *Builder {
	return &Builder{facts: make([]Fact, 0, 96), now: now}
}

func (b *Builder) Add(f Fact) {
	if f.Scope == "" {
		f.Scope = "host"
	}
	// value_type / sensitivity 留空时由平台按 fact 字典补全，避免采集器与字典漂移
	if f.CollectedAt == "" {
		f.CollectedAt = b.now
	}
	b.facts = append(b.facts, f)
}

// OK 记录成功采集的事实
func (b *Builder) OK(key string, value any, valueType, unit, source string) {
	b.Add(Fact{FactKey: key, Value: value, ValueType: valueType, Unit: unit, Status: StatusCollected, Source: source})
}

// Missing 记录未采集/无权限/不存在等状态，值为空
func (b *Builder) Missing(key, status, source, note string) {
	b.Add(Fact{FactKey: key, Status: status, Source: source, Note: note})
}

// Scoped 记录指定 scope/subject 的事实（容器、挂载路径、外部依赖等）
func (b *Builder) Scoped(key, scope, subject string, value any, valueType, unit, source string) {
	b.Add(Fact{FactKey: key, Scope: scope, SubjectID: subject, Value: value, ValueType: valueType, Unit: unit, Status: StatusCollected, Source: source})
}

func (b *Builder) Facts() []Fact { return b.facts }
