#!/bin/bash
# ==============================================================================
# Music Server Web GUI Dashboard Uninstaller
# (dedicated / shared 모드 공용 정리 스크립트)
# ==============================================================================

set -e
export PATH="$HOME/.local/bin:$PATH:/usr/sbin:/sbin"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

ASSUME_YES=0
PURGE_CONFIG=0
REMOVE_YTDLP=0
KEEP_NGINX=0
INSTALL_DIR="${INSTALL_DIR:-}"

while [ $# -gt 0 ]; do
    case "$1" in
        -y|--yes)
            ASSUME_YES=1
            shift
            ;;
        --purge-config)
            PURGE_CONFIG=1
            shift
            ;;
        --remove-ytdlp)
            REMOVE_YTDLP=1
            shift
            ;;
        --keep-nginx)
            KEEP_NGINX=1
            shift
            ;;
        --install-dir)
            if [ -z "${2:-}" ]; then
                echo "❌ --install-dir 옵션에는 설치 경로가 필요합니다." >&2
                exit 1
            fi
            INSTALL_DIR="$2"
            shift 2
            ;;
        --install-dir=*)
            INSTALL_DIR="${1#*=}"
            shift
            ;;
        -h|--help)
            cat <<'USAGE'
사용법: ./uninstall.sh [옵션]

옵션:
  -y, --yes             확인 프롬프트 없이 기본 제거 절차만 진행 (설정/yt-dlp는 보존)
  --purge-config        ~/.config/music-dashboard 및 설치 경로의 data/ 디렉터리도 함께 삭제
  --remove-ytdlp        ~/.local/bin/yt-dlp 바이너리도 함께 삭제
  --keep-nginx          Nginx 사이트 설정(/etc/nginx/sites-*/music-dashboard) 삭제 건너뛰기
  --install-dir <경로>  제거할 설치 경로 지정 (미지정 시 systemd 유닛 또는 /srv/music-dashboard 자동 감지)
  -h, --help            도움말 출력
USAGE
            exit 0
            ;;
        *)
            echo "❌ 알 수 없는 옵션: $1" >&2
            exit 1
            ;;
    esac
done

if [ "$ASSUME_YES" -eq 0 ] && [ -t 0 ]; then
    echo "⚠️  Music Dashboard 서비스 및 설치 구성을 제거합니다."
    echo "   - 사용자 systemd 서비스 (music-dashboard, normalizer-audio)"
    echo "   - PipeWire/WirePlumber 설정 (normalizer-filter-chain, 51-bluez-receiver)"
    echo "   - (존재 시) sudoers / udev USB 규칙 / 루트 헬퍼 / Nginx 사이트 설정"
    echo "   - 공용 OS 패키지(mpv, swh-plugins, curl, nginx)는 삭제하지 않습니다."
    read -rp "계속 진행하시겠습니까? [y/N]: " CONFIRM
    case "$CONFIRM" in
        [yY]|[yY][eE][sS]) ;;
        *)
            echo "취소되었습니다."
            exit 0
            ;;
    esac
fi

echo "🛑 [1/5] Systemd 사용자 서비스 중지 및 제거 중..."
SERVICE_DIR="$HOME/.config/systemd/user"
if [ -z "$INSTALL_DIR" ] && [ -f "${SERVICE_DIR}/music-dashboard.service" ]; then
    INSTALL_DIR="$(awk -F= '/^WorkingDirectory=/{print substr($0, index($0,$2)); exit}' "${SERVICE_DIR}/music-dashboard.service" 2>/dev/null | sed 's:/*$::' || true)"
fi
if [ -z "$INSTALL_DIR" ]; then
    if [ -x "/srv/music-dashboard/music-dashboard" ]; then
        INSTALL_DIR="/srv/music-dashboard"
    else
        INSTALL_DIR="$SCRIPT_DIR"
    fi
fi
INSTALL_DIR="${INSTALL_DIR%/}"
if command -v systemctl >/dev/null 2>&1; then
    systemctl --user disable --now music-dashboard.service 2>/dev/null || true
    systemctl --user disable --now normalizer-audio.service 2>/dev/null || true
fi
rm -f "${SERVICE_DIR}/music-dashboard.service" "${SERVICE_DIR}/normalizer-audio.service"
if command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload 2>/dev/null || true
fi
rm -f /tmp/mpv-youtube.sock /tmp/mpv-radio.sock /tmp/mpv-local.sock /tmp/music-dashboard-local-playlist.m3u8

echo "🎧 [2/5] PipeWire / WirePlumber 설정 정리 중..."
rm -f "$HOME/.config/pipewire/normalizer-filter-chain.conf"

WP_CONF_DIR="$HOME/.config/wireplumber/wireplumber.conf.d"
WP_CHANGED=0
if [ -f "${WP_CONF_DIR}/51-bluez-receiver.conf.bak" ]; then
    mv "${WP_CONF_DIR}/51-bluez-receiver.conf.bak" "${WP_CONF_DIR}/51-bluez-receiver.conf"
    echo "   기존 WirePlumber 백업(51-bluez-receiver.conf.bak)을 복원했습니다."
    WP_CHANGED=1
elif [ -f "${WP_CONF_DIR}/51-bluez-receiver.conf" ] && grep -q "monitor.bluez.seat-monitoring = disabled" "${WP_CONF_DIR}/51-bluez-receiver.conf" 2>/dev/null; then
    rm -f "${WP_CONF_DIR}/51-bluez-receiver.conf"
    echo "   51-bluez-receiver.conf를 제거했습니다."
    WP_CHANGED=1
fi

if [ "$WP_CHANGED" -eq 1 ] && command -v systemctl >/dev/null 2>&1; then
    if systemctl --user is-active --quiet wireplumber.service 2>/dev/null; then
        systemctl --user restart wireplumber.service || true
    fi
fi

echo "🔑 [3/5] 시스템 Sudoers / udev 규칙 / 루트 헬퍼 확인 및 정리 중..."
SYS_PATHS=(
    "/etc/sudoers.d/010_music_dashboard"
    "/etc/udev/rules.d/99-music-dashboard-usb.rules"
    "/etc/default/music-dashboard-usb"
    "/usr/local/sbin/music-dashboard-set-hostname"
    "/usr/local/sbin/music-dashboard-set-device-name"
    "/usr/local/sbin/music-dashboard-usb-mount"
    "/usr/local/sbin/music-dashboard-wifi"
    "/usr/local/sbin/music-dashboard-apt"
)
NEED_SYS_CLEANUP=0
for p in "${SYS_PATHS[@]}"; do
    if [ -e "$p" ] || [ -L "$p" ]; then
        NEED_SYS_CLEANUP=1
        break
    fi
done

if [ "$NEED_SYS_CLEANUP" -eq 1 ]; then
    sudo rm -f "${SYS_PATHS[@]}"
    sudo udevadm control --reload-rules 2>/dev/null || true
    echo "   시스템 레벨 헬퍼 및 sudoers/udev 규칙을 제거했습니다."
else
    echo "   제거할 시스템 레벨 설정이 없습니다 (shared 모드 또는 미설치)."
fi

echo "🌐 [4/5] Nginx 설정 확인 중..."
if [ "$KEEP_NGINX" -eq 1 ]; then
    echo "   --keep-nginx 옵션으로 Nginx 설정을 유지합니다."
else
    NGINX_REMOVED=0
    if [ -e "/etc/nginx/sites-enabled/music-dashboard" ] || [ -L "/etc/nginx/sites-enabled/music-dashboard" ]; then
        sudo rm -f /etc/nginx/sites-enabled/music-dashboard
        NGINX_REMOVED=1
    fi
    if [ -e "/etc/nginx/sites-available/music-dashboard" ]; then
        sudo rm -f /etc/nginx/sites-available/music-dashboard
        NGINX_REMOVED=1
    fi
    if [ "$NGINX_REMOVED" -eq 1 ] && command -v nginx >/dev/null 2>&1; then
        if sudo nginx -t; then
            if sudo systemctl is-active --quiet nginx; then
                sudo systemctl reload nginx
            fi
            echo "   Nginx 사이트 설정(music-dashboard)을 안전하게 제거하고 재적용했습니다."
        else
            echo "⚠️  nginx -t 검증에 실패했습니다. /etc/nginx/ 설정을 확인해주세요."
        fi
    else
        echo "   setup-nginx.sh로 생성된 사이트 설정이 없습니다."
    fi

    if [ -e "/etc/nginx/sites-available/music-dashboard.conf" ] || [ -e "/etc/nginx/snippets/music-dashboard.conf" ]; then
        echo "ℹ️  수동으로 추가한 공용 서버 Nginx 파일이 감지되었습니다 (자동 삭제 안 함):"
        [ -e "/etc/nginx/sites-available/music-dashboard.conf" ] && echo "   - /etc/nginx/sites-available/music-dashboard.conf"
        [ -e "/etc/nginx/snippets/music-dashboard.conf" ] && echo "   - /etc/nginx/snippets/music-dashboard.conf (기존 server 블록의 include 문 확인 후 삭제하세요)"
    fi
fi

echo "🧹 [5/5] 설치 바이너리 및 선택적 설정/데이터 정리 중 (경로: ${INSTALL_DIR})..."
rm -f "${INSTALL_DIR}/music-dashboard"
if [ ! -d "${INSTALL_DIR}/.git" ]; then
    rm -f "${INSTALL_DIR}/setup-nginx.sh" "${INSTALL_DIR}/uninstall.sh"
    rm -rf "${INSTALL_DIR}/nginx"
fi

APP_CONF_DIR="$HOME/.config/music-dashboard"
APP_DATA_DIR="${INSTALL_DIR}/data"
if [ "$PURGE_CONFIG" -eq 0 ] && [ "$ASSUME_YES" -eq 0 ] && [ -t 0 ]; then
    if [ -d "$APP_CONF_DIR" ] || [ -d "$APP_DATA_DIR" ]; then
        read -rp "   설정(${APP_CONF_DIR}) 및 재생 기록(${APP_DATA_DIR})도 삭제하시겠습니까? [y/N]: " INPUT_PURGE
        case "$INPUT_PURGE" in
            [yY]|[yY][eE][sS]) PURGE_CONFIG=1 ;;
        esac
    fi
fi
if [ "$PURGE_CONFIG" -eq 1 ]; then
    rm -rf "$APP_CONF_DIR" "$APP_DATA_DIR"
    echo "   설정 및 데이터 디렉터리를 삭제했습니다."
else
    echo "   설정(${APP_CONF_DIR}) 및 데이터(${APP_DATA_DIR})는 보존했습니다."
fi

if [ ! -d "${INSTALL_DIR}/.git" ] && [ -d "$INSTALL_DIR" ]; then
    rmdir "$INSTALL_DIR" 2>/dev/null || sudo rmdir "$INSTALL_DIR" 2>/dev/null || true
fi

YTDLP_BIN="$HOME/.local/bin/yt-dlp"
YTDLP_DATA_BASE="${XDG_DATA_HOME:-$HOME/.local/share}/music-dashboard"
YTDLP_APP_DIR="${YTDLP_DATA_BASE}/yt-dlp"
if [ -e "$YTDLP_BIN" ] || [ -d "$YTDLP_APP_DIR" ]; then
    if [ "$REMOVE_YTDLP" -eq 0 ] && [ "$ASSUME_YES" -eq 0 ] && [ -t 0 ]; then
        read -rp "   ${YTDLP_BIN} 도 함께 삭제하시겠습니까? [y/N]: " INPUT_YTDLP
        case "$INPUT_YTDLP" in
            [yY]|[yY][eE][sS]) REMOVE_YTDLP=1 ;;
        esac
    fi
    if [ "$REMOVE_YTDLP" -eq 1 ]; then
        rm -f "$YTDLP_BIN"
        rm -rf "$YTDLP_APP_DIR"
        rmdir "$YTDLP_DATA_BASE" 2>/dev/null || true
        echo "   ${YTDLP_BIN} 및 yt-dlp 캐시 디렉터리를 삭제했습니다."
    else
        echo "   ${YTDLP_BIN}은 보존했습니다."
    fi
fi

echo ""
echo "=============================================================================="
echo "✅ Music Dashboard 제거가 완료되었습니다."
echo "   - 공용 OS 패키지(mpv, swh-plugins, curl, nginx)와 loginctl linger는 유지됩니다."
if [ -d "$INSTALL_DIR" ]; then
    echo "   - 설치 폴더(${INSTALL_DIR})에 보존된 항목이 남아 있습니다."
fi
echo "=============================================================================="
