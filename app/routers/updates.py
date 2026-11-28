import asyncio
import os
import re
from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect, HTTPException
from pydantic import BaseModel
from typing import List, Optional
from app.utils.auth import require_admin_session, validate_admin_token
from app.utils.cmd import run_cmd, run_cmd_stream, IS_WINDOWS
from app.utils.log import get_logger

logger = get_logger("updates")

router = APIRouter(prefix="/api/updates", tags=["Updates"])
update_lock = asyncio.Lock()

class UpgradablePackage(BaseModel):
    name: str
    current_version: str
    candidate_version: str
    architecture: str

class UpdateStatusResponse(BaseModel):
    upgradable_count: int
    packages: List[UpgradablePackage]
    reboot_required: bool = False
    reboot_required_pkgs: List[str] = []


def _get_reboot_required() -> tuple[bool, List[str]]:
    """Debian/Ubuntu 계열에서 커널·주요 시스템 패키지 업데이트 후 재부팅 필요 여부 확인"""
    if IS_WINDOWS:
        return (False, [])

    flag_paths = ("/var/run/reboot-required", "/run/reboot-required")
    required = any(os.path.exists(p) for p in flag_paths)
    pkgs: List[str] = []
    for pkg_file in ("/var/run/reboot-required.pkgs", "/run/reboot-required.pkgs"):
        if os.path.exists(pkg_file):
            try:
                with open(pkg_file, "r", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        name = line.strip()
                        if name and name not in pkgs:
                            pkgs.append(name)
                break
            except Exception:
                pass
    return (required, pkgs)

@router.get("/status", response_model=UpdateStatusResponse)
async def get_update_status():
    if IS_WINDOWS:
        return UpdateStatusResponse(
            upgradable_count=3,
            packages=[
                UpgradablePackage(name="pipewire", current_version="0.3.65-3", candidate_version="0.3.65-4", architecture="arm64"),
                UpgradablePackage(name="wireplumber", current_version="0.4.13-1", candidate_version="0.4.13-2", architecture="arm64"),
                UpgradablePackage(name="curl", current_version="7.88.1-10+deb12u5", candidate_version="7.88.1-10+deb12u6", architecture="arm64"),
            ],
        )

    # apt list --upgradable 파싱
    code, stdout, stderr = await run_cmd("apt list --upgradable")
    packages: List[UpgradablePackage] = []

    if code == 0 and stdout:
        for line in stdout.splitlines():
            line_s = line.strip()
            if not line_s or line_s.startswith("Listing...") or line_s.startswith("목록..."):
                continue
            # Format: package_name/repo version_candidate arch [upgradable from: version_current]
            # e.g.: curl/stable 7.88.1-10+deb12u6 arm64 [upgradable from: 7.88.1-10+deb12u5]
            m = re.match(r"^([^/]+)/\S+\s+(\S+)\s+(\S+)\s+\[(?:upgradable from|업그레이드 가능 대상):\s*([^\]]+)\]", line_s)
            if m:
                packages.append(UpgradablePackage(
                    name=m.group(1),
                    candidate_version=m.group(2),
                    architecture=m.group(3),
                    current_version=m.group(4)
                ))

    reboot_req, reboot_pkgs = _get_reboot_required()

    return UpdateStatusResponse(
        upgradable_count=len(packages),
        packages=packages,
        reboot_required=reboot_req,
        reboot_required_pkgs=reboot_pkgs,
    )

@router.post("/check")
async def check_updates(_admin_token: str = Depends(require_admin_session)):
    """패키지 목록 갱신 (sudo apt-get update)"""
    if IS_WINDOWS:
        return {"status": "ok", "message": "Windows mock: apt update completed"}

    if update_lock.locked():
        raise HTTPException(status_code=409, detail="이미 다른 업데이트 작업이 진행 중입니다.")

    async with update_lock:
        code, stdout, stderr = await run_cmd("sudo apt-get update", timeout=120.0)
        if code != 0:
            raise HTTPException(status_code=500, detail=f"패키지 목록 갱신 실패: {stderr or stdout}")
        return {"status": "ok", "message": "패키지 목록 갱신 완료"}


# 실시간 터미널 업데이트 WebSocket
@router.websocket("/ws/run")
async def websocket_update_runner(websocket: WebSocket):
    await websocket.accept()

    try:
        data = await websocket.receive_json()
        if not validate_admin_token(data.get("token")):
            await websocket.send_json({
                "type": "error",
                "code": "auth_required",
                "message": "관리자 인증이 필요합니다. 다시 로그인 후 시도해주세요.",
            })
            await websocket.close()
            return

        action = data.get("action", "")

        if update_lock.locked():
            await websocket.send_json({"type": "error", "message": "이미 다른 업데이트 작업이 진행 중입니다. 잠시 후 다시 시도해주세요."})
            await websocket.close()
            return

        cmd = ""
        if action == "apt_update":
            cmd = "sudo apt-get update && apt list --upgradable 2>/dev/null"
        elif action in ("apt_upgrade", "apt_dist_upgrade"):
            # 의존성 추가/교체(kept back)가 필요한 패키지도 함께 업그레이드 (non-interactive)
            cmd = "sudo apt-get -y -o Dpkg::Options::=\"--force-confdef\" -o Dpkg::Options::=\"--force-confold\" dist-upgrade"
        elif action == "apt_autoremove":
            cmd = "sudo apt-get -y autoremove && sudo apt-get clean"
        else:
            await websocket.send_json({"type": "error", "message": f"지원하지 않는 동작입니다: {action}"})
            await websocket.close()
            return

        async with update_lock:
            await websocket.send_json({"type": "start", "action": action, "command": cmd})

            if IS_WINDOWS:
                # 윈도우 모의 테스트 스트리밍
                steps = [
                    f"Executing mock command: {cmd}",
                    "Reading package lists... Done",
                    "Building dependency tree... Done",
                    "Reading state information... Done",
                    "Calculating upgrade... Done",
                    "The following packages will be upgraded: pipewire wireplumber curl",
                    "3 upgraded, 0 newly installed, 0 to remove and 0 not upgraded.",
                    "Inst pipewire [0.3.65-3] (0.3.65-4 Raspberry Pi Foundation:bookworm [arm64])",
                    "Inst wireplumber [0.4.13-1] (0.4.13-2 Raspberry Pi Foundation:bookworm [arm64])",
                    "Setting up pipewire (0.3.65-4) ...",
                    "Setting up wireplumber (0.4.13-2) ...",
                    "Processing triggers for man-db ...",
                    "Update completed successfully! 🎉"
                ]
                for s in steps:
                    await websocket.send_json({"type": "log", "data": s + "\r\n"})
                    await asyncio.sleep(0.4)
                await websocket.send_json({"type": "done", "returncode": 0})
                await websocket.close()
                return

            # 리눅스 실제 실행 스트리밍
            result_holder = {"returncode": -1}
            async for line in run_cmd_stream(cmd, shell=True, result_holder=result_holder):
                await websocket.send_json({"type": "log", "data": line})

            reboot_req, reboot_pkgs = _get_reboot_required()
            await websocket.send_json({
                "type": "done",
                "returncode": result_holder["returncode"],
                "reboot_required": reboot_req,
                "reboot_required_pkgs": reboot_pkgs,
            })
            await websocket.close()

    except WebSocketDisconnect:
        pass
    except Exception as e:
        try:
            await websocket.send_json({"type": "error", "message": str(e)})
            await websocket.close()
        except Exception:
            pass

