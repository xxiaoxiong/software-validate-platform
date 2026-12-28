package main

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func testSummaryCfg() Config {
	return Config{
		Token:          "0123456789abcdef-agent-secret-token",
		AllowedCallers: []string{"vvp-backend", "vvp-worker"},
	}
}

func summaryReq(method, target, token string) *http.Request {
	req := httptest.NewRequest(method, target, nil)
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	req.Header.Set("X-VVP-Caller", "vvp-backend")
	return req
}

func decodeSummaryBody(t *testing.T, rec *httptest.ResponseRecorder) map[string]any {
	t.Helper()
	var body map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatalf("invalid JSON response %q: %v", rec.Body.String(), err)
	}
	return body
}

func TestLogSummaryRequiresCallerAndToken(t *testing.T) {
	cfg := testSummaryCfg()
	ring := newSummaryRing(64)
	next := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, http.StatusOK, map[string]any{"ok": true})
	})
	srv := newInstrumentedHandler(true, cfg, next, ring)

	// 1. 无 token（默认 caller local 不在白名单或 Bearer 缺失）→ 401/403
	noTok := httptest.NewRecorder()
	srv.ServeHTTP(noTok, httptest.NewRequest(http.MethodGet, "/v1/logs/summary", nil))
	if noTok.Code != http.StatusUnauthorized && noTok.Code != http.StatusForbidden {
		t.Fatalf("without token status = %d, want 401/403", noTok.Code)
	}

	// 2. 合法 caller 但无 token → 401
	noTok2 := httptest.NewRecorder()
	srv.ServeHTTP(noTok2, summaryReq(http.MethodGet, "/v1/logs/summary", ""))
	if noTok2.Code != http.StatusUnauthorized {
		t.Fatalf("valid caller without token status = %d, want 401", noTok2.Code)
	}

	// 3. 错误 token → 401
	badTok := httptest.NewRecorder()
	srv.ServeHTTP(badTok, summaryReq(http.MethodGet, "/v1/logs/summary", "wrong-token-value"))
	if badTok.Code != http.StatusUnauthorized {
		t.Fatalf("wrong token status = %d, want 401", badTok.Code)
	}

	// 4. 未登记 caller → 403
	badCallerReq := summaryReq(http.MethodGet, "/v1/logs/summary", cfg.Token)
	badCallerReq.Header.Set("X-VVP-Caller", "stranger")
	badCaller := httptest.NewRecorder()
	srv.ServeHTTP(badCaller, badCallerReq)
	if badCaller.Code != http.StatusForbidden {
		t.Fatalf("unregistered caller status = %d, want 403", badCaller.Code)
	}

	// 5. Unix socket 监听但配置了 token 时，summary 同样强制 token
	unixSrv := newInstrumentedHandler(false, cfg, next, ring)
	unixNoTok := httptest.NewRecorder()
	unixSrv.ServeHTTP(unixNoTok, summaryReq(http.MethodGet, "/v1/logs/summary", ""))
	if unixNoTok.Code != http.StatusUnauthorized {
		t.Fatalf("unix summary without configured token status = %d, want 401", unixNoTok.Code)
	}

	// 6. 正确 token 正常业务请求后拉取摘要
	pingRec := httptest.NewRecorder()
	pingReq := summaryReq(http.MethodGet, "/v1/ping", cfg.Token)
	pingReq.Header.Set("X-VVP-Operation-Id", "op-12345678")
	srv.ServeHTTP(pingRec, pingReq)
	if pingRec.Code != http.StatusOK {
		t.Fatalf("ping status = %d", pingRec.Code)
	}
	rec := httptest.NewRecorder()
	srv.ServeHTTP(rec, summaryReq(http.MethodGet, "/v1/logs/summary", cfg.Token))
	if rec.Code != http.StatusOK {
		t.Fatalf("summary status = %d body=%s", rec.Code, rec.Body.String())
	}
	body := decodeSummaryBody(t, rec)
	entries, ok := body["entries"].([]any)
	if !ok || len(entries) == 0 {
		t.Fatalf("expected non-empty entries, got %v", body["entries"])
	}
	foundOp := false
	for _, raw := range entries {
		e := raw.(map[string]any)
		if e["operation_id"] == "op-12345678" && e["path"] == "/v1/ping" {
			foundOp = true
		}
	}
	if !foundOp {
		t.Fatalf("expected operation_id entry in %v", entries)
	}
}

func TestLogSummaryRingGapAndIncrementalPaging(t *testing.T) {
	ring := newSummaryRing(512)
	for i := 0; i < 600; i++ {
		ring.push(summaryEntry{
			Action: "POST /v1/domains", Caller: "vvp-backend", Method: http.MethodPost,
			Path: fmt.Sprintf("/v1/domains/domain-%d", i), StatusCode: 200, DurationMS: 3, Outcome: "SUCCEEDED",
		})
	}
	cfg := testSummaryCfg()
	srv := newInstrumentedHandler(true, cfg, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {}), ring)

	// 塞入 600 条到 512 容量后，最早保留 ID 为 89；since_id=10 → 丢失 11..88 共 78 条
	rec := httptest.NewRecorder()
	srv.ServeHTTP(rec, summaryReq(http.MethodGet, "/v1/logs/summary?since_id=10&limit=200", cfg.Token))
	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d", rec.Code)
	}
	body := decodeSummaryBody(t, rec)
	if body["gap"] != true {
		t.Fatalf("expected gap=true, body=%v", body)
	}
	if got := int(body["dropped_count"].(float64)); got != 78 {
		t.Fatalf("dropped_count = %d, want 78", got)
	}
	if int(body["gap_from_id"].(float64)) != 11 || int(body["gap_to_id"].(float64)) != 88 {
		t.Fatalf("gap interval = %v..%v, want 11..88", body["gap_from_id"], body["gap_to_id"])
	}
	entries := body["entries"].([]any)
	if len(entries) != 200 {
		t.Fatalf("limit=200 entries len = %d", len(entries))
	}
	firstID := int(entries[0].(map[string]any)["id"].(float64))
	if firstID != 89 {
		t.Fatalf("first returned id = %d, want 89", firstID)
	}

	// 从断点增量拉取后续页（无 gap，ID 严格递增连续）
	paged := httptest.NewRecorder()
	srv.ServeHTTP(paged, summaryReq(http.MethodGet, "/v1/logs/summary?since_id=89&limit=10", cfg.Token))
	pbody := decodeSummaryBody(t, paged)
	if pbody["gap"] != false {
		t.Fatalf("unexpected gap for contiguous page: %v", pbody)
	}
	pentries := pbody["entries"].([]any)
	if len(pentries) != 10 {
		t.Fatalf("expected 10 entries, got %d", len(pentries))
	}
	for idx, raw := range pentries {
		gotID := int(raw.(map[string]any)["id"].(float64))
		if gotID != 90+idx {
			t.Fatalf("entry[%d].id = %d, want %d", idx, gotID, 90+idx)
		}
	}
	if int(pbody["next_since_id"].(float64)) != 99 {
		t.Fatalf("next_since_id = %v, want 99", pbody["next_since_id"])
	}
}

func TestLogSummaryNoSecretsAndNoArbitraryEndpoints(t *testing.T) {
	cfg := testSummaryCfg()
	ring := newSummaryRing(64)
	next := &handler{node: &nodeState{Config: cfg}}
	srv := newInstrumentedHandler(true, cfg, next, ring)

	const secretCanary = "CANARY_SECRET_TOKEN_9876543210abcdef"
	// 在 URL query、Authorization、非法 operation_id 中注入 canary；响应与 ring 均不得出现
	for i := 0; i < 3; i++ {
		req := httptest.NewRequest(http.MethodPost, "/v1/ping?token="+secretCanary+"&password=SuperSecretPass123", strings.NewReader("password="+secretCanary))
		req.Header.Set("Authorization", "Bearer "+cfg.Token)
		req.Header.Set("X-VVP-Caller", "vvp-backend")
		req.Header.Set("X-VVP-Operation-Id", "bad op id "+secretCanary)
		rec := httptest.NewRecorder()
		srv.ServeHTTP(rec, req)
	}

	out := httptest.NewRecorder()
	srv.ServeHTTP(out, summaryReq(http.MethodGet, "/v1/logs/summary?limit=50", cfg.Token))
	if strings.Contains(out.Body.String(), secretCanary) || strings.Contains(out.Body.String(), "SuperSecretPass123") {
		t.Fatalf("summary leaked canary secret: %s", out.Body.String())
	}
	body := decodeSummaryBody(t, out)
	for _, raw := range body["entries"].([]any) {
		e := raw.(map[string]any)
		if strings.Contains(e["path"].(string), "?") || e["operation_id"] != "" {
			t.Fatalf("unsafe path/query or op id recorded: %v", e)
		}
	}

	// 不开放任意文件 / journalctl / shell 读取接口
	for _, forbiddenPath := range []string{"/v1/logs", "/v1/logs/journal", "/v1/files", "/v1/host/logs?path=/etc/passwd", "/v1/exec"} {
		rec := httptest.NewRecorder()
		srv.ServeHTTP(rec, summaryReq(http.MethodGet, forbiddenPath, cfg.Token))
		if rec.Code == http.StatusOK {
			t.Fatalf("forbidden arbitrary log/file endpoint exposed: %s", forbiddenPath)
		}
	}

	// 非 GET 方法不允许调用 summary
	postRec := httptest.NewRecorder()
	srv.ServeHTTP(postRec, summaryReq(http.MethodPost, "/v1/logs/summary", cfg.Token))
	if postRec.Code != http.StatusMethodNotAllowed {
		t.Fatalf("POST summary status = %d, want 405", postRec.Code)
	}
}
