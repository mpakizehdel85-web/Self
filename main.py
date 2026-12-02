import asyncio
import html
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from telethon import TelegramClient, events, functions
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

# ============================================================
# SETTINGS
# ============================================================

API_ID = int(os.environ["TELEGRAM_API_ID"])
API_HASH = os.environ["TELEGRAM_API_HASH"]
PHONE = os.environ["TELEGRAM_PHONE"]

TELEGRAM_SESSION = os.environ.get("TELEGRAM_SESSION", "").strip()
PASSWORD_2FA = os.environ.get("TELEGRAM_2FA_PASSWORD", "")
PORT = int(os.environ.get("PORT", "8000"))
START_TIME = time.time()

# ============================================================
# TELEGRAM CLIENT
# ============================================================

if TELEGRAM_SESSION:
    print("[SESSION] TELEGRAM_SESSION found.")
    print("[SESSION] Starting with existing StringSession.")
    SESSION = StringSession(TELEGRAM_SESSION)
else:
    print("[SESSION] No TELEGRAM_SESSION found.")
    print("[SESSION] Starting with a new temporary StringSession.")
    SESSION = StringSession()

client = TelegramClient(
    SESSION,
    API_ID,
    API_HASH,
    auto_reconnect=True,
    connection_retries=None,
    request_retries=5,
    retry_delay=5,
    flood_sleep_threshold=60,
)

# ============================================================
# LOGIN WEB PAGE
# ============================================================

login_state = "starting"
login_message = "Connecting to Telegram..."
MAIN_LOOP = None

code_queue = asyncio.Queue()
password_queue = asyncio.Queue()

def set_login_state(state, message):
    global login_state, login_message
    login_state = state
    login_message = message
    print("[LOGIN]", message)

def page_template(content):
    return f"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Telegram Userbot</title>
<style>
body {{ margin:0; min-height:100vh; display:grid; place-items:center; background:#10131a; color:#fff; font-family:system-ui,sans-serif; }}
main {{ width:min(92vw,400px); padding:28px; box-sizing:border-box; border-radius:16px; background:#191e28; border:1px solid #303746; }}
input {{ width:100%; box-sizing:border-box; padding:12px; margin-top:8px; border-radius:9px; border:1px solid #465064; background:#0d1117; color:#fff; font-size:17px; }}
button {{ width:100%; margin-top:18px; padding:12px; border:0; border-radius:9px; background:#4f8cff; color:white; font-size:16px; font-weight:700; }}
p {{ color:#b8c0cf; line-height:1.5; }}
</style>
</head>
<body>
<main>{content}</main>
</body>
</html>"""

def login_page():
    if login_state == "code":
        return page_template("""
<h2>Telegram Login</h2>
<p>کد یک‌بارمصرف تلگرام را وارد کن.</p>
<form method="post" action="/code" autocomplete="off">
<label>Login Code</label>
<input name="code" type="text" inputmode="numeric" autocomplete="one-time-code" required>
<button type="submit">ورود</button>
</form>
""")
    if login_state == "password":
        return page_template("""
<h2>Two-Step Verification</h2>
<p>رمز دو مرحله‌ای تلگرام را وارد کن.</p>
<form method="post" action="/password" autocomplete="off">
<label>2FA Password</label>
<input name="password" type="password" autocomplete="current-password" required>
<button type="submit">ادامه</button>
</form>
""")
    if login_state == "authenticated":
        return page_template("""
<h2>✅ Telegram Connected</h2>
<p>Userbot با موفقیت متصل شده است.</p>
<p>برای دریافت Session در Saved Messages، دستور <b>.session</b> را ارسال کن.</p>
""")
    return page_template(f"""
<h2>Telegram Userbot</h2>
<p>{html.escape(login_message)}</p>
<meta http-equiv="refresh" content="2">
""")

class LoginHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/":
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        body = login_page().encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        values = parse_qs(body, keep_blank_values=True)

        if self.path == "/code":
            code = values.get("code", [""])[0].strip()
            if not code.isdigit():
                self.send_error(HTTPStatus.BAD_REQUEST, "Invalid code")
                return
            if MAIN_LOOP:
                asyncio.run_coroutine_threadsafe(code_queue.put(code), MAIN_LOOP)
            self.redirect()
            return

        if self.path == "/password":
            password = values.get("password", [""])[0]
            if not password:
                self.send_error(HTTPStatus.BAD_REQUEST, "Password required")
                return
            if MAIN_LOOP:
                asyncio.run_coroutine_threadsafe(password_queue.put(password), MAIN_LOOP)
            self.redirect()
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    def redirect(self):
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", "/")
        self.end_headers()

    def log_message(self, format, *args):
        return

def start_web_server():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), LoginHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"[WEB] Login page running on port {PORT}")
    return server

# ============================================================
# AUTHENTICATION
# ============================================================

async def authenticate():
    await client.connect()
    if await client.is_user_authorized():
        set_login_state("authenticated", "Existing Telegram session is valid.")
        print("[LOGIN] Existing Telegram session reused.")
        return

    print("[LOGIN] Session is not authorized.")
    set_login_state("starting", "Requesting a new Telegram login code...")
    await client.send_code_request(PHONE)
    set_login_state("code", "Telegram login code requested.")
    print("[LOGIN] Waiting for login code...")
    code = await code_queue.get()

    try:
        await client.sign_in(phone=PHONE, code=code)
    except SessionPasswordNeededError:
        print("[LOGIN] Telegram requires 2FA password.")
        set_login_state("password", "Telegram requires your 2FA password.")
        password = PASSWORD_2FA if PASSWORD_2FA else await password_queue.get()
        await client.sign_in(password=password)

    set_login_state("authenticated", "Authentication successful.")
    print("[LOGIN] Authentication successful.")

# ============================================================
# HELPER FOR CHAT TITLE/LINK
# ============================================================

async def get_chat_display_info(chat_id):
    try:
        chat = await client.get_entity(chat_id)
        name = getattr(chat, 'title', None) or getattr(chat, 'first_name', 'Unknown')
        if getattr(chat, 'username', None):
            return f"[{name}](https://t.me/{chat.username})"
        else:
            return f"{name} (`{chat_id}`)"
    except Exception:
        return f"Chat ID: `{chat_id}`"

# ============================================================
# COMMAND REGISTRY
# ============================================================

COMMAND_DESCRIPTIONS = {
    ".session": "دریافت رشته سشن",
    ".set": "زمان‌بندی ارسال پیام",
    ".reply": "تنظیم پاسخ خودکار",
    ".stopreply": "توقف پاسخ خودکار",
    ".cat": "فعال‌سازی حالت نجات پیشی (مخفی)",
    ".stopcat": "توقف نجات پیشی",
    ".uptime": "نمایش مدت‌زمان فعالیت بات",
    ".fish": "فعال‌سازی اتوماسیون ماهی با بازه دلخواه",
    ".stopfish": "توقف اتوماسیون ماهی",
    ".chiko": "فعال‌سازی کار و چیکو پروفیت",
    ".stopchiko": "توقف اتوماسیون چیکو",
    ".jag": "ارسال خودکار دو پیام هر ساعت",
    ".stopjag": "توقف اتوماسیون جق",
    ".automeo": "ارسال خودکار meo هر ۵ دقیقه",
    ".stopautomeo": "توقف ارسال خودکار meo",
    ".autoreact": "تنظیم ریکشن خودکار",
    ".stopautoreact": "توقف ریکشن خودکار",
    ".readmentions": "سین کردن منشن‌های این چت",
    ".userinfo": "نمایش اطلاعات کاربر با ریپلای یا آیدی",
    ".tag": "تگ کردن هوشمند کاربران",
    ".kazino": "اجرای اتوماسیون کازینو روی پیام ریپلای‌شده",
    ".stopkazino": "توقف اتوماسیون کازینو",
    ".stopall": "توقف تمام اتوماسیون‌های قابل‌کنترل",
    ".status": "گزارش وضعیت قابلیت‌ها و چت‌های فعال",
    ".i": "نمایش فهرست دستورات",
    ".ping": "بررسی آنلاین بودن",
    ".whoami": "اطلاعات حساب کاربری"
}
@client.on(events.NewMessage(outgoing=True, pattern=r"^\.i$"))
async def short_help_list(event):
    lines = ["📋 **لیست خلاصه دستورات:**\n"]
    for cmd, desc in COMMAND_DESCRIPTIONS.items():
        lines.append(f"`{cmd}` : {desc}")
    await event.edit("\n".join(lines))

# ============================================================
# .SESSION
# ============================================================

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.session$"))
async def send_session(event):
    try:
        session_string = client.session.save()
        if not session_string:
            await event.edit("❌ Session هنوز آماده نیست.")
            return
        await client.send_message("me", session_string)
        await event.edit("✅ TELEGRAM_SESSION در Saved Messages ارسال شد.")
    except Exception as error:
        await event.edit(f"❌ خطا:\n{error}")

# ============================================================
# CHIKO AUTOMATIONS
# .chiko      -> کار، پروفیت، ماشین
# .stopchiko  -> توقف همه
# .jag        -> هر ساعت دو پیام
# .stopjag    -> توقف
# ============================================================

import asyncio
import random

chiko_tasks = {}
jag_tasks = {}
chiko_tenfold_next = {}  # برای تشخیص پیام ده‌برابری

async def send_and_delete(chat_id, text):
    """ارسال پیام با تایپ انسانی و حذف با تاخیر تصادفی."""
    async with client.action(chat_id, 'typing'):
        await asyncio.sleep(random.uniform(2.0, 4.0))

    message = await client.send_message(chat_id, text)
    await asyncio.sleep(random.uniform(1.5, 3.5))

    try:
        await message.delete()
    except Exception as error:
        print("[AUTO DELETE ERROR]", error)

    return message

async def wait_for_panel(chat_id, reply_to_id, timeout=20):
    """پیدا کردن پنل ربات که در پاسخ به پیام ما ارسال شده."""
    for _ in range(timeout):
        async for message in client.iter_messages(chat_id, limit=15):
            if (
                message.reply_to_msg_id == reply_to_id
                and message.buttons
            ):
                return message
        await asyncio.sleep(1)

    print("[CHIKO] پنل پیدا نشد.")
    return None

async def click_random_button(message):
    """انتخاب تصادفی یکی از دکمه‌های پنل با تاخیر انسانی ۵ تا ۱۰ ثانیه."""
    buttons = []
    for row_index, row in enumerate(message.buttons or []):
        for col_index, button in enumerate(row):
            if getattr(button, "text", None):
                buttons.append((row_index, col_index))

    if not buttons:
        return False

    row_index, col_index = random.choice(buttons)

    # تاخیر ۵ تا ۱۰ ثانیه
    delay = random.uniform(5.0, 10.0)
    print(f"[CHIKO] انتظار {delay:.1f} ثانیه برای کلیک...")
    await asyncio.sleep(delay)

    try:
        await message.click(row_index, col_index)
        print("[CHIKO] دکمه انتخاب شد.")
        return True
    except Exception as error:
        print("[CHIKO BUTTON ERROR]", error)
        return False

# ------------------------------------------------------------
# CHIKO KAR (هر ۱۳ دقیقه + جبران ده‌برابری)
# ------------------------------------------------------------

async def run_chiko_kar(chat_id):
    try:
        async with client.action(chat_id, 'typing'):
            await asyncio.sleep(random.uniform(2.0, 4.0))
            
        sent = await client.send_message(chat_id, "چیکو کار")
        panel = await wait_for_panel(chat_id, sent.id)

        # حذف پیام خودمان بعد از ۱.۵ تا ۳.۵ ثانیه
        await asyncio.sleep(random.uniform(1.5, 3.5))
        try:
            await sent.delete()
        except Exception:
            pass

        if panel:
            await click_random_button(panel)

    except Exception as error:
        print("[CHIKO KAR ERROR]", error)

# ------------------------------------------------------------
# CHIKO PROFIT (هر ۱ ساعت)
# ------------------------------------------------------------

async def run_chiko_profit(chat_id):
    try:
        await send_and_delete(chat_id, "چیکو پروفیت")
    except Exception as error:
        print("[CHIKO PROFIT ERROR]", error)

# ------------------------------------------------------------
# CHIKO MACHINE (هر ۴ ساعت و ۲ دقیقه)
# ------------------------------------------------------------

async def run_chiko_machine(chat_id):
    try:
        # ۱. تایپ کردن انسانی قبل از ارسال
        async with client.action(chat_id, 'typing'):
            await asyncio.sleep(random.uniform(2.0, 4.0))

        sent = await client.send_message(chat_id, "چیکو ماشین")
        panel = await wait_for_panel(chat_id, sent.id)

        # حذف پیام خودمان
        await asyncio.sleep(random.uniform(1.5, 3.5))
        try:
            await sent.delete()
        except Exception:
            pass

        if not panel:
            print("[CHIKO MACHINE] پنل پیدا نشد.")
            return

        # ۲. تأخیر انسانی ۵ تا ۱۰ ثانیه قبل از کلیک اول (جمع کن)
        await asyncio.sleep(random.uniform(5.0, 10.0))

        clicked_collect = False
        for row in panel.buttons:
            for button in row:
                if "جمع کن" in getattr(button, "text", ""):
                    await button.click()
                    clicked_collect = True
                    break
            if clicked_collect:
                break

        if not clicked_collect:
            print("[CHIKO MACHINE] دکمه 'جمع کن' پیدا نشد.")
            return

        # ۳. کمی صبر می‌کنیم تا ربات پیام جدید (با دکمه قاچاق) رو بفرسته
        await asyncio.sleep(random.uniform(2.0, 4.0))

        # ۴. دنبال دکمه قاچاق می‌گردیم (توی پیام‌های اخیر)
        async for msg in client.iter_messages(chat_id, limit=5):
            if msg.buttons:
                # تأخیر ۵ تا ۱۰ ثانیه قبل از کلیک دوم (قاچاق)
                delay = random.uniform(5.0, 10.0)
                print(f"[CHIKO MACHINE] انتظار {delay:.1f} ثانیه برای کلیک قاچاق...")
                await asyncio.sleep(delay)

                clicked_traffic = False
                for row in msg.buttons:
                    for button in row:
                        if "قاچاق" in getattr(button, "text", ""):
                            await button.click()
                            clicked_traffic = True
                            break
                    if clicked_traffic:
                        break

                # ۵. بررسی دکمه آزادسازی
                if clicked_traffic:
                    await asyncio.sleep(random.uniform(2.0, 4.0))
                    async for new_msg in client.iter_messages(chat_id, limit=3):
                        if new_msg.buttons:
                            unlocked = False
                            for row in new_msg.buttons:
                                for button in row:
                                    btn_text = getattr(button, "text", "")
                                    if "ازادش کن" in btn_text or "آزادش کن" in btn_text:
                                        # تأخیر ۵ تا ۱۰ ثانیه قبل از کلیک سوم
                                        await asyncio.sleep(random.uniform(5.0, 10.0))
                                        await button.click()
                                        print("[CHIKO MACHINE] ماشین آزاد شد.")
                                        unlocked = True
                                        break
                                if unlocked:
                                    break
                            if unlocked:
                                break
                break # بعد از پیدا کردن پیام دارای دکمه، از حلقه خارج میشویم
                
    except Exception as error:
        print("[CHIKO MACHINE ERROR]", error)

# ------------------------------------------------------------
# LOOP MANAGER & DETECTOR
# ------------------------------------------------------------

async def chiko_loop(chat_id, key, interval, action):
    try:
        while True:
            try:
                await action(chat_id)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                print(f"[CHIKO {key.upper()} ERROR]", error)

            # تنظیم زمان انتظار بر اساس وضعیت
            if key == "kar":
                if chiko_tenfold_next.get(chat_id, False):
                    # نوبت ده‌برابری: ۱۴ دقیقه + چند ثانیه تأخیر
                    wait_time = (14 * 60) + random.uniform(2, 4)
                    chiko_tenfold_next[chat_id] = False
                    print(f"[CHIKO] نوبت ده‌برابری، انتظار {wait_time:.1f} ثانیه...")
                else:
                    # نوبت عادی: ۱۳ دقیقه + چند ثانیه تأخیر (برای جلوگیری از سوختن نوبت)
                    wait_time = (13 * 60) + random.uniform(2, 15)
                    print(f"[CHIKO] نوبت عادی، انتظار {wait_time:.1f} ثانیه...")
            else:
                wait_time = interval

            await asyncio.sleep(wait_time)

    except asyncio.CancelledError:
        pass

@client.on(events.NewMessage())
async def detect_chiko_tenfold(event):
    if event.chat_id not in chiko_tasks or event.out:
        return

    text = event.raw_text or ""
    if "بعدی ده برابره" in text or "بعدی ۱۰ برابره" in text or "بعدی 10 برابره" in text:
        chiko_tenfold_next[event.chat_id] = True
        print(f"[CHIKO] پیام ده‌برابری شناسایی شد. نوبت بعدی ۱۴ دقیقه.")

# ------------------------------------------------------------
# CHIKO COMMANDS
# ------------------------------------------------------------

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.chiko$"))
async def start_chiko(event):
    chat_id = event.chat_id
    existing = chiko_tasks.get(chat_id, {})
    
    if existing and any(not task.done() for task in existing.values()):
        await event.edit("⚠️ اتوماسیون چیکو از قبل فعال است.")
        return

    chiko_tenfold_next[chat_id] = False

    chiko_tasks[chat_id] = {
        "kar": asyncio.create_task(chiko_loop(chat_id, "kar", 13 * 60, run_chiko_kar)),
        "profit": asyncio.create_task(chiko_loop(chat_id, "profit", 60 * 60, run_chiko_profit)),
        "machine": asyncio.create_task(chiko_loop(chat_id, "machine", (4 * 60 * 60) + 120, run_chiko_machine))
    }

    await event.edit(
        "✅ اتوماسیون چیکو فعال شد:\n"
        "🔹 کار: هر ۱۳ دقیقه (+ چند ثانیه)\n"
        "🔹 در صورت پیام ده‌برابری: ۱۴ دقیقه\n"
        "🔹 چیکو پروفیت: هر ۱ ساعت\n"
        "🔹 ماشین: هر ۴ ساعت و ۲ دقیقه\n"
        "🖱 تأخیر کلیک‌ها: ۵ تا ۱۰ ثانیه\n\n"
        "🧹 پیام‌ها با تأخیر تصادفی حذف می‌شوند."
    )

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.stopchiko$"))
async def stop_chiko(event):
    tasks = chiko_tasks.pop(event.chat_id, {})
    chiko_tenfold_next.pop(event.chat_id, None)

    if not tasks:
        await event.edit("❌ اتوماسیون چیکو فعال نیست.")
        return

    for task in tasks.values():
        task.cancel()

    await event.edit("🛑 اتوماسیون کار، پروفیت و ماشین متوقف شدند.")


# ------------------------------------------------------------
# JAG
# هر ساعت دو پیام جداگانه
# ------------------------------------------------------------

async def jag_loop(chat_id):
    try:
        while True:
            try:
                await send_and_delete(chat_id, "جق")
                await asyncio.sleep(2)
                await send_and_delete(chat_id, "رابطه")
            except asyncio.CancelledError:
                raise
            except Exception as error:
                print("[JAG ERROR]", error)

            await asyncio.sleep(60 * 60)

    except asyncio.CancelledError:
        pass


@client.on(events.NewMessage(outgoing=True, pattern=r"^\.jag$"))
async def start_jag(event):
    chat_id = event.chat_id

    if chat_id in jag_tasks and not jag_tasks[chat_id].done():
        await event.edit("⚠️ اتوماسیون جق از قبل فعال است.")
        return

    jag_tasks[chat_id] = asyncio.create_task(jag_loop(chat_id))
    await event.edit("✅ اتوماسیون فعال شد؛ هر ساعت دو پیام جداگانه ارسال می‌شود.")


@client.on(events.NewMessage(outgoing=True, pattern=r"^\.stopjag$"))
async def stop_jag(event):
    task = jag_tasks.pop(event.chat_id, None)

    if task:
        task.cancel()
        await event.edit("🛑 اتوماسیون جق متوقف شد.")
    else:
        await event.edit("❌ اتوماسیون جق فعال نیست.")
# ============================================================
# TIME PARSER & .SET
# ============================================================

def parse_interval(value):
    value = value.strip().lower()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(s|m|h)", value)
    if match:
        number = float(match.group(1))
        unit = match.group(2)
        if unit == "s": return number
        if unit == "m": return number * 60
        if unit == "h": return number * 3600
    if re.fullmatch(r"\d+(?:\.\d+)?", value):
        return float(value) * 60
    return None

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.set(?:\s|$)?"))
async def set_scheduled_messages(event):
    match = re.fullmatch(r"\.set\s+(\d+)\s+(.+?)\s+(\d+(?:\.\d+)?[smh]?)", event.raw_text.strip(), re.IGNORECASE)
    if not match:
        await event.edit("❌ فرمت اشتباه.\nمثال:\n`.set 3 سلام 5m`")
        return

    count = int(match.group(1))
    message_text = match.group(2).strip()
    interval = parse_interval(match.group(3))

    if count <= 0 or interval is None or interval <= 0:
        await event.edit("❌ مقادیر نامعتبر است.")
        return

    now = datetime.now(timezone.utc)
    scheduled = 0
    try:
        for index in range(1, count + 1):
            schedule_time = now + timedelta(seconds=interval * index)
            await client.send_message(event.chat_id, message_text, schedule=schedule_time)
            scheduled += 1
        await event.edit(f"✅ {scheduled} پیام زمان‌بندی شد.")
    except Exception as error:
        await event.edit(f"❌ خطا: {error}")

# ============================================================
# .REPLY
# ============================================================

reply_rules = {}

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.reply(?:\s|$)?"))
async def create_reply(event):
    match = re.fullmatch(r"\.reply\s+(.+?)\s+to\s+(.+)", event.raw_text.strip(), re.IGNORECASE)
    if not match:
        await event.edit("❌ فرمت:\n`.reply جواب to متن`")
        return

    response = match.group(1).strip()
    trigger = match.group(2).strip()

    if event.chat_id not in reply_rules:
        reply_rules[event.chat_id] = {}

    reply_rules[event.chat_id][trigger.casefold()] = response
    await event.edit(f"✅ ریپلای فعال شد\nهدف: {trigger}\nپاسخ: {response}")

@client.on(events.NewMessage())
async def automatic_reply(event):
    if event.out or event.reply_to_msg_id:
        return
    chat_id = event.chat_id
    if chat_id not in reply_rules:
        return
    incoming = event.raw_text.strip()
    response = reply_rules[chat_id].get(incoming.casefold())
    if response:
        try:
            await event.reply(response)
        except Exception:
            pass

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.stopreply$"))
async def stop_reply(event):
    reply_rules.pop(event.chat_id, None)
    await event.edit("🛑 ریپلای خودکار متوقف شد.")

# ============================================================
# .CAT (SILENT MODE)
# ============================================================

cat_chats = set()

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.cat$"))
async def start_cat(event):
    cat_chats.add(event.chat_id)
    try:
        await event.delete()
    except Exception:
        pass

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.stopcat$"))
async def stop_cat(event):
    cat_chats.discard(event.chat_id)
    await event.edit("🛑 حالت نجات پیشی متوقف شد.")

async def check_cat_message(message):
    if message.chat_id not in cat_chats or not message.buttons:
        return
    for row in message.buttons:
        for button in row:
            text = getattr(button, "text", "")
            if text and "نجات پیشی خیابونی" in text:
                try:
                    await message.click(text=text)
                except Exception:
                    pass
                return

@client.on(events.NewMessage())
async def cat_new_message(event):
    await check_cat_message(event.message)

@client.on(events.MessageEdited())
async def cat_edited_message(event):
    await check_cat_message(event.message)

# ============================================================
# .UPTIME
# ============================================================

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.uptime$"))
async def uptime_bot(event):
    uptime_seconds = int(time.time() - START_TIME)
    hours, remainder = divmod(uptime_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    await event.edit(f"⏱ **آب‌تایم بات:** {hours} ساعت و {minutes} دقیقه و {seconds} ثانیه")

# ============================================================
# .FISH (DYNAMIC INTERVAL)
# ============================================================

fish_task_running = None

async def run_fish_workflow(client, chat_id):
    try:
        # ارسال ماهی
        fish_message = await client.send_message(chat_id, "ماهی")

        # یک ثانیه بعد خود پیام «ماهی» پاک شود
        await asyncio.sleep(1)

        try:
            await fish_message.delete()
        except Exception:
            pass

        # ادامه دقیقاً مثل قبل
        await asyncio.sleep(3)

        async for message in client.iter_messages(chat_id, limit=3):
            if message.text and message.buttons:
                text_content = message.text

                if "افسانه‌ای" in text_content or "افسانه ای" in text_content:
                    target_text = "بندازش تو یخچال"
                else:
                    target_text = "فروش ماهی"

                clicked = False

                for row in message.buttons:
                    for button in row:
                        if target_text in getattr(button, "text", ""):
                            await button.click()
                            clicked = True
                            break

                    if clicked:
                        break

                break

    except Exception as error:
        print("[FISH ERROR]", error)


@client.on(events.NewMessage(outgoing=True, pattern=r"^\.fish(?:\s|$)?"))
async def start_fish_loop(event):
    global fish_task_running

    cmd_text = event.raw_text.strip()
    match = re.search(r"^\.fish\s+(.+)$", cmd_text, re.IGNORECASE)

    if not match:
        await event.edit(
            "❌ لطفا زمان را وارد کنید.\n"
            "مثال:\n"
            "`.fish 11m` یا `.fish 30s` یا `.fish 1h`"
        )
        return

    interval_str = match.group(1).strip()
    interval_seconds = parse_interval(interval_str)

    if interval_seconds is None or interval_seconds <= 0:
        await event.edit("❌ فرمت زمان نامعتبر است.")
        return

    chat_id = event.chat_id

    await event.edit(
        f"🎣 اتوماسیون ماهی فعال شد (هر {interval_str} یک‌بار)."
    )

    async def loop_job():
        while True:
            await run_fish_workflow(client, chat_id)
            await asyncio.sleep(interval_seconds)

    if fish_task_running:
        fish_task_running.cancel()

    fish_task_running = asyncio.create_task(loop_job())


@client.on(events.NewMessage(outgoing=True, pattern=r"^\.stopfish$"))
async def stop_fish_loop(event):
    global fish_task_running

    if fish_task_running:
        fish_task_running.cancel()
        fish_task_running = None
        await event.edit("🛑 اتوماسیون ماهی متوقف شد.")
    else:
        await event.edit("❌ هیچ اتوماسیونی فعالی وجود ندارد.")
# ============================================================
# .AUTOMEO (AUTO MEO EVERY 5 MINUTES)
# ============================================================

automeo_tasks = {}

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.automeo$"))
async def start_automeo(event):
    chat_id = event.chat_id

    if chat_id in automeo_tasks:
        await event.edit("⚠️ ارسال خودکار meo از قبل در این چت فعال است.")
        return

    await event.edit("🐱 **ارسال خودکار meo هر ۵ دقیقه فعال شد.**")

    async def meo_loop():
        while True:
            try:
                # ارسال meo
                meo_message = await client.send_message(chat_id, "meo")

                # یک ثانیه بعد فقط همین پیام حذف شود
                await asyncio.sleep(1)

                try:
                    await meo_message.delete()
                except Exception as delete_error:
                    print("[AUTOMEO DELETE ERROR]", delete_error)

            except Exception as err:
                print("[AUTOMEO ERROR]", err)

            # ۵ دقیقه تا ارسال بعدی
            await asyncio.sleep(300)

    task = asyncio.create_task(meo_loop())
    automeo_tasks[chat_id] = task


@client.on(events.NewMessage(outgoing=True, pattern=r"^\.stopautomeo$"))
async def stop_automeo(event):
    chat_id = event.chat_id

    task = automeo_tasks.pop(chat_id, None)

    if task:
        task.cancel()
        await event.edit("🛑 ارسال خودکار meo در این چت متوقف شد.")
    else:
        await event.edit("❌ هیچ ارسال خودکاری در این چت فعال نیست.")
# ============================================================
# AUTO-REACTION FEATURE
# ============================================================

autoreact_rules = {}

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.autoreact(?:\s|$)"))
async def set_autoreact(event):
    cmd_text = event.raw_text.strip()
    match = re.match(r"^\.autoreact\s+(.+?)\s+([^\s]+)$", cmd_text)
    
    target = None
    emoji = None

    if match:
        target = match.group(1).strip()
        emoji = match.group(2).strip()
    elif event.is_reply:
        parts = cmd_text.split()
        if len(parts) == 2:
            emoji = parts[1].strip()
            reply_msg = await event.get_reply_message()
            if reply_msg and reply_msg.sender_id:
                target = str(reply_msg.sender_id)

    if not target or not emoji:
        await event.edit("❌ فرمت اشتباه.")
        return

    if event.chat_id not in autoreact_rules:
        autoreact_rules[event.chat_id] = {}

    autoreact_rules[event.chat_id][target.casefold()] = emoji
    await event.edit(f"✅ ریکشن خودکار فعال شد.")

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.stopautoreact$"))
async def stop_autoreact(event):
    autoreact_rules.pop(event.chat_id, None)
    await event.edit("🛑 ریکشن خودکار در این چت متوقف شد.")

@client.on(events.NewMessage())
async def handle_autoreact(event):
    chat_id = event.chat_id
    if chat_id not in autoreact_rules:
        return
    
    rules = autoreact_rules[chat_id]
    sender = await event.get_sender()
    sender_id_str = str(sender.id) if sender else ""
    sender_username = f"@{sender.username}".casefold() if sender and getattr(sender, 'username', None) else ""
    msg_text = event.raw_text or ""

    for target, emoji in rules.items():
        t_clean = target.casefold()
        matched = False

        if t_clean.startswith("@") or t_clean.isdigit():
            if t_clean == sender_id_str or t_clean == sender_username:
                matched = True
        else:
            if t_clean in msg_text.casefold():
                matched = True

        if matched:
            try:
                from telethon.tl.functions.messages import SendReactionRequest
                from telethon.tl.types import ReactionEmoji
                await client(SendReactionRequest(
                    peer=event.chat_id,
                    msg_id=event.id,
                    reaction=[ReactionEmoji(emoticon=emoji)]
                ))
            except Exception as err:
                print("[AUTOREACT ERROR]", err)
            break

# ============================================================
# .READMENTIONS
# ============================================================

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.readmentions$"))
async def read_mentions(event):
    await event.edit("⏳ در حال سین کردن منشن‌های این چت...")
    try:
        await client(functions.messages.ReadMentionsRequest(peer=event.chat_id))
        await event.edit("✅ منشن‌های این چت با موفقیت سین شدند.")
    except Exception as error:
        print("[READMENTIONS ERROR]", error)
        await event.edit(f"❌ خطا:\n{error}")

# ============================================================
# .USERINFO
# ============================================================

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.userinfo(?:\s|$)?"))
async def user_info(event):
    target_user = None
    cmd_text = event.raw_text.strip()
    match = re.match(r"^\.userinfo\s+(.+)$", cmd_text)

    try:
        if match:
            query = match.group(1).strip()
            target_user = await client.get_entity(query)
        elif event.is_reply:
            reply_msg = await event.get_reply_message()
            if reply_msg:
                target_user = await client.get_entity(reply_msg.sender_id)
        else:
            target_user = await event.get_sender()

        if not target_user:
            await event.edit("❌ کاربر مورد نظر یافت نشد.")
            return

        name = f"{target_user.first_name or ''} {target_user.last_name or ''}".strip()
        username = f"@{target_user.username}" if getattr(target_user, 'username', None) else "ندارد"
        user_id = target_user.id
        is_bot = "بله" if getattr(target_user, 'bot', False) else "خیر"
        is_premium = "بله" if getattr(target_user, 'premium', False) else "خیر"

        info_text = (
            f"👤 **مشخصات حساب کاربری:**\n\n"
            f"• نام: `{name}`\n"
            f"• آیدی عددی: `{user_id}`\n"
            f"• یوزرنیم: {username}\n"
            f"• ربات است؟: {is_bot}\n"
            f"• پرمیوم است؟: {is_premium}"
        )
        await event.edit(info_text)

    except Exception as error:
        await event.edit(f"❌ خطا:\n{error}")

# ============================================================
# .TAG (SMART, NON-REPEATABLE & FULL COUNT WITH PRIORITY)
# ============================================================

recent_tagged = {}

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.tag(?:\s+(\d+))?$"))
async def tag_users(event):
    if not event.is_group and not event.is_channel:
        await event.edit("❌ این دستور فقط در گروه‌ها یا سوپرگروه‌ها قابل استفاده است.")
        return

    match = event.pattern_match
    requested_count = int(match.group(1)) if match.group(1) else 10
    if requested_count > 100:
        requested_count = 100

    await event.edit(f"⏳ در حال استخراج و مرتب‌سازی هوشمند کاربران...")

    chat_id = event.chat_id
    if chat_id not in recent_tagged:
        recent_tagged[chat_id] = []

    online_pool = []
    recent_pool = []
    other_pool = []
    
    seen_ids = set()
    me_id = (await client.get_me()).id

    try:
        async for msg in client.iter_messages(chat_id, limit=300):
            if not msg.sender_id or msg.sender_id in seen_ids or msg.sender_id == me_id:
                continue
            
            user = msg.sender
            if not user or user.bot or user.deleted:
                continue
                
            seen_ids.add(msg.sender_id)

            if msg.sender_id in recent_tagged[chat_id]:
                continue

            name = getattr(user, 'first_name', None) or "دوست"
            if getattr(user, 'username', None):
                mention = f"@{user.username}"
            else:
                mention = f"[{name}](tg://user?id={user.id})"

            status = getattr(user, 'status', None)
            from telethon.tl.types import UserStatusOnline, UserStatusRecently
            
            if isinstance(status, UserStatusOnline):
                online_pool.append((msg.sender_id, mention))
            elif isinstance(status, UserStatusRecently):
                recent_pool.append((msg.sender_id, mention))
            else:
                other_pool.append((msg.sender_id, mention))

        if len(online_pool) + len(recent_pool) + len(other_pool) < requested_count:
            async for user in client.iter_participants(chat_id):
                if not user or user.bot or user.deleted or user.id == me_id or user.id in seen_ids:
                    continue
                if user.id in recent_tagged[chat_id]:
                    continue
                
                seen_ids.add(user.id)
                name = getattr(user, 'first_name', None) or "دوست"
                if getattr(user, 'username', None):
                    mention = f"@{user.username}"
                else:
                    mention = f"[{name}](tg://user?id={user.id})"
                
                status = getattr(user, 'status', None)
                from telethon.tl.types import UserStatusOnline, UserStatusRecently
                if isinstance(status, UserStatusOnline):
                    online_pool.append((user.id, mention))
                elif isinstance(status, UserStatusRecently):
                    recent_pool.append((user.id, mention))
                else:
                    other_pool.append((user.id, mention))

        import random
        random.shuffle(online_pool)
        random.shuffle(recent_pool)
        random.shuffle(other_pool)

        full_pool = online_pool + recent_pool + other_pool
        selected_pairs = full_pool[:requested_count]
        users_to_tag = [item[1] for item in selected_pairs]

        if not users_to_tag:
            recent_tagged[chat_id].clear()
            await event.edit("🔄 لیست تگ‌های قبلی پاک شد، لطفاً مجدداً دستور `.tag` را ارسال کنید.")
            return

        for uid, _ in selected_pairs:
            recent_tagged[chat_id].append(uid)
        if len(recent_tagged[chat_id]) > 150:
            recent_tagged[chat_id] = recent_tagged[chat_id][-150:]

        chunk_size = 5
        for i in range(0, len(users_to_tag), chunk_size):
            chunk = users_to_tag[i:i + chunk_size]
            text = "👥 **دوستان عزیز:**\n" + " ".join(chunk)
            await client.send_message(chat_id, text)
            await asyncio.sleep(1.5)

        await event.delete()
    except Exception as error:
        await event.edit(f"❌ خطا:\n{error}")

# ============================================================
# .KAZINO
# ============================================================

kazino_active_chats = set()

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.kazino(?:\s+(.+))?$"))
async def start_kazino(event):
    match = event.pattern_match
    emoji = match.group(1).strip() if match.group(1) else "🎰"
    
    target_values = {
        "🎰": 64,
        "🎲": 6,
        "🎯": 6,
        "🎳": 6,
        "🏀": 5,
        "⚽": 5
    }
    
    winning_value = target_values.get(emoji, 6)

    if not event.is_reply:
        try:
            await event.delete()
        except Exception:
            pass
        return

    reply_msg = await event.get_reply_message()
    chat_id = event.chat_id
    kazino_active_chats.add(chat_id)
    
    try:
        await event.delete()
    except Exception:
        pass

    try:
        from telethon.tl.types import InputMediaDice
        
        while chat_id in kazino_active_chats:
            sent_msg = await client.send_message(
                chat_id, 
                file=InputMediaDice(emoticon=emoji), 
                reply_to=reply_msg.id
            )
            
            dice_value = None
            if sent_msg.media and hasattr(sent_msg.media, 'value'):
                dice_value = sent_msg.media.value
                
            if dice_value == winning_value:
                kazino_active_chats.discard(chat_id)
                break
            
            try:
                await sent_msg.delete()
            except Exception:
                pass
                
            await asyncio.sleep(0.02)
                
    except Exception as error:
        kazino_active_chats.discard(chat_id)
        print("[KAZINO ERROR]", error)

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.stopkazino$"))
async def stop_kazino(event):
    kazino_active_chats.discard(event.chat_id)
    try:
        await event.delete()
    except Exception:
        pass

# ============================================================
# .STOPALL
# ============================================================

@client.on(events.NewMessage(outgoing=True, pattern=r"^\\.stopall$"))
async def stop_all_features(event):
    global fish_task_running

    cancelled = []

    # تسک ماهی
    if fish_task_running and not fish_task_running.done():
        fish_task_running.cancel()
        cancelled.append(fish_task_running)
    fish_task_running = None

    # تسک‌های چیکو
    for tasks in list(chiko_tasks.values()):
        for task in tasks.values():
            if not task.done():
                task.cancel()
                cancelled.append(task)
    chiko_tasks.clear()

    # تسک‌های جق
    for task in list(jag_tasks.values()):
        if not task.done():
            task.cancel()
            cancelled.append(task)
    jag_tasks.clear()

    # تسک‌های meo
    for task in list(automeo_tasks.values()):
        if not task.done():
            task.cancel()
            cancelled.append(task)
    automeo_tasks.clear()

    # پاک‌سازی قابلیت‌های مبتنی بر قانون یا مجموعه چت
    reply_rules.clear()
    cat_chats.clear()
    autoreact_rules.clear()
    kazino_active_chats.clear()

    if cancelled:
        await asyncio.gather(*cancelled, return_exceptions=True)

    await event.edit(
        "🛑 **تمام قابلیت‌های قابل‌کنترل متوقف شدند.**\\n\\n"
        "• اتوماسیون ماهی متوقف شد.\\n"
        "• تمام بخش‌های چیکو متوقف شدند.\\n"
        "• اتوماسیون جق متوقف شد.\\n"
        "• ارسال خودکار meo متوقف شد.\\n"
        "• پاسخ‌های خودکار پاک شدند.\\n"
        "• حالت نجات پیشی غیرفعال شد.\\n"
        "• ریکشن‌های خودکار پاک شدند.\\n"
        "• اتوماسیون کازینو متوقف شد.\\n\\n"
        "نکته: پیام‌های زمان‌بندی‌شده‌ای که قبلاً با دستور `.set` به سرور تلگرام سپرده شده‌اند، از این دستور لغو نمی‌شوند."
    )


# ============================================================
# .STATUS
# ============================================================

async def format_active_chats(chat_ids):
    if not chat_ids:
        return "غیرفعال"
    lines = []
    for chat_id in sorted(chat_ids, key=str):
        lines.append(f"  • {await get_chat_display_info(chat_id)}")
    return "\\n".join(lines)


@client.on(events.NewMessage(outgoing=True, pattern=r"^\\.status$"))
async def bot_status_report(event):
    global fish_task_running

    report = ["📊 **گزارش وضعیت سلف‌بات**"]

    # چیکو
    if chiko_tasks:
        entries = []
        for chat_id, tasks in chiko_tasks.items():
            active = [name for name, task in tasks.items() if not task.done()]
            if active:
                info = await get_chat_display_info(chat_id)
                labels = {"kar": "کار", "profit": "چیکو پروفیت"}
                entries.append(f"  • {info} — {', '.join(labels.get(x, x) for x in active)}")
        report.append("🟢 **چیکو:**\\n" + ("\\n".join(entries) if entries else "غیرفعال"))
    else:
        report.append("⚪ **چیکو:** غیرفعال")

    report.append("🟢 **ماهی (.fish):** فعال" if fish_task_running and not fish_task_running.done()
                  else "⚪ **ماهی (.fish):** غیرفعال")

    report.append("🟢 **جق (.jag):**\\n" + await format_active_chats(
        [cid for cid, task in jag_tasks.items() if not task.done()]
    ))

    report.append("🟢 **meo خودکار:**\\n" + await format_active_chats(
        [cid for cid, task in automeo_tasks.items() if not task.done()]
    ))

    report.append("🟢 **نجات پیشی (.cat):**\\n" + await format_active_chats(cat_chats))

    if reply_rules:
        entries = []
        for cid, rules in reply_rules.items():
            entries.append(f"  • {await get_chat_display_info(cid)} — {len(rules)} قانون")
        report.append("🟢 **پاسخ خودکار (.reply):**\\n" + "\\n".join(entries))
    else:
        report.append("⚪ **پاسخ خودکار (.reply):** غیرفعال")

    if autoreact_rules:
        entries = []
        for cid, rules in autoreact_rules.items():
            entries.append(f"  • {await get_chat_display_info(cid)} — {len(rules)} قانون")
        report.append("🟢 **ری‌اکشن خودکار:**\\n" + "\\n".join(entries))
    else:
        report.append("⚪ **ری‌اکشن خودکار:** غیرفعال")

    report.append("🟢 **کازینو (.kazino):**\\n" + await format_active_chats(kazino_active_chats))

    # ارسال در چند بخش، تا محدودیت طول پیام تلگرام رعایت شود
    full_report = "\\n\\n".join(report)
    chunks = [full_report[i:i + 3800] for i in range(0, len(full_report), 3800)]
    await event.edit(chunks[0], link_preview=False)
    for chunk in chunks[1:]:
        await client.send_message(event.chat_id, chunk, link_preview=False)


# ============================================================
# .PING & .WHOAMI
# ============================================================

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.ping$"))
async def ping(event):
    await event.edit("✅ Userbot is online.")

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.whoami$"))
async def whoami(event):
    me = await client.get_me()
    username = f"@{me.username}" if me.username else "No username"
    await event.edit(f"Name: {me.first_name or ''}\nUsername: {username}\nID: {me.id}")

# ============================================================
# MAIN
# ============================================================

async def main():
    global MAIN_LOOP
    MAIN_LOOP = asyncio.get_running_loop()
    start_web_server()

    print("======================================")
    print("Telegram Userbot starting...")
    print("======================================")

    await authenticate()

    me = await client.get_me()
    print("======================================")
    print("✅ USERBOT CONNECTED")
    print(f"Name: {me.first_name or ''}")
    print(f"Username: @{me.username or 'none'}")
    print("======================================")

    await client.run_until_disconnected()

# ============================================================
# START
# ============================================================

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Userbot stopped.")
    except Exception as error:
        print("USERBOT ERROR:", error)
        raise
