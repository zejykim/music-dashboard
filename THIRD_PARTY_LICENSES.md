# Third-Party Licenses

본 프로젝트에 사용된 외부 오픈소스 패키지, 프론트엔드 라이브러리 및 설치 스크립트를 통해 연계 설치·실행되는 시스템 도구의 라이선스 고지 목록입니다.

> [!NOTE]
> - 이 목록은 저장소의 [requirements.txt](requirements.txt), [static/index.html](static/index.html), [install.sh](install.sh), [setup-nginx.sh](setup-nginx.sh)를 기준으로 작성되었습니다.
> - Python 패키지는 설치 시 `pip`를 통해 내려받으며, 프론트엔드 라이브러리는 외부 CDN을 통해 로드됩니다. 시스템 도구(`mpv`, `nginx`, `swh-plugins`)는 OS 패키지 관리자(`apt-get`)로 별도 설치되어 독립 프로세스 또는 PipeWire 필터 체인으로 실행됩니다.

---

## 1. Python 런타임 의존성 (`requirements.txt`)

| 패키지명 | 버전 범위 | SPDX 라이선스 | 출처 URL | 저작권 고지 |
| :--- | :--- | :--- | :--- | :--- |
| `fastapi` | `>=0.110.0` | `MIT` | https://github.com/fastapi/fastapi | Copyright (c) 2018 Sebastián Ramírez |
| `uvicorn` (`uvicorn[standard]`) | `>=0.28.0` | `BSD-3-Clause` | https://github.com/encode/uvicorn | Copyright © 2017-present, Encode OSS Ltd. All rights reserved. |
| `pydantic` | `>=2.6.0` | `MIT` | https://github.com/pydantic/pydantic | Copyright (c) 2017 to present Pydantic Services Inc. and individual contributors |
| `psutil` | `>=5.9.8` | `BSD-3-Clause` | https://github.com/giampaolo/psutil | Copyright (c) 2009, Jay Loden, Dave Daeschler, Giampaolo Rodola |
| `websockets` | `>=12.0` | `BSD-3-Clause` | https://github.com/python-websockets/websockets | Copyright (c) Aymeric Augustin and contributors |
| `yt-dlp` | `>=2026.10.0` | `Unlicense` | https://github.com/yt-dlp/yt-dlp | Public Domain dedication (The Unlicense) |

---

## 2. 프론트엔드 라이브러리 (`static/index.html` CDN)

| 라이브러리명 | 사용 범위 | SPDX 라이선스 | 출처 URL | 저작권 고지 |
| :--- | :--- | :--- | :--- | :--- |
| Vue.js | `vue@3.5.13` (`vue.global.prod.js`) | `MIT` | https://github.com/vuejs/core | Copyright (c) 2018-present, Yuxi (Evan) You and Vue contributors |
| Tailwind CSS | `cdn.tailwindcss.com` | `MIT` | https://github.com/tailwindlabs/tailwindcss | Copyright (c) Tailwind Labs, Inc. |
| Lucide Icons | `lucide@0.469.0` | `ISC` | https://github.com/lucide-icons/lucide | Copyright (c) for portions of Lucide are held by Cole Bemis 2013-2023 as part of Feather (MIT). All other copyright (c) for Lucide are held by Lucide Contributors 2023. |

---

## 3. 연계 시스템 도구 (`install.sh`, `setup-nginx.sh`)

아래 소프트웨어는 본 저장소에 바이너리나 소스가 포함되지 않으며, Linux 설치 스크립트가 `apt-get`으로 설치한 뒤 별도 프로세스(CLI/Unix IPC 소켓/리버스 프록시)로 호출합니다.

| 패키지명 | 용도 | SPDX 라이선스 | 출처 URL | 저작권 고지 |
| :--- | :--- | :--- | :--- | :--- |
| `mpv` | 유튜브·인터넷 라디오 오디오 재생 엔진 | `GPL-2.0-or-later AND LGPL-2.1-or-later` | https://github.com/mpv-player/mpv | Copyright (c) mpv developers and contributors |
| `nginx` | 선택적 HTTP/WebSocket 리버스 프록시 | `BSD-2-Clause` | https://nginx.org/ | Copyright (C) 2002-2021 Igor Sysoev; Copyright (C) 2011-2025 Nginx, Inc. |
| `swh-plugins` | 실시간 볼륨 노멀라이저 LADSPA 컴프레서·리미터 플러그인 | `GPL-2.0-or-later` (`ladspa.h` 헤더 `LGPL-2.1-only`) | http://plugin.org.uk/ | Copyright (c) 2002-2003 Steve Harris and contributors |

> [!WARNING]
> **Copyleft 라이선스 안내 (`mpv`, `swh-plugins`)**: `mpv`와 `swh-plugins`에는 `GPL-2.0-or-later`(일부 컴포넌트/헤더 `LGPL-2.1`) 라이선스가 적용됩니다. 현재 구조에서는 두 패키지를 파이썬 코드에 정적·동적 링크하거나 바이너리를 함께 재배포하지 않고 OS 패키지로 분리 설치해 각각 독립 프로세스(`mpv` IPC 소켓) 및 별도 `pipewire` 필터 체인 서비스(`normalizer-audio.service`)로만 실행합니다. 향후 직접 링크하거나 바이너리를 번들 배포할 경우 GPL 의무 사항을 별도로 검토해야 합니다.
