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

임계값(기본 90%)을 넘으면 자동 알림이 옵니다.

외부 IP가 바뀌면 이전/현재 IP를 알려줍니다. `IP_CHECK_INTERVAL`(기본 300초)마다 확인하고, 마지막 IP는 `./data/last_ip.txt`에 저장되어 재시작 후에도 변경을 감지합니다. 첫 실행 때는 알림 없이 현재 IP만 기록합니다.

## 자원 공유 방식

- `pid: host`, `network_mode: host` : 호스트 프로세스·네트워크를 그대로 봄
- `/proc` → `/host/proc` (ro), `/` → `/host` (ro) : psutil이 호스트 값을 읽음
- 모두 읽기 전용이라 호스트를 변경하지 못함

## 참고

- Windows/macOS의 Docker Desktop은 호스트가 아니라 내부 Linux VM(WSL2 등)의 자원이 보입니다. Windows 자체 자원이 필요하면 컨테이너 대신 `python bot.py`를 직접 실행하세요 (`HOST_PROC`, `HOST_ROOT` 미설정 시 로컬 값 사용).
- CPU/메모리 사용량을 제한하고 싶으면 compose에 `deploy.resources.limits` 또는 `cpus`, `mem_limit`를 추가하세요.
