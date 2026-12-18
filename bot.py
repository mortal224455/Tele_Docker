import os
import time
import socket
import asyncio
import logging
import datetime
import functools
import urllib.request

import psutil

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
ALERT_CPU = float(os.getenv("ALERT_CPU", "90"))
ALERT_RAM = float(os.getenv("ALERT_RAM", "90"))
ALERT_INTERVAL = int(os.getenv("ALERT_INTERVAL", "60"))  # 초
ALERT_COOLDOWN = int(os.getenv("ALERT_COOLDOWN", "900"))  # 같은 알림 재전송 간격(초)

IP_CHECK_INTERVAL = int(os.getenv("IP_CHECK_INTERVAL", "300"))  # 외부 IP 확인 주기(초)
IP_STATE_FILE = os.getenv("IP_STATE_FILE", "/data/last_ip.txt")  # 마지막 IP 저장 위치

_last_alert: dict[str, float] = {}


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
        "/uptime - 가동시간\n/ip - 외부/내부 IP"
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


async def alert_job(ctx: ContextTypes.DEFAULT_TYPE):
    cpu = psutil.cpu_percent(interval=1)
    ram = psutil.virtual_memory().percent
    now = time.time()
    checks = [("cpu", cpu, ALERT_CPU, "CPU"), ("ram", ram, ALERT_RAM, "RAM")]
    for key, val, limit, label in checks:
        if val >= limit and now - _last_alert.get(key, 0) > ALERT_COOLDOWN:
            _last_alert[key] = now
            for uid in ALLOWED:
                await ctx.bot.send_message(uid, f"⚠️ {label} 사용률 {val:.0f}% (임계값 {limit:.0f}%)")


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
    sent = False
    for uid in ALLOWED:
        try:
            await ctx.bot.send_message(
                uid,
                f"🔄 외부 IP가 변경되었습니다\n이전: {last}\n현재: {ip}\n"
                f"({datetime.datetime.now():%Y-%m-%d %H:%M})",
            )
            sent = True
        except Exception as e:
            log.warning("IP 변경 알림 전송 실패 %s: %s", uid, e)
    if sent:
        save_last_ip(ip)  # 전송에 실패하면 저장하지 않아 다음 주기에 재시도


def main():
    if not ALLOWED:
        log.warning("ALLOWED_USER_IDS 가 비어 있음 - 모든 요청이 거부됩니다")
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
    if ALLOWED and app.job_queue:
        app.job_queue.run_repeating(alert_job, interval=ALERT_INTERVAL, first=10)
        app.job_queue.run_repeating(ip_watch_job, interval=IP_CHECK_INTERVAL, first=15)
    app.run_polling()


if __name__ == "__main__":
    main()
