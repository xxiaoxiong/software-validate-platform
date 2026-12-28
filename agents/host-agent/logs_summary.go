package main

import (
	"crypto/subtle"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
)

// 受限 Host Agent 内存 RPC 摘要环形缓冲（G10/D44）。
// 只记录进程内固定容量的请求元数据摘要，绝不存请求体、环境变量、token、私钥、query 或任意文件内容。

const defaultSummaryCapacity = 512

var (
	reSummaryOpID   = regexp.MustCompile(`^[A-Za-z0-9_-]{1,80}$`)
	reSummaryCaller = regexp.MustCompile(`^[A-Za-z0-9_.-]{1,64}$`)
	reSummarySeg    = regexp.MustCompile(`^[A-Za-z0-9_.-]{1,64}$`)
)

type summaryEntry struct {
	ID          uint64 `json:"id"`
	TS          string `json:"ts"`
	OperationID string `json:"operation_id"`
	Action      string `json:"action"`
	Caller      string `json:"caller"`
	Method      string `json:"method"`
	Path        string `json:"path"`
	StatusCode  int    `json:"status_code"`
	DurationMS  int64  `json:"duration_ms"`
	Outcome     string `json:"outcome"`
}

type summaryRing struct {
	mu       sync.RWMutex
	capacity int
	nextID   uint64
	entries  []summaryEntry
}

func newSummaryRing(capacity int) *summaryRing {
	if capacity <= 0 {
		capacity = defaultSummaryCapacity
	}
	return &summaryRing{capacity: capacity, entries: make([]summaryEntry, 0, capacity)}
}

var defaultSummaryRing = newSummaryRing(defaultSummaryCapacity)

func cleanSummaryOpID(raw string) string {
	if reSummaryOpID.MatchString(raw) {
		return raw
	}
	return ""
}

func cleanSummaryCaller(raw string) string {
	if raw == "" {
		return "local"
	}
	if reSummaryCaller.MatchString(raw) {
		return raw
	}
	return "unknown"
}

// sanitizeSummaryPath 只保留受控路由形态，去掉 query，屏蔽超长/非常规段以防路径片段携带秘密。
func sanitizeSummaryPath(raw string) string {
	if raw == "" {
		return "/"
	}
	if !strings.HasPrefix(raw, "/") {
		return "/other"
	}
	if strings.HasPrefix(raw, "/p/") || strings.Contains(raw, "__vvp_session") {
		return "/redacted"
	}
	parts := strings.Split(strings.TrimPrefix(raw, "/"), "/")
	cleaned := make([]string, 0, len(parts))
	for _, part := range parts {
		if part == "" {
			continue
		}
		if reSummarySeg.MatchString(part) {
			cleaned = append(cleaned, part)
		} else {
			cleaned = append(cleaned, "_")
		}
		if len(cleaned) >= 8 {
			break
		}
	}
	out := "/" + strings.Join(cleaned, "/")
	if len(out) > 160 {
		out = out[:160]
	}
	return out
}

func summaryActionFor(method, path string) string {
	trimmed := strings.Trim(path, "/")
	if trimmed == "" {
		return method + " /"
	}
	parts := strings.Split(trimmed, "/")
	if len(parts) >= 4 && parts[0] == "v1" && parts[1] == "domains" {
		return "domain." + parts[3]
	}
	return strings.ToUpper(method) + " " + sanitizeSummaryPath(path)
}

func (r *summaryRing) push(e summaryEntry) uint64 {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.nextID++
	e.ID = r.nextID
	e.TS = time.Now().UTC().Format(time.RFC3339Nano)
	e.OperationID = cleanSummaryOpID(e.OperationID)
	e.Caller = cleanSummaryCaller(e.Caller)
	e.Path = sanitizeSummaryPath(e.Path)
	if len(e.Action) > 96 {
		e.Action = e.Action[:96]
	}
	if e.DurationMS < 0 {
		e.DurationMS = 0
	}
	r.entries = append(r.entries, e)
	if len(r.entries) > r.capacity {
		drop := len(r.entries) - r.capacity
		copy(r.entries, r.entries[drop:])
		r.entries = r.entries[:r.capacity]
	}
	return e.ID
}

func (r *summaryRing) query(sinceID uint64, limit int) ([]summaryEntry, uint64, uint64, bool, uint64, uint64, uint64) {
	if limit < 1 {
		limit = 50
	}
	if limit > 200 {
		limit = 200
	}
	r.mu.RLock()
	defer r.mu.RUnlock()

	var oldestID uint64 = r.nextID + 1
	if len(r.entries) > 0 {
		oldestID = r.entries[0].ID
	}
	var droppedCount, gapFrom, gapTo uint64
	gap := false
	if sinceID > 0 && sinceID+1 < oldestID {
		gapFrom = sinceID + 1
		gapTo = oldestID - 1
		droppedCount = gapTo - gapFrom + 1
		gap = true
	}

	out := make([]summaryEntry, 0, limit)
	for _, e := range r.entries {
		if e.ID <= sinceID {
			continue
		}
		out = append(out, e)
		if len(out) >= limit {
			break
		}
	}
	nextSince := sinceID
	if len(out) > 0 {
		nextSince = out[len(out)-1].ID
	} else if gap {
		nextSince = oldestID - 1
	}
	return out, nextSince, droppedCount, gap, gapFrom, gapTo, r.nextID
}

func bearerTokenValid(r *http.Request, expected string) bool {
	auth := r.Header.Get("Authorization")
	if !strings.HasPrefix(auth, "Bearer ") {
		return false
	}
	token := strings.TrimPrefix(auth, "Bearer ")
	if expected == "" || token == "" {
		return false
	}
	return subtle.ConstantTimeCompare([]byte(token), []byte(expected)) == 1
}

func serveLogSummary(w http.ResponseWriter, r *http.Request, ring *summaryRing) {
	if r.Method != http.MethodGet {
		writeError(w, http.StatusMethodNotAllowed, "METHOD_NOT_ALLOWED", "只支持 GET", nil)
		return
	}
	limit := 50
	if rawLimit := r.URL.Query().Get("limit"); rawLimit != "" {
		n, err := strconv.Atoi(rawLimit)
		if err != nil || n < 1 || n > 200 {
			writeError(w, http.StatusBadRequest, "BAD_REQUEST", "limit 必须是 1-200 的整数", nil)
			return
		}
		limit = n
	}
	var sinceID uint64
	if rawSince := r.URL.Query().Get("since_id"); rawSince != "" {
		v, err := strconv.ParseUint(rawSince, 10, 64)
		if err != nil {
			writeError(w, http.StatusBadRequest, "BAD_REQUEST", "since_id 必须是非负整数", nil)
			return
		}
		sinceID = v
	}
	entries, nextSince, droppedCount, gap, gapFrom, gapTo, latestID := ring.query(sinceID, limit)
	writeJSON(w, http.StatusOK, map[string]any{
		"entries":       entries,
		"since_id":      sinceID,
		"next_since_id": nextSince,
		"latest_id":     latestID,
		"dropped_count": droppedCount,
		"gap":           gap,
		"gap_from_id":   gapFrom,
		"gap_to_id":     gapTo,
		"capacity":      ring.capacity,
	})
}

// newInstrumentedHandler 复用既有 caller allowlist 与 TCP Bearer 鉴权规则；
// 对受限端点 /v1/logs/summary：一旦配置了 token（或 TCP 监听）即强制校验 Bearer token。
func newInstrumentedHandler(isTCP bool, cfg Config, next http.Handler, ring *summaryRing) http.Handler {
	if ring == nil {
		ring = defaultSummaryRing
	}
	allowed := make(map[string]bool, len(cfg.AllowedCallers))
	for _, caller := range cfg.AllowedCallers {
		allowed[caller] = true
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		started := time.Now()
		recorder := &statusRecorder{ResponseWriter: w, status: http.StatusOK}
		caller := r.Header.Get("X-VVP-Caller")
		if caller == "" {
			caller = "local"
		}
		cleanPath := strings.TrimSuffix(r.URL.Path, "/")

		finish := func(note string) {
			logRequest(isTCP, caller, r, recorder.status, started, note)
			outcome := "SUCCEEDED"
			if recorder.status == http.StatusUnauthorized || recorder.status == http.StatusForbidden {
				outcome = "DENIED"
			} else if recorder.status >= 400 {
				outcome = "FAILED"
			}
			ring.push(summaryEntry{
				OperationID: r.Header.Get("X-VVP-Operation-Id"),
				Action:      summaryActionFor(r.Method, cleanPath),
				Caller:      caller,
				Method:      r.Method,
				Path:        cleanPath,
				StatusCode:  recorder.status,
				DurationMS:  time.Since(started).Milliseconds(),
				Outcome:     outcome,
			})
		}

		if !allowed[caller] {
			writeError(recorder, http.StatusForbidden, "CALLER_NOT_ALLOWED", "调用方未登记: "+caller, nil)
			finish("rejected")
			return
		}
		needToken := isTCP || (cleanPath == "/v1/logs/summary" && cfg.Token != "")
		if needToken && !bearerTokenValid(r, cfg.Token) {
			writeError(recorder, http.StatusUnauthorized, "UNAUTHORIZED", "Bearer token 无效", nil)
			finish("unauthorized")
			return
		}

		if cleanPath == "/v1/logs/summary" {
			serveLogSummary(recorder, r, ring)
			finish("")
			return
		}

		next.ServeHTTP(recorder, r)
		finish("")
	})
}
