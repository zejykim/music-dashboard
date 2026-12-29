package updates

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/gorilla/websocket"

	"music-dashboard/internal/config"
	"music-dashboard/internal/platform"
)

type fakeUpdatesRunner struct {
	aptListOut    string
	aptSimOut     string
	holdCh        chan struct{}
	mu            sync.Mutex
	lastCheckArgs []string
}

func (f *fakeUpdatesRunner) Run(_ context.Context, args []string, _ platform.CmdOptions) platform.CmdResult {
	joined := strings.Join(args, " ")
	if strings.Contains(joined, "apt list --upgradable") {
		return platform.CmdResult{Code: 0, Stdout: f.aptListOut}
	}
	if strings.Contains(joined, "apt-get -s upgrade") {
		return platform.CmdResult{Code: 0, Stdout: f.aptSimOut}
	}
	if strings.Contains(joined, aptHelperPath+" update") {
		f.mu.Lock()
		f.lastCheckArgs = append([]string(nil), args...)
		f.mu.Unlock()
		if f.holdCh != nil {
			<-f.holdCh
		}
	}
	return platform.CmdResult{Code: 0, Stdout: "done"}
}

func (f *fakeUpdatesRunner) RunShell(context.Context, string, platform.CmdOptions) platform.CmdResult {
	return platform.CmdResult{}
}

func (f *fakeUpdatesRunner) Stream(_ context.Context, _ string, _ platform.CmdOptions, onLine func(string) error) (int, error) {
	if onLine != nil {
		_ = onLine("Hit:1 http://deb.debian.org/debian bookworm InRelease\n")
	}
	return 0, nil
}

func TestParseUpgradableEnglishAndKoreanAndRebootRequired(t *testing.T) {
	dir := t.TempDir()
	flagFile := filepath.Join(dir, "reboot-required")
	pkgsFile := filepath.Join(dir, "reboot-required.pkgs")
	_ = os.WriteFile(flagFile, []byte("*** System restart required ***\n"), 0o644)
	_ = os.WriteFile(pkgsFile, []byte("linux-image-arm64\nlibc6\nlinux-image-arm64\n"), 0o644)

	runner := &fakeUpdatesRunner{
		aptListOut: strings.Join([]string{
			"Listing... Done",
			"목록... 완료",
			"curl/stable 7.88.1-10+deb12u6 arm64 [upgradable from: 7.88.1-10+deb12u5]",
			"pipewire/stable 1.0.3-1 arm64 [업그레이드 가능 대상: 1.0.2-1]",
			"linux-image-arm64/stable 6.12.2-1 arm64 [upgradable from: 6.12.1-1]",
		}, "\n"),
		aptSimOut: strings.Join([]string{
			"Reading package lists...",
			"Building dependency tree...",
			"The following packages have been kept back:",
			"  linux-image-arm64",
			"The following packages will be upgraded:",
			"  curl pipewire",
			"2 upgraded, 0 newly installed, 0 to remove and 1 not upgraded.",
		}, "\n"),
	}
	cfg := config.Config{
		ConfigDir:    dir,
		MockMode:     false,
		Mode:         config.ModeDedicated,
		Capabilities: config.DefaultCapabilities(config.ModeDedicated),
	}
	mgr := NewManager(cfg, nil, runner, config.SetupLogger("ERROR", &bytes.Buffer{}))
	mgr.rebootFlagPaths = []string{flagFile}
	mgr.rebootPkgsPaths = []string{pkgsFile}

	mux := http.NewServeMux()
	mgr.RegisterRoutes(mux)

	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/api/updates/status", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d", rec.Code)
	}
	var resp UpdateStatusResponse
	if err := json.NewDecoder(rec.Body).Decode(&resp); err != nil {
		t.Fatal(err)
	}
	if resp.UpgradableCount != 3 || resp.SafeUpgradeCount != 2 || resp.DistUpgradeCount != 1 || len(resp.Packages) != 3 {
		t.Fatalf("expected 3 total (2 safe, 1 dist), got %+v", resp)
	}
	if !resp.Packages[2].KeptBack || resp.Packages[0].KeptBack {
		t.Fatalf("unexpected kept_back flags: %+v", resp.Packages)
	}
	if !resp.RebootRequired || len(resp.RebootRequiredPkgs) != 2 {
		t.Fatalf("expected reboot_required=true with 2 unique pkgs, got %+v", resp)
	}
}

func TestCheckUpdatesConflictAndSharedGuard(t *testing.T) {
	dir := t.TempDir()
	auth := platform.NewAuthManagerWithOptions(platform.AuthOptions{
		ConfigDir:           dir,
		DisableFailureDelay: true,
	})
	tok, _ := auth.CreateSession()

	// Shared mode -> 403
	mgrShared := NewManager(config.Config{
		ConfigDir:    dir,
		MockMode:     true,
		Mode:         config.ModeShared,
		Capabilities: config.DefaultCapabilities(config.ModeShared),
	}, auth, &fakeUpdatesRunner{}, config.SetupLogger("ERROR", &bytes.Buffer{}))
	muxShared := http.NewServeMux()
	mgrShared.RegisterRoutes(muxShared)

	reqShared := httptest.NewRequest(http.MethodPost, "/api/updates/check", nil)
	reqShared.Header.Set("X-Admin-Token", tok)
	recShared := httptest.NewRecorder()
	muxShared.ServeHTTP(recShared, reqShared)
	if recShared.Code != http.StatusForbidden {
		t.Fatalf("expected 403 in shared mode, got %d", recShared.Code)
	}

	// Dedicated mode concurrent TryLock -> 409
	hold := make(chan struct{})
	dedRunner := &fakeUpdatesRunner{holdCh: hold}
	mgrDed := NewManager(config.Config{
		ConfigDir:    dir,
		MockMode:     false,
		Mode:         config.ModeDedicated,
		Capabilities: config.DefaultCapabilities(config.ModeDedicated),
	}, auth, dedRunner, config.SetupLogger("ERROR", &bytes.Buffer{}))
	muxDed := http.NewServeMux()
	mgrDed.RegisterRoutes(muxDed)

	done1 := make(chan int, 1)
	go func() {
		req := httptest.NewRequest(http.MethodPost, "/api/updates/check", nil)
		req.Header.Set("X-Admin-Token", tok)
		rec := httptest.NewRecorder()
		muxDed.ServeHTTP(rec, req)
		done1 <- rec.Code
	}()

	time.Sleep(30 * time.Millisecond)
	req2 := httptest.NewRequest(http.MethodPost, "/api/updates/check", nil)
	req2.Header.Set("X-Admin-Token", tok)
	rec2 := httptest.NewRecorder()
	muxDed.ServeHTTP(rec2, req2)
	if rec2.Code != http.StatusConflict {
		t.Fatalf("expected 409 conflict while update running, got %d", rec2.Code)
	}
	close(hold)
	if code1 := <-done1; code1 != http.StatusOK {
		t.Fatalf("expected first check to finish 200, got %d", code1)
	}
	wantCheckArgs := []string{"sudo", "/usr/local/sbin/music-dashboard-apt", "update"}
	dedRunner.mu.Lock()
	gotCheckArgs := append([]string(nil), dedRunner.lastCheckArgs...)
	dedRunner.mu.Unlock()
	if !reflect.DeepEqual(gotCheckArgs, wantCheckArgs) {
		t.Fatalf("expected check args %v, got %v", wantCheckArgs, gotCheckArgs)
	}
}

func TestWebSocketUpdateRunnerAuthSharedAndStream(t *testing.T) {
	dir := t.TempDir()
	auth := platform.NewAuthManagerWithOptions(platform.AuthOptions{
		ConfigDir:           dir,
		DisableFailureDelay: true,
	})
	tok, _ := auth.CreateSession()

	// 1. Dedicated mode: invalid token -> auth_required; valid token -> start/log/done
	mgrDed := NewManager(config.Config{
		ConfigDir:    dir,
		MockMode:     true,
		Mode:         config.ModeDedicated,
		Capabilities: config.DefaultCapabilities(config.ModeDedicated),
	}, auth, &fakeUpdatesRunner{}, config.SetupLogger("ERROR", &bytes.Buffer{}))
	mgrDed.mockStepDelay = 0
	muxDed := http.NewServeMux()
	mgrDed.RegisterRoutes(muxDed)
	srvDed := httptest.NewServer(muxDed)
	defer srvDed.Close()

	wsURL := "ws" + strings.TrimPrefix(srvDed.URL, "http") + "/api/updates/ws/run"

	// Invalid token
	c1, _, err := websocket.DefaultDialer.Dial(wsURL, nil)
	if err != nil {
		t.Fatal(err)
	}
	_ = c1.WriteJSON(map[string]string{"action": "apt_update", "token": "bad"})
	var msg1 map[string]any
	if err := c1.ReadJSON(&msg1); err != nil {
		t.Fatal(err)
	}
	_ = c1.Close()
	if msg1["type"] != "error" || msg1["code"] != "auth_required" {
		t.Fatalf("expected auth_required, got %+v", msg1)
	}

	// Valid token
	c2, _, err := websocket.DefaultDialer.Dial(wsURL, nil)
	if err != nil {
		t.Fatal(err)
	}
	_ = c2.WriteJSON(map[string]string{"action": "apt_update", "token": tok})
	var types []string
	for {
		var m map[string]any
		if err := c2.ReadJSON(&m); err != nil {
			break
		}
		if tp, ok := m["type"].(string); ok {
			types = append(types, tp)
		}
	}
	_ = c2.Close()
	if len(types) < 3 || types[0] != "start" || types[len(types)-1] != "done" {
		t.Fatalf("unexpected WS frame sequence: %#v", types)
	}

	// apt_update, apt_upgrade & apt_dist_upgrade use fixed helper; apt_autoremove returns error
	for _, tc := range []struct {
		action   string
		wantCmd  string
		wantType string
	}{
		{"apt_update", "sudo /usr/local/sbin/music-dashboard-apt update && apt list --upgradable 2>/dev/null", "start"},
		{"apt_upgrade", "sudo /usr/local/sbin/music-dashboard-apt upgrade && sudo /usr/local/sbin/music-dashboard-apt clean", "start"},
		{"apt_dist_upgrade", "sudo /usr/local/sbin/music-dashboard-apt dist-upgrade && sudo /usr/local/sbin/music-dashboard-apt clean", "start"},
		{"apt_autoremove", "", "error"},
	} {
		conn, _, err := websocket.DefaultDialer.Dial(wsURL, nil)
		if err != nil {
			t.Fatal(err)
		}
		_ = conn.WriteJSON(map[string]string{"action": tc.action, "token": tok})
		var frame map[string]any
		if err := conn.ReadJSON(&frame); err != nil {
			t.Fatal(err)
		}
		// Drain until the server closes the connection (after defer updateMu.Unlock()).
		for {
			var drain map[string]any
			if err := conn.ReadJSON(&drain); err != nil {
				break
			}
		}
		_ = conn.Close()
		if frame["type"] != tc.wantType {
			t.Fatalf("action %s expected frame type %s, got %+v", tc.action, tc.wantType, frame)
		}
		if tc.wantCmd != "" {
			if cmdStr, _ := frame["command"].(string); cmdStr != tc.wantCmd {
				t.Fatalf("action %s expected command %q, got %q", tc.action, tc.wantCmd, cmdStr)
			}
		}
	}

	// 2. Shared mode -> feature_disabled
	mgrShared := NewManager(config.Config{
		ConfigDir:    dir,
		MockMode:     true,
		Mode:         config.ModeShared,
		Capabilities: config.DefaultCapabilities(config.ModeShared),
	}, auth, &fakeUpdatesRunner{}, config.SetupLogger("ERROR", &bytes.Buffer{}))
	muxShared := http.NewServeMux()
	mgrShared.RegisterRoutes(muxShared)
	srvShared := httptest.NewServer(muxShared)
	defer srvShared.Close()

	wsSharedURL := "ws" + strings.TrimPrefix(srvShared.URL, "http") + "/api/updates/ws/run"
	c3, _, err := websocket.DefaultDialer.Dial(wsSharedURL, nil)
	if err != nil {
		t.Fatal(err)
	}
	_ = c3.WriteJSON(map[string]string{"action": "apt_update", "token": tok})
	var msg3 map[string]any
	if err := c3.ReadJSON(&msg3); err != nil {
		t.Fatal(err)
	}
	_ = c3.Close()
	if msg3["type"] != "error" || msg3["code"] != "feature_disabled" {
		t.Fatalf("expected feature_disabled in shared mode, got %+v", msg3)
	}
}
