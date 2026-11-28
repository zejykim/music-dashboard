import asyncio
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import List, Dict, Any, Optional
from app.utils.auth import require_admin_session
from app.utils.cmd import run_cmd, IS_WINDOWS
from app.utils.log import get_logger

logger = get_logger("services")

router = APIRouter(prefix="/api/services", tags=["Services"])

class ServiceInfo(BaseModel):
    id: str
    name: str
    description: str
    scope: str  # "user" | "system"
    active_state: str  # "active", "inactive", "failed", "unknown"
    sub_state: str  # "running", "dead", "exited", etc.
    enabled_state: str  # "enabled", "disabled", "static"

MANAGED_SERVICES: List[Dict[str, Any]] = [
    {
        "id": "shairport-sync.service",
        "name": "AirPlay 2 (Shairport-Sync)",
        "description": "Apple AirPlay 2 오디오 스트리밍 리시버",
        "scope": "user"
    },
    {
        "id": "nqptp.service",
        "name": "AirPlay 2 PTP (NQPTP)",
        "description": "AirPlay 2 타이밍 동기화 데몬",
        "scope": "system"
    },
    {
        "id": "gmediarender.service",
        "name": "DLNA / UPnP (GMediaRender)",
        "description": "UPnP / DLNA 오디오 렌더러",
        "scope": "user"
    },
    {
        "id": "bluealsa-pipewire.service",
        "name": "Bluetooth Loopback (BlueALSA to PipeWire)",
        "description": "블루투스 오디오를 PipeWire로 전달",
        "scope": "user",
        "optional": True
    },
    {
        "id": "bluealsa.service",
        "name": "BlueALSA (A2DP Sink)",
        "description": "블루투스 오디오 ALSA 백엔드",
        "scope": "system",
        "optional": True
    },
    {
        "id": "bt-agent.service",
        "name": "Bluetooth Auth Agent (bt-agent)",
        "description": "블루투스 무인 페어링 자동 승인 에이전트",
        "scope": "system",
        "optional": True
    },
    {
        "id": "bluetooth.service",
        "name": "Bluetooth Daemon (BlueZ)",
        "description": "리눅스 블루투스 코어 서비스",
        "scope": "system"
    },
    {
        "id": "pipewire.service",
        "name": "PipeWire Audio Server",
        "description": "오디오 엔진 핵심 코어",
        "scope": "user"
    },
    {
        "id": "wireplumber.service",
        "name": "WirePlumber Session Manager",
        "description": "오디오 라우팅 및 세션 관리자",
        "scope": "user"
    },
    {
        "id": "mono-audio.service",
        "name": "Mono Downmix Audio",
        "description": "PipeWire 모노 다운믹스 가상 싱크",
        "scope": "user"
    },
    {
        "id": "normalizer-audio.service",
        "name": "Volume Normalizer Audio",
        "description": "PipeWire 실시간 볼륨 노멀라이저 가상 싱크",
        "scope": "user",
        "optional": True
    },
    {
        "id": "pipewire_patchbay.service",
        "name": "PipeWire Loopback (Line-In)",
        "description": "외부 오디오 입력을 출력으로 직접 연결",
        "scope": "user",
        "optional": True
    }
]

@router.get("", response_model=List[ServiceInfo])
async def list_services():
    if IS_WINDOWS:
        return [
            ServiceInfo(
                id=s["id"],
                name=s["name"],
                description=s["description"],
                scope=s["scope"],
                active_state="active",
                sub_state="running",
                enabled_state="enabled"
            )
            for s in MANAGED_SERVICES
            if not s.get("optional")
        ]

    async def fetch_service_info(s: Dict[str, Any]) -> Optional[ServiceInfo]:
        svc_id = s["id"]
        scope = s["scope"]
        user_flag = "--user" if scope == "user" else ""

        cmd_show = f"systemctl {user_flag} show {svc_id} --property=LoadState,ActiveState,SubState,UnitFileState".strip()
        _, out_show, _ = await run_cmd(cmd_show)
        load_state = "unknown"
        active_state = "unknown"
        sub_state = "unknown"
        enabled_state = "unknown"

        for line in out_show.splitlines():
            if line.startswith("LoadState="):
                load_state = line.split("=", 1)[1].strip() or "unknown"
            elif line.startswith("ActiveState="):
                active_state = line.split("=", 1)[1].strip() or "unknown"
            elif line.startswith("SubState="):
                sub_state = line.split("=", 1)[1].strip() or "unknown"
            elif line.startswith("UnitFileState="):
                enabled_state = line.split("=", 1)[1].strip() or "unknown"

        if s.get("optional") and load_state == "not-found":
            return None

        return ServiceInfo(
            id=svc_id,
            name=s["name"],
            description=s["description"],
            scope=scope,
            active_state=active_state,
            sub_state=sub_state,
            enabled_state=enabled_state
        )

    results = await asyncio.gather(*(fetch_service_info(s) for s in MANAGED_SERVICES))
    return [item for item in results if item is not None]

@router.post("/{service_id}/{action}")
async def control_service(
    service_id: str,
    action: str,
    _admin_token: str = Depends(require_admin_session),
):
    if action not in ["start", "stop", "restart", "enable", "disable"]:
        raise HTTPException(status_code=400, detail="유효하지 않은 동작입니다.")

    matched = next((s for s in MANAGED_SERVICES if s["id"] == service_id), None)
    if not matched:
        raise HTTPException(status_code=404, detail="관리 대상 서비스가 아닙니다.")

    if IS_WINDOWS:
        return {"status": "ok", "service": service_id, "action": action}

    scope = matched["scope"]
    if scope == "user":
        cmd = f"systemctl --user {action} {service_id}"
    else:
        # system scope 서비스는 sudo 필요
        cmd = f"sudo systemctl {action} {service_id}"

    code, stdout, stderr = await run_cmd(cmd)
    if code != 0:
        raise HTTPException(status_code=500, detail=f"서비스 제어 실패 ({action} {service_id}): {stderr}")

    if service_id == "pipewire_patchbay.service":
        from app.routers.audio import notify_linein_manual_control
        notify_linein_manual_control(action)

    return {"status": "ok", "service": service_id, "action": action, "output": stdout}

