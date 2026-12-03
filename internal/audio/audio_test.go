package audio

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"strings"
	"sync"
	"testing"
	"time"

	"music-dashboard/internal/config"
	"music-dashboard/internal/platform"
)

type fakeAudioRunner struct {
	mu      sync.Mutex
	calls   []string
	handler func(cmd string) platform.CmdResult
}

func (f *fakeAudioRunner) Run(_ context.Context, args []string, _ platform.CmdOptions) platform.CmdResult {
	cmd := strings.Join(args, " ")
	f.mu.Lock()
	f.calls = append(f.calls, cmd)
	f.mu.Unlock()
	if f.handler != nil {
		return f.handler(cmd)
	}
	return platform.CmdResult{Code: 0}
}

func (f *fakeAudioRunner) RunShell(context.Context, string, platform.CmdOptions) platform.CmdResult {
	return platform.CmdResult{}
}

func (f *fakeAudioRunner) Stream(context.Context, string, platform.CmdOptions, func(string) error) (int, error) {
	return 0, nil
}

type fakeYT struct {
	loading bool
	title   string
}

func (f *fakeYT) IsPlaying() bool                        { return false }
func (f *fakeYT) IsPaused() bool                         { return false }
func (f *fakeYT) IsLoading() (bool, string)              { return f.loading, f.title }
func (f *fakeYT) CurrentTitle() string                   { return "" }
func (f *fakeYT) LastPlayedAt() int64                    { return 0 }
func (f *fakeYT) LatestRecentURL() string                { return "" }
func (f *fakeYT) LatestRecentTitle() string              { return "" }
func (f *fakeYT) Volume() int                            { return 100 }
func (f *fakeYT) SetVolumeProperty(context.Context, int) {}
func (f *fakeYT) SetMuteProperty(context.Context, bool)  {}
func (f *fakeYT) PauseToggle(context.Context) (bool, error) {
	return false, nil
}
func (f *fakeYT) Stop(context.Context) {}
func (f *fakeYT) Play(context.Context, string, string) (map[string]any, error) {
	return nil, nil
}

func TestSourceVolumesAndAutoSwitchSettings(t *testing.T) {
	dir := t.TempDir()
	eng := NewEngine(config.Config{ConfigDir: dir, MockMode: true}, &fakeAudioRunner{}, config.SetupLogger("ERROR", &bytes.Buffer{}))

	payload := map[string]SourceVolumeRecord{
		"mpv": {Volume: 85, Muted: false},
	}
	if err := eng.SaveSourceVolumes(payload); err != nil {
		t.Fatal(err)
	}
	loaded := eng.LoadSourceVolumes()
	if loaded["mpv"].Volume != 85 {
		t.Fatalf("expected mpv volume 85, got %+v", loaded)
	}

	if !eng.IsAutoSwitchEnabled() {
		t.Fatal("expected auto_switch default true")
	}
	if _, err := eng.SetAutoSwitchMode(nil); err != nil {
		t.Fatal(err)
	}
	if eng.IsAutoSwitchEnabled() {
		t.Fatal("expected auto_switch toggled to false")
	}
}

func TestMatchSourceKeyAndCorkedStreamFiltering(t *testing.T) {
	if got := matchSourceKey("Shairport Sync", "", "", "", "", false); got != "airplay" {
		t.Fatalf("expected airplay, got %q", got)
	}
	if got := matchSourceKey("", "gmediarender", "", "", "", false); got != "dlna" {
		t.Fatalf("expected dlna, got %q", got)
	}
	if got := matchSourceKey("", "", "bluez_input.00_11", "", "bluez5", true); got != "bluetooth" {
		t.Fatalf("expected bluetooth, got %q", got)
	}
	if got := matchSourceKey("mpv", "mpv-youtube", "", "", "", false); got != "mpv" {
		t.Fatalf("expected mpv, got %q", got)
	}
	if got := matchSourceKey("", "Line-In Loopback output", "", "", "", false); got != "linein" {
		t.Fatalf("expected linein, got %q", got)
	}

	items := buildActiveStreams([]SinkInput{
		{ID: 1, SourceKey: "airplay", Corked: true},
		{ID: 2, SourceKey: "bluetooth", Corked: false, Audible: true},
		{ID: 3, SourceKey: "linein", Corked: false, Audible: false},
	})
	if len(items) != 1 || items[0].ID != 2 {
		t.Fatalf("expected only audible bluetooth stream #2, got %+v", items)
	}
}

func TestPeakFromWAVBytes(t *testing.T) {
	buf := make([]byte, 44+8)
	binary.LittleEndian.PutUint16(buf[44:46], 10)
	// -320 as int16
	v := int16(-320)
	binary.LittleEndian.PutUint16(buf[46:48], uint16(v))
	if peak := peakFromWAVBytes(buf); peak != 320 {
		t.Fatalf("expected peak 320, got %d", peak)
	}
}

func TestCrossfadeCompleteAndEarlyRollback(t *testing.T) {
	dir := t.TempDir()
	eng := NewEngine(config.Config{ConfigDir: dir, MockMode: true}, &fakeAudioRunner{}, config.SetupLogger("ERROR", &bytes.Buffer{}))
	eng.crossfadeDuration = 20 * time.Millisecond
	eng.crossfadeSteps = 4
	eng.rollbackStepDelay = 0

	var mu sync.Mutex
	var volCalls [][2]any
	var stopped []string

	eng.liveGetVolFn = func(context.Context, string) int { return 80 }
	eng.liveSetVolFn = func(_ context.Context, src string, vol int, _ []SinkInput) {
		mu.Lock()
		volCalls = append(volCalls, [2]any{src, vol})
		mu.Unlock()
	}
	eng.stillActiveFn = func(context.Context, string, bool) bool { return true }
	eng.stopSourceFn = func(_ context.Context, src string) {
		mu.Lock()
		stopped = append(stopped, src)
		mu.Unlock()
	}
	eng.activeSourcesFn = func(context.Context, []SinkInput) []string { return []string{"youtube"} }

	eng.RunCrossfadeSwitch(context.Background(), "airplay", "youtube", true, 90)
	if len(stopped) != 1 || stopped[0] != "airplay" {
		t.Fatalf("expected airplay stopped, got %#v", stopped)
	}
	saved := eng.LoadSourceVolumes()
	if saved["airplay"].Volume != 80 {
		t.Fatalf("expected restored airplay volume 80, got %+v", saved["airplay"])
	}

	// Early rollback when new source stops immediately
	volCalls = nil
	stopped = nil
	eng.liveGetVolFn = func(context.Context, string) int { return 75 }
	eng.stillActiveFn = func(context.Context, string, bool) bool { return false }

	eng.RunCrossfadeSwitch(context.Background(), "airplay", "youtube", true, 90)
	if len(stopped) != 0 {
		t.Fatalf("expected no stop on early rollback, got %#v", stopped)
	}
	foundRestore := false
	for _, vc := range volCalls {
		if vc[0] == "airplay" && vc[1] == 75 {
			foundRestore = true
			break
		}
	}
	if !foundRestore {
		t.Fatalf("expected airplay volume 75 restored on rollback, got %#v", volCalls)
	}
}

func TestStopBluetoothFallbackMutesSinkInput(t *testing.T) {
	runner := &fakeAudioRunner{
		handler: func(cmd string) platform.CmdResult {
			if cmd == "busctl tree --list org.bluez" {
				return platform.CmdResult{Code: 1}
			}
			if cmd == "pactl list sink-inputs" {
				return platform.CmdResult{
					Code:   0,
					Stdout: "Sink Input #42\n\tMute: no\n\tCorked: no\n\tVolume: front-left: 65536 / 100%\n\t\tapplication.name = \"bluez\"\n",
				}
			}
			return platform.CmdResult{Code: 0}
		},
	}
	eng := NewEngine(config.Config{ConfigDir: t.TempDir(), MockMode: false}, runner, config.SetupLogger("ERROR", &bytes.Buffer{}))
	eng.stopSourceForSwitch(context.Background(), "bluetooth")

	runner.mu.Lock()
	calls := append([]string(nil), runner.calls...)
	runner.mu.Unlock()

	foundMute := false
	for _, c := range calls {
		if c == "pactl set-sink-input-mute 42 1" {
			foundMute = true
			break
		}
	}
	if !foundMute {
		t.Fatalf("expected pactl set-sink-input-mute 42 1, got %#v", calls)
	}
}

func TestTransportYouTubeLoadingAndDSPChain(t *testing.T) {
	eng := NewEngine(config.Config{ConfigDir: t.TempDir(), MockMode: true}, &fakeAudioRunner{}, config.SetupLogger("ERROR", &bytes.Buffer{}))
	eng.SetPlayers(&fakeYT{loading: true, title: "테스트 유튜브 음원"}, nil, nil)

	tr := eng.GetTransportStatus(context.Background(), nil)
	if tr.State != "loading" || tr.ActiveSource != "youtube" || !strings.Contains(tr.Title, "테스트 유튜브 음원") {
		t.Fatalf("unexpected youtube loading transport: %+v", tr)
	}

	// DSP chain verification (finalizeDSPHead sets normalizer 100% and head to mono_downmix)
	runner := &fakeAudioRunner{}
	engLinux := NewEngine(config.Config{ConfigDir: t.TempDir(), MockMode: false}, runner, config.SetupLogger("ERROR", &bytes.Buffer{}))
	vol := 70
	muted := false
	engLinux.finalizeDSPHead(context.Background(), true, true, "alsa_output.dac", &vol, &muted)

	runner.mu.Lock()
	calls := append([]string(nil), runner.calls...)
	runner.mu.Unlock()
	raw, _ := json.Marshal(calls)
	s := string(raw)
	if !strings.Contains(s, "pactl set-sink-volume normalizer_sink 100%") ||
		!strings.Contains(s, "pactl set-default-sink mono_downmix") ||
		!strings.Contains(s, "pactl set-sink-volume mono_downmix 70%") {
		t.Fatalf("unexpected DSP chain calls: %s", s)
	}
}
