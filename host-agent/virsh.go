package main

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"os/exec"
	"regexp"
	"strings"
	"time"
)

var regexpFeatureNames = regexp.MustCompile(`<feature policy='[a-z]+' name='([a-z0-9_]+)'`)

// runCmd 执行固定命令（参数由 Agent 内部生成，不接受调用方传入的命令或参数）。
func runCmd(timeout time.Duration, name string, args ...string) (string, error) {
	return runCmdInput(timeout, nil, name, args...)
}

func runCmdInput(timeout time.Duration, input io.Reader, name string, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Stdin = input
	var out, errb bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &errb
	err := cmd.Run()
	if ctx.Err() == context.DeadlineExceeded {
		return out.String(), fmt.Errorf("%s 超时(%s)", name, timeout)
	}
	if err != nil {
		return out.String(), fmt.Errorf("%s %s: %v: %s", name, strings.Join(args, " "), err, strings.TrimSpace(errb.String()))
	}
	return out.String(), nil
}

func virsh(timeout time.Duration, args ...string) (string, error) {
	full := append([]string{"-c", "qemu:///system"}, args...)
	return runCmd(timeout, "virsh", full...)
}

func virshMust(timeout time.Duration, args ...string) (string, error) {
	out, err := virsh(timeout, args...)
	if err != nil {
		return out, err
	}
	lower := strings.ToLower(out)
	for _, marker := range []string{"error:", "failed", "errexit"} {
		if strings.Contains(lower, marker) {
			return out, fmt.Errorf("virsh %s 报告失败: %s", strings.Join(args, " "), strings.TrimSpace(out))
		}
	}
	return out, nil
}

func domainState(name string) (string, error) {
	out, err := virsh(30*time.Second, "domstate", name)
	if err != nil {
		return "unknown", err
	}
	return strings.TrimSpace(out), nil
}

func domainExists(name string) bool {
	names, err := libvirtNames("list")
	return err == nil && names[name]
}

func libvirtNames(listCommand string) (map[string]bool, error) {
	out, err := virsh(30*time.Second, listCommand, "--all", "--name")
	if err != nil {
		return nil, err
	}
	names := make(map[string]bool)
	for _, line := range strings.Split(out, "\n") {
		if name := strings.TrimSpace(line); name != "" {
			names[name] = true
		}
	}
	return names, nil
}

func listNetworks() []string {
	out, err := virsh(30*time.Second, "net-list", "--all", "--name")
	if err != nil {
		return nil
	}
	names := []string{}
	for _, line := range strings.Split(out, "\n") {
		if v := strings.TrimSpace(line); v != "" {
			names = append(names, v)
		}
	}
	return names
}

// guestIPv4 优先使用 DHCP lease，其次 QEMU Guest Agent（Agent 仅辅助探测，可缺失）。
func guestIPv4(name string) []string {
	ips := []string{}
	seen := map[string]bool{}
	collect := func(out string) {
		for _, line := range strings.Split(out, "\n") {
			fields := strings.Fields(line)
			for _, f := range fields {
				candidate := strings.TrimSpace(f)
				if idx := strings.Index(candidate, "/"); idx > 0 {
					candidate = candidate[:idx]
				}
				if ipv4Shape(candidate) && !seen[candidate] && candidate != "127.0.0.1" {
					seen[candidate] = true
					ips = append(ips, candidate)
				}
			}
		}
	}
	if out, err := virsh(30*time.Second, "domifaddr", name, "--source", "lease"); err == nil {
		collect(out)
	}
	if len(ips) == 0 {
		if out, err := virsh(30*time.Second, "domifaddr", name, "--source", "agent"); err == nil {
			collect(out)
		}
	}
	if len(ips) == 0 {
		if out, err := virsh(30*time.Second, "domifaddr", name, "--source", "arp"); err == nil {
			collect(out)
		}
	}
	return ips
}

func ipv4Shape(value string) bool {
	parts := strings.Split(value, ".")
	if len(parts) != 4 {
		return false
	}
	for _, p := range parts {
		if p == "" || len(p) > 3 {
			return false
		}
		n := 0
		for _, r := range p {
			if r < '0' || r > '9' {
				return false
			}
			n = n*10 + int(r-'0')
		}
		if n > 255 {
			return false
		}
	}
	return true
}
