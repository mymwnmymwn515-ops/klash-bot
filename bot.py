# ============================================================
#   KLASH Emoji Bot  —  مصنع الإيموجي
#   © KLASH — جميع الحقوق محفوظة | المطور: @YM_IBB
# ============================================================
import asyncio
import hashlib
import html
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

import keepalive

from telegram import BotCommand, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup
from telegram import InputSticker, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, RetryAfter, TelegramError, TimedOut
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

HERE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR") or HERE)  # على الاستضافة وجّهه لقرص دائم
DATA_DIR.mkdir(parents=True, exist_ok=True)


def load_token() -> str:
    """التوكن من متغير BOT_TOKEN أو من ملف token.txt (بدل ما يكون داخل الكود).
    يتحمل المسافات والأسطر الزايدة، ولو انكتب التوكن مرتين ياخذ آخر واحد."""
    raw = os.environ.get("BOT_TOKEN", "")
    if not raw.strip():
        f = HERE / "token.txt"
        if f.exists():
            raw = f.read_text(encoding="utf-8", errors="ignore")
    found = re.findall(r"\d{8,12}:[A-Za-z0-9_-]{35}", raw)
    if not found:
        raise SystemExit("ما لقيت توكن صحيح. حطه لوحده في ملف token.txt بجنب bot.py")
    return found[-1]


BOT_TOKEN = load_token()
DEV = "YM_IBB"
DB_FILE = DATA_DIR / "klash_data.json"  # يحفظ حزم كل مستخدم
H = ParseMode.HTML

FOOTER = f"\n\n━━━━━━━━━━━━━━\n© <b>KLASH</b> • جميع الحقوق محفوظة\n📩 المطور: @{DEV}"
EMOJI = ["🔥"]

# ---------------------- التحويل (جودة عالية) ----------------------
SHARPEN = "unsharp=3:3:0.6:3:3:0.0"
CRF_LADDER = (20, 24, 28, 32, 36, 41, 46, 52, 58, 63)   # وضع الجودة: من الأعلى جودة للأقل
FAST_CRF_LADDER = (28, 36, 46, 58)                      # وضع السرعة: محاولات أقل
SIZE_LADDER = (240_000, 150_000, 90_000, 50_000)        # لو رفض تيليجرام الحجم
SIZES = {"custom_emoji": 100, "regular": 512}           # مقاس الإيموجي المميز / الملصق العادي
MAX_IN_SET = {"custom_emoji": 200, "regular": 120}
FFMPEG_TIMEOUT = 900                                    # ثواني (كانت 300)


def vf_chain(fit: bool, video: bool, size: int = 100, fps: int = 30) -> str:
    if size == 100:
        if fit:  # الصورة كاملة بدون قص (شفافية على الأطراف)
            geo = ("scale=100:100:force_original_aspect_ratio=decrease:flags=lanczos+accurate_rnd,"
                   "pad=100:100:(ow-iw)/2:(oh-ih)/2:color=0x00000000")
        else:    # ملء الإطار مع قص الزيادة
            geo = ("scale=100:100:force_original_aspect_ratio=increase:flags=lanczos+accurate_rnd,"
                   "crop=100:100")
        extra = [SHARPEN]
    else:        # ملصق عادي: ضلع واحد = 512 والثاني أقل أو يساويه
        if fit:
            geo = (f"scale={size}:{size}:force_original_aspect_ratio=decrease:"
                   "force_divisible_by=2:flags=lanczos+accurate_rnd")
        else:
            geo = (f"scale={size}:{size}:force_original_aspect_ratio=increase:flags=lanczos+accurate_rnd,"
                   f"crop={size}:{size}")
        extra = []
    parts = ([f"fps={fps}"] if video else []) + ["format=rgba", geo, *extra,
                                                 "format=yuva420p" if video else "format=rgba"]
    return ",".join(parts)


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True, timeout=FFMPEG_TIMEOUT)


def to_static(src: Path, out: Path, fit: bool, size: int = 100):
    ffmpeg("-i", str(src), "-vf", vf_chain(fit, False, size), "-frames:v", "1", str(out))
    if size > 100 and out.stat().st_size > 480_000:   # حد الملصق الثابت 512KB
        tmp = out.with_name("small.webp")
        ffmpeg("-i", str(out), "-c:v", "libwebp", "-quality", "80", "-frames:v", "1", str(tmp))
        out.write_bytes(tmp.read_bytes())


def video_ladder(size: int, fast: bool = True):
    if size == 100:
        return [(30, c) for c in (FAST_CRF_LADDER if fast else CRF_LADDER)]
    return [(30, 34), (30, 40), (30, 46), (30, 52), (24, 50), (24, 58), (20, 58), (15, 63)]


def to_video(src: Path, out: Path, fit: bool, limit: int, size: int = 100, fast: bool = True):
    decoder = ["-c:v", "libvpx-vp9"] if src.suffix == ".webm" else []
    if fast:   # أسرع بكثير على الجوال، وفرق الجودة بسيط جدًا بمقاس 100x100
        speed = ["-deadline", "realtime", "-cpu-used", "5"]
    else:
        speed = ["-deadline", "good", "-cpu-used", "1" if size == 100 else "2"]
    for fps, crf in video_ladder(size, fast):
        ffmpeg(*decoder, "-i", str(src), "-t", "2.9", "-an", "-vf", vf_chain(fit, True, size, fps),
               "-c:v", "libvpx-vp9", "-crf", str(crf), "-b:v", "0", "-row-mt", "1",
               "-threads", "4", *speed, "-auto-alt-ref", "0",
               "-pix_fmt", "yuva420p", str(out))
        if out.stat().st_size <= limit:
            return
    raise ValueError("حجم الفيديو كبير، جرب مقطعًا أقصر")


# ---------------------- التخزين ----------------------
def db_load() -> dict:
    try:
        return json.loads(DB_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def db_save(db: dict):
    DB_FILE.write_text(json.dumps(db, ensure_ascii=False, indent=1), encoding="utf-8")


def user_rec(db: dict, uid: int) -> dict:
    return db.setdefault(str(uid), {"packs": [], "fit": False})


def get_packs(uid: int) -> list:
    return user_rec(db_load(), uid)["packs"]


def get_pack(uid: int, code: str):
    return next((p for p in get_packs(uid) if p["code"] == code), None)


def save_pack(uid: int, pack: dict):
    db = db_load()
    packs = user_rec(db, uid)["packs"]
    if not any(p["code"] == pack["code"] for p in packs):
        packs.append(pack)
        db_save(db)


def update_pack(uid: int, code: str, **fields):
    db = db_load()
    for p in user_rec(db, uid)["packs"]:
        if p["code"] == code:
            p.update(fields)
    db_save(db)


def remove_pack(uid: int, code: str):
    db = db_load()
    rec = user_rec(db, uid)
    rec["packs"] = [p for p in rec["packs"] if p["code"] != code]
    db_save(db)


def get_fit(uid: int) -> bool:
    return user_rec(db_load(), uid).get("fit", False)


def toggle_fit(uid: int) -> bool:
    db = db_load()
    rec = user_rec(db, uid)
    rec["fit"] = not rec.get("fit", False)
    db_save(db)
    return rec["fit"]


def get_fast(uid: int) -> bool:
    """وضع الترميز السريع للفيديو (مطفّي افتراضيًا عشان الجودة)."""
    return user_rec(db_load(), uid).get("fast", False)


def toggle_fast(uid: int) -> bool:
    db = db_load()
    rec = user_rec(db, uid)
    rec["fast"] = not rec.get("fast", False)
    db_save(db)
    return rec["fast"]


# ---------------------- الأزرار والنصوص ----------------------
def e(text: str) -> str:
    return html.escape(text)


def welcome_text(name: str) -> str:
    return (
        f"👑 <b>أهلاً بك يا {e(name)} في KLASH</b> 👑\n\n"
        "✨ مصنع <b>الإيموجي المميز</b> — حوّل أي صورة أو فيديو أو GIF "
        "إلى إيموجي تليجرام بجودة عالية وبدون تعقيد.\n\n"
        "⚡ <b>كيف تشتغل؟</b>\n"
        "① اختر <b>حزمة جديدة</b> أو وحدة من <b>حزمك</b>\n"
        "② أرسل الصورة أو الفيديو\n"
        "③ يوصلك الإيموجي جاهز 🔥\n\n"
        "🔗 أرسل <b>رابط أي حزمة</b> أو ستيكر منها وأضيفها لك في حزمي، "
        "وأقدر أنسخها كـ<b>حزمة مميزة 💎</b> أو <b>حزمة عادية 🖼</b> تعدّل عليها بكيفك 🔄\n\n"
        "👇 اختر من الأزرار تحت" + FOOTER
    )


def main_kb() -> Markup:
    return Markup([
        [Btn("➕ حزمة جديدة", callback_data="new"), Btn("📦 حزمي", callback_data="mine")],
        [Btn("🔗 إضافة حزمة برابط", callback_data="link")],
        [Btn("🗑 حذف حزمة", callback_data="delmenu"), Btn("⚙️ الإعدادات", callback_data="settings")],
        [Btn("❓ طريقة الاستخدام", callback_data="help")],
        [Btn("👨‍💻 مراسلة المطور", url=f"https://t.me/{DEV}")],
    ])


def home_row():
    return [Btn("🏠 القائمة الرئيسية", callback_data="menu")]


def cancel_kb() -> Markup:
    return Markup([[Btn("❌ إلغاء", callback_data="menu")]])


def make_code(title: str) -> str:
    return hashlib.md5(title.encode()).hexdigest()[:8]


def make_name(code: str, uid: int, bot_username: str) -> str:
    return f"k{code}_{uid}_by_{bot_username}"


LINK_RE = re.compile(
    r"(?:(?:https?://)?(?:t\.me|telegram\.me|telegram\.dog)/(?:addemoji|addstickers)/"
    r"|tg://(?:addemoji|addstickers)\?set=)([A-Za-z0-9_]+)", re.I)


def parse_link(text: str):
    m = LINK_RE.search(text or "")
    return m.group(1) if m else None


KIND_OF = {"e": "custom_emoji", "s": "regular"}


def is_editable(pack: dict, bot_username: str) -> bool:
    """الحزم اللي صنعها البوت فقط نقدر نعدل عليها (إضافة/حذف/تغيير اسم في تيليجرام)."""
    return bool(pack.get("own")) or pack["name"].lower().endswith("_by_" + bot_username.lower())


def pack_kind(pack: dict) -> str:
    return "custom_emoji" if pack.get("kind", "custom_emoji") == "custom_emoji" else "regular"


def noun(kind: str) -> str:
    return "إيموجي" if kind == "custom_emoji" else "ملصق"


def kind_label(kind: str) -> str:
    return "💎 حزمة مميزة (إيموجي)" if kind == "custom_emoji" else "🖼 حزمة عادية (ملصقات)"


def pack_icon(pack: dict, bot_username: str) -> str:
    if not is_editable(pack, bot_username):
        return "🔗"
    return "💎" if pack_kind(pack) == "custom_emoji" else "🖼"


def pack_url(pack: dict) -> str:
    path = "addemoji" if pack_kind(pack) == "custom_emoji" else "addstickers"
    return f"https://t.me/{path}/{pack['name']}"


def conv_buttons(suffix_e: str, suffix_s: str):
    """زرين: تحويل لحزمة مميزة / لحزمة عادية."""
    return [Btn("💎 تحويلها لحزمة مميزة", callback_data=suffix_e),
            Btn("🖼 تحويلها لحزمة عادية", callback_data=suffix_s)]


def imported_record(pend: dict) -> dict:
    return {"code": make_code("imp:" + pend["name"].lower()), "name": pend["name"],
            "title": pend["title"], "kind": pend["kind"]}


async def apply_title(context, pack: dict, title: str) -> str:
    """يغيّر الاسم في تيليجرام لو الحزمة من صنع البوت، وإلا في القائمة فقط."""
    if is_editable(pack, context.bot.username):
        try:
            await context.bot.set_sticker_set_title(pack["name"], title)
            return "tg"
        except TelegramError as err:
            print("set_sticker_set_title:", err)
    return "local"


def conv_prompt(pend: dict, kind: str) -> str:
    return (f"🔄 <b>تحويل «{e(pend['title'])}» إلى {kind_label(kind)}</b>\n\n"
            "راح أنسخ كل الملصقات لحزمة جديدة تملكها أنت، وتقدر بعدها تغيّر اسمها وتضيف لها.\n\n"
            "✍️ اكتب اسم الحزمة الجديدة، أو اضغط الزر لنفس الاسم 👇")


def conv_kb() -> Markup:
    return Markup([[Btn("✅ نفس الاسم الأصلي", callback_data="conv_go")],
                   [Btn("❌ إلغاء", callback_data="menu")]])


async def download_file(context, file_id: str, dest: Path, tries: int = 4):
    """تحميل الملف مع إعادة المحاولة لو انقطعت الشبكة أو انتهت المهلة."""
    for i in range(tries):
        try:
            f = await context.bot.get_file(file_id)
            await f.download_to_drive(dest)
            return
        except TimedOut:
            if i == tries - 1:
                raise
            await asyncio.sleep(2 + i * 2)


async def download_bytes(context, file_id: str, tries: int = 4) -> bytes:
    for i in range(tries):
        try:
            f = await context.bot.get_file(file_id)
            return bytes(await f.download_as_bytearray())
        except TimedOut:
            if i == tries - 1:
                raise
            await asyncio.sleep(2 + i * 2)


async def set_count(context, name: str):
    """عدد الملصقات الحالي في الحزمة (None لو الحزمة غير موجودة بعد)."""
    try:
        return len((await context.bot.get_sticker_set(name)).stickers)
    except TelegramError:
        return None


async def send_sticker(context, uid: int, name: str, title: str, sticker: InputSticker,
                       kind: str = "custom_emoji"):
    """يضيف للحزمة، وينشئها لو ما كانت موجودة. ينتظر لو تيليجرام طلب تهدئة،
    ولو انتهت المهلة يتأكد هل انرفع الملصق فعلاً قبل ما يعيد (عشان ما يتكرر)."""
    for _ in range(6):
        before = await set_count(context, name)
        try:
            try:
                await context.bot.add_sticker_to_set(uid, name, sticker)
            except BadRequest as err:
                if "stickerset_invalid" not in str(err).lower():
                    raise
                await context.bot.create_new_sticker_set(
                    uid, name, title, [sticker], sticker_type=kind)
            return
        except RetryAfter as err:
            wait = err.retry_after
            wait = wait.total_seconds() if hasattr(wait, "total_seconds") else wait
            await asyncio.sleep(min(wait + 1, 60))
        except TimedOut:
            await asyncio.sleep(4)
            after = await set_count(context, name)
            if after is not None and (before is None or after > before):
                return   # الرفع نجح فعلاً وبس الرد تأخر
    raise ValueError("الشبكة بطيئة وتيليجرام ما رد، حاول بعد شوي")


async def push_sticker(context, uid, name, title, src: Path, out: Path,
                       is_video: bool, fit: bool, emoji_list: list, kind: str = "custom_emoji",
                       fast: bool = True):
    """يحوّل الملف ويرفعه، ولو رفض تيليجرام الحجم يجرّب أصغر."""
    size = SIZES[kind]
    limits = SIZE_LADDER if is_video else (None,)
    for i, limit in enumerate(limits):
        if is_video:
            await asyncio.to_thread(to_video, src, out, fit, limit, size, fast)
        else:
            await asyncio.to_thread(to_static, src, out, fit, size)
        data = out.read_bytes()
        print("UPLOAD size:", len(data), "video:", is_video, "kind:", kind)
        sticker = InputSticker(data, emoji_list, "video" if is_video else "static")
        try:
            await send_sticker(context, uid, name, title, sticker, kind)
            return
        except BadRequest as err:
            low = str(err).lower()
            if "too big" in low and i < len(limits) - 1:
                continue
            if "occupied" in low:
                raise ValueError("ما أقدر أعدل على هذي الحزمة (مو حقتك أو مو من صنع البوت)")
            if "too much" in low:
                raise ValueError(f"الحزمة وصلت للحد الأقصى ({MAX_IN_SET[kind]})، سوّ حزمة جديدة")
            raise ValueError(f"تيليجرام رفض الملف ({len(data)} بايت): {err}")


QUEUE_WAIT = 1.5   # ثواني انتظار وصول كل الملفات قبل ما يبدأ بالترتيب
CONV_WORKERS = 3   # عدد الملصقات اللي تترمّز بنفس الوقت (زوّده لو جوالك قوي)


def _encode_bytes(src_bytes: bytes, is_video: bool, fit: bool, kind: str, limit, fast: bool = True) -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / ("in.webm" if is_video else "in.webp")
        out = Path(tmp) / ("out.webm" if is_video else "out.png")
        src.write_bytes(src_bytes)
        if is_video:
            to_video(src, out, fit, limit, SIZES[kind], fast)
        else:
            to_static(src, out, fit, SIZES[kind])
        return out.read_bytes()


async def _prepare(context, st, fit: bool, kind: str, sem: asyncio.Semaphore, fast: bool = True):
    """ينزّل الملصق ويرمّزه (يشتغل بالتوازي مع غيره)."""
    async with sem:
        raw = await download_bytes(context, st.file_id)
        limit = SIZE_LADDER[0] if st.is_video else None
        data = await asyncio.to_thread(_encode_bytes, raw, st.is_video, fit, kind, limit, fast)
        return raw, data


async def _upload_prepared(context, uid, name, title, st, raw, data, fit, kind, fast=True):
    emoji_list = [st.emoji] if st.emoji else EMOJI
    limits = SIZE_LADDER if st.is_video else (None,)
    for i, limit in enumerate(limits):
        if i > 0:   # رفض تيليجرام الحجم: نعيد الترميز بحجم أصغر
            data = await asyncio.to_thread(_encode_bytes, raw, st.is_video, fit, kind, limit, fast)
        print("UPLOAD size:", len(data), "video:", st.is_video, "kind:", kind)
        sticker = InputSticker(data, emoji_list, "video" if st.is_video else "static")
        try:
            await send_sticker(context, uid, name, title, sticker, kind)
            return
        except BadRequest as err:
            low = str(err).lower()
            if "too big" in low and i < len(limits) - 1:
                continue
            if "too much" in low:
                raise ValueError(f"الحزمة وصلت للحد الأقصى ({MAX_IN_SET[kind]})")
            raise ValueError(f"تيليجرام رفض الملف ({len(data)} بايت): {err}")


async def convert_pack(msg, context, uid: int, pend: dict, title: str, kind: str = "custom_emoji"):
    """ينسخ حزمة (ملصقات أو إيموجي) إلى حزمة جديدة يملكها البوت: مميزة (إيموجي) أو عادية."""
    lock = context.user_data.setdefault("lock", asyncio.Lock())
    async with lock:
        wait = await msg.reply_text("🔄 جاري قراءة الحزمة...")
        try:
            ss = await context.bot.get_sticker_set(pend["name"])
        except TelegramError:
            await wait.edit_text("❌ ما قدرت أقرأ الحزمة، تأكد إنها موجودة.",
                                 reply_markup=Markup([home_row()]))
            return

        stickers = list(ss.stickers)[:MAX_IN_SET[kind]]
        total, fit, fast = len(stickers), get_fit(uid), get_fast(uid)
        code = make_code(f"cv:{kind}:{ss.name}:{time.time()}")
        name = make_name(code, uid, context.bot.username)
        rec = {"code": code, "name": name, "title": title, "kind": kind, "own": True}
        ok = skipped = failed = 0
        last_err = ""
        await wait.edit_text(f"⏳ العدد {total} — قد ياخذ دقيقة أو أكثر، لا تسكّر المحادثة...")

        sem = asyncio.Semaphore(CONV_WORKERS)
        tasks = [None if st.is_animated else
                 asyncio.create_task(_prepare(context, st, fit, kind, sem, fast))
                 for st in stickers]
        try:
            for i, st in enumerate(stickers, 1):
                if tasks[i - 1] is None:    # ملصقات tgs ما ينفع تتحول بـ ffmpeg
                    skipped += 1
                else:
                    try:
                        raw, data = await tasks[i - 1]
                        await _upload_prepared(context, uid, name, title, st, raw, data, fit, kind, fast)
                        ok += 1
                        if ok == 1:
                            save_pack(uid, rec)
                    except (ValueError, subprocess.SubprocessError, TelegramError) as err:
                        failed += 1
                        last_err = str(err)[:150]
                        print("CONVERT ERROR:", type(err).__name__, err)
                    finally:
                        tasks[i - 1] = None
                if i % 3 == 0 or i == total:
                    try:
                        await wait.edit_text(f"🔄 جاري التحويل... {i}/{total}")
                    except TelegramError:
                        pass
        finally:
            for t in tasks:
                if t is not None:
                    t.cancel()

        if ok == 0:
            why = f"\n{e(last_err)}" if last_err else ""
            await wait.edit_text(
                "❌ ما قدرت أحول أي ملصق." + (" (كلها متحركة tgs)" if skipped == total else why),
                reply_markup=Markup([home_row()]))
            return
        extra = ""
        if skipped:
            extra += f"\n⏭ تخطيت {skipped} ملصق متحرك (tgs) لأنه ما ينحول"
        if failed:
            extra += f"\n⚠️ فشل {failed} ملصق"
        await wait.edit_text(
            f"✅ <b>تم التحويل!</b>\n📦 «{e(title)}»\n🏷 {kind_label(kind)}\n"
            f"🔢 تحوّل {ok} من {total}{extra}\n\n"
            "صارت حزمتك، تقدر تغيّر اسمها وتضيف لها من «حزمي» 👇" + FOOTER,
            reply_markup=Markup([
                [Btn("🔗 فتح الحزمة", url=pack_url(rec))],
                [Btn("📂 فتحها في حزمي", callback_data=f"p:{code}"), Btn("🏠 القائمة", callback_data="menu")],
            ]), parse_mode=H)


# ---------------------- الأوامر ----------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("mode", None)
    context.user_data.pop("active", None)
    await update.message.reply_text(welcome_text(update.effective_user.first_name or ""),
                                    reply_markup=main_kb(), parse_mode=H)


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid, d, ud = q.from_user.id, q.data, context.user_data

    async def show(text: str, kb: Markup):
        try:
            await q.edit_message_text(text + FOOTER, reply_markup=kb, parse_mode=H)
        except BadRequest as err:
            if "not modified" not in str(err).lower():
                raise

    if d == "menu":
        for k in ("mode", "active", "import", "rename", "conv_kind", "new_kind", "del_pack", "del_pending"):
            ud.pop(k, None)
        await show(welcome_text(q.from_user.first_name or "")[:-len(FOOTER)], main_kb())

    elif d == "new":
        ud.pop("active", None)
        await show("➕ <b>اختر نوع الحزمة الجديدة</b>\n\n"
                   "💎 <b>مميزة</b>: إيموجي مخصص (يحتاج بريميوم للاستخدام)\n"
                   "🖼 <b>عادية</b>: ملصقات عادية لكل الناس",
                   Markup([[Btn("💎 حزمة مميزة", callback_data="newk:e"),
                            Btn("🖼 حزمة عادية", callback_data="newk:s")],
                           [Btn("❌ إلغاء", callback_data="menu")]]))

    elif d.startswith("newk:"):
        ud["new_kind"] = KIND_OF.get(d[5:], "custom_emoji")
        ud["mode"] = "title"
        await show(f"📝 <b>اكتب اسم الحزمة الجديدة</b>\n🏷 {kind_label(ud['new_kind'])}\n\n"
                   "أي اسم تبيه (عربي أو إنجليزي) 👇", cancel_kb())

    elif d == "link":
        ud["mode"] = "link"
        await show("🔗 <b>أرسل رابط الحزمة</b>\n\nمثال:\n<code>https://t.me/addemoji/اسم_الحزمة</code>\n"
                   "أو رابط ملصقات <code>t.me/addstickers/...</code> 👇", cancel_kb())

    elif d.startswith("conv:"):
        pend = ud.get("import")
        if not pend:
            await show("⚠️ انتهت الجلسة، أرسل الرابط من جديد.", Markup([home_row()]))
            return
        ud["conv_kind"] = KIND_OF.get(d[5:], "custom_emoji")
        ud["mode"] = "conv_title"
        await show(conv_prompt(pend, ud["conv_kind"]), conv_kb())

    elif d.startswith("cv:"):
        parts = d.split(":")          # cv:e:<code> أو cv:s:<code>
        p = get_pack(uid, parts[-1])
        if not p:
            await show("⚠️ الحزمة غير موجودة.", Markup([home_row()]))
            return
        pend = {"name": p["name"], "title": p["title"], "kind": pack_kind(p)}
        ud["import"], ud["mode"] = pend, "conv_title"
        ud["conv_kind"] = KIND_OF.get(parts[1] if len(parts) == 3 else "e", "custom_emoji")
        await show(conv_prompt(pend, ud["conv_kind"]), conv_kb())

    elif d == "conv_go":
        pend = ud.pop("import", None)
        ud.pop("mode", None)
        if not pend:
            await show("⚠️ انتهت الجلسة، أرسل الرابط من جديد.", Markup([home_row()]))
            return
        try:
            await q.edit_message_reply_markup(None)
        except TelegramError:
            pass
        await convert_pack(q.message, context, uid, pend, pend["title"],
                           ud.pop("conv_kind", "custom_emoji"))

    elif d == "imp_ok":
        pend = ud.pop("import", None)
        if not pend:
            await show("⚠️ انتهت الجلسة، أرسل الرابط من جديد.", Markup([home_row()]))
            return
        rec = imported_record(pend)
        save_pack(uid, rec)
        await show(f"✅ <b>تمت إضافة «{e(rec['title'])}» لحزمي</b>", Markup([
            [Btn("📂 فتح الحزمة", callback_data=f"p:{rec['code']}"),
             Btn("📦 حزمي", callback_data="mine")], home_row()]))

    elif d == "imp_name":
        if not ud.get("import"):
            await show("⚠️ انتهت الجلسة، أرسل الرابط من جديد.", Markup([home_row()]))
            return
        ud["mode"] = "import_title"
        await show("✏️ <b>اكتب الاسم اللي تبيه للحزمة</b> 👇", cancel_kb())

    elif d == "mine":
        packs = get_packs(uid)
        if not packs:
            await show("📭 <b>ما عندك حزم بعد</b>\n\nسوّ أول حزمة لك أو أضف حزمة برابط!",
                       Markup([[Btn("➕ حزمة جديدة", callback_data="new"),
                                Btn("🔗 بالرابط", callback_data="link")], home_row()]))
            return
        rows = [[Btn(f"{pack_icon(p, context.bot.username)} {p['title']}",
                     callback_data=f"p:{p['code']}")] for p in packs]
        rows += [[Btn("➕ حزمة جديدة", callback_data="new"),
                  Btn("🔗 بالرابط", callback_data="link")], home_row()]
        await show("📦 <b>حزمك</b>\n\nاختر حزمة:\n(💎 مميزة • 🖼 عادية • 🔗 للعرض فقط)", Markup(rows))

    elif d.startswith("p:"):
        if ud.get("mode") == "del_sticker":
            ud.pop("mode", None)
            ud.pop("del_pending", None)
        p = get_pack(uid, d[2:])
        if not p:
            await show("⚠️ الحزمة غير موجودة.", Markup([home_row()]))
            return
        ed = is_editable(p, context.bot.username)
        kind = pack_kind(p)
        note = "" if ed else ("\n🔒 <i>حزمة محفوظة للعرض فقط (مو من صنع البوت)، "
                             "اختر نوع التحويل عشان تعدّل وتضيف</i>")
        rows = []
        if ed:
            rows.append([Btn(f"➕ إضافة {noun(kind)}", callback_data=f"add:{p['code']}"),
                         Btn(f"🧹 حذف {noun(kind)}", callback_data=f"dst:{p['code']}")])
        else:
            rows.append(conv_buttons(f"cv:e:{p['code']}", f"cv:s:{p['code']}"))
        rows.append([Btn("🔗 فتح الحزمة", url=pack_url(p)),
                     Btn("✏️ تغيير الاسم", callback_data=f"ren:{p['code']}")])
        rows.append([Btn("🗑 حذف الحزمة" if ed else "🗑 إزالة من قائمتي", callback_data=f"del:{p['code']}"),
                     Btn("🔙 رجوع", callback_data="mine")])
        await show(f"📦 <b>{e(p['title'])}</b>\n🏷 {kind_label(kind)}{note}\n\nوش تبي تسوي فيها؟",
                   Markup(rows))

    elif d.startswith("ren:"):
        p = get_pack(uid, d[4:])
        if not p:
            await show("⚠️ الحزمة غير موجودة.", Markup([home_row()]))
            return
        if not is_editable(p, context.bot.username):
            # تيليجرام ما يسمح لبوت يغيّر اسم حزمة صنعها بوت ثاني، فننسخها بالاسم الجديد
            kind = "custom_emoji" if pack_kind(p) == "custom_emoji" else "regular"
            ud["import"] = {"name": p["name"], "title": p["title"], "kind": pack_kind(p)}
            ud["mode"], ud["conv_kind"] = "conv_title", kind
            await show(
                f"✏️ <b>اكتب الاسم الجديد</b> للحزمة «{e(p['title'])}»\n\n"
                "هذي الحزمة من بوت ثاني، وتيليجرام ما يسمح بتغيير اسمها مباشرة، "
                "فراح أنسخها لحزمة جديدة تملكها أنت بالاسم اللي تكتبه (نفس النوع) 👇",
                Markup([[Btn("📝 تغيير في قائمتي فقط", callback_data=f"renl:{p['code']}")],
                        [Btn("❌ إلغاء", callback_data="menu")]]))
            return
        ud["mode"], ud["rename"] = "rename", p["code"]
        await show(f"✏️ <b>اكتب الاسم الجديد</b> للحزمة «{e(p['title'])}»\n"
                   "(راح يتغير في تيليجرام وفي قائمتك) 👇", cancel_kb())

    elif d.startswith("renl:"):
        p = get_pack(uid, d[5:])
        if not p:
            await show("⚠️ الحزمة غير موجودة.", Markup([home_row()]))
            return
        ud["mode"], ud["rename"] = "rename", p["code"]
        await show(f"✏️ <b>اكتب الاسم الجديد</b> للحزمة «{e(p['title'])}»\n"
                   "(راح يتغير في قائمتك فقط) 👇", cancel_kb())

    elif d.startswith("add:"):
        p = get_pack(uid, d[4:])
        if not p:
            await show("⚠️ الحزمة غير موجودة.", Markup([home_row()]))
            return
        if not is_editable(p, context.bot.username):
            await show("🔒 <b>هذي الحزمة مو من صنع البوت</b>\n\nما أقدر أضيف لها إيموجي، "
                       "بس تقدر تفتحها وتسمّيها.", Markup([[Btn("🔙 رجوع", callback_data=f"p:{p['code']}")]]))
            return
        ud["active"], ud["mode"] = p, "media"
        await show(f"📤 <b>أرسل الحين صورة أو فيديو أو GIF</b>\n\n"
                   f"راح ينضاف مباشرة لحزمة «{e(p['title'])}» ({noun(pack_kind(p))}) 🔥\n"
                   "💡 للجودة الأعلى أرسله كـ <b>ملف</b>.", cancel_kb())

    elif d.startswith("dst:"):
        p = get_pack(uid, d[4:])
        if not p:
            await show("⚠️ الحزمة غير موجودة.", Markup([home_row()]))
            return
        if not is_editable(p, context.bot.username):
            await show("🔒 <b>هذي الحزمة مو من صنع البوت</b>\n\nما أقدر أحذف منها.",
                       Markup([[Btn("🔙 رجوع", callback_data=f"p:{p['code']}")]]))
            return
        ud.pop("active", None)
        ud.pop("del_pending", None)
        ud["mode"], ud["del_pack"] = "del_sticker", p["code"]
        await show(f"🧹 <b>حذف {noun(pack_kind(p))} من «{e(p['title'])}»</b>\n\n"
                   "📤 أرسل <b>الملصق</b> اللي تبي تحذفه (من نفس الحزمة)\n"
                   "💎 وللإيموجي المميز: أرسل الإيموجي نفسه في المحادثة\n\n"
                   "بعدها يطلع لك زر تأكيد قبل الحذف.",
                   Markup([[Btn("🔙 رجوع", callback_data=f"p:{p['code']}")]]))

    elif d == "dsok":
        fid = ud.pop("del_pending", None)
        p = get_pack(uid, ud.get("del_pack", ""))
        if not fid or not p:
            await show("⚠️ انتهت الجلسة، افتح الحزمة من جديد.", Markup([home_row()]))
            return
        try:
            await context.bot.delete_sticker_from_set(fid)
        except TelegramError as err:
            print("delete_sticker_from_set:", err)
            await show(f"❌ فشل الحذف: {e(str(err)[:200])}",
                       Markup([[Btn("🔙 رجوع", callback_data=f"p:{p['code']}")]]))
            return
        try:
            ss = await context.bot.get_sticker_set(p["name"])
        except BadRequest:   # كان آخر ملصق فانحذفت الحزمة كلها
            remove_pack(uid, p["code"])
            ud.pop("mode", None)
            ud.pop("del_pack", None)
            await show("✅ <b>تم حذف الملصق</b>\nكان آخر واحد فانحذفت الحزمة.",
                       Markup([[Btn("📦 حزمي", callback_data="mine")], home_row()]))
            return
        await show(f"✅ <b>تم حذف الملصق</b> من «{e(p['title'])}»\n"
                   f"🔢 المتبقي في الحزمة: {len(ss.stickers)}\n\n"
                   "📤 أرسل ملصق ثاني تحذفه، أو ارجع 👇",
                   Markup([[Btn("📂 الحزمة", callback_data=f"p:{p['code']}")], home_row()]))

    elif d == "dsno":
        ud.pop("del_pending", None)
        p = get_pack(uid, ud.get("del_pack", ""))
        await show("↩️ تم الإلغاء.\nأرسل ملصق ثاني أو ارجع 👇",
                   Markup([[Btn("🔙 رجوع", callback_data=f"p:{p['code']}" if p else "menu")]]))

    elif d == "delmenu":
        packs = get_packs(uid)
        if not packs:
            await show("📭 ما عندك حزم تنحذف.", Markup([home_row()]))
            return
        rows = [[Btn(f"🗑 {p['title']}", callback_data=f"del:{p['code']}")] for p in packs]
        rows.append(home_row())
        await show("🗑 <b>اختر الحزمة اللي تبي تحذفها:</b>", Markup(rows))

    elif d.startswith("del:"):
        p = get_pack(uid, d[4:])
        if not p:
            await show("⚠️ الحزمة غير موجودة.", Markup([home_row()]))
            return
        if is_editable(p, context.bot.username):
            txt = (f"⚠️ <b>متأكد تبي تحذف «{e(p['title'])}» نهائيًا؟</b>\n"
                   "ما تقدر ترجعها بعد الحذف.")
        else:
            txt = (f"⚠️ <b>أشيل «{e(p['title'])}» من قائمتك؟</b>\n"
                   "الحزمة نفسها ما تنحذف من تيليجرام.")
        await show(txt, Markup([[Btn("✅ نعم", callback_data=f"delok:{p['code']}"),
                                 Btn("❌ إلغاء", callback_data="mine")]]))

    elif d.startswith("delok:"):
        p = get_pack(uid, d[6:])
        if not p:
            await show("⚠️ الحزمة غير موجودة.", Markup([home_row()]))
            return
        if is_editable(p, context.bot.username):
            try:
                await context.bot.delete_sticker_set(p["name"])
            except TelegramError as err:
                print("delete_sticker_set:", err)  # حتى لو انحذفت من تيليجرام نشيلها من القائمة
        remove_pack(uid, p["code"])
        if (ud.get("active") or {}).get("code") == p["code"]:
            ud.pop("active", None)
            ud.pop("mode", None)
        await show(f"✅ تم حذف «{e(p['title'])}»", Markup([
            [Btn("📦 حزمي", callback_data="mine")], home_row()]))

    elif d in ("settings", "fit", "fast", "keepalive"):
        # قسم «البقاء مستيقظ» يظهر للمالك فقط (إعداد عام للبوت كله)
        ka_text, ka_rows = "", []
        if (q.from_user.username or "").lower() == DEV.lower():
            if d == "keepalive":
                keepalive.toggle()
            on = keepalive.is_enabled()
            url = keepalive.public_url()
            ka_text = ("\n\n━━ 🌐 <b>البقاء مستيقظ 24 ساعة</b> ━━\n"
                       f"<b>{'✅ مفعّل' if on else '⛔ معطّل'}</b>\n"
                       "• يرسل بينق ذاتي كل 4 دقايق عشان الاستضافة ما تنيّم البوت.\n"
                       + (f"• الرابط: <code>{e(url)}</code>" if url else
                          "• ما فيه رابط عام: حط KEEPALIVE_URL في متغيرات الاستضافة."))
            ka_rows = [[Btn("🌐 تفعيل/تعطيل البقاء مستيقظ", callback_data="keepalive")]]
        fit = toggle_fit(uid) if d == "fit" else get_fit(uid)
        fast = toggle_fast(uid) if d == "fast" else get_fast(uid)
        mode = "🖼 الصورة كاملة (بدون قص)" if fit else "✂️ ملء الإطار (قص الأطراف)"
        speed = "⚡ مفعّل" if fast else "🎞 مطفّي (جودة أعلى وأبطأ)"
        await show(f"⚙️ <b>الإعدادات</b>\n\n"
                   f"━━ 🖼 <b>وضع الصورة</b> ━━\n<b>{mode}</b>\n"
                   "• <b>ملء الإطار</b>: أفضل للوجوه والصور.\n"
                   "• <b>الصورة كاملة</b>: أفضل للشعارات والكتابة عشان ما تنقص.\n\n"
                   f"━━ ⚡ <b>ترميز الفيديو السريع</b> ━━\n<b>{speed}</b>\n"
                   "• مطفّي (الافتراضي): أعلى جودة.\n"
                   "• مفعّل: أسرع بكثير لكن الجودة أقل شوي." + ka_text,
                   Markup([[Btn("🔄 تبديل وضع الصورة", callback_data="fit")],
                           [Btn("⚡ تفعيل/تعطيل الترميز السريع", callback_data="fast")],
                           *ka_rows,
                           home_row()]))

    elif d == "help":
        await show("❓ <b>طريقة الاستخدام</b>\n\n"
                   "1️⃣ اضغط <b>حزمة جديدة</b> واكتب اسمها\n"
                   "2️⃣ أرسل صورة أو فيديو أو GIF\n"
                   "3️⃣ كل شي ترسله بعدها ينضاف لنفس الحزمة مباشرة\n\n"
                   "🔗 <b>إضافة حزمة موجودة:</b> أرسل رابطها (مثل t.me/addemoji/...) "
                   "أو أرسل ستيكر من حزمة (وأنت مو داخل حزمة)، وتنضاف لحزمي.\n"
                   "🔄 <b>التحويل:</b> اختر «💎 حزمة مميزة» (إيموجي) أو «🖼 حزمة عادية» (ملصقات)، "
                   "وأنسخ كل الملصقات لحزمة جديدة باسمك، تقدر تعدّل عليها وتضيف لها.\n\n"
                   "💡 <b>نصايح للجودة:</b>\n"
                   "• أرسله كـ <b>ملف</b> (بدون ضغط)\n"
                   "• خل الموضوع كبير وبالمنتصف\n"
                   "• الفيديو أقصى مدة 3 ثواني\n"
                   "• الإيموجي المخصص يحتاج تيليجرام بريميوم للاستخدام",
                   Markup([home_row()]))


async def import_link(msg, context, uid: int, name: str):
    ud = context.user_data
    if ud.get("mode") in ("title", "link"):
        ud.pop("mode", None)

    old = next((p for p in get_packs(uid) if p["name"].lower() == name.lower()), None)
    if old and is_editable(old, context.bot.username):
        await msg.reply_text(
            f"📦 <b>هذي الحزمة موجودة عندك</b> باسم «{e(old['title'])}»" + FOOTER,
            reply_markup=Markup(
                ([] if is_editable(old, context.bot.username) else
                 [conv_buttons(f"cv:e:{old['code']}", f"cv:s:{old['code']}")])
                + [[Btn("📂 فتحها", callback_data=f"p:{old['code']}"),
                    Btn("✏️ تغيير الاسم", callback_data=f"ren:{old['code']}")],
                   home_row()]), parse_mode=H)
        return
    try:
        ss = await context.bot.get_sticker_set(name)
    except BadRequest:
        await msg.reply_text("❌ ما لقيت هذي الحزمة، تأكد من الرابط وأعد المحاولة.",
                             reply_markup=Markup([home_row()]))
        return
    mine_auto = ss.name.lower().endswith("_by_" + context.bot.username.lower())
    if not mine_auto:
        # استنساخ تلقائي: ينسخ الحزمة لحزمة جديدة يملكها البوت بنفس الاسم والنوع
        ud.pop("import", None)
        ud.pop("mode", None)
        kind_auto = "custom_emoji" if ss.sticker_type == "custom_emoji" else "regular"
        await convert_pack(msg, context, uid,
                           {"name": ss.name, "title": ss.title, "kind": ss.sticker_type},
                           ss.title, kind_auto)
        return
    ud["import"] = {"name": ss.name, "title": ss.title, "kind": ss.sticker_type}
    kind = "إيموجي مخصص" if ss.sticker_type == "custom_emoji" else "ملصقات"
    mine = ss.name.lower().endswith("_by_" + context.bot.username.lower())
    hint = "" if mine else ("\n\n💡 هذي الحزمة مو من صنع البوت. اختر نوع الحزمة اللي تبيها "
                            "(💎 مميزة أو 🖼 عادية) عشان تعدّل وتضيف وتغيّر الاسم.")
    rows = [] if mine else [conv_buttons("conv:e", "conv:s")]
    rows += [[Btn("✅ حفظ في حزمي", callback_data="imp_ok"),
              Btn("✏️ اكتب اسم ثاني", callback_data="imp_name")],
             [Btn("❌ إلغاء", callback_data="menu")]]
    await msg.reply_text(
        f"🔎 <b>لقيت الحزمة!</b>\n\n📦 الاسم: «{e(ss.title)}»\n"
        f"🔢 العدد: {len(ss.stickers)}\n🏷 النوع: {kind}{hint}" + FOOTER,
        reply_markup=Markup(rows), parse_mode=H)


async def ask_delete_sticker(msg, context, st):
    """يتأكد إن الملصق من الحزمة المختارة ثم يطلب التأكيد قبل الحذف."""
    ud = context.user_data
    p = get_pack(msg.from_user.id, ud.get("del_pack", ""))
    if not p:
        ud.pop("mode", None)
        await msg.reply_text("⚠️ الحزمة غير موجودة.", reply_markup=Markup([home_row()]))
        return
    if (st.set_name or "").lower() != p["name"].lower():
        await msg.reply_text(
            f"⚠️ هذا الملصق مو من حزمة «{e(p['title'])}».\nأرسل ملصق من نفس الحزمة 👇",
            reply_markup=Markup([[Btn("🔙 رجوع", callback_data=f"p:{p['code']}")]]), parse_mode=H)
        return
    ud["del_pending"] = st.file_id
    await msg.reply_text(
        f"⚠️ <b>متأكد تبي تحذف هذا الملصق من «{e(p['title'])}»؟</b>\nما تقدر ترجعه بعد الحذف.",
        reply_markup=Markup([[Btn("✅ تأكيد الحذف", callback_data="dsok"),
                              Btn("❌ إلغاء", callback_data="dsno")]]),
        parse_mode=H)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, uid, ud = update.message, update.effective_user.id, context.user_data
    mode, text = ud.get("mode"), msg.text.strip()

    # --- وضع حذف ملصق: الإيموجي المميز يجي كنص فيه custom_emoji
    if mode == "del_sticker":
        ids = [en.custom_emoji_id for en in (msg.entities or []) if en.type == "custom_emoji"]
        if ids:
            try:
                found = await context.bot.get_custom_emoji_stickers(ids[:1])
            except TelegramError:
                found = []
            if found:
                await ask_delete_sticker(msg, context, found[0])
                return
        await msg.reply_text("🧹 أرسل <b>الملصق</b> (أو الإيموجي المميز) اللي تبي تحذفه 👇",
                             reply_markup=cancel_kb(), parse_mode=H)
        return

    # --- كتابة اسم (تغيير اسم حزمة / اسم لحزمة مضافة بالرابط)
    if mode in ("rename", "import_title"):
        title = text[:64]
        if mode == "rename":
            p = get_pack(uid, ud.pop("rename", ""))
            ud.pop("mode", None)
            if not p:
                await msg.reply_text("⚠️ الحزمة غير موجودة.", reply_markup=Markup([home_row()]))
                return
            where = await apply_title(context, p, title)
            update_pack(uid, p["code"], title=title)
        else:
            pend = ud.pop("import", None)
            ud.pop("mode", None)
            if not pend:
                await msg.reply_text("⚠️ انتهت الجلسة، أرسل الرابط من جديد.",
                                     reply_markup=Markup([home_row()]))
                return
            p = imported_record(pend)
            where = await apply_title(context, p, title)
            p["title"] = title
            save_pack(uid, p)
        note = ("✔️ تغيّر في تيليجرام وفي قائمتك" if where == "tg"
                else "✔️ تغيّر في قائمتك (الحزمة مو من صنع البوت، فما أقدر أغيره في تيليجرام)")
        await msg.reply_text(
            f"✅ <b>تم!</b> اسم الحزمة: «{e(title)}»\n{note}" + FOOTER,
            reply_markup=Markup([[Btn("📂 فتح الحزمة", callback_data=f"p:{p['code']}"),
                                  Btn("📦 حزمي", callback_data="mine")], home_row()]),
            parse_mode=H)
        return

    # --- اسم الحزمة الجديدة عند التحويل
    if mode == "conv_title":
        pend = ud.pop("import", None)
        ud.pop("mode", None)
        if not pend:
            await msg.reply_text("⚠️ انتهت الجلسة، أرسل الرابط من جديد.",
                                 reply_markup=Markup([home_row()]))
            return
        await convert_pack(msg, context, uid, pend, text[:64] or pend["title"],
                           ud.pop("conv_kind", "custom_emoji"))
        return

    # --- رابط حزمة
    name = parse_link(text)
    if name:
        await import_link(msg, context, uid, name)
        return
    if mode == "link":
        await msg.reply_text("⚠️ هذا مو رابط حزمة صحيح.\nمثال: <code>https://t.me/addemoji/اسم</code>",
                             reply_markup=cancel_kb(), parse_mode=H)
        return

    if mode != "title":
        await msg.reply_text("👇 اختر من القائمة" + FOOTER, reply_markup=main_kb(), parse_mode=H)
        return

    # --- اسم حزمة جديدة
    title = text[:64]
    kind = ud.pop("new_kind", "custom_emoji")
    code = make_code(title if kind == "custom_emoji" else "s:" + title)
    name = make_name(code, uid, context.bot.username)
    old = get_pack(uid, code)
    ud["active"] = old or {"code": code, "name": name, "title": title, "kind": kind, "own": True}
    ud["mode"] = "media"
    note = "\n(هذي الحزمة موجودة عندك، راح ينضاف لها)" if old else ""
    await msg.reply_text(
        f"✅ <b>تمام! حزمة «{e(title)}»</b>\n🏷 {kind_label(pack_kind(ud['active']))}{note}\n\n"
        "📤 الحين أرسل صورة أو فيديو أو GIF\n"
        "💡 للجودة الأعلى أرسله كـ <b>ملف</b>." + FOOTER,
        reply_markup=cancel_kb(), parse_mode=H)


async def on_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, uid, ud = update.message, update.effective_user.id, context.user_data

    if ud.get("mode") == "del_sticker":
        if msg.sticker:
            await ask_delete_sticker(msg, context, msg.sticker)
        else:
            await msg.reply_text("🧹 أرسل <b>ملصق</b> من الحزمة (مو صورة) 👇",
                                 reply_markup=cancel_kb(), parse_mode=H)
        return

    if ud.get("mode") in ("title", "rename", "import_title", "link", "conv_title"):
        await msg.reply_text("✍️ أكمل الخطوة الحالية أول (اكتب الاسم أو أرسل الرابط).",
                             reply_markup=cancel_kb())
        return
    active = ud.get("active")
    if msg.sticker and msg.sticker.set_name and not active:  # ستيكر من حزمة = عرض الحزمة للتحويل
        await import_link(msg, context, uid, msg.sticker.set_name)
        return
    if not active:
        await msg.reply_text("🤔 <b>اختر حزمة أولًا</b> 👇" + FOOTER,
                             reply_markup=main_kb(), parse_mode=H)
        return

    if msg.photo:
        media, suffix, is_video = msg.photo[-1], ".jpg", False
    elif msg.video or msg.animation or msg.video_note:
        media, suffix, is_video = msg.video or msg.animation or msg.video_note, ".mp4", True
    elif msg.sticker and not msg.sticker.is_animated:
        is_video = msg.sticker.is_video
        media, suffix = msg.sticker, ".webm" if is_video else ".webp"
    elif msg.document and (msg.document.mime_type or "").startswith(("image/", "video/")):
        mime = msg.document.mime_type
        is_video = mime.startswith("video/") or mime == "image/gif"
        media, suffix = msg.document, "." + mime.split("/")[1]
    else:
        await msg.reply_text("أرسل صورة أو فيديو أو GIF.")
        return

    if media.file_size and media.file_size > 20 * 1024 * 1024:
        await msg.reply_text("الملف أكبر من 20 ميجا، صغّره وأعد إرساله.")
        return

    # طابور بالترتيب: كل ملف ينضاف حسب ترتيب إرسالك (رقم الرسالة) مو حسب سرعة وصوله
    queue = ud.setdefault("queue", [])
    queue.append((order_key(getattr(media, "file_name", None), msg.message_id),
                  msg, active, media.file_id, suffix, is_video))
    if ud.get("worker_on"):      # فيه عامل شغال، يلقط هذا الملف بدوره
        return
    ud["worker_on"] = True
    try:
        while True:              # ينتظر لين يوصل كل اللي أرسلته
            n = len(queue)
            await asyncio.sleep(QUEUE_WAIT)
            if len(queue) == n:
                break
        while queue:
            queue.sort(key=lambda it: it[0])
            key, m, act, fid, suf, vid = queue.pop(0)
            if await add_emoji(m, context, uid, act, fid, suf, vid):
                await place_in_order(context, ud, act, key)
    finally:
        ud["worker_on"] = False


def order_key(fname, mid: int):
    """مفتاح الترتيب: لو اسم الملف فيه وقت التصوير (VID_20261218_162600) نرتّب بالوقت
    (الأقدم تصويرًا أول)، وإلا نرتّب حسب ترتيب الإرسال."""
    if fname and re.search(r"\d{6,}", fname):
        return (1, re.sub(r"\d+", lambda m: m.group().zfill(12), fname.lower()), mid)
    return (0, "", mid)


async def place_in_order(context, ud, active, mid):
    """يرتّب الملصق الجديد في مكانه الصحيح حسب ترتيب إرسالك (حتى لو وصل متأخر)."""
    now = time.time()
    book = ud.setdefault("ord", {})
    o = book.get(active["code"])
    if not o or now - o["t"] > 180:          # جلسة جديدة
        o = book[active["code"]] = {"base": None, "ids": [], "t": now}
    o["t"] = now
    try:
        ss = await context.bot.get_sticker_set(active["name"])
    except TelegramError:
        return
    n = len(ss.stickers)
    if o["base"] is None:
        o["base"] = n - 1                     # عدد الملصقات قبل أول ملصق انضاف الحين
    pos = o["base"] + sum(1 for i in o["ids"] if i < mid)
    o["ids"].append(mid)
    if pos < n - 1:                           # وصل متأخر: انقله لمكانه
        try:
            await context.bot.set_sticker_position_in_set(ss.stickers[-1].file_id, pos)
        except TelegramError as err:
            print("set_sticker_position_in_set:", err)


async def add_emoji(msg, context, uid, active, file_id, suffix, is_video):
    kind = pack_kind(active)
    wait = await msg.reply_text(f"⏳ جاري تجهيز ال{noun(kind)} بأعلى جودة...")
    fit, fast = get_fit(uid), get_fast(uid)
    title, name = active["title"], active["name"]
    stage = "download"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / ("in" + suffix)
            out = Path(tmp) / ("out.webm" if is_video else "out.png")
            try:
                await download_file(context, file_id, src)
            except BadRequest as err:
                if "too big" in str(err).lower():
                    raise ValueError("الملف كبير على تيليجرام (أكبر من 20 ميجا)، صغّره وأعد إرساله")
                raise
            stage = "process"
            await push_sticker(context, uid, name, title, src, out, is_video, fit, EMOJI, kind, fast)

        save_pack(uid, active)
        await wait.edit_text(
            f"✅ <b>تم إضافة ال{noun(kind)}!</b>\n📦 الحزمة: «{e(title)}»\n\n"
            f"أرسل {noun(kind)} ثاني وينضاف لنفس الحزمة مباشرة 👇" + FOOTER,
            reply_markup=Markup([
                [Btn("🔗 فتح الحزمة", url=pack_url(active))],
                [Btn("➕ حزمة جديدة", callback_data="new"), Btn("🏠 القائمة", callback_data="menu")],
            ]), parse_mode=H)
        return True
    except ValueError as err:
        await wait.edit_text(f"❌ {e(str(err))}", reply_markup=Markup([home_row()]))
        return False
    except subprocess.TimeoutExpired:
        await wait.edit_text("❌ الترميز طوّل كثير. فعّل «الترميز السريع» من الإعدادات أو جرّب مقطع أقصر.",
                             reply_markup=Markup([home_row()]))
        return False
    except (subprocess.SubprocessError, TelegramError) as err:
        print("ERROR:", type(err).__name__, err)
        await wait.edit_text(f"❌ فشل في مرحلة [{stage}]: {type(err).__name__}\n{e(str(err)[:300])}",
                             reply_markup=Markup([home_row()]))
        return False


async def post_init(app: Application):
    app.bot_data["ka_task"] = asyncio.create_task(keepalive.ping_loop())
    try:
        await app.bot.set_my_commands([BotCommand("start", "القائمة الرئيسية 👑")])
        await app.bot.set_my_description(
            "👑 KLASH — مصنع الإيموجي\nحوّل صورك وفيديوهاتك وGIF إلى إيموجي تليجرام بجودة عالية ✨\n"
            f"© KLASH • جميع الحقوق محفوظة • المطور @{DEV}")
        await app.bot.set_my_short_description(f"👑 KLASH • مصنع الإيموجي | المطور @{DEV}")
    except TelegramError as err:
        print("post_init:", err)


def main():
    print("== KLASH Emoji Bot | نسخة 9 ==")
    keepalive.start_server()  # يشتغل فقط على الاستضافة (لما PORT موجود)
    app = (Application.builder().token(BOT_TOKEN).post_init(post_init)
           .concurrent_updates(True)
           # مهل أطول عشان الرفع والتحميل ما يفشل مع النت البطيء أو الـVPN
           .connect_timeout(60).read_timeout(180).write_timeout(180).pool_timeout(60)
           .get_updates_connect_timeout(60).get_updates_read_timeout(60)
           .build())
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(MessageHandler(
        filters.PHOTO | filters.VIDEO | filters.ANIMATION | filters.VIDEO_NOTE
        | filters.Sticker.ALL | filters.Document.ALL, on_media))
    app.run_polling()


if __name__ == "__main__":
    main()
