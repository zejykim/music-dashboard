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
	playing bool
	vol     int
	liveVol int
}

func (f *fakeYT) IsPlaying() bool           { return f.playing }
func (f *fakeYT) IsPaused() bool            { return false }
func (f *fakeYT) IsLoading() (bool, string) { return f.loading, f.title }
func (f *fakeYT) CurrentTitle() string      { return "" }
func (f *fakeYT) LastPlayedAt() int64       { return 0 }
func (f *fakeYT) LatestRecentURL() string   { return "" }
func (f *fakeYT) LatestRecentTitle() string { return "" }
func (f *fakeYT) Volume() int {
	if f.vol == 0 {
		return 100
	}
	return f.vol
}
func (f *fakeYT) SetVolumeProperty(_ context.Context, v int) {
	f.vol = v
	f.liveVol = v
}
func (f *fakeYT) SetLiveVolume(_ context.Context, v int) { f.liveVol = v }
func (f *fakeYT) SetMuteProperty(context.Context, bool)  {}
func (f *fakeYT) PauseToggle(context.Context) (bool, error) {
	return false, nil
}
func (f *fakeYT) Stop(context.Context) { f.playing = false }
func (f *fakeYT) Play(context.Context, string, string) (map[string]any, error) {
	return nil, nil
}

type fakeRadio struct {
	playing bool
	vol     int
	liveVol int
}

func (f *fakeRadio) IsPlaying() bool                            { return f.playing }
func (f *fakeRadio) IsPaused() bool                             { return false }
func (f *fakeRadio) IsLoading() (bool, string)                  { return false, "" }
func (f *fakeRadio) CurrentChannelID() string                   { return "" }
func (f *fakeRadio) ChannelName(string) string                  { return "" }
func (f *fakeRadio) LastPlayedAt() int64                        { return 0 }
func (f *fakeRadio) LastChannelID() string                      { return "" }
func (f *fakeRadio) Volume() int                                { return f.vol }
func (f *fakeRadio) SetVolumeProperty(_ context.Context, v int) { f.vol = v; f.liveVol = v }
func (f *fakeRadio) SetLiveVolume(_ context.Context, v int)     { f.liveVol = v }
func (f *fakeRadio) SetMuteProperty(context.Context, bool)      {}
func (f *fakeRadio) PauseToggle(context.Context) (bool, error)  { return false, nil }
func (f *fakeRadio) Stop(context.Context)                       { f.playing = false }
func (f *fakeRadio) Play(context.Context, string) (map[string]any, error) {
	return nil, nil
}

type fakeLocal struct {
	playing bool
	vol     int
	liveVol int
}

func (f *fakeLocal) IsPlaying() bool                            { return f.playing }
func (f *fakeLocal) IsPaused() bool                             { return false }
func (f *fakeLocal) CurrentTrackName() string                   { return "" }
func (f *fakeLocal) LastPlayedAt() int64                        { return 0 }
func (f *fakeLocal) HasResumableQueue() (bool, string, int)     { return false, "", 0 }
func (f *fakeLocal) Volume() int                                { return f.vol }
func (f *fakeLocal) SetVolumeProperty(_ context.Context, v int) { f.vol = v; f.liveVol = v }
func (f *fakeLocal) SetLiveVolume(_ context.Context, v int)     { f.liveVol = v }
func (f *fakeLocal) Stop(context.Context)                       { f.playing = false }
func (f *fakeLocal) PauseToggle(context.Context) (bool, error)  { return false, nil }
func (f *fakeLocal) JumpQueue(context.Context, int) (map[string]any, error) {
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

func TestCrossfadeBetweenMPVPlayersPreservesVolume(t *testing.T) {
	dir := t.TempDir()
	runner := &fakeAudioRunner{}
	eng := NewEngine(config.Config{ConfigDir: dir, MockMode: false}, runner, config.SetupLogger("ERROR", &bytes.Buffer{}))
	eng.crossfadeDuration = 10 * time.Millisecond
	eng.crossfadeSteps = 4

	if err := eng.SaveSourceVolumes(map[string]SourceVolumeRecord{
		"mpv": {Volume: 85, Muted: false},
	}); err != nil {
		t.Fatal(err)
	}

	yt := &fakeYT{playing: true, vol: 90, liveVol: 90}
	rad := &fakeRadio{playing: true, vol: 80, liveVol: 0}
	loc := &fakeLocal{playing: false, vol: 75, liveVol: 75}
	eng.SetPlayers(yt, rad, loc)

	// Stub active source checks and pactl sink-inputs to isolate player volume + mpv record preservation
	eng.activeSourcesFn = func(_ context.Context, _ []SinkInput) []string {
		var out []string
		if yt.playing {
			out = append(out, "youtube")
		}
		if rad.playing {
			out = append(out, "radio")
		}
		if loc.playing {
			out = append(out, "local")
		}
		return out
	}
	eng.stillActiveFn = func(_ context.Context, src string, _ bool) bool {
		switch src {
		case "youtube":
			return yt.playing
		case "radio":
			return rad.playing
		case "local":
			return loc.playing
		default:
			return false
		}
	}

	// 1. youtube -> radio (MockMode=false path exercised via fakeAudioRunner returning 0 inputs fast)
	// Temporarily disable ensureMPVPlaybackVolume's 3s wait by using MockMode=false with StopPlayer updating fake state,
	// and verify yt.vol stays 90 while rad.liveVol reaches 80 and mpv saved record stays 85.
	eng.cfg.MockMode = true
	eng.liveSetVolFn = nil
	// Exercise non-mock setLiveSourceVolume by running direct live calls via non-mock mode with 2 rounds matched:
	eng.cfg.MockMode = false
	runner.mu.Lock()
	eng.runner = &fakeAudioRunnerWithMPVSink{}
	runner.mu.Unlock()

	eng.RunCrossfadeSwitch(context.Background(), "youtube", "radio", true, rad.Volume())
	if yt.Volume() != 90 {
		t.Fatalf("outgoing youtube Volume() was clobbered: got %d, want 90", yt.Volume())
	}
	if rad.liveVol != 80 {
		t.Fatalf("incoming radio liveVol expected 80, got %d", rad.liveVol)
	}
	if got := eng.LoadSourceVolumes()["mpv"].Volume; got != 85 {
		t.Fatalf("saved mpv volume expected 85, got %d", got)
	}

	// 2. radio -> youtube
	yt.playing = true
	yt.liveVol = 0
	eng.RunCrossfadeSwitch(context.Background(), "radio", "youtube", true, yt.Volume())
	if rad.Volume() != 80 {
		t.Fatalf("outgoing radio Volume() was clobbered: got %d, want 80", rad.Volume())
	}
	if yt.liveVol != 90 {
		t.Fatalf("incoming youtube liveVol expected 90, got %d", yt.liveVol)
	}

	// 3. youtube -> local
	loc.playing = true
	loc.liveVol = 0
	eng.RunCrossfadeSwitch(context.Background(), "youtube", "local", true, loc.Volume())
	if yt.Volume() != 90 {
		t.Fatalf("outgoing youtube Volume() was clobbered: got %d, want 90", yt.Volume())
	}
	if loc.liveVol != 75 {
		t.Fatalf("incoming local liveVol expected 75, got %d", loc.liveVol)
	}
}

type fakeAudioRunnerWithMPVSink struct{}

func (f *fakeAudioRunnerWithMPVSink) Run(_ context.Context, args []string, _ platform.CmdOptions) platform.CmdResult {
	joined := strings.Join(args, " ")
	if strings.Contains(joined, "pactl list sink-inputs") {
		return platform.CmdResult{
			Code:   0,
			Stdout: "Sink Input #99\n\tMute: no\n\tVolume: front-left: 55705 /  85% / -4.23 dB,   front-right: 55705 /  85% / -4.23 dB\n\tProperties:\n\t\tapplication.name = \"mpv\"\n",
		}
	}
	return platform.CmdResult{Code: 0}
}

func (f *fakeAudioRunnerWithMPVSink) RunShell(context.Context, string, platform.CmdOptions) platform.CmdResult {
	return platform.CmdResult{}
}

func (f *fakeAudioRunnerWithMPVSink) Stream(context.Context, string, platform.CmdOptions, func(string) error) (int, error) {
	return 0, nil
}
