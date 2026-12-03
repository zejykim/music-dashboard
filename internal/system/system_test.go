package system

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"music-dashboard/internal/config"
	"music-dashboard/internal/platform"
)

type fakeMCPProvider struct {
	enabled bool
	port    int
	auth    bool
}

func (f fakeMCPProvider) IsEnabled() bool     { return f.enabled }
func (f fakeMCPProvider) Port() int           { return f.port }
func (f fakeMCPProvider) IsAuthEnabled() bool { return f.auth }

func newTestSystemMux(t *testing.T, mode config.ServerMode) (*http.ServeMux, *platform.AuthManager) {
	t.Helper()
	dir := t.TempDir()
	logger := config.SetupLogger("ERROR", &bytes.Buffer{})
	cfg := config.Config{
		BaseDir:      dir,
		ConfigDir:    dir,
		MockMode:     true,
		Mode:         mode,
		Capabilities: config.DefaultCapabilities(mode),
	}
	auth := platform.NewAuthManagerWithOptions(platform.AuthOptions{
		ConfigDir:           dir,
		DisableFailureDelay: true,
		Logger:              logger,
	})
	mgr := NewManager(cfg, auth, platform.NewExecRunner(), fakeMCPProvider{enabled: true, port: 8105, auth: true}, "# embedded licenses", logger)
	mux := http.NewServeMux()
	mgr.RegisterRoutes(mux)
	return mux, auth
}

func TestSystemInfoAndLicenses(t *testing.T) {
	mux, _ := newTestSystemMux(t, config.ModeDedicated)

	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/api/system/info", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d", rec.Code)
	}
	var info SystemInfo
	if err := json.NewDecoder(rec.Body).Decode(&info); err != nil {
		t.Fatal(err)
	}
	if info.AppVersion != config.AppVersion {
		t.Fatalf("expected app_version %s, got %s", config.AppVersion, info.AppVersion)
	}
	if info.ServerMode != config.ModeDedicated || !info.Capabilities.PowerControl {
		t.Fatalf("unexpected server_mode/capabilities: %s %+v", info.ServerMode, info.Capabilities)
	}
	if !info.MCPEnabled || info.MCPPort != 8105 || !info.MCPAuthEnabled {
		t.Fatalf("unexpected mcp fields: %+v", info)
	}
	if info.IPAddresses == nil {
		t.Fatal("expected non-nil ip_addresses map")
	}

	recLic := httptest.NewRecorder()
	mux.ServeHTTP(recLic, httptest.NewRequest(http.MethodGet, "/api/system/licenses", nil))
	if recLic.Code != http.StatusOK {
		t.Fatalf("expected 200 licenses, got %d", recLic.Code)
	}
	var lic LicensesResponse
	if err := json.NewDecoder(recLic.Body).Decode(&lic); err != nil {
		t.Fatal(err)
	}
	if lic.FullText != "# embedded licenses" {
		t.Fatalf("expected embedded license fallback, got %q", lic.FullText)
	}
	if len(lic.Groups) != 3 {
		t.Fatalf("expected 3 license groups, got %d", len(lic.Groups))
	}
}

func TestAdminAuthLoginPasswordAndLockout(t *testing.T) {
	mux, _ := newTestSystemMux(t, config.ModeDedicated)

	// Login with default 0000
	recLogin := httptest.NewRecorder()
	mux.ServeHTTP(recLogin, httptest.NewRequest(http.MethodPost, "/api/system/admin/login", strings.NewReader(`{"password":"0000"}`)))
	if recLogin.Code != http.StatusOK {
		t.Fatalf("expected login 200, got %d (%s)", recLogin.Code, recLogin.Body.String())
	}
	var loginBody map[string]any
	_ = json.NewDecoder(recLogin.Body).Decode(&loginBody)
	tok := loginBody["token"].(string)
	if tok == "" {
		t.Fatal("expected non-empty token")
	}

	// Change password
	reqPwd := httptest.NewRequest(http.MethodPost, "/api/system/admin/password", strings.NewReader(`{"current_password":"0000","new_password":"secret99"}`))
	reqPwd.Header.Set("X-Admin-Token", tok)
	recPwd := httptest.NewRecorder()
	mux.ServeHTTP(recPwd, reqPwd)
	if recPwd.Code != http.StatusOK {
		t.Fatalf("expected password change 200, got %d (%s)", recPwd.Code, recPwd.Body.String())
	}
	var pwdBody map[string]any
	_ = json.NewDecoder(recPwd.Body).Decode(&pwdBody)
	tok2 := pwdBody["token"].(string)
	if tok2 == tok || pwdBody["is_default_password"] != false {
		t.Fatalf("expected rotated token and is_default_password=false, got %+v", pwdBody)
	}

	// 5 failures trigger 429 lockout
	for i := 0; i < 5; i++ {
		reqBad := httptest.NewRequest(http.MethodPost, "/api/system/admin/login", strings.NewReader(`{"password":"bad"}`))
		reqBad.RemoteAddr = "10.0.0.5:1234"
		recBad := httptest.NewRecorder()
		mux.ServeHTTP(recBad, reqBad)
		if recBad.Code != http.StatusUnauthorized {
			t.Fatalf("expected 401 on attempt %d, got %d", i, recBad.Code)
		}
	}
	reqLocked := httptest.NewRequest(http.MethodPost, "/api/system/admin/login", strings.NewReader(`{"password":"secret99"}`))
	reqLocked.RemoteAddr = "10.0.0.5:1234"
	recLocked := httptest.NewRecorder()
	mux.ServeHTTP(recLocked, reqLocked)
	if recLocked.Code != http.StatusTooManyRequests {
		t.Fatalf("expected 429 lockout, got %d", recLocked.Code)
	}
}

func TestHostnameAndSSHInDedicatedVsSharedMode(t *testing.T) {
	// Dedicated mode
	muxDed, authDed := newTestSystemMux(t, config.ModeDedicated)
	tok, err := authDed.CreateSession()
	if err != nil {
		t.Fatal(err)
	}

	// Invalid hostname
	reqBadHost := httptest.NewRequest(http.MethodPost, "/api/system/hostname", strings.NewReader(`{"hostname":"-invalid"}`))
	reqBadHost.Header.Set("X-Admin-Token", tok)
	recBadHost := httptest.NewRecorder()
	muxDed.ServeHTTP(recBadHost, reqBadHost)
	if recBadHost.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 on invalid hostname, got %d", recBadHost.Code)
	}

	// Valid hostname
	reqHost := httptest.NewRequest(http.MethodPost, "/api/system/hostname", strings.NewReader(`{"hostname":"musicbox-go"}`))
	reqHost.Header.Set("X-Admin-Token", tok)
	recHost := httptest.NewRecorder()
	muxDed.ServeHTTP(recHost, reqHost)
	if recHost.Code != http.StatusOK {
		t.Fatalf("expected 200 on hostname change, got %d (%s)", recHost.Code, recHost.Body.String())
	}

	// SSH uses system password
	t.Setenv("MUSIC_DASHBOARD_MOCK_PASSWORD", "syspass")
	recSSHBad := httptest.NewRecorder()
	muxDed.ServeHTTP(recSSHBad, httptest.NewRequest(http.MethodPost, "/api/system/ssh", strings.NewReader(`{"enabled":false,"password":"wrong"}`)))
	if recSSHBad.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 on wrong ssh password, got %d", recSSHBad.Code)
	}
	recSSHOk := httptest.NewRecorder()
	muxDed.ServeHTTP(recSSHOk, httptest.NewRequest(http.MethodPost, "/api/system/ssh", strings.NewReader(`{"enabled":false,"password":"syspass"}`)))
	if recSSHOk.Code != http.StatusOK {
		t.Fatalf("expected 200 on valid ssh password, got %d", recSSHOk.Code)
	}

	// Shared mode blocks power, hostname, and ssh with 403
	muxShared, authShared := newTestSystemMux(t, config.ModeShared)
	tokShared, _ := authShared.CreateSession()
	for _, tc := range []struct {
		path string
		body string
	}{
		{"/api/system/reboot", ""},
		{"/api/system/shutdown", ""},
		{"/api/system/hostname", `{"hostname":"newbox"}`},
		{"/api/system/ssh", `{"enabled":false,"password":"syspass"}`},
	} {
		req := httptest.NewRequest(http.MethodPost, tc.path, strings.NewReader(tc.body))
		req.Header.Set("X-Admin-Token", tokShared)
		rec := httptest.NewRecorder()
		muxShared.ServeHTTP(rec, req)
		if rec.Code != http.StatusForbidden {
			t.Fatalf("expected 403 in shared mode for %s, got %d (%s)", tc.path, rec.Code, rec.Body.String())
		}
	}
}
