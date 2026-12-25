package system

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	"music-dashboard/internal/platform"
)

const (
	// DefaultNginxSitePath is the default enabled Nginx site path created by setup-nginx.sh.
	DefaultNginxSitePath = "/etc/nginx/sites-enabled/music-dashboard"

	musicDashboardRuntimeApp = "music-dashboard"
	midiDashboardRuntimeApp  = "mt32-pipewire"
	webEnvFilename           = "web.env"
	webRuntimeFilename       = "web.json"
	webEnvUnitDirective      = "EnvironmentFile=-%h/.config/music-dashboard/web.env"
	execStopPostDirective    = "ExecStopPost=-/bin/rm -f %t/music-dashboard/web.json"
)

var (
	execStartPortRegex = regexp.MustCompile(`(--port(?:=|\s+))(\d+)`)
	listenAddrPortRe   = regexp.MustCompile(`^(?:\[[^\]]+\]|[^:\s]+):(\d+)$`)
	digitsOnlyRe       = regexp.MustCompile(`^\d+$`)
)

// WebRuntimeInfo describes the JSON schema stored in $XDG_RUNTIME_DIR/<app>/web.json
// for mutual discovery between music-dashboard and mt32-pipewire (midi-dashboard).
type WebRuntimeInfo struct {
	Port      int `json:"port"`
	NginxPort int `json:"nginx_port"`
	PID       int `json:"pid"`
}

// WebRuntimeFilePath returns $XDG_RUNTIME_DIR/<appName>/web.json, or "" when runtimeDir is empty.
func WebRuntimeFilePath(runtimeDir, appName string) string {
	dir := strings.TrimSpace(runtimeDir)
	if dir == "" || strings.TrimSpace(appName) == "" {
		return ""
	}
	return filepath.Join(dir, appName, webRuntimeFilename)
}

// WriteWebRuntimeFile atomically writes music-dashboard's web.json under runtimeDir.
// When runtimeDir is empty, it returns ("", nil) without error (best-effort behavior).
func WriteWebRuntimeFile(runtimeDir string, info WebRuntimeInfo) (string, error) {
	path := WebRuntimeFilePath(runtimeDir, musicDashboardRuntimeApp)
	if path == "" {
		return "", nil
	}
	if err := platform.WriteJSONAtomic(path, info, 0o644); err != nil {
		return "", err
	}
	return path, nil
}

// RemoveWebRuntimeFile removes web.json if path is non-empty, ignoring missing files.
func RemoveWebRuntimeFile(path string) error {
	if strings.TrimSpace(path) == "" {
		return nil
	}
	err := os.Remove(path)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return nil
}

// DetectMidiDashboard passively inspects $XDG_RUNTIME_DIR/mt32-pipewire/web.json
// and checks whether its recorded PID is alive. No external commands are executed.
func DetectMidiDashboard(runtimeDir string, isPIDAlive func(int) bool) (bool, int) {
	if isPIDAlive == nil {
		return false, 0
	}
	path := WebRuntimeFilePath(runtimeDir, midiDashboardRuntimeApp)
	if path == "" {
		return false, 0
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return false, 0
	}
	var info WebRuntimeInfo
	if err := json.Unmarshal(raw, &info); err != nil {
		return false, 0
	}
	if info.PID <= 0 || !isPIDAlive(info.PID) {
		return false, 0
	}
	if info.NginxPort > 0 && info.NginxPort <= 65535 {
		return true, info.NginxPort
	}
	if info.Port > 0 && info.Port <= 65535 {
		return true, info.Port
	}
	return false, 0
}

// ParseNginxDirectPort returns the directly accessible Nginx listen port when the site
// configuration contains either `server_name _` or a `listen ... default_server` directive.
// Returns 0 when the site is hostname-only (virtual host) or no valid port is found.
func ParseNginxDirectPort(content string) int {
	directAccessible := false
	ipv4Port := 0
	ipv6Port := 0

	for _, rawLine := range strings.Split(content, "\n") {
		line := rawLine
		if idx := strings.IndexByte(line, '#'); idx >= 0 {
			line = line[:idx]
		}
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}

		for _, stmt := range strings.Split(line, ";") {
			fields := strings.Fields(strings.TrimSpace(stmt))
			if len(fields) < 2 {
				continue
			}
			directive := strings.ToLower(fields[0])
			switch directive {
			case "server_name":
				for _, tok := range fields[1:] {
					if tok == "_" {
						directAccessible = true
						break
					}
				}
			case "listen":
				for _, tok := range fields[2:] {
					if strings.EqualFold(tok, "default_server") {
						directAccessible = true
						break
					}
				}
				endpoint := fields[1]
				isIPv6 := strings.HasPrefix(endpoint, "[::]")
				if port := parseNginxListenPort(endpoint); port > 0 {
					if isIPv6 {
						if ipv6Port == 0 {
							ipv6Port = port
						}
					} else if ipv4Port == 0 {
						ipv4Port = port
					}
				}
			}
		}
	}

	if !directAccessible {
		return 0
	}
	if ipv4Port > 0 {
		return ipv4Port
	}
	return ipv6Port
}

func parseNginxListenPort(endpoint string) int {
	var portStr string
	if digitsOnlyRe.MatchString(endpoint) {
		portStr = endpoint
	} else if m := listenAddrPortRe.FindStringSubmatch(endpoint); len(m) == 2 {
		portStr = m[1]
	} else {
		return 0
	}
	p, err := strconv.Atoi(portStr)
	if err != nil || p < 1 || p > 65535 {
		return 0
	}
	return p
}

// DetectNginxDirectPort checks whether nginx is active and parses the directly accessible
// port from sitePath. Returns 0 when nginx is inactive, missing, or hostname-only.
func DetectNginxDirectPort(ctx context.Context, runner platform.CmdRunner, sitePath string) int {
	if runner == nil || strings.TrimSpace(sitePath) == "" {
		return 0
	}
	res := runner.Run(ctx, []string{"systemctl", "is-active", "nginx"}, platform.CmdOptions{Timeout: 2 * time.Second})
	if res.Code != 0 || strings.TrimSpace(res.Stdout) != "active" {
		return 0
	}
	raw, err := os.ReadFile(sitePath)
	if err != nil {
		return 0
	}
	return ParseNginxDirectPort(string(raw))
}

// WriteWebEnvPort atomically saves APP_PORT=<port> into <configDir>/web.env (0600).
func WriteWebEnvPort(configDir string, port int) (string, error) {
	if port < 1024 || port > 65535 {
		return "", fmt.Errorf("invalid port %d: must be between 1024 and 65535", port)
	}
	if strings.TrimSpace(configDir) == "" {
		return "", errors.New("config directory is empty")
	}
	envPath := filepath.Join(configDir, webEnvFilename)
	content := fmt.Sprintf("APP_PORT=%d\n", port)
	if err := platform.WriteFileAtomic(envPath, []byte(content), 0o600); err != nil {
		return "", err
	}
	return envPath, nil
}

// SyncSystemdUnitForWebEnv ensures a user systemd unit loads web.env, uses --port $APP_PORT,
// and cleans up %t/music-dashboard/web.json on stop. Returns (changed, err).
// Missing unit files are ignored and return (false, nil).
func SyncSystemdUnitForWebEnv(unitPath string) (bool, error) {
	if strings.TrimSpace(unitPath) == "" {
		return false, nil
	}
	raw, err := os.ReadFile(unitPath)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return false, nil
		}
		return false, err
	}

	original := strings.ReplaceAll(string(raw), "\r\n", "\n")
	lines := strings.Split(original, "\n")

	inService := false
	serviceIdx := -1
	serviceEndIdx := len(lines)
	hasEnvPort := false
	hasEnvFile := false
	hasExecStopPost := false
	fallbackPort := "8000"

	for i, line := range lines {
		trimmed := strings.TrimSpace(line)
		if strings.HasPrefix(trimmed, "[") && strings.HasSuffix(trimmed, "]") {
			if inService {
				serviceEndIdx = i
				inService = false
			}
			if trimmed == "[Service]" {
				inService = true
				serviceIdx = i
			}
			continue
		}
		if !inService {
			continue
		}
		if strings.HasPrefix(trimmed, "Environment=APP_PORT=") {
			hasEnvPort = true
		} else if trimmed == webEnvUnitDirective {
			hasEnvFile = true
		} else if trimmed == execStopPostDirective {
			hasExecStopPost = true
		} else if strings.HasPrefix(line, "ExecStart=") {
			if m := execStartPortRegex.FindStringSubmatch(line); len(m) == 3 {
				if p, pErr := strconv.Atoi(m[2]); pErr == nil && p >= 1024 && p <= 65535 {
					fallbackPort = m[2]
				}
				lines[i] = execStartPortRegex.ReplaceAllString(line, "${1}$$APP_PORT")
			}
		}
	}

	if serviceIdx >= 0 {
		var toInsertBeforeExec []string
		if !hasEnvPort {
			toInsertBeforeExec = append(toInsertBeforeExec, "Environment=APP_PORT="+fallbackPort)
		}
		if !hasEnvFile {
			toInsertBeforeExec = append(toInsertBeforeExec, webEnvUnitDirective)
		}
		if len(toInsertBeforeExec) > 0 {
			insertAt := serviceIdx + 1
			for i := serviceIdx + 1; i < serviceEndIdx; i++ {
				if strings.HasPrefix(strings.TrimSpace(lines[i]), "ExecStart=") {
					insertAt = i
					break
				}
			}
			updated := make([]string, 0, len(lines)+len(toInsertBeforeExec))
			updated = append(updated, lines[:insertAt]...)
			updated = append(updated, toInsertBeforeExec...)
			updated = append(updated, lines[insertAt:]...)
			lines = updated
			serviceEndIdx += len(toInsertBeforeExec)
		}

		if !hasExecStopPost {
			insertAt := serviceEndIdx
			for insertAt > serviceIdx+1 && strings.TrimSpace(lines[insertAt-1]) == "" {
				insertAt--
			}
			updated := make([]string, 0, len(lines)+1)
			updated = append(updated, lines[:insertAt]...)
			updated = append(updated, execStopPostDirective)
			updated = append(updated, lines[insertAt:]...)
			lines = updated
		}
	}

	result := strings.Join(lines, "\n")
	if result == original {
		return false, nil
	}
	if err := platform.WriteFileAtomic(unitPath, []byte(result), 0o644); err != nil {
		return false, err
	}
	return true, nil
}
