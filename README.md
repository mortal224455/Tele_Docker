# Telegram 시스템 모니터 봇 (Docker)

호스트의 CPU / RAM / 디스크 / 네트워크 / 프로세스를 텔레그램으로 확인하는 봇.

## 실행

1. @BotFather 에서 봇 생성 후 토큰 발급
2. `cp .env.example .env` 후 `BOT_TOKEN` 입력
3. `docker compose up -d --build`
4. 봇에게 `/start` 전송 → 권한 없음 메시지에 표시된 id를 `.env`의 `ALLOWED_USER_IDS`에 넣고 `docker compose up -d` 로 재시작

## 명령어

| 명령 | 내용 |
|---|---|
| /status | CPU·RAM·디스크·업타임 요약 |
| /cpu /ram /disk /net | 개별 조회 |
| /top | CPU/RAM 상위 프로세스 |
| /uptime | 호스트·봇 가동시간 |
| /ip | 외부 IP + 내부 IP |
| /gotifytest | Gotify 연결 테스트 (Gotify로만 테스트 메시지 전송) |

임계값(기본 90%)을 넘으면 자동 알림이 옵니다.

외부 IP가 바뀌면 이전/현재 IP를 알려줍니다. `IP_CHECK_INTERVAL`(기본 300초)마다 확인하고, 마지막 IP는 `./data/last_ip.txt`에 저장되어 재시작 후에도 변경을 감지합니다. 첫 실행 때는 알림 없이 현재 IP만 기록합니다.

## Gotify 알림

자원 사용률 경고와 외부 IP 변경 알림을 텔레그램과 함께 [Gotify](https://gotify.net)로도 보냅니다.

1. Gotify 웹에서 **APPS → CREATE APPLICATION** 으로 앱을 만들고 토큰을 복사 (클라이언트 토큰이 아니라 앱 토큰)
2. `.env` 에 `GOTIFY_URL`(예: `http://192.168.0.10:8080`)과 `GOTIFY_TOKEN` 입력
3. `docker compose up -d` 로 재시작 후 텔레그램에서 `/gotifytest` 로 확인

- 두 값이 모두 있어야 켜지고, 비워 두면 기존처럼 텔레그램만 사용합니다.
- 한쪽 채널이 실패해도 다른 쪽은 그대로 전송됩니다.
- 토큰은 URL이 아니라 `X-Gotify-Key` 헤더로 전송합니다.
- `ALLOWED_USER_IDS` 를 비워 두어도 Gotify 만으로 알림을 받을 수 있습니다. (명령어는 허용된 사용자만 사용 가능)
- 컨테이너가 `network_mode: host` 이므로 Gotify 가 같은 서버의 다른 컨테이너여도 `localhost:<공개 포트>` 로 접속할 수 있습니다.

## 설정 웹페이지

경고 기준·확인 주기, IP 감시 주기, Gotify 를 브라우저에서 바꿉니다. **저장하면 재시작 없이 바로 적용**됩니다.

1. `.env` 에 `WEB_PASSWORD` 를 넣고 `docker compose up -d --build` (비워 두면 웹페이지는 꺼진 채로 둡니다)
2. 브라우저에서 `http://서버주소:8765` 접속 → 사용자 `admin`(`WEB_USER`), 비밀번호는 `WEB_PASSWORD`

| 항목 | 설명 |
|---|---|
| CPU / RAM 경고 기준 | 이 값 이상이면 알림 (1~100%) |
| 확인 주기 / 재전송 간격 | 자원 확인 간격(최소 10초), 같은 알림을 다시 보내기까지의 시간 |
| IP 확인 주기 | 외부 IP 변경 확인 간격(최소 30초) |
| Gotify | 서버 주소, 앱 토큰, 우선순위, https 인증서 검증, 테스트 전송 |

- 웹에서 저장한 값은 `./data/settings.json` 에 저장되고 **`.env` 보다 우선**합니다. `.env 값으로 되돌리기` 버튼으로 웹 설정을 지울 수 있습니다.
- 앱 토큰은 화면에 다시 보여 주지 않습니다. 입력란을 비워 두면 지금 값을 유지하고, `저장된 토큰 지우기`를 체크하면 삭제합니다.
- 봇 토큰(`BOT_TOKEN`)과 허용 사용자(`ALLOWED_USER_IDS`)는 보안상 웹에서 바꾸지 않고 `.env` 로만 설정합니다.
- 포트는 `WEB_PORT`(기본 8765), 같은 PC 에서만 열려면 `WEB_HOST=127.0.0.1` 입니다. `network_mode: host` 라서 별도의 포트 매핑은 필요 없습니다.
- **주의:** 주소는 `http` 이고 로그인은 Basic 인증이라 비밀번호가 암호화되지 않습니다. 집/사내망처럼 믿을 수 있는 곳에서만 쓰고, 인터넷에 열려면 HTTPS 리버스 프록시나 VPN 뒤에 두세요.

## 자원 공유 방식

- `pid: host`, `network_mode: host` : 호스트 프로세스·네트워크를 그대로 봄
- `/proc` → `/host/proc` (ro), `/` → `/host` (ro) : psutil이 호스트 값을 읽음
- 모두 읽기 전용이라 호스트를 변경하지 못함

## 참고

- Windows/macOS의 Docker Desktop은 호스트가 아니라 내부 Linux VM(WSL2 등)의 자원이 보입니다. Windows 자체 자원이 필요하면 컨테이너 대신 `python bot.py`를 직접 실행하세요 (`HOST_PROC`, `HOST_ROOT` 미설정 시 로컬 값 사용).
- CPU/메모리 사용량을 제한하고 싶으면 compose에 `deploy.resources.limits` 또는 `cpus`, `mem_limit`를 추가하세요.
