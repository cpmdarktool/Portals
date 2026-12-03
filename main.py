import re
import asyncio
import logging
import os
import csv
import io
import aiohttp
import sqlite3
from datetime import datetime
from threading import Thread
from flask import Flask
from aiogram import Bot, Dispatcher, types, F, BaseMiddleware
from aiogram.types import (
    InlineKeyboardMarkup, InlineKeyboardButton, FSInputFile, CopyTextButton,
    BufferedInputFile
)
from aiogram.types import TelegramObject
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

BOT_TOKEN = os.environ["BOT_TOKEN"]
RENDER_URL = "https://portals-1.onrender.com"
MAIN_ADMIN_ID = 8438026734

# ===== ДВЕ НЕЗАВИСИМЫЕ БАЗЫ =====
DB_PATH = "users.db"          # ТОЛЬКО пользователи бота
GIFTS_DB_PATH = "gifts.db"    # ТОЛЬКО парсер NFT

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()


# ================= БАЗА ЮЗЕРОВ =================
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db()
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY,
        role TEXT DEFAULT 'user',
        status TEXT DEFAULT 'pending',
        username TEXT,
        first_name TEXT,
        approved_at TEXT,
        created_at TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS usernames (
        username TEXT PRIMARY KEY, id INTEGER
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS applications (
        user_id INTEGER PRIMARY KEY,
        status TEXT DEFAULT 'pending',
        created_at TEXT,
        decided_at TEXT,
        decided_by INTEGER
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY, value TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS source_channels (
        chat_id TEXT PRIMARY KEY,
        title TEXT,
        added_by INTEGER
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS known_channels (
        chat_id TEXT PRIMARY KEY,
        title TEXT,
        username TEXT,
        added_at TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS user_notes (
        user_id INTEGER PRIMARY KEY,
        note TEXT
    )""")
    c.execute("""INSERT OR IGNORE INTO users (id, role, status, created_at)
                 VALUES (?, 'admin', 'approved', ?)""",
              (MAIN_ADMIN_ID, datetime.utcnow().isoformat()))
    c.execute("UPDATE users SET role='admin', status='approved' WHERE id=?", (MAIN_ADMIN_ID,))
    conn.commit()
    conn.close()


# ================= БАЗА ПОДАРКОВ =================
def gdb():
    conn = sqlite3.connect(GIFTS_DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_gifts_db():
    conn = gdb()
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS gifts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL,
        gift_name TEXT,
        gift_number TEXT,
        gift_url TEXT NOT NULL,
        source TEXT,
        created_at TEXT,
        UNIQUE(username, gift_url)
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_gifts_username ON gifts(username)")
    conn.commit()
    conn.close()


# --- settings ---
def set_setting(key, value):
    conn = db(); c = conn.cursor()
    c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
    conn.commit(); conn.close()


def get_setting(key, default=None):
    conn = db(); c = conn.cursor()
    c.execute("SELECT value FROM settings WHERE key=?", (key,))
    r = c.fetchone(); conn.close()
    return r["value"] if r else default


# --- users ---
def get_user(user_id):
    conn = db(); c = conn.cursor()
    c.execute("SELECT * FROM users WHERE id=?", (user_id,))
    r = c.fetchone(); conn.close()
    return dict(r) if r else None


def get_user_role(user_id):
    u = get_user(user_id)
    return u["role"] if u else None


def get_user_status(user_id):
    u = get_user(user_id)
    return u["status"] if u else None


def upsert_user(user_id, role=None, status=None, username=None, first_name=None):
    conn = db(); c = conn.cursor()
    u = get_user(user_id)
    if not u:
        c.execute("""INSERT INTO users (id, role, status, username, first_name, created_at)
                     VALUES (?, ?, ?, ?, ?, ?)""",
                  (user_id, role or "user", status or "pending",
                   username, first_name, datetime.utcnow().isoformat()))
    else:
        if role is not None: c.execute("UPDATE users SET role=? WHERE id=?", (role, user_id))
        if status is not None: c.execute("UPDATE users SET status=? WHERE id=?", (status, user_id))
        if username is not None: c.execute("UPDATE users SET username=? WHERE id=?", (username, user_id))
        if first_name is not None: c.execute("UPDATE users SET first_name=? WHERE id=?", (first_name, user_id))
    conn.commit(); conn.close()


def approve_user_db(user_id, by):
    conn = db(); c = conn.cursor()
    now = datetime.utcnow().isoformat()
    c.execute("UPDATE users SET status='approved', approved_at=? WHERE id=?", (now, user_id))
    c.execute("UPDATE applications SET status='approved', decided_at=?, decided_by=? WHERE user_id=?",
              (now, by, user_id))
    conn.commit(); conn.close()


def reject_user_db(user_id, by):
    conn = db(); c = conn.cursor()
    now = datetime.utcnow().isoformat()
    c.execute("UPDATE users SET status='rejected' WHERE id=?", (user_id,))
    c.execute("UPDATE applications SET status='rejected', decided_at=?, decided_by=? WHERE user_id=?",
              (now, by, user_id))
    conn.commit(); conn.close()


def ban_user_db(user_id):
    conn = db(); c = conn.cursor()
    c.execute("UPDATE users SET status='banned' WHERE id=?", (user_id,))
    conn.commit(); conn.close()


def unban_user_db(user_id):
    conn = db(); c = conn.cursor()
    c.execute("UPDATE users SET status='approved' WHERE id=?", (user_id,))
    conn.commit(); conn.close()


def del_user_db(user_id):
    conn = db(); c = conn.cursor()
    c.execute("DELETE FROM users WHERE id=? AND id!=?", (user_id, MAIN_ADMIN_ID))
    c.execute("DELETE FROM applications WHERE user_id=?", (user_id,))
    c.execute("DELETE FROM user_notes WHERE user_id=?", (user_id,))
    conn.commit(); conn.close()


def get_all_admins():
    conn = db(); c = conn.cursor()
    c.execute("SELECT id FROM users WHERE role='admin'")
    rows = [r["id"] for r in c.fetchall()]
    conn.close()
    return rows


def get_all_approved_users():
    conn = db(); c = conn.cursor()
    c.execute("SELECT id FROM users WHERE status='approved'")
    rows = [r["id"] for r in c.fetchall()]
    conn.close()
    return rows


def get_users_page(offset, limit=10):
    conn = db(); c = conn.cursor()
    c.execute("SELECT * FROM users ORDER BY (id=?) DESC, id LIMIT ? OFFSET ?",
              (MAIN_ADMIN_ID, limit, offset))
    rows = [dict(r) for r in c.fetchall()]
    c.execute("SELECT COUNT(*) as n FROM users")
    total = c.fetchone()["n"]
    conn.close()
    return rows, total


# --- applications ---
def get_application(user_id):
    conn = db(); c = conn.cursor()
    c.execute("SELECT * FROM applications WHERE user_id=?", (user_id,))
    r = c.fetchone(); conn.close()
    return dict(r) if r else None


def create_application(user_id):
    conn = db(); c = conn.cursor()
    c.execute("""INSERT OR REPLACE INTO applications (user_id, status, created_at)
                 VALUES (?, 'pending', ?)""",
              (user_id, datetime.utcnow().isoformat()))
    conn.commit(); conn.close()


# --- usernames ---
def save_username(username: str, user_id: int):
    if not username: return
    conn = db(); c = conn.cursor()
    c.execute("INSERT OR REPLACE INTO usernames (username, id) VALUES (?, ?)",
              (username.lower(), user_id))
    c.execute("UPDATE users SET username=? WHERE id=?", (username, user_id))
    conn.commit(); conn.close()


def resolve_target(raw: str):
    raw = raw.strip()
    if raw.isdigit(): return int(raw)
    if raw.startswith("@"):
        conn = db(); c = conn.cursor()
        c.execute("SELECT id FROM usernames WHERE username=?", (raw[1:].lower(),))
        r = c.fetchone(); conn.close()
        return r["id"] if r else None
    return None


# --- source channels ---
def add_source_channel(chat_id, title, by):
    conn = db(); c = conn.cursor()
    c.execute("INSERT OR REPLACE INTO source_channels (chat_id, title, added_by) VALUES (?, ?, ?)",
              (str(chat_id), title, by))
    conn.commit(); conn.close()


def del_source_channel(chat_id):
    conn = db(); c = conn.cursor()
    c.execute("DELETE FROM source_channels WHERE chat_id=?", (str(chat_id),))
    conn.commit(); conn.close()


def get_source_channels():
    conn = db(); c = conn.cursor()
    c.execute("SELECT * FROM source_channels")
    rows = [dict(r) for r in c.fetchall()]
    conn.close()
    return rows


def save_known_channel(chat_id, title, username=None):
    conn = db(); c = conn.cursor()
    c.execute("""INSERT OR REPLACE INTO known_channels (chat_id, title, username, added_at)
                 VALUES (?, ?, ?, ?)""",
              (str(chat_id), title, username, datetime.utcnow().isoformat()))
    conn.commit(); conn.close()


def get_known_channels():
    conn = db(); c = conn.cursor()
    c.execute("SELECT * FROM known_channels ORDER BY added_at DESC")
    rows = [dict(r) for r in c.fetchall()]
    conn.close()
    return rows


# --- notes ---
def set_user_note(user_id, note):
    conn = db(); c = conn.cursor()
    if note:
        c.execute("INSERT OR REPLACE INTO user_notes (user_id, note) VALUES (?, ?)", (user_id, note))
    else:
        c.execute("DELETE FROM user_notes WHERE user_id=?", (user_id,))
    conn.commit(); conn.close()


def get_user_note(user_id):
    conn = db(); c = conn.cursor()
    c.execute("SELECT note FROM user_notes WHERE user_id=?", (user_id,))
    r = c.fetchone(); conn.close()
    return r["note"] if r else None


# --- display name ---
def display_name(user_id: int) -> str:
    u = get_user(user_id)
    note = get_user_note(user_id)
    if not u:
        base = f"<code>{user_id}</code>"
    else:
        name = u.get("first_name") or "Без имени"
        username = u.get("username")
        base = f"{name} (@{username})" if username else name
    if note:
        return f"{base} [{note}]"
    return base


init_db()
init_gifts_db()


# ================= GIFTS / ПАРСЕР =================
LINE_RE = re.compile(r"^\s*\d+\.\s*\[.*?\]\s*@(\w+)\s*-\s*(.+?)\s*#(\d+)\s*$")


def make_gift_url(name: str, number: str) -> str:
    slug = name.strip().replace(" ", "")
    return f"https://t.me/nft/{slug}-{number}"


def parse_gifts_text(text: str):
    results = []
    for line in text.splitlines():
        line = line.strip()
        if not line or not line[0].isdigit():
            continue
        m = LINE_RE.match(line)
        if not m:
            continue
        username, name, number = m.groups()
        results.append((username, name, number, make_gift_url(name, number)))
    return results


def save_gift_rows(rows, source="message"):
    conn = gdb(); c = conn.cursor()
    added = 0
    now = datetime.utcnow().isoformat()
    for username, name, number, url in rows:
        c.execute(
            "INSERT OR IGNORE INTO gifts "
            "(username, gift_name, gift_number, gift_url, source, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (username, name, number, url, source, now),
        )
        if c.rowcount:
            added += 1
    conn.commit(); conn.close()
    return added


def import_gifts_from_csv(path):
    total = 0; added = 0
    now = datetime.utcnow().isoformat()
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields = {(x or "").strip() for x in (reader.fieldnames or [])}
        if not {"username", "gift_url"}.issubset(fields):
            raise ValueError("CSV должен содержать колонки username и gift_url")
        rows = list(reader)
    conn = gdb(); c = conn.cursor()
    for r in rows:
        total += 1
        username = (r.get("username") or "").strip()
        url = (r.get("gift_url") or "").strip()
        if not username or not url:
            continue
        c.execute(
            "INSERT OR IGNORE INTO gifts "
            "(username, gift_name, gift_number, gift_url, source, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (username, (r.get("gift_name") or "").strip(),
             (r.get("gift_number") or "").strip(), url, "import_csv", now),
        )
        if c.rowcount:
            added += 1
    conn.commit(); conn.close()
    return total, added


def import_gifts_from_db(path):
    total = 0; added = 0
    now = datetime.utcnow().isoformat()
    src = sqlite3.connect(path)
    try:
        sc = src.cursor()
        sc.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='gifts'")
        if not sc.fetchone():
            raise ValueError("В файле нет таблицы 'gifts'")
        sc.execute("SELECT username, gift_name, gift_number, gift_url FROM gifts")
        rows = sc.fetchall()
    finally:
        src.close()
    conn = gdb(); c = conn.cursor()
    for username, name, number, url in rows:
        total += 1
        if not username or not url:
            continue
        c.execute(
            "INSERT OR IGNORE INTO gifts "
            "(username, gift_name, gift_number, gift_url, source, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (username, name, number, url, "import_db", now),
        )
        if c.rowcount:
            added += 1
    conn.commit(); conn.close()
    return total, added


def get_random_gift(exclude_id=None):
    conn = gdb(); c = conn.cursor()
    if exclude_id:
        c.execute(
            "SELECT id, username, gift_name, gift_number, gift_url FROM gifts "
            "WHERE id != ? ORDER BY RANDOM() LIMIT 1", (exclude_id,))
    else:
        c.execute(
            "SELECT id, username, gift_name, gift_number, gift_url FROM gifts "
            "ORDER BY RANDOM() LIMIT 1")
    r = c.fetchone(); conn.close()
    return dict(r) if r else None


def gifts_count():
    conn = gdb(); c = conn.cursor()
    c.execute("SELECT COUNT(*) AS n FROM gifts")
    n = c.fetchone()["n"]; conn.close()
    return n


def gift_card_text(g):
    return (
        f"🎁 <b>{g['gift_name']}</b> #{g['gift_number']}\n"
        f"Владелец: @{g['username']}\n\n"
        f"🔗 <a href=\"{g['gift_url']}\">{g['gift_url']}</a>"
    )


def gift_card_kb(g):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⬅️ Назад", callback_data=f"feed:prev:{g['id']}"),
        InlineKeyboardButton(text="✍️ Написать",
                             url=f"https://t.me/{g['username']}" if g['username'] else "https://t.me/telegram"),
        InlineKeyboardButton(text="Вперёд ➡️", callback_data=f"feed:next:{g['id']}"),
    ]])


# ================= MIDDLEWARE =================
class UsernameSaver(BaseMiddleware):
    async def __call__(self, handler, event: TelegramObject, data):
        user = None
        if hasattr(event, "from_user") and event.from_user:
            user = event.from_user
        elif hasattr(event, "message") and event.message and event.message.from_user:
            user = event.message.from_user
        if user:
            if user.username:
                save_username(user.username, user.id)
            if not get_user(user.id):
                upsert_user(user.id, role="user", status="none",
                            username=user.username, first_name=user.full_name)
            else:
                upsert_user(user.id, username=user.username, first_name=user.full_name)
        return await handler(event, data)


dp.message.middleware(UsernameSaver())
dp.business_message.middleware(UsernameSaver())
dp.callback_query.middleware(UsernameSaver())


# ================= ПОДПИСКА =================
async def check_subscription(user_id: int) -> bool:
    enabled = get_setting("sub_enabled", "0") == "1"
    if not enabled:
        return True
    chat_id = get_setting("sub_chat_id")
    if not chat_id:
        return True
    try:
        m = await bot.get_chat_member(chat_id, user_id)
        return m.status in ("member", "administrator", "creator")
    except TelegramBadRequest:
        return False
    except Exception:
        return False


async def check_source_channels(user_id: int) -> bool:
    chans = get_source_channels()
    if not chans:
        return False
    for ch in chans:
        try:
            m = await bot.get_chat_member(ch["chat_id"], user_id)
            if m.status in ("member", "administrator", "creator"):
                return True
        except Exception:
            continue
    return False


def subscription_keyboard():
    url = get_setting("sub_url", "")
    kb = []
    if url:
        kb.append([InlineKeyboardButton(text="📢 Подписаться", url=url)])
    kb.append([InlineKeyboardButton(text="✅ Проверить", callback_data="check_sub")])
    return InlineKeyboardMarkup(inline_keyboard=kb)


async def require_access(event, user_id: int) -> bool:
    u = get_user(user_id)
    if not u: return False
    if u["status"] == "banned": return False
    if u["role"] == "admin": return True
    if u["status"] != "approved":
        if await check_source_channels(user_id):
            upsert_user(user_id, status="approved")
        else:
            return False
    if not await check_subscription(user_id):
        text = get_setting("sub_text", "Для доступа подпишитесь на канал.")
        msg = f"🔒 <b>Требуется подписка</b>\n\n{text}"
        try:
            if isinstance(event, types.CallbackQuery):
                await event.message.answer(msg, reply_markup=subscription_keyboard())
                await event.answer()
            else:
                await event.answer(msg, reply_markup=subscription_keyboard())
        except Exception as e:
            logging.error(f"require_access: {e}")
        return False
    return True


# ================= УВЕДОМЛЕНИЯ АДМИНАМ =================
async def notify_admins_channel_access(user, chat_title: str, source: str = "channel_member"):
    uid = user.id
    text = (
        f"📡 <b>Авто-доступ по каналу-источнику</b>\n\n"
        f"📢 Канал: <b>{chat_title}</b>\n"
        f"👤 Пользователь: {display_name(uid)}\n"
        f"🆔 ID: <code>{uid}</code>\n"
        f"🔗 Юзернейм: @{getattr(user, 'username', None) or 'нет'}\n\n"
        f"Доступ выдан автоматически (подписка на канал-источник)."
    )
    for admin_id in get_all_admins():
        try:
            await bot.send_message(admin_id, text)
        except Exception as e:
            logging.error(f"notify channel access admin {admin_id}: {e}")


# ================= FLASK =================
app = Flask(__name__)


@app.route('/')
def index():
    return "Bot is running!"


def run_flask():
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)


async def keep_alive():
    while True:
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(RENDER_URL) as response:
                    pass
        except Exception:
            pass
        await asyncio.sleep(600)


# ================= ТЕКСТЫ =================
TEXTS = {
    "ru": {
        "offer": "<a href='{nft_link}'>{hidden}</a>\nПользователь {user_link}\nпредлагает вам {price} за подарок\n\"{nft_name}\".\n\nПредложение действует еще 24h 00m.",
        "btn_decline": "Отклонить", "btn_accept": "Принять",
        "accepted": "<b>Покупатель зарезервировал ваш подарок.</b>\n\n<blockquote>Средства хранятся на специальном эскроу-счете и будут зачислены на баланс после передачи подарка.\n\n<b>Для завершения сделки:</b>\n1. Передайте подарок официальному боту: {transfer_bot}\n2. Нажмите «Передать NFT» и выберите NFT.\n3. Подтвердите передачу подарка.\n\nTelegram зафиксирует транзакцию и моментально зачислит {price} на ваш аккаунт.\n\n<b>Резерв действует 24 часа.</b></blockquote>",
        "btn_transfer": "Передать NFT"
    },
    "en": {
        "offer": "<a href='{nft_link}'>{hidden}</a>\nUser {user_link}\noffers you {price} for the gift\n\"{nft_name}\".\n\nOffer valid for another 24h 00m.",
        "btn_decline": "Decline", "btn_accept": "Accept",
        "accepted": "<b>The buyer has reserved your gift.</b>\n\n<blockquote>Funds are held in a special escrow account and will be credited to the balance after the gift is transferred.\n\n<b>To complete the deal:</b>\n1. Transfer the gift to the official bot: {transfer_bot}\n2. Click 'Transfer NFT' and select the NFT.\n3. Confirm the transfer of the gift.\n\nTelegram will record the transaction and instantly credit {price} to your account.\n\n<b>The reservation is valid for 24 hours.</b></blockquote>",
        "btn_transfer": "Transfer NFT"
    },
    "zh": {
        "offer": "<a href='{nft_link}'>{hidden}</a>\n用户 {user_link}\n向您提供 {price} 购买礼物\n\"{nft_name}\"。\n\n报价有效期为 24小时 00分钟。",
        "btn_decline": "拒绝", "btn_accept": "接受",
        "accepted": "<b>买家已预订您的礼物。</b>\n\n<blockquote>资金存放在特殊的托管账户中，将在礼物转移后记入余额。\n\n<b>完成交易：</b>\n1. 将礼物转移给官方机器人：{transfer_bot}\n2. 点击“转移 NFT”并选择 NFT。\n3. 确认礼物转移。\n\nTelegram 将记录交易并立即将 {price} 记入您的账户。\n\n<b>预订有效期为 24 小时。</b></blockquote>",
        "btn_transfer": "转移 NFT"
    }
}
ZW = "\u200b"


# ================= OFFER HELPERS =================
def build_offer_content(message, command_text):
    command = command_text.split()[0].lower()
    lang = "ru" if command == "/price" else ("en" if command == "/prace" else "zh")
    t = TEXTS[lang]
    pattern = r"^/(price|prace|proce)\s+((?:https?://)?\S+)\s+([\d\.]+)\s+(gram|stars)(?:\s+(@\w+))?$"
    match = re.match(pattern, command_text, re.IGNORECASE)
    if not match: return None
    _, nft_link, price_value, currency, target_user = match.groups()
    clean_link = re.sub(r"^https?://", "", nft_link, flags=re.IGNORECASE)
    nft_link = f"https://{clean_link}"
    price_text = f"{price_value} ⭐" if currency.lower() == "stars" else f"{price_value} 💎"
    nft_name = clean_link.split('/')[-1].replace('-', '').capitalize()
    user_link = f"<a href='tg://user?id={message.from_user.id}'>{message.from_user.full_name}</a>"
    final_text = t["offer"].format(hidden=ZW * 3, nft_link=nft_link, user_link=user_link,
                                   price=price_text, nft_name=nft_name)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t["btn_decline"], callback_data=f"decline:{lang}"),
        InlineKeyboardButton(text=t["btn_accept"], callback_data=f"accept:{price_text}:{lang}")
    ]])
    return lang, final_text, kb, price_text


async def edit_to_offer(message, bcid):
    content = build_offer_content(message, message.text)
    if not content: return False
    _, final_text, kb, _ = content
    try:
        await bot.edit_message_text(text=final_text, chat_id=message.chat.id,
                                    message_id=message.message_id,
                                    business_connection_id=bcid,
                                    reply_markup=kb, disable_web_page_preview=False)
        return True
    except Exception as e:
        logging.error(f"edit fail: {e}"); return False


async def send_new_offer(message, bcid=None):
    content = build_offer_content(message, message.text)
    if not content: return False
    _, final_text, kb, _ = content
    try:
        await bot.send_message(chat_id=message.chat.id, text=final_text,
                               business_connection_id=bcid,
                               reply_markup=kb, disable_web_page_preview=False)
        return True
    except Exception as e:
        logging.error(f"send fail: {e}"); return False


# ================= МЕНЮ =================
def main_menu_keyboard(is_admin=False):
    kb = [
        [InlineKeyboardButton(text="🎁 Парсер NFT", callback_data="feed:start")],
        [InlineKeyboardButton(text="🛠 Создать оффер", callback_data="open_create")],
        [InlineKeyboardButton(text="🆘 Поддержка", callback_data="user_support")],
    ]
    if is_admin:
        kb.append([InlineKeyboardButton(text="👑 Админ-панель", callback_data="admin_panel")])
    return InlineKeyboardMarkup(inline_keyboard=kb)


# ================= START =================
@dp.message(F.text == "/start")
async def start_command(message: types.Message):
    uid = message.from_user.id
    u = get_user(uid)

    if uid == MAIN_ADMIN_ID:
        upsert_user(uid, role="admin", status="approved")
        await message.answer("👋 <b>Главный админ на месте.</b>",
                             reply_markup=main_menu_keyboard(True))
        return

    if u and u["role"] == "admin":
        await message.answer("👋 <b>Админ, привет!</b>", reply_markup=main_menu_keyboard(True))
        return

    if u and u["status"] == "banned":
        await message.answer("🚫 Вы заблокированы.")
        return

    if await check_source_channels(uid):
        was_approved = u and u["status"] == "approved"
        if not was_approved:
            upsert_user(uid, status="approved",
                        username=message.from_user.username,
                        first_name=message.from_user.full_name)
            src_title = "канал-источник"
            for ch in get_source_channels():
                try:
                    m = await bot.get_chat_member(ch["chat_id"], uid)
                    if m.status in ("member", "administrator", "creator"):
                        src_title = ch["title"] or ch["chat_id"]
                        break
                except Exception:
                    continue
            await notify_admins_channel_access(message.from_user, src_title, source="start_check")
        if not await check_subscription(uid):
            text = get_setting("sub_text", "Для доступа подпишитесь на канал.")
            await message.answer(f"🔒 <b>Требуется подписка</b>\n\n{text}",
                                 reply_markup=subscription_keyboard())
            return
        await message.answer("👋 <b>Доступ выдан (вы участник канала)!</b>",
                             reply_markup=main_menu_keyboard())
        return

    if u and u["status"] == "approved":
        if not await check_subscription(uid):
            text = get_setting("sub_text", "Для доступа подпишитесь на канал.")
            await message.answer(f"🔒 <b>Требуется подписка</b>\n\n{text}",
                                 reply_markup=subscription_keyboard())
            return
        await message.answer("👋 <b>С возвращением!</b>", reply_markup=main_menu_keyboard())
        return

    app_data = get_application(uid)
    if app_data and app_data["status"] == "pending":
        return

    create_application(uid)
    upsert_user(uid, status="pending",
                username=message.from_user.username, first_name=message.from_user.full_name)

    admin_text = (
        f"🔔 <b>Новая заявка на доступ!</b>\n\n"
        f"👤 Имя: {display_name(uid)}\n"
        f"🆔 ID: <code>{uid}</code>\n"
        f"🔗 Юзернейм: @{message.from_user.username or 'нет'}"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Принять", callback_data=f"approve:{uid}"),
        InlineKeyboardButton(text="❌ Отклонить", callback_data=f"reject:{uid}")
    ]])
    for admin_id in get_all_admins():
        try:
            await bot.send_message(admin_id, admin_text, reply_markup=kb)
        except Exception as e:
            logging.error(f"send admin: {e}")


@dp.callback_query(F.data == "check_sub")
async def check_sub_cb(callback: types.CallbackQuery):
    if await check_subscription(callback.from_user.id):
        await callback.message.edit_text("✅ <b>Подписка подтверждена!</b>")
        await callback.message.answer("Выберите действие:", reply_markup=main_menu_keyboard())
    else:
        await callback.answer("❌ Вы ещё не подписаны.", show_alert=True)


# ================= ЛЕНТА NFT =================
@dp.callback_query(F.data == "feed:start")
async def feed_start(cb: types.CallbackQuery):
    if not await require_access(cb, cb.from_user.id):
        return
    g = get_random_gift()
    if not g:
        await cb.message.answer("В базе пока нет подарков.")
        await cb.answer(); return
    await cb.message.answer(gift_card_text(g), reply_markup=gift_card_kb(g),
                            disable_web_page_preview=False)
    await cb.answer()


@dp.callback_query(F.data.startswith("feed:prev:") | F.data.startswith("feed:next:"))
async def feed_move(cb: types.CallbackQuery):
    if not await require_access(cb, cb.from_user.id):
        return
    try:
        _, _, gid_s = cb.data.split(":")
        current_id = int(gid_s)
    except Exception:
        current_id = 0
    g = get_random_gift(exclude_id=current_id)
    if not g:
        await cb.answer("Больше подарков нет.", show_alert=True); return
    try:
        await cb.message.edit_text(gift_card_text(g), reply_markup=gift_card_kb(g),
                                   disable_web_page_preview=False)
    except TelegramBadRequest:
        pass
    await cb.answer()


# ================= CREATE FSM =================
class CreateOffer(StatesGroup):
    choosing_lang = State()
    waiting_link = State()
    choosing_currency = State()
    waiting_amount = State()


class AdminReply(StatesGroup):
    waiting_msg = State()


class AdminNote(StatesGroup):
    waiting_note = State()


class UserSupport(StatesGroup):
    waiting_msg = State()


@dp.callback_query(F.data == "open_create")
async def open_create(callback, state):
    if not await require_access(callback, callback.from_user.id): return
    await callback.answer()
    await state.clear()
    await state.set_state(CreateOffer.choosing_lang)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🇷🇺 Русский", callback_data="create_lang:ru"),
        InlineKeyboardButton(text="🇬🇧 English", callback_data="create_lang:en"),
        InlineKeyboardButton(text="🇨🇳 中文", callback_data="create_lang:zh"),
    ]])
    await callback.message.answer("🌐 <b>Шаг 1/4.</b> Выбери язык оффера:", reply_markup=kb)


@dp.callback_query(F.data.startswith("create_lang:"), CreateOffer.choosing_lang)
async def create_lang_chosen(callback, state):
    lang = callback.data.split(":")[1]
    await state.update_data(lang=lang)
    await state.set_state(CreateOffer.waiting_link)
    names = {"ru": "🇷🇺 Русский", "en": "🇬🇧 English", "zh": "🇨🇳 中文"}
    await callback.message.edit_text(f"🌐 Язык: <b>{names[lang]}</b>\n\n🔗 <b>Шаг 2/4.</b> Скинь ссылку на NFT:")
    await callback.answer()


@dp.message(CreateOffer.waiting_link)
async def create_got_link(message, state):
    if not message.text:
        await message.answer("❌ Нужна текстовая ссылка."); return
    raw = message.text.strip()
    clean = re.sub(r"^https?://", "", raw, flags=re.IGNORECASE)
    full = f"https://{clean}"
    await state.update_data(nft_link=full, clean_link=clean)
    await state.set_state(CreateOffer.choosing_currency)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="💎 Gram", callback_data="create_cur:gram"),
        InlineKeyboardButton(text="⭐ Stars", callback_data="create_cur:stars"),
    ]])
    await message.answer(f"🔗 Ссылка: <code>{full}</code>\n\n💱 <b>Шаг 3/4.</b> Выбери валюту:",
                         reply_markup=kb, disable_web_page_preview=True)


@dp.callback_query(F.data.startswith("create_cur:"), CreateOffer.choosing_currency)
async def create_cur_chosen(callback, state):
    cur = callback.data.split(":")[1]
    await state.update_data(currency=cur)
    await state.set_state(CreateOffer.waiting_amount)
    label = "💎 Gram" if cur == "gram" else "⭐ Stars"
    await callback.message.edit_text(f"💱 Валюта: <b>{label}</b>\n\n🔢 <b>Шаг 4/4.</b> Напиши количество:")
    await callback.answer()


@dp.message(CreateOffer.waiting_amount)
async def create_got_amount(message, state):
    if not message.text:
        await message.answer("❌ Нужно число."); return
    raw = message.text.strip().replace(",", ".")
    if not re.match(r"^\d+(\.\d+)?$", raw):
        await message.answer("❌ Введи число:"); return
    data = await state.get_data()
    await state.clear()
    lang, nft_link, cur = data["lang"], data["nft_link"], data["currency"]
    cmd_map = {"ru": "/price", "en": "/prace", "zh": "/proce"}
    command_text = f"{cmd_map[lang]} {nft_link} {raw} {cur}"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Скопировать команду",
                              copy_text=CopyTextButton(text=command_text))],
        [InlineKeyboardButton(text="🔄 Создать новый", callback_data="create_restart")]
    ])
    await message.answer(f"✅ <b>Готовая команда:</b>\n\n<code>{command_text}</code>\n\n"
                         f"Скопируй и вставь в бизнес-чат.",
                         reply_markup=kb, disable_web_page_preview=True)


@dp.callback_query(F.data == "create_restart")
async def create_restart(callback, state):
    await state.clear()
    await callback.message.delete()
    await open_create(callback, state)


@dp.message(F.text == "/cancel")
async def cancel_create(message, state):
    if await state.get_state() is None: return
    await state.clear()
    await message.answer("❌ Отменено.")


# ================= APPROVE / REJECT =================
@dp.callback_query(F.data.startswith("approve:"))
async def approve_user(callback: types.CallbackQuery):
    if get_user_role(callback.from_user.id) != "admin":
        await callback.answer(); return
    uid = int(callback.data.split(":")[1])
    approve_user_db(uid, callback.from_user.id)
    await callback.message.edit_text(f"✅ {display_name(uid)} одобрен.")
    for a in get_all_admins():
        if a == callback.from_user.id: continue
        try:
            await bot.send_message(a, f"ℹ️ Заявка {display_name(uid)} уже одобрена админом {display_name(callback.from_user.id)}.")
        except Exception: pass
    try:
        if not await check_subscription(uid):
            text = get_setting("sub_text", "Для доступа подпишитесь на канал.")
            await bot.send_message(uid, f"🔒 <b>Требуется подписка</b>\n\n{text}",
                                   reply_markup=subscription_keyboard())
        else:
            await bot.send_message(uid, "🎉 <b>Вас приняли!</b>\nВыберите действие:",
                                   reply_markup=main_menu_keyboard())
    except Exception as e:
        logging.error(f"notify user {uid}: {e}")
    await callback.answer()


@dp.callback_query(F.data.startswith("reject:"))
async def reject_user(callback: types.CallbackQuery):
    if get_user_role(callback.from_user.id) != "admin":
        await callback.answer(); return
    uid = int(callback.data.split(":")[1])
    reject_user_db(uid, callback.from_user.id)
    await callback.message.edit_text(f"❌ {display_name(uid)} отклонён.")
    for a in get_all_admins():
        if a == callback.from_user.id: continue
        try:
            await bot.send_message(a, f"ℹ️ Заявка {display_name(uid)} отклонена админом {display_name(callback.from_user.id)}.")
        except Exception: pass
    await callback.answer()


# ================= ADMIN PANEL =================
@dp.message(F.text == "/adminpanel")
async def admin_panel(message: types.Message):
    if get_user_role(message.from_user.id) != "admin": return
    text = ("👑 <b>Админ-панель</b>\n\n"
            "📋 /list_users — список участников\n"
            "🆔 /list_usad — все ID\n"
            "🔗 /list_usus — все @username\n"
            "📢 /broadcast — рассылка\n"
            "🔒 /sub_settings — настройки подписки\n"
            "📡 /source_channels — каналы-источники\n"
            "➕ /add_admin /add_user\n"
            "❌ /del\n"
            "📥 /download_db — скачать базу юзеров\n"
            "📤 Скинь .db с users — замена users.db\n"
            "📤 Скинь .csv или .db с gifts — импорт подарков в gifts.db\n")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👥 Список юзеров", callback_data="users:0")],
        [InlineKeyboardButton(text="📢 Рассылка", callback_data="broadcast_start")],
        [InlineKeyboardButton(text="🔒 Подписка", callback_data="sub_settings")],
        [InlineKeyboardButton(text="📡 Каналы-источники", callback_data="src_channels")],
        [InlineKeyboardButton(text="🎁 Подарки: CSV", callback_data="gifts_export_csv")],
        [InlineKeyboardButton(text="🎁 Подарки: DB", callback_data="gifts_export_db")],
    ])
    await message.answer(text, reply_markup=kb)


@dp.callback_query(F.data == "admin_panel")
async def admin_panel_cb(callback: types.CallbackQuery):
    if get_user_role(callback.from_user.id) != "admin":
        await callback.answer(); return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👥 Список юзеров", callback_data="users:0")],
        [InlineKeyboardButton(text="📢 Рассылка", callback_data="broadcast_start")],
        [InlineKeyboardButton(text="🔒 Подписка", callback_data="sub_settings")],
        [InlineKeyboardButton(text="📡 Каналы-источники", callback_data="src_channels")],
        [InlineKeyboardButton(text="🎁 Подарки: CSV", callback_data="gifts_export_csv")],
        [InlineKeyboardButton(text="🎁 Подарки: DB", callback_data="gifts_export_db")],
    ])
    await callback.message.answer("👑 <b>Админ-панель</b>", reply_markup=kb)
    await callback.answer()


# ================= GIFTS EXPORT (gifts.db) =================
@dp.callback_query(F.data == "gifts_export_csv")
async def gifts_export_csv(cb: types.CallbackQuery):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    conn = gdb(); c = conn.cursor()
    c.execute("SELECT username, gift_name, gift_number, gift_url, source, created_at "
              "FROM gifts ORDER BY id")
    rows = c.fetchall(); conn.close()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["username", "gift_name", "gift_number", "gift_url", "source", "created_at"])
    for r in rows:
        w.writerow([r["username"], r["gift_name"], r["gift_number"],
                    r["gift_url"], r["source"], r["created_at"]])
    data = buf.getvalue().encode("utf-8")
    await cb.message.answer_document(
        BufferedInputFile(data, filename="gifts.csv"),
        caption=f"📄 Подарков: {len(rows)}")
    await cb.answer()


@dp.callback_query(F.data == "gifts_export_db")
async def gifts_export_db(cb: types.CallbackQuery):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    n = gifts_count()
    await cb.message.answer_document(
        FSInputFile(GIFTS_DB_PATH),
        caption=f"📦 gifts.db (подарков: {n})")
    await cb.answer()


# ================= USERS LIST =================
def users_list_kb(offset):
    rows, total = get_users_page(offset, 10)
    kb = []
    for u in rows:
        label = f"{'👑' if u['role']=='admin' else '👤'} {display_name(u['id'])}"
        kb.append([InlineKeyboardButton(text=label[:60], callback_data=f"user:{u['id']}")])
    nav = []
    if offset > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"users:{max(0, offset-10)}"))
    if offset + 10 < total:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"users:{offset+10}"))
    if nav: kb.append(nav)
    return InlineKeyboardMarkup(inline_keyboard=kb)


@dp.callback_query(F.data.startswith("users:"))
async def users_list_cb(callback: types.CallbackQuery):
    if get_user_role(callback.from_user.id) != "admin":
        await callback.answer(); return
    offset = int(callback.data.split(":")[1])
    _, total = get_users_page(offset, 10)
    await callback.message.edit_text(f"👥 <b>Пользователи</b> (всего {total})",
                                     reply_markup=users_list_kb(offset))
    await callback.answer()


@dp.callback_query(F.data.startswith("user:"))
async def user_card_cb(callback: types.CallbackQuery):
    if get_user_role(callback.from_user.id) != "admin":
        await callback.answer(); return
    uid = int(callback.data.split(":")[1])
    u = get_user(uid)
    if not u:
        await callback.answer("Не найден", show_alert=True); return
    note = get_user_note(uid)
    note_str = f"📝 <b>Подпись:</b> {note}\n" if note else ""
    text = (f"👤 <b>Карточка</b>\n\n"
            f"👤 Имя: {display_name(uid)}\n"
            f"🆔 ID: <code>{uid}</code>\n"
            f"👑 Роль: {u['role']}\n"
            f"📊 Статус: {u['status']}\n"
            f"{note_str}"
            f"📅 Принят: {u['approved_at'] or '—'}\n"
            f"📅 Создан: {u['created_at'] or '—'}")
    btns = []
    if uid != MAIN_ADMIN_ID:
        if u["role"] == "admin":
            btns.append([InlineKeyboardButton(text="⬇️ Снять админа", callback_data=f"u_demote:{uid}")])
        else:
            btns.append([InlineKeyboardButton(text="👑 Сделать админом", callback_data=f"u_promote:{uid}")])
        if u["status"] == "banned":
            btns.append([InlineKeyboardButton(text="✅ Разбанить", callback_data=f"u_unban:{uid}")])
        else:
            btns.append([InlineKeyboardButton(text="🚫 Забанить", callback_data=f"u_ban:{uid}")])
        btns.append([InlineKeyboardButton(text="🗑 Удалить", callback_data=f"u_del:{uid}")])
    btns.append([
        InlineKeyboardButton(text="✉️ Написать", callback_data=f"msg_to:{uid}"),
        InlineKeyboardButton(text="📝 Подпись", callback_data=f"note_edit:{uid}")
    ])
    btns.append([InlineKeyboardButton(text="⬅️ К списку", callback_data="users:0")])
    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=btns))
    await callback.answer()


@dp.callback_query(F.data.startswith("u_"))
async def user_action_cb(callback: types.CallbackQuery):
    if get_user_role(callback.from_user.id) != "admin":
        await callback.answer(); return
    action, uid_s = callback.data.split(":")
    uid = int(uid_s)
    if uid == MAIN_ADMIN_ID and action in ("u_demote", "u_ban", "u_del"):
        await callback.answer("Главного админа нельзя тронуть!", show_alert=True); return
    if action == "u_promote": upsert_user(uid, role="admin", status="approved")
    elif action == "u_demote": upsert_user(uid, role="user")
    elif action == "u_ban": ban_user_db(uid)
    elif action == "u_unban": unban_user_db(uid)
    elif action == "u_del": del_user_db(uid)
    await callback.answer("Готово ✅")
    u = get_user(uid)
    if not u:
        await callback.message.edit_text("Пользователь удалён.", reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ К списку", callback_data="users:0")]]))
        return
    cb_data = callback.data
    callback.data = f"user:{uid}"
    await user_card_cb(callback)
    callback.data = cb_data


# ================= IMPORT (users.db / gifts.db / gifts.csv) =================
@dp.message(F.document)
async def import_db_file(message: types.Message):
    if get_user_role(message.from_user.id) != "admin":
        return
    fname = (message.document.file_name or "").lower()

    # === CSV → только gifts.db ===
    if fname.endswith(".csv"):
        tmp_path = "import_gifts.csv"
        try:
            file = await bot.get_file(message.document.file_id)
            await bot.download_file(file.file_path, destination=tmp_path)
            total, added = import_gifts_from_csv(tmp_path)
        except Exception as e:
            await message.answer(f"❌ Ошибка импорта CSV: {e}")
            try: os.remove(tmp_path)
            except Exception: pass
            return
        try: os.remove(tmp_path)
        except Exception: pass
        await message.answer(
            f"✅ <b>CSV импортирован в gifts.db</b>\n\n"
            f"📄 Строк в файле: {total}\n"
            f"➕ Добавлено новых: {added}\n"
            f"♻️ Дубликаты пропущены"
        )
        return

    if not fname.endswith(".db"):
        await message.answer("❌ Нужен файл <code>.db</code> (юзеры или подарки) или <code>.csv</code> (подарки).")
        return

    tmp_path = "import_tmp.db"
    try:
        file = await bot.get_file(message.document.file_id)
        await bot.download_file(file.file_path, destination=tmp_path)
    except Exception as e:
        await message.answer(f"❌ Не удалось скачать файл: {e}")
        return

    # Смотрим, какие таблицы внутри
    try:
        conn = sqlite3.connect(tmp_path)
        c = conn.cursor()
        c.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {r[0] for r in c.fetchall()}
        conn.close()
    except Exception as e:
        await message.answer(f"❌ Файл не является корректной SQLite БД: {e}")
        try: os.remove(tmp_path)
        except Exception: pass
        return

    # === .db с gifts (без users) → только gifts.db ===
    if "gifts" in tables and "users" not in tables:
        try:
            total, added = import_gifts_from_db(tmp_path)
        except Exception as e:
            await message.answer(f"❌ Ошибка импорта подарков: {e}")
            try: os.remove(tmp_path)
            except Exception: pass
            return
        try: os.remove(tmp_path)
        except Exception: pass
        await message.answer(
            f"✅ <b>Импорт подарков в gifts.db</b>\n\n"
            f"📄 Строк: {total}\n➕ Добавлено: {added}"
        )
        return

    # === .db с users → замена users.db ===
    if "users" not in tables:
        await message.answer("❌ В файле нет ни таблицы <code>users</code>, ни <code>gifts</code>.")
        try: os.remove(tmp_path)
        except Exception: pass
        return

    try:
        if os.path.exists(DB_PATH):
            os.replace(DB_PATH, DB_PATH + ".bak")
    except Exception:
        pass
    try:
        os.replace(tmp_path, DB_PATH)
    except Exception as e:
        await message.answer(f"❌ Не удалось заменить БД: {e}")
        return
    init_db()
    conn = db(); c = conn.cursor()
    c.execute("SELECT COUNT(*) as n FROM users")
    total = c.fetchone()["n"]
    conn.close()
    await message.answer(
        f"✅ <b>users.db импортирована!</b>\n\n"
        f"👥 Пользователей: <b>{total}</b>\n\n"
        f"Старая база сохранена как <code>users.db.bak</code>"
    )


# ================= LIST COMMANDS =================
@dp.message(F.text == "/list_usad")
async def list_usad(message: types.Message):
    if get_user_role(message.from_user.id) != "admin":
        return
    conn = db(); c = conn.cursor()
    c.execute("SELECT id FROM users ORDER BY id")
    rows = [r["id"] for r in c.fetchall()]
    conn.close()
    if not rows:
        await message.answer("Пусто."); return
    chunk = "🆔 <b>Все ID пользователей:</b>\n\n"
    for uid in rows:
        line = f"<code>{uid}</code>\n"
        if len(chunk) + len(line) > 4000:
            await message.answer(chunk)
            chunk = ""
        chunk += line
    if chunk.strip():
        await message.answer(chunk)


@dp.message(F.text == "/list_usus")
async def list_usus(message: types.Message):
    if get_user_role(message.from_user.id) != "admin":
        return
    conn = db(); c = conn.cursor()
    c.execute("SELECT username FROM users WHERE username IS NOT NULL AND username != '' ORDER BY id")
    rows = [r["username"] for r in c.fetchall()]
    conn.close()
    if not rows:
        await message.answer("Нет пользователей с @username."); return
    chunk = "🔗 <b>Все @username:</b>\n\n"
    for u in rows:
        line = f"@{u}\n"
        if len(chunk) + len(line) > 4000:
            await message.answer(chunk)
            chunk = ""
        chunk += line
    if chunk.strip():
        await message.answer(chunk)


# ================= MASS ADD/DEL =================
async def process_add(message, args, role):
    if get_user_role(message.from_user.id) != "admin": return
    if not args:
        await message.answer("❌ Формат: <code>/add_user 123 @user</code>"); return
    added, failed = [], []
    for raw in args:
        t = resolve_target(raw)
        if t is None: failed.append(f"{raw} (не найден)"); continue
        upsert_user(t, role=role, status="approved")
        added.append(display_name(t))
    rep = ""
    if added: rep += f"✅ Добавлены:\n" + "\n".join(added) + "\n\n"
    if failed: rep += f"❌ Не найдены:\n" + "\n".join(failed)
    await message.answer(rep or "—")


@dp.message(F.text.startswith("/add_user"))
async def add_user_cmd(m): await process_add(m, m.text.split()[1:], "user")


@dp.message(F.text.startswith("/add_admin"))
async def add_admin_cmd(m): await process_add(m, m.text.split()[1:], "admin")


@dp.message(F.text.startswith("/del"))
async def del_cmd(m):
    if get_user_role(m.from_user.id) != "admin": return
    args = m.text.split()[1:]
    ok, fail = [], []
    for raw in args:
        t = resolve_target(raw)
        if t is None: fail.append(f"{raw} (не найден)"); continue
        if t == MAIN_ADMIN_ID: fail.append(f"{raw} (главный)"); continue
        del_user_db(t); ok.append(display_name(t))
    await m.answer(("✅ Удалены:\n" + "\n".join(ok) if ok else "") +
                   ("\n\n❌ " + "\n".join(fail) if fail else ""))


@dp.message(F.text == "/download_db")
async def dl(m):
    if get_user_role(m.from_user.id) != "admin": return
    await m.answer_document(FSInputFile(DB_PATH), caption="📦 users.db")


@dp.callback_query(F.data == "download_db")
async def dl_cb(cb):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    await cb.message.answer_document(FSInputFile(DB_PATH), caption="📦 users.db")
    await cb.answer()


# ================= BROADCAST =================
class Broadcast(StatesGroup):
    waiting = State()


@dp.message(F.text == "/broadcast")
async def broadcast_cmd(m, state):
    if get_user_role(m.from_user.id) != "admin": return
    await state.set_state(Broadcast.waiting)
    await m.answer("📢 Отправь текст рассылки (или /cancel):")


@dp.callback_query(F.data == "broadcast_start")
async def broadcast_cb(cb, state):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    await state.set_state(Broadcast.waiting)
    await cb.message.answer("📢 Отправь текст рассылки (или /cancel):")
    await cb.answer()


@dp.message(Broadcast.waiting)
async def broadcast_send(m: types.Message, state: FSMContext):
    if get_user_role(m.from_user.id) != "admin": return
    if m.text == "/cancel":
        await state.clear(); await m.answer("Отменено."); return
    await state.clear()
    users = get_all_approved_users()
    ok, fail = 0, 0
    await m.answer(f"📢 Рассылка на {len(users)} юзеров...")
    for uid in users:
        try:
            await bot.send_message(uid, m.html_text or m.text)
            ok += 1
        except (TelegramForbiddenError, TelegramBadRequest):
            fail += 1
        except Exception:
            fail += 1
        await asyncio.sleep(0.05)
    await m.answer(f"✅ Доставлено: {ok}\n❌ Ошибок: {fail}")


# ================= SUB SETTINGS =================
class SubSettings(StatesGroup):
    text = State()
    url = State()
    chat = State()


def sub_menu_kb():
    enabled = get_setting("sub_enabled", "0") == "1"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{'🟢 ВКЛ' if enabled else '🔴 ВЫКЛ'} — переключить",
                              callback_data="sub_toggle")],
        [InlineKeyboardButton(text="📝 Текст", callback_data="sub_set_text")],
        [InlineKeyboardButton(text="🔗 Ссылка", callback_data="sub_set_url")],
        [InlineKeyboardButton(text="📡 Канал (ID/@)", callback_data="sub_set_chat")],
        [InlineKeyboardButton(text="📋 Выбрать из известных", callback_data="sub_known")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_panel")]
    ])


@dp.message(F.text == "/sub_settings")
async def sub_settings_cmd(m):
    if get_user_role(m.from_user.id) != "admin": return
    await m.answer("🔒 <b>Обязательная подписка</b>\n\n"
                   f"Текст: {get_setting('sub_text','—')}\n"
                   f"Ссылка: {get_setting('sub_url','—')}\n"
                   f"Канал: {get_setting('sub_chat_id','—')}",
                   reply_markup=sub_menu_kb())


@dp.callback_query(F.data == "sub_settings")
async def sub_settings_cb(cb):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    await cb.message.edit_text("🔒 <b>Обязательная подписка</b>", reply_markup=sub_menu_kb())
    await cb.answer()


@dp.callback_query(F.data == "sub_toggle")
async def sub_toggle(cb):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    cur = get_setting("sub_enabled", "0")
    set_setting("sub_enabled", "0" if cur == "1" else "1")
    await cb.message.edit_reply_markup(reply_markup=sub_menu_kb())
    await cb.answer("Переключено")


@dp.callback_query(F.data == "sub_set_text")
async def sub_set_text(cb, state):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    await state.set_state(SubSettings.text)
    await cb.message.answer("Введи текст, который увидит юзер:")
    await cb.answer()


@dp.message(SubSettings.text)
async def sub_text_save(m, state):
    set_setting("sub_text", m.html_text or m.text)
    await state.clear()
    await m.answer("✅ Сохранено.", reply_markup=sub_menu_kb())


@dp.callback_query(F.data == "sub_set_url")
async def sub_set_url(cb, state):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    await state.set_state(SubSettings.url)
    await cb.message.answer("Скинь ссылку на канал (https://t.me/...):")
    await cb.answer()


@dp.message(SubSettings.url)
async def sub_url_save(m, state):
    set_setting("sub_url", m.text)
    await state.clear()
    await m.answer("✅ Сохранено.", reply_markup=sub_menu_kb())


@dp.callback_query(F.data == "sub_set_chat")
async def sub_set_chat(cb, state):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    await state.set_state(SubSettings.chat)
    await cb.message.answer("Скинь @username канала или его ID (-100...). Бот должен быть админом!")
    await cb.answer()


@dp.message(SubSettings.chat)
async def sub_chat_save(m, state):
    raw = m.text.strip()
    try:
        chat = await bot.get_chat(raw)
        member = await bot.get_chat_member(chat.id, bot.id)
        if member.status != "administrator":
            await m.answer("❌ Бот не админ в этом канале!"); return
    except Exception as e:
        await m.answer(f"❌ Не смог проверить канал: {e}"); return
    set_setting("sub_chat_id", str(chat.id))
    set_setting("sub_url", get_setting("sub_url") or (f"https://t.me/{chat.username}" if chat.username else ""))
    await state.clear()
    await m.answer(f"✅ Канал сохранён: {chat.title}", reply_markup=sub_menu_kb())


@dp.callback_query(F.data == "sub_known")
async def sub_known(cb):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    known = get_known_channels()
    if not known:
        await cb.answer("Нет известных каналов. Добавь бота админом в канал.", show_alert=True); return
    kb = [[InlineKeyboardButton(text=f"{ch['title'] or ch['chat_id']}"[:60],
                                callback_data=f"sub_pick:{ch['chat_id']}")] for ch in known]
    kb.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="sub_settings")])
    await cb.message.edit_text("📋 Выбери канал подписки:",
                               reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await cb.answer()


@dp.callback_query(F.data.startswith("sub_pick:"))
async def sub_pick(cb):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    chat_id = cb.data.split(":", 1)[1]
    try:
        chat = await bot.get_chat(chat_id)
        member = await bot.get_chat_member(chat.id, bot.id)
        if member.status != "administrator":
            await cb.answer("Бот не админ!", show_alert=True); return
    except Exception as e:
        await cb.answer(f"Ошибка: {e}", show_alert=True); return
    set_setting("sub_chat_id", str(chat.id))
    if chat.username:
        set_setting("sub_url", f"https://t.me/{chat.username}")
    await cb.message.edit_text(f"✅ Канал подписки: <b>{chat.title}</b>", reply_markup=sub_menu_kb())
    await cb.answer()


# ================= SOURCE CHANNELS =================
class SrcAdd(StatesGroup):
    waiting = State()


def src_menu_kb():
    kb = []
    for ch in get_source_channels():
        kb.append([InlineKeyboardButton(text=f"❌ {ch['title'] or ch['chat_id']}",
                                        callback_data=f"src_del:{ch['chat_id']}")])
    kb.append([InlineKeyboardButton(text="➕ Добавить вручную", callback_data="src_add")])
    kb.append([InlineKeyboardButton(text="📋 Выбрать из известных", callback_data="src_known")])
    kb.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_panel")])
    return InlineKeyboardMarkup(inline_keyboard=kb)


@dp.message(F.text == "/source_channels")
async def src_cmd(m):
    if get_user_role(m.from_user.id) != "admin": return
    await m.answer("📡 <b>Каналы-источники доступа</b>", reply_markup=src_menu_kb())


@dp.callback_query(F.data == "src_channels")
async def src_cb(cb):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    await cb.message.edit_text("📡 <b>Каналы-источники</b>", reply_markup=src_menu_kb())
    await cb.answer()


@dp.callback_query(F.data == "src_add")
async def src_add_cb(cb, state):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    await state.set_state(SrcAdd.waiting)
    await cb.message.answer("Скинь @username или ID канала. Бот должен быть админом в нём.")
    await cb.answer()


@dp.message(SrcAdd.waiting)
async def src_add_save(m, state):
    raw = m.text.strip()
    try:
        chat = await bot.get_chat(raw)
        member = await bot.get_chat_member(chat.id, bot.id)
        if member.status != "administrator":
            await m.answer("❌ Бот не админ в этом канале!"); return
    except Exception as e:
        await m.answer(f"❌ Ошибка: {e}"); return
    add_source_channel(chat.id, chat.title, m.from_user.id)
    await state.clear()
    await m.answer(
        f"✅ Добавлен: {chat.title}\n\n"
        f"ℹ️ Теперь все <b>новые</b> подписчики этого канала получат авто-доступ, "
        f"а админам придёт уведомление.",
        reply_markup=src_menu_kb()
    )


@dp.callback_query(F.data.startswith("src_del:"))
async def src_del_cb(cb):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    chat_id = cb.data.split(":", 1)[1]
    del_source_channel(chat_id)
    await cb.message.edit_reply_markup(reply_markup=src_menu_kb())
    await cb.answer("Удалён")


@dp.callback_query(F.data == "src_known")
async def src_known(cb):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    known = get_known_channels()
    if not known:
        await cb.answer("Пока нет известных каналов. Добавь бота админом в канал.", show_alert=True); return
    kb = []
    existing = {c["chat_id"] for c in get_source_channels()}
    for ch in known:
        mark = "✅ " if ch["chat_id"] in existing else ""
        kb.append([InlineKeyboardButton(
            text=f"{mark}{ch['title'] or ch['chat_id']}"[:60],
            callback_data=f"src_pick:{ch['chat_id']}")])
    kb.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="src_channels")])
    await cb.message.edit_text("📋 <b>Известные каналы</b>:",
                               reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await cb.answer()


@dp.callback_query(F.data.startswith("src_pick:"))
async def src_pick(cb):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    chat_id = cb.data.split(":", 1)[1]
    try:
        chat = await bot.get_chat(chat_id)
        member = await bot.get_chat_member(chat.id, bot.id)
        if member.status != "administrator":
            await cb.answer("Бот не админ!", show_alert=True); return
    except Exception as e:
        await cb.answer(f"Ошибка: {e}", show_alert=True); return
    add_source_channel(chat.id, chat.title, cb.from_user.id)
    await cb.answer(f"✅ Добавлен: {chat.title}")
    await src_cb(cb)


# ================= ПЕРЕПИСКА / SUPPORT / NOTES =================
@dp.callback_query(F.data == "user_support")
async def user_support_cb(cb, state):
    await state.set_state(UserSupport.waiting_msg)
    await cb.message.answer("✍️ Напиши свой вопрос или сообщение для админов:")
    await cb.answer()


@dp.message(UserSupport.waiting_msg)
async def user_support_send(msg, state):
    uid = msg.from_user.id
    user_name = display_name(uid)
    user_note = get_user_note(uid)
    text = f"🆘 <b>Обращение в поддержку</b>\nОт: {user_name}"
    if user_note: text += f" [{user_note}]"
    text += f"\nID: <code>{uid}</code>\n\n{msg.html_text or msg.text}"
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✉️ Ответить", callback_data=f"msg_to:{uid}")
    ]])
    sent = 0
    for admin_id in get_all_admins():
        try:
            await bot.send_message(admin_id, text, reply_markup=kb)
            sent += 1
        except Exception: pass
    if sent:
        await msg.answer("✅ Твоё сообщение отправлено администрации. Ожидай ответа.")
    else:
        await msg.answer("❌ Не удалось доставить. Попробуй позже.")
    await state.clear()


@dp.callback_query(F.data.startswith("msg_to:"))
async def msg_to_cb(cb, state):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    uid = int(cb.data.split(":")[1])
    await state.set_state(AdminReply.waiting_msg)
    await state.update_data(target_id=uid)
    await cb.message.answer(f"Введи сообщение для {display_name(uid)}:")
    await cb.answer()


@dp.message(AdminReply.waiting_msg)
async def admin_send_msg(msg, state):
    data = await state.get_data()
    uid = data["target_id"]
    admin_note = get_user_note(msg.from_user.id)
    admin_name = display_name(msg.from_user.id)
    text = f"✉️ <b>Сообщение от администрации</b>\nОт: {admin_name}"
    if admin_note: text += f" [{admin_note}]"
    text += f"\n\n{msg.html_text or msg.text}"
    try:
        await bot.send_message(uid, text)
        await msg.answer("✅ Отправлено!")
    except Exception:
        await msg.answer("❌ Не удалось отправить.")
    await state.clear()


@dp.callback_query(F.data.startswith("note_edit:"))
async def note_edit_cb(cb, state):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    uid = int(cb.data.split(":")[1])
    await state.set_state(AdminNote.waiting_note)
    await state.update_data(target_id=uid)
    await cb.message.answer(f"Введи подпись для {display_name(uid)} (или '-' чтобы удалить):")
    await cb.answer()


@dp.message(AdminNote.waiting_note)
async def note_save_cb(msg, state):
    data = await state.get_data()
    uid = data["target_id"]
    note = msg.text.strip() if msg.text else ""
    if note == "-": note = None
    set_user_note(uid, note)
    await state.clear()
    await msg.answer(f"✅ Подпись для {display_name(uid)} обновлена.")
    try:
        u = get_user(uid)
        text = (f"👤 <b>Карточка</b>\n\n"
                f"👤 Имя: {display_name(uid)}\n"
                f"🆔 ID: <code>{uid}</code>\n"
                f"👑 Роль: {u['role']}\n"
                f"📊 Статус: {u['status']}\n"
                f"📝 <b>Подпись:</b> {note or '—'}\n"
                f"📅 Принят: {u['approved_at'] or '—'}\n"
                f"📅 Создан: {u['created_at'] or '—'}")
        btns = []
        if uid != MAIN_ADMIN_ID:
            if u["role"] == "admin":
                btns.append([InlineKeyboardButton(text="⬇️ Снять админа", callback_data=f"u_demote:{uid}")])
            else:
                btns.append([InlineKeyboardButton(text="👑 Сделать админом", callback_data=f"u_promote:{uid}")])
            if u["status"] == "banned":
                btns.append([InlineKeyboardButton(text="✅ Разбанить", callback_data=f"u_unban:{uid}")])
            else:
                btns.append([InlineKeyboardButton(text="🚫 Забанить", callback_data=f"u_ban:{uid}")])
            btns.append([InlineKeyboardButton(text="🗑 Удалить", callback_data=f"u_del:{uid}")])
        btns.append([
            InlineKeyboardButton(text="✉️ Написать", callback_data=f"msg_to:{uid}"),
            InlineKeyboardButton(text="📝 Подпись", callback_data=f"note_edit:{uid}")
        ])
        btns.append([InlineKeyboardButton(text="⬅️ К списку", callback_data="users:0")])
        await msg.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=btns))
    except Exception: pass


# ================= /price =================
@dp.business_message(F.text.regexp(r"^/(price|prace|proce)\s+"))
async def handle_business_price(message):
    if not message.business_connection_id: return
    if not await require_access(message, message.from_user.id): return
    edited = await edit_to_offer(message, message.business_connection_id)
    if edited: return
    sent = await send_new_offer(message, message.business_connection_id)
    if sent:
        try:
            await bot.delete_business_messages(
                business_connection_id=message.business_connection_id,
                message_ids=[message.message_id])
        except Exception as e:
            logging.error(f"del biz: {e}")


@dp.message(F.text.regexp(r"^/(price|prace|proce)\s+"))
async def price_wrong_chat(message):
    if not await require_access(message, message.from_user.id): return
    await message.reply("⚠️ /price работает только в бизнес-чатах.")


# ================= ACCEPT / DECLINE =================
@dp.callback_query(F.data.startswith("accept:"))
async def accept_offer(callback):
    await callback.answer()
    try:
        parts = callback.data.split(":")
        price_str, lang = parts[1], parts[2]
        t = TEXTS[lang]
        gift_link = "tg://send_gift?to=portalNftReplayer"
        new_text = t["accepted"].format(transfer_bot="@portals_nftbot", price=price_str)
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=t["btn_transfer"], url=gift_link)
        ]])
        if callback.message.business_connection_id:
            await bot.edit_message_text(text=new_text, chat_id=callback.message.chat.id,
                                        message_id=callback.message.message_id,
                                        reply_markup=kb,
                                        business_connection_id=callback.message.business_connection_id)
        else:
            await bot.edit_message_text(text=new_text, chat_id=callback.message.chat.id,
                                        message_id=callback.message.message_id, reply_markup=kb)
    except Exception as e:
        logging.error(f"accept: {e}")


@dp.callback_query(F.data.startswith("decline:"))
async def decline_offer(callback):
    lang = callback.data.split(":")[1]
    msg = ("Вы отклонили." if lang == "ru" else ("Declined." if lang == "en" else "已拒绝。"))
    await callback.answer(msg, show_alert=True)


# ================= АВТОПОДХВАТ КАНАЛОВ =================
@dp.my_chat_member()
async def on_my_chat_member(update: types.ChatMemberUpdated):
    chat = update.chat
    if chat.type not in ("channel", "supergroup", "group"):
        return
    new = update.new_chat_member
    if new.status == "administrator":
        save_known_channel(chat.id, chat.title or str(chat.id), chat.username)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📡 Сделать источником", callback_data=f"kn_src:{chat.id}")],
            [InlineKeyboardButton(text="🔒 Сделать каналом подписки", callback_data=f"kn_sub:{chat.id}")],
            [InlineKeyboardButton(text="❌ Игнорировать", callback_data="kn_ignore")]
        ])
        try:
            await bot.send_message(MAIN_ADMIN_ID,
                                   f"🤖 <b>Меня добавили админом!</b>\n\n"
                                   f"📢 Канал: <b>{chat.title}</b>\n"
                                   f"🆔 <code>{chat.id}</code>\n"
                                   f"🔗 @{chat.username or '—'}\n\nЧто сделать?",
                                   reply_markup=kb)
        except Exception as e:
            logging.error(f"notify main admin: {e}")


@dp.callback_query(F.data.startswith("kn_src:"))
async def kn_src(cb):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    chat_id = cb.data.split(":", 1)[1]
    try:
        chat = await bot.get_chat(chat_id)
        m = await bot.get_chat_member(chat.id, bot.id)
        if m.status != "administrator":
            await cb.answer("Бот не админ!", show_alert=True); return
    except Exception as e:
        await cb.answer(f"Ошибка: {e}", show_alert=True); return
    add_source_channel(chat.id, chat.title, cb.from_user.id)
    await cb.message.edit_text(f"✅ <b>{chat.title}</b> — источник доступа.")
    await cb.answer()


@dp.callback_query(F.data.startswith("kn_sub:"))
async def kn_sub(cb):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    chat_id = cb.data.split(":", 1)[1]
    try:
        chat = await bot.get_chat(chat_id)
        m = await bot.get_chat_member(chat.id, bot.id)
        if m.status != "administrator":
            await cb.answer("Бот не админ!", show_alert=True); return
    except Exception as e:
        await cb.answer(f"Ошибка: {e}", show_alert=True); return
    set_setting("sub_chat_id", str(chat.id))
    if chat.username:
        set_setting("sub_url", f"https://t.me/{chat.username}")
    await cb.message.edit_text(f"✅ <b>{chat.title}</b> — канал подписки.")
    await cb.answer()


@dp.callback_query(F.data == "kn_ignore")
async def kn_ignore(cb):
    await cb.message.edit_text("❌ Проигнорировано.")
    await cb.answer()


# ================= АВТО-ДОСТУП ПРИ ВСТУПЛЕНИИ =================
@dp.chat_member()
async def on_chat_member(update: types.ChatMemberUpdated):
    chat_id = str(update.chat.id)
    sources = {c["chat_id"] for c in get_source_channels()}
    if chat_id not in sources:
        return
    new_status = update.new_chat_member.status
    if new_status not in ("member", "administrator", "creator"):
        return
    user = update.new_chat_member.user
    if user.is_bot:
        return
    uid = user.id
    u = get_user(uid)
    if u and u["status"] == "approved":
        return
    if u and u["status"] == "banned":
        return
    upsert_user(uid, status="approved",
                username=user.username, first_name=user.full_name)
    await notify_admins_channel_access(
        user,
        update.chat.title or chat_id,
        source="channel_member"
    )


# ================= RUN =================
async def main():
    Thread(target=run_flask, daemon=True).start()
    asyncio.create_task(keep_alive())
    print("Бот запущен.")
    await dp.start_polling(bot, allowed_updates=[
        "business_connection", "business_message", "callback_query", "message",
        "my_chat_member", "chat_member"
    ])


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Бот остановлен.")
