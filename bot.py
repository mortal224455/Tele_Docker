import os
import ssl
import json
import time
import socket
import asyncio
import logging
import datetime
import functools
import urllib.error
import urllib.request

import psutil

from settings import Settings

BOT_START = time.time()

# 호스트의 /proc 를 마운트해서 읽도록 설정 (컨테이너 격리 우회, 반드시 psutil 사용 전에 설정)
psutil.PROCFS_PATH = os.getenv("HOST_PROC", "/proc")
HOST_ROOT = os.getenv("HOST_ROOT", "/")

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO
)
log = logging.getLogger("sysbot")

TOKEN = os.environ["BOT_TOKEN"]
ALLOWED = {
    int(x) for x in os.getenv("ALLOWED_USER_IDS", "").replace(" ", "").split(",") if x
}
IP_STATE_FILE = os.getenv("IP_STATE_FILE", "/data/last_ip.txt")  # 마지막 IP 저장 위치

# 웹에서 바꿀 수 있는 설정 (경고 기준/주기, IP 감시 주기, Gotify). 우선순위: 웹 저장값 > .env > 기본값
cfg = Settings()

# 웹 설정 페이지 (WEB_PASSWORD 가 있어야 켜짐)
WEB_HOST = os.getenv("WEB_HOST", "0.0.0.0")
WEB_PORT = int(os.getenv("WEB_PORT", "8765") or "8765")
WEB_USER = os.getenv("WEB_USER", "admin")
WEB_PASSWORD = os.getenv("WEB_PASSWORD", "")

TICK = 5  # 초. 작업 스케줄러가 이 간격으로 깨어나 설정된 주기가 지났는지 확인 (주기 변경을 즉시 반영)

_last_alert: dict[str, float] = {}
_last_run: dict[str, float] = {}


def due(key: str, interval: float) -> bool:
    """마지막 실행 후 interval 초가 지났으면 True (그리고 지금을 기록)."""
    now = time.time()
    if now - _last_run.get(key, 0) < interval:
        return False
    _last_run[key] = now
    return True


def gb(n: float) -> str:
    return f"{n / 1024**3:.1f}GB"


def bar(pct: float, width: int = 12) -> str:
    filled = round(width * pct / 100)
    return "█" * filled + "░" * (width - filled)


def authorized(func):
    @functools.wraps(func)
    async def wrapper(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        uid = update.effective_user.id if update.effective_user else None
        if not ALLOWED or uid not in ALLOWED:
            log.warning("unauthorized access from %s", uid)
            if update.message:
                await update.message.reply_text(f"권한이 없습니다. (your id: {uid})")
            return
        return await func(update, ctx)

    return wrapper


def cpu_text() -> str:
    per = psutil.cpu_percent(interval=1, percpu=True)
    total = sum(per) / len(per)
    freq = psutil.cpu_freq()
    try:
        load = os.getloadavg()
        load_s = f"{load[0]:.2f} / {load[1]:.2f} / {load[2]:.2f}"
    except OSError:
        load_s = "-"
    lines = [
        f"🖥 CPU {total:.0f}% {bar(total)}",
        f"코어 {psutil.cpu_count(logical=False) or '?'}C/{psutil.cpu_count()}T"
        + (f" · {freq.current:.0f}MHz" if freq else ""),
        f"load avg: {load_s}",
    ]
    temps = getattr(psutil, "sensors_temperatures", lambda: {})()
    for entries in temps.values():
        if entries:
            lines.append(f"🌡 {entries[0].current:.0f}°C")
            break
    return "\n".join(lines)


def ram_text() -> str:
    m = psutil.virtual_memory()
    s = psutil.swap_memory()
    return (
        f"🧠 RAM {m.percent:.0f}% {bar(m.percent)}\n"
        f"{gb(m.used)} / {gb(m.total)} (available {gb(m.available)})\n"
        f"Swap {s.percent:.0f}% · {gb(s.used)} / {gb(s.total)}"
    )


def disk_text() -> str:
    d = psutil.disk_usage(HOST_ROOT)
    return (
        f"💾 Disk {d.percent:.0f}% {bar(d.percent)}\n"
        f"{gb(d.used)} / {gb(d.total)} (free {gb(d.free)})"
    )


def net_text() -> str:
    a = psutil.net_io_counters()
    time.sleep(1)
    b = psutil.net_io_counters()
    up = (b.bytes_sent - a.bytes_sent) / 1024
    down = (b.bytes_recv - a.bytes_recv) / 1024
    return (
        f"🌐 Network\n"
        f"↑ {up:.1f} KB/s · ↓ {down:.1f} KB/s\n"
        f"누적 송신 {gb(b.bytes_sent)} · 수신 {gb(b.bytes_recv)}"
    )


def fmt_duration(seconds: float) -> str:
    d, rem = divmod(int(seconds), 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    return f"{d}일 {h}시간 {m}분" if d else f"{h}시간 {m}분"


def uptime_text() -> str:
    boot_ts = psutil.boot_time()
    boot = datetime.datetime.fromtimestamp(boot_ts)
    return (
        f"⏱ 가동시간\n"
        f"호스트: {fmt_duration(time.time() - boot_ts)} "
        f"(부팅 {boot:%Y-%m-%d %H:%M})\n"
        f"봇: {fmt_duration(time.time() - BOT_START)}\n"
        f"호스트명: {socket.gethostname()}"
    )


IP_SERVICES = (
    "https://api.ipify.org",
    "https://ifconfig.me/ip",
    "https://icanhazip.com",
)


def get_external_ip() -> str | None:
    for url in IP_SERVICES:
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                ip = r.read().decode().strip()
                if ip:
                    return ip
        except Exception as e:
            log.warning("IP 조회 실패 %s: %s", url, e)
    return None


def ip_text() -> str:
    ext = get_external_ip() or "조회 실패"
    local = []
    for name, addrs in psutil.net_if_addrs().items():
        for a in addrs:
            if a.family == socket.AF_INET and not a.address.startswith("127."):
                local.append(f"{name}: {a.address}")
    return "📡 IP\n외부: " + ext + ("\n내부\n" + "\n".join(local) if local else "")


def top_text(n: int = 5) -> str:
    procs = []
    for p in psutil.process_iter(["name", "cpu_percent", "memory_percent"]):
        procs.append(p.info)
    time.sleep(1)
    procs = []
    for p in psutil.process_iter(["name", "cpu_percent", "memory_percent"]):
        procs.append(p.info)
    by_cpu = sorted(procs, key=lambda x: x["cpu_percent"] or 0, reverse=True)[:n]
    by_mem = sorted(procs, key=lambda x: x["memory_percent"] or 0, reverse=True)[:n]
    out = ["🔥 CPU Top"]
    out += [f"{(p['name'] or '?')[:20]:<20} {p['cpu_percent'] or 0:>5.1f}%" for p in by_cpu]
    out += ["", "🔥 RAM Top"]
    out += [f"{(p['name'] or '?')[:20]:<20} {p['memory_percent'] or 0:>5.1f}%" for p in by_mem]
    return "```\n" + "\n".join(out) + "\n```"


@authorized
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "시스템 모니터 봇\n\n"
        "/status - 전체 요약\n/cpu\n/ram\n/disk\n/net\n/top - 상위 프로세스\n"
        "/uptime - 가동시간\n/ip - 외부/내부 IP\n/gotifytest - Gotify 연결 테스트"
    )


@authorized
async def status(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = "\n\n".join(
        [cpu_text(), ram_text(), disk_text(), uptime_text(), ip_text()]
    )
    await update.message.reply_text(text)


def simple(fn, md: bool = False):
    @authorized
    async def handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        await update.message.reply_text(fn(), parse_mode="Markdown" if md else None)

    return handler


def gotify_send(title: str, message: str, priority: int | None = None) -> bool:
    """Gotify 서버로 메시지 전송 (블로킹). 토큰은 URL 이 아니라 헤더로 보내 로그에 남지 않게 함."""
    if not cfg.gotify_enabled:
        return False
    gurl, gtoken = cfg.gotify_url, cfg.gotify_token
    body = json.dumps(
        {
            "title": title,
            "message": message,
            "priority": cfg.gotify_priority if priority is None else priority,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{gurl}/message",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "X-Gotify-Key": gtoken},
    )
    context = None
    if gurl.startswith("https://") and not cfg.gotify_verify_tls:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(req, timeout=10, context=context) as r:
            return 200 <= r.status < 300
    except urllib.error.HTTPError as e:
        hint = " (앱 토큰 확인)" if e.code in (401, 403) else ""
        log.warning("Gotify 전송 실패: HTTP %s%s", e.code, hint)
    except Exception as e:
        log.warning("Gotify 전송 실패: %s", e)
    return False


async def notify(
    bot, title: str, text: str, telegram: bool = True, priority: int | None = None
) -> dict:
    """텔레그램(허용 사용자 전체)과 Gotify 로 알림 전송.

    채널별 결과를 돌려준다: True=성공, False=실패, None=사용 안 함.
    한 채널이 실패해도 다른 채널은 그대로 전송한다.
    """
    tg_ok = None
    if telegram and ALLOWED:
        tg_ok = False
        for uid in ALLOWED:
            try:
                await bot.send_message(uid, f"{title}\n{text}")
                tg_ok = True
            except Exception as e:
                log.warning("텔레그램 알림 전송 실패 %s: %s", uid, e)
    gotify_ok = None
    if cfg.gotify_enabled:
        # urllib 은 블로킹이라 별도 스레드에서 실행
        gotify_ok = await asyncio.to_thread(gotify_send, title, text, priority)
    return {"telegram": tg_ok, "gotify": gotify_ok}


def delivered(result: dict) -> bool:
    return any(v for v in result.values() if v)


@authorized
async def gotifytest(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not cfg.gotify_enabled:
        await update.message.reply_text(
            "Gotify 가 설정되어 있지 않습니다.\n설정 웹페이지(또는 .env 의 GOTIFY_URL, GOTIFY_TOKEN)에서 입력하세요."
        )
        return
    res = await notify(
        ctx.bot, "🔔 테스트 알림", f"{socket.gethostname()} 에서 보낸 테스트입니다.", telegram=False
    )
    await update.message.reply_text(
        "Gotify 테스트 전송 " + ("성공 ✅" if res["gotify"] else "실패 ❌ (서버 로그 확인)")
    )


async def alert_job(ctx: ContextTypes.DEFAULT_TYPE):
    if not (ALLOWED or cfg.gotify_enabled) or not due("alert", cfg.alert_interval):
        return
    # cpu_percent(interval=1) 은 1초 블로킹이라 별도 스레드에서 실행
    cpu = await asyncio.to_thread(psutil.cpu_percent, 1)
    ram = psutil.virtual_memory().percent
    now = time.time()
    checks = [("cpu", cpu, cfg.alert_cpu, "CPU"), ("ram", ram, cfg.alert_ram, "RAM")]
    for key, val, limit, label in checks:
        if val >= limit and now - _last_alert.get(key, 0) > cfg.alert_cooldown:
            res = await notify(
                ctx.bot,
                f"⚠️ {label} 사용률 경고",
                f"{val:.0f}% (임계값 {limit:.0f}%)\n호스트: {socket.gethostname()}",
                priority=cfg.gotify_alert_priority,
            )
            if delivered(res):
                _last_alert[key] = now  # 전부 실패하면 다음 주기에 재시도


def load_last_ip() -> str | None:
    try:
        with open(IP_STATE_FILE) as f:
            return f.read().strip() or None
    except FileNotFoundError:
        return None
    except OSError as e:
        log.warning("IP 상태 파일 읽기 실패: %s", e)
        return None


def save_last_ip(ip: str) -> None:
    try:
        os.makedirs(os.path.dirname(IP_STATE_FILE) or ".", exist_ok=True)
        with open(IP_STATE_FILE, "w") as f:
            f.write(ip)
    except OSError as e:
        log.warning("IP 상태 파일 저장 실패: %s", e)


async def ip_watch_job(ctx: ContextTypes.DEFAULT_TYPE):
    if not (ALLOWED or cfg.gotify_enabled) or not due("ip", cfg.ip_check_interval):
        return
    # urllib 은 블로킹이라 별도 스레드에서 실행
    ip = await asyncio.to_thread(get_external_ip)
    if ip is None:
        return  # 조회 실패는 변경으로 보지 않음
    last = load_last_ip()
    if last == ip:
        return
    if last is None:
        log.info("외부 IP 최초 기록: %s", ip)
        save_last_ip(ip)
        return
    res = await notify(
        ctx.bot,
        "🔄 외부 IP가 변경되었습니다",
        f"이전: {last}\n현재: {ip}\n({datetime.datetime.now():%Y-%m-%d %H:%M})",
    )
    if delivered(res):
        save_last_ip(ip)  # 모든 채널이 실패하면 저장하지 않아 다음 주기에 재시도


def web_status() -> dict:
    return {
        "CPU": f"{psutil.cpu_percent(None):.0f}%",
        "RAM": f"{psutil.virtual_memory().percent:.0f}%",
        "Disk": f"{psutil.disk_usage(HOST_ROOT).percent:.0f}%",
    }


def start_web() -> None:
    if not WEB_PASSWORD:
        log.info("설정 웹페이지: 꺼짐 (.env 에 WEB_PASSWORD 를 넣으면 켜집니다)")
        return
    from webui import serve

    try:
        serve(
            cfg, WEB_HOST, WEB_PORT, WEB_USER, WEB_PASSWORD,
            status_fn=web_status,
            gotify_test_fn=lambda: gotify_send(
                "🔔 테스트 알림", f"{socket.gethostname()} 설정 페이지에서 보낸 테스트입니다."
            ),
        )
        log.info("설정 웹페이지: http://%s:%s (사용자 %s)", WEB_HOST, WEB_PORT, WEB_USER)
    except OSError as e:
        log.error("설정 웹페이지를 시작하지 못했습니다 (%s:%s): %s", WEB_HOST, WEB_PORT, e)


def main():
    if not ALLOWED:
        log.warning("ALLOWED_USER_IDS 가 비어 있음 - 모든 요청이 거부됩니다")
    if bool(cfg.gotify_url) != bool(cfg.gotify_token):
        log.warning("Gotify 서버 주소와 앱 토큰을 둘 다 설정해야 Gotify 가 켜집니다")
    log.info("Gotify 알림: %s", f"사용 ({cfg.gotify_url})" if cfg.gotify_enabled else "미설정")
    start_web()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("cpu", simple(cpu_text)))
    app.add_handler(CommandHandler("ram", simple(ram_text)))
    app.add_handler(CommandHandler("disk", simple(disk_text)))
    app.add_handler(CommandHandler("net", simple(net_text)))
    app.add_handler(CommandHandler("uptime", simple(uptime_text)))
    app.add_handler(CommandHandler("ip", simple(ip_text)))
    app.add_handler(CommandHandler("top", simple(top_text, md=True)))
    app.add_handler(CommandHandler("gotifytest", gotifytest))
    if app.job_queue:
        # 주기는 설정(웹에서 변경 가능)을 따르고, 두 작업 모두 TICK 마다 깨어나 지났는지 확인한다
        app.job_queue.run_repeating(alert_job, interval=TICK, first=10)
        app.job_queue.run_repeating(ip_watch_job, interval=TICK, first=15)
    app.run_polling()


if __name__ == "__main__":
    main()
