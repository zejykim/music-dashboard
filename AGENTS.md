# AGENTS.md

## 1. 프로젝트 개요 및 기술 스택
- **목적**: Debian / Ubuntu 계열 Linux(Raspberry Pi 포함) 기반 오디오 스트리밍 서버를 위한 웹 관리 대시보드 및 Streamable HTTP MCP 서버.
- **백엔드**: Go 1.24+ 표준 라이브러리 중심 (`net/http` `ServeMux` 메서드·경로 패턴, `os/exec`, `encoding/json`, `crypto/pbkdf2`, `log/slog`, `embed`). 외부 웹 프레임워크(Gin, Echo 등)는 사용하지 않으며, 직접 의존 모듈은 3개(`github.com/google/uuid v1.6.0`, `github.com/gorilla/websocket v1.5.3`, `github.com/shirou/gopsutil/v4 v4.25.1`)로 최소화.
- **정적 빌드 타겟**: 항상 `CGO_ENABLED=0`으로 완전 정적 바이너리(`linux/amd64`, `linux/arm64`)를 빌드.
- **프론트엔드**: 단일 HTML([static/index.html](static/index.html)) 기반 Vue 3 CDN + Tailwind CSS CDN + Lucide Icons CDN + [static/js/app.js](static/js/app.js) + [static/css/style.css](static/css/style.css) (별도 Node/번들러 빌드 없음, 바이너리 실행 시 외부 `static/` 우선 로드 후 [assets.go](assets.go) `//go:embed static` 폴백).
- **시스템 연동 대상**: PipeWire / WirePlumber (`pactl`, `wpctl`, `pw-record`, `pw-link`), `mpv`(JSON IPC 소켓), `yt-dlp`(~/.local/bin/yt-dlp standalone/zipapp), `bluetoothctl` / `bluealsa-cli` / `l2ping` / `hcitool`, `nmcli` / `rfkill`, `systemd`(`systemctl`), `apt` / `apt-get`, `nginx`.

## 2. 구조 및 핵심 진입점
```text
music-dashboard/
├── .github/workflows/release.yml      # v*.*.* 태그 / workflow_dispatch 시 go vet·go test 후 linux/{amd64,arm64} 정적 바이너리 + SHA256SUMS.txt GitHub Releases 직접 업로드
├── assets.go                          # //go:embed static 및 //go:embed THIRD_PARTY_LICENSES.md
├── go.mod / go.sum                    # Go 1.24 모듈 정의 (직접 의존 3개)
├── cmd/music-dashboard/
│   ├── main.go                        # CLI(--host, --port, --static-dir, --config-dir, --data-dir, --mock), 9개 도메인·MCP 배선, 우아한 종료
│   ├── signals_unix.go / signals_other.go
│   ├── main_test.go
│   └── contract_test.go               # dedicated/shared 블랙박스 HTTP·WS·MCP 계약 테스트
├── internal/
│   ├── config/                        # AppVersion("2.4.1", var·-ldflags -X 주입 지원), ServerMode(dedicated/shared), Capabilities 6종 우선순위 로드, web.env 포트 로드, MockMode, slog stderr 로거
│   ├── platform/                      # CmdRunner(run_cmd/stream), pid_unix.go/pid_windows.go(PID 생존 확인), fsatomic(0600 임시파일→os.Rename), auth(PBKDF2·30분 슬라이딩·5회 429), mpv JSON IPC, httpjson(AppError·RequireAdmin·RequireCap)
│   ├── system/                        # 시스템 리소스(gopsutil/v4), server_mode/capabilities, embedded/disk 라이선스, 관리자 인증, SSH sudo, 호스트명 헬퍼, device_name.go(공용 모드 기기 표시 이름·gmediarender/upmpdcli/shairport-sync/bluetooth 연동), runtime_web.go(mt32-pipewire web.json 수동 감지·자체 web.json 기록/정리·Nginx 직접 포트 파싱·POST /api/system/port·web.env/유닛 동기화), 전원 관리, icon.go(프리셋·커스텀 PNG 파비콘·--hb-accent ?bg=#RRGGBB 동적 연동), wifi.go(nmcli/rfkill 상태·스캔·접속·숨겨진 SSID), app_port
│   ├── services/                      # MANAGED_SERVICES 14개(optional 7개, FallbackScope user 우선→system 폴백) 병렬 systemctl show, shared 모드 system 스코프 403 차단, LineInHook
│   ├── updates/                       # 영문·한글 apt upgradable 및 apt-get -s upgrade 보류 패키지 파싱, TryLock 409, WS /api/updates/ws/run(clean 자동 포함), app_update.go(GitHub Releases SemVer 비교·15분 캐시·GET /api/updates/app·POST /api/updates/app/apply·스트리밍 SHA-256 검증·동일 디렉터리 임시파일→0755→os.Rename 원자적 교체·systemctl --user restart --no-block)
│   ├── bluetooth/                     # 어댑터 유무(available) 판별, 전원 자동 복구, 120s Discoverable/Pairable, BlueALSA→PipeWire pactl 폴백, BlueZ 5.82 devices Paired, zombie ACL 정리
│   ├── radio/                         # 15개 국내 채널(KBS/MBC/SBS 동적 토큰 + 고정 HLS, 국악방송 제거 및 주파수 미표시) 및 mpv-radio.sock
│   ├── youtube/                       # TryLock 429, yt-dlp 탐색/single-flight 버전 쿨다운/검색(30s·11자 ID 필터·504/502)/추출(40s·타임아웃 시 -U 생략), youtube_history.json(최대 30+즐겨찾기), mpv-youtube.sock
│   ├── local/                         # lsblk USB 탐색, mount_linux.go/mount_other.go, EvalSymlinks 경로 탈출 403, 자연정렬 재귀(최대 2,000곡), shared 마운트 차단, mpv-local.sock
│   ├── audio/                         # 마스터/소스 볼륨, mpd.go(표준 net TCP MPD 클라이언트), pw-record 무음 판별, Mono/노멀라이저 DSP 체인, 2초 크로스페이드, Line-In 자동 일시중지, 통합 트랜스포트, 소비자 인터페이스
│   └── mcp/                           # 전용 포트 동적 http.Server, Origin/Bearer 보안, Streamable HTTP(/mcp), 35개 도구(annotations)+2 리소스+2 프롬프트, shared 가드
├── tests/contract/test_contract.py    # Python 3 stdlib 기반 라이브 서버 블랙박스 계약 테스트
├── static/                            # Vue 3 SPA UI (shared 모드 공용 배지 및 capabilities 가드 포함)
├── nginx/                             # 단독(music-dashboard.conf) + 공용 스니펫 2종(music-dashboard-shared-subdomain.conf, music-dashboard-shared-snippet.conf)
├── scripts/                           # 호스트명(music-dashboard-set-hostname, /etc/upmpdcli.conf 연동), 기기 표시 이름(music-dashboard-set-device-name, /etc/upmpdcli.conf 연동), USB 마운트(music-dashboard-usb-mount), Wi-Fi(music-dashboard-wifi), APT 업데이트(music-dashboard-apt) 루트 헬퍼
├── install.sh                         # --mode dedicated|shared, --install-dir(/srv/music-dashboard 기본), web.env 포트 보존·기록, data/* 비파괴 이관, Go 바이너리 원자적 교체, yt-dlp(.pyc 사전 컴파일 래퍼 우선+standalone 폴백), 모드별 sudoers/udev, user unit(DSP Restart=always·ExecStopPost web.json 정리·조건부 wireplumber 재시작 및 체인 복구), Nginx 연동
├── uninstall.sh                       # dedicated/shared 공용 제거 스크립트 (--yes, --purge-config, --remove-ytdlp, --keep-nginx, --install-dir 자동 감지)
├── setup-nginx.sh                     # 포트 80 점유 보호 및 단독/다중 서비스 공존 자동 판별 Nginx 설정 스크립트
└── music-dashboard.service            # 참고용 systemd user unit 템플릿 (/srv/music-dashboard)
```

- **런타임 설정/상태 경로**:
  - `~/.config/music-dashboard/server_mode.json`: 서버 모드(`dedicated` / `shared`) 및 선택적 `capabilities` (`0600`)
  - `~/.config/music-dashboard/admin_auth.json`: 관리자 암호 PBKDF2-SHA256 해시 (`0600`, 미존재 시 기본 `"0000"`)
  - `~/.config/music-dashboard/source_volumes.json`: 입력 소스별 볼륨/음소거 상태 (원자적 교체)
  - `~/.config/music-dashboard/audio_settings.json`: 자동 전환 설정(`{"auto_switch": bool}`, 기본 `True`)
  - `~/.config/music-dashboard/mcp_config.json`: MCP 설정(`enabled=false`, `port=8100`, `auth_enabled=false`, `0600`)
  - `~/.config/music-dashboard/ui_settings.json`: 대시보드 아이콘 및 공용 모드 기기 표시 이름 설정(`app_icon`, `icon_version`, `device_name`, `0600`)
  - `~/.config/music-dashboard/custom_icon.png`: 커스텀 PNG 아이콘(최대 512KB, `0600`)
  - `~/.config/music-dashboard/web.env`: 웹 대시보드 포트(`APP_PORT=<port>`, `0600`, systemd `EnvironmentFile` 및 `config.Load` 폴백)
  - `$XDG_RUNTIME_DIR/music-dashboard/web.json`: 자체 런타임 상태(`port`, `nginx_port`, `pid`, `0644`, 시작 시 원자적 기록·종료 및 `ExecStopPost` 삭제)
  - `$XDG_RUNTIME_DIR/mt32-pipewire/web.json`: 동반 서비스 `mt32-pipewire`(`midi-dashboard`) 수동 감지용 참조 파일 (읽기 전용)
  - `~/.local/state/wireplumber/stream-properties`: WirePlumber 스트림 음량 영구 설정 동기화
  - `/srv/music-dashboard/data/youtube_history.json`: 유튜브 최근 재생(최대 30개) 및 즐겨찾기 (`--data-dir` 기준)
  - `/tmp/mpv-youtube.sock`, `/tmp/mpv-radio.sock`, `/tmp/mpv-local.sock`: `mpv` JSON IPC Unix 소켓

## 3. 핵심 설계 원칙 및 제약사항
- **Go 표준 라이브러리 우선 및 구조 불변식**:
  - 외부 웹 프레임워크 도입 및 CGO 라이브러리 추가(`CGO_ENABLED=0` 유지) 금지. 직접 모듈 3개 유지.
  - 패키지 간 순환 참조를 막기 위해 소비자 측 인터페이스(`AudioCoordinator`, `YouTubePlayer`/`RadioPlayer`/`LocalPlayer`, `LineInHook`, `MCPStatusProvider`)를 두고 `cmd/music-dashboard/main.go`에서 배선한다.
- **동시성·락·종료 안전성**:
  - `sync.Mutex` / `sync.RWMutex`를 보유한 상태에서 외부 명령 실행(`exec.CommandContext`)이나 네트워크 I/O를 수행하지 않는다.
  - 동시 실행 차단(`youtube` 추출/재생, `updates` 실행)은 `sync.Mutex.TryLock()`을 사용한다.
  - 모든 백그라운드 루프(`LineInAutoPauseLoop`, `AutoSwitchWatcherLoop`)와 전용 MCP `http.Server`는 루트 `context.Context` 취소에 응답해 `Shutdown`/`WaitGroup`으로 정상 종료한다.
- **공용 서버 모드(`shared`) 정책 및 우선순위**:
  - 우선순위: 환경변수(`MUSIC_DASHBOARD_MODE`, `MUSIC_DASHBOARD_CAP_*`) > `~/.config/music-dashboard/server_mode.json` > 기본값 `dedicated`.
  - `shared` 모드에서는 호스트 전역 제어 6종(`power_control`, `hostname_control`, `ssh_control`, `apt_updates`, `usb_mount_control`, `system_services_control`)을 `platform.RequireCap`, `updates` WS 가드, MCP `services_control` 가드에서 차단(`403` / `feature_disabled`)하고 프론트엔드에서도 배지/잠금 UI로 반영한다. Wi-Fi 변경 엔드포인트(`POST /api/system/wifi*`)도 `CapSystemServicesControl`로 차단하며, SSID·비밀번호는 `sudo` 명령행 인자가 아닌 `stdin` `base64`로 `/usr/local/sbin/music-dashboard-wifi`에 전달한다. 반면 대시보드 아이콘 변경(`POST /api/system/icon`, `POST /api/system/icon/upload`), 공용 모드 기기 표시 이름 변경(`POST /api/system/device-name`), 웹 대시보드 포트 변경(`POST /api/system/port`), 프로그램 셀프 업데이트(`GET /api/updates/app`, `POST /api/updates/app/apply` — `sudo`·`CapAPTUpdates` 불필요)는 호스트 전역 설정을 바꾸지 않으므로 관리자 인증 하에 `shared` 모드에서도 허용되며, 기기 표시 이름은 `~/.config/systemd/user/gmediarender.service`(유저 파일) 및 `stdin` `base64` 기반 `/usr/local/sbin/music-dashboard-set-device-name`(`/etc/shairport-sync.conf`, `/etc/bluetooth/main.conf` + `bluetoothctl system-alias`)만 갱신한다.
  - 동반 서비스(`mt32-pipewire`) 감지는 외부 명령(`systemctl`/`ss`) 폴링 없이 `$XDG_RUNTIME_DIR/mt32-pipewire/web.json` 파일 읽기와 `syscall.Kill(pid, 0)` 생존 확인으로만 수행한다. `POST /api/system/port`는 포트 범위(`1024~65535`)와 `net.Listen` 충돌(`409 Conflict`)을 검증하고 `web.env`·systemd 유닛(`daemon-reload`)을 갱신한 뒤 HTTP 응답을 `Flush()`한 다음 비동기 `systemctl --user restart --no-block music-dashboard.service`를 호출한다.
- **버전 표기 및 Mock 모드**:
  - [internal/config/config.go](internal/config/config.go)의 `var AppVersion`을 단일 소스로 관리하며(릴리스 빌드 시 `-ldflags="-X music-dashboard/internal/config.AppVersion=..."` 주입 지원), 내부 앱/API/MCP/UI는 `v` 없이(`2.4.1`) 표기하고 GitHub 릴리스 태그만 `v` 접두사(`v2.4.1`)를 사용한다.
  - Windows 실행 또는 `--mock` / `MUSIC_DASHBOARD_MOCK=1` 시 실제 Linux 명령 없이 Mock 응답을 반환하며, 테스트 비밀번호는 `MUSIC_DASHBOARD_MOCK_PASSWORD` 환경변수로만 주입한다.
- **2계층 인증, 파일 원자성 및 경로 보안**:
  - 리눅스 계정 비밀번호(`sudo -k -S true`)는 `POST /api/system/ssh`만 검증하며, 관리 탭·전원·호스트명·MCP 제어·업데이트는 `X-Admin-Token` 30분 슬라이딩 세션으로 보호한다(둘 다 IP별 5회 실패 시 5분 `429` 잠금).
  - 민감 설정(`server_mode.json`, `admin_auth.json`, `mcp_config.json`, `source_volumes.json`, `audio_settings.json`, `ui_settings.json`, `custom_icon.png`)은 임시 파일 작성 → `0600`/`0644` 권한 설정 → `os.Rename` 원자적 교체를 지킨다.
  - `updates`는 `sudo /usr/local/sbin/music-dashboard-apt <update|upgrade|dist-upgrade|clean>`만 호출하며, `/etc/sudoers.d/010_music_dashboard`의 `MUSIC_APT` 고정 서브커맨드 규칙(와일드카드 없음)과 정확히 일치해야 한다.
  - `local` 탐색·재생은 `filepath.EvalSymlinks` 기반 허용 루트(`/media`, `/mnt`, `/run/media`, `MUSIC_DASHBOARD_LOCAL_DIRS`) 검증으로 경로 탈출(`403`)을 차단하며, `mount_linux.go`/`mount_other.go`로 OS별 마운트 경계를 판별한다.
- **MCP, 오디오 DSP·크로스페이드 및 프론트엔드 불변식**:
  - MCP는 Streamable HTTP(`/mcp`)만 노출하며, 35개 도구 모두 `annotations`를 포함하고 `Origin` 검증(`403`) 및 선택적 Bearer 인증(`401`, 기본 `OFF`)을 적용한다.
  - 오디오: 2.0초/20단계 크로스페이드(`NOTIFICATION_MEDIA_ROLES` 제외, 5스텝 내 조기 중단 롤백, `_fading_sources` 0% 저장 방지, `SetLiveVolume`과 `m.volume` 분리·`GetStatus` `IsSourceFading` 가드·전환 후 `"mpv"` PipeWire/WirePlumber 볼륨 복원), `mono_downmix -> normalizer_sink -> 물리 DAC` 체인 직렬화, `wpctl inspect` `node.name` 매칭 출력 전환, Line-In 유휴 5초 자동 복구, Corked AirPlay/DLNA 필터링 및 BT `BT_TRANSPORT_GRACE_SECONDS`(6초) 가드, 블루투스 BlueALSA + PipeWire 듀얼 백엔드.
  - 프론트엔드: `--hb-*` CSS 변수 기반 웜 에스프레소(`:root` 기본 다크) / 웜 크림(`html.light-mode` 라이트) + 레드 포인트(`#E12D39`/`#D92638`) 플랫 테마, 3px `.hb-slider`, `오디오 제어` 입력 소스 컴팩트 5행 가로 믹서(`divide-y`), `lucide@0.469.0`의 `window.lucide.createElement()` 기반 `renderLucideSafely()`(Vue VDOM 충돌 방지), FOUC 방지 테마 프리로드, `.dsp-dot`/`.dsp-btn-*` 정적 CSS 클래스를 유지한다.
  - 셸 스크립트(`install.sh`, `setup-nginx.sh`, `scripts/*`)와 서비스 유닛(`music-dashboard.service`)은 항상 LF(`\n`) 줄바꿈을 유지한다.

## 4. 개발 환경 세팅 및 빌드·배포 절차
- **로컬 개발 실행 (Windows Mock 모드 / Linux)**:
  ```bash
  go run ./cmd/music-dashboard --mock --port 8000
  ```
- **검증 게이트**:
  ```bash
  gofmt -l .
  go vet ./...
  go test -race -count=1 ./...
  # 실행 중인 서버 대상 계약 검증:
  BASE_URL=http://127.0.0.1:8000 ALLOW_MUTATIONS=0 python3 tests/contract/test_contract.py
  ```
- **정적 크로스 컴파일 (`linux/amd64`, `linux/arm64`)**:
  ```bash
  CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -ldflags="-s -w" -o dist/music-dashboard-linux-amd64 ./cmd/music-dashboard
  CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -trimpath -ldflags="-s -w" -o dist/music-dashboard-linux-arm64 ./cmd/music-dashboard
  ```
- **자동 릴리즈 (GitHub Actions)**: [.github/workflows/release.yml](.github/workflows/release.yml)은 `v*.*.*` 태그 푸시 또는 `workflow_dispatch` 수동 실행 시 `go vet`/`go test`를 통과한 뒤 `linux/amd64`·`linux/arm64` 정적 바이너리와 `SHA256SUMS.txt`를 GitHub Releases에 직접 업로드한다.
- **Linux 설치 및 Nginx 재적용**:
  ```bash
  chmod +x install.sh setup-nginx.sh
  ./install.sh                  # 또는 ./install.sh --mode shared
  APP_PORT=8000 NGINX_SERVER_NAME=musicbox.local ./setup-nginx.sh
  ```

## 5. 주의사항 및 알려진 한계 (Gotchas)
- **임베드 정적 자산 및 라이선스 문서 재빌드**: [assets.go](assets.go)가 `static/`과 `THIRD_PARTY_LICENSES.md`를 바이너리에 임베드하므로, `static/`이나 `THIRD_PARTY_LICENSES.md` 수정 후에는 반드시 `dist/music-dashboard-linux-{amd64,arm64}`를 재빌드해야 바이너리 폴백에 반영된다. 또한 [static/index.html](static/index.html)의 `?v=...` 캐시 버스팅 쿼리를 함께 갱신해야 브라우저에 즉시 반영된다.
- **`yt-dlp` `/tmp` `tmpfs` 용량 제약**: 라즈베리 파이처럼 `/tmp`가 소용량 `tmpfs`(예: 100MB)로 마운트된 환경에서는 PyInstaller 기반 standalone `yt-dlp`가 매 실행마다 `/tmp/_MEI*`에 ~82MB를 압축 해제하다 실패·누수될 수 있고, zipapp 직접 실행은 `.pyc` 미캐시로 저전력 CPU에서 느려질 수 있으므로, `install.sh`는 시스템 `python3`가 있으면 공식 zipapp을 `~/.local/share/music-dashboard/yt-dlp`에 풀어 `compileall`로 `.pyc`를 사전 컴파일한 뒤 `-U`를 지원하는 `~/.local/bin/yt-dlp` 래퍼로 연결한다(미설치 시 standalone 폴백). `youtube.go`는 `verMu` single-flight + HTTP 요청 컨텍스트 분리 + 실패 시 60초 쿨다운으로 폴링 폭주를 차단한다.
- **외부 방송사·YouTube API 및 프론트엔드 CDN 의존성**: KBS/MBC/SBS 스트림 URL과 `yt-dlp` 추출은 외부 API 변경에 영향을 받을 수 있으며, 클라이언트 브라우저에 인터넷 연결이 없으면 외부 CDN(Vue 3, Tailwind CSS, Lucide) UI가 로드되지 않는다.
- **바이너리 셀프 업데이트 범위**: `internal/updates/app_update.go`의 원클릭 업데이트(방식 A)는 실행 바이너리만 원자적으로 교체하며 `/usr/local/sbin/music-dashboard-*` 루트 헬퍼, `/etc/sudoers.d/010_music_dashboard`, systemd 유닛 파일은 수정하지 않는다. 해당 항목이 변경되는 릴리즈는 `install.sh` 재실행이 필요하다.
- **sudoers 권한 범위 (`dedicated` vs `shared`)**: `dedicated` 모드에서만 `/etc/sudoers.d/010_music_dashboard`(`visudo -cf` 검증)에 관리 대상 시스템 유닛, `/usr/local/sbin/music-dashboard-apt`(고정 서브커맨드 4종), `reboot`/`poweroff`, `l2ping`/`hcitool dc`, 루트 헬퍼를 등록하며, `shared` 모드에서는 호스트 전역 권한 대신 `/usr/local/sbin/music-dashboard-set-device-name` 단일 헬퍼만 최소 권한으로 등록한다.
