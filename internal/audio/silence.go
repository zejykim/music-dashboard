package audio

import (
	"context"
	"encoding/binary"
	"io"
	"os/exec"
	"regexp"
	"strings"
	"time"

	"music-dashboard/internal/platform"
)

type bluezPlayerInfo struct {
	Path         string
	Iface        string
	Status       string
	Title        string
	Alias        string
	MAC          string
	Controllable bool
}

var (
	bluezDevPathRegex = regexp.MustCompile(`^/org/bluez/hci\d+/dev_([0-9A-Fa-f_]{17})$`)
	quotedStringRegex = regexp.MustCompile(`"([^"]+)"`)
	avrcpStatusRegex  = regexp.MustCompile(`"([a-zA-Z0-9_-]+)"`)
	avrcpTitleRegex   = regexp.MustCompile(`"Title"\s+s\s+"([^"]+)"`)
)

// peakFromWAVBytes computes the maximum absolute 16-bit signed PCM amplitude after the 44-byte WAV header.
func peakFromWAVBytes(data []byte) int {
	if len(data) <= 44 {
		return 0
	}
	pcm := data[44:]
	sampleCount := len(pcm) / 2
	peak := 0
	for i := 0; i < sampleCount; i++ {
		s := int(int16(binary.LittleEndian.Uint16(pcm[i*2 : i*2+2])))
		if s < 0 {
			s = -s
		}
		if s > peak {
			peak = s
		}
	}
	return peak
}

func (e *Engine) sampleNodeAudible(ctx context.Context, objectID string, cache *audibleCache, peakThreshold int) bool {
	if e.cfg.MockMode {
		return true
	}

	cache.mu.Lock()
	if !cache.ts.IsZero() && time.Since(cache.ts) < 2500*time.Millisecond {
		res := cache.audible
		cache.mu.Unlock()
		return res
	}
	cache.mu.Unlock()

	audible := false
	if objectID != "" {
		sampleCtx, cancel := context.WithTimeout(ctx, 550*time.Millisecond)
		cmd := exec.CommandContext(sampleCtx, "pw-record", "--target="+objectID, "-")
		stdout, err := cmd.StdoutPipe()
		if err == nil {
			if startErr := cmd.Start(); startErr == nil {
				buf := make([]byte, 2048)
				n, _ := io.ReadFull(stdout, buf)
				cancel()
				_ = cmd.Wait()
				if n > 44 {
					audible = peakFromWAVBytes(buf[:n]) >= peakThreshold
				}
			} else {
				cancel()
			}
		} else {
			cancel()
		}
	}

	cache.mu.Lock()
	cache.ts = time.Now()
	cache.audible = audible
	cache.mu.Unlock()
	return audible
}

func (e *Engine) isBluetoothStreamAudible(ctx context.Context, objectID string) bool {
	if e.cfg.MockMode {
		return true
	}

	e.btAudibleCache.mu.Lock()
	if !e.btAudibleCache.ts.IsZero() && time.Since(e.btAudibleCache.ts) < 2500*time.Millisecond {
		res := e.btAudibleCache.audible
		e.btAudibleCache.mu.Unlock()
		return res
	}
	e.btAudibleCache.mu.Unlock()

	if btInfo := e.findBluezMediaPlayer(ctx); btInfo != nil && btInfo.Controllable && btInfo.Status == "playing" {
		e.btAudibleCache.mu.Lock()
		e.btAudibleCache.ts = time.Now()
		e.btAudibleCache.audible = true
		e.btAudibleCache.mu.Unlock()
		return true
	}

	return e.sampleNodeAudible(ctx, objectID, &e.btAudibleCache, 25)
}

func (e *Engine) isLineInStreamAudible(ctx context.Context, objectID string) bool {
	if e.cfg.MockMode {
		return false
	}
	return e.sampleNodeAudible(ctx, objectID, &e.lineInAudibleCache, 120)
}

func (e *Engine) findBluezMediaPlayer(ctx context.Context) *bluezPlayerInfo {
	if e.cfg.MockMode {
		return nil
	}
	res := e.runner.Run(ctx, []string{"busctl", "tree", "--list", "org.bluez"}, platform.CmdOptions{Timeout: 2 * time.Second})
	if res.Code != 0 || res.Stdout == "" {
		return nil
	}

	playerPath := ""
	var devPaths []string
	for _, rawLine := range strings.Split(res.Stdout, "\n") {
		cand := strings.TrimSpace(rawLine)
		if strings.Contains(cand, "/player") && strings.HasPrefix(cand, "/org/bluez/") {
			playerPath = cand
		} else if bluezDevPathRegex.MatchString(cand) {
			devPaths = append(devPaths, cand)
		}
	}

	devAlias := ""
	devMAC := ""
	mediaCtrlPath := ""
	for _, dp := range devPaths {
		rConn := e.runner.Run(ctx, []string{"busctl", "get-property", "org.bluez", dp, "org.bluez.Device1", "Connected"}, platform.CmdOptions{Timeout: 2 * time.Second})
		if rConn.Code == 0 && strings.Contains(strings.ToLower(rConn.Stdout), "true") {
			if match := bluezDevPathRegex.FindStringSubmatch(dp); len(match) >= 2 {
				devMAC = strings.ToUpper(strings.ReplaceAll(match[1], "_", ":"))
			}
			rAlias := e.runner.Run(ctx, []string{"busctl", "get-property", "org.bluez", dp, "org.bluez.Device1", "Alias"}, platform.CmdOptions{Timeout: 2 * time.Second})
			if rAlias.Code == 0 {
				if mAl := quotedStringRegex.FindStringSubmatch(rAlias.Stdout); len(mAl) >= 2 {
					devAlias = strings.TrimSpace(mAl[1])
				}
			}
			rMC := e.runner.Run(ctx, []string{"busctl", "get-property", "org.bluez", dp, "org.bluez.MediaControl1", "Connected"}, platform.CmdOptions{Timeout: 2 * time.Second})
			if rMC.Code == 0 && strings.Contains(strings.ToLower(rMC.Stdout), "true") {
				mediaCtrlPath = dp
			}
			break
		}
	}

	if playerPath != "" {
		status := "stopped"
		rSt := e.runner.Run(ctx, []string{"busctl", "get-property", "org.bluez", playerPath, "org.bluez.MediaPlayer1", "Status"}, platform.CmdOptions{Timeout: 2 * time.Second})
		if rSt.Code == 0 {
			if m := avrcpStatusRegex.FindStringSubmatch(rSt.Stdout); len(m) >= 2 {
				status = strings.ToLower(m[1])
			}
		}
		title := ""
		rTr := e.runner.Run(ctx, []string{"busctl", "get-property", "org.bluez", playerPath, "org.bluez.MediaPlayer1", "Track"}, platform.CmdOptions{Timeout: 2 * time.Second})
		if rTr.Code == 0 {
			if m := avrcpTitleRegex.FindStringSubmatch(rTr.Stdout); len(m) >= 2 {
				title = strings.TrimSpace(m[1])
			}
		}
		return &bluezPlayerInfo{
			Path:         playerPath,
			Iface:        "org.bluez.MediaPlayer1",
			Status:       status,
			Title:        title,
			Alias:        devAlias,
			MAC:          devMAC,
			Controllable: true,
		}
	}

	if mediaCtrlPath != "" {
		return &bluezPlayerInfo{
			Path:         mediaCtrlPath,
			Iface:        "org.bluez.MediaControl1",
			Status:       "playing",
			Alias:        devAlias,
			MAC:          devMAC,
			Controllable: true,
		}
	}

	if devMAC != "" {
		return &bluezPlayerInfo{
			Status:       "playing",
			Alias:        devAlias,
			MAC:          devMAC,
			Controllable: false,
		}
	}
	return nil
}

func (e *Engine) sendBluezPlayerCmd(ctx context.Context, info *bluezPlayerInfo, method string) bool {
	if e.cfg.MockMode {
		return true
	}
	if info == nil || info.Path == "" || info.Iface == "" {
		return false
	}
	res := e.runner.Run(ctx, []string{"busctl", "call", "org.bluez", info.Path, info.Iface, method}, platform.CmdOptions{Timeout: 3 * time.Second})
	return res.Code == 0
}
