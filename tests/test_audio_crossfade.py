import json
import pytest

from app.routers import audio


def test_save_source_volumes_atomic_and_load(tmp_path, monkeypatch):
    vol_file = tmp_path / "source_volumes.json"
    monkeypatch.setattr(audio, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(audio, "SOURCE_VOL_FILE", str(vol_file))

    payload = {"mpv": {"volume": 85, "muted": False}}
    audio.save_source_volumes(payload)

    assert vol_file.exists()
    loaded = audio.load_source_volumes()
    assert loaded["mpv"]["volume"] == 85
    assert json.loads(vol_file.read_text(encoding="utf-8")) == payload


def test_match_source_key():
    assert audio._match_source_key("Shairport Sync", "", "", "", "", False) == "airplay"
    assert audio._match_source_key("", "gmediarender", "", "", "", False) == "dlna"
    assert audio._match_source_key("", "", "bluez_input.00_11", "", "bluez5", True) == "bluetooth"
    assert audio._match_source_key("mpv", "mpv-youtube", "", "", "", False) == "mpv"
    assert audio._match_source_key("", "Line-In Loopback output", "", "", "", False) == "linein"
    assert audio._match_source_key("", "", "playback.line_in_loopback", "", "", False) == "linein"


@pytest.mark.asyncio
async def test_run_crossfade_switch_completes_and_restores_old_volume(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(audio, "SOURCE_VOL_FILE", str(tmp_path / "source_volumes.json"))
    monkeypatch.setattr(audio, "CROSSFADE_DURATION_SECONDS", 0.02)
    monkeypatch.setattr(audio, "CROSSFADE_STEPS", 4)
    monkeypatch.setattr(audio, "IS_WINDOWS", True)

    vol_calls = []
    stopped = []

    async def fake_get_vol(src):
        return 80

    async def fake_set_vol(src, vol, active_inputs=None):
        vol_calls.append((src, vol))

    async def fake_still_active(src, fresh_audible=False):
        return True

    async def fake_stop(src):
        stopped.append(src)

    async def fake_active_sources(active_inputs=None):
        return ["youtube"]

    monkeypatch.setattr(audio, "_get_live_source_volume", fake_get_vol)
    monkeypatch.setattr(audio, "_set_live_source_volume", fake_set_vol)
    monkeypatch.setattr(audio, "_is_source_still_active", fake_still_active)
    monkeypatch.setattr(audio, "_stop_source_for_switch", fake_stop)
    monkeypatch.setattr(audio, "get_active_sources_for_switch", fake_active_sources)

    await audio.run_crossfade_switch("airplay", "youtube", fade_in_new=True, new_target_vol=90)

    assert stopped == ["airplay"]
    assert ("airplay", 0) in vol_calls
    assert ("youtube", 90) in vol_calls
    saved = audio.load_source_volumes()
    assert saved["airplay"]["volume"] == 80


@pytest.mark.asyncio
async def test_run_crossfade_switch_early_rollback_preserves_old_source(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(audio, "SOURCE_VOL_FILE", str(tmp_path / "source_volumes.json"))
    monkeypatch.setattr(audio, "CROSSFADE_DURATION_SECONDS", 0.02)
    monkeypatch.setattr(audio, "CROSSFADE_STEPS", 4)
    monkeypatch.setattr(audio, "IS_WINDOWS", True)

    vol_calls = []
    stopped = []

    async def fake_get_vol(src):
        return 75

    async def fake_set_vol(src, vol, active_inputs=None):
        vol_calls.append((src, vol))

    async def fake_still_active(src, fresh_audible=False):
        return False

    async def fake_stop(src):
        stopped.append(src)

    monkeypatch.setattr(audio, "_get_live_source_volume", fake_get_vol)
    monkeypatch.setattr(audio, "_set_live_source_volume", fake_set_vol)
    monkeypatch.setattr(audio, "_is_source_still_active", fake_still_active)
    monkeypatch.setattr(audio, "_stop_source_for_switch", fake_stop)

    await audio.run_crossfade_switch("airplay", "youtube", fade_in_new=True, new_target_vol=90)

    assert stopped == []
    assert vol_calls[-1] == ("youtube", 90)
    assert ("airplay", 75) in vol_calls


@pytest.mark.asyncio
async def test_stop_source_for_switch_bluetooth_avoids_subshell(monkeypatch):
    cmds = []

    async def fake_avrcp():
        return None

    async def fake_inputs():
        return [{"id": 42, "source_key": "bluetooth", "control_type": "sink-input"}]

    async def fake_run(cmd, **kwargs):
        cmds.append(cmd)
        return (0, "", "")

    monkeypatch.setattr(audio, "_find_bluez_media_player", fake_avrcp)
    monkeypatch.setattr(audio, "get_active_sink_inputs", fake_inputs)
    monkeypatch.setattr(audio, "run_cmd", fake_run)
    monkeypatch.setattr(audio, "IS_WINDOWS", False)

    await audio._stop_source_for_switch("bluetooth")
    assert cmds == ["pactl set-sink-input-mute 42 1"]
