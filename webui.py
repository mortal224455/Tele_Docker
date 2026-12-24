"""간단한 설정 웹페이지 (표준 라이브러리만 사용).

- WEB_PASSWORD 가 설정되어 있어야 켜집니다. (HTTP Basic 인증)
- 폼에는 서버 시작 때 만든 CSRF 토큰이 들어 있고, 저장/테스트 요청마다 확인합니다.
- 텔레그램 허용 사용자(ALLOWED_USER_IDS)와 봇 토큰은 보안상 웹에서 바꾸지 않습니다.
"""
import base64
import hmac
import html
import logging
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

log = logging.getLogger("sysbot.web")

MAX_BODY = 16 * 1024

# (key, 라벨, 입력 종류, 도움말, 단위)
GROUPS = [
    (
        "자원 경고",
        [
            ("alert_cpu", "CPU 경고 기준", "number", "이 값 이상이면 알림", "%"),
            ("alert_ram", "RAM 경고 기준", "number", "이 값 이상이면 알림", "%"),
            ("alert_interval", "확인 주기", "number", "자원 사용률을 확인하는 간격 (최소 10)", "초"),
            ("alert_cooldown", "같은 알림 재전송 간격", "number", "한 번 보낸 뒤 이 시간 동안은 다시 보내지 않음", "초"),
        ],
    ),
    (
        "외부 IP 감시",
        [
            ("ip_check_interval", "확인 주기", "number", "외부 IP가 바뀌었는지 보는 간격 (최소 30)", "초"),
        ],
    ),
    (
        "Gotify 알림",
        [
            ("gotify_url", "서버 주소", "text", "예: http://192.168.0.10:8080 (비우면 Gotify 끔)", ""),
            ("gotify_token", "앱 토큰", "password", "비워 두면 지금 값을 유지합니다", ""),
            ("gotify_priority", "기본 우선순위", "number", "0 ~ 10", ""),
            ("gotify_alert_priority", "자원 경고 우선순위", "number", "0 ~ 10", ""),
            ("gotify_verify_tls", "https 인증서 검증", "checkbox", "자체 서명 인증서면 끄세요", ""),
        ],
    ),
]

CSS = """
:root{color-scheme:light dark;--bg:#f4f5f7;--card:#fff;--fg:#1f2937;--mut:#6b7280;--line:#e5e7eb;--acc:#2563eb;--err:#dc2626;--ok:#16a34a}
@media(prefers-color-scheme:dark){:root{--bg:#111318;--card:#1a1d24;--fg:#e5e7eb;--mut:#9ca3af;--line:#2b303a;--acc:#60a5fa;--err:#f87171;--ok:#4ade80}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,"Noto Sans KR",sans-serif}
main{max-width:640px;margin:0 auto;padding:20px 16px 48px}h1{font-size:20px;margin:8px 0 4px}p.sub{margin:0 0 16px;color:var(--mut);font-size:13px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:6px 16px 10px;margin:14px 0}
.card h2{font-size:14px;margin:12px 0 4px;color:var(--mut);font-weight:600}
.row{display:grid;grid-template-columns:1fr auto;gap:2px 12px;align-items:center;padding:10px 0;border-top:1px solid var(--line)}
.row:first-of-type{border-top:0}.row label{font-weight:500}.row small{grid-column:1;color:var(--mut);font-size:12px}
.row .in{grid-row:1/3;grid-column:2;display:flex;align-items:center;gap:6px}
input[type=number],input[type=text],input[type=password]{width:170px;padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);font:inherit}
input[type=checkbox]{width:20px;height:20px}.unit{color:var(--mut);font-size:13px;min-width:18px}
.err{grid-column:1/3;color:var(--err);font-size:12px}
.btns{display:flex;gap:8px;flex-wrap:wrap;margin-top:6px}
button{padding:10px 16px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--fg);font:inherit;cursor:pointer}
button.pri{background:var(--acc);border-color:var(--acc);color:#fff}
.msg{padding:10px 14px;border-radius:8px;margin:12px 0;font-size:14px;border:1px solid var(--line);background:var(--card)}
.msg.ok{border-color:var(--ok)}.msg.bad{border-color:var(--err)}
.stat{display:flex;gap:16px;color:var(--mut);font-size:13px;margin:0 0 4px;flex-wrap:wrap}.stat b{color:var(--fg)}
@media(max-width:480px){input[type=number],input[type=text],input[type=password]{width:130px}}
"""


def _page(cfg, token: str, status: dict, notice: tuple | None, errors: dict, form: dict | None) -> str:
    snap = cfg.snapshot()
    e = html.escape
    out = [
        "<!doctype html><html lang='ko'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        "<title>시스템 모니터 봇 설정</title>",
        f"<style>{CSS}</style></head><body><main>",
        "<h1>시스템 모니터 봇 설정</h1>",
        "<p class='sub'>저장하면 바로 적용됩니다. 봇을 다시 시작할 필요가 없습니다.</p>",
    ]
    if status:
        out.append(
            "<div class='stat'>"
            + "".join(f"<span>{e(k)} <b>{e(v)}</b></span>" for k, v in status.items())
            + "</div>"
        )
    if notice:
        out.append(f"<div class='msg {'ok' if notice[0] else 'bad'}'>{e(notice[1])}</div>")
    out.append(f"<form method='post' action='/save'><input type='hidden' name='csrf' value='{e(token)}'>")
    for title, fields in GROUPS:
        out.append(f"<section class='card'><h2>{e(title)}</h2>")
        for key, label, kind, help_, unit in fields:
            val = (form or {}).get(key, snap.get(key))
            err = errors.get(key)
            out.append(f"<div class='row'><label for='{key}'>{e(label)}</label><div class='in'>")
            if kind == "checkbox":
                chk = " checked" if (val in (True, "on", "1", "true")) else ""
                out.append(f"<input type='checkbox' id='{key}' name='{key}'{chk}>")
            elif kind == "password":
                ph = "설정됨 (변경하려면 입력)" if snap.get("gotify_token_set") else "토큰 입력"
                out.append(f"<input type='password' id='{key}' name='{key}' placeholder='{e(ph)}' autocomplete='new-password'>")
            elif kind == "number":
                out.append(f"<input type='number' id='{key}' name='{key}' value='{e(str(val))}' step='any' required>")
            else:
                out.append(f"<input type='text' id='{key}' name='{key}' value='{e(str(val or ''))}' autocomplete='off'>")
            if unit:
                out.append(f"<span class='unit'>{e(unit)}</span>")
            out.append(f"</div><small>{e(help_)}</small>")
            if key == "gotify_token" and snap.get("gotify_token_set"):
                out.append("<small><label><input type='checkbox' name='clear_token'> 저장된 토큰 지우기</label></small>")
            if err:
                out.append(f"<div class='err'>{e(err)}</div>")
            out.append("</div>")
        out.append("</section>")
    out.append("<div class='btns'><button class='pri' type='submit'>저장</button>")
    out.append("<button type='submit' formaction='/test' formnovalidate>Gotify 테스트 전송</button>")
    out.append(
        "<button type='submit' formaction='/reset' formnovalidate "
        "onclick=\"return confirm('웹에서 저장한 값을 모두 지우고 .env 값으로 되돌릴까요?')\">.env 값으로 되돌리기</button></div>"
    )
    out.append("</form></main></body></html>")
    return "".join(out)


def serve(cfg, host: str, port: int, user: str, password: str, status_fn=None, gotify_test_fn=None):
    """웹 서버를 백그라운드 스레드로 시작하고 서버 객체를 돌려준다."""
    token = secrets.token_hex(16)
    want = base64.b64encode(f"{user}:{password}".encode()).decode()

    class H(BaseHTTPRequestHandler):
        server_version = "SysBotWeb"
        sys_version = ""

        def log_message(self, fmt, *args):  # 접속 로그에 비밀번호/토큰이 섞이지 않게 요청 줄만 남김
            log.debug("%s %s", self.address_string(), fmt % args)

        # -- 공통 ----------------------------------------------------------
        def _send(self, code: int, body: str, ctype: str = "text/html; charset=utf-8", extra=None):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _authed(self) -> bool:
            h = self.headers.get("Authorization", "")
            if h.startswith("Basic ") and hmac.compare_digest(h[6:].strip().encode(), want.encode()):
                return True
            time.sleep(1)  # 무차별 대입 속도 늦추기
            self._send(401, "인증이 필요합니다", "text/plain; charset=utf-8",
                       {"WWW-Authenticate": 'Basic realm="sysbot", charset="UTF-8"'})
            return False

        def _render(self, notice=None, errors=None, form=None, code=200):
            status = {}
            if status_fn:
                try:
                    status = status_fn()
                except Exception as ex:  # 상태 표시는 부가 기능이라 실패해도 페이지는 보여 줌
                    log.debug("상태 조회 실패: %s", ex)
            self._send(code, _page(cfg, token, status, notice, errors or {}, form))

        def _read_form(self):
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                self._send(413, "요청이 너무 큽니다", "text/plain; charset=utf-8")
                return None
            raw = self.rfile.read(n).decode("utf-8", "replace")
            form = {k: v[-1] for k, v in parse_qs(raw, keep_blank_values=True).items()}
            if not hmac.compare_digest(form.get("csrf", "").encode(), token.encode()):
                self._send(403, "잘못된 요청입니다. 페이지를 새로고침한 뒤 다시 시도하세요.", "text/plain; charset=utf-8")
                return None
            return form

        # -- 라우팅 --------------------------------------------------------
        def do_GET(self):
            if not self._authed():
                return
            if self.path.split("?", 1)[0] in ("/", "/index.html"):
                self._render()
            else:
                self._send(404, "없는 페이지입니다", "text/plain; charset=utf-8")

        def do_POST(self):
            if not self._authed():
                return
            path = self.path.split("?", 1)[0]
            form = self._read_form()
            if form is None:
                return
            if path == "/save":
                changes = {}
                for key, _lbl, kind, *_r in (f for _t, fs in GROUPS for f in fs):
                    if kind == "checkbox":
                        changes[key] = key in form
                    elif kind == "password":
                        if form.get("clear_token"):
                            changes[key] = ""
                        elif form.get(key, "").strip():
                            changes[key] = form[key]
                    else:
                        changes[key] = form.get(key, "")
                errors = cfg.update(changes)
                if errors:
                    self._render((False, "저장하지 못했습니다. 표시된 항목을 확인하세요."
                                  if "_" not in errors else errors["_"]), errors, form, 400)
                else:
                    log.info("웹 설정 저장: %s", ", ".join(k for k in changes if k != "gotify_token"))
                    self._render((True, "저장했습니다. 바로 적용됩니다."))
            elif path == "/test":
                if not gotify_test_fn:
                    self._render((False, "테스트 기능을 쓸 수 없습니다."))
                elif not cfg.gotify_enabled:
                    self._render((False, "Gotify 서버 주소와 앱 토큰을 먼저 저장하세요."))
                else:
                    ok = gotify_test_fn()
                    self._render((bool(ok), "Gotify 테스트 전송 성공" if ok else "Gotify 테스트 전송 실패 (서버 로그 확인)"))
            elif path == "/reset":
                cfg.reset()
                log.info("웹 설정을 지우고 .env 값으로 되돌림")
                self._render((True, ".env 값으로 되돌렸습니다."))
            else:
                self._send(404, "없는 페이지입니다", "text/plain; charset=utf-8")

    srv = ThreadingHTTPServer((host, port), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, name="webui", daemon=True).start()
    return srv
