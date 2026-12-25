package system

import (
	"bytes"
	"context"
	"encoding/json"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"music-dashboard/internal/config"
	"music-dashboard/internal/platform"
)

type fakeCmdRunner struct {
	fn func(ctx context.Context, argv []string, opts platform.CmdOptions) platform.CmdResult
}

func (f fakeCmdRunner) Run(ctx context.Context, argv []string, opts platform.CmdOptions) platform.CmdResult {
	return f.fn(ctx, argv, opts)
}

func (f fakeCmdRunner) RunShell(ctx context.Context, command string, opts platform.CmdOptions) platform.CmdResult {
	return f.fn(ctx, []string{command}, opts)
}

func (f fakeCmdRunner) Stream(ctx context.Context, command string, opts platform.CmdOptions, onLine func(line string) error) (int, error) {
	res := f.fn(ctx, []string{command}, opts)
	return res.Code, nil
}

func TestWriteAndRemoveWebRuntimeFile(t *testing.T) {
	t.Run("empty runtime dir is no-op", func(t *testing.T) {
		p, err := WriteWebRuntimeFile("", WebRuntimeInfo{Port: 8000, NginxPort: 80, PID: os.Getpid()})
		if err != nil || p != "" {
			t.Fatalf("expected empty path and nil error, got path=%q err=%v", p, err)
		}
		if err := RemoveWebRuntimeFile(""); err != nil {
			t.Fatalf("expected nil removing empty path, got %v", err)
		}
	})

	t.Run("writes valid JSON and removes cleanly", func(t *testing.T) {
		rtDir := t.TempDir()
		want := WebRuntimeInfo{Port: 8000, NginxPort: 80, PID: 12345}
		p, err := WriteWebRuntimeFile(rtDir, want)
		if err != nil {
			t.Fatalf("WriteWebRuntimeFile failed: %v", err)
		}
		expectedPath := filepath.Join(rtDir, "music-dashboard", "web.json")
		if p != expectedPath {
			t.Fatalf("expected path %q, got %q", expectedPath, p)
		}
		raw, err := os.ReadFile(p)
		if err != nil {
			t.Fatalf("read web.json failed: %v", err)
		}
		var got WebRuntimeInfo
		if err := json.Unmarshal(raw, &got); err != nil {
			t.Fatalf("unmarshal web.json failed: %v", err)
		}
		if got != want {
			t.Fatalf("expected %+v, got %+v", want, got)
		}

		if err := RemoveWebRuntimeFile(p); err != nil {
			t.Fatalf("RemoveWebRuntimeFile failed: %v", err)
		}
		if _, err := os.Stat(p); !os.IsNotExist(err) {
			t.Fatalf("expected web.json removed, stat err=%v", err)
		}
		// Removing again should ignore ErrNotExist
		if err := RemoveWebRuntimeFile(p); err != nil {
			t.Fatalf("second RemoveWebRuntimeFile should ignore missing file, got %v", err)
		}
	})
}

func TestDetectMidiDashboard(t *testing.T) {
	writeMidi := func(t *testing.T, rtDir string, content string) {
		t.Helper()
		dir := filepath.Join(rtDir, "mt32-pipewire")
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, "web.json"), []byte(content), 0o644); err != nil {
			t.Fatal(err)
		}
	}

	t.Run("empty runtime dir", func(t *testing.T) {
		active, port := DetectMidiDashboard("", func(int) bool { return true })
		if active || port != 0 {
			t.Fatalf("expected inactive, got active=%v port=%d", active, port)
		}
	})

	t.Run("missing file", func(t *testing.T) {
		active, port := DetectMidiDashboard(t.TempDir(), func(int) bool { return true })
		if active || port != 0 {
			t.Fatalf("expected inactive, got active=%v port=%d", active, port)
		}
	})

	t.Run("corrupt JSON", func(t *testing.T) {
		rtDir := t.TempDir()
		writeMidi(t, rtDir, "{not-json")
		active, port := DetectMidiDashboard(rtDir, func(int) bool { return true })
		if active || port != 0 {
			t.Fatalf("expected inactive, got active=%v port=%d", active, port)
		}
	})

	t.Run("alive PID prefers nginx_port over port", func(t *testing.T) {
		rtDir := t.TempDir()
		writeMidi(t, rtDir, `{"port": 8080, "nginx_port": 80, "pid": 4242}`)
		active, port := DetectMidiDashboard(rtDir, func(pid int) bool { return pid == 4242 })
		if !active || port != 80 {
			t.Fatalf("expected active=true port=80, got active=%v port=%d", active, port)
		}
	})

	t.Run("alive PID falls back to port when nginx_port is 0", func(t *testing.T) {
		rtDir := t.TempDir()
		writeMidi(t, rtDir, `{"port": 8080, "nginx_port": 0, "pid": 4242}`)
		active, port := DetectMidiDashboard(rtDir, func(pid int) bool { return pid == 4242 })
		if !active || port != 8080 {
			t.Fatalf("expected active=true port=8080, got active=%v port=%d", active, port)
		}
	})

	t.Run("dead PID rejected", func(t *testing.T) {
		rtDir := t.TempDir()
		writeMidi(t, rtDir, `{"port": 8080, "nginx_port": 0, "pid": 4242}`)
		active, port := DetectMidiDashboard(rtDir, func(int) bool { return false })
		if active || port != 0 {
			t.Fatalf("expected inactive for dead PID, got active=%v port=%d", active, port)
		}
	})

	t.Run("invalid port rejected", func(t *testing.T) {
		rtDir := t.TempDir()
		writeMidi(t, rtDir, `{"port": 0, "nginx_port": 0, "pid": 4242}`)
		active, port := DetectMidiDashboard(rtDir, func(int) bool { return true })
		if active || port != 0 {
			t.Fatalf("expected inactive for invalid port, got active=%v port=%d", active, port)
		}
	})

	if runtime.GOOS != "windows" {
		t.Run("real Unix PID liveness check", func(t *testing.T) {
			rtDir := t.TempDir()
			// Current process is alive
			aliveRaw, _ := json.Marshal(WebRuntimeInfo{Port: 8085, NginxPort: 0, PID: os.Getpid()})
			writeMidi(t, rtDir, string(aliveRaw))
			active, port := DetectMidiDashboard(rtDir, platform.IsProcessAlive)
			if !active || port != 8085 {
				t.Fatalf("expected current PID alive, got active=%v port=%d", active, port)
			}

			// Exited & reaped child process is dead
			cmd := exec.Command("true")
			if err := cmd.Run(); err != nil {
				t.Fatalf("failed to run true: %v", err)
			}
			deadRaw, _ := json.Marshal(WebRuntimeInfo{Port: 8085, NginxPort: 0, PID: cmd.Process.Pid})
			writeMidi(t, rtDir, string(deadRaw))
			active, port = DetectMidiDashboard(rtDir, platform.IsProcessAlive)
			if active || port != 0 {
				t.Fatalf("expected exited PID %d dead, got active=%v port=%d", cmd.Process.Pid, active, port)
			}
		})
	}
}

func TestParseAndDetectNginxDirectPort(t *testing.T) {
	cases := []struct {
		name    string
		content string
		want    int
	}{
		{
			name: "standalone default_server",
			content: `
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;
}`,
			want: 80,
		},
		{
			name: "separate listen port with server_name _",
			content: `
server {
    listen 8081;
    listen [::]:8081;
    server_name _;
}`,
			want: 8081,
		},
		{
			name: "default_server without underscore server_name",
			content: `
server {
    listen 0.0.0.0:8082 default_server;
    server_name musicbox.local;
}`,
			want: 8082,
		},
		{
			name: "hostname virtual host only",
			content: `
server {
    listen 80;
    server_name musicbox.local;
}`,
			want: 0,
		},
		{
			name: "commented default_server ignored",
			content: `
server {
    listen 80;
    # listen 80 default_server;
    # server_name _;
    server_name music.example.com;
}`,
			want: 0,
		},
		{
			name: "ipv6 only default_server",
			content: `
server {
    listen [::]:8090 default_server;
    server_name _;
}`,
			want: 8090,
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if got := ParseNginxDirectPort(tc.content); got != tc.want {
				t.Fatalf("ParseNginxDirectPort() = %d, want %d", got, tc.want)
			}
		})
	}

	siteFile := filepath.Join(t.TempDir(), "music-dashboard")
	if err := os.WriteFile(siteFile, []byte("server {\n listen 80 default_server;\n server_name _;\n}\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	inactiveRunner := fakeCmdRunner{fn: func(_ context.Context, _ []string, _ platform.CmdOptions) platform.CmdResult {
		return platform.CmdResult{Code: 3, Stdout: "inactive\n"}
	}}
	if got := DetectNginxDirectPort(context.Background(), inactiveRunner, siteFile); got != 0 {
		t.Fatalf("expected 0 when nginx inactive, got %d", got)
	}
	activeRunner := fakeCmdRunner{fn: func(_ context.Context, _ []string, _ platform.CmdOptions) platform.CmdResult {
		return platform.CmdResult{Code: 0, Stdout: "active\n"}
	}}
	if got := DetectNginxDirectPort(context.Background(), activeRunner, siteFile); got != 80 {
		t.Fatalf("expected 80 when nginx active, got %d", got)
	}
}

func TestSystemInfoMidiFieldsMockAndLive(t *testing.T) {
	dir := t.TempDir()
	rtDir := t.TempDir()
	midiDir := filepath.Join(rtDir, "mt32-pipewire")
	if err := os.MkdirAll(midiDir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(midiDir, "web.json"), []byte(`{"port": 8080, "nginx_port": 0, "pid": 999}`), 0o644); err != nil {
		t.Fatal(err)
	}

	logger := config.SetupLogger("ERROR", &bytes.Buffer{})
	auth := platform.NewAuthManagerWithOptions(platform.AuthOptions{ConfigDir: dir, DisableFailureDelay: true, Logger: logger})
	runner := fakeCmdRunner{fn: func(_ context.Context, _ []string, _ platform.CmdOptions) platform.CmdResult {
		return platform.CmdResult{Code: 1}
	}}

	// Mock mode always returns false and omits port
	mockCfg := config.Config{BaseDir: dir, ConfigDir: dir, MockMode: true, Mode: config.ModeDedicated, Capabilities: config.DefaultCapabilities(config.ModeDedicated)}
	mockMgr := NewManager(mockCfg, auth, runner, nil, "", logger)
	mockMgr.runtimeDirFn = func() string { return rtDir }
	mockMgr.isPIDAlive = func(int) bool { return true }

	mockMux := http.NewServeMux()
	mockMgr.RegisterRoutes(mockMux)
	recMock := httptest.NewRecorder()
	mockMux.ServeHTTP(recMock, httptest.NewRequest(http.MethodGet, "/api/system/info", nil))
	var mockMap map[string]any
	if err := json.NewDecoder(recMock.Body).Decode(&mockMap); err != nil {
		t.Fatal(err)
	}
	if mockMap["midi_dashboard_active"] != false {
		t.Fatalf("expected mock midi_dashboard_active=false, got %#v", mockMap["midi_dashboard_active"])
	}
	if _, exists := mockMap["midi_dashboard_port"]; exists {
		t.Fatalf("expected mock midi_dashboard_port omitted, got %#v", mockMap["midi_dashboard_port"])
	}

	// Non-mock mode detects active midi-dashboard
	liveCfg := config.Config{BaseDir: dir, ConfigDir: dir, MockMode: false, Mode: config.ModeDedicated, Capabilities: config.DefaultCapabilities(config.ModeDedicated)}
	liveMgr := NewManager(liveCfg, auth, runner, nil, "", logger)
	liveMgr.runtimeDirFn = func() string { return rtDir }
	liveMgr.isPIDAlive = func(pid int) bool { return pid == 999 }

	liveMux := http.NewServeMux()
	liveMgr.RegisterRoutes(liveMux)
	recLive := httptest.NewRecorder()
	liveMux.ServeHTTP(recLive, httptest.NewRequest(http.MethodGet, "/api/system/info", nil))
	var liveInfo SystemInfo
	if err := json.NewDecoder(recLive.Body).Decode(&liveInfo); err != nil {
		t.Fatal(err)
	}
	if !liveInfo.MidiDashboardActive || liveInfo.MidiDashboardPort != 8080 {
		t.Fatalf("expected active=true port=8080, got active=%v port=%d", liveInfo.MidiDashboardActive, liveInfo.MidiDashboardPort)
	}
}

func TestSyncSystemdUnitForWebEnv(t *testing.T) {
	unitPath := filepath.Join(t.TempDir(), "music-dashboard.service")
	legacy := strings.Join([]string{
		"[Unit]",
		"Description=Music Server Web Management Dashboard",
		"After=network.target",
		"",
		"[Service]",
		"Type=simple",
		"WorkingDirectory=/srv/music-dashboard",
		"ExecStart=/srv/music-dashboard/music-dashboard --host 0.0.0.0 --port 8000 --data-dir /srv/music-dashboard/data",
		"Restart=always",
		"RestartSec=3",
		"",
		"[Install]",
		"WantedBy=default.target",
		"",
	}, "\n")
	if err := os.WriteFile(unitPath, []byte(legacy), 0o644); err != nil {
		t.Fatal(err)
	}

	changed, err := SyncSystemdUnitForWebEnv(unitPath)
	if err != nil {
		t.Fatalf("SyncSystemdUnitForWebEnv failed: %v", err)
	}
	if !changed {
		t.Fatal("expected unit to be modified")
	}
	updatedBytes, err := os.ReadFile(unitPath)
	if err != nil {
		t.Fatal(err)
	}
	updated := string(updatedBytes)
	for _, want := range []string{
		"Environment=APP_PORT=8000",
		"EnvironmentFile=-%h/.config/music-dashboard/web.env",
		"ExecStart=/srv/music-dashboard/music-dashboard --host 0.0.0.0 --port $APP_PORT --data-dir /srv/music-dashboard/data",
		"ExecStopPost=-/bin/rm -f %t/music-dashboard/web.json",
	} {
		if !strings.Contains(updated, want) {
			t.Fatalf("expected %q in updated unit:\n%s", want, updated)
		}
	}

	// Idempotency
	changed2, err := SyncSystemdUnitForWebEnv(unitPath)
	if err != nil || changed2 {
		t.Fatalf("expected idempotent second run (changed=false, err=nil), got changed=%v err=%v", changed2, err)
	}
}

func TestHandleWebPort(t *testing.T) {
	dir := t.TempDir()
	unitPath := filepath.Join(dir, "music-dashboard.service")
	legacyUnit := "[Unit]\nDescription=Test\n\n[Service]\nType=simple\nExecStart=/srv/music-dashboard/music-dashboard --host 0.0.0.0 --port 8000\nRestart=always\n\n[Install]\nWantedBy=default.target\n"
	if err := os.WriteFile(unitPath, []byte(legacyUnit), 0o644); err != nil {
		t.Fatal(err)
	}

	var daemonReloadCalls int32
	var restartCalls int32
	restartCh := make(chan struct{}, 1)

	logger := config.SetupLogger("ERROR", &bytes.Buffer{})
	cfg := config.Config{
		Host:         "127.0.0.1",
		Port:         8000,
		BaseDir:      dir,
		ConfigDir:    dir,
		MockMode:     false,
		Mode:         config.ModeDedicated,
		Capabilities: config.DefaultCapabilities(config.ModeDedicated),
	}
	auth := platform.NewAuthManagerWithOptions(platform.AuthOptions{ConfigDir: dir, DisableFailureDelay: true, Logger: logger})
	runner := fakeCmdRunner{fn: func(_ context.Context, argv []string, _ platform.CmdOptions) platform.CmdResult {
		if len(argv) >= 3 && argv[0] == "systemctl" && argv[1] == "--user" && argv[2] == "daemon-reload" {
			atomic.AddInt32(&daemonReloadCalls, 1)
		}
		return platform.CmdResult{Code: 0}
	}}
	mgr := NewManager(cfg, auth, runner, nil, "", logger)
	mgr.dashboardUnitPath = unitPath
	mgr.restartDelay = 10 * time.Millisecond
	mgr.restartService = func(context.Context) {
		atomic.AddInt32(&restartCalls, 1)
		select {
		case restartCh <- struct{}{}:
		default:
		}
	}

	mux := http.NewServeMux()
	mgr.RegisterRoutes(mux)

	// 401 unauthenticated
	rec401 := httptest.NewRecorder()
	mux.ServeHTTP(rec401, httptest.NewRequest(http.MethodPost, "/api/system/port", strings.NewReader(`{"port":8099}`)))
	if rec401.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401, got %d", rec401.Code)
	}

	tok, err := auth.CreateSession()
	if err != nil {
		t.Fatal(err)
	}
	doPort := func(body string) *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodPost, "/api/system/port", strings.NewReader(body))
		req.Header.Set("X-Admin-Token", tok)
		rec := httptest.NewRecorder()
		mux.ServeHTTP(rec, req)
		return rec
	}

	// 400 invalid ports & same port
	for _, body := range []string{`{"port":80}`, `{"port":1023}`, `{"port":65536}`, `{"port":8000}`} {
		rec := doPort(body)
		if rec.Code != http.StatusBadRequest {
			t.Fatalf("body %s: expected 400, got %d (%s)", body, rec.Code, rec.Body.String())
		}
	}

	// 409 conflict on bound port
	busyLn, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer busyLn.Close()
	busyPort := busyLn.Addr().(*net.TCPAddr).Port
	rec409 := doPort(`{"port":` + itoa(busyPort) + `}`)
	if rec409.Code != http.StatusConflict {
		t.Fatalf("expected 409 conflict for busy port %d, got %d (%s)", busyPort, rec409.Code, rec409.Body.String())
	}

	// Find a free ephemeral port
	freeLn, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	freePort := freeLn.Addr().(*net.TCPAddr).Port
	_ = freeLn.Close()

	recOK := doPort(`{"port":` + itoa(freePort) + `}`)
	if recOK.Code != http.StatusOK {
		t.Fatalf("expected 200 OK for free port %d, got %d (%s)", freePort, recOK.Code, recOK.Body.String())
	}
	var resp map[string]any
	if err := json.NewDecoder(recOK.Body).Decode(&resp); err != nil {
		t.Fatal(err)
	}
	if int(resp["port"].(float64)) != freePort || int(resp["previous_port"].(float64)) != 8000 || resp["restarting"] != true {
		t.Fatalf("unexpected response payload: %+v", resp)
	}

	envBytes, err := os.ReadFile(filepath.Join(dir, "web.env"))
	if err != nil {
		t.Fatalf("expected web.env to be written: %v", err)
	}
	if got := string(envBytes); got != "APP_PORT="+itoa(freePort)+"\n" {
		t.Fatalf("unexpected web.env content: %q", got)
	}
	if gotPort, ok := config.ReadWebEnvPort(dir); !ok || gotPort != freePort {
		t.Fatalf("ReadWebEnvPort returned (%d, %v), want (%d, true)", gotPort, ok, freePort)
	}

	if atomic.LoadInt32(&daemonReloadCalls) != 1 {
		t.Fatalf("expected 1 daemon-reload call, got %d", atomic.LoadInt32(&daemonReloadCalls))
	}

	select {
	case <-restartCh:
	case <-time.After(2 * time.Second):
		t.Fatal("timed out waiting for async service restart callback")
	}
	if atomic.LoadInt32(&restartCalls) != 1 {
		t.Fatalf("expected 1 restart call, got %d", atomic.LoadInt32(&restartCalls))
	}
}

func itoa(n int) string {
	b, _ := json.Marshal(n)
	return string(b)
}
