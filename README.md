# 🎵 Music Dashboard

Debian / Ubuntu 기반 **리눅스 오디오 스트리밍 서버(라즈베리 파이 및 일반 Linux PC)** 를 위한 웹 관리 콘솔(Web GUI Dashboard)과 **Streamable HTTP MCP(Model Context Protocol) 서버**입니다.

스마트폰·태블릿·PC 브라우저에서 마스터 볼륨과 통합 재생 제어, 모노/스테레오 출력 전환, 유튜브 음악, 한국 인터넷 라디오, 블루투스, 백엔드 서비스, APT 패키지 업데이트, 시스템/SSH/MCP 접속 상태를 원클릭으로 관리할 수 있으며, AI 에이전트를 통한 원격 제어도 지원합니다.

---

## 🌟 주요 기능 (7개 탭 구성)

### 1. 🎧 오디오 제어 (`audio`)
* **마스터 볼륨 & 통합 재생 컨트롤**:
  * 터치 친화적 마스터 볼륨 슬라이더(0~100%), 프리셋(20/40/60/80%), 음소거 토글
  * 마스터 볼륨 카드 상단의 **통합 재생 컨트롤(`재생` / `일시정지` / `중지`)** 및 현재 활성 소스 배지·곡/채널명 표시
    * **유튜브 음악 / 라디오 / 로컬 음악**: 재생·일시정지·중지 전체 제어 및 대기 시 최근 곡/채널 바로 재개
    * **다중 사용자 추출·로딩 안내**: 유튜브 오디오 추출 또는 라디오 스트림 연결 중일 때 마스터 볼륨 카드 상단에도 진행 상태를 표시
    * **블루투스**: D-Bus(`MediaPlayer1` / `MediaControl1`) 기반 AVRCP 원격 제어 및 기기명 표시, PipeWire PCM 샘플링 기반 무음 대기 자동 필터링
    * **AirPlay 2 / DLNA / Line-In**: 활성 스트리밍 감지 및 `중지` 버튼 지원 (`Line-In` 중지 시 음소거)
  * **2초 크로스페이드 자동 전환 (`시스템 정보` 탭에서 ON/OFF, 기본값 `ON`)**: 재생 중인 소스가 있을 때 새 입력이 들어오면 2초간 페이드아웃하며 자동 전환하고, 2초 이내 새 입력이 끊기거나 짧은 알림음인 경우 기존 출력을 자동 복구 (OFF 시 PipeWire 기본 동시 믹싱)
* **입력 소스 볼륨 제어**:
  * `AirPlay 2 (Shairport-Sync)`, `DLNA / UPnP (GMediaRender)`, `블루투스 오디오 (A2DP)`(BlueALSA 및 PipeWire 네이티브 자동 지원), `내장 미디어 (유튜브 / 라디오 / 로컬)` 및 `외부 입력 (Line-In)`(`pipewire_patchbay.service` 설치 시 자동 표시)의 개별 음량·음소거를 조절하고 WirePlumber 설정과 동기화
  * `Line-In`이 구성된 환경에서는 디지털 음원 재생 시작 시 Bitperfect 클럭 전환을 위해 자동으로 일시중지하고, 디지털 재생 종료 후 유휴 5초 뒤에 자동 복구
* **출력 장치(Sink) & Bitperfect / 스트림 모니터**:
  * 다중 오디오 출력 싱크 실시간 전환 (`Mono`·`노멀라이저` 활성화 시 경유 상태 표시 및 출력 장치 전환 시에도 체인 유지)
  * **Bitperfect 지원 클럭**: 현재 DAC의 실제 출력 비트 해상도(bit) 배지 표시 및 지원 클럭 목록 중 재생 중인 클럭 하이라이트 (`Mono` 또는 `노멀라이저` 활성 시 DSP 리샘플링 경유 상태 안내)
  * **현재 오디오 스트림**: 재생 중인 각 입력 스트림의 원본 포맷(비트 깊이 · 샘플레이트) 개별 표시

### 2. ▶️ 유튜브 음악 (`youtube`)
* **`yt-dlp` + `mpv` 오디오 전용 스트리밍**: 영상 디코딩 없이 최고 음질 오디오 스트림(`-f bestaudio/ba`)만 서버 스피커로 재생
* **스마트 검색 & 직접 재생**: 키워드 검색 또는 YouTube URL/영상 ID 입력으로 즉시 재생
* **재생 제어 및 보관함**: 타임바 탐색(Seek), 일시정지/중지, 플레이어 볼륨 조절, 최근 재생 기록(최대 30곡) 및 즐겨찾기 관리
* **엔진 업데이트**: 가상환경 내 `yt-dlp` 버전 조회 및 원클릭 최신 버전 업그레이드

### 3. 📻 라디오 (`radio`)
* **국내 주요 16개 인터넷 라디오 채널 지원**:
  * **KBS**: 1FM(클래식FM), 2FM(쿨FM), 제1라디오, 제2라디오(해피FM)
  * **MBC**: FM4U, 표준FM, 올댓뮤직
  * **SBS**: 파워FM, 러브FM, 고릴라디오M
  * **CBS / EBS / 기타**: CBS 음악FM, CBS 표준FM, EBS FM, TBS FM, TBN 한국교통방송, 국악방송
* **동적 스트림 주소 해석**: KBS·MBC·SBS 공식 API에서 실시간 스트림(`.m3u8`) 주소를 직접 획득해 `mpv`로 재생

### 4. 📶 블루투스 (`bluetooth`)
* **컨트롤러 자동 복구 & 120초 페어링 보안**: 페어링 검색 허용 시 `Discoverable`과 `Pairable`을 120초 타이머로 동시에 열어 외부 기기 연결 후 자동으로 닫히며, 컨트롤러 전원이 꺼져 있으면 자동으로 활성화
* **헤드리스 A2DP Sink 자동 구성 & 주변 기기 스캔**: PipeWire 환경에서 로그인 세션 없이도 `Audio Sink` 프로필이 활성화되며, 대시보드에서 직접 주변 블루투스 기기를 검색하고 페어링·신뢰(`trust`)·연결 실행
* **실시간 자동 동기화 & 등록 기기 관리**: 블루투스 탭이 열려 있는 동안 3초 주기로 기기 목록과 실제 연결 상태(BlueALSA PCM 또는 PipeWire 네이티브 블루투스 오디오 노드 기준)를 자동 동기화하며 연결·해제·기기 삭제 지원

### 5. 💾 로컬 음악 (`local`)
* **USB 자동 마운트 & 안전 제거**: USB 저장장치 연결 시 `udev` 규칙으로 자동 마운트되며, 미마운트 장치 수동 마운트 및 안전 제거(Unmount) 지원
* **폴더 브라우저 & 다중·재귀 선택**: 마운트된 USB 폴더를 탐색하며 개별/다중 파일 선택 또는 하위 폴더를 포함한 폴더 단위 재귀 재생·재생목록 추가 지원 (`FLAC`, `WAV`, `MP3`, `M4A`, `AAC`, `OGG`, `OPUS`, `DSF` 등)
* **재생목록 및 트랜스포트**: 현재 재생목록 관리(트랙 이동·개별 삭제·초기화), 이전/다음 곡, 셔플, 반복(`끄기`/`전체`/`1곡`), 타임바 탐색(Seek) 및 오디오 제어 탭과 크로스페이드 연동

### 6. 🧩 시스템 서비스 (`services`)
* **SSH 원격 접속 관리 (시스템 계정 인증)**: 상단 토글 스위치 클릭 시 대시보드 실행 리눅스 계정의 비밀번호 검증(`sudo -k -S true`)을 거쳐 SSH 서비스(`ssh`) 제어
* **MCP 서버 (Streamable HTTP)**: 대시보드 관리자 세션으로 On/Off·포트 변경(`1024~65535`, 기본 `8100`)·**선택적 Bearer 토큰 인증(기본값: 꺼짐)** 및 토큰 복사/재발급 제어 (최초 설치 기본값: `OFF`)
* 주요 오디오·스트리밍 데몬 상태 모니터링 및 원클릭 **시작 / 중지 / 재시작**:
  * 유저 서비스: `shairport-sync`, `gmediarender`, `pipewire`, `wireplumber`, `mono-audio`, `normalizer-audio`, 선택적 `bluealsa-pipewire`·`pipewire_patchbay`(설치된 기기에서만 자동 표시)
  * 시스템 서비스: `nqptp`, `bluetooth`, 선택적 `bluealsa`·`bt-agent`(설치된 기기에서만 자동 표시)

### 7. 💻 시스템 정보 (`system`)
* **관리 메뉴 잠금 보호 (기본 암호: `0000`)**: `시스템 서비스`, `시스템 정보`, 상단 **호스트 이름 변경**, **전원 관리** 진입 시 대시보드 관리자 암호 인증을 거치며(세션 30분 유지), `시스템 정보`의 `관리자 암호 관리` 카드에서 암호 변경·즉시 잠금 가능
* CPU 사용률, CPU 온도, RAM·디스크 사용량, 가동 시간(Uptime), 운영체제, 네트워크 IP 주소, 프로그램 버전 실시간 표시
* **호스트 이름 변경 (상단 헤더 편집 버튼)**: 대시보드 관리자 인증 상태에서 상단 호스트 이름 옆 연필 아이콘으로 호스트 이름을 변경할 수 있으며, AirPlay 2·DLNA·mDNS·블루투스 기기 이름에도 함께 반영
* **오디오 출력 및 전환 설정 (1줄 3열)**: `Mono` 다운믹스, 실시간 볼륨 `노멀라이저`(`swh-plugins`), 새 입력 `자동 전환`(2초 크로스페이드, 기본값 `ON`)을 한 줄에서 ON/OFF 제어
* **시스템 및 패키지 업데이트 관리 (`apt`)**: `관리자 암호 관리` 아래에 통합되어 저장소 확인(`apt update`), 비대화형 일괄 업그레이드(`dist-upgrade`), 불필요한 패키지 정리(`autoremove`), 재부팅 필요 감지 배너 및 실시간 WebSocket 터미널 콘솔을 제공
* **테마 전환 & 헤더 바로가기**: 상단 좌측 음표 아이콘 클릭 시 `오디오 제어` 첫 화면으로 이동하며, 상단 우측 전원 버튼 왼쪽 아이콘으로 `시스템 설정`(기본) → `라이트` → `다크` 테마를 원클릭 전환 가능
* **Developer & 오픈소스 라이선스 고지**: 개발자 정보와 사용된 외부 라이브러리 및 시스템 도구의 라이선스 요약·전문 보기(`THIRD_PARTY_LICENSES.md`) 제공
* **전원 관리**: 상단 전원 버튼으로 관리자 인증 후 시스템 재부팅 및 안전 종료 지원

---

## 🤖 Streamable HTTP MCP 서버

표준 **Streamable HTTP** 전용 MCP 서버가 내장되어 있어, Claude Desktop, Cursor, Gemini CLI 등 MCP 지원 AI 에이전트에서 음악 서버를 직접 제어할 수 있습니다. (보안을 위해 최초 설치 시 `OFF` 상태이며, `시스템 서비스` 탭에서 대시보드 관리자 인증 후 켜거나 포트·토큰 인증을 설정할 수 있습니다.)

* **엔드포인트**:
  * **Streamable HTTP**: 전용 포트 `http://<서버_IP>:<MCP_PORT>/mcp` (기본 포트 `8100`, `POST`, `GET`, `DELETE`, `Mcp-Session-Id` 지원)
  * **서버 정보 조회**: `GET /api/mcp/info`
* **제공 기능**:
  * **도구 (`tools`, 총 35개)**: 오디오(`audio_*`, `media_transport_control`, `audio_set_mono`, `audio_set_normalizer`, `audio_set_auto_switch` 포함), 유튜브(`youtube_*`), 라디오(`radio_*`), 블루투스(`bluetooth_*`), 로컬 음악(`local_*`), 서비스(`services_*`), 시스템(`system_get_info`) 제어 및 조회 (`ToolAnnotations` 메타데이터 포함)
  * **리소스 (`resources`, 2개)**: `musicbox://status/overview`, `musicbox://radio/channels`
  * **프롬프트 (`prompts`, 2개)**: `dj_assistant`, `system_health_check`

#### 클라이언트 연결 설정 예시
```json
{
  "mcpServers": {
    "musicbox": {
      "url": "http://<서버_IP>:8100/mcp"
    }
  }
}
```
*(포트는 `시스템 정보` 탭의 `MCP 서버 (Streamable HTTP)` 카드에서 변경 가능)*

---

## 🚀 설치 및 실행

### 사전 요구사항
* **운영체제**: Debian / Ubuntu 계열 Linux (라즈베리 파이 3B 이상 또는 x86_64/arm64 PC)
  *(Windows 환경에서는 UI·API 확인용 Mock 모드로 동작하며 실제 오디오/시스템 제어는 수행되지 않습니다.)*
* **기본 오디오 환경**: `pipewire`, `pipewire-pulse`, `wireplumber`, `pipewire-bin`(`pw-record`, `pw-link`), `pulseaudio-utils`(`pactl`)
* **선택 스트리밍 백엔드** (`시스템 서비스` 탭 연동 시): `shairport-sync`, `nqptp`, `gmediarender`, PipeWire 네이티브 블루투스(`libspa-0.2-bluetooth`, `bluez-tools`의 `bt-agent`) 또는 `bluez-alsa-utils`(`bluealsa`, `bluealsa-aplay`)

### 1. 자동 설치 (권장)

```bash
git clone https://github.com/zejykim/music-dashboard.git ~/music-dashboard
cd ~/music-dashboard
chmod +x install.sh
./install.sh
```

`install.sh`는 다음을 순서대로 구성합니다:
1. 백엔드 포트(`APP_PORT`, 기본 `8000`) 충돌 확인 및 설정
2. 시스템 패키지 설치 (`python3-pip`, `python3-venv`, `mpv`, `swh-plugins`)
3. `.venv` 가상환경 생성 및 Python 의존성 설치 (`requirements.txt`)
4. `/etc/sudoers.d/010_music_server_dashboard`, `/usr/local/sbin/music-dashboard-set-hostname`, `/usr/local/sbin/music-dashboard-usb-mount` 및 USB 자동 마운트 `udev` 규칙 등록 (패키지 업데이트·전원·서비스·블루투스·호스트 이름 변경·USB 마운트 제어용)
5. 사용자 systemd 서비스(`music-dashboard.service`, `normalizer-audio.service`), 헤드리스 PipeWire 블루투스 수신 설정(`51-bluez-receiver.conf`, BlueALSA 미설치 환경) 등록 및 `loginctl enable-linger` 활성화
6. 선택적 Nginx 리버스 프록시 연동 (`setup-nginx.sh`)

### 2. Nginx 설정만 단독 재실행하기

포트나 호스트명을 변경해 Nginx 리버스 프록시만 다시 설정하려면 `setup-nginx.sh`를 단독 실행할 수 있습니다. 기존에 다른 Nginx 사이트가 있으면 삭제하지 않고 호스트명 또는 별도 포트 분기로 공존 구성하며, 80포트를 다른 웹서버가 점유 중이면 자동으로 건너뜁니다.

```bash
chmod +x setup-nginx.sh
APP_PORT=8000 NGINX_SERVER_NAME=musicbox.local ./setup-nginx.sh
```

### 3. 수동 실행 (개발 및 테스트용)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

---

## ⚙️ 설치 스크립트 환경변수 옵션

비대화형 실행이나 기본값 오버라이드가 필요할 때 다음 환경변수를 사용할 수 있습니다.

| 변수명 | 기본값 | 적용 스크립트 | 설명 |
| :--- | :--- | :--- | :--- |
| `APP_PORT` | `8000` | `install.sh`, `setup-nginx.sh` | FastAPI 백엔드 리슨 포트 |
| `SETUP_NGINX` | `yes` | `install.sh` | 설치 중 `setup-nginx.sh` 연동 여부 (`yes` / `no`) |
| `NGINX_COEXIST_MODE` | `1` | `setup-nginx.sh` | 다중 사이트 공존 시 분기 방식 (`1`: 호스트명, `2`: 별도 포트) |
| `NGINX_SERVER_NAME` | `$(hostname).local` | `setup-nginx.sh` | 호스트명 분기 시 사용할 `server_name` |
| `NGINX_LISTEN_PORT` | `8081` | `setup-nginx.sh` | 별도 포트 분기 시 사용할 Nginx 포트 |

---

## 📄 관련 문서 및 라이선스

* 변경 이력: [CHANGELOG.md](CHANGELOG.md)
* 개발자·유지보수 컨텍스트: [AGENTS.md](AGENTS.md)
* 외부 오픈소스 라이선스 고지: [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)
* 본 프로젝트 자체 코드에는 별도 라이선스를 적용하지 않았으며, 사용된 외부 라이브러리 및 시스템 도구의 라이선스는 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)에서 확인할 수 있습니다.
* 유튜브 및 인터넷 라디오 스트림 재생 기능은 개인·비상업적 용도를 전제로 하며, 각 플랫폼 및 방송사의 이용약관을 준수해야 합니다.
