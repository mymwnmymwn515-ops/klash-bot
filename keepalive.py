# ============================================================
#  KLASH Keep-Alive — يخلي البوت شغال 24 ساعة على الاستضافات
#  1) سيرفر ويب صغير (/ و /health) عشان الاستضافة تشوف المنفذ PORT مفتوح
#  2) بينق ذاتي كل 4 دقايق عشان الاستضافات المجانية ما تنيّم البوت
#  كلها تشتغل فقط لو متغير PORT موجود (يعني على استضافة)، وعلى Termux ما يسوي شي.
#  المفتاح (تشغيل/إيقاف) من إعدادات البوت للمالك، قسم «البقاء مستيقظ».
# ============================================================
import asyncio
import json
import os
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR") or Path(__file__).resolve().parent)
CFG_FILE = DATA_DIR / "keepalive_cfg.json"
PING_EVERY = 240  # ثواني
_started = time.time()


def is_enabled() -> bool:
    try:
        return bool(json.loads(CFG_FILE.read_text(encoding="utf-8")).get("enabled", True))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return True  # افتراضيًا مفعّل


def set_enabled(value: bool) -> bool:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        CFG_FILE.write_text(json.dumps({"enabled": value}), encoding="utf-8")
    except OSError as err:
        print("keepalive cfg:", err)
    return value


def toggle() -> bool:
    return set_enabled(not is_enabled())


def public_url() -> str:
    """رابط الموقع العام: KEEPALIVE_URL يدوي، أو يتعرف عليه من الاستضافة."""
    url = os.environ.get("KEEPALIVE_URL") or os.environ.get("RENDER_EXTERNAL_URL") or ""
    if not url and os.environ.get("RAILWAY_PUBLIC_DOMAIN"):
        url = "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"]
    if not url and os.environ.get("KOYEB_PUBLIC_DOMAIN"):
        url = "https://" + os.environ["KOYEB_PUBLIC_DOMAIN"]
    if not url and os.environ.get("FLY_APP_NAME"):
        url = f"https://{os.environ['FLY_APP_NAME']}.fly.dev"
    return url.rstrip("/")


def on_hosting() -> bool:
    return bool(os.environ.get("PORT"))


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = f"KLASH Emoji Bot OK | uptime {int(time.time() - _started)}s".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_HEAD = do_GET

    def log_message(self, *args):  # بدون سبام في اللوج
        pass


def start_server():
    """يشغل سيرفر الويب في ثريد خلفي. يرجع True لو اشتغل."""
    if not on_hosting():
        return False
    try:
        srv = HTTPServer(("0.0.0.0", int(os.environ["PORT"])), _Handler)
    except (OSError, ValueError) as err:
        print("keepalive server:", err)
        return False
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("keepalive: web server on port", os.environ["PORT"])
    return True


def _ping(url: str):
    try:
        urllib.request.urlopen(url, timeout=20).read(64)
    except Exception as err:  # noqa: BLE001
        print("keepalive ping:", type(err).__name__)


async def ping_loop():
    """بينق ذاتي كل 4 دقايق طالما المفتاح مفعّل ويوجد رابط عام."""
    while True:
        await asyncio.sleep(PING_EVERY)
        url = public_url()
        if url and is_enabled():
            await asyncio.to_thread(_ping, url)
