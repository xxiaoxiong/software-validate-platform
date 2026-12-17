package main

import (
	"fmt"
	"strings"
	"time"
)

// 隔离实现：每实例独立 libvirt NAT 网络 + 独立 iptables 链。
// 默认拒绝出站；仅放行 DHCP/DNS（走 INPUT）与显式 allowlist；宿主管理地址与其他 Guest 子网始终丢弃。
// 不能只依赖 libvirt 默认 NAT 就声称隔离（任务书 P4-08）。

// iptRaw 直接执行 iptables -t <table> <args...>。
func iptRaw(table string, args ...string) (string, error) {
	full := append([]string{"-t", table}, args...)
	return runCmd(30*time.Second, "iptables", full...)
}

// iptRule 执行 iptables -t <table> <op> <chain> <rule...>；op 为 -A/-I/-C/-D。
func iptRule(table, op, chain string, rule ...string) (string, error) {
	args := append([]string{op, chain}, rule...)
	return iptRaw(table, args...)
}

func iptRuleExists(table, chain string, rule ...string) bool {
	_, err := iptRule(table, "-C", chain, rule...)
	return err == nil
}

func ensureChain(table, chain string) error {
	if _, err := iptRaw(table, "-n", "-L", chain); err == nil {
		return nil
	}
	_, err := iptRaw(table, "-N", chain)
	if err != nil && !strings.Contains(err.Error(), "exists") {
		return err
	}
	return nil
}

func flushChain(table, chain string) {
	_, _ = iptRaw(table, "-F", chain)
}

func deleteChain(table, chain string) {
	_, _ = iptRaw(table, "-F", chain)
	_, _ = iptRaw(table, "-X", chain)
}

func isolationChain(rec *domainRecord) string { return "VVP-" + rec.Bridge }

func hostIPv4Addresses() []string {
	out, err := runCmd(20*time.Second, "ip", "-4", "-o", "addr", "show")
	if err != nil {
		return nil
	}
	addrs := []string{}
	for _, line := range strings.Split(out, "\n") {
		fields := strings.Fields(line)
		for i, f := range fields {
			if f == "inet" && i+1 < len(fields) {
				addr := fields[i+1]
				if idx := strings.Index(addr, "/"); idx > 0 {
					addr = addr[:idx]
				}
				if addr != "" && !strings.HasPrefix(addr, "127.") {
					addrs = append(addrs, addr)
				}
			}
		}
	}
	return addrs
}

// ensureIsolation 重建该沙箱的隔离链（幂等：先 flush 再按当前配置写入）。
func ensureIsolation(rec *domainRecord, cfg NetworkConfig, node *nodeState) error {
	if err := ensureChain("filter", "VVP-ISO"); err != nil {
		return err
	}
	if !iptRuleExists("filter", "FORWARD", "-j", "VVP-ISO") {
		if _, err := iptRule("filter", "-I", "FORWARD", "-j", "VVP-ISO"); err != nil {
			return err
		}
	}
	// libvirt 会在 FORWARD 中追加 LIBVIRT_FWI 链（-o vbpN 且非 ESTABLISHED 的连接被 REJECT），
	// 它位于 VVP-ISO 之后。relay 的 DNAT 属于“新建连接”，若不在此显式放行，
	// 外部访问宿主 relay 端口会被 LIBVIRT_FWI 拒绝（实测：SYN 被 DNAT 后不出现于 vbpN）。
	if !iptRuleExists("filter", "VVP-ISO", "-m", "conntrack", "--ctstate", "DNAT", "-d", node.Config.SubnetPrefix+".0.0/16", "-j", "ACCEPT") {
		if _, err := iptRule("filter", "-A", "VVP-ISO", "-m", "conntrack", "--ctstate", "DNAT", "-d", node.Config.SubnetPrefix+".0.0/16", "-j", "ACCEPT"); err != nil {
			return err
		}
	}
	chain := isolationChain(rec)
	if err := ensureChain("filter", chain); err != nil {
		return err
	}
	flushChain("filter", chain)
	if !iptRuleExists("filter", "VVP-ISO", "-i", rec.Bridge, "-j", chain) {
		if _, err := iptRule("filter", "-I", "VVP-ISO", "-i", rec.Bridge, "-j", chain); err != nil {
			return err
		}
	}

	add := func(rule ...string) error {
		_, err := iptRule("filter", "-A", chain, rule...)
		return err
	}
	if err := add("-m", "conntrack", "--ctstate", "RELATED,ESTABLISHED", "-j", "ACCEPT"); err != nil {
		return err
	}
	if err := add("-d", subnetCIDR(rec, node), "-j", "ACCEPT"); err != nil {
		return err
	}
	// 其他 Guest 子网一律丢弃（跨沙箱隔离）
	if err := add("-d", node.Config.SubnetPrefix+".0.0/16", "-j", "DROP"); err != nil {
		return err
	}
	// 宿主管理地址始终不可达
	for _, addr := range hostIPv4Addresses() {
		if strings.HasPrefix(addr, node.Config.SubnetPrefix+".") {
			continue
		}
		if err := add("-d", addr, "-j", "DROP"); err != nil {
			return err
		}
	}
	if err := add("-d", "169.254.0.0/16", "-j", "DROP"); err != nil {
		return err
	}
	if err := add("-d", "224.0.0.0/4", "-j", "DROP"); err != nil {
		return err
	}
	if cfg.Mode == "allowlist" {
		for _, rule := range cfg.Egress {
			args := []string{"-d", rule.CIDR}
			if len(rule.Ports) > 0 {
				portList := make([]string, 0, len(rule.Ports))
				for _, p := range rule.Ports {
					portList = append(portList, fmt.Sprintf("%d", p))
				}
				args = append(args, "-p", "tcp", "-m", "multiport", "--dports", strings.Join(portList, ","))
			}
			args = append(args, "-j", "ACCEPT")
			if err := add(args...); err != nil {
				return err
			}
		}
	}
	if err := add("-j", "DROP"); err != nil {
		return err
	}
	return ensureIngressIsolation(rec)
}

// ensureIngressIsolation 限制 Guest 只能访问宿主机的 DHCP/DNS，
// 避免 Guest 直接触达节点上的管理端口（libvirt/docker/Agent 等）。
func ensureIngressIsolation(rec *domainRecord) error {
	chain := "VVP-" + rec.Bridge + "-IN"
	if err := ensureChain("filter", chain); err != nil {
		return err
	}
	flushChain("filter", chain)
	// 必须放行宿主主动发起连接的回落流量（例如平台通过 SSH 管理 Guest），
	// 否则 Guest 的回包会被 DROP，表现为“连接超时”。
	if err := add2(chain, "-m", "conntrack", "--ctstate", "RELATED,ESTABLISHED", "-j", "ACCEPT"); err != nil {
		return err
	}
	if err := add2(chain, "-p", "udp", "-m", "multiport", "--dports", "53,67,68", "-j", "ACCEPT"); err != nil {
		return err
	}
	if err := add2(chain, "-p", "tcp", "--dport", "53", "-j", "ACCEPT"); err != nil {
		return err
	}
	if err := add2(chain, "-p", "icmp", "-j", "ACCEPT"); err != nil {
		return err
	}
	if err := add2(chain, "-j", "DROP"); err != nil {
		return err
	}
	if !iptRuleExists("filter", "INPUT", "-i", rec.Bridge, "-j", chain) {
		if _, err := iptRule("filter", "-I", "INPUT", "1", "-i", rec.Bridge, "-j", chain); err != nil {
			return err
		}
	}
	return nil
}

func add2(chain string, rule ...string) error {
	_, err := iptRule("filter", "-A", chain, rule...)
	return err
}

// applyRelays 为 Guest 端口建立宿主端口 DNAT（预览网关使用）。
// 同时写 PREROUTING（外部进入）与 OUTPUT（节点本机进程访问 127.0.0.1 的场景）。
func applyRelays(rec *domainRecord, guestIP string, relays []Relay, node *nodeState) error {
	if len(relays) == 0 {
		return nil
	}
	// relay 流量必须做源地址转换：调用方可能来自与 Guest 内部网段冲突的地址
	// （实测：Docker Desktop 网关 172.17.0.1 与 Guest 内 docker0 的 172.17.0.0/16 冲突，
	//  Guest 的 SYN-ACK 被发往自身 docker0，连接表现为“空响应”）。
	if !iptRuleExists("nat", "POSTROUTING", "-o", rec.Bridge, "-m", "conntrack", "--ctstate", "DNAT", "-j", "MASQUERADE") {
		if _, err := iptRule("nat", "-I", "POSTROUTING", "1", "-o", rec.Bridge, "-m", "conntrack", "--ctstate", "DNAT", "-j", "MASQUERADE"); err != nil {
			return err
		}
	}
	for _, r := range relays {
		to := fmt.Sprintf("%s:%d", guestIP, r.GuestPort)
		for _, chain := range []string{"PREROUTING", "OUTPUT"} {
			rule := relayRule(chain, rec, r.HostPort, to)
			if iptRuleExists("nat", chain, rule...) {
				continue
			}
			if _, err := iptRule("nat", "-A", chain, rule...); err != nil {
				return err
			}
		}
	}
	return nil
}

// 只改指向本域、本机目的地址的规则。Guest 不得经宿主 relay 回流到其他沙箱。
func relayRule(chain string, rec *domainRecord, port int, to string) []string {
	rule := []string{"-m", "addrtype", "--dst-type", "LOCAL"}
	if chain == "PREROUTING" {
		rule = append(rule, "!", "-i", "vbp+")
	}
	return append(rule, "-p", "tcp", "--dport", fmt.Sprint(port), "-m", "comment",
		"--comment", rec.Name, "-j", "DNAT", "--to-destination", to)
}

func removeRelayRule(rec *domainRecord, hostPort int) {
	for _, r := range rec.Relays {
		if r.HostPort != hostPort || rec.GuestIP == "" {
			continue
		}
		for _, chain := range []string{"PREROUTING", "OUTPUT"} {
			rule := relayRule(chain, rec, hostPort, fmt.Sprintf("%s:%d", rec.GuestIP, r.GuestPort))
			_, _ = iptRule("nat", "-D", chain, rule...)
		}
	}
}

func teardownIsolation(rec *domainRecord) {
	_, _ = iptRule("nat", "-D", "POSTROUTING", "-o", rec.Bridge, "-m", "conntrack", "--ctstate", "DNAT", "-j", "MASQUERADE")
	chain := isolationChain(rec)
	inChain := chain + "-IN"
	_, _ = iptRule("filter", "-D", "INPUT", "-i", rec.Bridge, "-j", inChain)
	deleteChain("filter", inChain)
	_, _ = iptRule("filter", "-D", "VVP-ISO", "-i", rec.Bridge, "-j", chain)
	deleteChain("filter", chain)
	for _, r := range rec.Relays {
		removeRelayRule(rec, r.HostPort)
	}
}

func removeTaggedRelays(rec *domainRecord, ports map[string]bool) error {
	nat, err := iptRaw("nat", "-S")
	if err != nil {
		return err
	}
	// A previous attempt may have cleared GuestIP from the record. Match the persisted domain tag.
	for _, line := range strings.Split(nat, "\n") {
		fields := strings.Fields(line)
		if len(fields) < 4 || fields[0] != "-A" || (fields[1] != "OUTPUT" && fields[1] != "PREROUTING") {
			continue
		}
		port, owner := "", ""
		for i := 2; i+1 < len(fields); i++ {
			switch fields[i] {
			case "--comment":
				owner = strings.Trim(fields[i+1], `"`)
				fields[i+1] = owner
			case "--dport":
				port = fields[i+1]
			}
		}
		if owner == rec.Name && (ports == nil || ports[port]) {
			if _, err := iptRule("nat", "-D", fields[1], fields[2:]...); err != nil {
				return err
			}
		}
	}
	return nil
}

func cleanupIsolationRules(rec *domainRecord) error {
	if err := removeTaggedRelays(rec, nil); err != nil {
		return err
	}
	for _, table := range []string{"nat", "filter"} {
		out, err := iptRaw(table, "-S")
		if err != nil {
			return err
		}
		for _, line := range strings.Split(out, "\n") {
			for _, field := range strings.Fields(line) {
				switch strings.Trim(field, `"`) {
				case rec.Name, rec.Bridge, isolationChain(rec), isolationChain(rec) + "-IN":
					return fmt.Errorf("域 %s 的 %s 表仍有隔离或中继规则", rec.Name, table)
				}
			}
		}
	}
	return nil
}

// pruneIsolationChains 列出没有对应沙箱记录的残留链（供 Reaper 使用）。
func pruneIsolationChains(node *nodeState) []string {
	out, err := iptRaw("filter", "-S")
	if err != nil {
		return nil
	}
	active := map[string]bool{}
	node.mu.Lock()
	for _, rec := range node.Domains {
		active[isolationChain(rec)] = true
		active[isolationChain(rec)+"-IN"] = true
	}
	node.mu.Unlock()
	orphans := []string{}
	for _, line := range strings.Split(out, "\n") {
		fields := strings.Fields(line)
		if len(fields) < 2 {
			continue
		}
		chain := fields[1]
		if strings.HasPrefix(chain, "VVP-vbp") && !active[chain] {
			orphans = append(orphans, chain)
		}
	}
	return orphans
}
