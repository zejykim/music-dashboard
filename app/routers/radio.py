import os
import sys
import json
import time
import asyncio
import urllib.request
import urllib.error
from typing import List, Dict, Optional, Any
from pydantic import BaseModel
from fastapi import APIRouter, HTTPException
from app.utils.cmd import run_cmd, IS_WINDOWS

router = APIRouter(prefix="/api/radio", tags=["Radio"])

MPV_IPC_SOCKET = "/tmp/mpv-radio.sock"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

class RadioChannel(BaseModel):
    id: str
    name: str
    broadcaster: str  # "KBS", "MBC", "SBS", "CBS", "EBS", "기타"
    category: str
    frequency: Optional[str] = None
    description: str
    icon: str
    logo_bg: str

class RadioStatus(BaseModel):
    is_playing: bool
    is_paused: bool = False
    is_loading: bool = False
    current_channel_id: Optional[str] = None
    current_channel_name: Optional[str] = None
    current_broadcaster: Optional[str] = None
    volume: int = 100
    muted: bool = False

class RadioPlayRequest(BaseModel):
    channel_id: str

class RadioVolumeRequest(BaseModel):
    volume: int  # 0 ~ 100

CHANNELS: List[Dict[str, Any]] = [
    # KBS
    {
        "id": "kbs_1fm",
        "name": "KBS 1FM (클래식FM)",
        "broadcaster": "KBS",
        "category": "음악",
        "frequency": "93.1 MHz",
        "description": "클래식, 재즈, 국악 전문 음악 라디오",
        "icon": "music",
        "logo_bg": "bg-amber-500/10 text-amber-400 border-amber-500/20"
    },
    {
        "id": "kbs_2fm",
        "name": "KBS 2FM (쿨FM)",
        "broadcaster": "KBS",
        "category": "대중음악",
        "frequency": "89.1 MHz",
        "description": "대중가요, 예능 및 인기 DJ 프로그램",
        "icon": "radio",
        "logo_bg": "bg-yellow-500/10 text-yellow-400 border-yellow-500/20"
    },
    {
        "id": "kbs_1radio",
        "name": "KBS 제1라디오",
        "broadcaster": "KBS",
        "category": "뉴스/시사",
        "frequency": "97.3 MHz",
        "description": "실시간 뉴스, 시사, 정보 채널",
        "icon": "newspaper",
        "logo_bg": "bg-blue-500/10 text-blue-400 border-blue-500/20"
    },
    {
        "id": "kbs_2radio",
        "name": "KBS 제2라디오 (해피FM)",
        "broadcaster": "KBS",
        "category": "종합/가요",
        "frequency": "106.1 MHz",
        "description": "추억의 가요, 올드가요, 편안한 음악",
        "icon": "smile",
        "logo_bg": "bg-emerald-500/10 text-emerald-400 border-emerald-500/20"
    },

    # MBC
    {
        "id": "mbc_fm4u",
        "name": "MBC FM4U",
        "broadcaster": "MBC",
        "category": "대중음악",
        "frequency": "91.9 MHz",
        "description": "배철수의 음악캠프, 정오의 희망곡 등 인기 음악",
        "icon": "music-2",
        "logo_bg": "bg-indigo-500/10 text-indigo-400 border-indigo-500/20"
    },
    {
        "id": "mbc_sfm",
        "name": "MBC 표준FM",
        "broadcaster": "MBC",
        "category": "뉴스/시사/교양",
        "frequency": "95.9 MHz",
        "description": "시선집중, 싱글벙글쇼, 여성시대",
        "icon": "radio",
        "logo_bg": "bg-cyan-500/10 text-cyan-400 border-cyan-500/20"
    },
    {
        "id": "mbc_allthat",
        "name": "MBC 올댓뮤직",
        "broadcaster": "MBC",
        "category": "음악",
        "frequency": "웹 전용",
        "description": "24시간 논스톱 음악 연속 재생 스트림",
        "icon": "disc",
        "logo_bg": "bg-sky-500/10 text-sky-400 border-sky-500/20"
    },

    # SBS
    {
        "id": "sbs_powerfm",
        "name": "SBS 파워FM",
        "broadcaster": "SBS",
        "category": "대중음악/예능",
        "frequency": "107.7 MHz",
        "description": "두시탈출 컬투쇼, 영스트리트, 인기 예능",
        "icon": "radio",
        "logo_bg": "bg-red-500/10 text-red-400 border-red-500/20"
    },
    {
        "id": "sbs_lovefm",
        "name": "SBS 러브FM",
        "broadcaster": "SBS",
        "category": "종합/교양",
        "frequency": "103.5 MHz",
        "description": "시사, 교양, 대중가요 프로그램",
        "icon": "heart",
        "logo_bg": "bg-pink-500/10 text-pink-400 border-pink-500/20"
    },
    {
        "id": "sbs_dmb",
        "name": "SBS 고릴라디오M",
        "broadcaster": "SBS",
        "category": "음악",
        "frequency": "DMB/웹",
        "description": "24시간 릴레이 음악 전문 방송",
        "icon": "headphones",
        "logo_bg": "bg-rose-500/10 text-rose-400 border-rose-500/20"
    },

    # CBS & EBS
    {
        "id": "cbs_music",
        "name": "CBS 음악FM",
        "broadcaster": "CBS",
        "category": "음악",
        "frequency": "93.9 MHz",
        "description": "가장 사랑받는 24시간 가요/팝 음악 라디오",
        "icon": "music",
        "logo_bg": "bg-purple-500/10 text-purple-400 border-purple-500/20"
    },
    {
        "id": "cbs_standard",
        "name": "CBS 표준FM",
        "broadcaster": "CBS",
        "category": "뉴스/시사",
        "frequency": "98.1 MHz",
        "description": "김현정의 뉴스쇼, 박재홍의 한판승부",
        "icon": "mic",
        "logo_bg": "bg-violet-500/10 text-violet-400 border-violet-500/20"
    },
    {
        "id": "ebs_fm",
        "name": "EBS FM",
        "broadcaster": "EBS",
        "category": "교육/어학",
        "frequency": "104.5 MHz",
        "description": "외국어 학습 및 지식 교양 교육방송",
        "icon": "book-open",
        "logo_bg": "bg-teal-500/10 text-teal-400 border-teal-500/20"
    },

    # 교통 & 특화
    {
        "id": "tbs_fm",
        "name": "TBS FM",
        "broadcaster": "TBS",
        "category": "교통/시사",
        "frequency": "95.1 MHz",
        "description": "서울 수도권 교통정보 및 시민 생활방송",
        "icon": "navigation",
        "logo_bg": "bg-emerald-500/10 text-emerald-400 border-emerald-500/20"
    },
    {
        "id": "tbn_fm",
        "name": "TBN 한국교통방송",
        "broadcaster": "TBN",
        "category": "교통",
        "frequency": "전국망",
        "description": "전국 실시간 고속도로 및 교통 상황 안내",
        "icon": "car",
        "logo_bg": "bg-blue-500/10 text-blue-400 border-blue-500/20"
    },
    {
        "id": "gugak_fm",
        "name": "국악방송",
        "broadcaster": "기타",
        "category": "전통음악",
        "frequency": "99.1 MHz",
        "description": "한국 전통 국악 및 퓨전 국악 문화방송",
        "icon": "sparkles",
        "logo_bg": "bg-amber-600/10 text-amber-500 border-amber-600/20"
    }
]

# 상태 관리
_current_channel_id: Optional[str] = None
_last_channel_id: Optional[str] = None
_last_played_at: float = 0.0
_radio_process: Optional[asyncio.subprocess.Process] = None
_radio_volume: int = 100
_radio_muted: bool = False
_radio_paused: bool = False
_is_loading_radio: bool = False
_loading_channel_name: str = ""

def _fetch_json(url: str, timeout: float = 4.0, headers: Optional[Dict[str, str]] = None) -> Optional[dict]:
    try:
        req_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(url, headers=req_headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None

def _fetch_text(url: str, timeout: float = 4.0) -> Optional[str]:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace").strip()
    except Exception:
        return None

async def resolve_kbs_stream(code: str) -> Optional[str]:
    """KBS 공식 온에어 API (실시간 서명 토큰이 부착된 m3u8 스트림 URL 획득)"""
    data = await asyncio.to_thread(
        _fetch_json,
        f"https://cfpwwwapi.kbs.co.kr/api/v1/landing/live/channel_code/{code}",
        headers={
            "Referer": "https://onair.kbs.co.kr/",
            "Origin": "https://onair.kbs.co.kr",
        },
    )
    items = data.get("channel_item") if isinstance(data, dict) else None
    if isinstance(items, list) and items:
        for item in items:
            if isinstance(item, dict) and item.get("media_type") == "radio" and item.get("service_url"):
                return item["service_url"]
        first = items[0]
        if isinstance(first, dict):
            return first.get("service_url")
    return None

async def resolve_mbc_stream(channel: str) -> Optional[str]:
    """MBC 미니 웹 API (실시간 서명된 playlist.m3u8 획득)"""
    url = await asyncio.to_thread(_fetch_text, f"https://sminiplay.imbc.com/aacplay.ashx?agent=webapp&channel={channel}")
    if url and url.startswith("http"):
        return url
    return None

async def resolve_sbs_stream(channel_key: str) -> Optional[str]:
    """SBS 고릴라 공식 API (실시간 JWT 인증 토큰이 부착된 playlist.m3u8 획득)"""
    url = await asyncio.to_thread(_fetch_text, f"https://apis.sbs.co.kr/play-api/1.0/livestream/{channel_key}?protocol=hls&ssl=Y")
    if url and url.startswith("http"):
        return url
    return None

async def resolve_stream_url(channel_id: str) -> Optional[str]:
    """채널 ID에 따라 최신 스트리밍 URL을 동적으로 해석"""
    if channel_id == "kbs_1fm":
        return await resolve_kbs_stream("24")
    elif channel_id == "kbs_2fm":
        return await resolve_kbs_stream("25")
    elif channel_id == "kbs_1radio":
        return await resolve_kbs_stream("21")
    elif channel_id == "kbs_2radio":
        return await resolve_kbs_stream("22")
    elif channel_id == "mbc_fm4u":
        return await resolve_mbc_stream("mfm")
    elif channel_id == "mbc_sfm":
        return await resolve_mbc_stream("sfm")
    elif channel_id == "mbc_allthat":
        return await resolve_mbc_stream("chm")
    elif channel_id == "sbs_powerfm":
        return await resolve_sbs_stream("powerpc/powerfm")
    elif channel_id == "sbs_lovefm":
        return await resolve_sbs_stream("lovepc/lovefm")
    elif channel_id == "sbs_dmb":
        return await resolve_sbs_stream("sbsdmbpc/sbsdmb")
    elif channel_id == "cbs_music":
        return "https://m-aac.cbs.co.kr/mweb_cbs939/_definst_/cbs939.stream/playlist.m3u8"
    elif channel_id == "cbs_standard":
        return "https://m-aac.cbs.co.kr/mweb_cbs981/_definst_/cbs981.stream/playlist.m3u8"
    elif channel_id == "ebs_fm":
        return "https://ebsonair.ebs.co.kr/fmradiofamilypc/familypc1m/playlist.m3u8"
    elif channel_id == "tbs_fm":
        return "https://cdn.tbs.seoul.kr/live/fm_hls/playlist.m3u8"
    elif channel_id == "tbn_fm":
        return "http://tbn.hscdn.com/tbn_national_aac.m3u8"
    elif channel_id == "gugak_fm":
        return "https://gugakstream.co.kr/gugak_fm_live/myStream/playlist.m3u8"
    return None

async def send_mpv_command(cmd_dict: Dict[str, Any]) -> bool:
    """MPV IPC 소켓으로 명령 전달"""
    if IS_WINDOWS or not os.path.exists(MPV_IPC_SOCKET):
        return False
    try:
        reader, writer = await asyncio.open_unix_connection(MPV_IPC_SOCKET)
        payload = json.dumps(cmd_dict) + "\n"
        writer.write(payload.encode("utf-8"))
        await writer.drain()
        writer.close()
        await writer.wait_closed()
        return True
    except Exception:
        return False

def is_mpv_running() -> bool:
    global _radio_process
    if IS_WINDOWS:
        return _current_channel_id is not None
    if _radio_process is not None:
        return _radio_process.returncode is None
    return False

async def stop_current_radio():
    global _radio_process, _current_channel_id, _radio_paused
    if IS_WINDOWS:
        _current_channel_id = None
        _radio_paused = False
        return

    # 1. MPV IPC quit 명령 시도
    await send_mpv_command({"command": ["quit"]})

    # 2. 프로세스 종료 대기
    if _radio_process is not None:
        try:
            _radio_process.terminate()
            try:
                await asyncio.wait_for(_radio_process.wait(), timeout=1.5)
            except asyncio.TimeoutError:
                _radio_process.kill()
        except Exception:
            pass
        _radio_process = None

    # 3. 혹시 남아있는 mpv 라디오 프로세스 강제 정리
    await run_cmd(["pkill", "-f", f"mpv.*{MPV_IPC_SOCKET}"])

    # 4. IPC 소켓 정리
    try:
        if os.path.exists(MPV_IPC_SOCKET):
            os.remove(MPV_IPC_SOCKET)
    except Exception:
        pass

    _current_channel_id = None
    _radio_paused = False

@router.get("/channels", response_model=List[RadioChannel])
async def get_channels():
    return [RadioChannel(**ch) for ch in CHANNELS]

@router.get("/status", response_model=RadioStatus)
async def get_radio_status():
    global _current_channel_id, _radio_volume, _radio_muted, _radio_paused

    playing = is_mpv_running()
    if not playing:
        _current_channel_id = None
        _radio_paused = False

    cur_name = None
    cur_bc = None
    if _current_channel_id:
        for ch in CHANNELS:
            if ch["id"] == _current_channel_id:
                cur_name = ch["name"]
                cur_bc = ch["broadcaster"]
                break

    return RadioStatus(
        is_playing=playing,
        is_paused=_radio_paused if playing else False,
        is_loading=_is_loading_radio,
        current_channel_id=_current_channel_id,
        current_channel_name=cur_name,
        current_broadcaster=cur_bc,
        volume=_radio_volume,
        muted=_radio_muted
    )

@router.post("/play")
async def play_channel(req: RadioPlayRequest):
    global _radio_process, _current_channel_id, _last_channel_id, _last_played_at, _radio_volume, _radio_muted, _radio_paused, _is_loading_radio, _loading_channel_name

    target_channel = next((ch for ch in CHANNELS if ch["id"] == req.channel_id), None)
    if not target_channel:
        raise HTTPException(status_code=404, detail="요청한 라디오 채널을 찾을 수 없습니다.")

    _is_loading_radio = True
    _loading_channel_name = target_channel["name"]
    try:
        from app.routers import audio
        auto_switch = audio.is_auto_switch_enabled()
        crossfade_from = (
            await audio.get_active_source_for_switch(exclude="radio")
            if auto_switch else None
        )

        # 1. 동적 스트리밍 주소 획득
        stream_url = await resolve_stream_url(req.channel_id)
        if not stream_url:
            raise HTTPException(
                status_code=502,
                detail=f"{target_channel['name']} 방송국의 실시간 스트림 주소를 획득하지 못했습니다. 잠시 후 다시 시도해주세요."
            )

        # 2. 기존 재생 중인 라디오 중지 및 (크로스페이드 대상이 아닐 때만) 유튜브/로컬 중지
        await stop_current_radio()
        if crossfade_from != "youtube":
            try:
                from app.routers.youtube import stop_current_youtube
                await stop_current_youtube()
            except Exception:
                pass
        if crossfade_from != "local":
            try:
                from app.routers.local import stop_current_local
                await stop_current_local()
            except Exception:
                pass

        # 저장된 내장 미디어(mpv) 소스 볼륨/음소거 동기화
        try:
            mpv_cfg = audio.load_source_volumes().get("mpv", {})
            if "muted" in mpv_cfg:
                _radio_muted = bool(mpv_cfg["muted"])
        except Exception:
            pass

        _last_channel_id = req.channel_id
        _last_played_at = time.time()
        _radio_paused = False

        if IS_WINDOWS:
            _current_channel_id = req.channel_id
            return {
                "status": "ok",
                "message": f"{target_channel['name']} 재생 시작 (Windows mock)",
                "channel": target_channel,
                "stream_url": stream_url
            }

        if auto_switch and crossfade_from:
            if not await audio._is_source_still_active(crossfade_from):
                crossfade_from = None

        # 3. MPV 백그라운드 프로세스 실행 (PipeWire/Pulse 오디오 엔진으로 직접 스트리밍 디코딩)
        if crossfade_from != "linein":
            try:
                await audio.suspend_linein_for_digital(wait_idle=True)
            except Exception:
                pass

        try:
            if os.path.exists(MPV_IPC_SOCKET):
                os.remove(MPV_IPC_SOCKET)
        except Exception:
            pass

        try:
            if crossfade_from:
                audio._current_crossfade_target = "radio"

            initial_vol = 0 if crossfade_from else _radio_volume
            mpv_args = [
                "mpv",
                "--no-video",
                "--idle=no",
                "--really-quiet",
                f"--volume={initial_vol}",
                f"--input-ipc-server={MPV_IPC_SOCKET}",
                f"--title=인터넷 라디오 - {target_channel['name']}",
            ]
            if _radio_muted:
                mpv_args.append("--mute=yes")
            mpv_args.append(stream_url)

            _radio_process = await asyncio.create_subprocess_exec(
                *mpv_args,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            _current_channel_id = req.channel_id

            # 프로세스가 즉시 비정상 종료되는지 0.5초 대기 후 확인
            await asyncio.sleep(0.5)
            if _radio_process.returncode is not None:
                _current_channel_id = None
                raise HTTPException(status_code=500, detail="라디오 재생 엔진 구동에 실패했습니다.")

            if crossfade_from:
                await audio.start_crossfade_switch(
                    old_source=crossfade_from,
                    new_source="radio",
                    fade_in_new=True,
                    new_target_vol=_radio_volume,
                )

            return {
                "status": "ok",
                "message": f"{target_channel['name']} 재생을 시작합니다.",
                "channel": target_channel
            }
        except Exception as e:
            if audio._current_crossfade_target == "radio":
                audio._current_crossfade_target = None
            await stop_current_radio()
            raise HTTPException(status_code=500, detail=f"라디오 재생 실패: {str(e)}")
    finally:
        _is_loading_radio = False
        _loading_channel_name = ""

@router.post("/pause")
async def pause_channel():
    global _radio_paused
    if not is_mpv_running():
        raise HTTPException(status_code=400, detail="재생 중인 라디오가 없습니다.")
    _radio_paused = not _radio_paused
    if not IS_WINDOWS:
        await send_mpv_command({"command": ["set_property", "pause", _radio_paused]})
    return {"status": "ok", "is_paused": _radio_paused}

@router.post("/stop")
async def stop_channel():
    await stop_current_radio()
    return {"status": "ok", "message": "라디오 재생을 중지했습니다."}

@router.post("/volume")
async def set_radio_volume(req: RadioVolumeRequest):
    global _radio_volume
    _radio_volume = max(0, min(100, req.volume))
    await send_mpv_command({"command": ["set_property", "volume", _radio_volume]})
    return {"status": "ok", "volume": _radio_volume}

