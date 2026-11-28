import asyncio
import json
import os
import re
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from app.utils.cmd import IS_WINDOWS, run_cmd
from app.utils.log import get_logger

logger = get_logger("local")

router = APIRouter(prefix="/api/local", tags=["LocalMusic"])

MPV_IPC_SOCKET = "/tmp/mpv-local.sock"
PLAYLIST_TMP_FILE = "/tmp/music-dashboard-local-playlist.m3u8"
USB_HELPER_PATH = "/usr/local/sbin/music-dashboard-usb-mount"
DEV_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{2,32}$")
DEFAULT_MOUNT_ROOTS = ("/media", "/mnt", "/run/media")

AUDIO_EXTENSIONS = {
    ".flac",
    ".wav",
    ".mp3",
    ".m4a",
    ".aac",
    ".ogg",
    ".opus",
    ".wma",
    ".aiff",
    ".aif",
    ".alac",
    ".ape",
    ".wv",
    ".dsf",
    ".dff",
}

MAX_QUEUE_ADD = 2000


class LocalPlayRequest(BaseModel):
    paths: List[str]
    mode: str = "replace"  # "replace" | "append"
    start_index: int = 0


class LocalSeekRequest(BaseModel):
    position: float


class LocalVolumeRequest(BaseModel):
    volume: int  # 0 ~ 100


class LocalModeRequest(BaseModel):
    shuffle: Optional[bool] = None
    repeat: Optional[str] = None  # "off" | "all" | "one"


class LocalQueueIndexRequest(BaseModel):
    index: int


class UsbDeviceActionRequest(BaseModel):
    dev: str


# Runtime state
_local_process: Optional[asyncio.subprocess.Process] = None
_queue: List[Dict[str, Any]] = []
_current_index: int = -1
_is_paused: bool = False
_local_volume: int = 100
_shuffle_enabled: bool = False
_repeat_mode: str = "off"  # "off" | "all" | "one"
_last_played_at: float = 0.0
_mock_position: float = 0.0
_play_lock = asyncio.Lock()


def _natural_sort_key(value: str) -> List[Any]:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", value or "")]


def _format_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    for unit in ("KB", "MB", "GB", "TB"):
        size_f = size / 1024.0
        if size_f < 1024.0 or unit == "TB":
            return f"{size_f:.1f} {unit}"
        size = int(size_f)
    return f"{size} B"


def _get_allowed_roots() -> List[str]:
    roots: List[str] = []
    custom_env = os.environ.get("MUSIC_DASHBOARD_LOCAL_DIRS", "").strip()
    if custom_env:
        for entry in custom_env.split(os.pathsep):
            entry = entry.strip()
            if entry:
                roots.append(os.path.realpath(entry))
    for base in DEFAULT_MOUNT_ROOTS:
        if os.path.exists(base) or not IS_WINDOWS:
            roots.append(os.path.realpath(base))
    if IS_WINDOWS and not custom_env:
        roots.append(os.path.realpath(os.path.expanduser("~")))
    # Deduplicate preserving order
    seen = set()
    unique: List[str] = []
    for r in roots:
        if r not in seen:
            seen.add(r)
            unique.append(r)
    return unique


def _is_under_root(target: str, root: str) -> bool:
    try:
        return os.path.commonpath([target, root]) == root
    except ValueError:
        return False


def _resolve_safe_path(raw_path: str) -> tuple[str, str]:
    """Resolve raw_path safely and return (real_path, matching_root); raise 403 if outside allowed roots."""
    if not raw_path or not isinstance(raw_path, str):
        raise HTTPException(status_code=400, detail="경로를 입력해주세요.")
    if "\x00" in raw_path:
        raise HTTPException(status_code=400, detail="잘못된 경로입니다.")
    real_target = os.path.realpath(raw_path)
    for root in _get_allowed_roots():
        if _is_under_root(real_target, root):
            return real_target, root
    raise HTTPException(status_code=403, detail="허용된 USB/로컬 미디어 저장소 경로가 아닙니다.")


def is_mpv_running() -> bool:
    if IS_WINDOWS:
        return _local_process is not None
    return _local_process is not None and _local_process.returncode is None


_ipc_seq = 0


async def send_mpv_command(cmd: dict) -> dict:
    global _ipc_seq
    if IS_WINDOWS or not os.path.exists(MPV_IPC_SOCKET):
        return {}
    _ipc_seq = (_ipc_seq + 1) % 1000000
    req_id = _ipc_seq
    payload = dict(cmd)
    payload["request_id"] = req_id
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(MPV_IPC_SOCKET),
            timeout=1.5,
        )
        try:
            writer.write((json.dumps(payload) + "\n").encode("utf-8"))
            await writer.drain()
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                remaining = max(0.05, deadline - time.monotonic())
                line = await asyncio.wait_for(reader.readline(), timeout=remaining)
                if not line:
                    break
                try:
                    msg = json.loads(line.decode("utf-8", errors="replace"))
                except Exception:
                    continue
                if isinstance(msg, dict) and msg.get("request_id") == req_id:
                    return msg
        finally:
            writer.close()
            await writer.wait_closed()
    except Exception:
        pass
    return {}


async def stop_current_local() -> None:
    """Terminate local music mpv process and clean IPC socket."""
    global _local_process, _is_paused, _mock_position
    try:
        await send_mpv_command({"command": ["quit"]})
    except Exception:
        pass

    if _local_process is not None and not isinstance(_local_process, bool):
        try:
            _local_process.terminate()
            await asyncio.wait_for(_local_process.wait(), timeout=1.5)
        except Exception:
            try:
                _local_process.kill()
            except Exception:
                pass
    _local_process = None
    _is_paused = False
    _mock_position = 0.0

    if not IS_WINDOWS:
        try:
            if os.path.exists(MPV_IPC_SOCKET):
                os.remove(MPV_IPC_SOCKET)
        except OSError:
            pass
        try:
            await run_cmd(["pkill", "-9", "-f", f"input-ipc-server={MPV_IPC_SOCKET}"])
        except Exception:
            pass


def _is_audio_filename(filename: str) -> bool:
    _, ext = os.path.splitext(filename)
    return ext.lower() in AUDIO_EXTENSIONS


IGNORED_DIR_NAMES = {
    "system volume information",
    "$recycle.bin",
    "@eadir",
    "@tmp",
    "lost+found",
    "recycler",
}


def _is_ignored_dir_name(dirname: str) -> bool:
    return not dirname or dirname.startswith(".") or dirname.strip().lower() in IGNORED_DIR_NAMES


def collect_audio_files(paths: List[str], max_files: int = MAX_QUEUE_ADD) -> List[Dict[str, Any]]:
    """Collect audio files from mixed file/folder paths, walking folders recursively in natural order."""
    collected: List[Dict[str, Any]] = []
    seen_paths: set[str] = set()

    def _add_file(file_path: str) -> None:
        if len(collected) >= max_files:
            return
        if file_path in seen_paths or not _is_audio_filename(file_path):
            return
        try:
            st = os.stat(file_path)
        except OSError:
            return
        seen_paths.add(file_path)
        filename = os.path.basename(file_path)
        parent_name = os.path.basename(os.path.dirname(file_path)) or "/"
        _, ext = os.path.splitext(filename)
        collected.append({
            "path": file_path,
            "name": filename,
            "folder": parent_name,
            "ext": ext.lstrip(".").upper(),
            "size": st.st_size,
            "size_label": _format_bytes(st.st_size),
        })

    for raw in paths:
        safe_path, _ = _resolve_safe_path(raw)
        if not os.path.exists(safe_path):
            raise HTTPException(status_code=404, detail=f"경로를 찾을 수 없습니다: {raw}")

        if os.path.isfile(safe_path):
            if not _is_audio_filename(safe_path):
                continue
            _add_file(safe_path)
        elif os.path.isdir(safe_path):
            for dirpath, dirnames, filenames in os.walk(safe_path, followlinks=False):
                dirnames[:] = sorted(
                    [d for d in dirnames if not _is_ignored_dir_name(d)],
                    key=_natural_sort_key,
                )
                for fname in sorted(
                    [f for f in filenames if not f.startswith(".")],
                    key=_natural_sort_key,
                ):
                    _add_file(os.path.join(dirpath, fname))
                    if len(collected) >= max_files:
                        return collected
    return collected


def _write_m3u8_playlist(tracks: List[Dict[str, Any]]) -> None:
    lines = ["#EXTM3U"]
    for t in tracks:
        lines.append(t["path"])
    with open(PLAYLIST_TMP_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


async def _launch_local_mpv(
    start_index: int = 0,
    crossfade_from: Optional[str] = None,
) -> None:
    global _local_process, _current_index, _is_paused, _last_played_at, _mock_position
    from app.routers import audio

    if not _queue:
        raise HTTPException(status_code=400, detail="재생할 음원 파일이 없습니다.")

    start_idx = max(0, min(start_index, len(_queue) - 1))
    _current_index = start_idx
    _is_paused = False
    _last_played_at = time.time()
    _mock_position = 0.0

    if IS_WINDOWS:
        _local_process = True  # type: ignore[assignment]
        return

    _write_m3u8_playlist(_queue)

    if crossfade_from != "linein":
        try:
            await audio.suspend_linein_for_digital(wait_idle=True)
        except Exception:
            pass

    mpv_muted = False
    try:
        mpv_cfg = audio.load_source_volumes().get("mpv", {})
        mpv_muted = bool(mpv_cfg.get("muted", False))
    except Exception:
        pass

    if crossfade_from:
        audio._current_crossfade_target = "local"

    initial_vol = 0 if crossfade_from else _local_volume
    cur_name = _queue[start_idx]["name"]
    mpv_args = [
        "mpv",
        "--no-video",
        "--idle=no",
        "--really-quiet",
        f"--volume={initial_vol}",
        f"--input-ipc-server={MPV_IPC_SOCKET}",
        f"--playlist-start={start_idx}",
        f"--title=mpv-local - {cur_name}",
    ]
    if mpv_muted:
        mpv_args.append("--mute=yes")
    if _shuffle_enabled:
        mpv_args.append("--shuffle")
    if _repeat_mode == "one":
        mpv_args.append("--loop-file=inf")
    elif _repeat_mode == "all":
        mpv_args.append("--loop-playlist=inf")
    mpv_args.append(f"--playlist={PLAYLIST_TMP_FILE}")

    _local_process = await asyncio.create_subprocess_exec(
        *mpv_args,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )

    for _ in range(25):
        if _local_process.returncode is not None:
            _local_process = None
            raise HTTPException(status_code=500, detail="로컬 음원 재생 엔진 구동에 실패했습니다.")
        if os.path.exists(MPV_IPC_SOCKET):
            break
        await asyncio.sleep(0.05)

    await asyncio.sleep(0.25)
    if _local_process.returncode is not None:
        _local_process = None
        raise HTTPException(status_code=500, detail="로컬 음원 재생 엔진 구동에 실패했습니다.")

    if crossfade_from:
        await audio.start_crossfade_switch(
            old_source=crossfade_from,
            new_source="local",
            fade_in_new=True,
            new_target_vol=_local_volume,
        )


def _walk_lsblk_usb(nodes: List[Dict[str, Any]], parent_usb: bool = False) -> List[Dict[str, Any]]:
    devices: List[Dict[str, Any]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        tran = str(node.get("tran") or "").lower()
        rm = bool(node.get("rm"))
        hotplug = bool(node.get("hotplug"))
        node_type = str(node.get("type") or "").lower()
        is_usb = parent_usb or (tran == "usb") or (node_type == "disk" and (rm or hotplug))

        children = node.get("children") or []
        fstype = str(node.get("fstype") or "").strip()
        mountpoint = str(node.get("mountpoint") or "").strip()
        name = str(node.get("name") or node.get("kname") or "").strip()

        if is_usb and fstype and node_type in ("part", "disk"):
            if mountpoint in ("/", "/boot", "/boot/firmware", "[SWAP]"):
                continue
            label = str(node.get("label") or "").strip() or name
            devices.append({
                "dev": name,
                "label": label,
                "fstype": fstype,
                "size": str(node.get("size") or ""),
                "mountpoint": mountpoint,
                "mounted": bool(mountpoint),
                "removable": True,
            })

        if children:
            devices.extend(_walk_lsblk_usb(children, parent_usb=is_usb))
    return devices


async def list_usb_devices() -> List[Dict[str, Any]]:
    devices: List[Dict[str, Any]] = []
    seen_mounts: set[str] = set()

    custom_env = os.environ.get("MUSIC_DASHBOARD_LOCAL_DIRS", "").strip()
    if custom_env:
        for idx, entry in enumerate(custom_env.split(os.pathsep)):
            entry = entry.strip()
            if entry and os.path.isdir(entry):
                real = os.path.realpath(entry)
                seen_mounts.add(real)
                devices.append({
                    "dev": f"dir{idx}",
                    "label": os.path.basename(real) or real,
                    "fstype": "local",
                    "size": "",
                    "mountpoint": real,
                    "mounted": True,
                    "removable": False,
                })

    if IS_WINDOWS:
        if not devices:
            home_music = os.path.expanduser("~/Music")
            mnt = home_music if os.path.isdir(home_music) else os.path.expanduser("~")
            devices.append({
                "dev": "sda1",
                "label": "USB Audio (Mock)",
                "fstype": "exfat",
                "size": "64G",
                "mountpoint": os.path.realpath(mnt),
                "mounted": True,
                "removable": True,
            })
        return devices

    code, stdout, _ = await run_cmd(
        ["lsblk", "-J", "-o", "NAME,KNAME,LABEL,FSTYPE,SIZE,MOUNTPOINT,TRAN,RM,HOTPLUG,TYPE"],
        timeout=5.0,
    )
    if code == 0 and stdout:
        try:
            parsed = json.loads(stdout)
            for dev in _walk_lsblk_usb(parsed.get("blockdevices", [])):
                if dev["mountpoint"]:
                    seen_mounts.add(os.path.realpath(dev["mountpoint"]))
                devices.append(dev)
        except Exception as e:
            logger.warning("Failed to parse lsblk output: %s", e)

    # Include any already-mounted folders under /media/musicbox or /mnt if lsblk didn't classify them as USB
    for base in DEFAULT_MOUNT_ROOTS:
        if not os.path.isdir(base):
            continue
        check_dirs = [base]
        try:
            for name in sorted(os.listdir(base)):
                sub = os.path.join(base, name)
                if os.path.isdir(sub):
                    check_dirs.append(sub)
                    if base == "/media":
                        for nested in sorted(os.listdir(sub)):
                            nsub = os.path.join(sub, nested)
                            if os.path.isdir(nsub):
                                check_dirs.append(nsub)
        except OSError:
            pass
        for cand in check_dirs:
            real_cand = os.path.realpath(cand)
            if real_cand in seen_mounts or real_cand in ("/media", "/media/musicbox", "/mnt", "/run/media"):
                continue
            try:
                if os.path.ismount(real_cand):
                    seen_mounts.add(real_cand)
                    devices.append({
                        "dev": os.path.basename(real_cand),
                        "label": os.path.basename(real_cand),
                        "fstype": "mounted",
                        "size": "",
                        "mountpoint": real_cand,
                        "mounted": True,
                        "removable": False,
                    })
            except OSError:
                pass

    return devices


@router.get("/devices")
async def get_local_devices():
    return {"devices": await list_usb_devices()}


@router.post("/mount")
async def mount_usb_device(req: UsbDeviceActionRequest):
    dev_name = req.dev.strip()
    if not DEV_NAME_RE.match(dev_name):
        raise HTTPException(status_code=400, detail="유효하지 않은 장치 이름입니다.")
    if IS_WINDOWS:
        return {"status": "ok", "devices": await list_usb_devices()}
    if not os.path.exists(USB_HELPER_PATH):
        raise HTTPException(
            status_code=500,
            detail="USB 마운트 헬퍼(/usr/local/sbin/music-dashboard-usb-mount)가 설치되지 않았습니다. install.sh를 다시 실행하세요.",
        )
    code, out, err = await run_cmd(["sudo", "-n", USB_HELPER_PATH, "mount", dev_name], timeout=15.0)
    if code != 0:
        raise HTTPException(status_code=500, detail=f"USB 마운트 실패: {err or out}")
    return {"status": "ok", "mountpoint": out.strip(), "devices": await list_usb_devices()}


async def _prune_queue_tracks(removed_root: Optional[str] = None) -> bool:
    """Remove queue entries whose files disappeared or belong to an unmounted root."""
    global _queue, _current_index, _is_paused
    if not _queue:
        return False

    norm_root = os.path.realpath(removed_root) if removed_root else None
    prev_cur_path = _queue[_current_index].get("path") if 0 <= _current_index < len(_queue) else None

    remaining: List[Dict[str, Any]] = []
    for track in _queue:
        t_path = track.get("path", "")
        if not t_path or not os.path.exists(t_path):
            continue
        if norm_root and _is_under_root(os.path.realpath(t_path), norm_root):
            continue
        remaining.append(track)

    if len(remaining) == len(_queue):
        return False

    cur_removed = prev_cur_path is not None and all(t.get("path") != prev_cur_path for t in remaining)
    _queue = remaining

    if not _queue:
        _current_index = -1
        if is_mpv_running():
            await stop_current_local()
        else:
            _is_paused = False
        return True

    if cur_removed:
        if is_mpv_running():
            await stop_current_local()
        _current_index = 0
    elif prev_cur_path is not None:
        _current_index = next((i for i, t in enumerate(_queue) if t.get("path") == prev_cur_path), 0)
        if not IS_WINDOWS:
            _write_m3u8_playlist(_queue)

    return True


@router.post("/unmount")
async def unmount_usb_device(req: UsbDeviceActionRequest):
    dev_name = req.dev.strip()
    if not DEV_NAME_RE.match(dev_name):
        raise HTTPException(status_code=400, detail="유효하지 않은 장치 이름입니다.")
    if IS_WINDOWS:
        return {"status": "ok", "devices": await list_usb_devices()}
    if not os.path.exists(USB_HELPER_PATH):
        raise HTTPException(
            status_code=500,
            detail="USB 마운트 헬퍼(/usr/local/sbin/music-dashboard-usb-mount)가 설치되지 않았습니다.",
        )

    devices = await list_usb_devices()
    target = next((d for d in devices if d.get("dev") == dev_name), None)
    mountpoint = os.path.realpath(target["mountpoint"]) if target and target.get("mountpoint") else None
    if mountpoint and is_mpv_running() and 0 <= _current_index < len(_queue):
        cur_path = _queue[_current_index].get("path", "")
        if _is_under_root(os.path.realpath(cur_path), mountpoint):
            await stop_current_local()

    code, out, err = await run_cmd(["sudo", "-n", USB_HELPER_PATH, "unmount", dev_name], timeout=15.0)
    if code != 0:
        raise HTTPException(status_code=500, detail=f"안전 제거(Unmount) 실패: {err or out}")
    await _prune_queue_tracks(removed_root=mountpoint)
    return {"status": "ok", "message": f"{dev_name} 장치를 안전하게 제거했습니다.", "devices": await list_usb_devices()}


@router.get("/browse")
async def browse_local_directory(path: Optional[str] = Query(default=None)):
    devices = await list_usb_devices()
    mounted_devices = [d for d in devices if d.get("mounted") and d.get("mountpoint")]

    if not path:
        if mounted_devices:
            path = mounted_devices[0]["mountpoint"]
        else:
            return {
                "path": "",
                "root": "",
                "parent": None,
                "breadcrumbs": [],
                "folders": [],
                "files": [],
            }

    safe_dir, matched_root = _resolve_safe_path(path)
    if not os.path.isdir(safe_dir):
        raise HTTPException(status_code=404, detail="폴더를 찾을 수 없습니다.")

    # Use deepest matching mounted device path as navigation root so users don't walk above their USB root
    nav_root = matched_root
    for d in mounted_devices:
        mp = os.path.realpath(d["mountpoint"])
        if _is_under_root(safe_dir, mp) and len(mp) >= len(nav_root):
            nav_root = mp

    parent = None
    if safe_dir != nav_root:
        cand_parent = os.path.dirname(safe_dir)
        if _is_under_root(cand_parent, nav_root):
            parent = cand_parent

    rel = os.path.relpath(safe_dir, nav_root)
    breadcrumbs = [{"name": os.path.basename(nav_root) or nav_root, "path": nav_root}]
    if rel != ".":
        acc = nav_root
        for part in rel.split(os.sep):
            acc = os.path.join(acc, part)
            breadcrumbs.append({"name": part, "path": acc})

    folders: List[Dict[str, Any]] = []
    files: List[Dict[str, Any]] = []
    try:
        entries = list(os.scandir(safe_dir))
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"폴더 조회 실패: {e}")

    entries.sort(key=lambda ent: _natural_sort_key(ent.name))
    for entry in entries:
        if entry.name.startswith("."):
            continue
        try:
            if entry.is_dir(follow_symlinks=False):
                if _is_ignored_dir_name(entry.name):
                    continue
                folders.append({
                    "name": entry.name,
                    "path": os.path.realpath(entry.path),
                })
            elif entry.is_file(follow_symlinks=False) and _is_audio_filename(entry.name):
                st = entry.stat(follow_symlinks=False)
                _, ext = os.path.splitext(entry.name)
                files.append({
                    "name": entry.name,
                    "path": os.path.realpath(entry.path),
                    "ext": ext.lstrip(".").upper(),
                    "size": st.st_size,
                    "size_label": _format_bytes(st.st_size),
                })
        except OSError:
            continue

    return {
        "path": safe_dir,
        "root": nav_root,
        "parent": parent,
        "breadcrumbs": breadcrumbs,
        "folders": folders,
        "files": files,
    }


@router.get("/status")
async def get_local_status():
    global _local_process, _is_paused, _local_volume, _current_index

    await _prune_queue_tracks()

    running = is_mpv_running()
    if not running and _local_process is not None:
        _local_process = None
        _is_paused = False

    position = _mock_position if (IS_WINDOWS and running) else 0.0
    duration = 180.0 if (IS_WINDOWS and running) else 0.0

    if running and not IS_WINDOWS:
        pos_res, dur_res, pause_res, vol_res, path_res, pl_pos_res = await asyncio.gather(
            send_mpv_command({"command": ["get_property", "time-pos"]}),
            send_mpv_command({"command": ["get_property", "duration"]}),
            send_mpv_command({"command": ["get_property", "pause"]}),
            send_mpv_command({"command": ["get_property", "volume"]}),
            send_mpv_command({"command": ["get_property", "path"]}),
            send_mpv_command({"command": ["get_property", "playlist-pos"]}),
        )
        position = float(pos_res.get("data") or 0.0)
        duration = float(dur_res.get("data") or 0.0)
        _is_paused = bool(pause_res.get("data", False))
        if vol_res.get("data") is not None:
            try:
                _local_volume = int(vol_res["data"])
            except (TypeError, ValueError):
                pass
        playing_path = path_res.get("data")
        if isinstance(playing_path, str) and playing_path:
            matched_idx = next((i for i, q in enumerate(_queue) if q["path"] == playing_path), None)
            if matched_idx is not None:
                _current_index = matched_idx
        elif isinstance(pl_pos_res.get("data"), int) and 0 <= pl_pos_res["data"] < len(_queue):
            _current_index = pl_pos_res["data"]

    cur_track = _queue[_current_index] if 0 <= _current_index < len(_queue) else None
    return {
        "is_playing": running,
        "is_paused": _is_paused if running else False,
        "current_index": _current_index if 0 <= _current_index < len(_queue) else -1,
        "current_track": cur_track,
        "position": position,
        "duration": duration,
        "volume": _local_volume,
        "shuffle": _shuffle_enabled,
        "repeat": _repeat_mode,
        "queue": _queue,
    }


@router.post("/play")
async def play_local_paths(req: LocalPlayRequest):
    global _queue, _current_index

    if not req.paths:
        raise HTTPException(status_code=400, detail="재생할 파일 또는 폴더를 선택해주세요.")

    mode = req.mode.strip().lower()
    if mode not in ("replace", "append"):
        raise HTTPException(status_code=400, detail="유효하지 않은 재생 모드입니다. (replace 또는 append)")

    tracks = collect_audio_files(req.paths)
    if not tracks:
        raise HTTPException(status_code=404, detail="선택한 경로에 재생 가능한 오디오 파일이 없습니다.")

    async with _play_lock:
        if mode == "append":
            existing_paths = {t["path"] for t in _queue}
            added = [t for t in tracks if t["path"] not in existing_paths]
            if not added:
                return {
                    "status": "ok",
                    "added_count": 0,
                    "queue_length": len(_queue),
                    "is_playing": is_mpv_running(),
                    "message": "이미 재생목록에 포함된 곡입니다.",
                }
            _queue.extend(added[: max(0, MAX_QUEUE_ADD - len(_queue))])
            if _current_index < 0 and _queue:
                _current_index = 0
            if is_mpv_running() and not IS_WINDOWS:
                _write_m3u8_playlist(_queue)
                for item in added:
                    await send_mpv_command({"command": ["loadfile", item["path"], "append"]})
            return {
                "status": "ok",
                "added_count": len(added),
                "queue_length": len(_queue),
                "is_playing": is_mpv_running(),
                "message": f"{len(added)}곡을 재생목록에 추가했습니다.",
            }
        else:
            _queue = tracks
            start_idx = max(0, min(req.start_index, len(_queue) - 1))

        from app.routers import audio
        auto_switch = audio.is_auto_switch_enabled()
        crossfade_from = (
            await audio.get_active_source_for_switch(exclude="local")
            if auto_switch else None
        )

        if crossfade_from != "youtube":
            try:
                from app.routers.youtube import stop_current_youtube
                await stop_current_youtube()
            except Exception:
                pass
        if crossfade_from != "radio":
            try:
                from app.routers.radio import stop_current_radio
                await stop_current_radio()
            except Exception:
                pass

        await stop_current_local()

        if auto_switch and crossfade_from:
            if not await audio._is_source_still_active(crossfade_from):
                crossfade_from = None

        await _launch_local_mpv(start_index=start_idx, crossfade_from=crossfade_from)
        return {
            "status": "ok",
            "added_count": len(tracks),
            "queue_length": len(_queue),
            "current_track": _queue[_current_index] if 0 <= _current_index < len(_queue) else None,
            "message": f"{len(_queue)}곡 재생을 시작합니다.",
        }


@router.post("/pause")
async def toggle_local_pause():
    global _is_paused
    if not is_mpv_running():
        raise HTTPException(status_code=400, detail="재생 중인 로컬 음악이 없습니다.")
    if IS_WINDOWS:
        _is_paused = not _is_paused
        return {"status": "ok", "is_paused": _is_paused}
    await send_mpv_command({"command": ["cycle", "pause"]})
    pause_res = await send_mpv_command({"command": ["get_property", "pause"]})
    _is_paused = bool(pause_res.get("data", not _is_paused))
    return {"status": "ok", "is_paused": _is_paused}


@router.post("/stop")
async def stop_local_playback():
    await stop_current_local()
    return {"status": "ok", "message": "로컬 음악 재생을 중지했습니다."}


@router.post("/next")
async def next_local_track():
    global _current_index, _last_played_at
    if not _queue:
        raise HTTPException(status_code=400, detail="재생목록이 비어 있습니다.")
    if not is_mpv_running():
        next_idx = (_current_index + 1) % len(_queue)
        await _launch_local_mpv(start_index=next_idx)
        return {"status": "ok", "current_index": _current_index, "current_track": _queue[_current_index]}
    if IS_WINDOWS:
        _current_index = (_current_index + 1) % len(_queue)
        _last_played_at = time.time()
        return {"status": "ok", "current_index": _current_index, "current_track": _queue[_current_index]}
    await send_mpv_command({"command": ["playlist-next", "force"]})
    await asyncio.sleep(0.15)
    st = await get_local_status()
    return {"status": "ok", "current_index": st["current_index"], "current_track": st["current_track"]}


@router.post("/prev")
async def prev_local_track():
    global _current_index, _last_played_at
    if not _queue:
        raise HTTPException(status_code=400, detail="재생목록이 비어 있습니다.")
    if not is_mpv_running():
        prev_idx = (_current_index - 1) % len(_queue)
        await _launch_local_mpv(start_index=prev_idx)
        return {"status": "ok", "current_index": _current_index, "current_track": _queue[_current_index]}
    if IS_WINDOWS:
        _current_index = (_current_index - 1) % len(_queue)
        _last_played_at = time.time()
        return {"status": "ok", "current_index": _current_index, "current_track": _queue[_current_index]}
    await send_mpv_command({"command": ["playlist-prev", "force"]})
    await asyncio.sleep(0.15)
    st = await get_local_status()
    return {"status": "ok", "current_index": st["current_index"], "current_track": st["current_track"]}


@router.post("/seek")
async def seek_local_track(req: LocalSeekRequest):
    global _mock_position
    pos = max(0.0, req.position)
    if IS_WINDOWS:
        _mock_position = pos
    else:
        await send_mpv_command({"command": ["seek", pos, "absolute"]})
    return {"status": "ok", "position": pos}


@router.post("/volume")
async def set_local_volume(req: LocalVolumeRequest):
    global _local_volume
    _local_volume = max(0, min(100, req.volume))
    if not IS_WINDOWS:
        await send_mpv_command({"command": ["set_property", "volume", _local_volume]})
    return {"status": "ok", "volume": _local_volume}


@router.post("/mode")
async def set_local_playback_mode(req: LocalModeRequest):
    global _shuffle_enabled, _repeat_mode
    if req.shuffle is not None:
        _shuffle_enabled = bool(req.shuffle)
        if is_mpv_running() and not IS_WINDOWS:
            if _shuffle_enabled:
                await send_mpv_command({"command": ["playlist-shuffle"]})
            else:
                await send_mpv_command({"command": ["playlist-unshuffle"]})
    if req.repeat is not None:
        mode = req.repeat.strip().lower()
        if mode not in ("off", "all", "one"):
            raise HTTPException(status_code=400, detail="반복 모드는 off, all, one 중 하나여야 합니다.")
        _repeat_mode = mode
        if is_mpv_running() and not IS_WINDOWS:
            if mode == "one":
                await send_mpv_command({"command": ["set_property", "loop-file", "inf"]})
                await send_mpv_command({"command": ["set_property", "loop-playlist", "no"]})
            elif mode == "all":
                await send_mpv_command({"command": ["set_property", "loop-file", "no"]})
                await send_mpv_command({"command": ["set_property", "loop-playlist", "inf"]})
            else:
                await send_mpv_command({"command": ["set_property", "loop-file", "no"]})
                await send_mpv_command({"command": ["set_property", "loop-playlist", "no"]})
    return {"status": "ok", "shuffle": _shuffle_enabled, "repeat": _repeat_mode}


@router.post("/queue/jump")
async def jump_local_queue(req: LocalQueueIndexRequest):
    global _current_index
    if not (0 <= req.index < len(_queue)):
        raise HTTPException(status_code=400, detail="재생목록 인덱스가 범위를 벗어났습니다.")

    target_path = _queue[req.index]["path"]
    if is_mpv_running():
        if not IS_WINDOWS:
            pl_res = await send_mpv_command({"command": ["get_property", "playlist"]})
            pl_items = pl_res.get("data")
            if isinstance(pl_items, list):
                mpv_idx = next(
                    (i for i, item in enumerate(pl_items) if isinstance(item, dict) and item.get("filename") == target_path),
                    req.index,
                )
            else:
                mpv_idx = req.index
            await send_mpv_command({"command": ["set_property", "playlist-pos", mpv_idx]})
        _current_index = req.index
        return {"status": "ok", "current_index": _current_index, "current_track": _queue[_current_index]}

    # Start playing from selected index when idle
    from app.routers import audio
    auto_switch = audio.is_auto_switch_enabled()
    crossfade_from = (
        await audio.get_active_source_for_switch(exclude="local")
        if auto_switch else None
    )
    if crossfade_from != "youtube":
        try:
            from app.routers.youtube import stop_current_youtube
            await stop_current_youtube()
        except Exception:
            pass
    if crossfade_from != "radio":
        try:
            from app.routers.radio import stop_current_radio
            await stop_current_radio()
        except Exception:
            pass
    await _launch_local_mpv(start_index=req.index, crossfade_from=crossfade_from)
    return {"status": "ok", "current_index": _current_index, "current_track": _queue[_current_index]}


@router.post("/queue/remove")
async def remove_local_queue_item(req: LocalQueueIndexRequest):
    global _current_index
    if not (0 <= req.index < len(_queue)):
        raise HTTPException(status_code=400, detail="재생목록 인덱스가 범위를 벗어났습니다.")

    removed = _queue.pop(req.index)
    if is_mpv_running() and not IS_WINDOWS:
        pl_res = await send_mpv_command({"command": ["get_property", "playlist"]})
        pl_items = pl_res.get("data")
        if isinstance(pl_items, list):
            mpv_idx = next(
                (i for i, item in enumerate(pl_items) if isinstance(item, dict) and item.get("filename") == removed["path"]),
                None,
            )
            if mpv_idx is not None:
                await send_mpv_command({"command": ["playlist-remove", mpv_idx]})
        _write_m3u8_playlist(_queue)

    if not _queue:
        _current_index = -1
        await stop_current_local()
    elif req.index < _current_index:
        _current_index -= 1
    elif req.index == _current_index:
        if _current_index >= len(_queue):
            _current_index = len(_queue) - 1

    return {"status": "ok", "queue": _queue, "current_index": _current_index}


@router.post("/queue/clear")
async def clear_local_queue():
    global _queue, _current_index
    await stop_current_local()
    _queue = []
    _current_index = -1
    return {"status": "ok", "queue": [], "current_index": -1}
