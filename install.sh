#!/bin/bash
# ==============================================================================
# Music Server Web GUI Dashboard Auto Installer
# (라즈베리 파이 및 Debian/Ubuntu Linux PC 공용)
# ==============================================================================

set -e
export PATH="$PATH:/usr/sbin:/sbin"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CURRENT_USER="$(whoami)"

if [ -z "$APP_PORT" ] && [ -t 0 ]; then
    read -rp "🔌 대시보드 백엔드 포트를 입력하세요 [기본값: 8000]: " INPUT_PORT
    APP_PORT="${INPUT_PORT:-8000}"
fi
APP_PORT="${APP_PORT:-8000}"

if command -v ss >/dev/null 2>&1; then
    while true; do
        PORT_CONFLICT="$(sudo ss -tlnp 2>/dev/null | grep -E ":${APP_PORT}\b" | grep -v "uvicorn" || true)"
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

echo "🎵 [1/6] 필요한 패키지 설치 확인 중 (python3-pip, python3-venv, mpv, swh-plugins)..."
sudo apt-get update -y
sudo apt-get install -y python3-pip python3-venv mpv swh-plugins

echo "📦 [2/6] 파이썬 가상환경(.venv) 생성 및 라이브러리 설치 중..."
cd "$SCRIPT_DIR"
if [ ! -d ".venv" ]; then
    python3 -m venv .venv
fi
./.venv/bin/pip install --upgrade pip
./.venv/bin/pip install -r requirements.txt

echo "🔑 [3/6] 웹 관리용 Sudoers, 호스트 이름 및 USB 마운트 헬퍼 설정 중..."
sudo install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/music-dashboard-set-hostname" /usr/local/sbin/music-dashboard-set-hostname
sudo install -m 0755 -o root -g root "$SCRIPT_DIR/scripts/music-dashboard-usb-mount" /usr/local/sbin/music-dashboard-usb-mount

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

SUDOERS_FILE="/etc/sudoers.d/010_music_server_dashboard"
SUDOERS_TMP="$(mktemp /tmp/music_dashboard_sudoers.XXXXXX)"
cat <<EOF > "$SUDOERS_TMP"
# Music Server Web Dashboard Sudoers Privileges
Defaults env_keep += "DEBIAN_FRONTEND"
Cmnd_Alias MUSIC_SVC  = /bin/systemctl start nqptp.service, /bin/systemctl stop nqptp.service, /bin/systemctl restart nqptp.service, /bin/systemctl enable nqptp.service, /bin/systemctl disable nqptp.service, /bin/systemctl start bluetooth.service, /bin/systemctl stop bluetooth.service, /bin/systemctl restart bluetooth.service, /bin/systemctl enable bluetooth.service, /bin/systemctl disable bluetooth.service, /bin/systemctl start bluealsa.service, /bin/systemctl stop bluealsa.service, /bin/systemctl restart bluealsa.service, /bin/systemctl enable bluealsa.service, /bin/systemctl disable bluealsa.service, /bin/systemctl start bt-agent.service, /bin/systemctl stop bt-agent.service, /bin/systemctl restart bt-agent.service, /bin/systemctl enable bt-agent.service, /bin/systemctl disable bt-agent.service, /usr/bin/systemctl start nqptp.service, /usr/bin/systemctl stop nqptp.service, /usr/bin/systemctl restart nqptp.service, /usr/bin/systemctl enable nqptp.service, /usr/bin/systemctl disable nqptp.service, /usr/bin/systemctl start bluetooth.service, /usr/bin/systemctl stop bluetooth.service, /usr/bin/systemctl restart bluetooth.service, /usr/bin/systemctl enable bluetooth.service, /usr/bin/systemctl disable bluetooth.service, /usr/bin/systemctl start bluealsa.service, /usr/bin/systemctl stop bluealsa.service, /usr/bin/systemctl restart bluealsa.service, /usr/bin/systemctl enable bluealsa.service, /usr/bin/systemctl disable bluealsa.service, /usr/bin/systemctl start bt-agent.service, /usr/bin/systemctl stop bt-agent.service, /usr/bin/systemctl restart bt-agent.service, /usr/bin/systemctl enable bt-agent.service, /usr/bin/systemctl disable bt-agent.service
Cmnd_Alias MUSIC_APT  = /usr/bin/apt-get update, /usr/bin/apt-get -y -o * dist-upgrade, /usr/bin/apt-get -y autoremove, /usr/bin/apt-get clean
Cmnd_Alias MUSIC_PWR  = /sbin/reboot, /usr/sbin/reboot, /sbin/poweroff, /usr/sbin/poweroff
Cmnd_Alias MUSIC_BT   = /usr/bin/l2ping -c 1 -t 1 *, /usr/sbin/l2ping -c 1 -t 1 *, /usr/bin/hcitool dc *, /usr/sbin/hcitool dc *
Cmnd_Alias MUSIC_HOST = /usr/local/sbin/music-dashboard-set-hostname *
Cmnd_Alias MUSIC_USB  = /usr/local/sbin/music-dashboard-usb-mount *
$CURRENT_USER ALL=(ALL) NOPASSWD: MUSIC_SVC, MUSIC_APT, MUSIC_PWR, MUSIC_BT, MUSIC_HOST, MUSIC_USB
EOF
sudo visudo -cf "$SUDOERS_TMP"
sudo install -m 0440 -o root -g root "$SUDOERS_TMP" "$SUDOERS_FILE"
rm -f "$SUDOERS_TMP"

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
Restart=on-failure
RestartSec=2

[Install]
WantedBy=default.target
EOF

cat <<EOF > "$SERVICE_DIR/music-dashboard.service"
[Unit]
Description=Music Server Web Management Dashboard
After=network.target pipewire.service sound.target

[Service]
Type=simple
WorkingDirectory=$SCRIPT_DIR
ExecStart=$SCRIPT_DIR/.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port ${APP_PORT}
Restart=always
RestartSec=3
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
EOF

if ! systemctl list-unit-files bluealsa.service 2>/dev/null | grep -q bluealsa.service; then
    WP_CONF_DIR="$HOME/.config/wireplumber/wireplumber.conf.d"
    mkdir -p "$WP_CONF_DIR"
    if [ -f "$WP_CONF_DIR/51-bluez-receiver.conf" ] && [ ! -f "$WP_CONF_DIR/51-bluez-receiver.conf.bak" ]; then
        cp "$WP_CONF_DIR/51-bluez-receiver.conf" "$WP_CONF_DIR/51-bluez-receiver.conf.bak"
    fi
    cat <<'EOF' > "$WP_CONF_DIR/51-bluez-receiver.conf"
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
fi

systemctl --user daemon-reload
systemctl --user enable --now music-dashboard.service
if systemctl --user is-active --quiet wireplumber.service 2>/dev/null; then
    systemctl --user restart wireplumber.service || true
fi

# 로그인 없이도 사용자 서비스가 계속 실행되도록 lingering 활성화
sudo loginctl enable-linger "$CURRENT_USER"

echo "🌐 [5/6] Nginx 리버스 프록시 설정 확인 중..."
if [ -z "$SETUP_NGINX" ] && [ -t 0 ]; then
    read -rp "   Nginx 리버스 프록시(80포트)를 함께 설정하시겠습니까? [Y/n]: " INPUT_NGINX
    case "$INPUT_NGINX" in
        [nN]|[nN][oO]) SETUP_NGINX="no" ;;
        *) SETUP_NGINX="yes" ;;
    esac
fi
SETUP_NGINX="${SETUP_NGINX:-yes}"

if [ "$SETUP_NGINX" = "yes" ]; then
    chmod +x "$SCRIPT_DIR/setup-nginx.sh"
    APP_PORT="$APP_PORT" "$SCRIPT_DIR/setup-nginx.sh"
else
    echo "   Nginx 설정을 건너뛰었습니다."
fi

echo ""
echo "=============================================================================="
echo "🎉 [6/6] 설치가 성공적으로 완료되었습니다!"
IP_ADDR=$(hostname -I | awk '{print $1}')
echo "👉 대시보드 직접 접속: http://${IP_ADDR}:${APP_PORT}"
echo "=============================================================================="
