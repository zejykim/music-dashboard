import asyncio
import os
import re
import shutil
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, field_validator
from typing import List, Optional
from app.utils.cmd import run_cmd, IS_WINDOWS

router = APIRouter(prefix="/api/bluetooth", tags=["Bluetooth"])

ANSI_REGEX = re.compile(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')
MAC_REGEX = re.compile(r'^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$')
BLUEZ_NODE_MAC_REGEX = re.compile(
    r"bluez_(?:card|input|output|source)[._]([0-9A-Fa-f]{2}(?:[_:][0-9A-Fa-f]{2}){5})",
    re.IGNORECASE,
)
DISCOVERABLE_TIMEOUT_SECONDS = 120


def _has_cmd(cmd_name: str) -> bool:
    """PATH 및 표준 sbin 경로에서 시스템 명령 존재 여부 확인"""
    if shutil.which(cmd_name):
        return True
    for prefix in ("/usr/bin", "/usr/sbin", "/bin", "/sbin"):
        if os.path.exists(os.path.join(prefix, cmd_name)):
            return True
    return False


async def _get_active_bt_audio_macs() -> tuple[bool, set[str]]:
    """BlueALSA 또는 PipeWire/PulseAudio 네이티브 블루투스 오디오 연결 MAC 목록 조회"""
    code_pcm, pcm_out, _ = await run_cmd("bluealsa-cli list-pcms", timeout=2.0)
    if code_pcm == 0:
        active_macs = set()
        if pcm_out:
            for m_dev in re.finditer(r"dev_([0-9A-Fa-f_]{17})", pcm_out):
                active_macs.add(m_dev.group(1).replace("_", ":").upper())
        return (True, active_macs)

    # BlueALSA가 없는 환경(PipeWire/WirePlumber 네이티브 BlueZ 등)에서는 pactl로 오디오 노드 조회
    results = await asyncio.gather(
        run_cmd("pactl list short cards", timeout=2.0),
        run_cmd("pactl list short sources", timeout=2.0),
        run_cmd("pactl list short sinks", timeout=2.0),
    )
    has_audio_backend = any(code == 0 for code, _, _ in results)
    active_macs = set()
    for code, out, _ in results:
        if code == 0 and out:
            for m_dev in BLUEZ_NODE_MAC_REGEX.finditer(out):
                active_macs.add(m_dev.group(1).replace("_", ":").upper())
    return (has_audio_backend, active_macs)


async def _get_device_flags(mac: str) -> dict:
    """bluetoothctl info 결과를 파싱해 실제 Paired/Connected/Trusted/프로필 상태 반환"""
    c_info, info_out, _ = await run_cmd(f"bluetoothctl info {mac}", timeout=3.0)
    clean_info = ANSI_REGEX.sub('', info_out or '')
    exists = (c_info == 0 and bool(clean_info) and "not available" not in clean_info.lower())
    return {
        "exists": exists,
        "clean_info": clean_info,
        "paired": bool(re.search(r"Paired:\s*yes", clean_info, re.IGNORECASE)),
        "trusted": bool(re.search(r"Trusted:\s*yes", clean_info, re.IGNORECASE)),
        "connected": bool(re.search(r"Connected:\s*yes", clean_info, re.IGNORECASE)),
        "has_audio_profile": bool(re.search(r"UUID:\s*(?:Audio|Advanced Audio|A/V Remote)", clean_info, re.IGNORECASE)),
    }

class BluetoothDevice(BaseModel):
    mac: str
    name: str
    connected: bool = False
    paired: bool = False
    trusted: bool = False

class BluetoothStatus(BaseModel):
    powered: bool
    discoverable: bool
    pairable: bool
    name: str
    devices: List[BluetoothDevice] = []

class DiscoverableRequest(BaseModel):
    enabled: bool

class ScanRequest(BaseModel):
    enabled: bool

class DeviceActionRequest(BaseModel):
    mac: str

    @field_validator("mac")
    @classmethod
    def validate_mac(cls, v: str) -> str:
        v_clean = v.strip().upper()
        if not MAC_REGEX.match(v_clean):
            raise ValueError("유효하지 않은 블루투스 MAC 주소 형식입니다.")
        return v_clean

@router.get("/status", response_model=BluetoothStatus)
async def get_bluetooth_status():
    if IS_WINDOWS:
        return BluetoothStatus(
            powered=True,
            discoverable=True,
            pairable=True,
            name="MusicBox",
            devices=[
                BluetoothDevice(mac="AA:BB:CC:DD:EE:01", name="iPhone 15 Pro", connected=True, paired=True, trusted=True),
                BluetoothDevice(mac="AA:BB:CC:DD:EE:02", name="Galaxy S24", connected=False, paired=True, trusted=True),
            ]
        )

    # 1. bluetoothctl show
    code, show_out, _ = await run_cmd("bluetoothctl show")
    powered = False
    discoverable = False
    pairable = False
    bt_name = "MusicBox"

    if code == 0 and show_out:
        clean_show = ANSI_REGEX.sub('', show_out)
        powered = bool(re.search(r"Powered:\s*yes", clean_show, re.IGNORECASE))
        discoverable = bool(re.search(r"Discoverable:\s*yes", clean_show, re.IGNORECASE))
        pairable = bool(re.search(r"Pairable:\s*yes", clean_show, re.IGNORECASE))

        m_name = re.search(r"(?:Alias|Name):\s*(.+)", clean_show)
        if m_name:
            bt_name = m_name.group(1).strip()

    # 2. 활성 오디오 엔드포인트(BlueALSA PCM 또는 PipeWire/PulseAudio bluez_* 노드) 조회
    has_audio_backend, active_audio_macs = await _get_active_bt_audio_macs()
    has_l2ping = _has_cmd("l2ping")
    has_hcitool = _has_cmd("hcitool")

    # 3. bluetoothctl devices 및 paired-devices 조회
    # BlueZ 버전에 따라 paired-devices가 비어있거나 지원되지 않을 수 있으므로 devices와 paired-devices를 모두 병합
    devices_raw_map = {}  # mac: name

    for cmd_to_run in ["bluetoothctl devices", "bluetoothctl devices Paired", "bluetoothctl paired-devices"]:
        code_dev, dev_out, _ = await run_cmd(cmd_to_run)
        if code_dev == 0 and dev_out:
            for line in dev_out.splitlines():
                clean_line = ANSI_REGEX.sub('', line).strip()
                if not clean_line:
                    continue
                # Device XX:XX:XX:XX:XX:XX DeviceName
                m = re.search(r"Device\s+([0-9A-Fa-f:]{17})(?:\s+(.*))?", clean_line)
                if m:
                    mac = m.group(1).upper()
                    name = (m.group(2) or "").strip()
                    if mac not in devices_raw_map or (not devices_raw_map[mac] and name):
                        devices_raw_map[mac] = name

    async def fetch_device_detail(mac: str, fallback_name: str) -> BluetoothDevice:
        c_info, info_out, _ = await run_cmd(f"bluetoothctl info {mac}", timeout=3.0)
        clean_info = ANSI_REGEX.sub('', info_out) if (c_info == 0 and info_out) else ""

        raw_connected = bool(re.search(r"Connected:\s*yes", clean_info, re.IGNORECASE))
        is_paired = bool(re.search(r"Paired:\s*yes", clean_info, re.IGNORECASE))
        is_trusted = bool(re.search(r"Trusted:\s*yes", clean_info, re.IGNORECASE))

        # 페어링된 기기가 Trusted가 아니면 자동 trust 처리 (무인 오디오 서버에서 A2DP 인증 거부 방지)
        if is_paired and not is_trusted:
            asyncio.create_task(run_cmd(f"bluetoothctl trust {mac}", timeout=3.0))
            is_trusted = True

        # 연결 상태 정밀 판별:
        # 블루투스 오디오 기기는 BlueALSA PCM 또는 PipeWire/PulseAudio 오디오 노드가 열려 있어야 연결로 판정.
        # BlueZ에서 프로필 거부/비정상 종료로 인해 하드웨어 ACL 링크만 남아 있는 좀비 연결은 연결됨으로 표시하지 않음.
        has_audio_profile = bool(re.search(r"UUID:\s*(?:Audio|Advanced Audio|A/V Remote)", clean_info, re.IGNORECASE))
        if has_audio_backend and has_audio_profile:
            is_connected = (mac in active_audio_macs)
            if raw_connected and not is_connected:
                if has_l2ping:
                    code_ping, _, _ = await run_cmd(f"sudo l2ping -c 1 -t 1 {mac}", timeout=2.0)
                    if code_ping != 0 or not is_paired:
                        if has_hcitool:
                            asyncio.create_task(run_cmd(f"sudo hcitool dc {mac}", timeout=2.0))
                        asyncio.create_task(run_cmd(f"bluetoothctl disconnect {mac}", timeout=2.0))
        else:
            is_connected = raw_connected and is_paired

        # 기기 이름: info의 Alias 또는 Name 우선, 없으면 fallback_name, 최후엔 mac
        m_alias = re.search(r"Alias:\s*(.+)", clean_info)
        m_name = re.search(r"Name:\s*(.+)", clean_info)
        dev_name = ""
        if m_alias and m_alias.group(1).strip():
            dev_name = m_alias.group(1).strip()
        elif m_name and m_name.group(1).strip():
            dev_name = m_name.group(1).strip()
        elif fallback_name:
            dev_name = fallback_name
        else:
            dev_name = mac

        return BluetoothDevice(
            mac=mac,
            name=dev_name,
            connected=is_connected,
            paired=is_paired,
            trusted=is_trusted
        )

    devices = list(await asyncio.gather(
        *(fetch_device_detail(mac, fallback_name) for mac, fallback_name in devices_raw_map.items())
    ))

    return BluetoothStatus(
        powered=powered,
        discoverable=discoverable,
        pairable=pairable,
        name=bt_name,
        devices=devices
    )

async def _ensure_bluetooth_powered() -> None:
    """컨트롤러가 Powered: no 상태이면 자동으로 전원 켜기"""
    if IS_WINDOWS:
        return
    code, show_out, _ = await run_cmd("bluetoothctl show", timeout=3.0)
    clean_show = ANSI_REGEX.sub('', show_out or '')
    if code == 0 and re.search(r"Powered:\s*yes", clean_show, re.IGNORECASE):
        return
    await run_cmd("bluetoothctl power on", timeout=5.0)


@router.post("/discoverable")
async def set_discoverable(req: DiscoverableRequest):
    if IS_WINDOWS:
        return {
            "status": "ok",
            "discoverable": req.enabled,
            "pairable": req.enabled,
            "timeout": DISCOVERABLE_TIMEOUT_SECONDS if req.enabled else 0,
        }

    await _ensure_bluetooth_powered()
    if req.enabled:
        await run_cmd(
            f"busctl set-property org.bluez /org/bluez/hci0 org.bluez.Adapter1 PairableTimeout u {DISCOVERABLE_TIMEOUT_SECONDS}",
            timeout=3.0,
        )
        code_p, _, err_p = await run_cmd("bluetoothctl pairable on", timeout=3.0)
        await run_cmd(f"bluetoothctl discoverable-timeout {DISCOVERABLE_TIMEOUT_SECONDS}", timeout=3.0)
        code_d, _, err_d = await run_cmd("bluetoothctl discoverable on", timeout=3.0)
        if code_d != 0 or code_p != 0:
            raise HTTPException(status_code=500, detail=f"페어링 검색 허용 활성화 실패: {err_d or err_p}")
    else:
        code_d, _, err_d = await run_cmd("bluetoothctl discoverable off", timeout=3.0)
        await run_cmd("bluetoothctl pairable off", timeout=3.0)
        if code_d != 0:
            raise HTTPException(status_code=500, detail=f"페어링 모드 해제 실패: {err_d}")

    return {
        "status": "ok",
        "discoverable": req.enabled,
        "pairable": req.enabled,
        "timeout": DISCOVERABLE_TIMEOUT_SECONDS if req.enabled else 0,
    }

@router.post("/pairable")
async def set_pairable(req: DiscoverableRequest):
    if IS_WINDOWS:
        return {"status": "ok", "pairable": req.enabled}

    await _ensure_bluetooth_powered()
    arg = "on" if req.enabled else "off"
    code, stdout, stderr = await run_cmd(f"bluetoothctl pairable {arg}")
    if code != 0:
        raise HTTPException(status_code=500, detail=f"Pairable 모드 변경 실패: {stderr}")
    return {"status": "ok", "pairable": req.enabled}

@router.post("/connect")
async def connect_device(req: DeviceActionRequest):
    if IS_WINDOWS:
        return {"status": "ok", "mac": req.mac}

    await _ensure_bluetooth_powered()
    code, stdout, stderr = await run_cmd(f"bluetoothctl connect {req.mac}", timeout=15.0)
    clean_out = ANSI_REGEX.sub('', stdout or '').strip()
    clean_err = ANSI_REGEX.sub('', stderr or '').strip()
    combined = f"{clean_out} {clean_err}".strip()

    if "Protocol not available" in combined:
        raise HTTPException(
            status_code=500,
            detail="블루투스 오디오 프로필(A2DP Sink)을 사용할 수 없습니다. PipeWire/WirePlumber 블루투스 설정을 확인하세요.",
        )
    if code != 0 or "Failed to connect" in combined:
        if "br-connection-page-timeout" in combined:
            detail = "기기 연결 실패 (응답 시간 초과 — 대상 기기의 전원과 블루투스 상태를 확인하세요)"
        else:
            detail = f"기기 연결 실패: {clean_out or clean_err}"
        raise HTTPException(status_code=500, detail=detail)

    await asyncio.sleep(0.8)
    flags = await _get_device_flags(req.mac)
    if not flags["connected"]:
        raise HTTPException(
            status_code=500,
            detail="기기 연결이 유지되지 않았습니다. 상대 기기(PC/스마트폰)의 블루투스 설정에서 다시 연결해보세요.",
        )

    has_audio_backend, active_audio_macs = await _get_active_bt_audio_macs()
    if has_audio_backend and flags["has_audio_profile"] and req.mac not in active_audio_macs:
        raise HTTPException(
            status_code=500,
            detail="블루투스 오디오 프로필(A2DP) 연결이 성립되지 않았습니다. 상대 기기에서 오디오 출력 장치로 연결해주세요.",
        )

    return {"status": "ok", "mac": req.mac}

@router.post("/disconnect")
async def disconnect_device(req: DeviceActionRequest):
    if IS_WINDOWS:
        return {"status": "ok", "mac": req.mac}

    code, stdout, stderr = await run_cmd(f"bluetoothctl disconnect {req.mac}", timeout=10.0)
    # 컨트롤러 레벨의 잔여 좀비 ACL 링크 강제 정리
    if _has_cmd("hcitool"):
        await run_cmd(f"sudo hcitool dc {req.mac}", timeout=3.0)
    if code != 0 and "Successful" not in stdout and "not connected" not in (stdout or stderr).lower():
        raise HTTPException(status_code=500, detail=f"연결 해제 실패: {stderr or stdout}")
    return {"status": "ok", "mac": req.mac}

@router.post("/remove")
async def remove_device(req: DeviceActionRequest):
    if IS_WINDOWS:
        return {"status": "ok", "mac": req.mac}

    # 잔여 ACL 링크 정리 후 기기 언페어/삭제
    if _has_cmd("hcitool"):
        await run_cmd(f"sudo hcitool dc {req.mac}", timeout=3.0)
    code, stdout, stderr = await run_cmd(f"bluetoothctl remove {req.mac}")
    if code != 0:
        raise HTTPException(status_code=500, detail=f"기기 삭제 실패: {stderr}")
    return {"status": "ok", "mac": req.mac}

@router.post("/scan")
async def scan_devices():
    """
    음악 서버에서 주변 블루투스 기기(스마트폰 등)를 능동적으로 스캔하여 목록을 반환
    """
    if IS_WINDOWS:
        import asyncio
        await asyncio.sleep(1.5)
        return {
            "devices": [
                {"mac": "12:34:56:78:9A:BC", "name": "Galaxy S24 Ultra"},
                {"mac": "AA:BB:CC:11:22:33", "name": "iPhone 16 Pro"},
                {"mac": "98:76:54:32:10:FE", "name": "iPad Pro 11"},
            ]
        }

    await _ensure_bluetooth_powered()
    # 1. 주변 기기 스캔 실행 (약 7초)
    await run_cmd("bluetoothctl --timeout 7 scan on", timeout=12.0)

    # 2. 이미 등록/페어링된 기기 목록 확인 (BlueZ 5.82+ `devices Paired` 우선, 구버전 `paired-devices` 폴백)
    paired_macs = set()
    for paired_cmd in ["bluetoothctl devices Paired", "bluetoothctl paired-devices"]:
        code_paired, paired_out, _ = await run_cmd(paired_cmd)
        if code_paired == 0 and paired_out:
            for line in paired_out.splitlines():
                clean_line = ANSI_REGEX.sub('', line).strip()
                m = re.search(r"Device\s+([0-9A-Fa-f:]{17})", clean_line)
                if m:
                    paired_macs.add(m.group(1).upper())
            break

    # 3. 발견된 전체 디바이스 목록 조회
    code_dev, dev_out, _ = await run_cmd("bluetoothctl devices")
    scanned_devices = []
    seen_macs = set()

    if code_dev == 0 and dev_out:
        for line in dev_out.splitlines():
            clean_line = ANSI_REGEX.sub('', line).strip()
            if not clean_line:
                continue
            m = re.search(r"Device\s+([0-9A-Fa-f:]{17})(?:\s+(.*))?", clean_line)
            if m:
                mac = m.group(1).upper()
                name = (m.group(2) or "").strip()

                # 이미 페어링된 기기는 스캔 결과에서 제외 (상단 등록 기기 목록에 표시됨)
                if mac in paired_macs or mac in seen_macs:
                    continue
                seen_macs.add(mac)

                # 기기 이름이 비어있으면 info에서 이름 확인
                if not name or name == mac:
                    c_info, info_out, _ = await run_cmd(f"bluetoothctl info {mac}", timeout=2.0)
                    if c_info == 0 and info_out:
                        clean_info = ANSI_REGEX.sub('', info_out)
                        m_alias = re.search(r"(?:Alias|Name):\s*(.+)", clean_info)
                        if m_alias:
                            name = m_alias.group(1).strip()

                scanned_devices.append({
                    "mac": mac,
                    "name": name or mac
                })

    return {"devices": scanned_devices}

@router.post("/pair")
async def pair_and_connect_device(req: DeviceActionRequest):
    """
    음악 서버에서 선택한 상대 기기에 능동적으로 페어링 및 연결 요청 전송
    """
    if IS_WINDOWS:
        return {"status": "connected", "mac": req.mac}

    await _ensure_bluetooth_powered()
    await run_cmd("bluetoothctl pairable on", timeout=3.0)

    # 1. pair 시도 (스마트폰/PC에 '페어링 요청' 팝업 발생)
    p_code, p_out, p_err = await run_cmd(f"bluetoothctl pair {req.mac}", timeout=25.0)
    clean_p_out = ANSI_REGEX.sub('', p_out or '').strip()
    clean_p_err = ANSI_REGEX.sub('', p_err or '').strip()

    flags = await _get_device_flags(req.mac)
    if not flags["paired"]:
        err_msg = clean_p_out or clean_p_err or "Paired 상태 확인 실패"
        raise HTTPException(
            status_code=500,
            detail=f"페어링 실패 (상대 기기에서 페어링 요청 승인 또는 페어링 대기 상태를 확인하세요): {err_msg}",
        )

    # 2. trust 등록 (이후 자동 연결 지원)
    await run_cmd(f"bluetoothctl trust {req.mac}", timeout=5.0)

    # 3. connect 시도 (오디오 스트림 연결)
    c_code, c_out, c_err = await run_cmd(f"bluetoothctl connect {req.mac}", timeout=15.0)
    clean_c_out = ANSI_REGEX.sub('', c_out or '').strip()
    clean_c_err = ANSI_REGEX.sub('', c_err or '').strip()
    combined_c = f"{clean_c_out} {clean_c_err}".strip()

    await asyncio.sleep(0.8)
    flags = await _get_device_flags(req.mac)
    has_audio_backend, active_audio_macs = await _get_active_bt_audio_macs()
    truly_connected = flags["connected"] and (
        not (has_audio_backend and flags["has_audio_profile"]) or (req.mac in active_audio_macs)
    )

    if not truly_connected or c_code != 0 or "Failed to connect" in combined_c:
        return {
            "status": "paired",
            "mac": req.mac,
            "message": "페어링은 완료되었으나 오디오 연결이 완료되지 않았습니다. 상대 기기(PC/스마트폰)의 블루투스 설정에서 이 서버를 선택해 연결해보세요.",
        }

    return {"status": "connected", "mac": req.mac}

