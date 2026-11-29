import os
import glob
import re
import json
import shutil
import time
import struct
import asyncio
import uuid
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import List, Optional, Dict, Any, Tuple
from app.utils.cmd import run_cmd, IS_WINDOWS
from app.utils.log import get_logger

logger = get_logger("audio")

router = APIRouter(prefix="/api/audio", tags=["Audio"])

CONFIG_DIR = os.path.expanduser("~/.config/music-dashboard")
SOURCE_VOL_FILE = os.path.join(CONFIG_DIR, "source_volumes.json")
AUDIO_SETTINGS_FILE = os.path.join(CONFIG_DIR, "audio_settings.json")
STREAM_PROPS_FILE = os.path.expanduser("~/.local/state/wireplumber/stream-properties")

MONO_SERVICE_NAME = "mono-audio.service"
MONO_SINK_NAME = "mono_downmix"
MONO_PLAYBACK_NODE = "playback.mono_downmix"
NORMALIZER_SERVICE_NAME = "normalizer-audio.service"
NORMALIZER_SINK_NAME = "normalizer_sink"
NORMALIZER_PLAYBACK_NODE = "playback.normalizer_sink"
LINEIN_SERVICE_NAME = "pipewire_patchbay.service"
_dsp_lock = asyncio.Lock()
_mock_mono_enabled: bool = False
_mock_normalizer_enabled: bool = False

_linein_auto_lock = asyncio.Lock()
_linein_auto_paused: bool = False
_linein_manual_override: bool = False
_digital_inactive_since: Optional[float] = None
LINEIN_RESUME_GRACE_SECONDS = 5.0

CROSSFADE_DURATION_SECONDS = 2.0
CROSSFADE_STEPS = 20
NOTIFICATION_MEDIA_ROLES = {"notification", "event", "alert", "phone"}
_fading_sources: set[str] = set()
_active_crossfade_task: Optional[asyncio.Task] = None
_active_crossfade_lock = asyncio.Lock()
_current_crossfade_target: Optional[str] = None
_known_active_sources: List[str] = []
_bt_last_audible_ts: float = -1000.0
BT_TRANSPORT_GRACE_SECONDS = 6.0

DEFAULT_SOURCES: Dict[str, Dict[str, Any]] = {
    "airplay": {
        "name": "AirPlay 2 (Shairport-Sync)",
        "description": "Apple AirPlay 오디오 스트리밍 음량",
        "icon": "music",
        "wireplumber_key": r"Output/Audio:application.name:Shairport\sSync",
        "app_match": ["shairport sync", "shairport"],
        "media_match": ["airplay"],
        "volume": 100,
        "muted": False
    },
    "dlna": {
        "name": "DLNA / UPnP (GMediaRender)",
        "description": "UPnP / DLNA 오디오 스트리밍 음량",
        "icon": "radio",
        "wireplumber_key": r"Output/Audio:media.name:gmediarender",
        "app_match": ["gmediarender"],
        "media_match": ["gmediarender"],
        "volume": 100,
        "muted": False
    },
    "bluetooth": {
        "name": "블루투스 오디오 (A2DP)",
        "description": "스마트폰 블루투스 A2DP 음량",
        "icon": "bluetooth",
        "wireplumber_key": r"Output/Audio:application.name:ALSA\splug-in\s\obluealsa-aplay\c",
        "app_match": ["bluealsa", "bluealsa-aplay", "bluez"],
        "media_match": ["bluealsa", "bluez_input", "bluez5"],
        "node_match": ["bluez_input", "bluealsa"],
        "api_match": ["bluez5"],
        "volume": 100,
        "muted": False
    },
    "mpv": {
        "name": "내장 미디어 (유튜브 / 라디오 / 로컬)",
        "description": "유튜브 음악, 인터넷 라디오 및 로컬 음원 음량",
        "icon": "play-circle",
        "wireplumber_key": r"Output/Audio:application.name:mpv",
        "app_match": ["mpv", "mpv media player"],
        "media_match": ["mpv-youtube", "mpv-local", "인터넷 라디오"],
        "volume": 100,
        "muted": False
    },
    "linein": {
        "name": "외부 입력 (Line-In)",
        "description": "아날로그 Line-In 루프백 입력 음량",
        "icon": "plug",
        "wireplumber_key": r"Output/Audio:media.name:Line-In\sLoopback\soutput",
        "app_match": [],
        "media_match": ["line-in loopback"],
        "node_match": ["playback.line_in_loopback", "line_in_loopback"],
        "volume": 100,
        "muted": False,
        "optional_service": LINEIN_SERVICE_NAME
    }
}

class VolumeSetRequest(BaseModel):
    volume: int  # 0 ~ 100 (%)

class MuteSetRequest(BaseModel):
    muted: Optional[bool] = None  # None이면 toggle

class SetDefaultSinkRequest(BaseModel):
    id: int

class AudioSink(BaseModel):
    id: int
    name: str
    is_default: bool
    description: Optional[str] = None

class AudioSourceInfo(BaseModel):
    id: str  # "airplay", "dlna", "bluetooth" 등
    name: str
    description: str
    icon: str
    volume: int
    muted: bool
    active: bool
    auto_paused: bool = False
    sink_input_id: Optional[int] = None

class SourceVolumeSetRequest(BaseModel):
    volume: int  # 0 ~ 150 (%)

class SourceMuteSetRequest(BaseModel):
    muted: Optional[bool] = None

class TransportStatus(BaseModel):
    active_source: str = "none"  # "youtube", "radio", "bluetooth", "airplay", "dlna", "linein", "none"
    source_label: str = "대기 중"
    title: str = "재생 중인 미디어 없음"
    state: str = "stopped"  # "playing", "paused", "stopped"
    can_play: bool = True
    can_pause: bool = False
    can_stop: bool = False

class TransportActionRequest(BaseModel):
    action: str  # "play", "pause", "stop"

class MonoModeRequest(BaseModel):
    enabled: Optional[bool] = None  # None이면 toggle

class NormalizerModeRequest(BaseModel):
    enabled: Optional[bool] = None  # None이면 toggle


class AutoSwitchModeRequest(BaseModel):
    enabled: Optional[bool] = None  # None이면 toggle


class ActiveStreamInfo(BaseModel):
    id: int
    name: str
    sample_rate: Optional[int] = None
    bit_depth: Optional[int] = None
    format_label: Optional[str] = None
    channels: Optional[int] = None
    corked: bool = False

class AudioStatusResponse(BaseModel):
    volume: int
    muted: bool
    mono_enabled: bool = False
    mono_available: bool = False
    normalizer_enabled: bool = False
    normalizer_available: bool = False
    auto_switch_enabled: bool = True
    current_sample_rate: Optional[int] = None
    current_bit_depth: Optional[int] = None
    current_format: Optional[str] = None
    sinks: List[AudioSink]
    default_sink_id: Optional[int] = None
    default_sink_name: Optional[str] = None
    streams: List[str] = []
    active_streams: List[ActiveStreamInfo] = []
    bitperfect_rates: List[int] = []
    sources: List[AudioSourceInfo] = []
    transport: TransportStatus = TransportStatus()


_audio_settings_cache: Optional[Tuple[Optional[float], Dict[str, Any]]] = None
_last_source_vol_autosave: float = 0.0


def _load_audio_settings() -> Dict[str, Any]:
    global _audio_settings_cache
    if os.path.exists(AUDIO_SETTINGS_FILE):
        try:
            mtime = os.stat(AUDIO_SETTINGS_FILE).st_mtime
            if _audio_settings_cache is not None and _audio_settings_cache[0] == mtime:
                return dict(_audio_settings_cache[1])
            with open(AUDIO_SETTINGS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    _audio_settings_cache = (mtime, data)
                    return dict(data)
        except Exception as e:
            logger.warning("Failed to load audio_settings.json: %s", e)
    return {"auto_switch": True}


def is_auto_switch_enabled() -> bool:
    return bool(_load_audio_settings().get("auto_switch", True))


def set_auto_switch_enabled(enabled: bool) -> bool:
    global _audio_settings_cache
    os.makedirs(CONFIG_DIR, exist_ok=True)
    cfg = _load_audio_settings()
    cfg["auto_switch"] = bool(enabled)
    tmp_path = f"{AUDIO_SETTINGS_FILE}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, AUDIO_SETTINGS_FILE)
        _audio_settings_cache = None
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise
    return bool(enabled)


def _is_source_fading(source_key: str) -> bool:
    if source_key in _fading_sources:
        return True
    if source_key == "mpv" and ("youtube" in _fading_sources or "radio" in _fading_sources):
        return True
    return False

def load_source_volumes() -> Dict[str, Dict[str, Any]]:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    if os.path.exists(SOURCE_VOL_FILE):
        try:
            with open(SOURCE_VOL_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass

    defaults = {k: {"volume": v["volume"], "muted": v["muted"]} for k, v in DEFAULT_SOURCES.items()}
    save_source_volumes(defaults)
    return defaults

def save_source_volumes(data: Dict[str, Any]):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp_path = f"{SOURCE_VOL_FILE}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, SOURCE_VOL_FILE)
    except Exception as e:
        logger.warning("Failed to save source_volumes.json atomically: %s", e)
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass

def _update_stream_props_file(
    match_str: str,
    volume_percent: int,
    muted: bool,
    append_if_missing: bool = True,
) -> bool:
    """STREAM_PROPS_FILE 내 match_str을 포함하는 항목을 갱신하고(필요 시 추가) 일치 여부를 반환"""
    if not os.path.exists(STREAM_PROPS_FILE):
        return False
    try:
        vol_float = round(volume_percent / 100.0, 6)
        mute_bool = "true" if muted else "false"
        with open(STREAM_PROPS_FILE, "r", encoding="utf-8") as f:
            lines = f.readlines()

        matched = False
        new_lines = []
        for line in lines:
            if match_str in line:
                line = re.sub(r'"volume":\s*[\d\.]+', f'"volume":{vol_float:.6f}', line)
                line = re.sub(r'"mute":\s*(?:true|false)', f'"mute":{mute_bool}', line)
                line = re.sub(r'"channelVolumes":\s*\[[^\]]+\]', f'"channelVolumes":[{vol_float:.6f}, {vol_float:.6f}]', line)
                matched = True
            new_lines.append(line)

        if not matched and append_if_missing:
            new_lines.append(
                f'{match_str}={{"channelMap":["FL", "FR"], "channelVolumes":[{vol_float:.6f}, {vol_float:.6f}], "mute":{mute_bool}, "volume":{vol_float:.6f}}}\n'
            )

        if matched or append_if_missing:
            with open(STREAM_PROPS_FILE, "w", encoding="utf-8") as f:
                f.writelines(new_lines)
        return matched
    except Exception:
        return False


def update_wireplumber_stream_properties(key: str, volume_percent: int, muted: bool):
    """WirePlumber 영구 볼륨 상태 파일 동기화"""
    _update_stream_props_file(key, volume_percent, muted, append_if_missing=True)


def _sync_wireplumber_source_properties(
    source_id: str,
    volume_percent: int,
    muted: bool,
    active_inputs: Optional[List[Dict[str, Any]]] = None,
):
    """소스별 WirePlumber 영구 볼륨/음소거 상태 동기화 (BlueALSA / PipeWire BlueZ 겸용)"""
    if source_id not in DEFAULT_SOURCES:
        return

    wp_key = DEFAULT_SOURCES[source_id]["wireplumber_key"]
    if source_id != "bluetooth":
        update_wireplumber_stream_properties(wp_key, volume_percent, muted)
        return

    # PipeWire 네이티브 블루투스(bluez_input) 기존 엔트리 동기화
    _update_stream_props_file("bluez_input", volume_percent, muted, append_if_missing=False)

    # BlueALSA가 활성/설치되어 있거나 기존 키가 존재할 때만 BlueALSA 키를 기록/갱신
    has_bluealsa_stream = any(
        inp.get("source_key") == "bluetooth"
        and (
            "bluealsa" in (inp.get("app_name") or "").lower()
            or "bluealsa" in (inp.get("media_name") or "").lower()
            or "bluealsa" in (inp.get("node_name") or "").lower()
        )
        for inp in (active_inputs or [])
    )
    has_bluealsa_bin = bool(shutil.which("bluealsa-aplay") or os.path.exists("/usr/bin/bluealsa-aplay"))
    if has_bluealsa_stream or has_bluealsa_bin:
        update_wireplumber_stream_properties(wp_key, volume_percent, muted)
    else:
        _update_stream_props_file(wp_key, volume_percent, muted, append_if_missing=False)

_bt_audible_cache: Dict[str, Any] = {"ts": 0.0, "audible": False}
_linein_audible_cache: Dict[str, Any] = {"ts": 0.0, "audible": False}


async def _sample_node_audible(
    object_id: Optional[str],
    cache: Dict[str, Any],
    peak_threshold: int,
) -> bool:
    """Sample PipeWire node PCM briefly to distinguish real audio from silence."""
    if IS_WINDOWS:
        return True

    now = time.time()
    if now - cache["ts"] < 2.5:
        return bool(cache["audible"])

    audible = False
    if object_id:
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                "pw-record",
                f"--target={object_id}",
                "-",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            data = bytearray()
            deadline = asyncio.get_event_loop().time() + 0.55
            while len(data) < 2048:
                remaining = deadline - asyncio.get_event_loop().time()
                if remaining <= 0:
                    break
                chunk = await asyncio.wait_for(proc.stdout.read(2048 - len(data)), timeout=remaining)
                if not chunk:
                    break
                data.extend(chunk)
            pcm = bytes(data[44:])  # Skip 44-byte WAV header
            sample_count = len(pcm) // 2
            if sample_count > 0:
                samples = struct.unpack(f"<{sample_count}h", pcm[: sample_count * 2])
                peak = max((abs(s) for s in samples), default=0)
                audible = peak >= peak_threshold
        except Exception:
            audible = False
        finally:
            if proc is not None and proc.returncode is None:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=0.5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass

    cache["ts"] = time.time()
    cache["audible"] = audible
    return audible


async def _is_bluetooth_stream_audible(object_id: Optional[str]) -> bool:
    """Sample PipeWire node PCM briefly to distinguish real Bluetooth audio from standby silence."""
    if IS_WINDOWS:
        return True

    now = time.time()
    if now - _bt_audible_cache["ts"] < 2.5:
        return bool(_bt_audible_cache["audible"])

    bt_info = await _find_bluez_media_player()
    if bt_info and bt_info.get("controllable") and bt_info.get("status") == "playing":
        _bt_audible_cache["ts"] = time.time()
        _bt_audible_cache["audible"] = True
        return True

    return await _sample_node_audible(object_id, _bt_audible_cache, peak_threshold=25)


async def _is_linein_stream_audible(object_id: Optional[str]) -> bool:
    """Sample Line-In loopback PCM briefly to detect actual analog audio input."""
    if IS_WINDOWS:
        return False
    return await _sample_node_audible(object_id, _linein_audible_cache, peak_threshold=120)


def _parse_audio_format(fmt_raw: str) -> tuple[Optional[int], Optional[str]]:
    """ALSA/PipeWire 포맷 문자열을 (bit_depth, format_label)로 정규화"""
    raw = (fmt_raw or "").strip()
    if not raw:
        return (None, None)
    low = raw.lower()
    if low.startswith("float64"):
        return (64, "64-bit float")
    if low.startswith("float"):
        return (32, "32-bit float")
    if low.startswith("dsd"):
        return (1, "DSD")
    if low.startswith(("s32", "u32")):
        return (32, "32-bit")
    if low.startswith(("s24", "u24")):
        return (24, "24-bit")
    if low.startswith(("s16", "u16")):
        return (16, "16-bit")
    if low.startswith(("s8", "u8")):
        return (8, "8-bit")
    m = re.search(r"(\d+)", low)
    if m:
        bits = int(m.group(1))
        return (bits, f"{bits}-bit")
    return (None, raw)


async def _get_dac_playback_format() -> tuple[Optional[int], Optional[int], Optional[str]]:
    """현재 물리 DAC의 실제 출력 클럭(Hz)과 포맷(bit) 조회: (sample_rate, bit_depth, format_label)"""
    if IS_WINDOWS:
        return (44100, 32, "32-bit")

    # 1순위: ALSA hw_params (실제 하드웨어 DAC 출력 클럭/포맷)
    try:
        for path in sorted(glob.glob("/proc/asound/card*/pcm*p/sub*/hw_params")):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read().strip()
            except Exception:
                continue
            if not content or content.lower() == "closed":
                continue
            m_rate = re.search(r"^\s*rate:\s*(\d+)", content, re.MULTILINE)
            m_fmt = re.search(r"^\s*format:\s*(\S+)", content, re.MULTILINE)
            if m_rate or m_fmt:
                rate = int(m_rate.group(1)) if m_rate else None
                bits, label = _parse_audio_format(m_fmt.group(1) if m_fmt else "")
                return (rate, bits, label)
    except Exception:
        pass

    # 2순위 폴백: pactl list short sinks의 RUNNING 물리 싱크
    code, out, _ = await run_cmd("pactl list short sinks")
    if code == 0 and out:
        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 5:
                continue
            sink_name = parts[1].strip()
            state = parts[-1].strip().upper()
            if _is_virtual_sink_name(sink_name) or state != "RUNNING":
                continue
            m_spec = re.search(r"(\S+)\s+(\d+)ch\s+(\d+)Hz", line)
            if m_spec:
                bits, label = _parse_audio_format(m_spec.group(1))
                rate = int(m_spec.group(3))
                return (rate, bits, label)

    return (None, None, None)


def _match_source_key(
    app_name: str,
    media_name: str,
    node_name: str,
    device_api: str = "",
    factory_name: str = "",
    is_bluez5: bool = False,
) -> Optional[str]:
    """pactl 속성으로부터 입력 소스 키(airplay, dlna, bluetooth, mpv) 판별"""
    app_low = app_name.lower()
    media_low = media_name.lower()
    node_low = node_name.lower()
    api_low = device_api.lower()
    factory_low = factory_name.lower()

    for k, v in DEFAULT_SOURCES.items():
        if any(am in app_low for am in v.get("app_match", [])):
            return k
        if any(mm in media_low for mm in v.get("media_match", [])):
            return k
        if any(nm in node_low for nm in v.get("node_match", [])):
            return k
        if any(apm in api_low for apm in v.get("api_match", [])):
            return k

    if (is_bluez5 or "bluez5" in factory_low) and "bluez_output" not in node_low:
        return "bluetooth"
    return None


async def _find_bt_audio_source_fallback() -> Optional[Dict[str, Any]]:
    """PipeWire/PulseAudio에서 블루투스 오디오가 sink-input이 아닌 Source(bluez_input/source)로 잡히는 경우 조회"""
    code_short, short_out, _ = await run_cmd("pactl list short sources", timeout=2.0)
    if code_short != 0 or not short_out:
        return None

    target_names = set()
    for line in short_out.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        sname = parts[1].strip()
        low = sname.lower()
        if (low.startswith("bluez_input.") or low.startswith("bluez_source.")) and not low.endswith(".monitor"):
            target_names.add(sname)

    if not target_names:
        return None

    code_src, src_out, _ = await run_cmd("pactl list sources", timeout=2.0)
    if code_src != 0 or not src_out:
        return None

    for block in src_out.split("Source #")[1:]:
        lines = block.splitlines()
        if not lines:
            continue
        try:
            src_id = int(lines[0].strip())
        except ValueError:
            continue

        src_name = ""
        state = ""
        app_name = ""
        media_name = ""
        node_name = ""
        object_id = ""
        volume = 100
        muted = False
        sample_rate: Optional[int] = None
        bit_depth: Optional[int] = None
        format_label: Optional[str] = None
        channels: Optional[int] = None

        for l in lines:
            ls = l.strip()
            if ls.startswith("Name:"):
                src_name = ls.split(":", 1)[1].strip()
            elif ls.startswith("State:"):
                state = ls.split(":", 1)[1].strip().upper()
            elif ls.startswith("Mute:"):
                muted = "yes" in ls.lower()
            elif ls.startswith("Sample Specification:"):
                m_spec = re.search(r"Sample Specification:\s*(\S+)\s+(\d+)ch\s+(\d+)Hz", ls)
                if m_spec:
                    bit_depth, format_label = _parse_audio_format(m_spec.group(1))
                    channels = int(m_spec.group(2))
                    sample_rate = int(m_spec.group(3))
            elif ls.startswith("Volume:"):
                m_vol = re.search(r"(\d+)%", ls)
                if m_vol:
                    volume = int(m_vol.group(1))
            elif "application.name =" in ls:
                m = re.search(r'application\.name\s*=\s*"(.*?)"', ls)
                if m:
                    app_name = m.group(1)
            elif "media.name =" in ls:
                m = re.search(r'media\.name\s*=\s*"(.*?)"', ls)
                if m:
                    media_name = m.group(1)
            elif "node.name =" in ls:
                m = re.search(r'node\.name\s*=\s*"(.*?)"', ls)
                if m:
                    node_name = m.group(1)
            elif "object.id =" in ls:
                m = re.search(r'object\.id\s*=\s*"(.*?)"', ls)
                if m:
                    object_id = m.group(1)

        if src_name not in target_names and node_name not in target_names:
            continue

        corked = (state == "SUSPENDED")
        audible = (not muted) and (not corked) and await _is_bluetooth_stream_audible(object_id)
        return {
            "id": src_id,
            "object_id": object_id,
            "app_name": app_name,
            "media_name": media_name,
            "node_name": node_name or src_name,
            "volume": volume,
            "muted": muted,
            "corked": corked,
            "sample_rate": sample_rate,
            "bit_depth": bit_depth,
            "format_label": format_label,
            "channels": channels,
            "source_key": "bluetooth",
            "control_type": "source",
            "audible": audible,
        }

    return None


async def get_active_sink_inputs() -> List[Dict[str, Any]]:
    """pactl list sink-inputs를 파싱하여 현재 재생 중인 스트림 목록 반환"""
    if IS_WINDOWS:
        return [
            {
                "id": 101,
                "app_name": "Shairport Sync",
                "media_name": "AirPlay Stream",
                "volume": 75,
                "muted": False,
                "source_key": "airplay",
                "control_type": "sink-input",
                "audible": True,
                "sample_rate": 44100,
                "bit_depth": 16,
                "format_label": "16-bit",
                "channels": 2,
                "corked": False,
            }
        ]

    code, out, _ = await run_cmd("pactl list sink-inputs")
    inputs = []
    if code == 0 and out:
        blocks = out.split("Sink Input #")
        for b in blocks[1:]:
            lines = b.splitlines()
            if not lines:
                continue
            try:
                sid = int(lines[0].strip())
            except ValueError:
                continue

            app_name = ""
            media_name = ""
            media_role = ""
            node_name = ""
            object_id = ""
            device_api = ""
            factory_name = ""
            is_bluez5 = False
            volume = 100
            muted = False
            corked = False
            is_virtual = False
            sample_rate: Optional[int] = None
            bit_depth: Optional[int] = None
            format_label: Optional[str] = None
            channels: Optional[int] = None

            for l in lines:
                ls = l.strip()
                if ls.startswith("Mute:"):
                    muted = "yes" in ls.lower()
                elif ls.startswith("Corked:"):
                    corked = "yes" in ls.lower()
                elif ls.startswith("Sample Specification:"):
                    m_spec = re.search(r"Sample Specification:\s*(\S+)\s+(\d+)ch\s+(\d+)Hz", ls)
                    if m_spec:
                        bit_depth, format_label = _parse_audio_format(m_spec.group(1))
                        channels = int(m_spec.group(2))
                        sample_rate = int(m_spec.group(3))
                elif ls.startswith("Volume:"):
                    m_vol = re.search(r"(\d+)%", ls)
                    if m_vol:
                        volume = int(m_vol.group(1))
                elif "application.name =" in ls:
                    m = re.search(r'application\.name\s*=\s*"(.*?)"', ls)
                    if m:
                        app_name = m.group(1)
                elif "media.name =" in ls:
                    m = re.search(r'media\.name\s*=\s*"(.*?)"', ls)
                    if m:
                        media_name = m.group(1)
                elif "media.role =" in ls:
                    m = re.search(r'media\.role\s*=\s*"(.*?)"', ls)
                    if m:
                        media_role = m.group(1)
                elif "node.name =" in ls:
                    m = re.search(r'node\.name\s*=\s*"(.*?)"', ls)
                    if m:
                        node_name = m.group(1)
                elif "object.id =" in ls:
                    m = re.search(r'object\.id\s*=\s*"(.*?)"', ls)
                    if m:
                        object_id = m.group(1)
                elif "device.api =" in ls:
                    m = re.search(r'device\.api\s*=\s*"(.*?)"', ls)
                    if m:
                        device_api = m.group(1)
                elif "factory.name =" in ls:
                    m = re.search(r'factory\.name\s*=\s*"(.*?)"', ls)
                    if m:
                        factory_name = m.group(1)
                elif "node.virtual =" in ls and "true" in ls.lower():
                    is_virtual = True
                if "api.bluez5." in ls:
                    is_bluez5 = True

            # 모노 다운믹스 / 노멀라이저 가상 루프백 노드는 항상 제외
            if _is_dsp_virtual_node(node_name, media_name):
                continue

            matched_key = _match_source_key(
                app_name=app_name,
                media_name=media_name,
                node_name=node_name,
                device_api=device_api,
                factory_name=factory_name,
                is_bluez5=is_bluez5,
            )

            # 알려진 소스가 아닌 가상 루프백 노드는 제외 (bluez_input, linein 등 알려진 소스는 virtual 표시여도 유지)
            if is_virtual and matched_key is None:
                continue

            audible = True
            if matched_key == "bluetooth":
                audible = (not muted) and (not corked) and await _is_bluetooth_stream_audible(object_id)
            elif matched_key == "linein":
                audible = (not muted) and (not corked) and await _is_linein_stream_audible(object_id)

            inputs.append({
                "id": sid,
                "object_id": object_id,
                "app_name": app_name,
                "media_name": media_name,
                "media_role": media_role,
                "node_name": node_name,
                "volume": volume,
                "muted": muted,
                "corked": corked,
                "sample_rate": sample_rate,
                "bit_depth": bit_depth,
                "format_label": format_label,
                "channels": channels,
                "source_key": matched_key,
                "control_type": "sink-input",
                "audible": audible,
            })

    if not any(inp.get("source_key") == "bluetooth" for inp in inputs):
        bt_src_inp = await _find_bt_audio_source_fallback()
        if bt_src_inp:
            inputs.append(bt_src_inp)

    return inputs

async def get_source_volumes_info(
    active_inputs: Optional[List[Dict[str, Any]]] = None,
    linein_available: Optional[bool] = None,
) -> List[AudioSourceInfo]:
    saved = load_source_volumes()
    if active_inputs is None:
        active_inputs = await get_active_sink_inputs()
    if linein_available is None:
        linein_available, _ = await get_linein_state()

    active_map: Dict[str, Dict[str, Any]] = {}
    extra_streams: List[Dict[str, Any]] = []

    for inp in active_inputs:
        sk = inp.get("source_key")
        if sk and sk in DEFAULT_SOURCES and sk not in active_map:
            active_map[sk] = inp
        elif not sk:
            extra_streams.append(inp)

    results: List[AudioSourceInfo] = []
    for k, v in DEFAULT_SOURCES.items():
        if k == "linein" and not linein_available:
            continue

        user_cfg = saved.get(k, {"volume": v["volume"], "muted": v["muted"]})
        act_info = active_map.get(k)

        if act_info:
            vol = act_info["volume"]
            mute = act_info["muted"]
            if (not _is_source_fading(k)) and (user_cfg.get("volume") != vol or user_cfg.get("muted") != mute):
                user_cfg["volume"] = vol
                user_cfg["muted"] = mute
                saved[k] = user_cfg
                now_mono = time.monotonic()
                global _last_source_vol_autosave
                if now_mono - _last_source_vol_autosave >= 1.0:
                    save_source_volumes(saved)
                    _last_source_vol_autosave = now_mono

            default_audible = False if k == "linein" else True
            is_active = bool(act_info.get("audible", default_audible))
            # AirPlay/DLNA는 연결 해제 후에도 corked 상태의 유휴 스트림이 남으므로 활성으로 보지 않음
            if k in ("airplay", "dlna") and act_info.get("corked"):
                is_active = False
            results.append(AudioSourceInfo(
                id=k,
                name=v["name"],
                description=v["description"],
                icon=v["icon"],
                volume=vol,
                muted=mute,
                active=is_active,
                sink_input_id=act_info["id"]
            ))
        else:
            is_internal_active = False
            if k == "mpv":
                from app.routers import youtube, radio
                yt_running = (
                    youtube._current_track is not None
                    if IS_WINDOWS
                    else (youtube._youtube_process is not None and youtube._youtube_process.returncode is None)
                )
                is_internal_active = yt_running or radio.is_mpv_running()

            results.append(AudioSourceInfo(
                id=k,
                name=v["name"],
                description=v["description"],
                icon=v["icon"],
                volume=user_cfg.get("volume", 100),
                muted=user_cfg.get("muted", False),
                active=is_internal_active,
                auto_paused=(_linein_auto_paused if k == "linein" else False),
                sink_input_id=None
            ))

    for ex in extra_streams:
        ex_name = ex["app_name"] or ex["media_name"] or f"스트림 #{ex['id']}"
        results.append(AudioSourceInfo(
            id=f"stream_{ex['id']}",
            name=ex_name,
            description="외부 애플리케이션 오디오 스트림",
            icon="radio",
            volume=ex["volume"],
            muted=ex["muted"],
            active=True,
            sink_input_id=ex["id"]
        ))

    return results


def _is_virtual_sink_name(name: str) -> bool:
    return name in (MONO_SINK_NAME, NORMALIZER_SINK_NAME)


def _is_dsp_virtual_node(node_name: str, media_name: str = "") -> bool:
    return (
        MONO_PLAYBACK_NODE in node_name
        or "Mono Downmix Sink" in media_name
        or node_name == MONO_SINK_NAME
        or NORMALIZER_PLAYBACK_NODE in node_name
        or "Volume Normalizer" in media_name
        or node_name == NORMALIZER_SINK_NAME
    )


async def _get_user_service_state(service_name: str) -> tuple[bool, bool]:
    """systemd --user 서비스 설치(loaded) 및 활성화(active) 상태 반환: (available, enabled)"""
    code, out, _ = await run_cmd(
        f"systemctl --user show {service_name} --property=LoadState,ActiveState"
    )
    if code != 0 or not out:
        return (False, False)

    load_state = ""
    active_state = ""
    for line in out.splitlines():
        if line.startswith("LoadState="):
            load_state = line.split("=", 1)[1].strip()
        elif line.startswith("ActiveState="):
            active_state = line.split("=", 1)[1].strip()
    return (load_state == "loaded", active_state == "active")


async def get_mono_state() -> tuple[bool, bool]:
    """mono-audio.service 설치 여부 및 활성화 상태 반환: (available, enabled)"""
    if IS_WINDOWS:
        return (True, _mock_mono_enabled)
    return await _get_user_service_state(MONO_SERVICE_NAME)


async def get_normalizer_state() -> tuple[bool, bool]:
    """normalizer-audio.service 설치 여부 및 활성화 상태 반환: (available, enabled)"""
    if IS_WINDOWS:
        return (True, _mock_normalizer_enabled)
    return await _get_user_service_state(NORMALIZER_SERVICE_NAME)


async def get_linein_state() -> tuple[bool, bool]:
    """pipewire_patchbay.service 설치 여부 및 활성화 상태 반환: (available, enabled)"""
    if IS_WINDOWS:
        return (True, True)
    return await _get_user_service_state(LINEIN_SERVICE_NAME)


def notify_linein_manual_control(action: str):
    """시스템 서비스 탭 등에서 사용자가 pipewire_patchbay.service를 직접 제어했을 때 자동 제어 상태를 동기화"""
    global _linein_auto_paused, _linein_manual_override, _digital_inactive_since
    act = (action or "").strip().lower()
    if act in ("stop", "disable"):
        _linein_auto_paused = False
        _linein_manual_override = False
        _digital_inactive_since = None
    elif act in ("start", "restart"):
        _linein_auto_paused = False
        _linein_manual_override = True
        _digital_inactive_since = None


async def _has_active_digital_playback(active_inputs: Optional[List[Dict[str, Any]]] = None) -> bool:
    """Line-In 외 디지털 소스(유튜브, 라디오, 로컬 음악, AirPlay, DLNA, 유음 블루투스)의 활성 재생 여부 반환"""
    from app.routers import youtube, radio, local

    yt_active = (
        youtube._current_track is not None
        if IS_WINDOWS
        else (
            bool(getattr(youtube, "_is_loading_play", False))
            or (youtube._youtube_process is not None and youtube._youtube_process.returncode is None)
        )
    )
    if yt_active or radio.is_mpv_running() or local.is_mpv_running():
        return True

    if active_inputs is None:
        active_inputs = await get_active_sink_inputs()

    for inp in active_inputs:
        sk = inp.get("source_key")
        if sk in ("airplay", "dlna", "mpv") and not inp.get("corked", False):
            return True
        if sk == "bluetooth" and inp.get("audible", False):
            return True
    return False


async def _stop_linein_service_and_wait(wait_idle: bool = True) -> bool:
    """pipewire_patchbay.service를 중지하고(필요 시 노드 해제까지 대기) 성공 여부 반환"""
    code, _, _ = await run_cmd(f"systemctl --user stop {LINEIN_SERVICE_NAME}", timeout=5.0)
    if code != 0:
        return False
    _linein_audible_cache["ts"] = 0.0
    _linein_audible_cache["audible"] = False
    if wait_idle:
        for _ in range(15):
            raw_inputs = await _list_all_sink_inputs_raw()
            if not any(inp.get("node_name") == "playback.line_in_loopback" for inp in raw_inputs):
                break
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.25)
    return True


async def suspend_linein_for_digital(wait_idle: bool = True) -> bool:
    """디지털 소스 재생 시작 직전 Line-In 루프백이 켜져 있으면 자동 일시중지하여 Bitperfect 클럭 전환 허용"""
    global _linein_auto_paused, _digital_inactive_since
    if IS_WINDOWS:
        return False

    async with _linein_auto_lock:
        _digital_inactive_since = None
        if _linein_manual_override:
            return False

        available, active = await get_linein_state()
        if not available or not active:
            return False

        if await _stop_linein_service_and_wait(wait_idle=wait_idle):
            _linein_auto_paused = True
            return True
        return False


async def _reconcile_linein_auto_pause_once() -> bool:
    """외부 디지털 스트림(AirPlay/DLNA/BT) 감지 시 Line-In 자동 중지 및 유휴 5초 후 자동 복구"""
    global _linein_auto_paused, _linein_manual_override, _digital_inactive_since
    if IS_WINDOWS:
        return False

    async with _linein_auto_lock:
        available, active = await get_linein_state()
        if not available:
            _linein_auto_paused = False
            _linein_manual_override = False
            _digital_inactive_since = None
            return False

        digital_active = await _has_active_digital_playback()
        if digital_active:
            _digital_inactive_since = None
            if _active_crossfade_task is not None and not _active_crossfade_task.done():
                return True
            if active and not _linein_manual_override:
                if await _stop_linein_service_and_wait(wait_idle=False):
                    _linein_auto_paused = True
        else:
            _linein_manual_override = False
            if _linein_auto_paused:
                if active:
                    _linein_auto_paused = False
                    _digital_inactive_since = None
                elif _digital_inactive_since is None:
                    _digital_inactive_since = time.monotonic()
                elif time.monotonic() - _digital_inactive_since >= LINEIN_RESUME_GRACE_SECONDS:
                    code, _, _ = await run_cmd(f"systemctl --user start {LINEIN_SERVICE_NAME}", timeout=5.0)
                    if code == 0:
                        _linein_auto_paused = False
                    _digital_inactive_since = None
        return True


async def get_active_sources_for_switch(active_inputs: Optional[List[Dict[str, Any]]] = None) -> List[str]:
    """자동 전환(크로스페이드) 판별용 현재 활성 오디오 소스 목록 반환 (알림음 제외)"""
    from app.routers import youtube, radio, local

    active: List[str] = []
    yt_running = (
        youtube._current_track is not None
        if IS_WINDOWS
        else (youtube._youtube_process is not None and youtube._youtube_process.returncode is None)
    )
    if yt_running and not youtube._is_paused:
        active.append("youtube")

    if radio.is_mpv_running() and not radio._radio_paused:
        active.append("radio")

    if local.is_mpv_running() and not local._is_paused:
        active.append("local")

    if IS_WINDOWS:
        return active

    if active_inputs is None:
        active_inputs = await get_active_sink_inputs()

    for inp in active_inputs:
        role = (inp.get("media_role") or "").strip().lower()
        if role in NOTIFICATION_MEDIA_ROLES:
            continue
        sk = inp.get("source_key")
        if sk in ("airplay", "dlna"):
            if (not inp.get("corked")) and (not inp.get("muted")) and sk not in active:
                active.append(sk)
        elif sk in ("bluetooth", "linein"):
            if inp.get("audible") and sk not in active:
                active.append(sk)

    return active


async def get_active_source_for_switch(exclude: Optional[str] = None) -> Optional[str]:
    """자동 전환 시 현재 출력 중인 주 소스 1개 반환"""
    sources = await get_active_sources_for_switch()
    for s in sources:
        if s != exclude:
            return s
    return None


async def _get_live_source_volume(source_id: str, active_inputs: Optional[List[Dict[str, Any]]] = None) -> int:
    from app.routers import youtube, radio, local

    if source_id == "youtube":
        return max(0, min(100, int(youtube._youtube_volume)))
    if source_id == "radio":
        return max(0, min(100, int(radio._radio_volume)))
    if source_id == "local":
        return max(0, min(100, int(local._local_volume)))

    if not IS_WINDOWS:
        if active_inputs is None:
            active_inputs = await get_active_sink_inputs()
        for inp in active_inputs:
            if inp.get("source_key") == source_id:
                return max(0, min(100, int(inp.get("volume", 100))))

    saved = load_source_volumes()
    return max(0, min(100, int(saved.get(source_id, {}).get("volume", 100))))


async def _set_live_source_volume(
    source_id: str,
    vol: int,
    active_inputs: Optional[List[Dict[str, Any]]] = None,
) -> None:
    vol_clamped = max(0, min(100, int(vol)))
    if IS_WINDOWS:
        return

    if source_id == "youtube":
        from app.routers import youtube
        await youtube.send_mpv_command({"command": ["set_property", "volume", vol_clamped]})
        return
    if source_id == "radio":
        from app.routers import radio
        await radio.send_mpv_command({"command": ["set_property", "volume", vol_clamped]})
        return
    if source_id == "local":
        from app.routers import local
        await local.send_mpv_command({"command": ["set_property", "volume", vol_clamped]})
        return

    if active_inputs is None:
        active_inputs = await get_active_sink_inputs()

    for inp in active_inputs:
        if inp.get("source_key") == source_id:
            if inp.get("control_type") == "source":
                await run_cmd(f"pactl set-source-volume {inp['id']} {vol_clamped}%", timeout=2.0)
            else:
                await run_cmd(f"pactl set-sink-input-volume {inp['id']} {vol_clamped}%", timeout=2.0)


async def _is_source_still_active(source_id: str, fresh_audible: bool = False) -> bool:
    if fresh_audible and source_id in ("bluetooth", "linein"):
        if source_id == "bluetooth":
            _bt_audible_cache["ts"] = 0.0
        else:
            _linein_audible_cache["ts"] = 0.0
    if source_id in ("youtube", "radio", "local"):
        return source_id in await get_active_sources_for_switch(active_inputs=[])
    return source_id in await get_active_sources_for_switch()


async def _restore_source_volume_record(source_id: str, vol: int) -> None:
    """크로스페이드 종료 후 소스 설정 볼륨 및 WirePlumber 저장 볼륨 복구"""
    storage_key = "mpv" if source_id in ("youtube", "radio", "local") else source_id
    if storage_key not in DEFAULT_SOURCES:
        return
    saved = load_source_volumes()
    cfg = saved.get(storage_key, {"volume": DEFAULT_SOURCES[storage_key]["volume"], "muted": False})
    cfg["volume"] = max(0, min(100, int(vol)))
    saved[storage_key] = cfg
    save_source_volumes(saved)
    if not IS_WINDOWS:
        _sync_wireplumber_source_properties(storage_key, cfg["volume"], bool(cfg.get("muted", False)))


async def _stop_source_for_switch(source_id: str) -> None:
    from app.routers import youtube, radio, local

    if source_id == "youtube":
        await youtube.stop_current_youtube()
    elif source_id == "radio":
        await radio.stop_current_radio()
    elif source_id == "local":
        await local.stop_current_local()
    elif source_id == "airplay":
        if not IS_WINDOWS:
            await run_cmd("systemctl --user restart shairport-sync.service", timeout=6.0)
    elif source_id == "dlna":
        if not IS_WINDOWS:
            await run_cmd("systemctl --user restart gmediarender.service", timeout=6.0)
    elif source_id == "bluetooth":
        bt_info = await _find_bluez_media_player()
        if bt_info and bt_info.get("controllable"):
            await _send_bluez_player_cmd(bt_info, "Pause")
        elif not IS_WINDOWS:
            active_inputs = await get_active_sink_inputs()
            for inp in active_inputs:
                if inp.get("source_key") == "bluetooth":
                    if inp.get("control_type") == "source":
                        await run_cmd(f"pactl set-source-mute {inp['id']} 1", timeout=2.0)
                    else:
                        await run_cmd(f"pactl set-sink-input-mute {inp['id']} 1", timeout=2.0)
    elif source_id == "linein":
        await suspend_linein_for_digital(wait_idle=False)


async def _restore_restarted_source_volume(source_id: str, vol: int) -> None:
    """서비스 재시작으로 재생성된 AirPlay/DLNA 스트림 볼륨을 복원 (WirePlumber가 페이드 중 0%를 기억하는 문제 방지)"""
    if IS_WINDOWS:
        return
    found_rounds = 0
    for _ in range(20):
        inputs = await get_active_sink_inputs()
        targets = [i for i in inputs if i.get("source_key") == source_id]
        if targets:
            for inp in targets:
                if int(inp.get("volume", 100)) != vol:
                    await _set_live_source_volume(source_id, vol, active_inputs=[inp])
            found_rounds += 1
            if found_rounds >= 3:
                return
        await asyncio.sleep(0.25)


async def run_crossfade_switch(
    old_source: str,
    new_source: str,
    fade_in_new: bool = False,
    new_target_vol: Optional[int] = None,
) -> None:
    """2초 크로스페이드 자동 전환 실행 (중간에 새 입력 중단 시 기존 입력 볼륨 복구 롤백)"""
    global _known_active_sources
    fading_keys = {old_source, new_source}
    if old_source in ("youtube", "radio", "local") or new_source in ("youtube", "radio", "local"):
        fading_keys.add("mpv")

    _fading_sources.update(fading_keys)
    old_vol = 100
    cur_old_vol = 100
    completed = False

    try:
        logger.info("Crossfade start: %s -> %s (fade_in_new=%s)", old_source, new_source, fade_in_new)
        old_vol = await _get_live_source_volume(old_source)
        if old_vol <= 0:
            old_vol = 100
        cur_old_vol = old_vol

        # 새 외부 소스 스트림이 이전 페이드로 0%를 기억해 무음으로 시작하는 경우 저장 볼륨으로 복구
        if not fade_in_new and new_source in ("airplay", "dlna", "bluetooth", "linein"):
            new_live = await _get_live_source_volume(new_source)
            saved_new = int(load_source_volumes().get(new_source, {}).get("volume", 100))
            if new_live <= 0 and saved_new > 0:
                await _set_live_source_volume(new_source, saved_new)

        step_dt = CROSSFADE_DURATION_SECONDS / CROSSFADE_STEPS
        fade_start = time.monotonic()
        last_ext_check = 0.0
        for step in range(1, CROSSFADE_STEPS + 1):
            fresh = (step == CROSSFADE_STEPS)
            now_mono = time.monotonic()
            should_check = fresh or (new_source in ("youtube", "radio", "local")) or (now_mono - last_ext_check >= 0.25)
            if should_check:
                last_ext_check = now_mono
                if not await _is_source_still_active(new_source, fresh_audible=fresh):
                    logger.info("Crossfade aborted early (new_source=%s stopped), restoring %s", new_source, old_source)
                    # 짧은 알림음/즉시 중단 -> 기존 입력 볼륨 부드럽게 복구 (기존 출력 유지)
                    for rb in range(1, 6):
                        rb_vol = int(round(cur_old_vol + (old_vol - cur_old_vol) * (rb / 5)))
                        await _set_live_source_volume(old_source, rb_vol)
                        await asyncio.sleep(0.08)
                    await _set_live_source_volume(old_source, old_vol)
                    if fade_in_new and new_target_vol is not None:
                        await _set_live_source_volume(new_source, new_target_vol)
                    return

            ratio = step / CROSSFADE_STEPS
            cur_old_vol = int(round(old_vol * (1.0 - ratio)))
            vol_tasks = [_set_live_source_volume(old_source, cur_old_vol)]

            if fade_in_new and new_target_vol is not None:
                cur_new_vol = int(round(new_target_vol * ratio))
                vol_tasks.append(_set_live_source_volume(new_source, cur_new_vol))

            await asyncio.gather(*vol_tasks)

            target_t = fade_start + step * step_dt
            remaining = target_t - time.monotonic()
            if remaining > 0:
                await asyncio.sleep(remaining)

        if not await _is_source_still_active(new_source, fresh_audible=True):
            await _set_live_source_volume(old_source, old_vol)
            if fade_in_new and new_target_vol is not None:
                await _set_live_source_volume(new_source, new_target_vol)
            return

        if fade_in_new and new_target_vol is not None:
            await _set_live_source_volume(new_source, new_target_vol)

        await _stop_source_for_switch(old_source)

        # 기존 소스 볼륨 저장값 복원 (youtube/radio/local 간 mpv 키 공유 시 새 소스 볼륨 유지)
        if not (old_source in ("youtube", "radio", "local") and new_source in ("youtube", "radio", "local")):
            await _restore_source_volume_record(old_source, old_vol)
            if old_source in ("airplay", "dlna"):
                await _restore_restarted_source_volume(old_source, old_vol)
            elif old_source in ("bluetooth", "linein"):
                await _set_live_source_volume(old_source, old_vol)

        _known_active_sources = await get_active_sources_for_switch()
        completed = True
    except asyncio.CancelledError:
        if not completed:
            try:
                await _set_live_source_volume(old_source, old_vol)
            except Exception:
                pass
        raise
    finally:
        for k in fading_keys:
            _fading_sources.discard(k)


async def start_crossfade_switch(
    old_source: str,
    new_source: str,
    fade_in_new: bool = False,
    new_target_vol: Optional[int] = None,
) -> None:
    """진행 중인 크로스페이드가 있으면 안전 종료 후 새 2초 크로스페이드 태스크 시작"""
    global _active_crossfade_task, _current_crossfade_target
    async with _active_crossfade_lock:
        if _active_crossfade_task is not None and not _active_crossfade_task.done():
            _active_crossfade_task.cancel()
            try:
                await _active_crossfade_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        _current_crossfade_target = new_source
        if new_source not in _known_active_sources:
            _known_active_sources.append(new_source)

        async def _runner():
            global _current_crossfade_target
            try:
                await run_crossfade_switch(
                    old_source=old_source,
                    new_source=new_source,
                    fade_in_new=fade_in_new,
                    new_target_vol=new_target_vol,
                )
            finally:
                _current_crossfade_target = None

        _active_crossfade_task = asyncio.create_task(_runner())


async def auto_switch_watcher_loop():
    """외부 입력(AirPlay/DLNA/블루투스/Line-In) 감지 시 2초 크로스페이드 자동 전환 감시 루프"""
    global _known_active_sources

    while True:
        try:
            if not is_auto_switch_enabled():
                _known_active_sources = await get_active_sources_for_switch()
                await asyncio.sleep(2.0)
                continue

            if IS_WINDOWS:
                _known_active_sources = await get_active_sources_for_switch()
                await asyncio.sleep(1.5)
                continue

            _known_active_sources = await get_active_sources_for_switch()

            proc = await asyncio.create_subprocess_exec(
                "pactl",
                "subscribe",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                while is_auto_switch_enabled():
                    try:
                        raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=1.0)
                        if not raw_line:
                            break
                        line = raw_line.decode("utf-8", errors="ignore").lower()
                        if ("sink-input" not in line) and (" on source " not in line):
                            continue
                    except asyncio.TimeoutError:
                        pass

                    current = await get_active_sources_for_switch()
                    if _active_crossfade_task is not None and not _active_crossfade_task.done():
                        _known_active_sources = current
                        continue

                    newly_entered = [
                        s for s in current
                        if s not in _known_active_sources and s != _current_crossfade_target
                    ]
                    if newly_entered and _known_active_sources:
                        new_src = newly_entered[0]
                        old_candidates = [s for s in _known_active_sources if s != new_src and s in current]
                        if not old_candidates:
                            old_candidates = [s for s in _known_active_sources if s != new_src]
                        if old_candidates:
                            await start_crossfade_switch(
                                old_source=old_candidates[0],
                                new_source=new_src,
                                fade_in_new=False,
                            )
                    _known_active_sources = current
            finally:
                if proc.returncode is None:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=1.5)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(2.0)


async def linein_auto_pause_loop():
    """백그라운드에서 디지털 재생 유무에 따라 Line-In 루프백을 자동 일시중지/복구"""
    while True:
        interval = 15.0
        try:
            available = await _reconcile_linein_auto_pause_once()
            interval = 1.5 if available else 15.0
        except asyncio.CancelledError:
            raise
        except Exception:
            interval = 3.0
        await asyncio.sleep(interval)


async def _get_default_sink_vol_mute() -> tuple[Optional[int], Optional[bool]]:
    """@DEFAULT_AUDIO_SINK@의 현재 볼륨(%) 및 음소거 상태 조회"""
    code, stdout, _ = await run_cmd("wpctl get-volume @DEFAULT_AUDIO_SINK@")
    if code != 0 or not stdout:
        return (None, None)
    vol: Optional[int] = None
    m = re.search(r"Volume:\s+([\d\.]+)", stdout)
    if m:
        try:
            vol = int(round(float(m.group(1)) * 100))
        except ValueError:
            vol = None
    muted = "[MUTED]" in stdout
    return (vol, muted)


async def _list_pactl_sinks() -> List[Dict[str, Any]]:
    """pactl list short sinks 목록 반환"""
    code, out, _ = await run_cmd("pactl list short sinks")
    if code != 0 or not out:
        return []
    items: List[Dict[str, Any]] = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].isdigit():
            items.append({"id": int(parts[0]), "name": parts[1].strip()})
    return items


async def _get_pactl_default_sink_name() -> str:
    """pactl get-default-sink 이름 반환"""
    code, out, _ = await run_cmd("pactl get-default-sink")
    return out.strip() if code == 0 and out else ""


async def _list_all_sink_inputs_raw() -> List[Dict[str, Any]]:
    """pactl list sink-inputs의 모든 활성 스트림(가상 루프백 포함) 반환"""
    code, out, _ = await run_cmd("pactl list sink-inputs")
    if code != 0 or not out:
        return []
    items: List[Dict[str, Any]] = []
    for block in out.split("Sink Input #")[1:]:
        lines = block.splitlines()
        if not lines:
            continue
        try:
            sid = int(lines[0].strip())
        except ValueError:
            continue
        sink_id: Optional[int] = None
        object_id = ""
        node_name = ""
        media_name = ""
        for raw_line in lines:
            ls = raw_line.strip()
            if ls.startswith("Sink:"):
                val = ls.split(":", 1)[1].strip()
                if val.isdigit():
                    sink_id = int(val)
            elif "object.id =" in ls:
                m = re.search(r'object\.id\s*=\s*"(.*?)"', ls)
                if m:
                    object_id = m.group(1)
            elif "node.name =" in ls:
                m = re.search(r'node\.name\s*=\s*"(.*?)"', ls)
                if m:
                    node_name = m.group(1)
            elif "media.name =" in ls:
                m = re.search(r'media\.name\s*=\s*"(.*?)"', ls)
                if m:
                    media_name = m.group(1)
        items.append({
            "id": sid,
            "object_id": object_id,
            "sink_id": sink_id,
            "node_name": node_name,
            "media_name": media_name,
        })
    return items


async def _get_wpctl_node_name(obj_id: int) -> Optional[str]:
    """wpctl 객체 ID로부터 node.name 조회"""
    code, out, _ = await run_cmd(f"wpctl inspect {obj_id}")
    if code != 0 or not out:
        return None
    m = re.search(r'node\.name\s*=\s*"([^"]+)"', out)
    return m.group(1).strip() if m else None


async def _set_sink_vol_mute_by_name(sink_name: str, volume: Optional[int], muted: Optional[bool]):
    """pactl을 통해 특정 sink의 볼륨(%) 및 음소거 상태 설정"""
    if not sink_name:
        return
    if volume is not None:
        clamped = max(0, min(150, int(volume)))
        await run_cmd(["pactl", "set-sink-volume", sink_name, f"{clamped}%"])
    if muted is not None:
        await run_cmd(["pactl", "set-sink-mute", sink_name, "1" if muted else "0"])


def _build_active_streams(active_inputs: List[Dict[str, Any]]) -> List[ActiveStreamInfo]:
    """활성 sink-input 목록을 UI 표시용 스트림·원본 포맷 목록으로 변환"""
    source_labels = {
        "airplay": "AirPlay 2 (Shairport-Sync)",
        "dlna": "DLNA / UPnP (GMediaRender)",
        "bluetooth": "블루투스 오디오 (A2DP)",
        "linein": "외부 입력 (Line-In)",
    }
    items: List[ActiveStreamInfo] = []
    for inp in active_inputs:
        skey = inp.get("source_key")
        if skey in ("bluetooth", "linein") and not inp.get("audible", False):
            continue
        if skey in ("airplay", "dlna") and inp.get("corked"):
            continue
        if skey in source_labels:
            name = source_labels[skey]
        elif skey == "mpv":
            name = inp.get("media_name") or "내장 미디어 (mpv)"
        else:
            name = inp.get("app_name") or inp.get("media_name") or f"스트림 #{inp['id']}"

        items.append(ActiveStreamInfo(
            id=inp["id"],
            name=name,
            sample_rate=inp.get("sample_rate"),
            bit_depth=inp.get("bit_depth"),
            format_label=inp.get("format_label"),
            channels=inp.get("channels"),
            corked=bool(inp.get("corked", False)),
        ))
    return items


async def _find_active_physical_sink_name(mono_enabled: bool, normalizer_enabled: bool) -> str:
    """현재 DSP 체인 말단 또는 기본 싱크가 가리키는 실제 물리 싱크 이름 조회"""
    raw_inputs, pactl_sinks = await asyncio.gather(
        _list_all_sink_inputs_raw(),
        _list_pactl_sinks(),
    )
    tail_node = NORMALIZER_PLAYBACK_NODE if normalizer_enabled else (MONO_PLAYBACK_NODE if mono_enabled else "")
    if tail_node:
        tail_inp = next((inp for inp in raw_inputs if inp.get("node_name") == tail_node), None)
        if tail_inp and tail_inp.get("sink_id") is not None:
            matched_ps = next((ps for ps in pactl_sinks if ps["id"] == tail_inp["sink_id"]), None)
            if matched_ps and not _is_virtual_sink_name(matched_ps["name"]):
                return matched_ps["name"]

    cur_def = await _get_pactl_default_sink_name()
    if cur_def and not _is_virtual_sink_name(cur_def):
        return cur_def

    return next((ps["name"] for ps in pactl_sinks if not _is_virtual_sink_name(ps["name"])), "")


async def _wait_for_sink(sink_name: str, present: bool = True, attempts: int = 25, interval: float = 0.2) -> bool:
    """가상 싱크 생성 또는 소멸 대기"""
    for _ in range(attempts):
        pactl_sinks = await _list_pactl_sinks()
        exists = any(s["name"] == sink_name for s in pactl_sinks)
        if exists == present:
            return True
        await asyncio.sleep(interval)
    return False


async def _move_app_streams_to_sink(target_sink: str):
    """가상 DSP 노드를 제외한 일반 입력 스트림을 목표 싱크로 이동"""
    if not target_sink:
        return
    raw_inputs = await _list_all_sink_inputs_raw()
    for inp in raw_inputs:
        nname = inp.get("node_name", "")
        mname = inp.get("media_name", "")
        if _is_dsp_virtual_node(nname, mname):
            continue
        await run_cmd(["pactl", "move-sink-input", str(inp["id"]), target_sink])


async def _finalize_dsp_head(
    mono_enabled: bool,
    normalizer_enabled: bool,
    phys_sink: str,
    vol: Optional[int],
    mute: Optional[bool],
):
    """DSP 체인(mono_downmix -> normalizer_sink -> 물리 DAC)의 중간 볼륨 100% 유지 및 헤드 싱크·스트림 정리"""
    if mono_enabled and normalizer_enabled:
        await _set_sink_vol_mute_by_name(phys_sink, 100, False)
        await _set_sink_vol_mute_by_name(NORMALIZER_SINK_NAME, 100, False)
        head_sink = MONO_SINK_NAME
    elif normalizer_enabled:
        await _set_sink_vol_mute_by_name(phys_sink, 100, False)
        head_sink = NORMALIZER_SINK_NAME
    elif mono_enabled:
        await _set_sink_vol_mute_by_name(phys_sink, 100, False)
        head_sink = MONO_SINK_NAME
    else:
        head_sink = phys_sink

    if head_sink:
        await run_cmd(["pactl", "set-default-sink", head_sink])
        await _set_sink_vol_mute_by_name(head_sink, vol, mute)
        await _move_app_streams_to_sink(head_sink)


@router.get("/status", response_model=AudioStatusResponse)
async def get_audio_status():
    (mono_available, mono_enabled), (normalizer_available, normalizer_enabled), (linein_available, _) = await asyncio.gather(
        get_mono_state(),
        get_normalizer_state(),
        get_linein_state(),
    )

    if IS_WINDOWS:
        # 윈도우 환경 테스트용 Mock 데이터
        mock_sources = [
            AudioSourceInfo(id="airplay", name="AirPlay 2 (Shairport-Sync)", description="Apple AirPlay 오디오 스트리밍 음량", icon="music", volume=80, muted=False, active=False),
            AudioSourceInfo(id="dlna", name="DLNA / UPnP (GMediaRender)", description="UPnP / DLNA 오디오 스트리밍 음량", icon="radio", volume=100, muted=False, active=False),
            AudioSourceInfo(id="bluetooth", name="블루투스 오디오 (A2DP)", description="스마트폰 블루투스 A2DP 음량", icon="bluetooth", volume=100, muted=False, active=False),
            AudioSourceInfo(id="mpv", name="내장 미디어 (유튜브 / 라디오)", description="유튜브 음악 및 인터넷 라디오 음량", icon="play-circle", volume=100, muted=False, active=False),
        ]
        if linein_available:
            mock_sources.append(
                AudioSourceInfo(id="linein", name="외부 입력 (Line-In)", description="아날로그 Line-In 루프백 입력 음량", icon="plug", volume=100, muted=False, active=False)
            )
        dac_rate, dac_bits, dac_fmt = await _get_dac_playback_format()
        mock_active_streams = _build_active_streams(await get_active_sink_inputs())
        transport = await get_transport_status(mock_sources)
        return AudioStatusResponse(
            volume=65,
            muted=False,
            mono_enabled=mono_enabled,
            mono_available=mono_available,
            normalizer_enabled=normalizer_enabled,
            normalizer_available=normalizer_available,
            auto_switch_enabled=is_auto_switch_enabled(),
            current_sample_rate=dac_rate,
            current_bit_depth=dac_bits,
            current_format=dac_fmt,
            sinks=[
                AudioSink(id=45, name="alsa_output.pci-0000_00_14.2.analog-stereo", is_default=True, description="Built-in Audio Analog Stereo"),
                AudioSink(id=78, name="mono_downmix", is_default=False, description="Mono Downmix Sink"),
            ],
            default_sink_id=45,
            default_sink_name="alsa_output.pci-0000_00_14.2.analog-stereo",
            streams=["shairport-sync (AirPlay)", "gmediarender (DLNA)"],
            active_streams=mock_active_streams,
            bitperfect_rates=[44100, 48000, 88200, 96000, 192000],
            sources=mock_sources,
            transport=transport
        )

    # 1. wpctl get-volume @DEFAULT_AUDIO_SINK@
    code, stdout, stderr = await run_cmd("wpctl get-volume @DEFAULT_AUDIO_SINK@")
    volume = 0
    muted = False
    if code == 0 and stdout:
        # e.g., "Volume: 0.65" or "Volume: 0.65 [MUTED]"
        vol_match = re.search(r"Volume:\s+([\d\.]+)", stdout)
        if vol_match:
            try:
                volume = int(round(float(vol_match.group(1)) * 100))
            except ValueError:
                volume = 0
        if "[MUTED]" in stdout:
            muted = True

    # 2. wpctl status 파싱
    code, status_out, _ = await run_cmd("wpctl status")
    sinks: List[AudioSink] = []
    default_sink_id = None
    default_sink_name = None
    streams = []

    if code == 0 and status_out:
        current_major = None
        current_section = None

        for line in status_out.splitlines():
            stripped = line.strip()
            if not stripped:
                continue

            clean_line = re.sub(r"^[│\s├└─]+", "", stripped).strip()

            # 메이저 섹션 (Audio, Video, Settings 등) 감지
            if stripped in ("Audio", "Video", "Settings") or (not any(c in line for c in ["├", "└", "│"]) and clean_line in ("Audio", "Video", "Settings")):
                current_major = clean_line.lower()
                current_section = None
                continue

            # 오디오 섹션 내 내용만 파싱
            if current_major != "audio":
                continue

            # 서브섹션 헤더 감지
            if "Sinks:" in clean_line:
                current_section = "sinks"
                continue
            elif "Sources:" in clean_line:
                current_section = "sources"
                continue
            elif "Streams:" in clean_line:
                current_section = "streams"
                continue
            elif "Devices:" in clean_line:
                current_section = "devices"
                continue
            elif any(x in clean_line for x in ["Filters:", "Sink endpoints:", "Source endpoints:"]):
                current_section = "other"
                continue

            if current_section == "sinks":
                # 라인 포맷 예시:
                # │  *   45. Built-in Audio Analog Stereo        [vol: 0.65]
                # │      78. Mono Downmix Sink                   [vol: 1.00]
                m = re.match(r"(\*)?\s*(\d+)\.\s+([^\[\n\r]+)", clean_line)
                if m:
                    is_def = bool(m.group(1) == "*")
                    sink_id = int(m.group(2))
                    desc = m.group(3).strip()
                    if desc in ("Mono Downmix Sink", "Volume Normalizer Sink", MONO_SINK_NAME, NORMALIZER_SINK_NAME):
                        continue
                    sinks.append(AudioSink(
                        id=sink_id,
                        name=desc,
                        is_default=is_def,
                        description=desc
                    ))
                    if is_def:
                        default_sink_id = sink_id
                        default_sink_name = desc

            elif current_section == "streams":
                if clean_line:
                    streams.append(clean_line)

    # 모노 또는 노멀라이저 활성화 시 기본 싱크(*)가 가상 싱크에 있으므로 실제 출력 대상 물리 싱크를 표시
    if (mono_enabled or normalizer_enabled) and sinks and not any(s.is_default for s in sinks):
        target_sink_name = await _find_active_physical_sink_name(mono_enabled, normalizer_enabled)
        if target_sink_name:
            node_names = await asyncio.gather(*(_get_wpctl_node_name(s.id) for s in sinks))
            for s, nname in zip(sinks, node_names):
                if nname == target_sink_name:
                    s.is_default = True
                    default_sink_id = s.id
                    default_sink_name = s.description or s.name
                    break

        if not any(s.is_default for s in sinks) and len(sinks) == 1:
            sinks[0].is_default = True
            default_sink_id = sinks[0].id
            default_sink_name = sinks[0].description or sinks[0].name

    # 3. Bitperfect 설정 파일 확인 (~/.config/pipewire/pipewire.conf.d/10-rate.conf)
    rates = [44100, 48000, 88200, 96000, 192000]
    rate_conf_path = os.path.expanduser("~/.config/pipewire/pipewire.conf.d/10-rate.conf")
    if os.path.exists(rate_conf_path):
        try:
            with open(rate_conf_path, "r", encoding="utf-8") as f:
                content = f.read()
                rate_m = re.search(r"allowed-rates\s*=\s*\[(.*?)\]", content)
                if rate_m:
                    parsed_rates = [int(x) for x in rate_m.group(1).split() if x.isdigit()]
                    if parsed_rates:
                        rates = parsed_rates
        except Exception:
            pass

    active_inputs, (dac_rate, dac_bits, dac_fmt) = await asyncio.gather(
        get_active_sink_inputs(),
        _get_dac_playback_format(),
    )
    sources = await get_source_volumes_info(active_inputs, linein_available=linein_available)
    active_streams = _build_active_streams(active_inputs)
    if active_streams:
        streams = [
            f"{s.name} ({' · '.join(p for p in [s.format_label, f'{s.sample_rate / 1000:g} kHz' if s.sample_rate else ''] if p)})"
            if (s.format_label or s.sample_rate) else s.name
            for s in active_streams
        ]
    transport = await get_transport_status(sources)

    return AudioStatusResponse(
        volume=volume,
        muted=muted,
        mono_enabled=mono_enabled,
        mono_available=mono_available,
        normalizer_enabled=normalizer_enabled,
        normalizer_available=normalizer_available,
        auto_switch_enabled=is_auto_switch_enabled(),
        current_sample_rate=dac_rate,
        current_bit_depth=dac_bits,
        current_format=dac_fmt,
        sinks=sinks,
        default_sink_id=default_sink_id,
        default_sink_name=default_sink_name,
        streams=streams,
        active_streams=active_streams,
        bitperfect_rates=rates,
        sources=sources,
        transport=transport
    )

@router.post("/volume")
async def set_volume(req: VolumeSetRequest):
    vol_clamped = max(0, min(150, req.volume))
    vol_val = f"{vol_clamped}%"
    
    if IS_WINDOWS:
        return {"status": "ok", "volume": vol_clamped}

    code, stdout, stderr = await run_cmd(f"wpctl set-volume @DEFAULT_AUDIO_SINK@ {vol_val}")
    if code != 0:
        raise HTTPException(status_code=500, detail=f"볼륨 설정 실패: {stderr}")
    return {"status": "ok", "volume": vol_clamped}

@router.post("/mute")
async def toggle_mute(req: MuteSetRequest):
    if IS_WINDOWS:
        return {"status": "ok", "muted": req.muted}

    arg = "toggle"
    if req.muted is True:
        arg = "1"
    elif req.muted is False:
        arg = "0"

    code, stdout, stderr = await run_cmd(f"wpctl set-mute @DEFAULT_AUDIO_SINK@ {arg}")
    if code != 0:
        raise HTTPException(status_code=500, detail=f"음소거 설정 실패: {stderr}")
    return {"status": "ok"}


@router.post("/mono")
async def set_mono_mode(req: MonoModeRequest):
    """모노 다운믹스(mono-audio.service) ON/OFF 전환 및 볼륨·스트림 동기화"""
    global _mock_mono_enabled
    if IS_WINDOWS:
        _mock_mono_enabled = (not _mock_mono_enabled) if req.enabled is None else bool(req.enabled)
        return {
            "status": "ok",
            "mono_enabled": _mock_mono_enabled,
            "message": f"{'모노' if _mock_mono_enabled else '스테레오'} 모드로 전환되었습니다. (Windows mock)",
        }

    async with _dsp_lock:
        (available, cur_enabled), (_, norm_enabled) = await asyncio.gather(
            get_mono_state(),
            get_normalizer_state(),
        )
        if not available:
            raise HTTPException(status_code=404, detail="mono-audio.service가 설치되어 있지 않습니다.")

        target = (not cur_enabled) if req.enabled is None else bool(req.enabled)
        if target == cur_enabled:
            return {
                "status": "ok",
                "mono_enabled": target,
                "message": "이미 요청한 오디오 출력 모드입니다.",
            }

        prev_vol, prev_mute = await _get_default_sink_vol_mute()
        phys_sink = await _find_active_physical_sink_name(cur_enabled, norm_enabled)

        if target:
            downstream = NORMALIZER_SINK_NAME if norm_enabled else phys_sink
            if downstream:
                await run_cmd(["pactl", "set-default-sink", downstream])

            code, _, stderr = await run_cmd(
                f"systemctl --user enable --now {MONO_SERVICE_NAME}",
                timeout=10.0,
            )
            if code != 0:
                raise HTTPException(status_code=500, detail=f"모노 모드 활성화 실패: {stderr}")

            if not await _wait_for_sink(MONO_SINK_NAME, present=True):
                raise HTTPException(status_code=500, detail="mono_downmix 가상 싱크가 생성되지 않았습니다.")

            await _finalize_dsp_head(True, norm_enabled, phys_sink, prev_vol, prev_mute)
        else:
            code, _, stderr = await run_cmd(
                f"systemctl --user disable --now {MONO_SERVICE_NAME}",
                timeout=10.0,
            )
            if code != 0:
                raise HTTPException(status_code=500, detail=f"스테레오 모드 전환 실패: {stderr}")

            await _wait_for_sink(MONO_SINK_NAME, present=False, attempts=15)
            await _finalize_dsp_head(False, norm_enabled, phys_sink, prev_vol, prev_mute)

        return {
            "status": "ok",
            "mono_enabled": target,
            "message": "모노 모드가 활성화되었습니다." if target else "스테레오 모드로 전환되었습니다.",
        }


@router.post("/normalizer")
async def set_normalizer_mode(req: NormalizerModeRequest):
    """실시간 볼륨 노멀라이저(normalizer-audio.service) ON/OFF 전환 및 DSP 체인·볼륨 동기화"""
    global _mock_normalizer_enabled
    if IS_WINDOWS:
        _mock_normalizer_enabled = (not _mock_normalizer_enabled) if req.enabled is None else bool(req.enabled)
        return {
            "status": "ok",
            "normalizer_enabled": _mock_normalizer_enabled,
            "message": f"볼륨 노멀라이저가 {'활성화' if _mock_normalizer_enabled else '비활성화'}되었습니다. (Windows mock)",
        }

    async with _dsp_lock:
        (available, cur_enabled), (_, mono_enabled) = await asyncio.gather(
            get_normalizer_state(),
            get_mono_state(),
        )
        if not available:
            raise HTTPException(status_code=404, detail="normalizer-audio.service가 설치되어 있지 않습니다.")

        target = (not cur_enabled) if req.enabled is None else bool(req.enabled)
        if target == cur_enabled:
            return {
                "status": "ok",
                "normalizer_enabled": target,
                "message": "이미 요청한 볼륨 노멀라이저 상태입니다.",
            }

        prev_vol, prev_mute = await _get_default_sink_vol_mute()
        phys_sink = await _find_active_physical_sink_name(mono_enabled, cur_enabled)

        if target:
            if phys_sink:
                await run_cmd(["pactl", "set-default-sink", phys_sink])

            code, _, stderr = await run_cmd(
                f"systemctl --user enable --now {NORMALIZER_SERVICE_NAME}",
                timeout=10.0,
            )
            if code != 0:
                raise HTTPException(status_code=500, detail=f"볼륨 노멀라이저 활성화 실패: {stderr}")

            if not await _wait_for_sink(NORMALIZER_SINK_NAME, present=True):
                raise HTTPException(status_code=500, detail="normalizer_sink 가상 싱크가 생성되지 않았습니다.")

            if mono_enabled:
                await run_cmd(["pactl", "set-default-sink", NORMALIZER_SINK_NAME])
                code_m, _, stderr_m = await run_cmd(
                    f"systemctl --user restart {MONO_SERVICE_NAME}",
                    timeout=10.0,
                )
                if code_m != 0:
                    raise HTTPException(status_code=500, detail=f"모노 체인 재연결 실패: {stderr_m}")
                await _wait_for_sink(MONO_SINK_NAME, present=True)

            await _finalize_dsp_head(mono_enabled, True, phys_sink, prev_vol, prev_mute)
        else:
            code, _, stderr = await run_cmd(
                f"systemctl --user disable --now {NORMALIZER_SERVICE_NAME}",
                timeout=10.0,
            )
            if code != 0:
                raise HTTPException(status_code=500, detail=f"볼륨 노멀라이저 비활성화 실패: {stderr}")

            await _wait_for_sink(NORMALIZER_SINK_NAME, present=False, attempts=15)

            if mono_enabled:
                if phys_sink:
                    await run_cmd(["pactl", "set-default-sink", phys_sink])
                code_m, _, stderr_m = await run_cmd(
                    f"systemctl --user restart {MONO_SERVICE_NAME}",
                    timeout=10.0,
                )
                if code_m != 0:
                    raise HTTPException(status_code=500, detail=f"모노 체인 재연결 실패: {stderr_m}")
                await _wait_for_sink(MONO_SINK_NAME, present=True)

            await _finalize_dsp_head(mono_enabled, False, phys_sink, prev_vol, prev_mute)

        return {
            "status": "ok",
            "normalizer_enabled": target,
            "message": "볼륨 노멀라이저가 활성화되었습니다." if target else "볼륨 노멀라이저가 해제되었습니다.",
        }


@router.post("/auto-switch")
async def set_auto_switch_mode(req: AutoSwitchModeRequest):
    """자동 전환(2초 크로스페이드) ON/OFF 설정 및 저장"""
    target = (not is_auto_switch_enabled()) if req.enabled is None else bool(req.enabled)
    set_auto_switch_enabled(target)
    if not target and _active_crossfade_task is not None and not _active_crossfade_task.done():
        _active_crossfade_task.cancel()
        try:
            await _active_crossfade_task
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
    return {
        "status": "ok",
        "auto_switch_enabled": target,
        "message": (
            "새 입력 재생 시 2초 크로스페이드 자동 전환이 활성화되었습니다."
            if target
            else "기본 믹싱 모드로 전환되었습니다. (모든 입력 동시 출력)"
        ),
    }


@router.post("/sink/default")
async def set_default_sink(req: SetDefaultSinkRequest):
    if IS_WINDOWS:
        return {"status": "ok", "id": req.id}

    async with _dsp_lock:
        (_, mono_enabled), (_, norm_enabled) = await asyncio.gather(
            get_mono_state(),
            get_normalizer_state(),
        )
        if mono_enabled or norm_enabled:
            target_node = await _get_wpctl_node_name(req.id)
            if target_node and not _is_virtual_sink_name(target_node):
                prev_vol, prev_mute = await _get_default_sink_vol_mute()
                await run_cmd(["pactl", "set-default-sink", target_node])
                if norm_enabled:
                    code_n, _, stderr_n = await run_cmd(
                        f"systemctl --user restart {NORMALIZER_SERVICE_NAME}",
                        timeout=10.0,
                    )
                    if code_n != 0:
                        raise HTTPException(status_code=500, detail=f"노멀라이저 출력 장치 이동 실패: {stderr_n}")
                    await _wait_for_sink(NORMALIZER_SINK_NAME, present=True)
                    await run_cmd(["pactl", "set-default-sink", NORMALIZER_SINK_NAME])
                if mono_enabled:
                    code_m, _, stderr_m = await run_cmd(
                        f"systemctl --user restart {MONO_SERVICE_NAME}",
                        timeout=10.0,
                    )
                    if code_m != 0:
                        raise HTTPException(status_code=500, detail=f"모노 출력 장치 이동 실패: {stderr_m}")
                    await _wait_for_sink(MONO_SINK_NAME, present=True)

                await _finalize_dsp_head(mono_enabled, norm_enabled, target_node, prev_vol, prev_mute)
                return {
                    "status": "ok",
                    "id": req.id,
                    "mono_preserved": mono_enabled,
                    "normalizer_preserved": norm_enabled,
                }

        code, stdout, stderr = await run_cmd(f"wpctl set-default {req.id}")
        if code != 0:
            raise HTTPException(status_code=500, detail=f"기본 싱크 설정 실패: {stderr}")
        return {"status": "ok", "id": req.id}

@router.get("/patchbay")
async def get_patchbay():
    if IS_WINDOWS:
        return {"links": ["alsa_input -> alsa_output", "shairport-sync -> mono_downmix"]}

    code, stdout, stderr = await run_cmd("pw-link -l")
    if code != 0:
        return {"links": [], "raw": stderr}
    return {"links": [line.strip() for line in stdout.splitlines() if line.strip()], "raw": stdout}

@router.get("/sources", response_model=List[AudioSourceInfo])
async def get_audio_sources():
    """모든 입력 소스의 볼륨 및 활성 상태 목록 반환"""
    return await get_source_volumes_info()

@router.post("/sources/{source_id}/volume")
async def set_source_volume(source_id: str, req: SourceVolumeSetRequest):
    """특정 입력 소스의 볼륨 설정 (영구 저장 및 활성 스트림 즉시 반영)"""
    vol_clamped = max(0, min(150, req.volume))

    if IS_WINDOWS:
        return {"status": "ok", "source_id": source_id, "volume": vol_clamped}

    active_inputs = await get_active_sink_inputs()
    saved = load_source_volumes()
    if source_id in DEFAULT_SOURCES:
        saved.setdefault(source_id, {})["volume"] = vol_clamped
        save_source_volumes(saved)

        mute_val = saved[source_id].get("muted", False)
        _sync_wireplumber_source_properties(source_id, vol_clamped, mute_val, active_inputs)

    matched_sink = False
    for inp in active_inputs:
        if inp.get("source_key") == source_id or f"stream_{inp['id']}" == source_id:
            if inp.get("control_type") == "source":
                await run_cmd(f"pactl set-source-volume {inp['id']} {vol_clamped}%")
            else:
                await run_cmd(f"pactl set-sink-input-volume {inp['id']} {vol_clamped}%")
            matched_sink = True

    if source_id == "mpv" and not matched_sink:
        from app.routers import youtube, radio
        ipc_vol = max(0, min(100, vol_clamped))
        await youtube.send_mpv_command({"command": ["set_property", "volume", ipc_vol]})
        await radio.send_mpv_command({"command": ["set_property", "volume", ipc_vol]})

    return {"status": "ok", "source_id": source_id, "volume": vol_clamped}

@router.post("/sources/{source_id}/mute")
async def set_source_mute(source_id: str, req: SourceMuteSetRequest):
    """특정 입력 소스의 음소거 설정"""
    saved = load_source_volumes()
    cur_mute = saved.get(source_id, {}).get("muted", False)
    target_mute = not cur_mute if req.muted is None else req.muted

    if IS_WINDOWS:
        return {"status": "ok", "source_id": source_id, "muted": target_mute}

    active_inputs = await get_active_sink_inputs()
    if source_id in DEFAULT_SOURCES:
        saved.setdefault(source_id, {})["muted"] = target_mute
        save_source_volumes(saved)

        vol_val = saved[source_id].get("volume", 100)
        _sync_wireplumber_source_properties(source_id, vol_val, target_mute, active_inputs)

    mute_arg = "1" if target_mute else "0"
    for inp in active_inputs:
        if inp.get("source_key") == source_id or f"stream_{inp['id']}" == source_id:
            if inp.get("control_type") == "source":
                await run_cmd(f"pactl set-source-mute {inp['id']} {mute_arg}")
            else:
                await run_cmd(f"pactl set-sink-input-mute {inp['id']} {mute_arg}")

    if source_id == "mpv":
        from app.routers import youtube, radio
        await youtube.send_mpv_command({"command": ["set_property", "mute", target_mute]})
        await radio.send_mpv_command({"command": ["set_property", "mute", target_mute]})
    elif source_id == "linein":
        _linein_audible_cache["ts"] = 0.0
        _linein_audible_cache["audible"] = False

    return {"status": "ok", "source_id": source_id, "muted": target_mute}


# --- Unified Media Transport Control (Play / Pause / Stop) ---

async def _find_bluez_media_player() -> Optional[Dict[str, Any]]:
    """Find active BlueZ AVRCP player/controller and connected device alias."""
    if IS_WINDOWS:
        return None
    code, out, _ = await run_cmd("busctl tree --list org.bluez", timeout=2.0)
    if code != 0 or not out:
        return None

    player_path = None
    dev_paths: List[str] = []
    for line in out.splitlines():
        candidate = line.strip()
        if "/player" in candidate and candidate.startswith("/org/bluez/"):
            player_path = candidate
        elif re.match(r"^/org/bluez/hci\d+/dev_[0-9A-Fa-f_]{17}$", candidate):
            dev_paths.append(candidate)

    # Resolve connected device alias & MAC if present
    dev_alias = ""
    dev_mac = ""
    media_ctrl_path = None
    for dp in dev_paths:
        c_conn, conn_out, _ = await run_cmd(
            f"busctl get-property org.bluez {dp} org.bluez.Device1 Connected",
            timeout=2.0,
        )
        if c_conn == 0 and "true" in conn_out.lower():
            m_mac = re.search(r"dev_([0-9A-Fa-f_]{17})$", dp)
            if m_mac:
                dev_mac = m_mac.group(1).replace("_", ":").upper()
            c_al, al_out, _ = await run_cmd(
                f"busctl get-property org.bluez {dp} org.bluez.Device1 Alias",
                timeout=2.0,
            )
            if c_al == 0 and al_out:
                m_al = re.search(r'"([^"]+)"', al_out)
                if m_al:
                    dev_alias = m_al.group(1).strip()

            c_mc, mc_out, _ = await run_cmd(
                f"busctl get-property org.bluez {dp} org.bluez.MediaControl1 Connected",
                timeout=2.0,
            )
            if c_mc == 0 and "true" in mc_out.lower():
                media_ctrl_path = dp
            break

    if player_path:
        status = "stopped"
        code_st, st_out, _ = await run_cmd(
            f"busctl get-property org.bluez {player_path} org.bluez.MediaPlayer1 Status",
            timeout=2.0,
        )
        if code_st == 0 and st_out:
            m = re.search(r'"([a-zA-Z0-9_-]+)"', st_out)
            if m:
                status = m.group(1).lower()

        title = ""
        code_tr, tr_out, _ = await run_cmd(
            f"busctl get-property org.bluez {player_path} org.bluez.MediaPlayer1 Track",
            timeout=2.0,
        )
        if code_tr == 0 and tr_out:
            m_title = re.search(r'"Title"\s+s\s+"([^"]+)"', tr_out)
            if m_title:
                title = m_title.group(1).strip()

        return {
            "path": player_path,
            "iface": "org.bluez.MediaPlayer1",
            "status": status,
            "title": title,
            "alias": dev_alias,
            "mac": dev_mac,
            "controllable": True,
        }

    if media_ctrl_path:
        return {
            "path": media_ctrl_path,
            "iface": "org.bluez.MediaControl1",
            "status": "playing",
            "title": "",
            "alias": dev_alias,
            "mac": dev_mac,
            "controllable": True,
        }

    if dev_mac:
        return {
            "path": "",
            "iface": "",
            "status": "playing",
            "title": "",
            "alias": dev_alias,
            "mac": dev_mac,
            "controllable": False,
        }
    return None


async def _send_bluez_player_cmd(player_info: Dict[str, Any], method: str) -> bool:
    """Invoke Play/Pause/Stop on BlueZ AVRCP MediaPlayer1 or MediaControl1 via busctl."""
    if IS_WINDOWS:
        return True
    path = player_info.get("path")
    iface = player_info.get("iface")
    if not path or not iface:
        return False
    code, _, _ = await run_cmd(
        f"busctl call org.bluez {path} {iface} {method}",
        timeout=3.0,
    )
    return code == 0


async def get_transport_status(sources: List[AudioSourceInfo]) -> TransportStatus:
    """Determine the currently active audio source and available transport actions."""
    from app.routers import youtube, radio, local

    # 0. Multi-user extraction / stream resolution loading banners
    if getattr(youtube, "_is_loading_play", False):
        lt = getattr(youtube, "_loading_title", "") or ""
        msg = (
            f"'{lt}' 오디오를 추출하고 있습니다. 잠시만 기다려주세요..."
            if lt
            else "유튜브 오디오를 추출하고 있습니다. 잠시만 기다려주세요..."
        )
        return TransportStatus(
            active_source="youtube",
            source_label="유튜브 음악 · 추출 중",
            title=msg,
            state="loading",
            can_play=False,
            can_pause=False,
            can_stop=False,
        )

    if getattr(radio, "_is_loading_radio", False):
        lc = getattr(radio, "_loading_channel_name", "") or "라디오"
        return TransportStatus(
            active_source="radio",
            source_label="라디오 · 연결 중",
            title=f"'{lc}' 스트림에 연결하고 있습니다. 잠시만 기다려주세요...",
            state="loading",
            can_play=False,
            can_pause=False,
            can_stop=False,
        )

    # 1. YouTube Music (mpv)
    yt_running = (
        youtube._current_track is not None
        if IS_WINDOWS
        else (youtube._youtube_process is not None and youtube._youtube_process.returncode is None)
    )
    if yt_running and youtube._current_track is not None:
        yt_paused = bool(youtube._is_paused)
        return TransportStatus(
            active_source="youtube",
            source_label="유튜브 음악",
            title=youtube._current_track.title,
            state="paused" if yt_paused else "playing",
            can_play=yt_paused,
            can_pause=not yt_paused,
            can_stop=True,
        )

    # 2. Internet Radio (mpv)
    if radio.is_mpv_running() and radio._current_channel_id:
        ch = next((c for c in radio.CHANNELS if c["id"] == radio._current_channel_id), None)
        ch_name = ch["name"] if ch else radio._current_channel_id
        rad_paused = bool(radio._radio_paused)
        return TransportStatus(
            active_source="radio",
            source_label="라디오",
            title=ch_name,
            state="paused" if rad_paused else "playing",
            can_play=rad_paused,
            can_pause=not rad_paused,
            can_stop=True,
        )

    # 2.5 Local USB Music (mpv)
    if local.is_mpv_running() and local._queue and 0 <= local._current_index < len(local._queue):
        cur_track = local._queue[local._current_index]
        loc_paused = bool(local._is_paused)
        return TransportStatus(
            active_source="local",
            source_label="로컬 음악",
            title=cur_track.get("name") or "로컬 음원 재생 중",
            state="paused" if loc_paused else "playing",
            can_play=loc_paused,
            can_pause=not loc_paused,
            can_stop=True,
        )

    # 3. AirPlay 2 active audio stream
    airplay_src = next((s for s in sources if s.id == "airplay" and s.active), None)
    if airplay_src:
        return TransportStatus(
            active_source="airplay",
            source_label="AirPlay 2",
            title="AirPlay 오디오 스트리밍 중",
            state="playing",
            can_play=False,
            can_pause=False,
            can_stop=True,
        )

    # 4. DLNA / UPnP active audio stream
    dlna_src = next((s for s in sources if s.id == "dlna" and s.active), None)
    if dlna_src:
        return TransportStatus(
            active_source="dlna",
            source_label="DLNA / UPnP",
            title="DLNA 오디오 스트리밍 중",
            state="playing",
            can_play=False,
            can_pause=False,
            can_stop=True,
        )

    # 5. Bluetooth A2DP / AVRCP
    bt_src = next((s for s in sources if s.id == "bluetooth" and s.active), None)
    bt_info = await _find_bluez_media_player()
    bt_ctrl = bool(bt_info and bt_info.get("controllable"))
    bt_raw_status = (bt_info.get("status") if bt_info else "") or ""
    # 블루투스 오디오가 실제로 들린 적이 있을 때만 표시 (PC 정지 후 AVRCP 상태 잔존/무음 '재생 중' 표시 방지)
    global _bt_last_audible_ts
    now_bt = time.monotonic()
    if bt_src:
        _bt_last_audible_ts = now_bt
    bt_recent = (now_bt - _bt_last_audible_ts) <= BT_TRANSPORT_GRACE_SECONDS
    if bt_src or (bt_ctrl and bt_raw_status in ("playing", "paused") and bt_recent):
        bt_state = bt_raw_status if bt_ctrl else "playing"
        if bt_state not in ("playing", "paused", "stopped"):
            bt_state = "playing" if bt_src else "stopped"
        bt_alias = bt_info.get("alias") if bt_info else ""
        bt_track = bt_info.get("title") if bt_info else ""
        if bt_track and bt_alias:
            bt_title = f"{bt_alias} - {bt_track}"
        elif bt_track:
            bt_title = bt_track
        elif bt_alias:
            bt_title = f"{bt_alias} (블루투스 오디오 연결됨)"
        else:
            bt_title = "블루투스 오디오 연결됨"
        return TransportStatus(
            active_source="bluetooth",
            source_label="블루투스",
            title=bt_title,
            state=bt_state,
            can_play=bool(bt_ctrl and bt_state != "playing"),
            can_pause=bool(bt_ctrl and bt_state == "playing"),
            can_stop=bt_ctrl or bool(bt_src),
        )

    # 5.5 Line-In active analog audio stream
    linein_src = next((s for s in sources if s.id == "linein" and s.active), None)
    if linein_src:
        return TransportStatus(
            active_source="linein",
            source_label="Line-In",
            title="외부 아날로그 오디오 입력 중",
            state="playing",
            can_play=False,
            can_pause=False,
            can_stop=True,
        )

    # 6. Idle — advertise resumable track/channel if available
    last_yt_at = getattr(youtube, "_last_played_at", 0.0)
    last_rad_at = getattr(radio, "_last_played_at", 0.0)
    last_loc_at = getattr(local, "_last_played_at", 0.0)
    loc_queue = getattr(local, "_queue", [])
    loc_idx = getattr(local, "_current_index", -1)

    if last_loc_at > max(last_yt_at, last_rad_at) and loc_queue and 0 <= loc_idx < len(loc_queue):
        return TransportStatus(
            active_source="none",
            source_label="대기 중 (로컬 음악)",
            title=f"다시 재생 가능: {loc_queue[loc_idx].get('name', '')}",
            state="stopped",
            can_play=True,
            can_pause=False,
            can_stop=False,
        )

    if last_yt_at >= last_rad_at and last_yt_at > 0:
        hist = youtube._load_history()
        recent = hist.get("recent", [])
        if recent:
            return TransportStatus(
                active_source="none",
                source_label="대기 중 (유튜브)",
                title=f"다시 재생 가능: {recent[0].get('title', '')}",
                state="stopped",
                can_play=True,
                can_pause=False,
                can_stop=False,
            )
    if getattr(radio, "_last_channel_id", None):
        ch = next((c for c in radio.CHANNELS if c["id"] == radio._last_channel_id), None)
        if ch:
            return TransportStatus(
                active_source="none",
                source_label="대기 중 (라디오)",
                title=f"다시 재생 가능: {ch['name']}",
                state="stopped",
                can_play=True,
                can_pause=False,
                can_stop=False,
            )

    return TransportStatus(
        active_source="none",
        source_label="대기 중",
        title="재생 버튼을 누르면 최근 음악 또는 라디오를 재생합니다",
        state="stopped",
        can_play=True,
        can_pause=False,
        can_stop=False,
    )


@router.post("/transport")
async def control_transport(req: TransportActionRequest):
    """Unified playback control (play / pause / stop) across all active sources."""
    action = req.action.strip().lower()
    if action not in ("play", "pause", "stop"):
        raise HTTPException(status_code=400, detail="유효하지 않은 제어 명령입니다. (play, pause, stop)")

    from app.routers import youtube, radio, local

    sources = await get_source_volumes_info()
    status = await get_transport_status(sources)
    src = status.active_source

    if src == "youtube":
        if action == "play":
            if youtube._is_paused:
                await youtube.toggle_pause()
            return {"status": "ok", "source": "youtube", "action": "play"}
        if action == "pause":
            if not youtube._is_paused:
                await youtube.toggle_pause()
            return {"status": "ok", "source": "youtube", "action": "pause"}
        if action == "stop":
            await youtube.stop_playback()
            return {"status": "ok", "source": "youtube", "action": "stop"}

    elif src == "radio":
        if action == "play":
            if radio._radio_paused:
                await radio.pause_channel()
            return {"status": "ok", "source": "radio", "action": "play"}
        if action == "pause":
            if not radio._radio_paused:
                await radio.pause_channel()
            return {"status": "ok", "source": "radio", "action": "pause"}
        if action == "stop":
            await radio.stop_channel()
            return {"status": "ok", "source": "radio", "action": "stop"}

    elif src == "local":
        if action == "play":
            if local._is_paused:
                await local.toggle_local_pause()
            return {"status": "ok", "source": "local", "action": "play"}
        if action == "pause":
            if not local._is_paused:
                await local.toggle_local_pause()
            return {"status": "ok", "source": "local", "action": "pause"}
        if action == "stop":
            await local.stop_local_playback()
            return {"status": "ok", "source": "local", "action": "stop"}

    elif src == "bluetooth":
        bt_info = await _find_bluez_media_player()
        if action in ("play", "pause"):
            if not bt_info or not bt_info.get("controllable"):
                raise HTTPException(status_code=400, detail="연결된 기기가 AVRCP 원격 제어를 지원하지 않습니다.")
            method = "Play" if action == "play" else "Pause"
            ok = await _send_bluez_player_cmd(bt_info, method)
            if not ok:
                raise HTTPException(status_code=500, detail=f"블루투스 원격 {action} 전송 실패")
            return {"status": "ok", "source": "bluetooth", "action": action}
        if action == "stop":
            if bt_info and bt_info.get("controllable"):
                await _send_bluez_player_cmd(bt_info, "Pause")
                await _send_bluez_player_cmd(bt_info, "Stop")
            elif not IS_WINDOWS:
                await set_source_mute("bluetooth", SourceMuteSetRequest(muted=True))
            return {"status": "ok", "source": "bluetooth", "action": "stop"}

    elif src == "airplay":
        if action in ("play", "pause"):
            raise HTTPException(status_code=400, detail="AirPlay는 송출 기기에서만 재생/일시정지를 제어할 수 있습니다. (중지는 가능)")
        if not IS_WINDOWS:
            await run_cmd("systemctl --user restart shairport-sync.service")
        return {"status": "ok", "source": "airplay", "action": "stop"}

    elif src == "dlna":
        if action in ("play", "pause"):
            raise HTTPException(status_code=400, detail="DLNA는 컨트롤러 앱에서만 재생/일시정지를 제어할 수 있습니다. (중지는 가능)")
        if not IS_WINDOWS:
            await run_cmd("systemctl --user restart gmediarender.service")
        return {"status": "ok", "source": "dlna", "action": "stop"}

    elif src == "linein":
        if action in ("play", "pause"):
            raise HTTPException(status_code=400, detail="Line-In은 외부 입력 기기에서만 재생/일시정지를 제어할 수 있습니다. (중지 시 음소거)")
        await set_source_mute("linein", SourceMuteSetRequest(muted=True))
        return {"status": "ok", "source": "linein", "action": "stop"}

    else:  # src == "none"
        if action == "stop":
            await youtube.stop_current_youtube()
            await radio.stop_current_radio()
            await local.stop_current_local()
            return {"status": "ok", "source": "none", "action": "stop"}
        if action == "pause":
            return {"status": "ok", "source": "none", "action": "pause"}

        # action == "play": resume most recently played Local, YouTube track or Radio channel
        last_yt_at = getattr(youtube, "_last_played_at", 0.0)
        last_rad_at = getattr(radio, "_last_played_at", 0.0)
        last_loc_at = getattr(local, "_last_played_at", 0.0)
        loc_queue = getattr(local, "_queue", [])
        loc_idx = getattr(local, "_current_index", -1)

        if last_loc_at > max(last_yt_at, last_rad_at) and loc_queue and 0 <= loc_idx < len(loc_queue):
            await local.jump_local_queue(local.LocalQueueIndexRequest(index=loc_idx))
            return {"status": "ok", "source": "local", "action": "play"}

        if last_yt_at >= last_rad_at and last_yt_at > 0:
            hist = youtube._load_history()
            recent = hist.get("recent", [])
            if recent and recent[0].get("url"):
                await youtube.play_youtube(youtube.YouTubePlayRequest(query=recent[0]["url"]))
                return {"status": "ok", "source": "youtube", "action": "play"}

        if getattr(radio, "_last_channel_id", None):
            await radio.play_channel(radio.RadioPlayRequest(channel_id=radio._last_channel_id))
            return {"status": "ok", "source": "radio", "action": "play"}

        # Fallback: try recent YouTube track or default CBS Music FM
        hist = youtube._load_history()
        recent = hist.get("recent", [])
        if recent and recent[0].get("url"):
            await youtube.play_youtube(youtube.YouTubePlayRequest(query=recent[0]["url"]))
            return {"status": "ok", "source": "youtube", "action": "play"}

        await radio.play_channel(radio.RadioPlayRequest(channel_id="cbs_music"))
        return {"status": "ok", "source": "radio", "action": "play"}



