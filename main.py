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
    ".delete": "پاکسازی پیام‌ها",
    ".save": "ذخیره پیام در سیو مسیج",
    ".uptime": "آب‌تایم بات",
    ".meo": "اتوماسیون یکپارچه پیشی، ماهی و meo",
    ".stopmeo": "توقف اتوماسیون پیشی و ماهی",
    ".autoreact": "تنظیم ریکشن خودکار",
    ".stopautoreact": "توقف ریکشن خودکار",
    ".readmentions": "سین کردن منشن‌های این چت",
    ".userinfo": "اطلاعات حساب کاربر با ریپلای",
    ".tag": "تگ کردن هوشمند کاربران",
    ".kazino": "اتوماسیون کازینو (مخفی)",
    ".stopkazino": "توقف اتوماسیون کازینو",
    ".stopall": "توقف تمام قابلیت‌های فعال",
    ".status": "گزارش کامل وضعیت بات",
    ".i": "فهرست خلاصه دستورات",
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
# .chiko / .stopchiko
# ============================================================

import random

chiko_tasks = {}
jag_tasks = {}


async def wait_for_new_panel(chat_id, sent_message_id, timeout=25):
    """منتظر پنل دکمه‌دارِ ربات بعد از پیام ارسالی می‌ماند."""
    for _ in range(timeout):
        try:
            async for message in client.iter_messages(chat_id, limit=20):
                if message.id > sent_message_id and message.buttons:
                    return message
        except Exception as error:
            print("[PANEL SEARCH ERROR]", error)
        await asyncio.sleep(1)
    print("[PANEL] پنل جدید پیدا نشد.")
    return None


async def click_random_button(message):
    buttons = []
    for row_index, row in enumerate(message.buttons or []):
        for col_index, button in enumerate(row):
            if getattr(button, "text", None):
                buttons.append((row_index, col_index))
    if not buttons:
        return False
    row_index, col_index = random.choice(buttons)
    try:
        await message.click(row_index, col_index)
        print("[CHIKO] دکمه تصادفی انتخاب شد.")
        return True
    except Exception as error:
        print("[CHIKO BUTTON ERROR]", error)
        return False


async def click_button_by_text(message, candidates):
    """اولین دکمه‌ای را که متنش با یکی از عبارت‌ها تطبیق دارد کلیک می‌کند."""
    if isinstance(candidates, str):
        candidates = [candidates]
    def normalize(value):
        return re.sub(r"[\s\u200c\u200f]+", "", str(value)).replace("ي", "ی").replace("ك", "ک").casefold()
    normalized = [normalize(item) for item in candidates]
    for row_index, row in enumerate(message.buttons or []):
        for col_index, button in enumerate(row):
            button_text = (getattr(button, "text", "") or "").strip()
            if not button_text:
                continue
            if any(candidate in normalize(button_text) for candidate in normalized):
                try:
                    await message.click(row_index, col_index)
                    print(f"[BUTTON] کلیک شد: {button_text}")
                    return True
                except Exception as error:
                    print("[BUTTON CLICK ERROR]", error)
                    return False
    return False


async def run_chiko_kar(chat_id):
    try:
        sent = await client.send_message(chat_id, "چیکو کار")
        panel = await wait_for_new_panel(chat_id, sent.id)
        if panel:
            await click_random_button(panel)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        print("[CHIKO KAR ERROR]", error)


async def run_chiko_sleep(chat_id):
    try:
        await client.send_message(chat_id, "چیکو خواب")
    except asyncio.CancelledError:
        raise
    except Exception as error:
        print("[CHIKO SLEEP ERROR]", error)


async def run_chiko_smuggle(chat_id):
    try:
        await client.send_message(chat_id, "چیکو قاچاق")
    except asyncio.CancelledError:
        raise
    except Exception as error:
        print("[CHIKO SMUGGLE ERROR]", error)


async def run_chiko_machine(chat_id):
    try:
        sent = await client.send_message(chat_id, "چیکو ماشین")
        panel = await wait_for_new_panel(chat_id, sent.id)
        if panel:
            if not await click_button_by_text(panel, "جمع کن"):
                print("[CHIKO MACHINE] دکمه «جمع کن» پیدا نشد.")
    except asyncio.CancelledError:
        raise
    except Exception as error:
        print("[CHIKO MACHINE ERROR]", error)


async def chiko_loop(chat_id, key, interval, action, initial_delay=0):
    try:
        if initial_delay:
            await asyncio.sleep(initial_delay)
        while True:
            await action(chat_id)
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        pass
    except Exception as error:
        print(f"[CHIKO {key.upper()} LOOP ERROR]", error)


@client.on(events.NewMessage(outgoing=True, pattern=r"^\.chiko$"))
async def start_chiko(event):
    chat_id = event.chat_id
    existing = chiko_tasks.get(chat_id, {})
    if existing and any(not task.done() for task in existing.values()):
        await event.edit("⚠️ اتوماسیون چیکو از قبل در این چت فعال است.")
        return

    chiko_tasks[chat_id] = {
        "kar": asyncio.create_task(chiko_loop(chat_id, "kar", 11 * 60, run_chiko_kar)),
        "sleep": asyncio.create_task(chiko_loop(chat_id, "sleep", 24 * 60 * 60, run_chiko_sleep, 5)),
        "smuggle": asyncio.create_task(chiko_loop(chat_id, "smuggle", 4 * 60 * 60 + 2 * 60, run_chiko_smuggle, 10)),
        "machine": asyncio.create_task(chiko_loop(chat_id, "machine", 3 * 60 * 60 + 59 * 60, run_chiko_machine, 15)),
    }
    await event.edit(
        "✅ اتوماسیون چیکو فعال شد:\n"
        "• چیکو کار: هر ۱۱ دقیقه (با انتخاب تصادفی یک دکمه)\n"
        "• چیکو خواب: هر ۲۴ ساعت\n"
        "• چیکو قاچاق: هر ۴ ساعت و ۲ دقیقه\n"
        "• چیکو ماشین: هر ۳ ساعت و ۵۹ دقیقه (کلیک روی جمع کن)\n"
        "پیام‌ها حذف نمی‌شوند."
    )


@client.on(events.NewMessage(outgoing=True, pattern=r"^\.stopchiko$"))
async def stop_chiko(event):
    tasks = chiko_tasks.pop(event.chat_id, {})
    if not tasks:
        await event.edit("❌ اتوماسیون چیکو در این چت فعال نیست.")
        return
    for task in tasks.values():
        task.cancel()
    await event.edit("🛑 تمام بخش‌های اتوماسیون چیکو متوقف شدند.")


# ------------------------------------------------------------
# JAG - رفتار قبلی حفظ شده است
# ------------------------------------------------------------

async def send_and_delete(chat_id, text):
    message = await client.send_message(chat_id, text)
    await asyncio.sleep(1)
    try:
        await message.delete()
    except Exception as error:
        print("[AUTO DELETE ERROR]", error)
    return message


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
# .UPTIME
# ============================================================

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.uptime$"))
async def uptime_bot(event):
    uptime_seconds = int(time.time() - START_TIME)
    hours, remainder = divmod(uptime_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    await event.edit(f"⏱ **آب‌تایم بات:** {hours} ساعت و {minutes} دقیقه و {seconds} ثانیه")

# ============================================================
# .MEO - INTEGRATED CAT / FISH / MEO AUTOMATION
# ============================================================

meo_tasks = {}


async def run_meo_fish(chat_id):
    """ماهی می‌فرستد و بر اساس افسانه‌ای بودن، دکمه مناسب را می‌زند."""
    try:
        sent = await client.send_message(chat_id, "ماهی")
        panel = await wait_for_new_panel(chat_id, sent.id, timeout=30)
        if not panel:
            print("[MEO FISH] پنل پاسخ ماهی پیدا نشد.")
            return

        content = re.sub(r"[\s\u200c\u200f]+", "", (panel.raw_text or "")).replace("ي", "ی").replace("ك", "ک")
        if "افسانه‌ای".replace(" ", "") in content or "افسانه ای".replace(" ", "") in content:
            clicked = await click_button_by_text(panel, ["بندازش تو یخچال", "یخچال"])
            if not clicked:
                print("[MEO FISH] دکمه یخچال پیدا نشد.")
        else:
            clicked = await click_button_by_text(
                panel,
                ["بده پیشی بخوره", "پیشی بخوره", "بده به پیشی", "فروش ماهی"],
            )
            if not clicked:
                print("[MEO FISH] دکمه خوراندن ماهی به پیشی پیدا نشد.")
    except asyncio.CancelledError:
        raise
    except Exception as error:
        print("[MEO FISH ERROR]", error)


async def run_meo_harvest(chat_id):
    try:
        sent = await client.send_message(chat_id, "پیشی")
        panel = await wait_for_new_panel(chat_id, sent.id, timeout=30)
        if panel:
            if not await click_button_by_text(panel, "برداشت میو پوینت ها"):
                print("[MEO HARVEST] دکمه برداشت میو پوینت ها پیدا نشد.")
        else:
            print("[MEO HARVEST] پنل پیشی پیدا نشد.")
    except asyncio.CancelledError:
        raise
    except Exception as error:
        print("[MEO HARVEST ERROR]", error)


async def meo_loop(chat_id, key, interval, action, initial_delay=0):
    try:
        if initial_delay:
            await asyncio.sleep(initial_delay)
        while True:
            await action(chat_id)
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        pass
    except Exception as error:
        print(f"[MEO {key.upper()} LOOP ERROR]", error)


@client.on(events.NewMessage(outgoing=True, pattern=r"^\.meo$"))
async def start_meo(event):
    chat_id = event.chat_id
    existing = meo_tasks.get(chat_id, {})
    if existing and any(not task.done() for task in existing.values()):
        await event.edit("⚠️ اتوماسیون meo از قبل در این چت فعال است.")
        return

    meo_tasks[chat_id] = {
        "meo": asyncio.create_task(meo_loop(
            chat_id, "meo", 4 * 60,
            lambda cid: client.send_message(cid, "meo")
        )),
        "fish": asyncio.create_task(meo_loop(
            chat_id, "fish", 12 * 60, run_meo_fish, 5
        )),
        "harvest": asyncio.create_task(meo_loop(
            chat_id, "harvest", 5 * 60 * 60, run_meo_harvest, 10
        )),
    }
    await event.edit(
        "✅ اتوماسیون یکپارچه meo فعال شد:\n"
        "• ارسال meo: هر ۴ دقیقه\n"
        "• ماهی و انتخاب یخچال/خوراک پیشی: هر ۱۲ دقیقه\n"
        "• پیشی و برداشت میو پوینت‌ها: هر ۵ ساعت\n"
        "پیام‌های این اتوماسیون حذف نمی‌شوند."
    )


@client.on(events.NewMessage(outgoing=True, pattern=r"^\.stopmeo$"))
async def stop_meo(event):
    tasks = meo_tasks.pop(event.chat_id, {})
    if not tasks:
        await event.edit("❌ اتوماسیون meo در این چت فعال نیست.")
        return
    for task in tasks.values():
        task.cancel()
    await event.edit("🛑 تمام بخش‌های اتوماسیون meo متوقف شدند.")

# ============================================================
# .D - AUTO STEAL
# ============================================================

steal_chats = set()

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.d$"))
async def start_d(event):
    steal_chats.add(event.chat_id)
    try:
        await event.delete()
    except Exception:
        pass


@client.on(events.NewMessage(outgoing=True, pattern=r"^\.stopd$"))
async def stop_d(event):
    steal_chats.discard(event.chat_id)
    try:
        await event.delete()
    except Exception:
        pass


async def check_d_message(message):
    if message.chat_id not in steal_chats or not message.buttons:
        return

    # فقط پیام‌هایی که «فرصت برداشت» داخل متنشان دارند
    if "فرصت برداشت" not in (message.raw_text or ""):
        return

    # پیدا کردن دکمه
    for row in message.buttons:
        for button in row:
            text = getattr(button, "text", "") or ""

            if "بدزد" in text:
                try:
                    await message.click(text=text)
                except Exception as e:
                    print(f"[D] Click error: {e}", flush=True)
                return


@client.on(events.NewMessage())
async def d_new_message(event):
    await check_d_message(event.message)


@client.on(events.MessageEdited())
async def d_edited_message(event):
    await check_d_message(event.message)
    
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

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.stopall$"))
async def stop_all_features(event):
    for task_map in (chiko_tasks, jag_tasks, meo_tasks):
        for tasks in list(task_map.values()):
            if isinstance(tasks, dict):
                for task in tasks.values():
                    task.cancel()
            elif tasks:
                tasks.cancel()
        task_map.clear()

    reply_rules.clear()
    autoreact_rules.clear()
    kazino_active_chats.clear()
    steal_chats.clear()

    await event.edit(
        "🛑 تمام اتوماسیون‌ها و قابلیت‌های فعال متوقف شدند.\n\n"
        "• چیکو متوقف شد.\n"
        "• meo، ماهی و پیشی متوقف شدند.\n"
        "• جق متوقف شد.\n"
        "• پاسخ‌های خودکار و ریکشن‌ها پاک شدند.\n"
        "• کازینو و برداشت خودکار متوقف شدند."
    )


# ============================================================
# .STATUS
# ============================================================

@client.on(events.NewMessage(outgoing=True, pattern=r"^\.status$"))
async def bot_status_report(event):
    report = ["📊 **گزارش وضعیت سلف‌بات:**\n"]

    if meo_tasks:
        active = []
        for chat_id, tasks in meo_tasks.items():
            running = [name for name, task in tasks.items() if not task.done()]
            if running:
                active.append(f"• {await get_chat_display_info(chat_id)}: {', '.join(running)}")
        report.append("🐱 **اتوماسیون meo:**\n" + ("\n".join(active) if active else "غیرفعال"))
    else:
        report.append("🐱 **اتوماسیون meo:** غیرفعال")

    if chiko_tasks:
        active = []
        for chat_id, tasks in chiko_tasks.items():
            running = [name for name, task in tasks.items() if not task.done()]
            if running:
                active.append(f"• {await get_chat_display_info(chat_id)}: {', '.join(running)}")
        report.append("🐤 **اتوماسیون چیکو:**\n" + ("\n".join(active) if active else "غیرفعال"))
    else:
        report.append("🐤 **اتوماسیون چیکو:** غیرفعال")

    active_jag = [cid for cid, task in jag_tasks.items() if not task.done()]
    report.append("🔁 **اتوماسیون جق:** " + ("فعال" if active_jag else "غیرفعال"))
    report.append("🤖 **پاسخ خودکار:** " + (f"فعال ({len(reply_rules)} چت)" if reply_rules else "غیرفعال"))
    report.append("❤️ **ری‌اکشن خودکار:** " + (f"فعال ({len(autoreact_rules)} چت)" if autoreact_rules else "غیرفعال"))
    report.append("🎰 **اتوماسیون کازینو:** " + ("فعال" if kazino_active_chats else "غیرفعال"))
    report.append("🕵️ **برداشت خودکار:** " + ("فعال" if steal_chats else "غیرفعال"))

    await event.edit("\n".join(report), link_preview=False)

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
