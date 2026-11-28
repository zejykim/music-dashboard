import hmac
import os
import re
import time
import uuid
import socket
import getpass
import psutil
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from typing import Dict, List, Optional
from app.utils.cmd import run_cmd, IS_WINDOWS
from app.utils.auth import (
    ADMIN_SESSION_TTL_SECONDS,
    check_rate_limit,
    clear_auth_failures,
    create_admin_session,
    get_client_ip,
    is_default_admin_password,
    record_auth_failure,
    require_admin_session,
    revoke_admin_token,
    revoke_all_admin_sessions,
    set_admin_password,
    validate_admin_token,
    verify_admin_password,
)
from app.utils.log import get_logger
from app.version import APP_VERSION

logger = get_logger("system")

router = APIRouter(prefix="/api/system", tags=["System"])

class SystemInfo(BaseModel):
    hostname: str
    os_name: str
    uptime: str
    cpu_percent: float
    cpu_temp: Optional[float] = None
    memory_total_mb: float
    memory_used_mb: float
    memory_percent: float
    disk_total_gb: float
    disk_used_gb: float
    disk_percent: float
    ip_addresses: Dict[str, str]
    ssh_active: bool = False
    ssh_enabled: bool = False
    mcp_enabled: bool = False
    mcp_port: int = 8100
    mcp_auth_enabled: bool = False
    admin_default_password: bool = True
    mdns_active: bool = False
    service_user: str = ""
    app_version: str = APP_VERSION


class LicenseItem(BaseModel):
    name: str
    license: str
    note: Optional[str] = None


class LicenseGroup(BaseModel):
    category: str
    items: List[LicenseItem]


class LicensesResponse(BaseModel):
    filename: str
    groups: List[LicenseGroup]
    full_text: str


OPEN_SOURCE_LICENSE_GROUPS: List[LicenseGroup] = [
    LicenseGroup(
        category="PYTHON 백엔드 · 스트리밍",
        items=[
            LicenseItem(name="fastapi", license="MIT", note=">=0.110.0"),
            LicenseItem(name="uvicorn", license="BSD-3-Clause", note="uvicorn[standard] >=0.28.0"),
            LicenseItem(name="pydantic", license="MIT", note=">=2.6.0"),
            LicenseItem(name="psutil", license="BSD-3-Clause", note=">=5.9.8"),
            LicenseItem(name="websockets", license="BSD-3-Clause", note=">=12.0"),
            LicenseItem(name="yt-dlp", license="Unlicense", note=">=2026.10.0"),
        ],
    ),
    LicenseGroup(
        category="프론트엔드 라이브러리 (CDN)",
        items=[
            LicenseItem(name="Vue.js", license="MIT", note="vue@3.5.13"),
            LicenseItem(name="Tailwind CSS", license="MIT", note="cdn.tailwindcss.com"),
            LicenseItem(name="Lucide Icons", license="ISC", note="lucide@0.469.0 · Feather (MIT) 포함"),
        ],
    ),
    LicenseGroup(
        category="연계 시스템 도구 (OS 패키지)",
        items=[
            LicenseItem(
                name="mpv",
                license="GPL-2.0-or-later / LGPL-2.1-or-later",
                note="유튜브·인터넷 라디오 오디오 재생 엔진 (별도 OS 프로세스 실행)",
            ),
            LicenseItem(
                name="nginx",
                license="BSD-2-Clause",
                note="선택적 HTTP/WebSocket 리버스 프록시",
            ),
            LicenseItem(
                name="swh-plugins",
                license="GPL-2.0-or-later",
                note="실시간 볼륨 노멀라이저 LADSPA 필터 플러그인 (별도 PipeWire 필터 체인 실행)",
            ),
        ],
    ),
]

def get_service_user() -> str:
    """현재 대시보드 프로세스를 실행 중인 시스템 사용자 계정명 반환"""
    try:
        user = getpass.getuser()
        if user:
            return user
    except Exception:
        pass
    return os.environ.get("USER") or os.environ.get("USERNAME") or "user"

class SshToggleRequest(BaseModel):
    enabled: bool
    password: str

def get_cpu_temp() -> Optional[float]:
    """라즈베리 파이 CPU 온도 측정"""
    if IS_WINDOWS:
        return 42.5

    # 1. /sys/class/thermal/thermal_zone0/temp
    try:
        temp_path = "/sys/class/thermal/thermal_zone0/temp"
        if os.path.exists(temp_path):
            with open(temp_path, "r") as f:
                temp_raw = f.read().strip()
                return round(float(temp_raw) / 1000.0, 1)
    except Exception:
        pass

    # 2. psutil sensors_temperatures fallback
    try:
        temps = psutil.sensors_temperatures()
        if temps:
            for name, entries in temps.items():
                if entries:
                    return round(entries[0].current, 1)
    except Exception:
        pass

    return None

def format_uptime(seconds: float) -> str:
    days = int(seconds // (24 * 3600))
    hours = int((seconds % (24 * 3600)) // 3600)
    minutes = int((seconds % 3600) // 60)
    if days > 0:
        return f"{days}일 {hours}시간 {minutes}분"
    return f"{hours}시간 {minutes}분"

@router.get("/info", response_model=SystemInfo)
async def get_system_info():
    hostname = _mock_hostname if (IS_WINDOWS and _mock_hostname) else socket.gethostname()
    
    # OS 정보
    os_name = "Linux (Raspberry Pi OS)"
    if not IS_WINDOWS and os.path.exists("/etc/os-release"):
        try:
            with open("/etc/os-release", "r") as f:
                for line in f:
                    if line.startswith("PRETTY_NAME="):
                        os_name = line.split("=", 1)[1].strip().strip('"')
                        break
        except Exception:
            pass

    # Uptime
    uptime_sec = time.time() - psutil.boot_time()
    uptime_str = format_uptime(uptime_sec)

    # CPU & RAM
    cpu_pct = psutil.cpu_percent(interval=None)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage("/")

    # IP 주소 수집
    ips: Dict[str, str] = {}
    try:
        net_if_addrs = psutil.net_if_addrs()
        for iface, addrs in net_if_addrs.items():
            for addr in addrs:
                if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                    ips[iface] = addr.address
    except Exception:
        pass

    # SSH 및 mDNS(avahi-daemon) 상태 확인
    ssh_active = False
    ssh_enabled = False
    mdns_active = False
    if IS_WINDOWS:
        ssh_active = _mock_ssh_state.get("active", True)
        ssh_enabled = _mock_ssh_state.get("enabled", True)
        mdns_active = True
    else:
        try:
            code_act, stdout_act, _ = await run_cmd(["systemctl", "is-active", "ssh"])
            ssh_active = (code_act == 0 and stdout_act.strip() == "active")
            code_enb, stdout_enb, _ = await run_cmd(["systemctl", "is-enabled", "ssh"])
            ssh_enabled = (code_enb == 0 and stdout_enb.strip() == "enabled")
            code_mdns, stdout_mdns, _ = await run_cmd(["systemctl", "is-active", "avahi-daemon"])
            mdns_active = (code_mdns == 0 and stdout_mdns.strip() == "active")
        except Exception:
            pass

    from app.routers.mcp import is_mcp_enabled, get_mcp_port, is_mcp_auth_enabled

    return SystemInfo(
        hostname=hostname,
        os_name=os_name,
        uptime=uptime_str,
        cpu_percent=cpu_pct,
        cpu_temp=get_cpu_temp(),
        memory_total_mb=round(mem.total / (1024 * 1024), 1),
        memory_used_mb=round(mem.used / (1024 * 1024), 1),
        memory_percent=mem.percent,
        disk_total_gb=round(disk.total / (1024 * 1024 * 1024), 1),
        disk_used_gb=round(disk.used / (1024 * 1024 * 1024), 1),
        disk_percent=disk.percent,
        ip_addresses=ips,
        ssh_active=ssh_active,
        ssh_enabled=ssh_enabled,
        mcp_enabled=is_mcp_enabled(),
        mcp_port=get_mcp_port(),
        mcp_auth_enabled=is_mcp_auth_enabled(),
        admin_default_password=is_default_admin_password(),
        mdns_active=mdns_active,
        service_user=get_service_user(),
        app_version=APP_VERSION,
    )


@router.get("/licenses", response_model=LicensesResponse)
async def get_open_source_licenses():
    """프로젝트에서 사용하는 오픈소스 라이선스 요약 및 원문(THIRD_PARTY_LICENSES.md) 반환"""
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    licenses_path = os.path.join(repo_root, "THIRD_PARTY_LICENSES.md")
    full_text = "THIRD_PARTY_LICENSES.md 파일을 찾을 수 없습니다."
    if os.path.exists(licenses_path):
        try:
            with open(licenses_path, "r", encoding="utf-8") as f:
                full_text = f.read()
        except Exception:
            pass
    return LicensesResponse(
        filename="THIRD_PARTY_LICENSES.md",
        groups=OPEN_SOURCE_LICENSE_GROUPS,
        full_text=full_text,
    )

_mock_ssh_state = {"active": True, "enabled": True}
_mock_hostname: Optional[str] = None
HOSTNAME_REGEX = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
HOSTNAME_HELPER_PATH = "/usr/local/sbin/music-dashboard-set-hostname"


class HostnameChangeRequest(BaseModel):
    hostname: str


def _build_updated_hosts_content(existing: str, old_hostname: str, new_hostname: str) -> str:
    """Update 127.0.1.1 entry in /etc/hosts cleanly without mangling comments or localhost."""
    lines = existing.splitlines(keepends=True)
    updated_lines: List[str] = []
    replaced = False
    old_lower = (old_hostname or "").strip().lower()

    for line in lines:
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            updated_lines.append(line)
            continue
        parts = stripped.split()
        if parts and parts[0] == "127.0.1.1":
            hosts = [h for h in parts[1:] if h.lower() != old_lower and h.lower() != new_hostname]
            new_line = f"127.0.1.1\t{new_hostname}"
            if hosts:
                new_line += " " + " ".join(hosts)
            updated_lines.append(new_line + "\n")
            replaced = True
        else:
            updated_lines.append(line)

    if not replaced:
        if updated_lines and not updated_lines[-1].endswith("\n"):
            updated_lines[-1] += "\n"
        updated_lines.append(f"127.0.1.1\t{new_hostname}\n")

    return "".join(updated_lines)

class AdminLoginRequest(BaseModel):
    password: str


class AdminPasswordChangeRequest(BaseModel):
    current_password: str
    new_password: str


@router.get("/admin/status")
async def get_admin_auth_status(request: Request):
    """Return current admin unlock status and whether default password is active."""
    token = request.headers.get("x-admin-token")
    return {
        "authenticated": validate_admin_token(token),
        "is_default_password": is_default_admin_password(),
    }


@router.post("/admin/login")
async def admin_login(req: AdminLoginRequest, request: Request):
    """Verify dashboard management password (default: 0000) and issue session token."""
    if not req.password:
        raise HTTPException(status_code=400, detail="관리자 암호를 입력해주세요.")

    client_ip = get_client_ip(request)
    check_rate_limit("admin", client_ip)

    if not verify_admin_password(req.password):
        await record_auth_failure("admin", client_ip)
        raise HTTPException(status_code=401, detail="관리자 암호가 일치하지 않습니다.")

    clear_auth_failures("admin", client_ip)
    token = create_admin_session()
    logger.info("Admin session unlocked ip=%s", client_ip)
    return {
        "status": "ok",
        "token": token,
        "is_default_password": is_default_admin_password(),
        "expires_in": int(ADMIN_SESSION_TTL_SECONDS),
    }


@router.post("/admin/logout")
async def admin_logout(request: Request):
    """Invalidate current admin session token."""
    revoke_admin_token(request.headers.get("x-admin-token"))
    return {"status": "ok"}


@router.post("/admin/password")
async def update_admin_password(
    req: AdminPasswordChangeRequest,
    request: Request,
    _token: str = Depends(require_admin_session),
):
    """Change dashboard management password (requires active session and current password)."""
    if not req.current_password:
        raise HTTPException(status_code=400, detail="현재 관리자 암호를 입력해주세요.")

    client_ip = get_client_ip(request)
    check_rate_limit("admin", client_ip)

    if not verify_admin_password(req.current_password):
        await record_auth_failure("admin", client_ip)
        raise HTTPException(status_code=401, detail="현재 관리자 암호가 일치하지 않습니다.")

    clear_auth_failures("admin", client_ip)
    try:
        set_admin_password(req.new_password.strip())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    revoke_all_admin_sessions()
    new_token = create_admin_session()
    logger.info("Admin password changed ip=%s", client_ip)
    return {
        "status": "ok",
        "token": new_token,
        "is_default_password": False,
        "message": "관리자 암호가 변경되었습니다.",
    }


async def verify_system_password(password: str, request: Optional[Request] = None) -> None:
    """Verify current Linux dashboard user's system password via sudo (with brute-force lockout)."""
    if not password:
        raise HTTPException(status_code=400, detail="비밀번호를 입력해주세요.")

    client_ip = get_client_ip(request)
    check_rate_limit("sudo", client_ip)

    if IS_WINDOWS:
        expected = os.environ.get("MUSIC_DASHBOARD_MOCK_PASSWORD", "")
        if expected and not hmac.compare_digest(password.encode("utf-8"), expected.encode("utf-8")):
            await record_auth_failure("sudo", client_ip)
            raise HTTPException(status_code=401, detail="비밀번호가 일치하지 않습니다.")
        clear_auth_failures("sudo", client_ip)
        return

    code, _, _ = await run_cmd(
        ["sudo", "-k", "-S", "true"],
        input_data=f"{password}\n",
    )
    if code != 0:
        await record_auth_failure("sudo", client_ip)
        raise HTTPException(status_code=401, detail="비밀번호가 일치하지 않습니다.")

    clear_auth_failures("sudo", client_ip)


@router.post("/ssh")
async def toggle_ssh(req: SshToggleRequest, request: Request):
    await verify_system_password(req.password, request)

    if IS_WINDOWS:
        _mock_ssh_state["active"] = req.enabled
        _mock_ssh_state["enabled"] = req.enabled
        return {
            "status": "ok",
            "message": f"SSH가 {'활성화' if req.enabled else '비활성화'}되었습니다. (Windows mock)",
            "ssh_active": req.enabled,
            "ssh_enabled": req.enabled
        }

    # 2. SSH 활성화 / 비활성화 실행
    action = "enable" if req.enabled else "disable"
    code, stdout, stderr = await run_cmd(
        ["sudo", "-S", "systemctl", action, "--now", "ssh"],
        input_data=f"{req.password}\n"
    )
    if code != 0:
        raise HTTPException(status_code=500, detail=f"SSH 상태 변경 실패: {stderr}")

    # 변경 후 상태 확인
    code_act, stdout_act, _ = await run_cmd(["systemctl", "is-active", "ssh"])
    is_active = (code_act == 0 and stdout_act.strip() == "active")
    code_enb, stdout_enb, _ = await run_cmd(["systemctl", "is-enabled", "ssh"])
    is_enabled = (code_enb == 0 and stdout_enb.strip() == "enabled")

    return {
        "status": "ok",
        "message": f"SSH가 {'활성화' if req.enabled else '비활성화'}되었습니다.",
        "ssh_active": is_active,
        "ssh_enabled": is_enabled
    }


@router.post("/hostname")
async def change_hostname(
    req: HostnameChangeRequest,
    _admin_token: str = Depends(require_admin_session),
):
    """Change system hostname, /etc/hosts, and mDNS/AirPlay/DLNA services via dashboard admin session."""
    global _mock_hostname
    new_hostname = req.hostname.strip().lower()
    if not new_hostname or not HOSTNAME_REGEX.match(new_hostname):
        raise HTTPException(
            status_code=400,
            detail="호스트 이름은 영문 소문자, 숫자, 하이픈(-)만 사용할 수 있으며 1~63자 이내(하이픈으로 시작·끝 불가)여야 합니다.",
        )

    old_hostname = _mock_hostname if (IS_WINDOWS and _mock_hostname) else socket.gethostname()
    if new_hostname == old_hostname.lower():
        raise HTTPException(status_code=400, detail="현재 호스트 이름과 동일합니다.")

    if IS_WINDOWS:
        _mock_hostname = new_hostname
        logger.info("Hostname changed (mock) from %s to %s", old_hostname, new_hostname)
        return {
            "status": "ok",
            "hostname": new_hostname,
            "restarted_services": [],
            "message": f"호스트 이름이 '{new_hostname}'(으)로 변경되었습니다. (Windows mock)",
        }

    if not os.path.exists(HOSTNAME_HELPER_PATH):
        raise HTTPException(
            status_code=500,
            detail="호스트 이름 변경 헬퍼(/usr/local/sbin/music-dashboard-set-hostname)가 설치되지 않았습니다. install.sh를 다시 실행하세요.",
        )

    code_hp, _, err_hp = await run_cmd(["sudo", "-n", HOSTNAME_HELPER_PATH, new_hostname])
    if code_hp != 0:
        raise HTTPException(status_code=500, detail=f"호스트 이름 변경 실패: {err_hp}")

    restarted_services: List[str] = []
    c_avahi, out_avahi, _ = await run_cmd(["systemctl", "is-active", "avahi-daemon"])
    if c_avahi == 0 and out_avahi.strip() == "active":
        restarted_services.append("avahi-daemon")

    for svc in ("shairport-sync.service", "gmediarender.service"):
        c_usr, out_usr, _ = await run_cmd(["systemctl", "--user", "is-active", svc])
        if c_usr == 0 and out_usr.strip() == "active":
            c_rst, _, _ = await run_cmd(["systemctl", "--user", "restart", svc])
            if c_rst == 0:
                restarted_services.append(svc)

    logger.info("Hostname changed from %s to %s", old_hostname, new_hostname)
    return {
        "status": "ok",
        "hostname": new_hostname,
        "restarted_services": restarted_services,
        "message": f"호스트 이름이 '{new_hostname}'(으)로 변경되었습니다.",
    }

@router.post("/reboot")
async def reboot_system(_admin_token: str = Depends(require_admin_session)):
    if IS_WINDOWS:
        return {"status": "ok", "message": "Windows mock: reboot triggered"}

    logger.info("System reboot requested by authenticated admin session")
    code, stdout, stderr = await run_cmd("sudo reboot")
    if code != 0:
        raise HTTPException(status_code=500, detail=f"재부팅 명령 실패: {stderr}")
    return {"status": "ok", "message": "재부팅을 시작합니다."}

@router.post("/shutdown")
async def shutdown_system(_admin_token: str = Depends(require_admin_session)):
    if IS_WINDOWS:
        return {"status": "ok", "message": "Windows mock: shutdown triggered"}

    logger.info("System shutdown requested by authenticated admin session")
    code, stdout, stderr = await run_cmd("sudo poweroff")
    if code != 0:
        raise HTTPException(status_code=500, detail=f"종료 명령 실패: {stderr}")
    return {"status": "ok", "message": "시스템을 종료합니다."}

