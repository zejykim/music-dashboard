#!/bin/bash
# ==============================================================================
# Music Server Web GUI Dashboard Auto Installer (Go Static Binary Edition)
# (라즈베리 파이 arm64 및 Debian/Ubuntu Linux amd64 공용)
# ==============================================================================

set -e
export PATH="$HOME/.local/bin:$PATH:/usr/sbin:/sbin"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CURRENT_USER="$(whoami)"
SERVER_MODE="${SERVER_MODE:-}"
INSTALL_DIR="${INSTALL_DIR:-/srv/music-dashboard}"

while [ $# -gt 0 ]; do
    case "$1" in
        --mode)
            if [ -z "${2:-}" ]; then
                echo "❌ --mode 옵션에는 dedicated 또는 shared 값이 필요합니다." >&2
                exit 1
            fi
            SERVER_MODE="$2"
            shift 2
            ;;
        --mode=*)
            SERVER_MODE="${1#*=}"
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
사용법: ./install.sh [--mode dedicated|shared] [--install-dir <경로>]

옵션:
  --mode dedicated      전용 오디오 기기 모드 (기본값: 전원/호스트명/SSH/APT/USB 마운트/시스템 서비스/Nginx 80포트 포함)
  --mode shared         공용 서버 모드 (유저 공간 서비스/오디오·미디어 제어만 허용, 호스트 전역 제어 및 포트80 변경 안 함)
  --install-dir <경로>  실행 파일 및 런타임 데이터 설치 경로 (기본값: /srv/music-dashboard)
USAGE
            exit 0
            ;;
        *)
            echo "❌ 알 수 없는 옵션: $1" >&2
            exit 1
            ;;
    esac
done

INSTALL_DIR="${INSTALL_DIR%/}"
if [ -z "$INSTALL_DIR" ]; then
    echo "❌ 유효하지 않은 --install-dir 값입니다 (루트 '/' 또는 빈 경로 불가)." >&2
    exit 1
fi

SERVICE_DIR="$HOME/.config/systemd/user"
PREV_DIR=""
if [ -f "$SERVICE_DIR/music-dashboard.service" ]; then
    PREV_DIR="$(awk -F= '/^WorkingDirectory=/{print substr($0, index($0,$2)); exit}' "$SERVICE_DIR/music-dashboard.service" 2>/dev/null | sed 's:/*$::' || true)"
fi

if [ -z "$SERVER_MODE" ] && [ -t 0 ]; then
    echo "🖥️  서버 운영 모드를 선택하세요:"
    echo "   1) dedicated — 전용 오디오 기기 모드 (전원/호스트명/SSH/업데이트/USB 마운트/Nginx 포함) [기본값]"
    echo "   2) shared    — 공용 서버 모드 (다른 웹서비스와 공존, 호스트 전역 제어 비활성화)"
    read -rp "   선택 [1/2, 기본값: 1]: " INPUT_MODE
    case "${INPUT_MODE:-1}" in
        2|shared) SERVER_MODE="shared" ;;
        *) SERVER_MODE="dedicated" ;;
    esac
fi
SERVER_MODE="${SERVER_MODE:-dedicated}"

if [ "$SERVER_MODE" != "dedicated" ] && [ "$SERVER_MODE" != "shared" ]; then
    echo "❌ 지원하지 않는 SERVER_MODE 값입니다: $SERVER_MODE (dedicated 또는 shared만 가능)" >&2
    exit 1
fi

APP_CONF_DIR="$HOME/.config/music-dashboard"
DEFAULT_APP_PORT="8000"
if [ -f "${APP_CONF_DIR}/web.env" ]; then
    SAVED_PORT="$(awk -F= '/^[[:space:]]*(export[[:space:]]+)?APP_PORT=/{val=substr($0, index($0,$2)); gsub(/["'"'"'[:space:]]/, "", val); print val; exit}' "${APP_CONF_DIR}/web.env" 2>/dev/null || true)"
    if [ -n "$SAVED_PORT" ] && [ "$SAVED_PORT" -ge 1024 ] 2>/dev/null && [ "$SAVED_PORT" -le 65535 ] 2>/dev/null; then
        DEFAULT_APP_PORT="$SAVED_PORT"
    fi
fi

if [ -z "$APP_PORT" ] && [ -t 0 ]; then
    read -rp "🔌 대시보드 백엔드 포트를 입력하세요 [기본값: ${DEFAULT_APP_PORT}]: " INPUT_PORT
    APP_PORT="${INPUT_PORT:-$DEFAULT_APP_PORT}"
fi
APP_PORT="${APP_PORT:-$DEFAULT_APP_PORT}"

if command -v ss >/dev/null 2>&1; then
    while true; do
        PORT_CONFLICT="$(sudo ss -tlnp 2>/dev/null | grep -E ":${APP_PORT}\b" | grep -vE "music-dashboard|uvicorn" || true)"
        if [ -z "$PORT_CONFLICT" ]; then
            break
        fi
        echo "⚠️  포트 ${APP_PORT}번이 이미 다른 서비스에서 사용 중입니다:"
        echo "$PORT_CONFLICT"
        if [ -t 0 ]; then
            read -rp "   다른 백엔드 포트를 입력하세요 [예: 18000]: " NEW_PORT
            APP_PORT="${NEW_PORT:-18000}"
        else
            echo "   비대화형 모드: 대체 포트 18000으로 자동 변경합니다."
            APP_PORT="18000"
            break
        fi
    done
fi

echo "🎵 [1/6] 필요한 시스템 패키지 확인 중 (mpv, swh-plugins, curl)..."
if [ "$SERVER_MODE" = "dedicated" ]; then
    sudo apt-get update -y
    sudo apt-get install -y mpv swh-plugins curl
else
    MISSING_PKGS=""
    command -v mpv >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS mpv"
    command -v curl >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS curl"
    if ! dpkg -s swh-plugins >/dev/null 2>&1; then
        MISSING_PKGS="$MISSING_PKGS swh-plugins"
    fi
    if [ -n "$MISSING_PKGS" ]; then
        echo "   누락된 패키지 설치 시도:$MISSING_PKGS"
        sudo apt-get update -y && sudo apt-get install -y $MISSING_PKGS
    else
        echo "   mpv, swh-plugins, curl이 이미 설치되어 있습니다."
    fi
fi

echo "⚙️  [2/6] Go 정적 바이너리 배치 및 yt-dlp 독립 바이너리 설치 중 (모드: ${SERVER_MODE})..."
ARCH_RAW="$(uname -m)"
case "$ARCH_RAW" in
    x86_64|amd64)
        GO_ARCH="amd64"
        YTDLP_ASSET="yt-dlp_linux"
        ;;
    aarch64|arm64)
        GO_ARCH="arm64"
        YTDLP_ASSET="yt-dlp_linux_aarch64"
        ;;
    *)
        echo "❌ 지원하지 않는 아키텍처입니다: $ARCH_RAW (x86_64 또는 aarch64만 지원)" >&2
        exit 1
        ;;
esac

cd "$SCRIPT_DIR"
if [ -d "$INSTALL_DIR" ] && [ -w "$INSTALL_DIR" ]; then
    mkdir -p "$INSTALL_DIR/data"
elif [ -w "$(dirname "$INSTALL_DIR")" ]; then
    mkdir -p "$INSTALL_DIR" "$INSTALL_DIR/data"
else
    if ! sudo install -d -o "$CURRENT_USER" -g "$CURRENT_USER" "$INSTALL_DIR" "$INSTALL_DIR/data"; then
        echo "❌ 설치 디렉터리($INSTALL_DIR)를 생성할 수 없습니다 (sudo 권한 없음)." >&2
        echo "   권한이 없는 환경에서는 --install-dir \"\$HOME/.local/share/music-dashboard\" 옵션을 사용하세요." >&2
        exit 1
    fi
fi
if [ ! -w "$INSTALL_DIR" ] || [ ! -w "$INSTALL_DIR/data" ]; then
    if ! sudo chown "$CURRENT_USER:$CURRENT_USER" "$INSTALL_DIR" "$INSTALL_DIR/data"; then
        echo "❌ 설치 디렉터리($INSTALL_DIR)에 쓰기 권한이 없습니다." >&2
        exit 1
    fi
fi

BUNDLED_BIN="$SCRIPT_DIR/dist/music-dashboard-linux-${GO_ARCH}"
SRC_BIN="$SCRIPT_DIR/music-dashboard"
TARGET_BIN="$INSTALL_DIR/music-dashboard"
STAGE_BIN=""
if [ -f "$BUNDLED_BIN" ]; then
    STAGE_BIN="$(mktemp "${INSTALL_DIR}/.music-dashboard.bin.XXXXXX")"
    install -m 0755 "$BUNDLED_BIN" "$STAGE_BIN"
    mv -f "$STAGE_BIN" "$TARGET_BIN"
elif command -v go >/dev/null 2>&1 && [ -f "$SCRIPT_DIR/go.mod" ]; then
    echo "   Go 툴체인으로 정적 바이너리를 빌드합니다 (GOOS=linux GOARCH=${GO_ARCH})..."
    STAGE_BIN="$(mktemp "${INSTALL_DIR}/.music-dashboard.build.XXXXXX")"
    CGO_ENABLED=0 GOOS=linux GOARCH="$GO_ARCH" go build -trimpath -ldflags="-s -w" -o "$STAGE_BIN" ./cmd/music-dashboard
    chmod 0755 "$STAGE_BIN"
    mv -f "$STAGE_BIN" "$TARGET_BIN"
elif [ -x "$SRC_BIN" ] && [ "$SCRIPT_DIR" != "$INSTALL_DIR" ]; then
    STAGE_BIN="$(mktemp "${INSTALL_DIR}/.music-dashboard.bin.XXXXXX")"
    install -m 0755 "$SRC_BIN" "$STAGE_BIN"
    mv -f "$STAGE_BIN" "$TARGET_BIN"
elif [ -x "$TARGET_BIN" ]; then
    echo "   기존 실행 파일($TARGET_BIN)을 사용합니다."
else
    echo "❌ 실행 가능한 music-dashboard 바이너리를 찾을 수 없습니다." >&2
    echo "   dist/music-dashboard-linux-${GO_ARCH} 또는 Go 1.24+ 환경이 필요합니다." >&2
    exit 1
fi

if [ "$SCRIPT_DIR" != "$INSTALL_DIR" ]; then
    if [ -f "$SCRIPT_DIR/setup-nginx.sh" ]; then
        install -m 0755 "$SCRIPT_DIR/setup-nginx.sh" "$INSTALL_DIR/setup-nginx.sh"
    fi
    if [ -f "$SCRIPT_DIR/uninstall.sh" ]; then
        install -m 0755 "$SCRIPT_DIR/uninstall.sh" "$INSTALL_DIR/uninstall.sh"
    fi
    if [ -d "$SCRIPT_DIR/nginx" ]; then
        mkdir -p "$INSTALL_DIR/nginx"
        cp -a "$SCRIPT_DIR/nginx/." "$INSTALL_DIR/nginx/"
    fi
fi

# 기존 설치 경로의 런타임 데이터(data/*)를 비파괴 이관 (대상 파일이 이미 있으면 보존)
migrate_data_dir() {
    local src_data="$1"
    [ -d "$src_data" ] || return 0
    for item in "$src_data"/*; do
        [ -f "$item" ] || continue
        local base
        base="$(basename "$item")"
        if [ ! -e "$INSTALL_DIR/data/$base" ]; then
            cp -p "$item" "$INSTALL_DIR/data/$base"
            echo "   기존 데이터 이관: $item -> $INSTALL_DIR/data/$base"
        fi
    done
}
if [ -n "$PREV_DIR" ] && [ "$PREV_DIR" != "$INSTALL_DIR" ]; then
    migrate_data_dir "$PREV_DIR/data"
fi
if [ "$SCRIPT_DIR" != "$INSTALL_DIR" ]; then
    migrate_data_dir "$SCRIPT_DIR/data"
fi

# 서버 모드 설정 파일 저장 (~/.config/music-dashboard/server_mode.json)
APP_CONF_DIR="$HOME/.config/music-dashboard"
mkdir -p "$APP_CONF_DIR"
MODE_TMP="$(mktemp "${APP_CONF_DIR}/server_mode.json.XXXXXX")"
printf '{\n  "mode": "%s"\n}\n' "$SERVER_MODE" > "$MODE_TMP"
chmod 0600 "$MODE_TMP"
mv "$MODE_TMP" "${APP_CONF_DIR}/server_mode.json"

WEB_ENV_TMP="$(mktemp "${APP_CONF_DIR}/web.env.XXXXXX")"
printf 'APP_PORT=%s\n' "$APP_PORT" > "$WEB_ENV_TMP"
chmod 0600 "$WEB_ENV_TMP"
mv "$WEB_ENV_TMP" "${APP_CONF_DIR}/web.env"

# yt-dlp 설치: /tmp 용량 소진 및 zipapp .pyc 미캐시 오버헤드 방지를 위해 시스템 python3가 있으면 공식 zipapp을 로컬에 풀어 .pyc 사전 컴파일 후 래퍼 연결, 없으면 standalone 바이너리 폴백
LOCAL_BIN_DIR="$HOME/.local/bin"
mkdir -p "$LOCAL_BIN_DIR"
YTDLP_DEST="${LOCAL_BIN_DIR}/yt-dlp"
YTDLP_BASE_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/music-dashboard"
YTDLP_APP_DIR="${YTDLP_BASE_DIR}/yt-dlp"
YTDLP_INSTALLED=0

if command -v python3 >/dev/null 2>&1; then
    mkdir -p "$YTDLP_BASE_DIR"
    YTDLP_ZIP_TMP="$(mktemp "${YTDLP_BASE_DIR}/yt-dlp.zip.XXXXXX")"
    YTDLP_STAGE_DIR="$(mktemp -d "${YTDLP_BASE_DIR}/yt-dlp.stage.XXXXXX")"
    if curl -fsSL "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp" -o "$YTDLP_ZIP_TMP" \
        && python3 -m zipfile -e "$YTDLP_ZIP_TMP" "$YTDLP_STAGE_DIR"; then
        python3 -m compileall -q -j 0 -x 'yt_dlp/extractor/(?!(_|common|generic|youtube))' "$YTDLP_STAGE_DIR" >/dev/null 2>&1 || true
        if YTDLP_VER="$(python3 "$YTDLP_STAGE_DIR" --version 2>/dev/null)" && [ -n "$YTDLP_VER" ]; then
            YTDLP_OLD_DIR="${YTDLP_BASE_DIR}/yt-dlp.old.$$"
            rm -rf "$YTDLP_OLD_DIR"
            if [ -e "$YTDLP_APP_DIR" ]; then
                mv "$YTDLP_APP_DIR" "$YTDLP_OLD_DIR"
            fi
            if mv "$YTDLP_STAGE_DIR" "$YTDLP_APP_DIR"; then
                rm -rf "$YTDLP_OLD_DIR"
                YTDLP_WRAPPER_TMP="$(mktemp "${LOCAL_BIN_DIR}/yt-dlp.XXXXXX")"
                cat <<'EOF' > "$YTDLP_WRAPPER_TMP"
#!/bin/sh
set -eu
BASE_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/music-dashboard"
APP_DIR="${BASE_DIR}/yt-dlp"

case "${1:-}" in
    -U|--update)
        mkdir -p "$BASE_DIR"
        ZIP_TMP="$(mktemp "${BASE_DIR}/yt-dlp.zip.XXXXXX")"
        STAGE_DIR="$(mktemp -d "${BASE_DIR}/yt-dlp.stage.XXXXXX")"
        OLD_DIR="${BASE_DIR}/yt-dlp.old.$$"
        cleanup() {
            rm -f "$ZIP_TMP"
            rm -rf "$STAGE_DIR"
        }
        trap cleanup EXIT INT TERM
        curl -fsSL "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp" -o "$ZIP_TMP"
        python3 -m zipfile -e "$ZIP_TMP" "$STAGE_DIR"
        python3 -m compileall -q -j 0 -x 'yt_dlp/extractor/(?!(_|common|generic|youtube))' "$STAGE_DIR" >/dev/null 2>&1 || true
        VER="$(python3 "$STAGE_DIR" --version)"
        rm -rf "$OLD_DIR"
        if [ -e "$APP_DIR" ]; then
            mv "$APP_DIR" "$OLD_DIR"
        fi
        if ! mv "$STAGE_DIR" "$APP_DIR"; then
            if [ -e "$OLD_DIR" ] && [ ! -e "$APP_DIR" ]; then
                mv "$OLD_DIR" "$APP_DIR" || true
            fi
            exit 1
        fi
        rm -rf "$OLD_DIR"
        echo "Updated yt-dlp to ${VER}"
        exit 0
        ;;
esac

exec python3 "$APP_DIR" "$@"
EOF
                chmod 0755 "$YTDLP_WRAPPER_TMP"
                mv "$YTDLP_WRAPPER_TMP" "$YTDLP_DEST"
                YTDLP_INSTALLED=1
                echo "   yt-dlp 사전 컴파일 패키지 설치 완료: $YTDLP_DEST ($($YTDLP_DEST --version))"
            else
                if [ -e "$YTDLP_OLD_DIR" ] && [ ! -e "$YTDLP_APP_DIR" ]; then
                    mv "$YTDLP_OLD_DIR" "$YTDLP_APP_DIR" || true
                fi
                echo "⚠️  yt-dlp 사전 컴파일 디렉터리 배치 실패 — standalone 바이너리로 폴백합니다."
            fi
        else
            echo "⚠️  yt-dlp 공식 zipapp 실행 검증 실패 — standalone 바이너리로 폴백합니다."
        fi
    else
        echo "⚠️  yt-dlp 공식 zipapp 다운로드/압축 해제 실패 — standalone 바이너리로 폴백을 시도합니다."
    fi
    rm -f "$YTDLP_ZIP_TMP"
    rm -rf "$YTDLP_STAGE_DIR"
fi

if [ "$YTDLP_INSTALLED" -eq 0 ]; then
    YTDLP_TMP="$(mktemp "${LOCAL_BIN_DIR}/yt-dlp.XXXXXX")"
    if curl -fsSL "https://github.com/yt-dlp/yt-dlp/releases/latest/download/${YTDLP_ASSET}" -o "$YTDLP_TMP"; then
        chmod 0755 "$YTDLP_TMP"
        if "$YTDLP_TMP" --version >/dev/null 2>&1; then
            mv "$YTDLP_TMP" "$YTDLP_DEST"
            YTDLP_INSTALLED=1
            echo "   yt-dlp standalone 바이너리 설치 완료: $YTDLP_DEST ($($YTDLP_DEST --version))"
        else
            rm -f "$YTDLP_TMP"
        fi
    else
        rm -f "$YTDLP_TMP"
    fi
fi

if [ "$YTDLP_INSTALLED" -eq 0 ]; then
    echo "⚠️  yt-dlp 자동 설치에 실패했습니다. YouTube 기능이 필요하면 수동으로 ~/.local/bin/yt-dlp를 배치하세요."
fi

if [ "$SERVER_MODE" = "dedicated" ]; then
    echo "🔑 [3/6] 웹 관리용 Sudoers, 호스트 이름 및 USB 마운트 헬퍼 설정 중..."
    sudo install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/music-dashboard-set-hostname" /usr/local/sbin/music-dashboard-set-hostname
    sudo install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/music-dashboard-usb-mount" /usr/local/sbin/music-dashboard-usb-mount
    sudo install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/music-dashboard-wifi" /usr/local/sbin/music-dashboard-wifi
    sudo install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/music-dashboard-apt" /usr/local/sbin/music-dashboard-apt

    USB_DEFAULT_TMP="$(mktemp /tmp/music_dashboard_usb_default.XXXXXX)"
    printf 'DASHBOARD_USER="%s"\n' "$CURRENT_USER" > "$USB_DEFAULT_TMP"
    sudo install -m 0644 -o root -g root "$USB_DEFAULT_TMP" /etc/default/music-dashboard-usb
    rm -f "$USB_DEFAULT_TMP"

    UDEV_USB_TMP="$(mktemp /tmp/music_dashboard_usb_udev.XXXXXX)"
    cat <<'EOF' > "$UDEV_USB_TMP"
ACTION=="add", SUBSYSTEM=="block", ENV{ID_BUS}=="usb", ENV{ID_FS_USAGE}=="filesystem", RUN+="/usr/bin/systemd-run --no-block /usr/local/sbin/music-dashboard-usb-mount mount %k"
ACTION=="remove", SUBSYSTEM=="block", ENV{ID_BUS}=="usb", RUN+="/usr/bin/systemd-run --no-block /usr/local/sbin/music-dashboard-usb-mount cleanup %k"
EOF
    sudo install -m 0644 -o root -g root "$UDEV_USB_TMP" /etc/udev/rules.d/99-music-dashboard-usb.rules
    rm -f "$UDEV_USB_TMP"
    sudo udevadm control --reload-rules 2>/dev/null || true

    # 구 sudoers 파일 정리 후 010_music_dashboard 단일 적용
    sudo rm -f /etc/sudoers.d/010_music_server_dashboard

    SUDOERS_FILE="/etc/sudoers.d/010_music_dashboard"
    SUDOERS_TMP="$(mktemp /tmp/music_dashboard_sudoers.XXXXXX)"
    cat <<EOF > "$SUDOERS_TMP"
# Music Server Web Dashboard Sudoers Privileges
Defaults env_keep += "DEBIAN_FRONTEND"
Cmnd_Alias MUSIC_SVC  = /bin/systemctl start nqptp.service, /bin/systemctl stop nqptp.service, /bin/systemctl restart nqptp.service, /bin/systemctl enable nqptp.service, /bin/systemctl disable nqptp.service, /bin/systemctl start bluetooth.service, /bin/systemctl stop bluetooth.service, /bin/systemctl restart bluetooth.service, /bin/systemctl enable bluetooth.service, /bin/systemctl disable bluetooth.service, /bin/systemctl start bluealsa.service, /bin/systemctl stop bluealsa.service, /bin/systemctl restart bluealsa.service, /bin/systemctl enable bluealsa.service, /bin/systemctl disable bluealsa.service, /bin/systemctl start bt-agent.service, /bin/systemctl stop bt-agent.service, /bin/systemctl restart bt-agent.service, /bin/systemctl enable bt-agent.service, /bin/systemctl disable bt-agent.service, /bin/systemctl start upmpdcli.service, /bin/systemctl stop upmpdcli.service, /bin/systemctl restart upmpdcli.service, /bin/systemctl enable upmpdcli.service, /bin/systemctl disable upmpdcli.service, /bin/systemctl start mpd.service, /bin/systemctl stop mpd.service, /bin/systemctl restart mpd.service, /bin/systemctl enable mpd.service, /bin/systemctl disable mpd.service, /usr/bin/systemctl start nqptp.service, /usr/bin/systemctl stop nqptp.service, /usr/bin/systemctl restart nqptp.service, /usr/bin/systemctl enable nqptp.service, /usr/bin/systemctl disable nqptp.service, /usr/bin/systemctl start bluetooth.service, /usr/bin/systemctl stop bluetooth.service, /usr/bin/systemctl restart bluetooth.service, /usr/bin/systemctl enable bluetooth.service, /usr/bin/systemctl disable bluetooth.service, /usr/bin/systemctl start bluealsa.service, /usr/bin/systemctl stop bluealsa.service, /usr/bin/systemctl restart bluealsa.service, /usr/bin/systemctl enable bluealsa.service, /usr/bin/systemctl disable bluealsa.service, /usr/bin/systemctl start bt-agent.service, /usr/bin/systemctl stop bt-agent.service, /usr/bin/systemctl restart bt-agent.service, /usr/bin/systemctl enable bt-agent.service, /usr/bin/systemctl disable bt-agent.service, /usr/bin/systemctl start upmpdcli.service, /usr/bin/systemctl stop upmpdcli.service, /usr/bin/systemctl restart upmpdcli.service, /usr/bin/systemctl enable upmpdcli.service, /usr/bin/systemctl disable upmpdcli.service, /usr/bin/systemctl start mpd.service, /usr/bin/systemctl stop mpd.service, /usr/bin/systemctl restart mpd.service, /usr/bin/systemctl enable mpd.service, /usr/bin/systemctl disable mpd.service
Cmnd_Alias MUSIC_APT  = /usr/local/sbin/music-dashboard-apt update, /usr/local/sbin/music-dashboard-apt upgrade, /usr/local/sbin/music-dashboard-apt dist-upgrade, /usr/local/sbin/music-dashboard-apt clean
Cmnd_Alias MUSIC_PWR  = /sbin/reboot, /usr/sbin/reboot, /sbin/poweroff, /usr/sbin/poweroff
Cmnd_Alias MUSIC_BT   = /usr/bin/l2ping -c 1 -t 1 *, /usr/sbin/l2ping -c 1 -t 1 *, /usr/bin/hcitool dc *, /usr/sbin/hcitool dc *
Cmnd_Alias MUSIC_HOST = /usr/local/sbin/music-dashboard-set-hostname *
Cmnd_Alias MUSIC_USB  = /usr/local/sbin/music-dashboard-usb-mount *
Cmnd_Alias MUSIC_WIFI = /usr/local/sbin/music-dashboard-wifi *, /usr/bin/nmcli radio wifi on, /usr/bin/nmcli radio wifi off, /usr/sbin/rfkill block wifi, /usr/sbin/rfkill unblock wifi, /sbin/rfkill block wifi, /sbin/rfkill unblock wifi
$CURRENT_USER ALL=(ALL) NOPASSWD: MUSIC_SVC, MUSIC_APT, MUSIC_PWR, MUSIC_BT, MUSIC_HOST, MUSIC_USB, MUSIC_WIFI
EOF
    sudo visudo -cf "$SUDOERS_TMP"
    sudo install -m 0440 -o root -g root "$SUDOERS_TMP" "$SUDOERS_FILE"
    rm -f "$SUDOERS_TMP"
else
    echo "🔒 [3/6] 공용 서버 모드(shared): 최소 권한 기기 이름 헬퍼만 설정합니다 (전역 호스트 제어 비활성화)..."
    if sudo install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/music-dashboard-set-device-name" /usr/local/sbin/music-dashboard-set-device-name; then
        sudo rm -f /etc/sudoers.d/010_music_server_dashboard
        SUDOERS_FILE="/etc/sudoers.d/010_music_dashboard"
        SUDOERS_TMP="$(mktemp /tmp/music_dashboard_sudoers.XXXXXX)"
        cat <<EOF > "$SUDOERS_TMP"
# Music Server Web Dashboard Sudoers Privileges (shared mode: device name helper only)
Cmnd_Alias MUSIC_DEVNAME = /usr/local/sbin/music-dashboard-set-device-name
$CURRENT_USER ALL=(ALL) NOPASSWD: MUSIC_DEVNAME
EOF
        sudo visudo -cf "$SUDOERS_TMP"
        sudo install -m 0440 -o root -g root "$SUDOERS_TMP" "$SUDOERS_FILE"
        rm -f "$SUDOERS_TMP"
    else
        echo "⚠️  AirPlay/Bluetooth 기기 이름 헬퍼 설치를 건너뛰었습니다 (sudo 권한 없음). DLNA/대시보드 이름만 연동됩니다."
    fi
fi

echo "⚙️  [4/6] Systemd 사용자 서비스(music-dashboard, normalizer-audio) 등록 중..."
SC4_PLUGIN="$(dpkg -L swh-plugins 2>/dev/null | grep -E '/sc4_1882\.so$' | head -n1 || true)"
LIMITER_PLUGIN="$(dpkg -L swh-plugins 2>/dev/null | grep -E '/fast_lookahead_limiter_1913\.so$' | head -n1 || true)"
SC4_PLUGIN="${SC4_PLUGIN:-/usr/lib/ladspa/sc4_1882.so}"
LIMITER_PLUGIN="${LIMITER_PLUGIN:-/usr/lib/ladspa/fast_lookahead_limiter_1913.so}"
if [ ! -f "$SC4_PLUGIN" ] || [ ! -f "$LIMITER_PLUGIN" ]; then
    echo "⚠️  LADSPA 노멀라이저 플러그인($SC4_PLUGIN / $LIMITER_PLUGIN)을 찾지 못해 기본 경로로 기록합니다."
fi
PW_CONF_DIR="$HOME/.config/pipewire"
mkdir -p "$PW_CONF_DIR"
cat <<EOF > "$PW_CONF_DIR/normalizer-filter-chain.conf"
context.properties = {
    log.level = 0
}

context.spa-libs = {
    audio.convert.* = audioconvert/libspa-audioconvert
    support.*       = support/libspa-support
}

context.modules = [
    { name = libpipewire-module-rt
        flags = [ ifexists nofail ]
    }
    { name = libpipewire-module-protocol-native }
    { name = libpipewire-module-client-node }
    { name = libpipewire-module-adapter }
    { name = libpipewire-module-filter-chain
        args = {
            node.description = "Volume Normalizer Sink"
            media.name       = "Volume Normalizer Sink"
            filter.graph = {
                nodes = [
                    {
                        type   = ladspa
                        name   = compressor
                        plugin = ${SC4_PLUGIN}
                        label  = sc4
                        control = {
                            "RMS/peak"             = 0.7
                            "Attack time (ms)"     = 25.0
                            "Release time (ms)"    = 400.0
                            "Threshold level (dB)" = -18.0
                            "Ratio (1:n)"          = 3.5
                            "Knee radius (dB)"     = 6.0
                            "Makeup gain (dB)"     = 6.0
                        }
                    }
                    {
                        type   = ladspa
                        name   = limiter
                        plugin = ${LIMITER_PLUGIN}
                        label  = fastLookaheadLimiter
                        control = {
                            "Input gain (dB)"  = 0.0
                            "Limit (dB)"       = -1.0
                            "Release time (s)" = 0.15
                        }
                    }
                ]
                links = [
                    { output = "compressor:Left output"  input = "limiter:Input 1" }
                    { output = "compressor:Right output" input = "limiter:Input 2" }
                ]
                inputs  = [ "compressor:Left input"  "compressor:Right input" ]
                outputs = [ "limiter:Output 1"       "limiter:Output 2" ]
            }
            audio.channels = 2
            audio.position = [ FL FR ]
            capture.props = {
                node.name   = "normalizer_sink"
                media.class = Audio/Sink
            }
            playback.props = {
                node.name           = "playback.normalizer_sink"
                node.passive        = true
                node.dont-reconnect = true
            }
        }
    }
]
EOF

SERVICE_DIR="$HOME/.config/systemd/user"
mkdir -p "$SERVICE_DIR"

cat <<'EOF' > "$SERVICE_DIR/normalizer-audio.service"
[Unit]
Description=PipeWire Volume Normalizer Sink
After=pipewire.service pipewire-pulse.service wireplumber.service
Before=mono-audio.service
BindsTo=pipewire.service
PartOf=pipewire.service

[Service]
Type=simple
ExecStart=/usr/bin/pipewire -c %h/.config/pipewire/normalizer-filter-chain.conf
ExecStartPost=/bin/sh -c 'for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do pactl list short sinks | grep -q normalizer_sink && break; sleep 0.2; done; pactl set-default-sink normalizer_sink'
Restart=always
RestartSec=2

[Install]
WantedBy=default.target
EOF

if [ -f "$SERVICE_DIR/mono-audio.service" ] && grep -q '^Restart=on-failure$' "$SERVICE_DIR/mono-audio.service"; then
    sed -i 's/^Restart=on-failure$/Restart=always/' "$SERVICE_DIR/mono-audio.service"
fi

cat <<EOF > "$SERVICE_DIR/music-dashboard.service"
[Unit]
Description=Music Server Web Management Dashboard
After=network.target pipewire.service sound.target

[Service]
Type=simple
WorkingDirectory=$INSTALL_DIR
Environment=APP_PORT=${APP_PORT}
EnvironmentFile=-%h/.config/music-dashboard/web.env
ExecStart=$INSTALL_DIR/music-dashboard --host 0.0.0.0 --port \$APP_PORT --data-dir ${INSTALL_DIR}/data
ExecStopPost=-/bin/rm -f %t/music-dashboard/web.json
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF

WP_CONF_CHANGED=0
if [ "$SERVER_MODE" = "dedicated" ] && ! systemctl list-unit-files bluealsa.service 2>/dev/null | grep -q bluealsa.service; then
    WP_CONF_DIR="$HOME/.config/wireplumber/wireplumber.conf.d"
    mkdir -p "$WP_CONF_DIR"
    WP_BLUEZ_TMP="$(mktemp "${WP_CONF_DIR}/51-bluez-receiver.conf.XXXXXX")"
    cat <<'EOF' > "$WP_BLUEZ_TMP"
wireplumber.profiles = {
  main = {
    monitor.bluez.seat-monitoring = disabled
  }
}

monitor.bluez.properties = {
  bluez5.roles = [ a2dp_sink ]
  bluez5.enable-sbc-xq = true
  bluez5.enable-msbc = false
}
EOF
    if [ ! -f "$WP_CONF_DIR/51-bluez-receiver.conf" ] || ! cmp -s "$WP_BLUEZ_TMP" "$WP_CONF_DIR/51-bluez-receiver.conf"; then
        if [ -f "$WP_CONF_DIR/51-bluez-receiver.conf" ] && [ ! -f "$WP_CONF_DIR/51-bluez-receiver.conf.bak" ]; then
            cp "$WP_CONF_DIR/51-bluez-receiver.conf" "$WP_CONF_DIR/51-bluez-receiver.conf.bak"
        fi
        chmod 0644 "$WP_BLUEZ_TMP"
        mv -f "$WP_BLUEZ_TMP" "$WP_CONF_DIR/51-bluez-receiver.conf"
        WP_CONF_CHANGED=1
    else
        rm -f "$WP_BLUEZ_TMP"
    fi
fi

NORM_WANT_ON=0
if systemctl --user is-active --quiet normalizer-audio.service 2>/dev/null || systemctl --user is-enabled --quiet normalizer-audio.service 2>/dev/null; then
    NORM_WANT_ON=1
fi
MONO_WANT_ON=0
if systemctl --user is-active --quiet mono-audio.service 2>/dev/null || systemctl --user is-enabled --quiet mono-audio.service 2>/dev/null; then
    MONO_WANT_ON=1
fi

systemctl --user daemon-reload
systemctl --user enable music-dashboard.service
systemctl --user restart music-dashboard.service
if [ "$WP_CONF_CHANGED" -eq 1 ] && systemctl --user is-active --quiet wireplumber.service 2>/dev/null; then
    systemctl --user restart wireplumber.service || true
    sleep 1
fi
if [ "$NORM_WANT_ON" -eq 1 ] && { [ "$WP_CONF_CHANGED" -eq 1 ] || ! systemctl --user is-active --quiet normalizer-audio.service 2>/dev/null; }; then
    systemctl --user restart normalizer-audio.service || true
    for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
        pactl list short sinks 2>/dev/null | grep -q normalizer_sink && break
        sleep 0.2
    done
fi
if [ "$MONO_WANT_ON" -eq 1 ] && { [ "$WP_CONF_CHANGED" -eq 1 ] || ! systemctl --user is-active --quiet mono-audio.service 2>/dev/null; }; then
    systemctl --user restart mono-audio.service || true
fi

# 로그인 없이도 사용자 서비스가 계속 실행되도록 lingering 활성화
if [ "$SERVER_MODE" = "dedicated" ]; then
    sudo loginctl enable-linger "$CURRENT_USER"
else
    sudo loginctl enable-linger "$CURRENT_USER" 2>/dev/null || echo "⚠️  enable-linger 건너뜀 (sudo 권한 없음)"
fi

echo "🌐 [5/6] Nginx 리버스 프록시 설정 확인 중..."
if [ "$SERVER_MODE" = "dedicated" ]; then
    if [ -z "$SETUP_NGINX" ] && [ -t 0 ]; then
        read -rp "   Nginx 리버스 프록시(80포트)를 함께 설정하시겠습니까? [Y/n]: " INPUT_NGINX
        case "$INPUT_NGINX" in
            [nN]|[nN][oO]) SETUP_NGINX="no" ;;
            *) SETUP_NGINX="yes" ;;
        esac
    fi
    SETUP_NGINX="${SETUP_NGINX:-yes}"

    if [ "$SETUP_NGINX" = "yes" ]; then
        NGINX_SCRIPT="$INSTALL_DIR/setup-nginx.sh"
        if [ ! -f "$NGINX_SCRIPT" ]; then
            NGINX_SCRIPT="$SCRIPT_DIR/setup-nginx.sh"
        fi
        chmod +x "$NGINX_SCRIPT"
        APP_PORT="$APP_PORT" "$NGINX_SCRIPT"
    else
        echo "   Nginx 설정을 건너뛰었습니다."
    fi
else
    echo "   공용 서버 모드(shared)에서는 기존 Nginx 80포트를 자동으로 수정하지 않습니다."
    echo "   아래 제공 스니펫을 참고해 기존 Nginx 설정에 연결하세요:"
    echo "   - 서브도메인 방식: $INSTALL_DIR/nginx/music-dashboard-shared-subdomain.conf"
    echo "   - include 스니펫 방식: $INSTALL_DIR/nginx/music-dashboard-shared-snippet.conf"
    echo "   적용 명령 예시: sudo nginx -t && sudo systemctl reload nginx"
fi

echo ""
echo "=============================================================================="
echo "🎉 [6/6] 설치가 성공적으로 완료되었습니다! (모드: ${SERVER_MODE})"
IP_ADDR=$(hostname -I | awk '{print $1}')
echo "📁 설치 경로: ${INSTALL_DIR}"
echo "👉 대시보드 직접 접속: http://${IP_ADDR}:${APP_PORT}"
if [ "$SCRIPT_DIR" != "$INSTALL_DIR" ]; then
    echo "🧹 소스/압축 해제 폴더(${SCRIPT_DIR})는 이제 삭제해도 서비스가 정상 동작합니다."
fi
echo "=============================================================================="
