import re
import asyncio
import logging
import os
import aiohttp
import sqlite3
from datetime import datetime
from threading import Thread
from flask import Flask
from aiogram import Bot, Dispatcher, types, F, BaseMiddleware
from aiogram.types import (
    InlineKeyboardMarkup, InlineKeyboardButton, FSInputFile, CopyTextButton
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
DB_PATH = "users.db"

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()

# ================= БАЗА =================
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
    # главный админ
    c.execute("""INSERT OR IGNORE INTO users (id, role, status, created_at)
                 VALUES (?, 'admin', 'approved', ?)""",
              (MAIN_ADMIN_ID, datetime.utcnow().isoformat()))
    c.execute("UPDATE users SET role='admin', status='approved' WHERE id=?", (MAIN_ADMIN_ID,))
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

init_db()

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
            elif user.username:
                upsert_user(user.id, username=user.username, first_name=user.full_name)
        return await handler(event, data)

dp.message.middleware(UsernameSaver())
dp.business_message.middleware(UsernameSaver())
dp.callback_query.middleware(UsernameSaver())

# ================= ПОДПИСКА / ДОСТУП =================
async def check_subscription(user_id: int) -> bool:
    """Проверяет обязательную подписку. True = доступ есть."""
    enabled = get_setting("sub_enabled", "0") == "1"
    if not enabled:
        return True
    chat_id = get_setting("sub_chat_id")
    if not chat_id:
        return True
    try:
        m = await bot.get_chat_member(chat_id, user_id)
        return m.status in ("member", "administrator", "creator")
    except TelegramBadRequest as e:
        logging.warning(f"getChatMember fail: {e}")
        return False
    except Exception as e:
        logging.error(f"sub check error: {e}")
        return False

async def check_source_channels(user_id: int) -> bool:
    """True = участник хотя бы одного канала-источника."""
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
    """Проверка что юзер approved + подписан. Если нет — шлёт сообщение, возвращает False."""
    u = get_user(user_id)
    if not u:
        return False
    if u["status"] == "banned":
        return False
    role = u["role"]
    # админов не проверяем
    if role == "admin":
        return True
    if u["status"] != "approved":
        # авто-доступ через каналы-источники
        if await check_source_channels(user_id):
            upsert_user(user_id, status="approved")
        else:
            return False
    # подписка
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
            logging.error(f"require_access send: {e}")
        return False
    return True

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
def build_offer_content(message: types.Message, command_text: str):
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
    nft_name_formatted = clean_link.split('/')[-1].replace('-', '').capitalize()
    user_link = f"<a href='tg://user?id={message.from_user.id}'>{message.from_user.full_name}</a>"
    final_text = t["offer"].format(hidden=ZW * 3, nft_link=nft_link, user_link=user_link,
                                   price=price_text, nft_name=nft_name_formatted)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t["btn_decline"], callback_data=f"decline:{lang}"),
        InlineKeyboardButton(text=t["btn_accept"], callback_data=f"accept:{price_text}:{lang}")
    ]])
    return lang, final_text, keyboard, price_text

async def edit_to_offer(message, bcid):
    content = build_offer_content(message, message.text)
    if not content: return False
    _, final_text, keyboard, _ = content
    try:
        await bot.edit_message_text(text=final_text, chat_id=message.chat.id,
                                    message_id=message.message_id,
                                    business_connection_id=bcid,
                                    reply_markup=keyboard, disable_web_page_preview=False)
        return True
    except Exception as e:
        logging.error(f"edit fail: {e}"); return False

async def send_new_offer(message, bcid=None):
    content = build_offer_content(message, message.text)
    if not content: return False
    _, final_text, keyboard, _ = content
    try:
        await bot.send_message(chat_id=message.chat.id, text=final_text,
                               business_connection_id=bcid,
                               reply_markup=keyboard, disable_web_page_preview=False)
        return True
    except Exception as e:
        logging.error(f"send fail: {e}"); return False

# ================= МЕНЮ =================
def main_menu_keyboard(is_admin=False):
    kb = [[InlineKeyboardButton(text="🛠 Создать оффер", callback_data="open_create")]]
    if is_admin:
        kb.append([InlineKeyboardButton(text="👑 Админ-панель", callback_data="admin_panel")])
    return InlineKeyboardMarkup(inline_keyboard=kb)

# ================= START =================
@dp.message(F.text == "/start")
async def start_command(message: types.Message):
    uid = message.from_user.id
    u = get_user(uid)

    # главный админ — всегда
    if uid == MAIN_ADMIN_ID:
        upsert_user(uid, role="admin", status="approved")
        await message.answer("👋 <b>Главный админ на месте.</b>",
                             reply_markup=main_menu_keyboard(True))
        return

    if u and u["role"] == "admin":
        await message.answer("👋 <b>Админ, привет!</b>", reply_markup=main_menu_keyboard(True))
        return

    # бан
    if u and u["status"] == "banned":
        await message.answer("🚫 Вы заблокированы.")
        return

    # авто-доступ через каналы-источники
    if await check_source_channels(uid):
        upsert_user(uid, status="approved")
        # проверяем подписку
        if not await check_subscription(uid):
            text = get_setting("sub_text", "Для доступа подпишитесь на канал.")
            await message.answer(f"🔒 <b>Требуется подписка</b>\n\n{text}",
                                 reply_markup=subscription_keyboard())
            return
        await message.answer("👋 <b>Доступ выдан (вы участник канала)!</b>",
                             reply_markup=main_menu_keyboard())
        return

    # уже approved → проверяем подписку
    if u and u["status"] == "approved":
        if not await check_subscription(uid):
            text = get_setting("sub_text", "Для доступа подпишитесь на канал.")
            await message.answer(f"🔒 <b>Требуется подписка</b>\n\n{text}",
                                 reply_markup=subscription_keyboard())
            return
        await message.answer("👋 <b>С возвращением!</b>", reply_markup=main_menu_keyboard())
        return

    # pending — уже есть заявка?
    app = get_application(uid)
    if app and app["status"] == "pending":
        await message.answer("⏳ <b>Заявка уже отправлена.</b>\nЖдите решения админа.")
        return

    # создаём заявку
    create_application(uid)
    upsert_user(uid, status="pending",
                username=message.from_user.username, first_name=message.from_user.full_name)

    admin_text = (
        f"🔔 <b>Новая заявка на доступ!</b>\n\n"
        f"👤 Имя: {message.from_user.full_name}\n"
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
            logging.error(f"send to admin {admin_id}: {e}")
    await message.answer("📨 <b>Заявка отправлена админам.</b>\nЖдите решения.")

@dp.callback_query(F.data == "check_sub")
async def check_sub_cb(callback: types.CallbackQuery):
    if await check_subscription(callback.from_user.id):
        await callback.message.edit_text("✅ <b>Подписка подтверждена!</b>")
        await callback.message.answer("Выберите действие:", reply_markup=main_menu_keyboard())
    else:
        await callback.answer("❌ Вы ещё не подписаны.", show_alert=True)

# ================= CREATE FSM =================
class CreateOffer(StatesGroup):
    choosing_lang = State()
    waiting_link = State()
    choosing_currency = State()
    waiting_amount = State()

@dp.callback_query(F.data == "open_create")
async def open_create(callback: types.CallbackQuery, state: FSMContext):
    if not await require_access(callback, callback.from_user.id):
        return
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
        await message.answer("❌ Нужна текстовая ссылка.")
        return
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
        await message.answer("❌ Нужно число.")
        return
    raw = message.text.strip().replace(",", ".")
    if not re.match(r"^\d+(\.\d+)?$", raw):
        await message.answer("❌ Введи число:")
        return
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
    await callback.message.edit_text(f"✅ Пользователь <code>{uid}</code> одобрен.")
    # всем админам уведомление
    for a in get_all_admins():
        if a == callback.from_user.id: continue
        try:
            await bot.send_message(a, f"ℹ️ Заявка <code>{uid}</code> уже одобрена админом <code>{callback.from_user.id}</code>.")
        except Exception: pass
    # юзеру
    try:
        await bot.send_message(uid, "🎉 <b>Вас приняли!</b>")
        # проверяем подписку теперь
        if not await check_subscription(uid):
            text = get_setting("sub_text", "Для доступа подпишитесь на канал.")
            await bot.send_message(uid, f"🔒 <b>Требуется подписка</b>\n\n{text}",
                                   reply_markup=subscription_keyboard())
        else:
            await bot.send_message(uid, "Выберите действие:", reply_markup=main_menu_keyboard())
    except Exception as e:
        logging.error(f"notify user {uid}: {e}")
    await callback.answer()

@dp.callback_query(F.data.startswith("reject:"))
async def reject_user(callback: types.CallbackQuery):
    if get_user_role(callback.from_user.id) != "admin":
        await callback.answer(); return
    uid = int(callback.data.split(":")[1])
    reject_user_db(uid, callback.from_user.id)
    await callback.message.edit_text(f"❌ Пользователь <code>{uid}</code> отклонён.")
    for a in get_all_admins():
        if a == callback.from_user.id: continue
        try:
            await bot.send_message(a, f"ℹ️ Заявка <code>{uid}</code> отклонена админом <code>{callback.from_user.id}</code>.")
        except Exception: pass
    try:
        await bot.send_message(uid, "❌ Вас отклонили. Можете подать заявку снова через /start.")
    except Exception: pass
    await callback.answer()

# ================= ADMIN PANEL =================
@dp.message(F.text == "/adminpanel")
async def admin_panel(message: types.Message):
    if get_user_role(message.from_user.id) != "admin": return
    text = ("👑 <b>Админ-панель</b>\n\n"
            "📋 /list_users — список участников\n"
            "📢 /broadcast — рассылка\n"
            "🔒 /sub_settings — настройки подписки\n"
            "📡 /source_channels — каналы-источники доступа\n"
            "➕ /add_admin ID|@user\n"
            "➕ /add_user ID|@user\n"
            "❌ /del ID|@user\n"
            "📥 /download_db")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👥 Список юзеров", callback_data="users:0")],
        [InlineKeyboardButton(text="📢 Рассылка", callback_data="broadcast_start")],
        [InlineKeyboardButton(text="🔒 Подписка", callback_data="sub_settings")],
        [InlineKeyboardButton(text="📡 Каналы-источники", callback_data="src_channels")],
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
    ])
    await callback.message.answer("👑 <b>Админ-панель</b>", reply_markup=kb)
    await callback.answer()

# ================= USERS LIST =================
def users_list_kb(offset):
    rows, total = get_users_page(offset, 10)
    kb = []
    for u in rows:
        label = f"{'👑' if u['role']=='admin' else '👤'} {u['first_name'] or 'no name'}"
        if u["username"]: label += f" @{u['username']}"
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
    text = (f"👤 <b>Карточка</b>\n\n"
            f"🆔 ID: <code>{uid}</code>\n"
            f"🔗 Username: @{u['username'] or 'нет'}\n"
            f"📝 Имя: {u['first_name'] or 'нет'}\n"
            f"👑 Роль: {u['role']}\n"
            f"📊 Статус: {u['status']}\n"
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
    # перерисовать карточку
    u = get_user(uid)
    if not u:
        await callback.message.edit_text("Пользователь удалён.", reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ К списку", callback_data="users:0")]]))
        return
    await user_card_cb(callback)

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
        added.append(f"<code>{t}</code> ({raw})")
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
        del_user_db(t); ok.append(f"<code>{t}</code>")
    await m.answer(("✅ Удалены:\n" + "\n".join(ok) if ok else "") +
                   ("\n\n❌ " + "\n".join(fail) if fail else ""))

@dp.message(F.text == "/download_db")
async def dl(m):
    if get_user_role(m.from_user.id) != "admin": return
    await m.answer_document(FSInputFile(DB_PATH), caption="📦 База")

@dp.callback_query(F.data == "download_db")
async def dl_cb(cb):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    await cb.message.answer_document(FSInputFile(DB_PATH), caption="📦 База")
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
    await cb.message.answer("Скинь @username канала или его ID. Бот должен быть админом в канале!")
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

# ================= SOURCE CHANNELS =================
class SrcAdd(StatesGroup):
    waiting = State()

def src_menu_kb():
    kb = []
    for ch in get_source_channels():
        kb.append([InlineKeyboardButton(text=f"❌ {ch['title'] or ch['chat_id']}",
                                        callback_data=f"src_del:{ch['chat_id']}")])
    kb.append([InlineKeyboardButton(text="➕ Добавить канал", callback_data="src_add")])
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
    await m.answer(f"✅ Добавлен: {chat.title}", reply_markup=src_menu_kb())

@dp.callback_query(F.data.startswith("src_del:"))
async def src_del_cb(cb):
    if get_user_role(cb.from_user.id) != "admin":
        await cb.answer(); return
    chat_id = cb.data.split(":", 1)[1]
    del_source_channel(chat_id)
    await cb.message.edit_reply_markup(reply_markup=src_menu_kb())
    await cb.answer("Удалён")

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

# ================= RUN =================
async def main():
    Thread(target=run_flask, daemon=True).start()
    asyncio.create_task(keep_alive())
    print("Бот запущен.")
    await dp.start_polling(bot, allowed_updates=[
        "business_connection", "business_message", "callback_query", "message"
    ])

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Бот остановлен.")
        
