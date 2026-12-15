package main

import (
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"
)

const agentVersion = "1.0.0"

func main() {
	cfg := loadConfig()
	if cfg.TokenFile != "" {
		data, err := os.ReadFile(cfg.TokenFile)
		if err != nil {
			log.Fatalf("读取 token 文件失败: %v", err)
		}
		cfg.Token = strings.TrimSpace(string(data))
	}
	if cfg.TCPAddr != "" && len(cfg.Token) < 16 {
		log.Fatalf("启用 TCP 监听时必须提供至少 16 字符的 Bearer token")
	}
	for _, dir := range []string{cfg.StateDir, filepath.Join(cfg.StateDir, "logs"), filepath.Join(cfg.StateDir, "xml"), cfg.ImagesDir} {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			log.Fatalf("创建目录失败 %s: %v", dir, err)
		}
	}
	// Guest 出站需要转发能力；默认拒绝由每实例 iptables 链实现。
	if _, err := runCmd(10*time.Second, "sysctl", "-w", "net.ipv4.ip_forward=1"); err != nil {
		log.Printf("警告: 无法开启 ip_forward: %v", err)
	}

	node := newState(cfg)
	hdlr := &handler{node: node}

	allowed := map[string]bool{}
	for _, caller := range cfg.AllowedCallers {
		allowed[caller] = true
	}

	var server *http.Server
	instrumented := func(isTCP bool) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			started := time.Now()
			recorder := &statusRecorder{ResponseWriter: w, status: 200}
			caller := r.Header.Get("X-VVP-Caller")
			if caller == "" {
				caller = "local"
			}
			if !allowed[caller] {
				writeError(recorder, http.StatusForbidden, "CALLER_NOT_ALLOWED", "调用方未登记: "+caller, nil)
				logRequest(isTCP, caller, r, recorder.status, started, "rejected")
				return
			}
			if isTCP {
				auth := r.Header.Get("Authorization")
				token := strings.TrimPrefix(auth, "Bearer ")
				if !strings.HasPrefix(auth, "Bearer ") || subtle.ConstantTimeCompare([]byte(token), []byte(cfg.Token)) != 1 {
					writeError(recorder, http.StatusUnauthorized, "UNAUTHORIZED", "Bearer token 无效", nil)
					logRequest(isTCP, caller, r, recorder.status, started, "unauthorized")
					return
				}
			}
			hdlr.ServeHTTP(recorder, r)
			logRequest(isTCP, caller, r, recorder.status, started, "")
		})
	}

	server = &http.Server{
		Handler:           instrumented(false),
		ReadHeaderTimeout: 15 * time.Second,
		ReadTimeout:       60 * time.Second,
		IdleTimeout:       120 * time.Second,
	}

	_ = os.Remove(cfg.SocketPath)
	if err := os.MkdirAll(filepath.Dir(cfg.SocketPath), 0o755); err != nil {
		log.Fatalf("创建 socket 目录失败: %v", err)
	}
	unixListener, err := net.Listen("unix", cfg.SocketPath)
	if err != nil {
		log.Fatalf("监听 unix socket 失败: %v", err)
	}
	if err := os.Chmod(cfg.SocketPath, 0o660); err != nil {
		log.Printf("警告: chmod socket 失败: %v", err)
	}
	log.Printf("host-agent %s 已监听 unix://%s (node=%s arch=%s kvm=%v)", agentVersion, cfg.SocketPath, node.NodeID, node.HostArch, node.KVMAvailable)

	stop := make(chan os.Signal, 1)
	signal.Notify(stop, syscall.SIGINT, syscall.SIGTERM)

	go func() {
		if err := server.Serve(&credListener{Listener: unixListener}); err != nil && err != http.ErrServerClosed {
			log.Fatalf("unix server 退出: %v", err)
		}
	}()

	if cfg.TCPAddr != "" {
		tcpServer := &http.Server{
			Addr:              cfg.TCPAddr,
			Handler:           instrumented(true),
			ReadHeaderTimeout: 15 * time.Second,
			ReadTimeout:       60 * time.Second,
			IdleTimeout:       120 * time.Second,
		}
		go func() {
			log.Printf("host-agent 已监听 tcp://%s (Bearer token 必需)", cfg.TCPAddr)
			if err := tcpServer.ListenAndServe(); err != nil && err != http.ErrServerClosed {
				log.Fatalf("tcp server 退出: %v", err)
			}
		}()
	}

	<-stop
	log.Printf("收到停止信号，正在退出")
	_ = server.Close()
	_ = os.Remove(cfg.SocketPath)
}

func loadConfig() Config {
	socket := flag.String("socket", envOr("VVP_AGENT_SOCKET", "/run/vvp/agent.sock"), "Unix Socket 路径")
	tcpAddr := flag.String("tcp", envOr("VVP_AGENT_TCP", ""), "TCP 监听地址（可选，需要 token）")
	tokenFile := flag.String("token-file", envOr("VVP_AGENT_TOKEN_FILE", ""), "Bearer token 文件")
	stateDir := flag.String("state-dir", envOr("VVP_AGENT_STATE_DIR", "/var/lib/vvp-agent"), "Agent 状态目录")
	imagesDir := flag.String("images-dir", envOr("VVP_AGENT_IMAGES_DIR", "/var/lib/libvirt/images"), "登记镜像目录")
	callers := flag.String("callers", envOr("VVP_AGENT_CALLERS", "vvp-backend,vvp-worker,local"), "允许的调用方标识，逗号分隔")
	maxDomains := flag.Int("max-domains", envInt("VVP_AGENT_MAX_DOMAINS", 6), "节点最大沙箱数")
	maxVCPU := flag.Int("max-vcpu", envInt("VVP_AGENT_MAX_VCPU", 8), "单沙箱最大 vCPU")
	maxMem := flag.Int("max-memory-mib", envInt("VVP_AGENT_MAX_MEMORY_MIB", 8192), "单沙箱最大内存 MiB")
	maxDisk := flag.Int("max-disk-gib", envInt("VVP_AGENT_MAX_DISK_GIB", 60), "单沙箱最大磁盘 GiB")
	relayStart := flag.Int("relay-port-start", envInt("VVP_AGENT_RELAY_START", 22000), "relay 端口池起点")
	relayEnd := flag.Int("relay-port-end", envInt("VVP_AGENT_RELAY_END", 22199), "relay 端口池终点")
	maxRelays := flag.Int("max-relays", envInt("VVP_AGENT_MAX_RELAYS", 4), "单沙箱最大 relay 数")
	sshPort := flag.Int("guest-ssh-port", envInt("VVP_AGENT_GUEST_SSH_PORT", 22), "Guest SSH 端口")
	subnet := flag.String("subnet-prefix", envOr("VVP_AGENT_SUBNET_PREFIX", "10.200"), "沙箱子网前缀（前两段）")
	flag.Parse()

	return Config{
		TCGIsolated: envOr("VVP_AGENT_TCG_ISOLATED", "") == "1",
		SocketPath:  *socket, TCPAddr: *tcpAddr, TokenFile: *tokenFile,
		StateDir: *stateDir, ImagesDir: *imagesDir,
		AllowedCallers: splitTrim(*callers),
		MaxDomains:     *maxDomains, MaxVCPU: *maxVCPU, MaxMemoryMiB: *maxMem, MaxDiskGiB: *maxDisk,
		RelayPortStart: *relayStart, RelayPortEnd: *relayEnd, MaxRelaysPerDomain: *maxRelays,
		GuestSSHPort: *sshPort, SubnetPrefix: *subnet,
	}
}

func envOr(key, def string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return def
}

func envInt(key string, def int) int {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		n := 0
		if _, err := fmt.Sscanf(v, "%d", &n); err == nil {
			return n
		}
	}
	return def
}

func splitTrim(value string) []string {
	out := []string{}
	for _, item := range strings.Split(value, ",") {
		if v := strings.TrimSpace(item); v != "" {
			out = append(out, v)
		}
	}
	return out
}

type statusRecorder struct {
	http.ResponseWriter
	status int
}

func (r *statusRecorder) WriteHeader(code int) {
	r.status = code
	r.ResponseWriter.WriteHeader(code)
}

func logRequest(isTCP bool, caller string, r *http.Request, status int, started time.Time, flagNote string) {
	entry := map[string]any{
		"ts":     time.Now().UTC().Format(time.RFC3339Nano),
		"kind":   "agent_request",
		"tcp":    isTCP,
		"caller": caller,
		"method": r.Method,
		"path":   r.URL.Path,
		"status": status,
		"dur_ms": time.Since(started).Milliseconds(),
		"remote": r.RemoteAddr,
	}
	if op := r.Header.Get("X-VVP-Operation-Id"); op != "" {
		entry["operation_id"] = op
	}
	if flagNote != "" {
		entry["reject"] = flagNote
	}
	data, _ := json.Marshal(entry)
	log.Println(string(data))
}

// credListener 校验 Unix Socket 对端身份（SO_PEERCRED），只允许 root 或登记的 uid。
type credListener struct {
	net.Listener
}

func (l *credListener) Accept() (net.Conn, error) {
	for {
		conn, err := l.Listener.Accept()
		if err != nil {
			return nil, err
		}
		uc, ok := conn.(*net.UnixConn)
		if !ok {
			return conn, nil
		}
		raw, err := uc.SyscallConn()
		if err != nil {
			conn.Close()
			continue
		}
		var uid uint32 = 0xffffffff
		var credErr error
		if cerr := raw.Control(func(fd uintptr) {
			ucred, err := syscall.GetsockoptUcred(int(fd), syscall.SOL_SOCKET, syscall.SO_PEERCRED)
			if err != nil {
				credErr = err
				return
			}
			uid = ucred.Uid
		}); cerr != nil {
			conn.Close()
			continue
		}
		if credErr != nil || uid != 0 {
			log.Printf("拒绝非 root 的 Unix Socket 连接 uid=%d err=%v", uid, credErr)
			conn.Close()
			continue
		}
		return conn, nil
	}
}

func callerOf(r *http.Request) string {
	if v := r.Header.Get("X-VVP-Caller"); v != "" {
		return v
	}
	return "local"
}

func sha256File(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}
