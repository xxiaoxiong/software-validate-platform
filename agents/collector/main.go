package main

// 客户侧一次性离线采集器（P2-02）。
// 特性：无常驻服务、默认普通权限、只读为主、无网络依赖（仅授权目标 TCP 探测）、
// 离线导出 JSON；不自动提权、不读取私钥/密码/全量环境变量。

import (
	"bytes"
	"crypto/rand"
	_ "embed"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"runtime"
	"strings"
	"time"
)

const (
	ToolName  = "vvp-collector"
	SchemaVer = "1.0"
)

//go:embed VERSION
var versionFile string

var ToolVersion = strings.TrimSpace(versionFile)

func newReportID() string {
	buf := make([]byte, 16)
	if _, err := rand.Read(buf); err != nil {
		return fmt.Sprintf("rpt-%d", time.Now().UnixNano())
	}
	buf[6] = (buf[6] & 0x0f) | 0x40
	buf[8] = (buf[8] & 0x3f) | 0x80
	return fmt.Sprintf("%x-%x-%x-%x-%x", buf[0:4], buf[4:6], buf[6:8], buf[8:10], buf[10:16])
}

func splitCSV(value string) []string {
	out := []string{}
	for _, item := range strings.Split(value, ",") {
		item = strings.TrimSpace(item)
		if item != "" {
			out = append(out, item)
		}
	}
	return out
}

func main() {
	if len(os.Args) > 1 {
		switch os.Args[1] {
		case "probe-one":
			if len(os.Args) < 3 {
				fmt.Fprintln(os.Stderr, "用法: vvp-collector probe-one <name>")
				os.Exit(2)
			}
			os.Exit(runProbeChild(os.Args[2]))
		case "probe-suite":
			results := runProbeSuite()
			out := ""
			for i, arg := range os.Args {
				if arg == "--output" && i+1 < len(os.Args) {
					out = os.Args[i+1]
				}
			}
			payload := probesAsJSON(results)
			if out != "" {
				if err := os.WriteFile(out, []byte(payload), 0o600); err != nil {
					fmt.Fprintln(os.Stderr, "写入探针结果失败:", err)
					os.Exit(1)
				}
				fmt.Printf("探针结果已写入 %s\n", out)
			} else {
				fmt.Println(payload)
			}
			return
		case "version":
			fmt.Printf("%s %s (%s/%s)\n", ToolName, ToolVersion, runtime.GOOS, runtime.GOARCH)
			return
		}
	}

	fs := flag.NewFlagSet("vvp-collector", flag.ExitOnError)
	output := fs.String("output", "environment-report.json", "报告输出路径")
	alias := fs.String("alias", "", "匿名主机别名（不含真实主机名）")
	mode := fs.String("mode", "basic", "采集模式: basic|deep")
	authorizedBy := fs.String("authorized-by", "", "采集授权人/工单")
	scope := fs.String("scope", "只读采集 /proc /sys /etc/os-release 等标准配置", "授权范围描述")
	targets := fs.String("targets", "", "授权探测目标，逗号分隔 host:port")
	declared := fs.String("declare", "", "客户声明的外部依赖，逗号分隔 alias=描述")
	paths := fs.String("paths", "", "额外采集存储路径，逗号分隔绝对路径")
	offline := fs.Bool("offline", true, "离线模式（默认 true）")
	noProbes := fs.Bool("no-probes", false, "跳过指令探针（不推荐）")
	printOnly := fs.Bool("stdout", false, "输出到标准输出而不是文件")
	preview := fs.Bool("preview", false, "仅输出脱敏预览（不写文件、不输出事实值）")
	_ = fs.Parse(os.Args[1:])

	if *mode != "basic" && *mode != "deep" {
		fmt.Fprintln(os.Stderr, "--mode 只支持 basic 或 deep")
		os.Exit(2)
	}
	declaredList := splitCSV(*declared)
	pathList := splitCSV(*paths)
	for _, p := range pathList {
		if !strings.HasPrefix(p, "/") {
			fmt.Fprintf(os.Stderr, "路径必须是绝对路径: %s\n", p)
			os.Exit(2)
		}
	}

	now := time.Now().UTC().Format(time.RFC3339)
	builder := NewBuilder(now)
	warnings := []string{}

	aliasName, hostnameHash := collectSysInfo(builder, Options{Alias: *alias})
	osValues, osSignature := collectOS(builder, &warnings)
	collectCPU(builder, &warnings)
	collectLibs(builder, &warnings)
	collectContainer(builder, &warnings)
	collectStorage(builder, pathList)
	collectNetwork(builder, splitCSV(*targets), &warnings)
	collectSecurity(builder)
	collectParams(builder, *mode == "deep")
	collectExternal(builder, declaredList)

	if !*noProbes {
		for _, result := range runProbeSuite() {
			builder.Add(Fact{
				FactKey:   "cpu.instruction_probe." + result.Name,
				Value:     map[string]any{"executed": result.Executed, "advertised": result.Advertised, "instruction": result.Instruction, "signal": result.Signal},
				ValueType: "object",
				Status:    StatusCollected,
				Source:    "独立子进程机器码探针",
				Note:      result.Note,
			})
		}
	} else {
		builder.Missing("cpu.instruction_probe", StatusNotCollected, "命令行", "用户显式跳过探针")
	}

	if *mode == "deep" {
		if out, _, code, _ := runCmd(30*time.Second, "rpm", "-qa"); code == 0 {
			list := strings.Split(strings.TrimSpace(out), "\n")
			sample := list
			if len(sample) > 300 {
				sample = sample[:300]
			}
			builder.OK("lib.packages", sample, "array", "", "rpm -qa（deep，最多 300 条）")
		} else if out, _, code, _ := runCmd(30*time.Second, "dpkg-query", "-W", "-f=${Package}=${Version}\n"); code == 0 {
			list := strings.Split(strings.TrimSpace(out), "\n")
			sample := list
			if len(sample) > 300 {
				sample = sample[:300]
			}
			builder.OK("lib.packages", sample, "array", "", "dpkg-query（deep，最多 300 条）")
		} else {
			warnings = append(warnings, "deep 模式无法枚举软件包")
		}
	}

	report := Report{
		SchemaVersion: SchemaVer,
		ReportID:      newReportID(),
		Tool:          Tool{Name: ToolName, Version: ToolVersion},
		CollectedAt:   now,
		Mode:          *mode,
		Host: Host{
			AnonymousAlias: aliasName,
			HostnameSHA256: hostnameHash,
			Arch:           normArch(runtime.GOARCH),
			KernelRelease:  osValues["KERNEL"],
			OSName:         osValues["NAME"],
			OSVersion:      osValues["VERSION_ID"],
			CollectedBy:    nonEmpty(*authorizedBy, os.Getenv("USER")),
		},
		Authorization: Authorization{
			DeclaredBy:         nonEmpty(*authorizedBy, "未声明"),
			Scope:              splitCSV(*scope),
			DeepModeAuthorized: *mode == "deep",
			Notes:              fmt.Sprintf("offline=%v os=%s", *offline, osSignature),
		},
		Facts:    builder.Facts(),
		Warnings: warnings,
	}
	if report.Host.KernelRelease == "" {
		for _, fact := range report.Facts {
			if fact.FactKey == "os.kernel_release" && fact.Status == StatusCollected {
				report.Host.KernelRelease, _ = fact.Value.(string)
			}
		}
	}

	if *preview {
		printPreview(report, *offline)
		return
	}

	data, err := json.MarshalIndent(report, "", "  ")
	if err != nil {
		fmt.Fprintln(os.Stderr, "序列化报告失败:", err)
		os.Exit(1)
	}
	if *printOnly {
		fmt.Println(string(data))
		return
	}
	if err := os.WriteFile(*output, data, 0o600); err != nil {
		fmt.Fprintln(os.Stderr, "写入报告失败:", err)
		os.Exit(1)
	}
	collected := 0
	for _, fact := range report.Facts {
		if fact.Status == StatusCollected {
			collected++
		}
	}
	fmt.Printf("采集完成: report_id=%s facts=%d collected=%d warnings=%d output=%s\n",
		report.ReportID, len(report.Facts), collected, len(warnings), *output)
}

func printPreview(report Report, offline bool) {
	fmt.Printf("脱敏预览（不写文件）: report_id=%s arch=%s os=%s offline=%v\n",
		report.ReportID, report.Host.Arch, report.Host.OSName, offline)
	counts := map[string]int{}
	for _, fact := range report.Facts {
		counts[fact.Status]++
		// 预览只输出键、状态与类型，不输出事实值，避免把主机名/路径/配置内容带到终端
		fmt.Printf("  %-52s %-14s %s\n", fact.FactKey, fact.Status, fact.ValueType)
	}
	fmt.Printf("facts=%d status=%v warnings=%d\n", len(report.Facts), counts, len(report.Warnings))
	raw, _ := json.Marshal(report)
	markers := []string{"BEGIN OPENSSH PRIVATE KEY", "BEGIN RSA PRIVATE KEY", "password=", "PASSWORD="}
	leaks := 0
	for _, marker := range markers {
		if bytes.Contains(raw, []byte(marker)) {
			leaks++
		}
	}
	fmt.Printf("sensitive_markers=%d\n", leaks)
}

func nonEmpty(value, fallback string) string {
	if strings.TrimSpace(value) != "" {
		return value
	}
	return fallback
}
