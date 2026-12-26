package updates

import (
	"bufio"
	"context"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"sync"
	"time"

	"github.com/gorilla/websocket"

	"music-dashboard/internal/config"
	"music-dashboard/internal/platform"
)

const aptHelperPath = "/usr/local/sbin/music-dashboard-apt"

var upgradableLineRegex = regexp.MustCompile(`^([^/]+)/\S+\s+(\S+)\s+(\S+)\s+\[(?:upgradable from|업그레이드 가능 대상):\s*([^\]]+)\]`)

// UpgradablePackage represents one upgradable apt package.
type UpgradablePackage struct {
	Name             string `json:"name"`
	CurrentVersion   string `json:"current_version"`
	CandidateVersion string `json:"candidate_version"`
	Architecture     string `json:"architecture"`
	KeptBack         bool   `json:"kept_back"`
}

// UpdateStatusResponse matches GET /api/updates/status.
type UpdateStatusResponse struct {
	UpgradableCount    int                 `json:"upgradable_count"`
	SafeUpgradeCount   int                 `json:"safe_upgrade_count"`
	DistUpgradeCount   int                 `json:"dist_upgrade_count"`
	Packages           []UpgradablePackage `json:"packages"`
	RebootRequired     bool                `json:"reboot_required"`
	RebootRequiredPkgs []string            `json:"reboot_required_pkgs"`
}

// Manager manages apt update inspection, checks, WebSocket streaming upgrades, and app binary self-updates.
type Manager struct {
	cfg             config.Config
	auth            *platform.AuthManager
	runner          platform.CmdRunner
	logger          *slog.Logger
	updateMu        sync.Mutex
	rebootFlagPaths []string
	rebootPkgsPaths []string
	mockStepDelay   time.Duration
	upgrader        websocket.Upgrader

	appUpdateMu        sync.Mutex
	appApplyMu         sync.Mutex
	appUpdateCache     *AppUpdateInfo
	appUpdateCachedAt  time.Time
	appUpdateJob       AppUpdateJobStatus
	updateRepo         string
	githubAPIBase      string
	downloadBase       string
	apiHTTPClient      *http.Client
	downloadHTTPClient *http.Client
	goos               string
	goarch             string
	exePathFn          func() (string, error)
	restartDelay       time.Duration
}

// NewManager constructs an updates Manager.
func NewManager(cfg config.Config, auth *platform.AuthManager, runner platform.CmdRunner, logger *slog.Logger) *Manager {
	if logger == nil {
		logger = slog.Default()
	}
	repo := strings.TrimSpace(os.Getenv("MUSIC_DASHBOARD_UPDATE_REPO"))
	if repo == "" {
		repo = defaultUpdateRepo
	}
	return &Manager{
		cfg:             cfg,
		auth:            auth,
		runner:          runner,
		logger:          logger,
		rebootFlagPaths: []string{"/var/run/reboot-required", "/run/reboot-required"},
		rebootPkgsPaths: []string{"/var/run/reboot-required.pkgs", "/run/reboot-required.pkgs"},
		mockStepDelay:   400 * time.Millisecond,
		upgrader: websocket.Upgrader{
			CheckOrigin: func(*http.Request) bool { return true },
		},
		updateRepo:         repo,
		githubAPIBase:      "https://api.github.com",
		apiHTTPClient:      &http.Client{Timeout: 10 * time.Second},
		downloadHTTPClient: &http.Client{Timeout: 180 * time.Second},
		goos:               runtime.GOOS,
		goarch:             runtime.GOARCH,
		exePathFn:          defaultExecutablePath,
		restartDelay:       800 * time.Millisecond,
	}
}

func defaultExecutablePath() (string, error) {
	exe, err := os.Executable()
	if err != nil {
		return "", err
	}
	if resolved, err := filepath.EvalSymlinks(exe); err == nil {
		return resolved, nil
	}
	return exe, nil
}

// RegisterRoutes mounts /api/updates endpoints onto mux.
func (m *Manager) RegisterRoutes(mux *http.ServeMux) {
	requireAdmin := platform.RequireAdmin(m.auth)

	mux.HandleFunc("GET /api/updates/app", m.handleAppUpdateStatus)
	mux.Handle("POST /api/updates/app/apply", requireAdmin(http.HandlerFunc(m.handleAppUpdateApply)))

	mux.HandleFunc("GET /api/updates/status", m.handleStatus)
	mux.Handle("POST /api/updates/check",
		platform.RequireCap(m.cfg.Capabilities, config.CapAPTUpdates)(
			requireAdmin(http.HandlerFunc(m.handleCheck)),
		),
	)
	mux.HandleFunc("GET /api/updates/ws/run", m.handleWSRun)
}

func (m *Manager) getRebootRequired() (bool, []string) {
	pkgs := []string{}
	if m.cfg.MockMode {
		return false, pkgs
	}
	required := false
	for _, p := range m.rebootFlagPaths {
		if _, err := os.Stat(p); err == nil {
			required = true
			break
		}
	}
	seen := make(map[string]struct{})
	for _, pkgFile := range m.rebootPkgsPaths {
		f, err := os.Open(pkgFile)
		if err != nil {
			continue
		}
		scanner := bufio.NewScanner(f)
		for scanner.Scan() {
			name := strings.TrimSpace(scanner.Text())
			if name != "" {
				if _, ok := seen[name]; !ok {
					seen[name] = struct{}{}
					pkgs = append(pkgs, name)
				}
			}
		}
		_ = f.Close()
		break
	}
	return required, pkgs
}

func parseUpgradableOutput(stdout string) []UpgradablePackage {
	packages := []UpgradablePackage{}
	for _, rawLine := range strings.Split(stdout, "\n") {
		line := strings.TrimSpace(rawLine)
		if line == "" || strings.HasPrefix(line, "Listing...") || strings.HasPrefix(line, "목록...") {
			continue
		}
		matches := upgradableLineRegex.FindStringSubmatch(line)
		if len(matches) == 5 {
			packages = append(packages, UpgradablePackage{
				Name:             matches[1],
				CandidateVersion: matches[2],
				Architecture:     matches[3],
				CurrentVersion:   matches[4],
			})
		}
	}
	return packages
}

func parseKeptBackPackages(stdout string) map[string]struct{} {
	kept := make(map[string]struct{})
	inSection := false
	for _, rawLine := range strings.Split(stdout, "\n") {
		trimmed := strings.TrimSpace(rawLine)
		if strings.HasPrefix(trimmed, "The following packages have been kept back:") {
			inSection = true
			continue
		}
		if !inSection {
			continue
		}
		if rawLine == "" || (!strings.HasPrefix(rawLine, " ") && !strings.HasPrefix(rawLine, "\t")) {
			inSection = false
			continue
		}
		for _, tok := range strings.Fields(trimmed) {
			if idx := strings.IndexByte(tok, ':'); idx > 0 {
				tok = tok[:idx]
			}
			if tok != "" {
				kept[tok] = struct{}{}
			}
		}
	}
	return kept
}

func (m *Manager) handleStatus(w http.ResponseWriter, r *http.Request) {
	if m.cfg.MockMode {
		platform.WriteJSON(w, http.StatusOK, UpdateStatusResponse{
			UpgradableCount:  3,
			SafeUpgradeCount: 2,
			DistUpgradeCount: 1,
			Packages: []UpgradablePackage{
				{Name: "pipewire", CurrentVersion: "0.3.65-3", CandidateVersion: "0.3.65-4", Architecture: "arm64"},
				{Name: "wireplumber", CurrentVersion: "0.4.13-1", CandidateVersion: "0.4.13-2", Architecture: "arm64"},
				{Name: "linux-image-arm64", CurrentVersion: "6.12.1-1", CandidateVersion: "6.12.2-1", Architecture: "arm64", KeptBack: true},
			},
			RebootRequired:     false,
			RebootRequiredPkgs: []string{},
		})
		return
	}

	res := m.runner.Run(r.Context(), []string{"apt", "list", "--upgradable"}, platform.CmdOptions{Timeout: 30 * time.Second})
	packages := []UpgradablePackage{}
	if res.Code == 0 && res.Stdout != "" {
		packages = parseUpgradableOutput(res.Stdout)
	}

	safeCount := len(packages)
	distCount := 0
	if len(packages) > 0 {
		simRes := m.runner.Run(r.Context(), []string{"env", "LC_ALL=C", "apt-get", "-s", "upgrade"}, platform.CmdOptions{Timeout: 30 * time.Second})
		if simRes.Code == 0 && simRes.Stdout != "" {
			kept := parseKeptBackPackages(simRes.Stdout)
			if len(kept) > 0 {
				safeCount = 0
				for i := range packages {
					if _, ok := kept[packages[i].Name]; ok {
						packages[i].KeptBack = true
						distCount++
					} else {
						safeCount++
					}
				}
			}
		}
	}

	rebootReq, rebootPkgs := m.getRebootRequired()

	platform.WriteJSON(w, http.StatusOK, UpdateStatusResponse{
		UpgradableCount:    len(packages),
		SafeUpgradeCount:   safeCount,
		DistUpgradeCount:   distCount,
		Packages:           packages,
		RebootRequired:     rebootReq,
		RebootRequiredPkgs: rebootPkgs,
	})
}

func (m *Manager) handleCheck(w http.ResponseWriter, r *http.Request) {
	if m.cfg.MockMode {
		platform.WriteJSON(w, http.StatusOK, map[string]string{
			"status":  "ok",
			"message": "Windows mock: apt update completed",
		})
		return
	}

	if !m.updateMu.TryLock() {
		platform.WriteError(w, platform.ErrConflict("이미 다른 업데이트 작업이 진행 중입니다."))
		return
	}
	defer m.updateMu.Unlock()

	res := m.runner.Run(r.Context(), []string{"sudo", aptHelperPath, "update"}, platform.CmdOptions{Timeout: 120 * time.Second})
	if res.Code != 0 {
		detail := res.Stderr
		if detail == "" {
			detail = res.Stdout
		}
		platform.WriteError(w, platform.ErrInternal(fmt.Sprintf("패키지 목록 갱신 실패: %s", detail)))
		return
	}
	platform.WriteJSON(w, http.StatusOK, map[string]string{
		"status":  "ok",
		"message": "패키지 목록 갱신 완료",
	})
}

type wsRunRequest struct {
	Action string `json:"action"`
	Token  string `json:"token"`
}

func (m *Manager) handleWSRun(w http.ResponseWriter, r *http.Request) {
	conn, err := m.upgrader.Upgrade(w, r, nil)
	if err != nil {
		return
	}
	defer conn.Close()

	var req wsRunRequest
	if err := conn.ReadJSON(&req); err != nil {
		return
	}

	if !m.cfg.Capabilities.Allowed(config.CapAPTUpdates) {
		_ = conn.WriteJSON(map[string]any{
			"type":    "error",
			"code":    "feature_disabled",
			"message": "공용 서버 모드에서는 OS 패키지 업데이트가 비활성화되어 있습니다.",
		})
		return
	}

	if m.auth == nil || !m.auth.ValidateToken(req.Token) {
		_ = conn.WriteJSON(map[string]any{
			"type":    "error",
			"code":    "auth_required",
			"message": "관리자 인증이 필요합니다. 다시 로그인 후 시도해주세요.",
		})
		return
	}

	if !m.updateMu.TryLock() {
		_ = conn.WriteJSON(map[string]any{
			"type":    "error",
			"message": "이미 다른 업데이트 작업이 진행 중입니다. 잠시 후 다시 시도해주세요.",
		})
		return
	}
	defer m.updateMu.Unlock()

	var cmd string
	switch req.Action {
	case "apt_update":
		cmd = fmt.Sprintf("sudo %s update && apt list --upgradable 2>/dev/null", aptHelperPath)
	case "apt_upgrade":
		cmd = fmt.Sprintf("sudo %s upgrade && sudo %s clean", aptHelperPath, aptHelperPath)
	case "apt_dist_upgrade":
		cmd = fmt.Sprintf("sudo %s dist-upgrade && sudo %s clean", aptHelperPath, aptHelperPath)
	default:
		_ = conn.WriteJSON(map[string]any{
			"type":    "error",
			"message": fmt.Sprintf("지원하지 않는 동작입니다: %s", req.Action),
		})
		return
	}

	if err := conn.WriteJSON(map[string]any{
		"type":    "start",
		"action":  req.Action,
		"command": cmd,
	}); err != nil {
		return
	}

	if m.cfg.MockMode {
		steps := []string{
			fmt.Sprintf("Executing mock command: %s", cmd),
			"Reading package lists... Done",
			"Building dependency tree... Done",
			"Reading state information... Done",
			"Calculating upgrade... Done",
			"The following packages will be upgraded: pipewire wireplumber curl",
			"3 upgraded, 0 newly installed, 0 to remove and 0 not upgraded.",
			"Inst pipewire [0.3.65-3] (0.3.65-4 Raspberry Pi Foundation:bookworm [arm64])",
			"Inst wireplumber [0.4.13-1] (0.4.13-2 Raspberry Pi Foundation:bookworm [arm64])",
			"Setting up pipewire (0.3.65-4) ...",
			"Setting up wireplumber (0.4.13-2) ...",
			"Processing triggers for man-db ...",
			"Update completed successfully! 🎉",
		}
		for _, step := range steps {
			if err := conn.WriteJSON(map[string]any{
				"type": "log",
				"data": step + "\r\n",
			}); err != nil {
				return
			}
			if m.mockStepDelay > 0 {
				select {
				case <-r.Context().Done():
					return
				case <-time.After(m.mockStepDelay):
				}
			}
		}
		_ = conn.WriteJSON(map[string]any{
			"type":       "done",
			"returncode": 0,
		})
		return
	}

	ctx, cancel := context.WithCancel(r.Context())
	defer cancel()

	var wsMu sync.Mutex
	code, streamErr := m.runner.Stream(ctx, cmd, platform.CmdOptions{Timeout: -1}, func(line string) error {
		wsMu.Lock()
		defer wsMu.Unlock()
		return conn.WriteJSON(map[string]any{
			"type": "log",
			"data": line,
		})
	})
	if streamErr != nil {
		_ = conn.WriteJSON(map[string]any{
			"type":    "error",
			"message": streamErr.Error(),
		})
		return
	}

	_ = conn.WriteJSON(map[string]any{
		"type": "log",
		"data": fmt.Sprintf("\n[Process exited with code %d]\n", code),
	})

	rebootReq, rebootPkgs := m.getRebootRequired()
	_ = conn.WriteJSON(map[string]any{
		"type":                 "done",
		"returncode":           code,
		"reboot_required":      rebootReq,
		"reboot_required_pkgs": rebootPkgs,
	})
}
