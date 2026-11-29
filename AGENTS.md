# AGENTS.md

## 1. 프로젝트 개요 및 기술 스택
- **목적**: Debian / Ubuntu 계열 Linux(Raspberry Pi 포함) 기반 오디오 스트리밍 서버를 위한 웹 관리 대시보드 및 Streamable HTTP MCP 서버.
- **백엔드**: Python 3, FastAPI (`>=0.110.0`), Uvicorn (`>=0.28.0`), Pydantic (`>=2.6.0`), `psutil` (`>=5.9.8`), `websockets` (`>=12.0`), `yt-dlp` (`>=2026.10.0`).
- **프론트엔드**: 단일 HTML([static/index.html](static/index.html)) 기반 Vue 3 CDN + Tailwind CSS CDN + Lucide Icons CDN + [static/js/app.js](static/js/app.js) + [static/css/style.css](static/css/style.css) (별도 Node/번들러 빌드 단계 없음).
- **시스템 연동 대상**: PipeWire / WirePlumber (`pactl`, `wpctl`, `pw-record`, `pw-link`), `mpv`(JSON IPC 소켓), `bluetoothctl` / `bluealsa-cli` / `l2ping` / `hcitool`, `systemd`(`systemctl`), `apt` / `apt-get`, `nginx`.

## 2. 구조 및 핵심 진입점
```text
music-dashboard/
├── app/
│   ├── version.py             # APP_VERSION 단일 진실 공급원 (앱 UI/API/MCP는 v 없이 표기, GitHub 태그만 v 접두사 사용)
│   ├── main.py                # FastAPI 앱 진입점, CORS(Mcp-Session-Id 노출), 정적 파일(/static), favicon 폴백 및 9개 라우터 등록
│   ├── routers/
│   │   ├── audio.py           # 마스터/소스 볼륨(BlueALSA·PipeWire BlueZ5·Line-In 겸용), Mono/노멀라이저 DSP 체인, 2초 크로스페이드 자동 전환, DAC 출력/스트림 포맷, 통합 트랜스포트(유튜브/라디오 추출 로딩 안내 포함), Line-In 자동 일시중지
│   │   ├── youtube.py         # yt-dlp(-f bestaudio/ba) 메타/스트림 추출(`_is_loading_play`/`_loading_title` 공유) 및 mpv 오디오 전용 재생/탐색/이력/크로스페이드 진입 연동
│   │   ├── radio.py           # 국내 16개 라디오 채널 해석(KBS/MBC/SBS 동적 토큰 + 고정 HLS) 및 mpv 재생/크로스페이드 진입 연동
│   │   ├── local.py           # USB 로컬 음원 탐색(경로 탈출 차단, 하위 폴더 재귀 수집), lsblk/udev 마운트·안전 제거 및 mpv 플레이리스트(/tmp/mpv-local.sock) 재생·크로스페이드 연동
│   │   ├── bluetooth.py       # 컨트롤러 전원 자동 복구, 120초 Discoverable/Pairable 동기화(D-Bus PairableTimeout), BlueZ 5.82 `devices Paired`, 스캔/페어링·실제 연결 상태 정밀 판별
│   │   ├── services.py        # MANAGED_SERVICES(필수 + optional 4개: bluealsa-pipewire, bluealsa, bt-agent, pipewire_patchbay) systemd 상태 조회 및 제어
│   │   ├── updates.py         # apt update/dist-upgrade/autoremove WebSocket(/api/updates/ws/run) 및 재부팅 감지 (`시스템 정보` 탭 내 통합)
│   │   ├── system.py          # 시스템 리소스, app_version, service_user, SSH 전용 sudo 비밀번호 검증(verify_system_password), 관리자 세션 기반 호스트네임 제어, 라이선스 고지, 전원 관리
│   │   └── mcp.py             # 전용 임베디드 Uvicorn 포트(기본 8100) 및 /mcp Streamable HTTP 서버(35개 도구), 관리자 세션 기반 제어(/api/mcp/*, 초기 기본값 OFF)
│   ├── utils/
│   │   ├── auth.py            # 관리자 암호 해시(PBKDF2-SHA256, 기본 0000), 30분 슬라이딩 세션 토큰(`X-Admin-Token`), IP별 5회 실패 5분 잠금(rate limit)
│   │   ├── cmd.py             # IS_WINDOWS 플래그, 비동기 subprocess 실행(run_cmd) 및 스트리밍(run_cmd_stream)
│   │   └── log.py             # stderr 기반 `music_dashboard` 공용 로거 (`MUSIC_DASHBOARD_LOG_LEVEL`)
├── tests/                     # pytest 단위/API 테스트 (test_auth, test_system_and_mcp, test_audio_crossfade, test_local_music)
├── static/
│   ├── index.html             # 7개 탭 SPA UI (오디오/유튜브/라디오/블루투스/로컬/서비스/시스템 정보) + FOUC 방지 테마 프리로드 + 단일 행 가로 드래그 스크롤 + 버전 고정 CDN
│   ├── favicon.svg            # 브라우저 탭 벡터 파비콘
│   ├── css/style.css          # 커스텀 글래스모피즘, 볼륨 슬라이더, 터미널 스타일 및 html.light-mode 라이트 테마 오버라이드
│   └── js/app.js              # Vue 3 Composition API 상태 관리, 관리자 잠금/세션 연동, 테마 순환, 가시성 기반 폴링, WebSocket·인증 모달 연동
├── nginx/
│   └── music-dashboard.conf   # 단독 서버 기준 Nginx 예시 설정
├── scripts/
│   ├── music-dashboard-set-hostname  # RFC-1123 검증 후 /etc/hosts·hostnamectl·avahi-daemon 반영 루트 헬퍼
│   └── music-dashboard-usb-mount     # USB 블록장치 검증 후 /media/musicbox/<label> 마운트·안전 제거·정리 루트 헬퍼
├── install.sh                 # 패키지 설치(mpv, swh-plugins), .venv, 호스트네임·USB 헬퍼, udev 규칙 및 최소권한 sudoers(visudo 검증), LADSPA 자동탐지, normalizer-audio/music-dashboard user unit, 51-bluez-receiver.conf(백업), linger, Nginx 연동
├── setup-nginx.sh             # 포트 80 점유 보호 및 단독/다중 서비스 공존 자동 판별 Nginx 설정 스크립트
├── music-dashboard.service    # 참고용 systemd 템플릿 유닛 (실제 설치는 install.sh가 user unit 동적 생성)
├── requirements.txt           # Python 런타임 의존성
└── requirements-dev.txt       # 개발·테스트 의존성 (`pytest`, `pytest-asyncio`, `httpx`)
```

- **런타임 설정/상태 경로** (코드 내 고정 경로):
  - `~/.config/music-dashboard/admin_auth.json`: 관리자 암호 PBKDF2-SHA256 해시 (`0600`, 미존재 시 기본 `"0000"`)
  - `~/.config/music-dashboard/source_volumes.json`: 입력 소스별 볼륨/음소거 상태 (원자적 교체)
  - `~/.config/music-dashboard/audio_settings.json`: 자동 전환 설정(`{"auto_switch": bool}`, 파일 미존재 시 기본 `True`, mtime 캐시)
  - `~/.config/music-dashboard/mcp_config.json`: MCP 설정(`enabled`, `port`, `auth_enabled`, `auth_token`; 기본 `enabled=False`, `port=8100`, `auth_enabled=False`, `0600`, mtime 캐시)
  - `~/.local/state/wireplumber/stream-properties`: WirePlumber 스트림 음량 영구 설정 동기화
  - `data/youtube_history.json`: 유튜브 최근 재생(최대 30개) 및 즐겨찾기
  - `/tmp/mpv-youtube.sock`, `/tmp/mpv-radio.sock`, `/tmp/mpv-local.sock`: `mpv` JSON IPC Unix 소켓

## 3. 핵심 설계 원칙 및 제약사항
- **버전 표기 규칙 (`app/version.py`)**: `APP_VERSION`을 단일 소스로 관리하며, 프로그램 내부(FastAPI, `/api/system/info`, MCP `SERVER_INFO`, UI)에는 `v` 없이(`1.4.1`) 표기하고 GitHub 릴리스 태그에만 `v` 접두사(`v1.4.1`)를 사용한다.
- **Windows Mock 모드 분기**: [app/utils/cmd.py](app/utils/cmd.py)의 `IS_WINDOWS`가 `True`이면 각 라우터가 실제 Linux 명령을 호출하지 않고 Mock 응답/상태를 반환한다. 테스트 비밀번호가 필요할 경우 환경변수 `MUSIC_DASHBOARD_MOCK_PASSWORD`로만 주입한다(하드코딩 금지).
- **관리자 세션 & 시스템 비밀번호 2계층 인증 (`app/utils/auth.py`, `app/routers/system.py`)**:
  - **시스템 관리자 (리눅스 계정 비밀번호)**: 오직 `SSH 원격 접속 ON/OFF`(`POST /api/system/ssh`)만 `verify_system_password()`(`sudo -k -S true`)로 리눅스 사용자 비밀번호를 검증한다.
  - **대시보드 관리자 (`X-Admin-Token` 30분 슬라이딩 세션, 기본 암호 `0000`)**: 관리 탭(`services`, `system`), 전원 관리(`reboot`, `shutdown`), 호스트 이름 변경(`POST /api/system/hostname`), MCP 제어 전체(`POST /api/mcp/toggle`, `/api/mcp/port`, `/api/mcp/auth`, `/api/mcp/token/regenerate`, `GET /api/mcp/token`), `/api/services/*`, `/api/updates/*`, `/api/system/admin/password`를 보호한다. 두 인증 경로 모두 IP별 연속 5회 실패 시 5분 잠금(`429`) + 1초 지연을 적용한다.
- **USB 로컬 음원 마운트 & 경로 보안 (`app/routers/local.py`, `scripts/music-dashboard-usb-mount`)**:
  - `udev` 규칙(`/etc/udev/rules.d/99-music-dashboard-usb.rules`)은 `udev` 네임스페이스 격리 문제를 피하기 위해 `/usr/bin/systemd-run --no-block`으로 `music-dashboard-usb-mount`를 호출해 `/media/musicbox/<label>`에 마운트한다.
  - `browse` 및 `play`는 `os.path.realpath` 기반 허용 마운트 루트 검증(`/media`, `/mnt`, `/run/media`, 테스트/오버라이드용 `MUSIC_DASHBOARD_LOCAL_DIRS`)으로 상위 경로 탈출(`..`) 및 심볼릭 링크 우회를 차단하며, `unmount` 시 해당 마운트 경로에서 재생 중인 로컬 `mpv`를 선종료해 `target is busy`를 방지한다.
- **MCP 규격, Origin 검증 및 선택적 Bearer 인증 (`app/routers/mcp.py`)**:
  - 전송은 **Streamable HTTP (`/mcp`)만** 노출하며(레거시 `/sse`, `/messages` 미사용), `start_mcp_http_server()` / `stop_mcp_http_server()`가 `_EmbeddedUvicornServer`를 `0.0.0.0:<mcp_port>`(기본 `8100`, `1024~65535`)에서 독립 실행한다.
  - 메인 앱과 MCP 서브앱 모두 와일드카드 CORS를 두지 않으며, `/mcp` 엔드포인트는 `Origin` 헤더가 존재할 경우 로컬 호스트/LAN 주소만 허용(`403`)한다. `auth_enabled`가 `True`일 때만 `Authorization: Bearer <token>`(`401`)을 요구한다(기본값 `False`).
  - 모든 도구 이름은 `<domain>_<action>` 접두사 규칙을 따르며, `MCP_TOOLS`의 각 항목은 `annotations`(`readOnlyHint`, `destructiveHint`, `idempotentHint`)를 반드시 포함한다.
  - 도구 실행 실패 시 `isError: True`와 구조화된 JSON(`status`, `error`, `message`, 선택 `hint`/`details`)을 반환하며, `asyncio.CancelledError`는 삼키지 않고 재전파한다.
  - 설정 저장 함수(`_save_mcp_config`, `set_auto_switch_enabled`, `save_source_volumes`, `set_admin_password`)는 PID+UUID 임시 파일 작성 후 `os.replace`로 원자적 교체하며 실패 시 임시 파일을 정리한다.
- **블루투스 듀얼 백엔드 호환 (BlueALSA + PipeWire 네이티브)**:
  - `services.py`: `bluealsa.service`, `bluealsa-pipewire.service`, `bt-agent.service`를 모두 `optional: True`로 두어 미설치 환경(`LoadState=not-found`)에서 자동 숨김 처리한다.
  - `bluetooth.py`: `bluealsa-cli list-pcms`를 우선 시도하고 미설치 환경에서는 `pactl list short cards/sources/sinks`의 `bluez_*` 노드 MAC으로 폴백한다. BlueZ 5.82 호환을 위해 `bluetoothctl devices Paired`를 우선 조회하고, 검색 허용 시 D-Bus `PairableTimeout`과 `discoverable-timeout`을 모두 `DISCOVERABLE_TIMEOUT_SECONDS`(`120`)로 맞춘다. `_get_device_flags()`로 실제 `Paired`·`Connected`·활성 오디오 노드 여부를 교차 검증한다.
  - 헤드리스 서버(`loginctl` `SEAT = -`)에서는 WirePlumber 0.5의 `monitor.bluez.seat-monitoring`이 동작하지 않으므로 `install.sh`에서 `~/.config/wireplumber/wireplumber.conf.d/51-bluez-receiver.conf`에 `monitor.bluez.seat-monitoring = disabled` 및 `bluez5.roles = [ a2dp_sink ]`를 함께 구성한다.
  - `audio.py`: BlueALSA뿐 아니라 PipeWire 네이티브 BlueZ5(`bluez_input`, `device.api = "bluez5"`, `api.bluez5.*`) 및 `Source` 폴백(`pactl set-source-volume/mute`)을 지원한다. DSP 가상 노드(`mono_downmix`, `normalizer_sink`)는 제외하고 알려진 소스는 `node.virtual=true`여도 유지하며, `Corked` 상태에서는 `pw-record` 샘플링을 생략한다.
- **호스트 이름 변경 루트 헬퍼 (`app/routers/system.py`, `scripts/music-dashboard-set-hostname`)**:
  - `POST /api/system/hostname`은 대시보드 관리자 세션(`X-Admin-Token`)으로 보호되며, 루트 소유(`0755 root:root`)로 `/usr/local/sbin/music-dashboard-set-hostname`에 설치된 전용 헬퍼를 `sudo -n`으로 호출해 RFC-1123 형식 검증 후 `/etc/hosts`(`127.0.1.1`)·`hostnamectl set-hostname`·활성 `avahi-daemon`을 갱신하고, 파이썬에서 활성 `shairport-sync.service`, `gmediarender.service`를 재시작한다.
- **오디오·재생 엔진 상호배타, DSP 체인, Line-In 자동 일시중지 및 2초 크로스페이드**:
  - `auto_switch` OFF 시 유튜브/라디오 상호 정지 및 기존 동시 믹싱을 수행하고, ON(기본값)일 때는 `run_crossfade_switch()`가 2.0초(20단계) 동안 기존 소스를 0%까지 페이드아웃한 뒤 종료한다. 내부 `mpv`(유튜브/라디오)는 `--volume=0`으로 시작해 페이드인(방식 A)하고, 외부 소스는 자연 진입한다.
  - `NOTIFICATION_MEDIA_ROLES`(`notification`, `event`, `alert`, `phone`)는 자동 전환 대상에서 제외하며, 2.0초 내 새 입력이 중단되면 기존 입력 볼륨을 복구하고 중지하지 않는다. `_fading_sources` 가드로 페이드 중 `0%`가 `source_volumes.json`에 저장되는 것을 방지한다.
  - `linein_auto_pause_loop()`는 디지털 재생 시작 시 `pipewire_patchbay.service`를 일시중지하고 유휴 5초 후 자동 복구하되, `_active_crossfade_task` 진행 중에는 크로스페이드 종료 시점까지 Line-In 중지를 보류한다.
  - `Mono` + `노멀라이저` 동시 활성화 시 오디오 체인은 `mono_downmix -> normalizer_sink -> 물리 DAC` 순서를 유지하며 `_dsp_lock`으로 직렬화한다.
  - `wpctl` 객체 ID와 `pactl` 싱크 인덱스는 서로 다를 수 있으므로, 출력 장치 전환(`set_default_sink`) 시 `wpctl inspect`의 `node.name`으로 매칭한다.
  - `get_audio_status()`는 블루투스/Line-In 무음 판별(`pw-record` 샘플링) 지연을 방지하기 위해 `get_active_sink_inputs()`를 1회만 호출하여 공유하고, DAC 실제 출력 포맷(`_get_dac_playback_format`)은 `/proc/asound/card*/pcm*p/sub*/hw_params`를 우선 조회한다.
- **유휴 스트림·볼륨 잔존 방지 (`app/routers/audio.py`)**:
  - `shairport-sync`는 연결 해제 후에도 `corked` 유휴 sink-input을 남기므로, AirPlay/DLNA는 `corked`이면 활성 소스·`active_streams`에서 제외한다(통합 트랜스포트가 AirPlay로 오표시되는 것을 방지).
  - 크로스페이드 페이드아웃의 0%를 WirePlumber가 기억하므로, AirPlay/DLNA 정지(서비스 재시작) 후 재생성된 스트림을 `_restore_restarted_source_volume()`이 원래 볼륨으로 복원하고, 새 외부 소스가 0%로 진입하면 저장 볼륨으로 복구한다.
  - 블루투스 트랜스포트는 PC의 AVRCP 상태(`playing`/`paused`)가 잔존해도 실제 오디오가 감지된 뒤 `BT_TRANSPORT_GRACE_SECONDS`(6초) 이내일 때만 표시한다.
- **프론트엔드 Lucide 아이콘, 테마 & iOS WebKit 호환성**:
  - `lucide@0.469.0`의 `createIcons({ root })`는 `root` 옵션을 무시하고 전역 DOM의 `i[data-lucide]`를 직접 `replaceChild`하여 Vue VDOM 언마운트 오류를 일으키므로, [static/js/app.js](static/js/app.js)의 `renderLucideSafely()`는 `window.lucide.createElement()`로 SVG만 생성해 `i[data-lucide]` 내부에 안전하게 주입하고 `MutationObserver` 재진입을 가드한다.
  - 테마는 기본값 `system`(OS `prefers-color-scheme` 추적)으로 `<head>` 인라인 프리로드 스크립트와 `html.light-mode` CSS([static/css/style.css](static/css/style.css))를 통해 FOUC 없이 `시스템 → 라이트 → 다크` 원클릭 순환 전환한다.
  - 조건부(`v-if`) 버튼 상태 스타일은 Tailwind CDN 동적 클래스 누락을 피하기 위해 [static/index.html](static/index.html) `<style>`의 정적 클래스(`.dsp-dot`, `.dsp-btn-*`)를 사용한다.
  - 블루투스 탭이 활성화된 동안에는 3초 주기로 `fetchBluetoothStatus()`를 폴링해 외부 기기 연결/해제 상태를 자동 동기화한다.
- **Nginx 공존 정책 (`install.sh`, `setup-nginx.sh`)**:
  - `APP_PORT`는 `ss -tlnp`로 충돌 확인 후 반영하며, 포트 `80`을 비-Nginx 웹서버가 점유 중이면 Nginx 설정을 건너뛴다.
  - `/etc/nginx/sites-enabled/`에 다른 사이트가 있으면 기존 설정과 `default`를 삭제하지 않고 호스트명 또는 별도 포트 분기로 공존 구성한다.

## 4. 개발 환경 세팅 및 빌드·배포 절차
- **프로덕션 설치 (Linux / Raspberry Pi)**:
  ```bash
  chmod +x install.sh
  ./install.sh
  ```
  - 비대화형 환경변수로 포트(`APP_PORT`) 및 Nginx 모드(`SETUP_NGINX`, `NGINX_COEXIST_MODE`, `NGINX_SERVER_NAME`, `NGINX_LISTEN_PORT`) 주입 가능.
- **Nginx 설정 단독 재적용**:
  ```bash
  chmod +x setup-nginx.sh
  APP_PORT=8000 NGINX_SERVER_NAME=musicbox.local ./setup-nginx.sh
  ```
- **로컬 개발 실행 (Linux / Windows Mock 모드)**:
  ```bash
  python -m venv .venv
  # Linux: source .venv/bin/activate
  # Windows: .venv\Scripts\activate
  pip install -r requirements.txt
  python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
  ```
- **정적 문법 및 단위 테스트 검증**:
  ```bash
  python -m py_compile app/version.py app/main.py app/routers/*.py app/utils/*.py
  pytest -v
  ```
- **OS별 특이사항**:
  - Linux에서는 PipeWire 사용자 세션과 `loginctl enable-linger <user>`가 활성화되어야 로그인 없이도 `music-dashboard.service`와 오디오 라우팅이 유지된다.
  - Windows에서는 UI 및 API 흐름 확인용 Mock 모드만 동작하며, Unix domain socket(`asyncio.open_unix_connection`) 기반 `mpv` IPC는 실행되지 않는다.

## 5. 주의사항 및 알려진 한계 (Gotchas)
- **외부 방송사·YouTube API 변동성**:
  - [app/routers/radio.py](app/routers/radio.py)의 KBS(`cfpwwwapi.kbs.co.kr`), MBC(`sminiplay.imbc.com`), SBS(`apis.sbs.co.kr`) 및 고정 `.m3u8` URL은 방송사 정책/토큰 구조 변경 시 재생이 실패할 수 있다.
  - [app/routers/youtube.py](app/routers/youtube.py)는 추출 실패 시 1회 `pip install --upgrade yt-dlp`를 자동 시도하므로(최대 20초+pip 시간), 네트워크 차단 환경에서는 타임아웃이 길어질 수 있다.
- **정적 자산 브라우저 캐시 버스팅**:
  - `app/main.py`는 `index.html`에 `no-cache` 헤더를 주지만, [static/index.html](static/index.html) 내부의 `style.css?v=...` 및 `app.js?v=...` 쿼리 스트링은 수동으로 갱신해야 브라우저에 즉시 반영된다.
- **프론트엔드 CDN 의존성**:
  - Vue 3, Tailwind CSS, Lucide는 외부 CDN(`cdn.tailwindcss.com`, `unpkg.com`)에서 로드하므로, 대시보드 접속 클라이언트 브라우저에 인터넷 연결이 없으면 UI 스타일/렌더링이 정상 동작하지 않는다.
- **sudoers 권한 범위**:
  - `install.sh`는 `/etc/sudoers.d/010_music_server_dashboard`에 관리 대상 시스템 유닛(`nqptp`, `bluetooth`, `bluealsa`, `bt-agent`), `apt-get`/`reboot`/`poweroff`/`l2ping`/`hcitool dc`, 루트 소유 헬퍼(`/usr/local/sbin/music-dashboard-set-hostname *`, `/usr/local/sbin/music-dashboard-usb-mount *`)만 제한적으로 허용하고 `visudo -cf` 검증 후 적용한다. 웹 UI는 관리 탭·전원·호스트명·MCP 제어가 대시보드 관리자 세션으로, SSH 제어가 리눅스 계정 비밀번호로 분리 보호되지만 일상 오디오 제어는 무인증이므로 신뢰할 수 있는 LAN 환경에서 운용한다.
