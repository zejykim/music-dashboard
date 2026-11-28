import asyncio
import hmac
import json
import os
import secrets
import socket
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import psutil
import uvicorn
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from app.version import APP_VERSION
from app.routers import audio, bluetooth, local, radio, services, system, youtube
from app.utils.auth import require_admin_session
from app.utils.log import get_logger

logger = get_logger("mcp")

router = APIRouter(tags=["MCP"])

PROTOCOL_VERSION = "2025-03-26"
SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {
    "name": "musicbox-mcp-server",
    "version": APP_VERSION,
}

# Active SSE & Streamable HTTP session queues: session_id -> asyncio.Queue
_sessions: Dict[str, asyncio.Queue] = {}

MCP_CONFIG_DIR = os.path.expanduser("~/.config/music-dashboard")
MCP_CONFIG_FILE = os.path.join(MCP_CONFIG_DIR, "mcp_config.json")
DEFAULT_MCP_PORT = 8100

_mcp_server_lock = asyncio.Lock()
_mcp_server_instance: Optional[uvicorn.Server] = None
_mcp_server_task: Optional[asyncio.Task] = None
_mcp_running_port: Optional[int] = None


_mcp_cfg_cache: Optional[Tuple[Optional[float], Dict[str, Any]]] = None


class McpToggleRequest(BaseModel):
    enabled: Optional[bool] = None


class McpPortRequest(BaseModel):
    port: int


class McpAuthRequest(BaseModel):
    enabled: bool


def _load_mcp_config() -> Dict[str, Any]:
    global _mcp_cfg_cache
    default_cfg = {
        "enabled": False,
        "port": DEFAULT_MCP_PORT,
        "auth_enabled": False,
        "auth_token": "",
    }
    if not os.path.exists(MCP_CONFIG_FILE):
        _mcp_cfg_cache = None
        return default_cfg

    try:
        mtime = os.stat(MCP_CONFIG_FILE).st_mtime
        if _mcp_cfg_cache is not None and _mcp_cfg_cache[0] == mtime:
            return dict(_mcp_cfg_cache[1])

        enabled = False
        port = DEFAULT_MCP_PORT
        auth_enabled = False
        auth_token = ""
        with open(MCP_CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                if "enabled" in data:
                    enabled = bool(data["enabled"])
                if "port" in data:
                    try:
                        p = int(data["port"])
                        if 1024 <= p <= 65535:
                            port = p
                    except (TypeError, ValueError):
                        pass
                if "auth_enabled" in data:
                    auth_enabled = bool(data["auth_enabled"])
                if isinstance(data.get("auth_token"), str):
                    auth_token = data["auth_token"].strip()
        parsed_cfg = {
            "enabled": enabled,
            "port": port,
            "auth_enabled": auth_enabled,
            "auth_token": auth_token,
        }
        _mcp_cfg_cache = (mtime, parsed_cfg)
        return dict(parsed_cfg)
    except Exception as e:
        logger.warning("Failed to load mcp_config.json: %s", e)
        return default_cfg


def _save_mcp_config(
    enabled: bool,
    port: int,
    auth_enabled: Optional[bool] = None,
    auth_token: Optional[str] = None,
) -> Dict[str, Any]:
    global _mcp_cfg_cache
    cur = _load_mcp_config()
    eff_auth_enabled = cur["auth_enabled"] if auth_enabled is None else bool(auth_enabled)
    eff_auth_token = cur["auth_token"] if auth_token is None else str(auth_token)
    os.makedirs(MCP_CONFIG_DIR, exist_ok=True)
    tmp_path = f"{MCP_CONFIG_FILE}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    payload = {
        "enabled": bool(enabled),
        "port": int(port),
        "auth_enabled": eff_auth_enabled,
        "auth_token": eff_auth_token,
    }
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, MCP_CONFIG_FILE)
        _mcp_cfg_cache = None
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise
    return payload


def is_mcp_enabled() -> bool:
    """Return whether the HTTP MCP server endpoints are currently enabled."""
    return bool(_load_mcp_config()["enabled"])


def get_mcp_port() -> int:
    """Return the configured dedicated MCP HTTP server port (default 8100)."""
    return int(_load_mcp_config()["port"])


def is_mcp_auth_enabled() -> bool:
    """Return whether optional MCP Bearer token authentication is enabled (default False)."""
    return bool(_load_mcp_config()["auth_enabled"])


def get_mcp_auth_token() -> str:
    """Return configured MCP Bearer token, generating one lazily only when needed."""
    return str(_load_mcp_config().get("auth_token") or "")


def set_mcp_enabled(enabled: bool) -> bool:
    """Persist MCP server enabled state atomically and clear sessions when disabled."""
    cfg = _load_mcp_config()
    _save_mcp_config(bool(enabled), cfg["port"])
    if not enabled:
        _sessions.clear()
    return bool(enabled)


def set_mcp_port(port: int) -> int:
    """Persist MCP server port atomically."""
    p = int(port)
    if p < 1024 or p > 65535:
        raise ValueError("포트 번호는 1024~65535 사이여야 합니다.")
    cfg = _load_mcp_config()
    _save_mcp_config(cfg["enabled"], p)
    return p


def set_mcp_auth_enabled(enabled: bool) -> Dict[str, Any]:
    """Toggle optional MCP Bearer token authentication, creating a token on first enable."""
    cfg = _load_mcp_config()
    token = cfg.get("auth_token") or ""
    if enabled and not token:
        token = secrets.token_urlsafe(32)
    return _save_mcp_config(
        cfg["enabled"],
        cfg["port"],
        auth_enabled=bool(enabled),
        auth_token=token,
    )


def regenerate_mcp_auth_token() -> Dict[str, Any]:
    """Rotate MCP Bearer token and persist atomically."""
    cfg = _load_mcp_config()
    token = secrets.token_urlsafe(32)
    return _save_mcp_config(
        cfg["enabled"],
        cfg["port"],
        auth_enabled=cfg["auth_enabled"],
        auth_token=token,
    )


def _get_allowed_origin_hosts(request: Request) -> set[str]:
    allowed = {"localhost", "127.0.0.1", "::1"}
    try:
        hn = socket.gethostname().strip().lower()
        if hn:
            allowed.add(hn)
            if not hn.endswith(".local"):
                allowed.add(f"{hn}.local")
    except Exception:
        pass
    host_hdr = (request.headers.get("host") or "").strip().lower()
    if host_hdr:
        if host_hdr.startswith("["):
            host_only = host_hdr.split("]", 1)[0].lstrip("[")
        else:
            host_only = host_hdr.split(":", 1)[0]
        if host_only:
            allowed.add(host_only)
    try:
        for addrs in psutil.net_if_addrs().values():
            for addr in addrs:
                if addr.family == socket.AF_INET and addr.address:
                    allowed.add(addr.address.lower())
    except Exception:
        pass
    return allowed


def _check_mcp_origin(request: Request) -> Optional[JSONResponse]:
    """Validate Origin header when present to prevent DNS rebinding / cross-site LAN attacks."""
    origin = (request.headers.get("origin") or "").strip()
    if not origin:
        return None
    parsed = urlparse(origin)
    origin_host = (parsed.hostname or "").strip().lower()
    if origin_host and origin_host in _get_allowed_origin_hosts(request):
        return None
    logger.warning("Blocked MCP request from disallowed Origin: %s", origin)
    return JSONResponse(status_code=403, content={"detail": "허용되지 않은 Origin입니다."})


def _check_mcp_auth(request: Request) -> Optional[JSONResponse]:
    """Enforce optional Bearer token authentication on /mcp when auth_enabled is True."""
    if not is_mcp_auth_enabled():
        return None
    expected = get_mcp_auth_token()
    auth_hdr = (request.headers.get("authorization") or "").strip()
    parts = auth_hdr.split(None, 1)
    if (
        len(parts) == 2
        and parts[0].lower() == "bearer"
        and expected
        and hmac.compare_digest(parts[1].strip().encode("utf-8"), expected.encode("utf-8"))
    ):
        return None
    return JSONResponse(
        status_code=401,
        headers={"WWW-Authenticate": "Bearer"},
        content={"detail": "유효한 MCP Bearer 토큰이 필요합니다."},
    )


class _EmbeddedUvicornServer(uvicorn.Server):
    """Embedded Uvicorn server that leaves parent process signal handlers intact."""

    def install_signal_handlers(self) -> None:
        return


def _is_port_available(port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _create_mcp_subapp() -> FastAPI:
    sub = FastAPI(
        title="Pi Music Server Dedicated MCP",
        version=APP_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    sub.add_api_route("/mcp", mcp_streamable_get, methods=["GET"])
    sub.add_api_route("/mcp", mcp_streamable_post, methods=["POST"])
    sub.add_api_route("/mcp", mcp_streamable_delete, methods=["DELETE"])
    return sub


async def _stop_mcp_server_locked() -> None:
    global _mcp_server_instance, _mcp_server_task, _mcp_running_port
    server = _mcp_server_instance
    task = _mcp_server_task
    _mcp_server_instance = None
    _mcp_server_task = None
    _mcp_running_port = None
    if server is not None:
        server.should_exit = True
    if task is not None and not task.done():
        try:
            await asyncio.wait_for(task, timeout=3.0)
        except asyncio.TimeoutError:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        except asyncio.CancelledError:
            raise
        except Exception:
            pass


async def start_mcp_http_server(port: Optional[int] = None) -> int:
    """Start (or restart on another port) the dedicated MCP HTTP server."""
    global _mcp_server_instance, _mcp_server_task, _mcp_running_port
    async with _mcp_server_lock:
        target_port = int(port if port is not None else get_mcp_port())
        if (
            _mcp_server_task is not None
            and not _mcp_server_task.done()
            and _mcp_running_port == target_port
        ):
            return target_port

        if _mcp_server_task is not None:
            await _stop_mcp_server_locked()

        if not _is_port_available(target_port):
            raise RuntimeError(f"포트 {target_port}이(가) 이미 사용 중입니다.")

        config = uvicorn.Config(
            _create_mcp_subapp(),
            host="0.0.0.0",
            port=target_port,
            log_level="warning",
            access_log=False,
            log_config=None,
        )
        server = _EmbeddedUvicornServer(config)
        task = asyncio.create_task(server.serve())
        _mcp_server_instance = server
        _mcp_server_task = task
        _mcp_running_port = target_port

        for _ in range(60):
            if getattr(server, "started", False):
                return target_port
            if task.done():
                exc = task.exception() if not task.cancelled() else None
                await _stop_mcp_server_locked()
                raise RuntimeError(f"MCP 서버 시작 실패 (포트 {target_port}): {exc or '종료됨'}")
            await asyncio.sleep(0.05)

        if not getattr(server, "started", False):
            await _stop_mcp_server_locked()
            raise RuntimeError(f"MCP 서버 포트 {target_port} 시작 시간 초과")
        return target_port


async def stop_mcp_http_server() -> None:
    """Stop the dedicated MCP HTTP server cleanly."""
    async with _mcp_server_lock:
        await _stop_mcp_server_locked()


def _to_serializable(obj: Any) -> Any:
    """Convert Pydantic models / lists / dicts into JSON-serializable structures."""
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "dict"):
        return obj.dict()
    if isinstance(obj, list):
        return [_to_serializable(item) for item in obj]
    if isinstance(obj, dict):
        return {k: _to_serializable(v) for k, v in obj.items()}
    return obj


# --- MCP Tool Implementations ---

async def _tool_get_audio_status(args: Dict[str, Any]) -> Any:
    return await audio.get_audio_status()


async def _tool_set_master_volume(args: Dict[str, Any]) -> Any:
    vol = int(args["volume"])
    return await audio.set_volume(audio.VolumeSetRequest(volume=vol))


async def _tool_set_master_mute(args: Dict[str, Any]) -> Any:
    muted = args.get("muted")
    return await audio.toggle_mute(audio.MuteSetRequest(muted=muted))


async def _tool_set_default_sink(args: Dict[str, Any]) -> Any:
    sink_id = int(args["sink_id"])
    return await audio.set_default_sink(audio.SetDefaultSinkRequest(id=sink_id))


async def _tool_set_source_volume(args: Dict[str, Any]) -> Any:
    source_id = str(args["source_id"])
    vol = int(args["volume"])
    return await audio.set_source_volume(source_id, audio.SourceVolumeSetRequest(volume=vol))


async def _tool_set_source_mute(args: Dict[str, Any]) -> Any:
    source_id = str(args["source_id"])
    muted = args.get("muted")
    return await audio.set_source_mute(source_id, audio.SourceMuteSetRequest(muted=muted))


async def _tool_media_transport_control(args: Dict[str, Any]) -> Any:
    action = str(args["action"])
    return await audio.control_transport(audio.TransportActionRequest(action=action))


async def _tool_audio_set_mono(args: Dict[str, Any]) -> Any:
    enabled = args.get("enabled")
    return await audio.set_mono_mode(audio.MonoModeRequest(enabled=enabled))


async def _tool_audio_set_normalizer(args: Dict[str, Any]) -> Any:
    enabled = args.get("enabled")
    return await audio.set_normalizer_mode(audio.NormalizerModeRequest(enabled=enabled))


async def _tool_audio_set_auto_switch(args: Dict[str, Any]) -> Any:
    enabled = args.get("enabled")
    return await audio.set_auto_switch_mode(audio.AutoSwitchModeRequest(enabled=enabled))


async def _tool_youtube_get_status(args: Dict[str, Any]) -> Any:
    return await youtube.get_status()


async def _tool_youtube_search(args: Dict[str, Any]) -> Any:
    query = str(args["query"])
    limit = int(args.get("limit", 6))
    return await youtube.search_youtube(youtube.YouTubeSearchRequest(query=query, limit=limit))


async def _tool_youtube_play(args: Dict[str, Any]) -> Any:
    query = str(args["query"])
    return await youtube.play_youtube(youtube.YouTubePlayRequest(query=query))


async def _tool_youtube_pause_resume(args: Dict[str, Any]) -> Any:
    return await youtube.toggle_pause()


async def _tool_youtube_stop(args: Dict[str, Any]) -> Any:
    return await youtube.stop_playback()


async def _tool_youtube_seek(args: Dict[str, Any]) -> Any:
    position = float(args["position"])
    return await youtube.seek_position(youtube.YouTubeSeekRequest(position=position))


async def _tool_youtube_set_volume(args: Dict[str, Any]) -> Any:
    vol = int(args["volume"])
    return await youtube.set_volume(youtube.YouTubeVolumeRequest(volume=vol))


async def _tool_youtube_get_history(args: Dict[str, Any]) -> Any:
    return await youtube.get_history()


async def _tool_radio_list_channels(args: Dict[str, Any]) -> Any:
    return await radio.get_channels()


async def _tool_radio_get_status(args: Dict[str, Any]) -> Any:
    return await radio.get_radio_status()


async def _tool_radio_play(args: Dict[str, Any]) -> Any:
    channel_id = str(args["channel_id"])
    return await radio.play_channel(radio.RadioPlayRequest(channel_id=channel_id))


async def _tool_radio_stop(args: Dict[str, Any]) -> Any:
    return await radio.stop_channel()


async def _tool_radio_set_volume(args: Dict[str, Any]) -> Any:
    vol = int(args["volume"])
    return await radio.set_radio_volume(radio.RadioVolumeRequest(volume=vol))


async def _tool_bluetooth_get_status(args: Dict[str, Any]) -> Any:
    return await bluetooth.get_bluetooth_status()


async def _tool_bluetooth_set_discoverable(args: Dict[str, Any]) -> Any:
    enabled = bool(args["enabled"])
    return await bluetooth.set_discoverable(bluetooth.DiscoverableRequest(enabled=enabled))


async def _tool_bluetooth_connect(args: Dict[str, Any]) -> Any:
    mac = str(args["mac"])
    return await bluetooth.connect_device(bluetooth.DeviceActionRequest(mac=mac))


async def _tool_bluetooth_disconnect(args: Dict[str, Any]) -> Any:
    mac = str(args["mac"])
    return await bluetooth.disconnect_device(bluetooth.DeviceActionRequest(mac=mac))


async def _tool_services_list(args: Dict[str, Any]) -> Any:
    return await services.list_services()


async def _tool_services_control(args: Dict[str, Any]) -> Any:
    service_id = str(args["service_id"])
    action = str(args["action"])
    return await services.control_service(service_id=service_id, action=action)


async def _tool_system_get_info(args: Dict[str, Any]) -> Any:
    return await system.get_system_info()


async def _tool_local_get_status(args: Dict[str, Any]) -> Any:
    return await local.get_local_status()


async def _tool_local_list_devices(args: Dict[str, Any]) -> Any:
    return await local.get_local_devices()


async def _tool_local_browse(args: Dict[str, Any]) -> Any:
    path = args.get("path")
    return await local.browse_local_directory(path=str(path) if path else None)


async def _tool_local_play(args: Dict[str, Any]) -> Any:
    raw_paths = args.get("paths") or []
    paths = [str(p) for p in raw_paths]
    mode = str(args.get("mode", "replace"))
    start_index = int(args.get("start_index", 0))
    return await local.play_local_paths(local.LocalPlayRequest(paths=paths, mode=mode, start_index=start_index))


async def _tool_local_control(args: Dict[str, Any]) -> Any:
    action = str(args["action"]).strip().lower()
    if action == "pause":
        return await local.toggle_local_pause()
    if action == "stop":
        return await local.stop_local_playback()
    if action == "next":
        return await local.next_local_track()
    if action == "prev":
        return await local.prev_local_track()
    raise ValueError(f"Unsupported local action: {action}")


ToolHandler = Callable[[Dict[str, Any]], Awaitable[Any]]

MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "audio_get_status",
        "description": "마스터 볼륨, 음소거 상태, 출력 장치(Sink), 입력 소스(AirPlay, DLNA, Bluetooth) 음량 및 활성 오디오 스트림 정보를 조회합니다.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_get_audio_status,
    },
    {
        "name": "audio_set_master_volume",
        "description": "음악 서버의 마스터 출력 볼륨을 설정합니다 (0 ~ 150%).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "volume": {"type": "integer", "minimum": 0, "maximum": 150, "description": "목표 볼륨 (0~150)"}
            },
            "required": ["volume"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_set_master_volume,
    },
    {
        "name": "audio_set_master_mute",
        "description": "마스터 출력 음소거를 켜거나 끕니다. muted를 생략하면 현재 상태를 토글합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "muted": {"type": "boolean", "description": "true: 음소거, false: 해제, 생략 시 토글"}
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "handler": _tool_set_master_mute,
    },
    {
        "name": "audio_set_default_sink",
        "description": "기본 오디오 출력 장치(Sink)를 변경합니다. audio_get_status에서 조회한 sink id를 사용하세요.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sink_id": {"type": "integer", "description": "오디오 Sink ID"}
            },
            "required": ["sink_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_set_default_sink,
    },
    {
        "name": "audio_set_source_volume",
        "description": "입력 소스(airplay, dlna, bluetooth, mpv, linein 또는 stream_<id>)의 개별 볼륨을 조절합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_id": {"type": "string", "description": "소스 ID (예: airplay, dlna, bluetooth, mpv, linein)"},
                "volume": {"type": "integer", "minimum": 0, "maximum": 150, "description": "볼륨 (0~150)"},
            },
            "required": ["source_id", "volume"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_set_source_volume,
    },
    {
        "name": "audio_set_source_mute",
        "description": "특정 입력 소스(airplay, dlna, bluetooth, mpv, linein)의 음소거를 설정하거나 토글합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_id": {"type": "string", "description": "소스 ID (예: airplay, dlna, bluetooth, mpv, linein)"},
                "muted": {"type": "boolean", "description": "true: 음소거, false: 해제, 생략 시 토글"},
            },
            "required": ["source_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "handler": _tool_set_source_mute,
    },
    {
        "name": "media_transport_control",
        "description": "현재 활성화된 오디오 소스(유튜브, 라디오, 블루투스, AirPlay, DLNA, Line-In)를 통합 제어(재생, 일시정지, 중지)합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["play", "pause", "stop"], "description": "실행할 동작 (play, pause, stop)"}
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "handler": _tool_media_transport_control,
    },
    {
        "name": "audio_set_mono",
        "description": "모노 다운믹스 출력(mono-audio.service)을 켜거나 끕니다. enabled를 생략하면 현재 상태를 토글합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean", "description": "true: 모노 출력, false: 스테레오 출력, 생략 시 토글"}
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "handler": _tool_audio_set_mono,
    },
    {
        "name": "audio_set_normalizer",
        "description": "실시간 볼륨 노멀라이저 출력(normalizer-audio.service)을 켜거나 끕니다. enabled를 생략하면 현재 상태를 토글합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean", "description": "true: 노멀라이저 켜기, false: 끄기, 생략 시 토글"}
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "handler": _tool_audio_set_normalizer,
    },
    {
        "name": "audio_set_auto_switch",
        "description": "새 입력 재생 시 기존 출력을 2초 크로스페이드로 자동 전환(Auto-Switch)할지 끄고 기본 믹싱할지 설정합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean", "description": "true: 2초 크로스페이드 자동 전환 켜기, false: 끄기(동시 믹싱), 생략 시 토글"}
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "handler": _tool_audio_set_auto_switch,
    },
    {
        "name": "youtube_get_status",
        "description": "현재 유튜브 음악 재생 상태, 곡 정보, 재생 시간, 볼륨을 조회합니다.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_youtube_get_status,
    },
    {
        "name": "youtube_search",
        "description": "유튜브에서 음악이나 영상을 검색하여 결과 목록을 반환합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "검색어 또는 유튜브 URL"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 12, "default": 6, "description": "검색 결과 개수"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_youtube_search,
    },
    {
        "name": "youtube_play",
        "description": "유튜브 음악을 재생합니다. 유튜브 URL, 영상 ID, 또는 검색 키워드(첫 번째 검색 결과 자동 재생)를 모두 지원합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "유튜브 URL, 영상 ID 또는 검색어"}
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "handler": _tool_youtube_play,
    },
    {
        "name": "youtube_pause_resume",
        "description": "현재 재생 중인 유튜브 음악을 일시정지하거나 다시 재생(토글)합니다.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "handler": _tool_youtube_pause_resume,
    },
    {
        "name": "youtube_stop",
        "description": "현재 재생 중인 유튜브 음악을 중지합니다.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_youtube_stop,
    },
    {
        "name": "youtube_seek",
        "description": "유튜브 음악의 재생 위치를 지정한 초(seconds)로 이동합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "position": {"type": "number", "minimum": 0, "description": "이동할 재생 위치(초)"}
            },
            "required": ["position"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_youtube_seek,
    },
    {
        "name": "youtube_set_volume",
        "description": "유튜브 플레이어 자체 볼륨을 설정합니다 (0 ~ 100%).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "volume": {"type": "integer", "minimum": 0, "maximum": 100, "description": "볼륨 (0~100)"}
            },
            "required": ["volume"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_youtube_set_volume,
    },
    {
        "name": "youtube_get_history",
        "description": "최근 재생한 유튜브 음악 목록과 즐겨찾기 목록을 조회합니다.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_youtube_get_history,
    },
    {
        "name": "radio_list_channels",
        "description": "재생 가능한 한국 인터넷 라디오 채널 전체 목록(KBS, MBC, SBS, CBS, EBS 등)을 반환합니다.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_radio_list_channels,
    },
    {
        "name": "radio_get_status",
        "description": "현재 인터넷 라디오 재생 상태, 채널명 및 볼륨을 조회합니다.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_radio_get_status,
    },
    {
        "name": "radio_play",
        "description": "지정한 ID의 인터넷 라디오 채널을 재생합니다 (예: kbs_1fm, kbs_2fm, mbc_fm4u, sbs_powerfm, cbs_music, ebs_fm).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel_id": {"type": "string", "description": "라디오 채널 ID (radio_list_channels로 조회 가능)"}
            },
            "required": ["channel_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "handler": _tool_radio_play,
    },
    {
        "name": "radio_stop",
        "description": "현재 재생 중인 인터넷 라디오를 중지합니다.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_radio_stop,
    },
    {
        "name": "radio_set_volume",
        "description": "인터넷 라디오 플레이어 볼륨을 설정합니다 (0 ~ 100%).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "volume": {"type": "integer", "minimum": 0, "maximum": 100, "description": "볼륨 (0~100)"}
            },
            "required": ["volume"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_radio_set_volume,
    },
    {
        "name": "bluetooth_get_status",
        "description": "블루투스 전원/페어링 상태 및 등록·연결된 기기 목록을 조회합니다.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_bluetooth_get_status,
    },
    {
        "name": "bluetooth_set_discoverable",
        "description": "블루투스 페어링 검색 허용(Discoverable) 모드를 켜거나 끕니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean", "description": "true: 검색 허용, false: 해제"}
            },
            "required": ["enabled"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_bluetooth_set_discoverable,
    },
    {
        "name": "bluetooth_connect",
        "description": "등록된 블루투스 기기에 연결합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mac": {"type": "string", "description": "블루투스 MAC 주소 (예: AA:BB:CC:DD:EE:FF)"}
            },
            "required": ["mac"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_bluetooth_connect,
    },
    {
        "name": "bluetooth_disconnect",
        "description": "연결된 블루투스 기기의 연결을 해제합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mac": {"type": "string", "description": "블루투스 MAC 주소"}
            },
            "required": ["mac"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_bluetooth_disconnect,
    },
    {
        "name": "services_list",
        "description": "시스템 & 오디오 백엔드 서비스(AirPlay, DLNA, PipeWire, Bluetooth 등) 목록과 작동 상태를 조회합니다.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_services_list,
    },
    {
        "name": "services_control",
        "description": "시스템 또는 오디오 서비스의 상태를 제어(start, stop, restart, enable, disable)합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "service_id": {"type": "string", "description": "systemd 유닛 이름 (예: shairport-sync.service)"},
                "action": {"type": "string", "enum": ["start", "stop", "restart", "enable", "disable"], "description": "실행할 동작"},
            },
            "required": ["service_id", "action"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False},
        "handler": _tool_services_control,
    },
    {
        "name": "system_get_info",
        "description": "라즈베리 파이의 CPU 사용률, 온도, 메모리, 디스크, 가동시간(uptime) 및 IP 주소 정보를 조회합니다.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_system_get_info,
    },
    {
        "name": "local_get_status",
        "description": "현재 USB 로컬 음악 재생 상태, 재생목록(Queue), 현재 곡, 셔플/반복 모드 및 볼륨을 조회합니다.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_local_get_status,
    },
    {
        "name": "local_list_devices",
        "description": "서버에 연결된 USB 저장장치 및 마운트된 로컬 미디어 경로 목록을 조회합니다.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_local_list_devices,
    },
    {
        "name": "local_browse",
        "description": "마운트된 USB 저장장치의 폴더와 음원 파일 목록을 탐색합니다. path 생략 시 첫 번째 마운트 장치를 엽니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "탐색할 절대 폴더 경로 (생략 가능)"}
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "handler": _tool_local_browse,
    },
    {
        "name": "local_play",
        "description": "선택한 로컬 음원 파일 또는 폴더(하위 폴더 포함 재귀 탐색)를 재생하거나 현재 재생목록에 추가합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "재생/추가할 파일 또는 폴더 절대 경로 목록",
                },
                "mode": {
                    "type": "string",
                    "enum": ["replace", "append"],
                    "default": "replace",
                    "description": "replace: 목록 교체 후 바로 재생, append: 현재 목록 끝에 추가",
                },
                "start_index": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "replace 모드 시 시작 트랙 인덱스",
                },
            },
            "required": ["paths"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "handler": _tool_local_play,
    },
    {
        "name": "local_control",
        "description": "로컬 음악 재생을 제어합니다 (pause, stop, next, prev).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["pause", "stop", "next", "prev"],
                    "description": "실행할 동작",
                }
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "handler": _tool_local_control,
    },
]

_TOOL_MAP: Dict[str, Dict[str, Any]] = {t["name"]: t for t in MCP_TOOLS}

MCP_RESOURCES = [
    {
        "uri": "musicbox://status/overview",
        "name": "MusicBox 통합 상태",
        "description": "시스템, 오디오, 유튜브 및 라디오 재생 상태 요약",
        "mimeType": "application/json",
    },
    {
        "uri": "musicbox://radio/channels",
        "name": "라디오 채널 목록",
        "description": "재생 가능한 인터넷 라디오 채널 전체 목록",
        "mimeType": "application/json",
    },
]

MCP_PROMPTS = [
    {
        "name": "dj_assistant",
        "description": "기분이나 상황에 맞는 라디오 또는 유튜브 음악을 추천하고 재생합니다.",
        "arguments": [
            {"name": "mood", "description": "원하는 분위기나 장르 (예: 잔잔한 클래식, 신나는 팝)", "required": False}
        ],
    },
    {
        "name": "system_health_check",
        "description": "음악 서버의 시스템 리소스, 오디오 상태 및 백엔드 서비스 상태를 종합 점검합니다.",
        "arguments": [],
    },
]


def _jsonrpc_error(req_id: Any, code: int, message: str, data: Any = None) -> Dict[str, Any]:
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _jsonrpc_result(req_id: Any, result: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _tool_error_result(
    req_id: Any,
    error_type: str,
    message: str,
    hint: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build a structured JSON MCP tool error response with isError=True."""
    payload: Dict[str, Any] = {
        "status": "error",
        "error": error_type,
        "message": message,
    }
    if hint:
        payload["hint"] = hint
    if details:
        payload["details"] = details
    return _jsonrpc_result(
        req_id,
        {
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
            "isError": True,
        },
    )


async def _handle_jsonrpc_message(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Process a single JSON-RPC 2.0 request or notification."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _jsonrpc_error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")

    req_id = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}

    if not isinstance(method, str):
        return _jsonrpc_error(req_id, -32600, "Invalid Request: method must be a string")

    # Notifications have no id and expect no response body
    is_notification = req_id is None or method.startswith("notifications/")
    if method == "notifications/initialized" or method == "notifications/cancelled":
        return None

    if method == "initialize":
        client_ver = params.get("protocolVersion") if isinstance(params, dict) else None
        negotiated = client_ver if client_ver in SUPPORTED_VERSIONS else PROTOCOL_VERSION
        return _jsonrpc_result(
            req_id,
            {
                "protocolVersion": negotiated,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": SERVER_INFO,
                "instructions": "MusicBox 음악 서버 MCP입니다. 볼륨/오디오 제어, 유튜브 음악, 인터넷 라디오, 블루투스, 시스템 서비스 및 상태 조회 도구를 제공합니다.",
            },
        )

    if method == "ping":
        return _jsonrpc_result(req_id, {})

    if method == "tools/list":
        tools_public = [
            {
                "name": t["name"],
                "description": t["description"],
                "inputSchema": t["inputSchema"],
                "annotations": t["annotations"],
            }
            for t in MCP_TOOLS
        ]
        return _jsonrpc_result(req_id, {"tools": tools_public})

    if method == "tools/call":
        tool_name = params.get("name") if isinstance(params, dict) else None
        tool_args = params.get("arguments") if isinstance(params, dict) else None
        if tool_args is None:
            tool_args = {}
        if not isinstance(tool_args, dict):
            return _jsonrpc_error(req_id, -32602, "Invalid params: arguments must be an object")
        if not tool_name or tool_name not in _TOOL_MAP:
            return _jsonrpc_error(req_id, -32602, f"Unknown tool: {tool_name}")

        tool_def = _TOOL_MAP[tool_name]
        handler: ToolHandler = tool_def["handler"]
        required_params = tool_def["inputSchema"].get("required", [])
        try:
            raw_res = await handler(tool_args)
            serialized = _to_serializable(raw_res)
            return _jsonrpc_result(
                req_id,
                {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(serialized, ensure_ascii=False, indent=2),
                        }
                    ],
                    "isError": False,
                },
            )
        except asyncio.CancelledError:
            raise
        except KeyError as e:
            return _tool_error_result(
                req_id,
                "missing_parameter",
                f"필수 파라미터가 누락되었습니다: {e}",
                hint=f"필수 파라미터 목록: {', '.join(required_params)}" if required_params else None,
                details={"tool": tool_name, "missing": str(e)},
            )
        except (ValueError, TypeError) as e:
            return _tool_error_result(
                req_id,
                "invalid_parameter",
                f"잘못된 파라미터 형식입니다: {str(e)}",
                hint="tools/list의 inputSchema 타입과 허용 범위를 확인하세요.",
                details={"tool": tool_name},
            )
        except HTTPException as e:
            hint = None
            if e.status_code == 400:
                hint = "요청 파라미터 값이나 허용 범위를 확인하세요."
            elif e.status_code == 404:
                hint = "조회 도구(radio_list_channels, services_list 등)로 유효한 ID를 먼저 확인하세요."
            elif e.status_code == 429:
                hint = "이전 재생 요청이 진행 중입니다. 잠시 후 다시 시도하세요."
            return _tool_error_result(
                req_id,
                "http_error",
                f"오류 ({e.status_code}): {e.detail}",
                hint=hint,
                details={"tool": tool_name, "status_code": e.status_code},
            )
        except Exception as e:
            return _tool_error_result(
                req_id,
                "execution_error",
                f"도구 실행 중 오류 발생: {str(e)}",
                details={"tool": tool_name},
            )

    if method == "resources/list":
        return _jsonrpc_result(req_id, {"resources": MCP_RESOURCES})

    if method == "resources/read":
        uri = params.get("uri") if isinstance(params, dict) else None
        if uri == "musicbox://status/overview":
            sys_info, aud_info, yt_info, rad_info = await asyncio.gather(
                system.get_system_info(),
                audio.get_audio_status(),
                youtube.get_status(),
                radio.get_radio_status(),
            )
            payload = {
                "system": _to_serializable(sys_info),
                "audio": _to_serializable(aud_info),
                "youtube": _to_serializable(yt_info),
                "radio": _to_serializable(rad_info),
            }
            return _jsonrpc_result(
                req_id,
                {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": "application/json",
                            "text": json.dumps(payload, ensure_ascii=False, indent=2),
                        }
                    ]
                },
            )
        if uri == "musicbox://radio/channels":
            channels = await radio.get_channels()
            return _jsonrpc_result(
                req_id,
                {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": "application/json",
                            "text": json.dumps(_to_serializable(channels), ensure_ascii=False, indent=2),
                        }
                    ]
                },
            )
        return _jsonrpc_error(req_id, -32602, f"Unknown resource URI: {uri}")

    if method == "prompts/list":
        return _jsonrpc_result(req_id, {"prompts": MCP_PROMPTS})

    if method == "prompts/get":
        name = params.get("name") if isinstance(params, dict) else None
        prompt_args = params.get("arguments") or {}
        if name == "dj_assistant":
            mood = prompt_args.get("mood", "편안한 음악")
            return _jsonrpc_result(
                req_id,
                {
                    "description": "MusicBox DJ 어시스턴트",
                    "messages": [
                        {
                            "role": "user",
                            "content": {
                                "type": "text",
                                "text": f"현재 MusicBox의 상태를 확인하고 '{mood}' 분위기에 맞는 라디오 채널이나 유튜브 음악을 추천한 뒤 재생해 주세요.",
                            },
                        }
                    ],
                },
            )
        if name == "system_health_check":
            return _jsonrpc_result(
                req_id,
                {
                    "description": "MusicBox 시스템 및 오디오 상태 점검",
                    "messages": [
                        {
                            "role": "user",
                            "content": {
                                "type": "text",
                                "text": "system_get_info, audio_get_status, services_list 도구를 순서대로 호출하여 MusicBox 서버의 상태를 한국어로 요약 보고해 주세요.",
                            },
                        }
                    ],
                },
            )
        return _jsonrpc_error(req_id, -32602, f"Unknown prompt: {name}")

    if is_notification:
        return None
    return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")


# --- HTTP Endpoints: Streamable HTTP (/mcp) ---

def _mcp_disabled_response(req_id: Any = None) -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {
                "code": -32000,
                "message": "MCP server is currently disabled by administrator.",
            },
        },
    )


@router.get("/api/mcp/info")
async def get_mcp_info():
    """Return MCP server metadata, endpoints, and available tools for inspection/UI."""
    return {
        "enabled": is_mcp_enabled(),
        "port": get_mcp_port(),
        "running_port": _mcp_running_port,
        "auth_enabled": is_mcp_auth_enabled(),
        "server": SERVER_INFO,
        "protocol_version": PROTOCOL_VERSION,
        "transports": {
            "streamable_http": "/mcp",
        },
        "tools_count": len(MCP_TOOLS),
        "tools": [
            {
                "name": t["name"],
                "description": t["description"],
                "annotations": t["annotations"],
            }
            for t in MCP_TOOLS
        ],
    }


@router.get("/api/mcp/status")
async def get_mcp_status():
    """Return current MCP server enabled state, configured port, and auth toggle state."""
    return {
        "enabled": is_mcp_enabled(),
        "port": get_mcp_port(),
        "running_port": _mcp_running_port,
        "auth_enabled": is_mcp_auth_enabled(),
    }


@router.get("/api/mcp/token")
async def get_mcp_token_for_admin(_admin_token: str = Depends(require_admin_session)):
    """Return current MCP Bearer token state to authenticated admin UI."""
    return {
        "auth_enabled": is_mcp_auth_enabled(),
        "auth_token": get_mcp_auth_token(),
    }


@router.post("/api/mcp/toggle")
async def toggle_mcp_server(
    req: McpToggleRequest,
    _admin_token: str = Depends(require_admin_session),
):
    """Enable or disable the dedicated HTTP MCP server (requires dashboard admin session)."""
    target = (not is_mcp_enabled()) if req.enabled is None else bool(req.enabled)
    port = get_mcp_port()
    if target:
        set_mcp_enabled(True)
        try:
            await start_mcp_http_server(port)
        except Exception as e:
            set_mcp_enabled(False)
            raise HTTPException(status_code=500, detail=f"MCP 서버 시작 실패: {e}")
    else:
        await stop_mcp_http_server()
        set_mcp_enabled(False)
    logger.info("MCP server %s (port=%d)", "enabled" if target else "disabled", port)
    return {
        "status": "ok",
        "enabled": target,
        "port": port,
        "running_port": _mcp_running_port,
        "message": f"MCP 서버가 {'활성화' if target else '비활성화'}되었습니다.",
    }


@router.post("/api/mcp/port")
async def update_mcp_port(
    req: McpPortRequest,
    _admin_token: str = Depends(require_admin_session),
):
    """Update the dedicated MCP HTTP server port and restart it if enabled (requires dashboard admin session)."""
    new_port = int(req.port)
    if new_port < 1024 or new_port > 65535:
        raise HTTPException(status_code=400, detail="포트 번호는 1024~65535 사이여야 합니다.")

    old_port = get_mcp_port()
    enabled = is_mcp_enabled()
    if new_port == old_port:
        return {
            "status": "ok",
            "port": new_port,
            "enabled": enabled,
            "running_port": _mcp_running_port,
            "message": f"MCP 서버 포트가 {new_port}로 유지됩니다.",
        }

    if _mcp_running_port != new_port and not _is_port_available(new_port):
        raise HTTPException(status_code=400, detail=f"포트 {new_port}은(는) 이미 다른 서비스에서 사용 중입니다.")

    set_mcp_port(new_port)
    if enabled:
        try:
            await start_mcp_http_server(new_port)
        except Exception as e:
            set_mcp_port(old_port)
            try:
                await start_mcp_http_server(old_port)
            except Exception:
                pass
            raise HTTPException(status_code=500, detail=f"새 포트({new_port})로 MCP 서버 재시작 실패: {e}")

    logger.info("MCP port changed from %d to %d", old_port, new_port)
    return {
        "status": "ok",
        "port": new_port,
        "enabled": enabled,
        "running_port": _mcp_running_port,
        "message": f"MCP 서버 포트가 {new_port}(으)로 변경되었습니다.",
    }


@router.post("/api/mcp/auth")
async def set_mcp_auth_mode(
    req: McpAuthRequest,
    _admin_token: str = Depends(require_admin_session),
):
    """Enable or disable optional MCP Bearer token authentication (requires dashboard admin session)."""
    cfg = set_mcp_auth_enabled(req.enabled)
    logger.info("MCP Bearer auth %s", "enabled" if cfg["auth_enabled"] else "disabled")
    return {
        "status": "ok",
        "auth_enabled": cfg["auth_enabled"],
        "auth_token": cfg["auth_token"],
        "message": (
            "MCP 토큰 인증이 활성화되었습니다."
            if cfg["auth_enabled"]
            else "MCP 토큰 인증이 비활성화되었습니다."
        ),
    }


@router.post("/api/mcp/token/regenerate")
async def rotate_mcp_token(_admin_token: str = Depends(require_admin_session)):
    """Regenerate MCP Bearer token (requires dashboard admin session)."""
    cfg = regenerate_mcp_auth_token()
    logger.info("MCP Bearer token regenerated")
    return {
        "status": "ok",
        "auth_enabled": cfg["auth_enabled"],
        "auth_token": cfg["auth_token"],
        "message": "새 MCP Bearer 토큰이 발급되었습니다.",
    }


@router.get("/mcp")
async def mcp_streamable_get(request: Request):
    """Streamable HTTP GET handler: SSE stream if requested, otherwise JSON status summary."""
    origin_err = _check_mcp_origin(request)
    if origin_err is not None:
        return origin_err
    if not is_mcp_enabled():
        return JSONResponse(
            status_code=503,
            content={"enabled": False, "detail": "MCP 서버가 비활성화되어 있습니다."},
        )
    auth_err = _check_mcp_auth(request)
    if auth_err is not None:
        return auth_err

    accept = request.headers.get("accept", "")
    if "text/event-stream" in accept:
        session_id = request.headers.get("mcp-session-id") or str(uuid.uuid4())
        queue = _sessions.setdefault(session_id, asyncio.Queue())

        async def event_stream():
            try:
                while is_mcp_enabled():
                    if await request.is_disconnected():
                        break
                    try:
                        payload = await asyncio.wait_for(queue.get(), timeout=15.0)
                        yield f"event: message\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
            finally:
                _sessions.pop(session_id, None)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
                "Mcp-Session-Id": session_id,
            },
        )

    return await get_mcp_info()


@router.post("/mcp")
async def mcp_streamable_post(request: Request):
    """Streamable HTTP POST endpoint handling JSON-RPC 2.0 requests and batches."""
    origin_err = _check_mcp_origin(request)
    if origin_err is not None:
        return origin_err
    if not is_mcp_enabled():
        return _mcp_disabled_response()
    auth_err = _check_mcp_auth(request)
    if auth_err is not None:
        return auth_err

    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400,
            content=_jsonrpc_error(None, -32700, "Parse error: Invalid JSON"),
        )

    session_id = request.headers.get("mcp-session-id") or str(uuid.uuid4())
    _sessions.setdefault(session_id, asyncio.Queue())

    if isinstance(body, list):
        if not body:
            return JSONResponse(
                status_code=400,
                content=_jsonrpc_error(None, -32600, "Invalid Request: empty batch"),
            )
        responses = []
        for item in body:
            res = await _handle_jsonrpc_message(item)
            if res is not None:
                responses.append(res)
        if not responses:
            return Response(status_code=202, headers={"Mcp-Session-Id": session_id})
        return JSONResponse(content=responses, headers={"Mcp-Session-Id": session_id})

    res = await _handle_jsonrpc_message(body)
    if res is None:
        return Response(status_code=202, headers={"Mcp-Session-Id": session_id})
    return JSONResponse(content=res, headers={"Mcp-Session-Id": session_id})


@router.delete("/mcp")
async def mcp_streamable_delete(request: Request):
    """Streamable HTTP session termination endpoint."""
    origin_err = _check_mcp_origin(request)
    if origin_err is not None:
        return origin_err
    if not is_mcp_enabled():
        return JSONResponse(
            status_code=503,
            content={"enabled": False, "detail": "MCP 서버가 비활성화되어 있습니다."},
        )
    auth_err = _check_mcp_auth(request)
    if auth_err is not None:
        return auth_err
    session_id = request.headers.get("mcp-session-id")
    if session_id:
        _sessions.pop(session_id, None)
    return Response(status_code=200)

