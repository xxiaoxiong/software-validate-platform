package main

// 指令探针：把机器码写入可执行内存并在独立子进程中执行。
// 目的：区分“Guest 报告的可见能力”和“实际执行结果”，不假设隐藏 flag 必然触发异常。
// 任何一个探针都不得在平台宿主机上执行：调用方必须是 Guest 内的采集器进程。

import (
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"syscall"
	"unsafe"
)

type ProbeDef struct {
	Name        string   `json:"name"`
	Instruction string   `json:"instruction"`
	HexBytes    string   `json:"hex"`
	AdvertisedBy []string `json:"advertised_by"`
}

type ProbeResult struct {
	Name         string `json:"name"`
	Instruction  string `json:"instruction"`
	Advertised   bool   `json:"advertised"`
	Executed     bool   `json:"executed"`
	Signal       string `json:"signal,omitempty"`
	ExitCode     int    `json:"exit_code"`
	Note         string `json:"note,omitempty"`
}

func probeDefinitions() []ProbeDef {
	switch runtime.GOARCH {
	case "amd64":
		return []ProbeDef{
			{Name: "sse2", Instruction: "movdqa xmm0, xmm0", HexBytes: "660f6fc0c3", AdvertisedBy: []string{"sse2"}},
			{Name: "popcnt", Instruction: "popcnt eax, eax", HexBytes: "f30fb8c0c3", AdvertisedBy: []string{"popcnt"}},
			{Name: "avx2", Instruction: "vpxor ymm0, ymm0, ymm0", HexBytes: "c5fdefc0c3", AdvertisedBy: []string{"avx", "avx2"}},
			{Name: "avx512f", Instruction: "vpxord zmm0, zmm0, zmm0", HexBytes: "62f17d48efc0c3", AdvertisedBy: []string{"avx512f"}},
			{Name: "aes", Instruction: "aesenc xmm0, xmm0", HexBytes: "660f38dcc0c3", AdvertisedBy: []string{"aes"}},
			{Name: "fma", Instruction: "vfmadd132ps ymm0, ymm1, ymm2", HexBytes: "c4e27598c2c3", AdvertisedBy: []string{"fma"}},
			{Name: "bmi2", Instruction: "pdep eax, eax, eax (VEX)", HexBytes: "c4e27bf5c0c3", AdvertisedBy: []string{"bmi2"}},
		}
	case "arm64":
		return []ProbeDef{
			// arm64 走编译内建指令路径（见 probe_arm64.s），HexBytes 仅用于记录与反汇编核对：
			// go tool objdump 结果为 VADD V0.B16 / AESE V0.B16。
			{Name: "asimd", Instruction: "add v0.16b, v0.16b, v0.16b", HexBytes: "0084204e", AdvertisedBy: []string{"asimd"}},
			{Name: "aes", Instruction: "aese v0.16b, v0.16b", HexBytes: "0048284e", AdvertisedBy: []string{"aes"}},
		}
	default:
		return nil
	}
}

// executeRawCode 在可执行内存中运行机器码；进程若收到 SIGILL/SIGSEGV 会被父进程判定为“不支持”。
func executeRawCode(hexBytes string) error {
	code, err := hex.DecodeString(strings.ReplaceAll(hexBytes, " ", ""))
	if err != nil {
		return fmt.Errorf("非法机器码: %w", err)
	}
	const pageSize = 4096
	mem, err := syscall.Mmap(-1, 0, pageSize, syscall.PROT_READ|syscall.PROT_WRITE|syscall.PROT_EXEC,
		syscall.MAP_ANON|syscall.MAP_PRIVATE)
	if err != nil {
		return fmt.Errorf("无法分配可执行内存（可能启用了 W^X 限制）: %w", err)
	}
	defer syscall.Munmap(mem)
	copy(mem, code)
	// Go 的 func 值是 *funcval（首字为真实入口地址）。
	// 因此需要在独立内存中构造 funcval，再把它作为函数值调用。
	holder := new([2]uintptr)
	holder[0] = uintptr(unsafe.Pointer(&mem[0]))
	var fn func()
	*(*unsafe.Pointer)(unsafe.Pointer(&fn)) = unsafe.Pointer(holder)
	fn()
	runtime.KeepAlive(holder)
	return nil
}

// runProbeChild 是子进程入口：执行成功退出 0；非法指令会导致进程被信号终止。
func runProbeChild(name string) int {
	if os.Getenv("VVP_PROBE_CHILD") != "1" {
		fmt.Fprintln(os.Stderr, "probe-one 只允许由父进程以受限方式调用")
		return 3
	}
	for _, def := range probeDefinitions() {
		if def.Name == name {
			if fn, ok := compiledProbes[def.Name]; ok {
				// arm64：指令已编译进二进制，直接调用即可复现“执行/非法指令”结果。
				fn()
				return 0
			}
			if err := executeRawCode(def.HexBytes); err != nil {
				fmt.Fprintln(os.Stderr, err.Error())
				return 4
			}
			return 0
		}
	}
	fmt.Fprintf(os.Stderr, "未知探针: %s\n", name)
	return 5
}

func advertisedFlags() map[string]bool {
	advertised := map[string]bool{}
	content, err := readFileLimited("/proc/cpuinfo", 4*1024*1024)
	if err != nil {
		return advertised
	}
	for _, line := range strings.Split(content, "\n") {
		parts := strings.SplitN(line, ":", 2)
		if len(parts) != 2 {
			continue
		}
		key := strings.TrimSpace(parts[0])
		if key != "flags" && key != "Features" {
			continue
		}
		for _, flag := range strings.Fields(strings.ToLower(strings.TrimSpace(parts[1]))) {
			advertised[flag] = true
		}
		break
	}
	return advertised
}

func runProbeSuite() []ProbeResult {
	results := []ProbeResult{}
	advertised := advertisedFlags()
	self, err := os.Executable()
	if err != nil {
		self = os.Args[0]
	}
	for _, def := range probeDefinitions() {
		adv := false
		for _, flag := range def.AdvertisedBy {
			if advertised[flag] {
				adv = true
			}
		}
		cmd := exec.Command(self, "probe-one", def.Name)
		cmd.Env = append(os.Environ(), "VVP_PROBE_CHILD=1")
		output, runErr := cmd.CombinedOutput()
		result := ProbeResult{
			Name:        def.Name,
			Instruction: def.Instruction,
			Advertised:  adv,
			Executed:    runErr == nil,
			ExitCode:    0,
		}
		if runErr != nil {
			if exitErr, ok := runErr.(*exec.ExitError); ok {
				result.ExitCode = exitErr.ExitCode()
				if status, ok := exitErr.Sys().(syscall.WaitStatus); ok && status.Signaled() {
					result.Signal = status.Signal().String()
				}
			} else {
				result.ExitCode = -1
			}
			result.Note = strings.TrimSpace(string(output))
			if len(result.Note) > 300 {
				result.Note = result.Note[:300]
			}
		}
		if result.Executed && !adv {
			result.Note = appendNote(result.Note, "实际可执行但未在 /proc/cpuinfo 中声明（需核对采集口径）")
		}
		if !result.Executed && adv {
			result.Note = appendNote(result.Note, "报告能力与实际执行不一致：可见 flag 不代表指令未被禁止")
		}
		results = append(results, result)
	}
	return results
}

func probesAsJSON(results []ProbeResult) string {
	payload := map[string]any{"arch": normArch(runtime.GOARCH), "probes": results}
	data, _ := json.MarshalIndent(payload, "", "  ")
	return string(data)
}

func appendNote(existing, extra string) string {
	if existing == "" {
		return extra
	}
	return existing + "；" + extra
}
