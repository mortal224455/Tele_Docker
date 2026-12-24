"""런타임 설정 저장소.

우선순위: 웹 설정 페이지에서 저장한 값(SETTINGS_FILE) > .env(환경변수) > 기본값.
표준 라이브러리만 사용합니다.
"""
import json
import logging
import os
import threading

log = logging.getLogger("sysbot.settings")

SETTINGS_FILE = os.getenv("SETTINGS_FILE", "/data/settings.json")

# key: (환경변수 이름, 종류, 기본값, 최솟값, 최댓값)
# 종류: "float" | "int" | "bool" | "url" | "secret"
SCHEMA: dict[str, tuple] = {
    "alert_cpu": ("ALERT_CPU", "float", 90, 1, 100),
    "alert_ram": ("ALERT_RAM", "float", 90, 1, 100),
    "alert_interval": ("ALERT_INTERVAL", "int", 60, 10, 86400),
    "alert_cooldown": ("ALERT_COOLDOWN", "int", 900, 0, 604800),
    "ip_check_interval": ("IP_CHECK_INTERVAL", "int", 300, 30, 86400),
    "gotify_url": ("GOTIFY_URL", "url", "", None, None),
    "gotify_token": ("GOTIFY_TOKEN", "secret", "", None, None),
    "gotify_priority": ("GOTIFY_PRIORITY", "int", 5, 0, 10),
    "gotify_alert_priority": ("GOTIFY_ALERT_PRIORITY", "int", 8, 0, 10),
    "gotify_verify_tls": ("GOTIFY_VERIFY_TLS", "bool", True, None, None),
}

_FALSE = ("0", "false", "no", "off")


def _norm_url(v: str) -> str:
    v = v.strip().rstrip("/")
    if v and not v.startswith(("http://", "https://")):
        v = "http://" + v
    return v


def _coerce(key: str, raw):
    """값 검증/변환. 잘못된 값이면 ValueError."""
    _, kind, _, lo, hi = SCHEMA[key]
    if kind == "bool":
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() not in _FALSE
    if kind in ("url", "secret"):
        s = str(raw).strip()
        if kind == "url":
            s = _norm_url(s)
            if s and "://" in s and not s.split("://", 1)[1]:
                raise ValueError("주소가 올바르지 않습니다")
        if any(c in s for c in "\r\n"):
            raise ValueError("줄바꿈은 넣을 수 없습니다")
        return s
    num = float(raw) if kind == "float" else int(float(raw))
    if num != num:  # NaN
        raise ValueError("숫자가 아닙니다")
    if num < lo or num > hi:
        raise ValueError(f"{lo} ~ {hi} 사이여야 합니다")
    return num


class Settings:
    def __init__(self, path: str = SETTINGS_FILE):
        self._path = path
        self._lock = threading.RLock()
        self._v: dict = {}
        self.reload()

    # ---- 읽기 -------------------------------------------------------------
    def __getattr__(self, name: str):
        v = self.__dict__.get("_v")
        if v is not None and name in v:
            return v[name]
        raise AttributeError(name)

    @property
    def gotify_enabled(self) -> bool:
        return bool(self._v["gotify_url"] and self._v["gotify_token"])

    def _env_defaults(self) -> dict:
        out = {}
        for key, (env, kind, default, *_r) in SCHEMA.items():
            raw = os.getenv(env)
            if raw is None or raw.strip() == "" and kind not in ("url", "secret"):
                out[key] = default
                continue
            try:
                out[key] = _coerce(key, raw)
            except (ValueError, TypeError) as e:
                log.warning("환경변수 %s 값이 올바르지 않아 기본값을 씁니다: %s", env, e)
                out[key] = default
        return out

    def _file_values(self) -> dict:
        try:
            with open(self._path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            log.warning("설정 파일을 읽지 못했습니다 (%s): %s", self._path, e)
            return {}
        out = {}
        for key, raw in (data if isinstance(data, dict) else {}).items():
            if key not in SCHEMA:
                continue
            try:
                out[key] = _coerce(key, raw)
            except (ValueError, TypeError) as e:
                log.warning("설정 파일의 %s 값을 무시합니다: %s", key, e)
        return out

    def reload(self) -> None:
        with self._lock:
            v = self._env_defaults()
            v.update(self._file_values())
            self._v = v

    # ---- 쓰기 -------------------------------------------------------------
    def update(self, changes: dict) -> dict:
        """검증 후 저장. 항목별 오류 {key: 메시지} 를 돌려주며, 오류가 하나라도 있으면 아무것도 저장하지 않는다."""
        errors: dict = {}
        clean: dict = {}
        for key, raw in changes.items():
            if key not in SCHEMA:
                continue
            try:
                clean[key] = _coerce(key, raw)
            except (ValueError, TypeError) as e:
                errors[key] = str(e) or "값이 올바르지 않습니다"
        if errors:
            return errors
        with self._lock:
            saved = self._file_values()
            saved.update(clean)
            try:
                self._write(saved)
            except OSError as e:
                log.warning("설정 파일 저장 실패: %s", e)
                return {"_": f"설정 파일을 저장하지 못했습니다: {e}"}
            nv = dict(self._v)
            nv.update(clean)
            self._v = nv
        return {}

    def reset(self) -> None:
        """웹에서 저장한 값을 모두 지우고 .env 값으로 되돌린다."""
        with self._lock:
            try:
                os.remove(self._path)
            except FileNotFoundError:
                pass
            self.reload()

    def _write(self, data: dict) -> None:
        os.makedirs(os.path.dirname(self._path) or ".", exist_ok=True)
        tmp = self._path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # 토큰이 들어 있으니 본인만 읽기
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self._path)

    # ---- 화면용 -----------------------------------------------------------
    def snapshot(self) -> dict:
        """웹 화면에 보여 줄 값. 토큰은 값 대신 설정 여부만."""
        v = dict(self._v)
        v["gotify_token_set"] = bool(v.pop("gotify_token"))
        return v
