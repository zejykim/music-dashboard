# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.4.1] - 2026-12-30

### Fixed
- **브라우저 탭 파비콘 색상 테마 자동 연동**: 프리셋 파비콘에 남아 있던 기존 보라색 그라데이션을 제거하고, 현재 적용된 라이트/다크 테마 강조색과 헤더 로고 색상이 브라우저 탭 파비콘에도 자동 반영되도록 수정했습니다.

## [2.4.0] - 2026-12-29

### Changed
- **웹 대시보드 디자인 및 테마 개선**: 라이트 모드(웜 크림)와 다크 모드(웜 에스프레소) 바탕에 레드 포인트 강조색, 얇은 볼륨 슬라이더, 헤어라인 구분선, 플랫 버튼 스타일을 전체 7개 탭과 모달에 일관되게 적용했습니다.
- **입력 소스 볼륨 제어 컴팩트 5행 믹서 개편 (`오디오 제어` 탭)**: 중첩 카드 방식에서 1px 구분선 기반의 5행 가로 믹서(소스·상태 배지 / 슬라이더 / 볼륨·빠른 프리셋·음소거)로 재구성해 한눈에 음량을 조절할 수 있도록 개선했습니다.
- **AirPlay 표시명 통일**: 입력 소스 볼륨 제어, 현재 오디오 스트림, 마스터 볼륨 트랜스포트 배지의 `AirPlay 2` 표기를 `AirPlay`로 통일했습니다.

## [2.3.0] - 2026-12-26

### Added
- **GitHub Releases 기반 프로그램 원클릭 셀프 업데이트 (`시스템 정보` 탭)**: `시스템 및 패키지 업데이트 관리` 위에 `프로그램 업데이트` 카드를 추가해 최신 릴리즈 버전과 릴리즈 노트를 확인하고, `SHA256SUMS.txt` 무결성 검증 후 `sudo` 없이 실행 파일을 원자적으로 교체·자동 재시작할 수 있습니다 (`dedicated` / `shared` 모드 모두 지원).
  - 외부 연동 엔드포인트 `GET /api/updates/app`(`?refresh=1` 캐시 갱신 지원) 및 `POST /api/updates/app/apply`(관리자 인증 필요, 동시 실행 시 `409 Conflict`)가 추가되었습니다.
- **GitHub Actions 릴리즈 자동화**: `v*.*.*` 태그 푸시 또는 수동 실행 시 `linux/amd64`·`linux/arm64` 정적 바이너리와 `SHA256SUMS.txt`가 GitHub Releases에 자동 게시됩니다.

### Security
- **APT 패키지 업데이트 `sudoers` 권한 축소**: 고정 서브커맨드 4종(`update`, `upgrade`, `dist-upgrade`, `clean`)만 허용하는 전용 루트 헬퍼(`/usr/local/sbin/music-dashboard-apt`)로 권한을 제한하고, 내부 네트워크 전용 운영 및 초기 관리자 암호 변경 보안 안내를 추가했습니다.

## [2.2.1] - 2026-12-25

### Added
- **`mt32-pipewire` (`Midi Dashboard`) 자동 감지 바로가기 버튼**: 동일 서버에 `mt32-pipewire`가 실행 중일 때(`$XDG_RUNTIME_DIR/mt32-pipewire/web.json` 및 PID 생존 확인) 우측 상단 테마 전환 버튼 왼쪽에 피아노 아이콘 바로가기를 자동으로 표시하고, 중지되면 숨깁니다. (`http:` 80번 / `https:` 443번 포트 생략)
  - `GET /api/system/info` 응답에 `midi_dashboard_active`(bool) 및 `midi_dashboard_port`(int, `omitempty`) 필드를 추가했습니다.
- **대시보드 상호 연동용 런타임 상태 파일 기록**: 시작 시 `$XDG_RUNTIME_DIR/music-dashboard/web.json`(`port`, `nginx_port`, `pid`)을 원자적으로 기록하고 종료 시 자동 정리해 `Midi Dashboard` 등 동반 서비스가 현재 접속 포트를 자동으로 파악할 수 있습니다.
- **웹 대시보드 포트 변경 기능 (`시스템 정보` 탭)**: 관리자 인증 상태에서 네트워크 IP 영역 아래의 **웹 대시보드 포트(`1024~65535`)** 설정으로 포트를 변경할 수 있습니다. 포트 충돌 검사, 재부팅 후 유지되는 설정 파일(`~/.config/music-dashboard/web.env`) 저장, 서비스 자동 재시작을 수행하며 직접 접속 시 약 2초 후 새 포트로 자동 이동하고 Nginx 경유 접속 시 `setup-nginx.sh` 재실행 안내 토스트를 표시합니다.
  - 외부 연동 엔드포인트 `POST /api/system/port`(`{"port": <int>}`)가 추가되었으며, 범위 오류(`400`) 및 사용 중인 포트 충돌(`409 Conflict`)을 반환합니다.

## [2.2.0] - 2026-12-22

### Added
- **`upmpdcli` + `mpd` (UPnP / OpenHome) 렌더러 지원**: 기존 `gmediarender` 외에 `upmpdcli` + `mpd` 스트림도 `DLNA / UPnP` 입력 소스로 자동 인식하며, MPD 연동 시 통합 재생 컨트롤의 **재생/일시정지/중지 및 현재 곡 제목(`Artist - Title`) 표시**, 크로스페이드 자동 전환, `MUSIC_DASHBOARD_MPD_ADDR` 주소 재정의를 지원합니다.
- **`upmpdcli.service` / `mpd.service` 자동 스코프 감지 및 관리**: `시스템 서비스` 탭에서 `user` 서비스를 우선 감지하고 미설치 시 `system` 서비스로 자동 폴백해 관리하며(`shared` 모드에서는 `system` 스코프 제어 차단 유지), 미설치 시 자동으로 숨깁니다.
- **`upmpdcli.conf` 기기 이름·호스트명 동기화 (`-UPnP/AV` 접미사 제거)**: 호스트 이름 변경(`dedicated`) 및 기기 표시 이름 변경(`shared`) 시 유저/시스템 `upmpdcli.conf`의 `friendlyname`, `avfriendlyname`, `ohproductroom`을 동일한 이름으로 직접 지정하고 `upmpdcli.service`를 재시작합니다.

### Changed
- **기본 설치 경로 `/srv/music-dashboard`로 전환**: `install.sh`가 실행 바이너리, 런타임 `data/`, `setup-nginx.sh`, `uninstall.sh`, `nginx/`를 `/srv/music-dashboard`(`--install-dir` / `INSTALL_DIR`로 변경 가능)에 배치하도록 변경했습니다. 사용자 설정(`~/.config/music-dashboard/`)은 그대로 유지되며 기존 `data/` 파일은 비파괴 자동 이관되고, 설치 후 소스/압축 해제 폴더를 삭제해도 정상 동작합니다. `uninstall.sh`도 `--install-dir` 및 설치 경로 자동 감지를 지원합니다.
- **DLNA 렌더러 서비스 선택 항목화**: `gmediarender.service`를 선택 서비스(`Optional`)로 전환해 `upmpdcli` + `mpd`만 설치된 환경에서도 목록이 깔끔하게 유지됩니다.

### Fixed
- **업데이트(`install.sh` 재실행) 중 `Mono` / `노멀라이저` 꺼짐 수정**: `51-bluez-receiver.conf` 내용이 실제로 변경된 경우에만 `wireplumber.service`를 재시작하도록 변경하고, DSP 유닛(`normalizer-audio.service`, `mono-audio.service`)의 `Restart=always` 보강 및 재시작 후 활성·`enabled` 상태였던 DSP 체인의 자동 복구(`normalizer-audio` → `mono-audio`)를 추가했습니다.

## [2.1.2] - 2026-12-14

### Changed
- **라디오 탭 주파수 표시 제거**: 지역마다 다른 FM 주파수 정보를 라디오 재생 카드와 채널 목록에서 제거했습니다 (`GET /api/radio/channels` 응답에서도 제외).
- **유튜브 검색·재생 속도 최적화 및 타임아웃 확장**: 설치 시 `yt-dlp`를 로컬에 사전 컴파일(`.pyc`)하여 라즈베리 파이 등 저전력 기기의 실행 속도를 대폭 단축했으며, 검색(30초)·오디오 추출(40초) 타임아웃을 확장하고 실패 시 오류 안내 및 HTTP 상태 코드(`504`/`502`, MCP 오류 응답)를 반환하도록 개선했습니다.

### Removed
- **국악방송 채널 삭제**: 재생이 불가한 `국악방송`(`gugak_fm`) 채널을 인터넷 라디오 목록에서 제거했습니다(총 15개 채널).

### Fixed
- **유튜브 검색 결과 채널 혼입 및 타임아웃 불필요 재시도 수정**: 검색 결과에서 영상이 아닌 채널·재생목록 항목을 제외해 유효한 영상만 표시하도록 수정하고, 오디오 추출 시간 초과 시 불필요한 `yt-dlp -U` 자동 업데이트 재시도로 대기 시간이 길어지던 문제를 수정했습니다.

## [2.1.1] - 2026-12-08

### Added
- **공용 서버 모드(`shared`) 전용 기기 표시 이름 연동**: 공용 서버 모드에서 OS 호스트명을 변경하지 않고 좌측 상단 표시 이름과 오디오 노출 이름(`gmediarender`, `shairport-sync`, `bluetooth`)만 자유로운 문자열(한글·영문·숫자·공백 등 1~63자)로 변경할 수 있습니다 (`POST /api/system/device-name`, `GET /api/system/info`에 `display_name` 필드 추가, 최소 권한 전용 루트 헬퍼 `music-dashboard-set-device-name` 추가).

### Changed
- **공용 서버 모드 최소 권한 `sudoers` 분리**: `install.sh --mode shared` 실행 시 호스트 전역 제어 권한은 부여하지 않고 `/usr/local/sbin/music-dashboard-set-device-name` 실행만 허용하는 최소 권한 규칙만 등록하도록 변경했으며, `uninstall.sh` 제거 대상에도 해당 헬퍼를 포함했습니다.

## [2.1.0] - 2026-12-07

### Added
- **대시보드 아이콘 및 브라우저 탭 파비콘 커스터마이징**: 상단 헤더 편집 모달에서 12종 프리셋 아이콘 선택 또는 커스텀 이미지 업로드(256×256 PNG 자동 변환)를 지원하며, 좌측 상단 브랜드 아이콘과 브라우저 탭 파비콘에 함께 반영됩니다 (`POST /api/system/icon`, `POST /api/system/icon/upload`, `GET /api/system/favicon`, `GET /api/system/icon/custom.png`).
- **Wi-Fi 무선 네트워크 관리 (`시스템 서비스` 탭)**: Wi-Fi 하드웨어가 감지된 기기에서 MCP 서버 카드 아래에 `Wi-Fi 무선 네트워크` 카드를 자동 표시하며, On/Off 제어, 현재 연결 SSID·신호 세기 표시, 주변 Wi-Fi 스캔 및 비밀번호 접속, 숨겨진 SSID 직접 연결, 연결 해제 및 저장된 네트워크 삭제를 지원합니다 (`POST /api/system/wifi`, `GET /api/system/wifi/networks`, `POST /api/system/wifi/connect`, `POST /api/system/wifi/disconnect`, `POST /api/system/wifi/forget`, 전용 루트 헬퍼 `music-dashboard-wifi`, 공용 서버 모드에서는 제어 차단).
- **블루투스 미지원 기기 탭 비활성화**: 블루투스 어댑터가 없는 시스템에서는 `GET /api/bluetooth/status`의 `available: false` 응답에 따라 UI 레이아웃을 유지한 채 `블루투스` 탭 선택을 비활성화합니다.

### Changed
- **네트워크 IP 주소에 포트 번호 함께 표시**: `시스템 정보` 탭의 `네트워크 IP 주소` 배지를 `IP주소:포트번호` 형식으로 표시하고 `GET /api/system/info` 응답에 `app_port`, `app_icon`, `app_icon_version`, `wifi_available`, `wifi_enabled`, `wifi_manageable`, `wifi_ssid`, `wifi_signal` 필드를 추가했습니다.

## [2.0.1] - 2026-12-04

### Fixed
- **유튜브 · 라디오 · 로컬 음악 간 크로스페이드 무음 수정**: `mpv`를 공유하는 내장 미디어(유튜브, 라디오, 로컬 USB) 간 크로스페이드 전환 시 볼륨이 `0`으로 고정되어 후속 재생 소리가 나지 않던 문제를 수정했습니다.
- **인플레이스 업그레이드 안정화**: 이미 실행 중인 서버에서 `uninstall.sh` 없이 `install.sh`를 재실행해 업그레이드할 때 최신 소스 재빌드 및 실행 중인 서비스 자동 재시작이 보장되도록 수정했습니다.

## [2.0.0] - 2026-12-03

### Added
- **공용 서버 모드 (`shared`) 지원**: 다른 웹서비스와 공존하는 서버에서 호스트 전역 제어(전원, 호스트 이름, SSH, APT 패키지 업데이트, USB 마운트, 시스템 스코프 서비스)를 차단(`403` / MCP `feature_disabled`)하고 웹 UI에 `공용 모드` 배지 및 잠금 표시를 제공합니다 (`--mode shared`, `SERVER_MODE`, `MUSIC_DASHBOARD_MODE`, `~/.config/music-dashboard/server_mode.json`).
- **시스템 정보 API 기능 가용성 메타데이터**: `GET /api/system/info` 응답에 `server_mode`와 `capabilities` 필드를 추가했습니다.
- **공용 서버용 Nginx 리버스 프록시 스니펫**: 서브도메인 방식(`nginx/music-dashboard-shared-subdomain.conf`)과 기존 `server` 블록 포함 방식(`nginx/music-dashboard-shared-snippet.conf`) 스니펫을 추가했습니다.
- **바이너리 실행 CLI 옵션 추가**: `--config-dir`, `--data-dir`, `--static-dir`, `--mock` 옵션을 추가했습니다.
- **안전 업그레이드 / 전체 업그레이드 분리 및 보류 패키지 표시**: `일반 업그레이드 (N)`(`apt-get upgrade`)와 커널·의존성 변경이 필요한 보류분 포함 `전체 업그레이드 (+K)`(`apt-get dist-upgrade`)를 분리하고 보류 패키지에 배지를 표시합니다(`GET /api/updates/status`에 `safe_upgrade_count`, `dist_upgrade_count`, `packages[].kept_back` 필드 추가).
- **제거 스크립트 (`uninstall.sh`) 추가**: 사용자 서비스, PipeWire/WirePlumber 설정, `dedicated` 모드 시스템 구성 및 Nginx 사이트 설정을 안전하게 제거합니다.

### Changed
- **단일 정적 바이너리 백엔드 전환**: 백엔드를 Python(FastAPI/Uvicorn)에서 정적 Go 바이너리(`linux/amd64`, `linux/arm64`)로 전환하여 Python 가상환경(`.venv`, `pip`) 의존성을 제거하고 유휴 메모리 사용량을 대폭 절감했습니다(약 56~57MB → 9~12MB).
- **독립 `yt-dlp` zipapp 우선 설치 및 `/tmp` 고갈 방지**: `install.sh`가 `/tmp` 압축 해제 용량 고갈을 방지하기 위해 시스템 `python3` 기반 공식 zipapp을 `~/.local/bin/yt-dlp`에 우선 설치(미설치 시 standalone 바이너리 폴백)하도록 변경했습니다.
- **오디오 입력 소스 표시명 간소화**: `입력 소스 볼륨 제어`에서 내부 서비스명 괄호 표기를 제거해 `AirPlay 2`, `DLNA / UPnP`, `블루투스 오디오`, `내장 미디어`, `외부 입력`으로 정리했습니다.
- **패키지 정리(`autoremove`) 제거 및 캐시 정리 자동화**: 웹 UI의 `autoremove` 버튼을 제거하고 업그레이드 완료 시 안전한 캐시 정리(`apt-get clean`)를 자동 실행합니다.
- **모드별 권한 분리**: `install.sh`의 `sudoers` 설정을 `/etc/sudoers.d/010_music_dashboard`로 일원화하고 `dedicated` 모드에서만 호스트 전역 제어 권한과 USB 자동 마운트 규칙을 설치하도록 변경했습니다.

## [1.4.1] - 2026-11-29

### Fixed
- **AirPlay 재전환 시 무음 수정**: 블루투스 등으로 크로스페이드 전환된 뒤 AirPlay/DLNA를 다시 재생하면 볼륨이 0%로 시작해 소리가 나지 않던 문제를 수정했습니다.
- **연결 해제된 AirPlay 오표시 수정**: 스마트폰 연결이 끊긴 AirPlay가 `마스터 볼륨 제어`와 `현재 오디오 스트림`에 재생 중으로 남아 블루투스·유튜브 재생 상태가 가려지던 문제를 수정했습니다.
- **블루투스 정지 후 상태 잔존 수정**: PC에서 블루투스 재생을 정지해도 `마스터 볼륨 제어`에 블루투스가 남고 재생·중지 버튼이 모두 활성화되거나, 소리가 없는데 재생 중으로 표시되던 문제를 수정했습니다.

## [1.4.0] - 2026-11-28

### Added
- **USB 로컬 음원 재생 (`로컬 음악` 탭)**: 연결된 USB 저장장치의 폴더와 음원 파일(`FLAC`, `WAV`, `MP3`, `M4A`, `AAC`, `OGG`, `OPUS`, `DSF` 등)을 탐색하고, 개별/다중 파일 선택 또는 하위 폴더를 포함한 폴더 단위 재귀 재생·재생목록 추가, 이전/다음 곡·셔플·반복·탐색(Seek)·볼륨 제어를 지원합니다.
- **USB 자동 마운트 및 안전 제거(Unmount)**: `install.sh`에 `udev` 규칙과 전용 루트 헬퍼(`music-dashboard-usb-mount`)를 추가해 USB 메모리 연결·분리 시 장치 목록이 자동 갱신되며, 안전 제거 또는 분리 시 해당 USB의 재생 목록도 자동으로 정리됩니다.
- **로컬 음악 MCP 도구 확장**: `local_get_status`, `local_list_devices`, `local_browse`, `local_play`, `local_control` 도구 5종을 추가했습니다(총 35개).
- **다중 사용자용 추출·로딩 안내**: 유튜브 오디오 추출 또는 라디오 스트림 연결 중일 때 `오디오 제어` 탭의 `마스터 볼륨 제어` 카드 상단에도 진행 중 안내 문구를 표시해 여러 사용자가 동시에 접속해도 상태를 파악할 수 있습니다.
- **라이트 / 다크 / 시스템 테마 전환**: 상단 헤더 전원 버튼 왼쪽에 원클릭 순환 테마 버튼(`시스템 설정` → `라이트` → `다크`)을 추가했으며 기본값은 OS 시스템 설정을 따릅니다.

### Changed
- **7개 탭 구조 개편**: `패키지 업데이트` 기능을 `시스템 정보` 탭의 `관리자 암호 관리` 아래로 통합하고(업그레이드 가능 개수 배지는 `시스템 정보` 탭으로 이동), `로컬 음악` 탭을 `시스템 서비스` 왼쪽에 배치했습니다.
- **시스템 제어 카드 이동 및 헤더 간소화**: `SSH 원격 접속 관리`와 `MCP 서버 (Streamable HTTP)` 카드를 `시스템 서비스` 탭 상단으로 이동했고, 상단 헤더의 CPU 온도 배지를 제거했습니다. (`시스템 정보` 탭 내 CPU 온도 표시는 유지)

## [1.3.1] - 2026-11-28

### Added
- **관리 메뉴 잠금 및 대시보드 관리자 인증 범위 통합**: `시스템 서비스`, `패키지 업데이트`, `시스템 정보` 탭과 전원 관리·호스트 이름 변경·MCP 제어 진입 시 대시보드 관리자 암호(초기 기본값 `0000`, PBKDF2-SHA256 해시 저장) 세션을 사용하도록 통합했으며, `시스템 정보`의 `관리자 암호 관리` 카드에서 암호 변경 및 즉시 잠금을 지원합니다.
- **무차별 대입(Brute-Force) 잠금 보호**: 관리자 암호 및 SSH 시스템 비밀번호 검증 시 연속 5회 실패하면 동일 IP를 5분간 차단(`429`)하고 응답 지연을 적용합니다.
- **선택적 MCP Bearer 토큰 인증**: `MCP 서버 (Streamable HTTP)` 카드에 선택형 토큰 인증 토글(기본값: `꺼짐`), 토큰 복사 버튼, 토큰 재발급 기능을 추가했으며, 브라우저 `Origin` 헤더 검증을 적용했습니다.
- **핵심 자동 테스트(`pytest`) 및 설치 보안·경로 보강**: 인증·MCP·호스트명·크로스페이드 검증용 테스트와 아키텍처별 LADSPA 플러그인 경로 자동 탐지·`sudoers` 최소 권한 검증(`visudo -cf`)·호스트 이름 변경 전용 루트 헬퍼(`music-dashboard-set-hostname`)를 추가했습니다.

### Changed
- **시스템 관리자 vs 대시보드 관리자 역할 분리 (Breaking Change)**:
  - 리눅스 계정 비밀번호 인증은 오직 `SSH 원격 접속 관리`(`POST /api/system/ssh`)에만 사용하도록 범위를 명확히 분리했습니다.
  - `POST /api/system/hostname`, `POST /api/mcp/toggle`, `POST /api/mcp/port`, `POST /api/mcp/auth`, `POST /api/mcp/token/regenerate`는 리눅스 비밀번호 대신 대시보드 관리자 세션 토큰(`X-Admin-Token`)으로 인증하도록 변경했습니다.
- **보안 정책 강화**: 대시보드 메인 앱의 와일드카드 CORS 허용을 제거하고, Windows Mock 모드 테스트 비밀번호 하드코딩을 제거했으며, `install.sh`의 `sudoers` 권한을 관리 대상 시스템 서비스와 실제 사용 명령으로 축소했습니다.
- **프론트엔드 버전 고정 및 폴링 최적화**: Vue(`3.5.13`) 및 Lucide(`0.469.0`) CDN 버전을 고정하고, 브라우저가 백그라운드 상태(`hidden`)일 때 주기적 API 폴링을 일시 중단하도록 개선했습니다.

### Fixed
- **관리자 잠금 해제 시 `확인 중...` 멈춤 현상 수정**: `lucide@0.469.0` 아이콘 렌더링 시 DOM 노드를 직접 교체해 Vue 언마운트 오류가 발생하던 문제를 요소 직접 생성 방식으로 수정했습니다.
- **크로스페이드 중 블루투스 정지 버그 수정**: AVRCP 미지원 블루투스 기기 자동 전환 시 `run_cmd` 쉘 확장 미동작으로 음소거되지 않던 문제를 수정하고, 볼륨 설정 저장을 원자적 쓰기로 통일했습니다.

## [1.3.0] - 2026-11-28

### Added
- **실시간 볼륨 노멀라이저**: `swh-plugins` 기반 실시간 음량 평준화(`normalizer-audio.service`) 지원과 `Mono` 출력과의 동시 사용, Bitperfect 상태 메시지 동적 전환을 추가했습니다.
- **2초 크로스페이드 자동 전환 (기본값: ON)**: 재생 중인 소스가 있을 때 새 입력이 들어오면 기존 소스를 2초간 페이드아웃하며 자동 전환하고, 2초 이내 새 입력이 끊기거나 짧은 알림음인 경우 기존 출력을 자동 복구하며 기본 동시 믹싱 모드와 전환할 수 있습니다.
- **외부 입력(Line-In) 볼륨 제어 및 자동 일시중지/복구**: `pipewire_patchbay.service`가 구성된 기기에서 `외부 입력 (Line-In)` 볼륨·음소거·중지(음소거) 제어를 자동 표시하며, 디지털 음원 재생 시 Bitperfect 클럭 전환을 위해 자동 일시중지한 뒤 유휴 5초 후 자동 재개합니다.
- **웹 대시보드 호스트 이름 변경**: 상단 헤더의 편집 버튼에서 리눅스 계정 비밀번호 인증 후 호스트 이름을 변경할 수 있으며, AirPlay·DLNA·mDNS 기기 이름에도 즉시 반영됩니다(`POST /api/system/hostname`).
- **MCP 전용 포트 설정 및 도구 확장**: MCP 서버 포트(기본 `8100`, `1024~65535` 범위)를 웹에서 변경해 전용 포트로 서비스할 수 있으며 `audio_set_normalizer`, `audio_set_auto_switch` 도구를 추가했습니다(총 30개).
- **Developer 카드 추가**: `시스템 정보` 탭의 `오픈소스 라이선스 고지` 상단에 개발자 정보 카드를 추가했습니다.

### Changed
- **MCP 제어 보안 및 접속 주소 변경 (Breaking Change)**:
  - `POST /api/mcp/toggle` 및 `POST /api/mcp/port` 호출 시 리눅스 계정 비밀번호(`password`) 인증이 필수로 변경되었습니다.
  - MCP 접속 URL을 mDNS 제외 IP + 전용 포트(`http://<IP>:<PORT>/mcp`, 기본 `8100`) 기준으로 제공합니다.
- **시스템 정보 탭 및 헤더 UI 재구성**: `Mono`·`노멀라이저`·`자동 전환` 버튼을 `시스템 정보` 탭의 1줄 3열 카드로 이동·통합하고 `SSH 원격 접속 관리`를 토글 스위치 형태로 통일했으며, 상단 헤더의 `온라인` 배지와 OS 이름을 제거했습니다.
- **블루투스 연결 안정성 및 자동 동기화 개선**: 헤드리스 환경에서 PipeWire `Audio Sink` 프로필이 정상 등록되도록 개선하고, 페어링 검색 허용 시 `Discoverable`과 `Pairable`을 120초 타이머로 동시 적용하며, 블루투스 탭 3초 자동 동기화 및 실제 연결 상태 판별을 적용했습니다.

### Fixed
- **설치·Nginx 스크립트 및 모바일 UI 보정**: `install.sh`·`setup-nginx.sh`의 Nginx 설정 생성 및 경로 처리를 보완하고, 모바일·iOS 브라우저에서 DSP 상태 점과 정사각형 아이콘 버튼이 정상 표시되도록 보정했습니다.

## [1.2.0] - 2026-11-27

### Added
- **PipeWire 네이티브 블루투스 오디오 지원**: 기존 BlueALSA 환경뿐 아니라 `libspa-0.2-bluetooth`(WirePlumber `a2dp_sink`) 및 `bt-agent.service` 기반 Linux PC 환경에서도 블루투스 소스 인식, 볼륨·음소거 제어, 연결 상태 판별이 자동으로 동작하도록 확장
- **프로그램 버전 표시 및 오픈소스 라이선스 고지**: `시스템 정보` 탭 상단 카드에 프로그램 버전 표시를 추가하고, 하단에 `요약`과 `전문 보기 (THIRD_PARTY_LICENSES.md)`를 전환해 볼 수 있는 `오픈소스 라이선스 고지` 카드 및 조회 API(`GET /api/system/licenses`) 추가
- **브라우저 탭 파비콘(Favicon) 제공**: 대시보드 로고와 통일된 벡터 아이콘을 브라우저 탭에 표시

### Changed
- **MCP 서버 최초 설치 기본값 변경**: 보안 강화를 위해 최초 설치 시 Streamable HTTP MCP 서버(`/mcp`)의 기본 상태를 `ON`에서 `OFF`로 변경 (`시스템 정보` 탭에서 필요 시 활성화)
- **시스템 서비스 목록 환경 자동 적응**: `bluealsa.service`, `bluealsa-pipewire.service`, `bt-agent.service`가 실제 설치된 기기에서만 자동으로 표시되도록 개선
- **Bitperfect 배지 및 UI 타이틀 간소화**: `Bitperfect 지원 클럭` 우측 배지에 중복되던 샘플링레이트를 제거하고 재생 비트 해상도만 표시하도록 정리했으며, 브라우저 타이틀을 `Music Dashboard`로 변경하고 블루투스 입력 소스 표시명을 `블루투스 오디오 (A2DP)`로 통합

## [1.1.0] - 2026-11-26

### Added
- **모노 다운믹스(`Mono`) 출력 전환**: `오디오 제어` 탭 마스터 볼륨 카드에 `Mono` ON/OFF 토글 버튼 및 출력 장치 `Mono 경유` 배지 추가 (재부팅 후 상태 유지, 볼륨·음소거 동기화, 다중 출력 장치 전환 시 모노 유지 지원)
- **실시간 DAC 클럭·해상도 및 스트림 포맷 표시**: `Bitperfect 지원 클럭` 카드에 현재 DAC 출력 비트 해상도·클럭 배지와 활성 클럭 하이라이트 추가, `현재 오디오 스트림` 카드에 스트림별 원본 포맷(bit · kHz) 표기 추가
- **시스템 서비스 확장**: `시스템 서비스` 탭에 `mono-audio.service` 및 해당 유닛이 설치된 PC에서만 자동 표시되는 조건부 `pipewire_patchbay.service` 추가
- **MCP 도구 메타데이터 및 모노 제어 확장**: `audio_set_mono` 도구 추가 및 전체 28개 MCP 도구에 `annotations`(`readOnlyHint`, `destructiveHint`, `idempotentHint`) 제공

### Changed
- **SSH 인증 사용자명 동적 표시**: SSH 원격 접속 관리 모달에서 고정 계정명 대신 현재 대시보드 실행 계정명을 동적으로 표시하도록 개선
- **KBS 라디오 공식 API 직접 호출**: KBS 인터넷 라디오 스트림 조회 시 제3자 프록시를 거치지 않고 KBS 공식 온에어 API를 직접 호출하도록 변경
- **MCP 인터페이스 표준화 (Breaking Change)**:
  - Streamable HTTP(`/mcp`) 전송만 제공하도록 일원화하고 레거시 HTTP+SSE 엔드포인트(`/sse`, `/mcp/sse`, `/messages`, `/mcp/messages`) 제거
  - 오디오 제어 도구 6종 이름을 도메인 접두사 규칙에 맞게 변경 (`audio_get_status`, `audio_set_master_volume`, `audio_set_master_mute`, `audio_set_default_sink`, `audio_set_source_volume`, `audio_set_source_mute`)
  - 도구 실행 실패 시(`isError: true`) 원인 코드와 복구 힌트를 담은 구조화된 JSON 형식으로 반환하도록 변경

### Removed
- **중복 MCP 상태 카드 제거**: `시스템 서비스` 탭에 있던 MCP HTTP 서버 안내 카드를 제거하고 `시스템 정보` 탭으로 통합

## [1.0.0] - 2026-11-24

### Added
- **7개 탭 기반 리눅스 오디오 서버 웹 대시보드**: 오디오 제어, 유튜브 음악(`yt-dlp` + `mpv`), 한국 인터넷 라디오 16채널, 블루투스 관리, systemd 서비스 제어, APT 패키지 업데이트 WebSocket 콘솔, 시스템 리소스·SSH·전원 관리
- **HTTP MCP 서버**: AI 에이전트 연동을 위한 오디오·유튜브·라디오·블루투스·서비스·시스템 원격 제어 및 On/Off 관리
- **자동 설치 및 Nginx 공존 구성**: systemd user service·lingering·sudoers 자동 설정(`install.sh`) 및 단독/다중 서비스 환경 자동 판별 Nginx 리버스 프록시 설정(`setup-nginx.sh`)

[2.1.0]: https://github.com/zejykim/music-dashboard/compare/v2.0.1...v2.1.0
[2.0.1]: https://github.com/zejykim/music-dashboard/compare/v2.0.0...v2.0.1
[2.0.0]: https://github.com/zejykim/music-dashboard/compare/v1.4.1...v2.0.0
[1.4.1]: https://github.com/zejykim/music-dashboard/compare/v1.4.0...v1.4.1
[1.4.0]: https://github.com/zejykim/music-dashboard/compare/v1.3.1...v1.4.0
[1.3.1]: https://github.com/zejykim/music-dashboard/releases/tag/v1.3.1
