package main

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

type handler struct {
	node *nodeState
}

func (h *handler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	path := strings.TrimSuffix(r.URL.Path, "/")
	if path == "" {
		path = "/"
	}
	switch {
	case path == "/healthz":
		writeJSON(w, http.StatusOK, map[string]any{"ok": true, "time": time.Now().UTC().Format(time.RFC3339)})
		return
	case path == "/v1/ping":
		writeJSON(w, http.StatusOK, PingResponse{
			OK: true, Version: agentVersion, NodeID: h.node.NodeID,
			Time: time.Now().UTC().Format(time.RFC3339), Caller: callerOf(r),
			OperationID: r.URL.Query().Get("operation_id"),
		})
		return
	case path == "/v1/node":
		writeJSON(w, http.StatusOK, h.node.nodeCapabilities())
		return
	case path == "/v1/capabilities":
		writeJSON(w, http.StatusOK, h.node.capabilities())
		return
	case path == "/v1/images":
		writeJSON(w, http.StatusOK, map[string]any{"images_dir": h.node.Config.ImagesDir, "images": h.node.listImages()})
		return
	case path == "/v1/images/verify":
		if r.Method != http.MethodPost {
			writeError(w, http.StatusMethodNotAllowed, "METHOD_NOT_ALLOWED", "只支持 POST", nil)
			return
		}
		var req ImageVerifyRequest
		if err := decodeBody(r, &req); err != nil {
			writeError(w, http.StatusBadRequest, "BAD_REQUEST", err.Error(), nil)
			return
		}
		if !reImageName.MatchString(req.Name) || !h.node.HasImage(req.Name) {
			writeError(w, http.StatusBadRequest, "IMAGE_NOT_REGISTERED", "镜像不在登记目录中", nil)
			return
		}
		actual, err := sha256File(filepath.Join(h.node.Config.ImagesDir, req.Name))
		if err != nil {
			writeError(w, http.StatusInternalServerError, "HASH_FAILED", err.Error(), nil)
			return
		}
		writeJSON(w, http.StatusOK, ImageVerifyResponse{Name: req.Name, Actual: actual, Match: strings.EqualFold(actual, req.ExpectedSHA)})
		return
	case path == "/v1/domains":
		switch r.Method {
		case http.MethodGet:
			writeJSON(w, http.StatusOK, map[string]any{"domains": h.listDomains()})
		case http.MethodPost:
			h.createDomain(w, r)
		default:
			writeError(w, http.StatusMethodNotAllowed, "METHOD_NOT_ALLOWED", "只支持 GET/POST", nil)
		}
		return
	case path == "/v1/reconcile":
		h.reconcile(w, r)
		return
	case strings.HasPrefix(path, "/v1/domains/"):
		rest := strings.TrimPrefix(path, "/v1/domains/")
		parts := strings.Split(rest, "/")
		name := parts[0]
		if !reDomainName.MatchString(name) {
			writeError(w, http.StatusBadRequest, "BAD_DOMAIN_NAME", "非法域名", nil)
			return
		}
		action := ""
		if len(parts) > 1 {
			action = parts[1]
		}
		h.domainRoute(w, r, name, action)
		return
	}
	writeError(w, http.StatusNotFound, "NOT_FOUND", "未知路径: "+path, nil)
}

func (h *handler) domainRoute(w http.ResponseWriter, r *http.Request, name, action string) {
	switch action {
	case "":
		if r.Method == http.MethodGet {
			h.inspectDomain(w, name)
			return
		}
		if r.Method == http.MethodDelete {
			h.deleteDomain(w, r, name)
			return
		}
		writeError(w, http.StatusMethodNotAllowed, "METHOD_NOT_ALLOWED", "只支持 GET/DELETE", nil)
	case "start":
		h.simpleAction(w, r, name, "start")
	case "stop":
		h.stopDomain(w, r, name)
	case "reset":
		h.resetDomain(w, r, name)
	case "revoke-egress":
		h.revokeDomainEgress(w, r, name)
	case "snapshot":
		h.snapshotDomain(w, r, name)
	case "restore":
		h.restoreDomain(w, r, name)
	case "relays":
		h.relayAction(w, r, name)
	case "wait-ip":
		h.waitIP(w, r, name)
	case "serial":
		h.serialTail(w, r, name)
	default:
		writeError(w, http.StatusNotFound, "NOT_FOUND", "未知操作: "+action, nil)
	}
}

func (h *handler) listDomains() []DomainSummary {
	h.node.mu.Lock()
	records := make([]*domainRecord, 0, len(h.node.Domains))
	for _, rec := range h.node.Domains {
		records = append(records, rec)
	}
	h.node.mu.Unlock()
	sort.Slice(records, func(i, j int) bool { return records[i].CreatedAt < records[j].CreatedAt })
	out := make([]DomainSummary, 0, len(records))
	for _, rec := range records {
		out = append(out, h.summary(rec))
	}
	return out
}

func (h *handler) summary(rec *domainRecord) DomainSummary {
	state, _ := domainState(rec.Name)
	ips := guestIPv4(rec.Name)
	ip := rec.GuestIP
	if len(ips) > 0 {
		ip = ips[0]
	}
	key, _ := os.ReadFile(filepath.Join(h.node.Config.StateDir, "seed", rec.Name, "host.pub"))
	return DomainSummary{
		SSHHostKey: strings.TrimSpace(string(key)),
		Name:       rec.Name, SandboxID: rec.SandboxID, State: strings.TrimSpace(state),
		Arch: rec.Arch, Virt: rec.Virt, VCPU: rec.VCPU, MemoryMiB: rec.MemoryMiB,
		IP: ip, Network: rec.Network, OverlayPath: rec.OverlayPath, SeedPath: rec.SeedPath,
		SerialLog: rec.SerialLog, CPUModel: rec.CPUModel, CPUBaseline: rec.CPUBaseline,
		Relays: rec.Relays, CreatedAt: rec.CreatedAt, Managed: true,
		DataDiskPath: rec.DataDiskPath, DataDiskGiB: rec.DataDiskGiB, DataDiskFSType: rec.DataDiskFSType,
		DataDiskMount: rec.DataDiskMount, SELinuxMode: rec.SELinuxMode, AppArmor: rec.AppArmor,
		Packages: rec.Packages,
	}
}

func (h *handler) inspectDomain(w http.ResponseWriter, name string) {
	h.node.mu.Lock()
	rec, ok := h.node.Domains[name]
	h.node.mu.Unlock()
	if !ok {
		writeError(w, http.StatusNotFound, "DOMAIN_NOT_FOUND", "未登记的域名: "+name, nil)
		return
	}
	xml, _ := virsh(30*time.Second, "dumpxml", name)
	uuid, _ := virsh(30*time.Second, "domuuid", name)
	detail := DomainDetail{
		DomainSummary: h.summary(rec),
		XML:           strings.TrimSpace(xml),
		SeedISO:       rec.SeedPath,
		DiskInfo:      overlayInfo(rec.OverlayPath),
		DomainTyp:     rec.Virt,
		UUID:          strings.TrimSpace(uuid),
	}
	detail.GuestIPs = guestIPv4(name)
	writeJSON(w, http.StatusOK, detail)
}

func (h *handler) createDomain(w http.ResponseWriter, r *http.Request) {
	var req CreateDomainRequest
	if err := decodeBody(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "BAD_REQUEST", err.Error(), nil)
		return
	}
	if existing, ok := h.node.loadOperation(req.OperationID); ok {
		w.Header().Set("X-VVP-Idempotent-Replay", "1")
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write(existing)
		return
	}
	if err := validateCreate(&req, h.node); err != nil {
		writeError(w, http.StatusBadRequest, "VALIDATION_FAILED", err.Error(), map[string]any{"field": err.Error()})
		return
	}

	h.node.mu.Lock()
	if _, exists := h.node.Domains[req.Name]; exists {
		h.node.mu.Unlock()
		writeError(w, http.StatusConflict, "DOMAIN_EXISTS", "同名沙箱已存在: "+req.Name, nil)
		return
	}
	if h.node.domainCountLocked() >= h.node.Config.MaxDomains {
		h.node.mu.Unlock()
		writeError(w, http.StatusTooManyRequests, "CAPACITY_EXCEEDED", "节点沙箱数已达上限", map[string]any{"max_domains": h.node.Config.MaxDomains})
		return
	}
	for _, existing := range h.node.Domains {
		for _, reserved := range existing.Relays {
			for _, requested := range req.Relays {
				if reserved.HostPort == requested.HostPort {
					h.node.mu.Unlock()
					writeError(w, http.StatusConflict, "RELAY_IN_USE", "中继端口已预留", nil)
					return
				}
			}
		}
	}
	idx := h.node.nextSubnetIndexLocked()
	rec := &domainRecord{
		creating: true,
		Policy:   req.Network, Name: req.Name, SandboxID: req.SandboxID, Arch: req.Arch, Virt: req.Virt,
		VCPU: req.VCPU, MemoryMiB: req.MemoryMiB, DiskGiB: req.DiskGiB, BaseImage: req.BaseImage,
		OverlayPath: filepath.Join(h.node.Config.ImagesDir, req.Name+"-overlay.qcow2"),
		SerialLog:   filepath.Join(h.node.Config.StateDir, "logs", req.Name+"-serial.log"),
		Network:     fmt.Sprintf("vvpnet%d", idx),
		Bridge:      fmt.Sprintf("vbp%d", idx),
		SubnetIndex: idx,
		Relays:      req.Relays,
		Metadata:    req.Metadata,
		CreatedAt:   time.Now().UTC().Format(time.RFC3339),
	}
	if req.CPU.Mode == "model" {
		rec.CPUModel = req.CPU.Model
	} else {
		rec.CPUBaseline = req.CPU.Baseline
	}
	if req.DataDisk != nil {
		rec.DataDiskPath = filepath.Join(h.node.Config.ImagesDir, req.Name+"-data.qcow2")
		rec.DataDiskGiB = req.DataDisk.GiB
		rec.DataDiskFSType = req.DataDisk.FSType
		rec.DataDiskMount = req.DataDisk.MountPoint
	}
	if req.Security != nil {
		rec.SELinuxMode = req.Security.SELinuxMode
		rec.AppArmor = req.Security.AppArmor
	}
	rec.Packages = req.CloudInit.Packages
	h.node.Domains[req.Name] = rec
	_ = h.node.persistRecordsLocked()
	h.node.mu.Unlock()
	defer func() {
		h.node.mu.Lock()
		rec.creating = false
		h.node.mu.Unlock()
	}()

	started := time.Now()
	notes := []string{}
	cleanup := func() { _ = h.removeDomainResources(rec, false) }

	if err := ensureNetwork(rec, h.node); err != nil {
		cleanup()
		writeError(w, http.StatusInternalServerError, "NETWORK_CREATE_FAILED", err.Error(), nil)
		return
	}
	// 串口日志文件先建好并放开权限，libvirt 会把 chardev 文件 chown 给 qemu 用户。
	if err := os.MkdirAll(filepath.Dir(rec.SerialLog), 0o755); err == nil {
		if f, ferr := os.OpenFile(rec.SerialLog, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644); ferr == nil {
			_ = f.Close()
		}
	}
	if err := createOverlay(rec, h.node); err != nil {
		cleanup()
		writeError(w, http.StatusInternalServerError, "OVERLAY_CREATE_FAILED", err.Error(), nil)
		return
	}
	if rec.DataDiskPath != "" {
		if err := createDataDisk(rec); err != nil {
			cleanup()
			writeError(w, http.StatusInternalServerError, "DATA_DISK_CREATE_FAILED", err.Error(), nil)
			return
		}
	}
	seed, err := writeSeed(rec, &req.CloudInit, h.node)
	if err != nil {
		cleanup()
		writeError(w, http.StatusInternalServerError, "SEED_CREATE_FAILED", err.Error(), nil)
		return
	}
	rec.SeedPath = seed

	xml := buildDomainXML(rec, req.CPU, h.node)
	xmlPath := filepath.Join(h.node.Config.StateDir, "xml", rec.Name+".xml")
	if err := os.MkdirAll(filepath.Dir(xmlPath), 0o755); err != nil {
		cleanup()
		writeError(w, http.StatusInternalServerError, "STATE_DIR_FAILED", err.Error(), nil)
		return
	}
	if err := os.WriteFile(xmlPath, []byte(xml), 0o600); err != nil {
		cleanup()
		writeError(w, http.StatusInternalServerError, "STATE_DIR_FAILED", err.Error(), nil)
		return
	}
	if _, err := virsh(120*time.Second, "define", xmlPath); err != nil {
		cleanup()
		writeError(w, http.StatusInternalServerError, "DEFINE_FAILED", err.Error(), nil)
		return
	}
	if err := h.refreshDomainIsolation(rec); err != nil {
		cleanup()
		writeError(w, http.StatusInternalServerError, "ISOLATION_FAILED", err.Error(), nil)
		return
	}
	if err := startDomain(rec.Name); err != nil {
		cleanup()
		writeError(w, http.StatusInternalServerError, "START_FAILED", err.Error(), nil)
		return
	}
	timeout := 240
	if rec.Virt == "tcg" {
		timeout = 1500
	}
	ip := h.waitForIP(rec.Name, timeout)
	if ip == "" {
		notes = append(notes, "在超时时间内未取得 Guest IP（可通过 /serial 检查启动日志）")
	} else {
		rec.GuestIP = ip
		if len(rec.Relays) > 0 {
			if err := applyRelays(rec, ip, rec.Relays, h.node); err != nil {
				notes = append(notes, "relay 规则写入失败: "+err.Error())
			}
		}
	}
	h.node.mu.Lock()
	_ = h.node.persistRecordsLocked()
	h.node.mu.Unlock()

	detail := DomainDetail{DomainSummary: h.summary(rec), XML: xml, SeedISO: rec.SeedPath, DiskInfo: overlayInfo(rec.OverlayPath), DomainTyp: rec.Virt}
	detail.Notes = notes
	payload, _ := json.Marshal(detail)
	h.node.saveOperation(req.OperationID, payload)
	h.appendOperationLog(req.OperationID, callerOf(r), "create", rec.Name, started, notes)
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(http.StatusCreated)
	_, _ = w.Write(payload)
}

func (h *handler) waitForIP(name string, seconds int) string {
	deadline := time.Now().Add(time.Duration(seconds) * time.Second)
	for time.Now().Before(deadline) {
		if ips := guestIPv4(name); len(ips) > 0 {
			return ips[0]
		}
		time.Sleep(2 * time.Second)
	}
	return ""
}

func (h *handler) waitIP(w http.ResponseWriter, r *http.Request, name string) {
	seconds := 120
	if v := r.URL.Query().Get("timeout"); v != "" {
		fmt.Sscanf(v, "%d", &seconds)
	}
	if seconds < 10 || seconds > 1800 {
		writeError(w, http.StatusBadRequest, "BAD_TIMEOUT", "timeout 必须在 10-1800 秒", nil)
		return
	}
	started := time.Now()
	ip := h.waitForIP(name, seconds)
	h.node.mu.Lock()
	rec, ok := h.node.Domains[name]
	if ok && ip != "" {
		rec.GuestIP = ip
		_ = h.node.persistRecordsLocked()
	}
	h.node.mu.Unlock()
	if !ok {
		writeError(w, http.StatusNotFound, "DOMAIN_NOT_FOUND", "未登记的域名", nil)
		return
	}
	writeJSON(w, http.StatusOK, GuestIPResponse{Name: name, IP: ip, All: guestIPv4(name), Waited: time.Since(started).Seconds()})
}

func (h *handler) simpleAction(w http.ResponseWriter, r *http.Request, name, action string) {
	h.node.mu.Lock()
	rec, ok := h.node.Domains[name]
	h.node.mu.Unlock()
	if !ok {
		writeError(w, http.StatusNotFound, "DOMAIN_NOT_FOUND", "未登记的域名", nil)
		return
	}
	if action == "start" {
		if err := h.refreshDomainIsolation(rec); err != nil {
			writeError(w, http.StatusInternalServerError, "ISOLATION_FAILED", err.Error(), nil)
			return
		}
		if err := startDomain(name); err != nil {
			writeError(w, http.StatusConflict, "START_FAILED", err.Error(), nil)
			return
		}
		if rec.GuestIP == "" {
			if ip := h.waitForIP(name, 240); ip != "" {
				h.node.mu.Lock()
				rec.GuestIP = ip
				_ = h.node.persistRecordsLocked()
				h.node.mu.Unlock()
			}
		}
		if rec.GuestIP != "" {
			if err := applyRelays(rec, rec.GuestIP, rec.Relays, h.node); err != nil {
				writeError(w, http.StatusInternalServerError, "RELAY_FAILED", err.Error(), nil)
				return
			}
		}
	}
	writeJSON(w, http.StatusOK, h.summary(rec))
}

func (h *handler) refreshDomainIsolation(rec *domainRecord) error {
	h.node.mu.Lock()
	defer h.node.mu.Unlock()
	if h.node.Domains[rec.Name] != rec {
		return fmt.Errorf("沙箱记录已变化")
	}
	return ensureIsolation(rec, rec.Policy, h.node)
}

func (h *handler) revokeDomainEgress(w http.ResponseWriter, r *http.Request, name string) {
	if r.Method != http.MethodPost {
		writeError(w, http.StatusMethodNotAllowed, "METHOD_NOT_ALLOWED", "只支持 POST", nil)
		return
	}
	var req struct {
		SandboxID string `json:"sandbox_id"`
	}
	if err := decodeBody(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "BAD_REQUEST", err.Error(), nil)
		return
	}
	h.node.mu.Lock()
	defer h.node.mu.Unlock()
	rec := h.node.Domains[name]
	if rec == nil || req.SandboxID == "" || rec.SandboxID != req.SandboxID {
		writeError(w, http.StatusNotFound, "DOMAIN_NOT_FOUND", "未登记的沙箱", nil)
		return
	}
	if rec.Virt != "kvm" {
		writeError(w, http.StatusConflict, "INVALID_MODE", "此操作仅适用于 KVM Guest", nil)
		return
	}
	previous := rec.Policy
	rec.Policy = NetworkConfig{Mode: "isolated"}
	if err := h.node.persistRecordsLocked(); err != nil {
		rec.Policy = previous
		writeError(w, http.StatusInternalServerError, "STATE_SAVE_FAILED", err.Error(), nil)
		return
	}
	// Keep the narrowed policy on disk if applying it fails so a restart cannot reopen the allowlist.
	if err := ensureIsolation(rec, rec.Policy, h.node); err != nil {
		writeError(w, http.StatusInternalServerError, "ISOLATION_FAILED", err.Error(), nil)
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"name": name, "sandbox_id": rec.SandboxID, "mode": rec.Policy.Mode})
}

func (h *handler) stopDomain(w http.ResponseWriter, r *http.Request, name string) {
	h.node.mu.Lock()
	rec, ok := h.node.Domains[name]
	h.node.mu.Unlock()
	if !ok {
		writeError(w, http.StatusNotFound, "DOMAIN_NOT_FOUND", "未登记的域名", nil)
		return
	}
	force := r.URL.Query().Get("force") == "true"
	if err := shutdownDomain(name, !force); err != nil {
		writeError(w, http.StatusConflict, "STOP_FAILED", err.Error(), nil)
		return
	}
	h.clearRelays(rec)
	writeJSON(w, http.StatusOK, h.summary(rec))
}

func (h *handler) clearRelays(rec *domainRecord) {
	h.node.mu.Lock()
	defer h.node.mu.Unlock()
	kept := []Relay{}
	for _, relay := range rec.Relays {
		removeRelayRule(rec, relay.HostPort)
		if relay.GuestPort == h.node.Config.GuestSSHPort {
			kept = append(kept, relay)
		}
	}
	rec.Relays = kept
	rec.GuestIP = ""
	_ = h.node.persistRecordsLocked()
}

func (h *handler) resetDomain(w http.ResponseWriter, r *http.Request, name string) {
	h.node.mu.Lock()
	rec, ok := h.node.Domains[name]
	h.node.mu.Unlock()
	if !ok {
		writeError(w, http.StatusNotFound, "DOMAIN_NOT_FOUND", "未登记的域名", nil)
		return
	}
	h.clearRelays(rec)
	_, _ = virsh(120*time.Second, "destroy", name)
	if err := os.Remove(rec.OverlayPath); err != nil && !os.IsNotExist(err) {
		writeError(w, http.StatusInternalServerError, "RESET_FAILED", err.Error(), nil)
		return
	}
	if err := createOverlay(rec, h.node); err != nil {
		writeError(w, http.StatusInternalServerError, "RESET_FAILED", err.Error(), nil)
		return
	}
	if rec.DataDiskPath != "" {
		// 重置必须同时清空数据盘，否则“重置”后的 Guest 仍带着上次挂载的数据（P4-05 环境一致性）。
		_ = os.Remove(rec.DataDiskPath)
		if err := createDataDisk(rec); err != nil {
			writeError(w, http.StatusInternalServerError, "RESET_FAILED", err.Error(), nil)
			return
		}
	}
	if err := h.refreshDomainIsolation(rec); err != nil {
		writeError(w, http.StatusInternalServerError, "ISOLATION_FAILED", err.Error(), nil)
		return
	}
	if err := startDomain(name); err != nil {
		writeError(w, http.StatusInternalServerError, "RESET_START_FAILED", err.Error(), nil)
		return
	}
	h.node.mu.Lock()
	rec.GuestIP = ""
	h.node.mu.Unlock()
	ip := h.waitForIP(name, 300)
	if ip != "" {
		h.node.mu.Lock()
		rec.GuestIP = ip
		_ = h.node.persistRecordsLocked()
		h.node.mu.Unlock()
		_ = applyRelays(rec, ip, rec.Relays, h.node)
	}
	writeJSON(w, http.StatusOK, h.summary(rec))
}

func (h *handler) deleteDomain(w http.ResponseWriter, r *http.Request, name string) {
	h.node.mu.Lock()
	rec, ok := h.node.Domains[name]
	creating := ok && rec.creating
	h.node.mu.Unlock()
	if !ok {
		writeError(w, http.StatusNotFound, "DOMAIN_NOT_FOUND", "未登记的域名", nil)
		return
	}
	if creating {
		writeError(w, http.StatusConflict, "DOMAIN_CREATING", "执行节点仍在创建此沙箱，完成后可重试清理", nil)
		return
	}
	force := r.URL.Query().Get("force") != "false"
	if err := h.removeDomainResources(rec, !force); err != nil {
		writeError(w, http.StatusInternalServerError, "DOMAIN_CLEANUP_FAILED", err.Error(), nil)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"name": name, "deleted": true})
}

func (h *handler) removeDomainResources(rec *domainRecord, graceful bool) error {
	names, err := libvirtNames("list")
	if err != nil {
		return err
	}
	if names[rec.Name] {
		// Idempotent retries may start with an already stopped domain. Require its actual removal.
		_ = shutdownDomain(rec.Name, graceful)
		undefineErr := undefineDomain(rec.Name)
		names, err = libvirtNames("list")
		if err != nil {
			return err
		}
		if names[rec.Name] {
			return fmt.Errorf("域 %s 清理后仍存在: %v", rec.Name, undefineErr)
		}
	}
	teardownIsolation(rec)
	if err := removeNetwork(rec); err != nil {
		return err
	}
	if err := cleanupIsolationRules(rec); err != nil {
		return err
	}
	for _, path := range []string{rec.OverlayPath, rec.DataDiskPath, filepath.Join(h.node.Config.StateDir, "xml", rec.Name+".xml")} {
		if path != "" {
			if err := os.Remove(path); err != nil && !os.IsNotExist(err) {
				return err
			}
		}
	}
	if err := removeSeed(h.node, rec.Name); err != nil {
		return err
	}

	h.node.mu.Lock()
	defer h.node.mu.Unlock()
	delete(h.node.Domains, rec.Name)
	if err := h.node.persistRecordsLocked(); err != nil {
		h.node.Domains[rec.Name] = rec
		return err
	}
	return nil
}

func (h *handler) snapshotDomain(w http.ResponseWriter, r *http.Request, name string) {
	var req SnapshotRequest
	if err := decodeBody(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "BAD_REQUEST", err.Error(), nil)
		return
	}
	if !reSandboxID.MatchString(req.Name) {
		writeError(w, http.StatusBadRequest, "BAD_SNAPSHOT_NAME", "快照名只允许小写字母/数字/中划线", nil)
		return
	}
	desc := req.Description
	if desc == "" {
		desc = "vvp snapshot " + req.Name
	}
	out, err := virsh(300*time.Second, "snapshot-create-as", name, req.Name, "--description", desc)
	if err != nil {
		writeError(w, http.StatusConflict, "SNAPSHOT_FAILED", err.Error(), nil)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"name": name, "snapshot": req.Name, "output": strings.TrimSpace(out)})
}

func (h *handler) restoreDomain(w http.ResponseWriter, r *http.Request, name string) {
	var req SnapshotRequest
	if err := decodeBody(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "BAD_REQUEST", err.Error(), nil)
		return
	}
	out, err := virsh(300*time.Second, "snapshot-revert", name, req.Name)
	if err != nil {
		writeError(w, http.StatusConflict, "RESTORE_FAILED", err.Error(), nil)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"name": name, "snapshot": req.Name, "output": strings.TrimSpace(out)})
}

func (h *handler) relayAction(w http.ResponseWriter, r *http.Request, name string) {
	if r.Method != http.MethodPost {
		writeError(w, http.StatusMethodNotAllowed, "METHOD_NOT_ALLOWED", "只支持 POST", nil)
		return
	}
	var req RelayRequest
	if err := decodeBody(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "BAD_REQUEST", err.Error(), nil)
		return
	}
	h.node.mu.Lock()
	rec, ok := h.node.Domains[name]
	h.node.mu.Unlock()
	if !ok {
		writeError(w, http.StatusNotFound, "DOMAIN_NOT_FOUND", "未登记的域名", nil)
		return
	}
	ip := rec.GuestIP
	if len(req.Add) > 0 {
		if ip == "" {
			ip = h.waitForIP(name, 60)
		}
		if ip == "" {
			writeError(w, http.StatusConflict, "NO_GUEST_IP", "Guest 尚无 IP，无法建立 relay", nil)
			return
		}
	}
	ports := make(map[string]bool)
	for _, port := range req.RemovePorts {
		ports[fmt.Sprint(port)] = true
	}
	h.node.mu.Lock()
	defer h.node.mu.Unlock()
	if h.node.Domains[name] != rec {
		writeError(w, http.StatusNotFound, "DOMAIN_NOT_FOUND", "未登记的域名", nil)
		return
	}
	kept := []Relay{}
	for _, relay := range rec.Relays {
		if !ports[fmt.Sprint(relay.HostPort)] {
			kept = append(kept, relay)
		} else if relay.GuestPort == h.node.Config.GuestSSHPort {
			writeError(w, http.StatusBadRequest, "SSH_RELAY_REQUIRED", "沙箱 SSH 中继由生命周期管理", nil)
			return
		}
	}
	for _, add := range req.Add {
		if !inRange(add.HostPort, h.node.Config.RelayPortStart, h.node.Config.RelayPortEnd) {
			writeError(w, http.StatusBadRequest, "BAD_RELAY_PORT", "宿主端口超出 relay 池", nil)
			return
		}
		if add.GuestPort < 1 || add.GuestPort > 65535 {
			writeError(w, http.StatusBadRequest, "BAD_RELAY_PORT", "Guest 端口非法", nil)
			return
		}
		kept = append(kept, add)
	}
	if len(kept) > h.node.Config.MaxRelaysPerDomain {
		writeError(w, http.StatusBadRequest, "TOO_MANY_RELAYS", "relay 数量超限", nil)
		return
	}
	// 宿主端口必须全局唯一：DNAT 规则按端口顺序匹配，重复端口会让后者永不生效，
	// 实测表现为“SSH relay 抢到预览端口，网关收到 SSH banner 而非 HTTP”。
	final := make([]Relay, 0, len(kept))
	seen := map[int]Relay{}
	for _, relay := range kept {
		if prev, dup := seen[relay.HostPort]; dup {
			if prev.GuestPort == relay.GuestPort {
				continue
			}
			writeError(w, http.StatusConflict, "RELAY_PORT_IN_USE",
				fmt.Sprintf("宿主端口 %d 在本域已映射到 Guest %d，不能再映射到 %d", relay.HostPort, prev.GuestPort, relay.GuestPort), nil)
			return
		}
		seen[relay.HostPort] = relay
		final = append(final, relay)
	}
	clash := ""
	for otherName, other := range h.node.Domains {
		if otherName == name {
			continue
		}
		for _, relay := range other.Relays {
			if _, dup := seen[relay.HostPort]; dup {
				clash = fmt.Sprintf("宿主端口 %d 已被域 %s 占用", relay.HostPort, otherName)
			}
		}
	}
	if clash != "" {
		writeError(w, http.StatusConflict, "RELAY_PORT_IN_USE", clash, nil)
		return
	}
	if len(ports) > 0 {
		if err := removeTaggedRelays(rec, ports); err != nil {
			writeError(w, http.StatusInternalServerError, "RELAY_FAILED", err.Error(), nil)
			return
		}
	}
	if len(req.Add) > 0 {
		if err := applyRelays(rec, ip, final, h.node); err != nil {
			writeError(w, http.StatusInternalServerError, "RELAY_FAILED", err.Error(), nil)
			return
		}
	}
	previous, previousIP := rec.Relays, rec.GuestIP
	rec.Relays = final
	if len(req.Add) > 0 {
		rec.GuestIP = ip
	}
	if err := h.node.persistRecordsLocked(); err != nil {
		rec.Relays, rec.GuestIP = previous, previousIP
		writeError(w, http.StatusInternalServerError, "RELAY_FAILED", err.Error(), nil)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"name": name, "ip": ip, "relays": final})
}

func (h *handler) serialTail(w http.ResponseWriter, r *http.Request, name string) {
	h.node.mu.Lock()
	rec, ok := h.node.Domains[name]
	h.node.mu.Unlock()
	if !ok {
		writeError(w, http.StatusNotFound, "DOMAIN_NOT_FOUND", "未登记的域名", nil)
		return
	}
	limit := 200
	if v := r.URL.Query().Get("tail"); v != "" {
		fmt.Sscanf(v, "%d", &limit)
	}
	if limit < 1 || limit > 5000 {
		limit = 200
	}
	data, err := os.ReadFile(rec.SerialLog)
	if err != nil {
		writeError(w, http.StatusNotFound, "NO_SERIAL_LOG", "没有串口日志", nil)
		return
	}
	lines := strings.Split(strings.TrimRight(string(data), "\n"), "\n")
	if len(lines) > limit {
		lines = lines[len(lines)-limit:]
	}
	writeJSON(w, http.StatusOK, SerialTailResponse{Name: name, Lines: lines, Path: rec.SerialLog})
}

func (h *handler) reconcile(w http.ResponseWriter, r *http.Request) {
	live, err := libvirtNames("list")
	if err != nil {
		writeError(w, http.StatusServiceUnavailable, "RECONCILE_FAILED", err.Error(), nil)
		return
	}
	// Keep records for cleanup retries when the domain itself has already disappeared.
	missing := []string{}
	h.node.mu.Lock()
	for name := range h.node.Domains {
		if !live[name] {
			missing = append(missing, name)
		}
	}
	h.node.mu.Unlock()
	sort.Strings(missing)

	domains := h.listDomains()
	known := map[string]bool{}
	for _, d := range domains {
		known[d.Name] = true
	}
	orphanDomains := []string{}
	for nm := range live {
		if strings.HasPrefix(nm, "vvp-") && !known[nm] {
			orphanDomains = append(orphanDomains, nm)
		}
	}
	sort.Strings(orphanDomains)
	entries, _ := os.ReadDir(h.node.Config.ImagesDir)
	orphanOverlays := []string{}
	for _, e := range entries {
		nm := e.Name()
		for _, suffix := range []string{"-overlay.qcow2", "-data.qcow2"} {
			if !strings.HasSuffix(nm, suffix) {
				continue
			}
			base := strings.TrimSuffix(nm, suffix)
			if !known[base] {
				orphanOverlays = append(orphanOverlays, nm)
			}
		}
	}
	orphanNetworks := []string{}
	for _, net := range listNetworks() {
		if strings.HasPrefix(net, "vvpnet") {
			matched := false
			h.node.mu.Lock()
			for _, rec := range h.node.Domains {
				if rec.Network == net {
					matched = true
				}
			}
			h.node.mu.Unlock()
			if !matched {
				orphanNetworks = append(orphanNetworks, net)
			}
		}
	}
	writeJSON(w, http.StatusOK, ReconcileResponse{
		OperationID: r.URL.Query().Get("operation_id"), Domains: domains, Missing: missing,
		OrphanDomains: orphanDomains, OrphanOverlays: orphanOverlays, OrphanNetworks: orphanNetworks,
		ImagesDir: h.node.Config.ImagesDir, StateDir: h.node.Config.StateDir,
		CollectedAt: time.Now().UTC().Format(time.RFC3339),
	})
}

func (h *handler) appendOperationLog(opID, caller, action, target string, started time.Time, notes []string) {
	entry := map[string]any{
		"operation_id": opID, "caller": caller, "action": action, "target": target,
		"started_at":  started.UTC().Format(time.RFC3339Nano),
		"duration_ms": time.Since(started).Milliseconds(),
		"notes":       notes,
	}
	data, _ := json.Marshal(entry)
	f, err := os.OpenFile(filepath.Join(h.node.Config.StateDir, "operations.log"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		return
	}
	defer f.Close()
	_, _ = f.Write(append(data, '\n'))
}

func decodeBody(r *http.Request, target any) error {
	body, err := io.ReadAll(io.LimitReader(r.Body, 256*1024))
	if err != nil {
		return fmt.Errorf("读取请求失败: %w", err)
	}
	if len(body) == 0 {
		return fmt.Errorf("请求体为空")
	}
	decoder := json.NewDecoder(strings.NewReader(string(body)))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(target); err != nil {
		return fmt.Errorf("请求 JSON 非法: %w", err)
	}
	return nil
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}

func writeError(w http.ResponseWriter, status int, code, message string, details map[string]any) {
	writeJSON(w, status, ErrorBody{ErrorCode: code, Message: message, Details: details})
}
