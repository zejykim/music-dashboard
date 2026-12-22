package services

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"

	"music-dashboard/internal/config"
	"music-dashboard/internal/platform"
)

type fakeLineInHook struct {
	mu      sync.Mutex
	actions []string
}

func (h *fakeLineInHook) NotifyLineInManualControl(action string) {
	h.mu.Lock()
	defer h.mu.Unlock()
	h.actions = append(h.actions, action)
}

type fakeServicesRunner struct {
	mu    sync.Mutex
	calls [][]string
}

func (f *fakeServicesRunner) Run(_ context.Context, args []string, _ platform.CmdOptions) platform.CmdResult {
	f.mu.Lock()
	f.calls = append(f.calls, append([]string(nil), args...))
	f.mu.Unlock()

	joined := strings.Join(args, " ")
	if strings.Contains(joined, "bluealsa.service") || strings.Contains(joined, "bluealsa-pipewire.service") || strings.Contains(joined, "upmpdcli.service") || strings.Contains(joined, "mpd.service") {
		return platform.CmdResult{
			Code:   0,
			Stdout: "LoadState=not-found\nActiveState=inactive\nSubState=dead\nUnitFileState=\n",
		}
	}
	if strings.Contains(joined, " show ") {
		return platform.CmdResult{
			Code:   0,
			Stdout: "LoadState=loaded\nActiveState=active\nSubState=running\nUnitFileState=enabled\n",
		}
	}
	return platform.CmdResult{Code: 0, Stdout: "ok"}
}

func (f *fakeServicesRunner) RunShell(context.Context, string, platform.CmdOptions) platform.CmdResult {
	return platform.CmdResult{}
}

func (f *fakeServicesRunner) Stream(context.Context, string, platform.CmdOptions, func(string) error) (int, error) {
	return 0, nil
}

func TestListServicesLinuxParallelAndOptionalHiding(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Config{
		ConfigDir:    dir,
		MockMode:     false,
		Mode:         config.ModeDedicated,
		Capabilities: config.DefaultCapabilities(config.ModeDedicated),
	}
	runner := &fakeServicesRunner{}
	mgr := NewManager(cfg, nil, runner, nil)

	mux := http.NewServeMux()
	mgr.RegisterRoutes(mux)

	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/api/services", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d", rec.Code)
	}
	var list []ServiceInfo
	if err := json.NewDecoder(rec.Body).Decode(&list); err != nil {
		t.Fatal(err)
	}
	// 14 total - 4 optional not-found (bluealsa, bluealsa-pipewire, upmpdcli, mpd) = 10
	if len(list) != 10 {
		t.Fatalf("expected 10 services, got %d", len(list))
	}
	for _, s := range list {
		if s.ID == "bluealsa.service" || s.ID == "bluealsa-pipewire.service" || s.ID == "upmpdcli.service" || s.ID == "mpd.service" {
			t.Fatalf("expected optional not-found service %s to be hidden", s.ID)
		}
	}
}

func TestControlServicesAuthAndSharedModeGuards(t *testing.T) {
	dir := t.TempDir()
	logger := config.SetupLogger("ERROR", &bytes.Buffer{})
	auth := platform.NewAuthManagerWithOptions(platform.AuthOptions{
		ConfigDir:           dir,
		DisableFailureDelay: true,
		Logger:              logger,
	})
	tok, err := auth.CreateSession()
	if err != nil {
		t.Fatal(err)
	}

	// Dedicated mode
	hook := &fakeLineInHook{}
	mgrDed := NewManager(config.Config{
		ConfigDir:    dir,
		MockMode:     true,
		Mode:         config.ModeDedicated,
		Capabilities: config.DefaultCapabilities(config.ModeDedicated),
	}, auth, platform.NewExecRunner(), hook)
	muxDed := http.NewServeMux()
	mgrDed.RegisterRoutes(muxDed)

	// Invalid action -> 400
	recBadAct := httptest.NewRecorder()
	muxDed.ServeHTTP(recBadAct, httptest.NewRequest(http.MethodPost, "/api/services/bluetooth.service/explode", nil))
	if recBadAct.Code != http.StatusBadRequest {
		t.Fatalf("expected 400, got %d", recBadAct.Code)
	}

	// Unknown service -> 404
	recUnknown := httptest.NewRecorder()
	muxDed.ServeHTTP(recUnknown, httptest.NewRequest(http.MethodPost, "/api/services/nope.service/restart", nil))
	if recUnknown.Code != http.StatusNotFound {
		t.Fatalf("expected 404, got %d", recUnknown.Code)
	}

	// Unauthenticated -> 401
	recUnauth := httptest.NewRecorder()
	muxDed.ServeHTTP(recUnauth, httptest.NewRequest(http.MethodPost, "/api/services/bluetooth.service/restart", nil))
	if recUnauth.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401, got %d", recUnauth.Code)
	}

	// Authenticated system service -> 200
	reqSys := httptest.NewRequest(http.MethodPost, "/api/services/bluetooth.service/restart", nil)
	reqSys.Header.Set("X-Admin-Token", tok)
	recSys := httptest.NewRecorder()
	muxDed.ServeHTTP(recSys, reqSys)
	if recSys.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d", recSys.Code)
	}

	// Shared mode: system service blocked 403, user service allowed 200 + LineInHook invoked
	mgrShared := NewManager(config.Config{
		ConfigDir:    dir,
		MockMode:     true,
		Mode:         config.ModeShared,
		Capabilities: config.DefaultCapabilities(config.ModeShared),
	}, auth, platform.NewExecRunner(), hook)
	muxShared := http.NewServeMux()
	mgrShared.RegisterRoutes(muxShared)

	reqSharedSys := httptest.NewRequest(http.MethodPost, "/api/services/bluetooth.service/restart", nil)
	reqSharedSys.Header.Set("X-Admin-Token", tok)
	recSharedSys := httptest.NewRecorder()
	muxShared.ServeHTTP(recSharedSys, reqSharedSys)
	if recSharedSys.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for system service in shared mode, got %d", recSharedSys.Code)
	}

	reqSharedUser := httptest.NewRequest(http.MethodPost, "/api/services/pipewire_patchbay.service/stop", nil)
	reqSharedUser.Header.Set("X-Admin-Token", tok)
	recSharedUser := httptest.NewRecorder()
	muxShared.ServeHTTP(recSharedUser, reqSharedUser)
	if recSharedUser.Code != http.StatusOK {
		t.Fatalf("expected 200 for user service in shared mode, got %d", recSharedUser.Code)
	}

	hook.mu.Lock()
	actions := append([]string(nil), hook.actions...)
	hook.mu.Unlock()
	if len(actions) != 1 || actions[0] != "stop" {
		t.Fatalf("expected LineInHook stop call, got %#v", actions)
	}
}

type dynamicServicesRunner struct {
	mu      sync.Mutex
	calls   []string
	handler func(args []string) platform.CmdResult
}

func (d *dynamicServicesRunner) Run(_ context.Context, args []string, _ platform.CmdOptions) platform.CmdResult {
	d.mu.Lock()
	d.calls = append(d.calls, strings.Join(args, " "))
	d.mu.Unlock()
	if d.handler != nil {
		return d.handler(args)
	}
	return platform.CmdResult{Code: 0}
}

func (d *dynamicServicesRunner) RunShell(context.Context, string, platform.CmdOptions) platform.CmdResult {
	return platform.CmdResult{}
}

func (d *dynamicServicesRunner) Stream(context.Context, string, platform.CmdOptions, func(string) error) (int, error) {
	return 0, nil
}

func (d *dynamicServicesRunner) hasCall(cmd string) bool {
	d.mu.Lock()
	defer d.mu.Unlock()
	for _, c := range d.calls {
		if c == cmd {
			return true
		}
	}
	return false
}

func TestUpmpdcliAndMPDScopeResolutionAndSharedGuards(t *testing.T) {
	dir := t.TempDir()
	logger := config.SetupLogger("ERROR", &bytes.Buffer{})
	auth := platform.NewAuthManagerWithOptions(platform.AuthOptions{
		ConfigDir:           dir,
		DisableFailureDelay: true,
		Logger:              logger,
	})
	tok, err := auth.CreateSession()
	if err != nil {
		t.Fatal(err)
	}

	// Case 1: upmpdcli user unit loaded, mpd only system unit loaded
	runner := &dynamicServicesRunner{
		handler: func(args []string) platform.CmdResult {
			joined := strings.Join(args, " ")
			if strings.Contains(joined, " show ") {
				switch {
				case strings.Contains(joined, "--user") && strings.Contains(joined, "upmpdcli.service"):
					return platform.CmdResult{Code: 0, Stdout: "LoadState=loaded\nActiveState=active\nSubState=running\nUnitFileState=enabled\n"}
				case !strings.Contains(joined, "--user") && strings.Contains(joined, "mpd.service"):
					return platform.CmdResult{Code: 0, Stdout: "LoadState=loaded\nActiveState=active\nSubState=running\nUnitFileState=enabled\n"}
				case strings.Contains(joined, "upmpdcli.service") || strings.Contains(joined, "mpd.service"):
					return platform.CmdResult{Code: 0, Stdout: "LoadState=not-found\nActiveState=inactive\nSubState=dead\nUnitFileState=\n"}
				default:
					return platform.CmdResult{Code: 0, Stdout: "LoadState=loaded\nActiveState=active\nSubState=running\nUnitFileState=enabled\n"}
				}
			}
			return platform.CmdResult{Code: 0, Stdout: "ok"}
		},
	}

	mgrShared := NewManager(config.Config{
		ConfigDir:    dir,
		MockMode:     false,
		Mode:         config.ModeShared,
		Capabilities: config.DefaultCapabilities(config.ModeShared),
	}, auth, runner, nil)
	muxShared := http.NewServeMux()
	mgrShared.RegisterRoutes(muxShared)

	recList := httptest.NewRecorder()
	muxShared.ServeHTTP(recList, httptest.NewRequest(http.MethodGet, "/api/services", nil))
	if recList.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d", recList.Code)
	}
	var list []ServiceInfo
	if err := json.NewDecoder(recList.Body).Decode(&list); err != nil {
		t.Fatal(err)
	}
	scopes := map[string]string{}
	for _, s := range list {
		scopes[s.ID] = s.Scope
	}
	if scopes["upmpdcli.service"] != "user" {
		t.Fatalf("expected upmpdcli.service scope user, got %q", scopes["upmpdcli.service"])
	}
	if scopes["mpd.service"] != "system" {
		t.Fatalf("expected mpd.service scope system, got %q", scopes["mpd.service"])
	}

	// Shared mode: user upmpdcli.service allowed -> 200
	reqUp := httptest.NewRequest(http.MethodPost, "/api/services/upmpdcli.service/restart", nil)
	reqUp.Header.Set("X-Admin-Token", tok)
	recUp := httptest.NewRecorder()
	muxShared.ServeHTTP(recUp, reqUp)
	if recUp.Code != http.StatusOK {
		t.Fatalf("expected 200 for user upmpdcli.service in shared mode, got %d (%s)", recUp.Code, recUp.Body.String())
	}
	if !runner.hasCall("systemctl --user restart upmpdcli.service") {
		t.Fatalf("expected systemctl --user restart upmpdcli.service in %v", runner.calls)
	}

	// Shared mode: system-fallback mpd.service blocked -> 403
	reqMPDShared := httptest.NewRequest(http.MethodPost, "/api/services/mpd.service/restart", nil)
	reqMPDShared.Header.Set("X-Admin-Token", tok)
	recMPDShared := httptest.NewRecorder()
	muxShared.ServeHTTP(recMPDShared, reqMPDShared)
	if recMPDShared.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for system mpd.service in shared mode, got %d (%s)", recMPDShared.Code, recMPDShared.Body.String())
	}

	// Dedicated mode: system-fallback mpd.service uses sudo systemctl -> 200
	mgrDed := NewManager(config.Config{
		ConfigDir:    dir,
		MockMode:     false,
		Mode:         config.ModeDedicated,
		Capabilities: config.DefaultCapabilities(config.ModeDedicated),
	}, auth, runner, nil)
	muxDed := http.NewServeMux()
	mgrDed.RegisterRoutes(muxDed)

	reqMPDDed := httptest.NewRequest(http.MethodPost, "/api/services/mpd.service/restart", nil)
	reqMPDDed.Header.Set("X-Admin-Token", tok)
	recMPDDed := httptest.NewRecorder()
	muxDed.ServeHTTP(recMPDDed, reqMPDDed)
	if recMPDDed.Code != http.StatusOK {
		t.Fatalf("expected 200 for system mpd.service in dedicated mode, got %d (%s)", recMPDDed.Code, recMPDDed.Body.String())
	}
	if !runner.hasCall("sudo systemctl restart mpd.service") {
		t.Fatalf("expected sudo systemctl restart mpd.service in %v", runner.calls)
	}
}
