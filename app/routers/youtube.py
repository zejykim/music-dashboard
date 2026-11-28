import os
import sys
import json
import time
import asyncio
import re
from typing import List, Dict, Optional, Any
from pydantic import BaseModel
from fastapi import APIRouter, HTTPException, BackgroundTasks
from app.utils.cmd import run_cmd, IS_WINDOWS

router = APIRouter(prefix="/api/youtube", tags=["YouTube"])

MPV_IPC_SOCKET = "/tmp/mpv-youtube.sock"
BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA_DIR = os.path.join(BASE_DIR, "data")
HISTORY_FILE = os.path.join(DATA_DIR, "youtube_history.json")

# Pydantic 모델
class YouTubeTrack(BaseModel):
    id: str
    title: str
    uploader: str
    thumbnail: str
    duration: int = 0
    duration_string: str = "00:00"
    url: str

class YouTubeSearchResult(BaseModel):
    id: str
    title: str
    uploader: str
    duration: Optional[int] = 0
    duration_string: Optional[str] = "00:00"
    thumbnail: str
    url: str

class YouTubeSearchRequest(BaseModel):
    query: str
    limit: int = 6

class YouTubePlayRequest(BaseModel):
    query: str  # URL, Video ID, or Search keyword
    title: Optional[str] = None


class YouTubeSeekRequest(BaseModel):
    position: float  # seconds


class YouTubeVolumeRequest(BaseModel):
    volume: int  # 0 ~ 100


class FavoriteToggleRequest(BaseModel):
    track: YouTubeTrack


class YouTubeStatus(BaseModel):
    is_playing: bool
    is_paused: bool
    is_loading: bool = False
    loading_title: str = ""
    track: Optional[YouTubeTrack] = None
    position: float = 0.0
    duration: float = 0.0
    volume: int = 100
    engine_version: str = ""

# 런타임 상태 관리
_current_track: Optional[YouTubeTrack] = None
_last_played_at: float = 0.0
_youtube_process: Optional[asyncio.subprocess.Process] = None
_is_paused: bool = False
_is_loading_play: bool = False
_loading_title: str = ""
_play_lock = asyncio.Lock()
_youtube_volume: int = 100
_cached_engine_version: str = ""
_last_version_check: float = 0.0

# 히스토리 파일 보장
def _ensure_history_file():
    os.makedirs(DATA_DIR, exist_ok=True)
    if not os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump({"recent": [], "favorites": []}, f, ensure_ascii=False, indent=2)

def _load_history() -> dict:
    _ensure_history_file()
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"recent": [], "favorites": []}

def _save_history(data: dict):
    _ensure_history_file()
    try:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

def _add_recent_track(track: YouTubeTrack):
    data = _load_history()
    recent: List[dict] = data.get("recent", [])
    # 중복 제거 후 최신 항목을 맨 앞에 추가
    recent = [item for item in recent if item.get("id") != track.id]
    item = track.dict()
    item["played_at"] = int(time.time())
    recent.insert(0, item)
    data["recent"] = recent[:30]  # 최대 30개 보관
    _save_history(data)

# MPV IPC 통신 유틸리티
async def send_mpv_command(cmd: dict) -> dict:
    if IS_WINDOWS or not os.path.exists(MPV_IPC_SOCKET):
        return {}
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(MPV_IPC_SOCKET),
            timeout=1.5
        )
        writer.write((json.dumps(cmd) + "\n").encode("utf-8"))
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout=1.5)
        writer.close()
        await writer.wait_closed()
        if line:
            return json.loads(line.decode("utf-8", errors="replace"))
    except Exception:
        pass
    return {}

async def stop_current_youtube():
    """현재 실행 중인 YouTube mpv 프로세스 종료 및 고아 프로세스 완전 정리"""
    global _youtube_process, _current_track, _is_paused
    try:
        await send_mpv_command({"command": ["quit"]})
    except Exception:
        pass

    if _youtube_process:
        try:
            _youtube_process.terminate()
            await asyncio.wait_for(_youtube_process.wait(), timeout=1.5)
        except Exception:
            try:
                _youtube_process.kill()
            except Exception:
                pass
        _youtube_process = None

    if not IS_WINDOWS:
        try:
            if os.path.exists(MPV_IPC_SOCKET):
                os.remove(MPV_IPC_SOCKET)
        except Exception:
            pass
        # 고아 mpv 프로세스 완전 소탕 (이전 다중 클릭이나 강제 종료로 남은 잔여 프로세스 제거)
        try:
            await run_cmd("pkill -9 -f 'mpv.*mpv-youtube'")
            await run_cmd("pkill -9 -f 'input-ipc-server=/tmp/mpv-youtube.sock'")
        except Exception:
            pass

    _current_track = None
    _is_paused = False

def get_ytdlp_bin() -> str:
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    ytdlp_name = "yt-dlp.exe" if IS_WINDOWS else "yt-dlp"
    candidates = [
        os.path.join(exe_dir, ytdlp_name),
        os.path.join(BASE_DIR, ".venv", "bin", ytdlp_name),
        os.path.expanduser("~/music-server-dashboard/.venv/bin/yt-dlp"),
        "/usr/local/bin/yt-dlp",
        "/usr/bin/yt-dlp",
        ytdlp_name,
    ]
    for c in candidates:
        if os.path.exists(c) and (IS_WINDOWS or os.access(c, os.X_OK)):
            return c
    return ytdlp_name

async def get_engine_version() -> str:
    global _cached_engine_version, _last_version_check
    if _cached_engine_version and (time.time() - _last_version_check < 600):
        return _cached_engine_version

    ytdlp = get_ytdlp_bin()
    code, stdout, _ = await run_cmd([ytdlp, "--version"])
    if code == 0 and stdout:
        _cached_engine_version = stdout.strip()
        _last_version_check = time.time()
        return _cached_engine_version
    return "알 수 없음"

async def upgrade_ytdlp_engine() -> tuple[bool, str]:
    """현재 Python 가상환경 내 yt-dlp 최신 버전으로 자동 업그레이드"""
    global _cached_engine_version
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", "yt-dlp"]
    code, stdout, stderr = await run_cmd(cmd)
    if code == 0:
        _cached_engine_version = ""
        ver = await get_engine_version()
        return (True, f"yt-dlp 엔진이 성공적으로 최신 버전({ver})으로 업데이트되었습니다.")
    return (False, f"엔진 업데이트 실패: {stderr or stdout}")

def _format_seconds(sec: int) -> str:
    m, s = divmod(int(sec), 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"

def _parse_duration(dur_str: str) -> int:
    try:
        parts = list(map(int, dur_str.strip().split(":")))
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
        elif len(parts) == 2:
            return parts[0] * 60 + parts[1]
        elif len(parts) == 1:
            return parts[0]
    except Exception:
        pass
    return 0

# --- API 엔드포인트 ---

@router.get("/status", response_model=YouTubeStatus)
async def get_status():
    global _youtube_process, _current_track, _is_paused, _youtube_volume, _is_loading_play

    if not _youtube_process or _youtube_process.returncode is not None:
        _youtube_process = None
        _current_track = None
        _is_paused = False
        ver = await get_engine_version()
        return YouTubeStatus(
            is_playing=False,
            is_paused=False,
            is_loading=_is_loading_play,
            loading_title=_loading_title,
            track=None,
            position=0.0,
            duration=0.0,
            volume=_youtube_volume,
            engine_version=ver
        )

    # mpv IPC로부터 현재 재생 시간 및 일시정지 상태 쿼리
    pos_res = await send_mpv_command({"command": ["get_property", "time-pos"]})
    dur_res = await send_mpv_command({"command": ["get_property", "duration"]})
    pause_res = await send_mpv_command({"command": ["get_property", "pause"]})
    vol_res = await send_mpv_command({"command": ["get_property", "volume"]})

    position = float(pos_res.get("data", 0.0) or 0.0)
    duration = float(dur_res.get("data", 0.0) or (_current_track.duration if _current_track else 0.0))
    is_paused = bool(pause_res.get("data", False))
    if "data" in vol_res and vol_res["data"] is not None:
        _youtube_volume = int(vol_res["data"])

    _is_paused = is_paused
    ver = await get_engine_version()

    return YouTubeStatus(
        is_playing=True,
        is_paused=_is_paused,
        is_loading=_is_loading_play,
        loading_title=_loading_title,
        track=_current_track,
        position=position,
        duration=duration,
        volume=_youtube_volume,
        engine_version=ver
    )

@router.post("/search")
async def search_youtube(req: YouTubeSearchRequest) -> List[YouTubeSearchResult]:
    query = req.query.strip()
    if not query:
        return []

    ytdlp = get_ytdlp_bin()
    limit = max(1, min(12, req.limit))

    # URL 직접 입력 시 해당 영상 단건 조회
    if "youtube.com" in query or "youtu.be" in query:
        search_target = query
        limit_arg = "--no-playlist"
    else:
        search_target = f"ytsearch{limit}:{query}"
        limit_arg = "--flat-playlist"

    # Tab-delimited 빠른 플랫 검색
    # id, title, uploader, duration_string, duration
    cmd = [
        ytdlp,
        limit_arg,
        "--print",
        "%(id)s\t%(title)s\t%(uploader)s\t%(duration_string)s\t%(duration)s",
        search_target,
    ]

    code, stdout, stderr = await run_cmd(cmd, timeout=12.0)
    if code != 0 or not stdout:
        return []

    results = []
    for line in stdout.strip().splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            vid_id = parts[0].strip()
            if not vid_id or len(vid_id) < 5:
                continue
            title = parts[1].strip()
            uploader = parts[2].strip() if len(parts) > 2 and parts[2] != "NA" else "YouTube"
            dur_str = parts[3].strip() if len(parts) > 3 and parts[3] != "NA" else "00:00"
            dur_sec = 0
            if len(parts) > 4 and parts[4].isdigit():
                dur_sec = int(parts[4])
            else:
                dur_sec = _parse_duration(dur_str)

            thumb = f"https://i.ytimg.com/vi/{vid_id}/mqdefault.jpg"
            url = f"https://www.youtube.com/watch?v={vid_id}"

            results.append(YouTubeSearchResult(
                id=vid_id,
                title=title,
                uploader=uploader,
                duration=dur_sec,
                duration_string=dur_str,
                thumbnail=thumb,
                url=url
            ))
    return results

@router.post("/play")
async def play_youtube(req: YouTubePlayRequest):
    global _youtube_process, _current_track, _last_played_at, _is_paused, _youtube_volume, _is_loading_play, _loading_title

    raw_query = req.query.strip()
    if not raw_query:
        raise HTTPException(status_code=400, detail="유튜브 링크 또는 검색어를 입력해주세요.")

    if _play_lock.locked():
        raise HTTPException(
            status_code=429,
            detail="현재 다른 유튜브 음원을 로딩 중입니다. 잠시만 기다려주세요."
        )

    async with _play_lock:
        _is_loading_play = True
        _loading_title = (req.title or raw_query).strip()
        crossfade_from: Optional[str] = None
        try:
            from app.routers import audio
            auto_switch = audio.is_auto_switch_enabled()
            crossfade_from = (
                await audio.get_active_source_for_switch(exclude="youtube")
                if auto_switch else None
            )

            # 1. 인터넷 라디오 / 로컬 음악이 켜져 있으면 자동 정지 (크로스페이드 대상이 아닐 때만 즉시 정지)
            if crossfade_from != "radio":
                try:
                    from app.routers.radio import stop_current_radio
                    await stop_current_radio()
                except Exception:
                    pass
            if crossfade_from != "local":
                try:
                    from app.routers.local import stop_current_local
                    await stop_current_local()
                except Exception:
                    pass

            # 2. 기존 유튜브 및 잔여 mpv 프로세스 완전 종료
            await stop_current_youtube()

            ytdlp = get_ytdlp_bin()

            # URL / ID 판별
            is_url = ("youtube.com" in raw_query or "youtu.be" in raw_query)
            is_id = bool(re.match(r"^[a-zA-Z0-9_-]{11}$", raw_query))

            if is_url:
                target = raw_query
            elif is_id:
                target = f"https://www.youtube.com/watch?v={raw_query}"
            else:
                # 텍스트 검색어인 경우 첫 번째 결과 자동 선택
                target = f"ytsearch1:{raw_query}"

            # 3. 메타데이터 및 최고 음질 스트림 URL 추출
            async def extract_stream(retry_count: int = 0) -> dict:
                dump_cmd = [
                    ytdlp,
                    "--dump-single-json",
                    "--no-playlist",
                    "-f",
                    "bestaudio/ba",
                    target,
                ]
                code, stdout, stderr = await run_cmd(dump_cmd, timeout=20.0)
                if code != 0 or not stdout:
                    if retry_count == 0:
                        upgraded, _ = await upgrade_ytdlp_engine()
                        if upgraded:
                            return await extract_stream(retry_count=1)
                    raise HTTPException(
                        status_code=502,
                        detail=f"유튜브 오디오 스트림 추출에 실패했습니다: {stderr or '응답 없음'}"
                    )
                try:
                    return json.loads(stdout)
                except Exception:
                    raise HTTPException(status_code=502, detail="유튜브 메타데이터 파싱 실패")

            info = await extract_stream()

            if "entries" in info and info["entries"]:
                info = info["entries"][0]

            vid_id = info.get("id", "")
            title = info.get("title", "YouTube Audio")
            uploader = info.get("uploader", "") or info.get("channel", "YouTube")
            duration = int(info.get("duration", 0) or 0)
            dur_str = _format_seconds(duration)
            thumb = info.get("thumbnail") or f"https://i.ytimg.com/vi/{vid_id}/mqdefault.jpg"
            stream_url = info.get("url") or target
            webpage_url = info.get("webpage_url") or f"https://www.youtube.com/watch?v={vid_id}"

            track = YouTubeTrack(
                id=vid_id,
                title=title,
                uploader=uploader,
                thumbnail=thumb,
                duration=duration,
                duration_string=dur_str,
                url=webpage_url
            )

            if IS_WINDOWS:
                _current_track = track
                _last_played_at = time.time()
                _add_recent_track(track)
                return {
                    "status": "ok",
                    "message": f"{title} 재생 시작 (Windows mock)",
                    "track": track
                }

            # 4. 혹시 모를 고아 mpv 프로세스 재차 정리 (재생 시작 직전 이중 방어)
            await stop_current_youtube()

            # 추출 시간 동안 이전 소스가 끝났을 수 있으므로 크로스페이드 대상 재확인
            if auto_switch and crossfade_from:
                if not await audio._is_source_still_active(crossfade_from):
                    crossfade_from = None

            # Line-In 루프백이 켜져 있으면 디지털 Bitperfect 클럭 전환을 위해 일시 중지 (Line-In 크로스페이드 중이면 종료 시점에 정지)
            if crossfade_from != "linein":
                try:
                    await audio.suspend_linein_for_digital(wait_idle=True)
                except Exception:
                    pass

            # 저장된 내장 미디어(mpv) 음소거 상태 동기화
            mpv_muted = False
            try:
                mpv_cfg = audio.load_source_volumes().get("mpv", {})
                mpv_muted = bool(mpv_cfg.get("muted", False))
            except Exception:
                pass

            if crossfade_from:
                audio._current_crossfade_target = "youtube"

            # 5. MPV 백그라운드 프로세스 실행 (PipeWire PulseAudio 출력)
            initial_vol = 0 if crossfade_from else _youtube_volume
            mpv_args = [
                "mpv",
                "--no-video",
                "--idle=no",
                "--really-quiet",
                f"--volume={initial_vol}",
                f"--input-ipc-server={MPV_IPC_SOCKET}",
                f"--title=mpv-youtube - {title}",
            ]
            if mpv_muted:
                mpv_args.append("--mute=yes")
            mpv_args.append(stream_url)

            _youtube_process = await asyncio.create_subprocess_exec(
                *mpv_args,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            _current_track = track
            _last_played_at = time.time()
            _is_paused = False

            # 프로세스가 즉시 비정상 종료되는지 확인
            await asyncio.sleep(0.5)
            if _youtube_process.returncode is not None:
                _current_track = None
                raise HTTPException(status_code=500, detail="오디오 재생 엔진 구동에 실패했습니다.")

            if crossfade_from:
                await audio.start_crossfade_switch(
                    old_source=crossfade_from,
                    new_source="youtube",
                    fade_in_new=True,
                    new_target_vol=_youtube_volume,
                )

            # 최근 재생 목록에 자동 추가
            _add_recent_track(track)

            return {
                "status": "ok",
                "message": f"'{title}' 재생을 시작합니다.",
                "track": track
            }
        except Exception as e:
            try:
                from app.routers import audio
                if audio._current_crossfade_target == "youtube":
                    audio._current_crossfade_target = None
            except Exception:
                pass
            await stop_current_youtube()
            if isinstance(e, HTTPException):
                raise e
            raise HTTPException(status_code=500, detail=f"유튜브 재생 실패: {str(e)}")
        finally:
            _is_loading_play = False
            _loading_title = ""

@router.post("/pause")
async def toggle_pause():
    global _is_paused
    res = await send_mpv_command({"command": ["cycle", "pause"]})
    pause_res = await send_mpv_command({"command": ["get_property", "pause"]})
    _is_paused = bool(pause_res.get("data", not _is_paused))
    return {"status": "ok", "is_paused": _is_paused}

@router.post("/stop")
async def stop_playback():
    await stop_current_youtube()
    return {"status": "ok", "message": "유튜브 재생을 중지했습니다."}

@router.post("/seek")
async def seek_position(req: YouTubeSeekRequest):
    pos = max(0.0, req.position)
    await send_mpv_command({"command": ["seek", pos, "absolute"]})
    return {"status": "ok", "position": pos}

@router.post("/volume")
async def set_volume(req: YouTubeVolumeRequest):
    global _youtube_volume
    _youtube_volume = max(0, min(100, req.volume))
    await send_mpv_command({"command": ["set_property", "volume", _youtube_volume]})
    return {"status": "ok", "volume": _youtube_volume}

@router.get("/history")
async def get_history():
    return _load_history()

@router.post("/favorites")
async def toggle_favorite(req: FavoriteToggleRequest):
    data = _load_history()
    favorites: List[dict] = data.get("favorites", [])
    exists = any(f.get("id") == req.track.id for f in favorites)
    if exists:
        favorites = [f for f in favorites if f.get("id") != req.track.id]
        is_favorite = False
    else:
        item = req.track.dict()
        item["added_at"] = int(time.time())
        favorites.insert(0, item)
        is_favorite = True
    data["favorites"] = favorites
    _save_history(data)
    return {"status": "ok", "is_favorite": is_favorite, "favorites": favorites}

@router.delete("/history")
async def clear_recent_history():
    data = _load_history()
    data["recent"] = []
    _save_history(data)
    return {"status": "ok", "message": "최근 재생 목록을 초기화했습니다."}

@router.get("/engine")
async def get_engine_info():
    ver = await get_engine_version()
    return {"status": "ok", "version": ver, "binary": get_ytdlp_bin()}

@router.post("/engine/update")
async def update_engine():
    success, message = await upgrade_ytdlp_engine()
    ver = await get_engine_version()
    return {"status": "ok" if success else "error", "message": message, "version": ver}

