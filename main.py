import re
import asyncio
import logging
import os
import aiohttp
import sqlite3
from threading import Thread
from flask import Flask
from aiogram import Bot, Dispatcher, types, F, BaseMiddleware
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, FSInputFile, CopyTextButton
from aiogram.types import TelegramObject
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

BOT_TOKEN = os.environ["BOT_TOKEN"]
RENDER_URL = "https://portals-1.onrender.com"
MAIN_ADMIN_ID = 8438026734

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()

# ---------------- БАЗА ----------------
def init_db():
    conn = sqlite3.connect('users.db')
    cursor = conn.cursor()
    cursor.execute('''CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, role TEXT)''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS usernames (username TEXT PRIMARY KEY, id INTEGER)''')
    cursor.execute("INSERT OR IGNORE INTO users (id, role) VALUES (?, ?)", (MAIN_ADMIN_ID, "admin"))
    conn.commit()
    conn.close()

def get_user_role(user_id):
    conn = sqlite3.connect('users.db')
    cursor = conn.cursor()
    cursor.execute("SELECT role FROM users WHERE id = ?", (user_id,))
    result = cursor.fetchone()
    conn.close()
    return result[0] if result else None

def add_user(user_id, role="user"):
    conn = sqlite3.connect('users.db')
    cursor = conn.cursor()
    cursor.execute("INSERT OR REPLACE INTO users (id, role) VALUES (?, ?)", (user_id, role))
    conn.commit()
    conn.close()

def del_user(user_id):
    conn = sqlite3.connect('users.db')
    cursor = conn.cursor()
    cursor.execute("DELETE FROM users WHERE id = ? AND id != ?", (user_id, MAIN_ADMIN_ID))
    conn.commit()
    conn.close()

def get_all_users():
    conn = sqlite3.connect('users.db')
    cursor = conn.cursor()
    cursor.execute("SELECT id, role FROM users")
    users = cursor.fetchall()
    conn.close()
    return users

def save_username(username: str, user_id: int):
    if not username:
        return
    conn = sqlite3.connect('users.db')
    cursor = conn.cursor()
    cursor.execute("INSERT OR REPLACE INTO usernames (username, id) VALUES (?, ?)",
                   (username.lower(), user_id))
    conn.commit()
    conn.close()

def resolve_target(raw: str):
    """'123456789' → int, '@username' → id из БД, иначе None."""
    raw = raw.strip()
    if raw.isdigit():
        return int(raw)
    if raw.startswith("@"):
        conn = sqlite3.connect('users.db')
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM usernames WHERE username = ?", (raw[1:].lower(),))
        row = cursor.fetchone()
        conn.close()
        return row[0] if row else None
    return None

init_db()

# ---------------- MIDDLEWARE (запоминает username) ----------------
class UsernameSaver(BaseMiddleware):
    async def __call__(self, handler, event: TelegramObject, data):
        user = None
        if hasattr(event, "from_user") and event.from_user:
            user = event.from_user
        elif hasattr(event, "message") and event.message and event.message.from_user:
            user = event.message.from_user
        if user and user.username:
            save_username(user.username, user.id)
        return await handler(event, data)

dp.message.middleware(UsernameSaver())
dp.business_message.middleware(UsernameSaver())
dp.callback_query.middleware(UsernameSaver())

# ---------------- FLASK / KEEP-ALIVE ----------------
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

# ---------------- ТЕКСТЫ ----------------
TEXTS = {
    "ru": {
        "offer": "<a href='{nft_link}'>{hidden}</a>\nПользователь {user_link}\nпредлагает вам {price} за подарок\n\"{nft_name}\".\n\nПредложение действует еще 24h 00m.",
        "btn_decline": "Отклонить",
        "btn_accept": "Принять",
        "accepted": "<b>Покупатель зарезервировал ваш подарок.</b>\n\n<blockquote>Средства хранятся на специальном эскроу-счете и будут зачислены на баланс после передачи подарка.\n\n<b>Для завершения сделки:</b>\n1. Передайте подарок официальному боту: {transfer_bot}\n2. Нажмите «Передать NFT» и выберите NFT.\n3. Подтвердите передачу подарка.\n\nTelegram зафиксирует транзакцию и моментально зачислит {price} на ваш аккаунт.\n\n<b>Резерв действует 24 часа.</b></blockquote>",
        "btn_transfer": "Передать NFT"
    },
    "en": {
        "offer": "<a href='{nft_link}'>{hidden}</a>\nUser {user_link}\noffers you {price} for the gift\n\"{nft_name}\".\n\nOffer valid for another 24h 00m.",
        "btn_decline": "Decline",
        "btn_accept": "Accept",
        "accepted": "<b>The buyer has reserved your gift.</b>\n\n<blockquote>Funds are held in a special escrow account and will be credited to the balance after the gift is transferred.\n\n<b>To complete the deal:</b>\n1. Transfer the gift to the official bot: {transfer_bot}\n2. Click 'Transfer NFT' and select the NFT.\n3. Confirm the transfer of the gift.\n\nTelegram will record the transaction and instantly credit {price} to your account.\n\n<b>The reservation is valid for 24 hours.</b></blockquote>",
        "btn_transfer": "Transfer NFT"
    },
    "zh": {
        "offer": "<a href='{nft_link}'>{hidden}</a>\n用户 {user_link}\n向您提供 {price} 购买礼物\n\"{nft_name}\"。\n\n报价有效期为 24小时 00分钟。",
        "btn_decline": "拒绝",
        "btn_accept": "接受",
        "accepted": "<b>买家已预订您的礼物。</b>\n\n<blockquote>资金存放在特殊的托管账户中，将在礼物转移后记入余额。\n\n<b>完成交易：</b>\n1. 将礼物转移给官方机器人：{transfer_bot}\n2. 点击“转移 NFT”并选择 NFT。\n3. 确认礼物转移。\n\nTelegram 将记录交易并立即将 {price} 记入您的账户。\n\n<b>预订有效期为 24 小时。</b></blockquote>",
        "btn_transfer": "转移 NFT"
    }
}

ZW = "\u200b"

# ---------------- /price ХЕЛПЕРЫ ----------------
def build_offer_content(message: types.Message, command_text: str):
    command = command_text.split()[0].lower()
    lang = "ru" if command == "/price" else ("en" if command == "/prace" else "zh")
    t = TEXTS[lang]

    pattern = r"^/(price|prace|proce)\s+((?:https?://)?\S+)\s+([\d\.]+)\s+(gram|stars)(?:\s+(@\w+))?$"
    match = re.match(pattern, command_text, re.IGNORECASE)
    if not match:
        return None

    _, nft_link, price_value, currency, target_user = match.groups()

    clean_link = re.sub(r"^https?://", "", nft_link, flags=re.IGNORECASE)
    nft_link = f"https://{clean_link}"

    price_text = f"{price_value} ⭐" if currency.lower() == "stars" else f"{price_value} 💎"
    nft_name_formatted = clean_link.split('/')[-1].replace('-', '').capitalize()
    user_link = f"<a href='tg://user?id={message.from_user.id}'>{message.from_user.full_name}</a>"

    final_text = t["offer"].format(
        hidden=ZW * 3, nft_link=nft_link, user_link=user_link,
        price=price_text, nft_name=nft_name_formatted
    )

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=t["btn_decline"], callback_data=f"decline:{lang}"),
            InlineKeyboardButton(text=t["btn_accept"], callback_data=f"accept:{price_text}:{lang}")
        ]
    ])
    return lang, final_text, keyboard, price_text


async def edit_to_offer(message: types.Message, business_connection_id: str) -> bool:
    content = build_offer_content(message, message.text)
    if not content:
        return False
    _, final_text, keyboard, _ = content
    try:
        await bot.edit_message_text(
            text=final_text, chat_id=message.chat.id, message_id=message.message_id,
            business_connection_id=business_connection_id, reply_markup=keyboard,
            disable_web_page_preview=False
        )
        return True
    except Exception as e:
        logging.error(f"Не удалось отредактировать команду в оффер: {e}")
        return False


async def send_with_retry(coro_func, retries=3, delay=1):
    for attempt in range(retries):
        try:
            return await coro_func()
        except Exception as e:
            logging.error(f"Попытка {attempt + 1}/{retries} не удалась: {e}")
            if attempt < retries - 1:
                await asyncio.sleep(delay)
    return None


async def send_new_offer(message: types.Message, business_connection_id: str = None) -> bool:
    content = build_offer_content(message, message.text)
    if not content:
        return False
    _, final_text, keyboard, _ = content
    result = await send_with_retry(lambda: bot.send_message(
        chat_id=message.chat.id, text=final_text,
        business_connection_id=business_connection_id,
        reply_markup=keyboard, disable_web_page_preview=False
    ))
    return result is not None

# ---------------- МЕНЮ ----------------
def main_menu_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛠 Создать оффер", callback_data="open_create")]
    ])

# ---------------- /start ----------------
@dp.message(F.text == "/start")
async def start_command(message: types.Message):
    user_id = message.from_user.id
    role = get_user_role(user_id)

    if role in ["admin", "user"]:
        await message.answer(
            "👋 <b>Добро пожаловать!</b>\n\n"
            "Здесь вы можете собрать оффер для подарка.\n"
            "Нажмите кнопку ниже, чтобы начать:",
            reply_markup=main_menu_keyboard()
        )
        return

    # Неодобренные — молча заявка админу
    admin_text = (
        f"🔔 <b>Новая заявка на доступ!</b>\n\n"
        f"👤 Имя: {message.from_user.full_name}\n"
        f"🆔 ID: <code>{user_id}</code>\n"
        f"🔗 Юзернейм: @{message.from_user.username or 'нет'}"
    )
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Принять", callback_data=f"approve:{user_id}"),
            InlineKeyboardButton(text="❌ Отклонить", callback_data=f"reject:{user_id}")
        ]
    ])
    try:
        await bot.send_message(MAIN_ADMIN_ID, admin_text, reply_markup=keyboard)
    except Exception as e:
        logging.error(f"Ошибка при отправке заявки: {e}")

# ---------------- /create FSM ----------------
class CreateOffer(StatesGroup):
    choosing_lang = State()
    waiting_link = State()
    choosing_currency = State()
    waiting_amount = State()

@dp.callback_query(F.data == "open_create")
async def open_create(callback: types.CallbackQuery, state: FSMContext):
    if get_user_role(callback.from_user.id) not in ["admin", "user"]:
        await callback.answer()
        return
    await callback.answer()
    await state.clear()
    await state.set_state(CreateOffer.choosing_lang)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🇷🇺 Русский", callback_data="create_lang:ru"),
            InlineKeyboardButton(text="🇬🇧 English", callback_data="create_lang:en"),
            InlineKeyboardButton(text="🇨🇳 中文", callback_data="create_lang:zh"),
        ]
    ])
    await callback.message.answer("🌐 <b>Шаг 1/4.</b> Выбери язык оффера:", reply_markup=keyboard)

@dp.callback_query(F.data.startswith("create_lang:"), CreateOffer.choosing_lang)
async def create_lang_chosen(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.data.split(":")[1]
    await state.update_data(lang=lang)
    await state.set_state(CreateOffer.waiting_link)
    lang_names = {"ru": "🇷🇺 Русский", "en": "🇬🇧 English", "zh": "🇨🇳 中文"}
    await callback.message.edit_text(
        f"🌐 Язык: <b>{lang_names[lang]}</b>\n\n"
        f"🔗 <b>Шаг 2/4.</b> Скинь ссылку на NFT "
        f"(можно без <code>https://</code>, например: <code>t.me/nft/PoolFloat-148876</code>):"
    )
    await callback.answer()

@dp.message(CreateOffer.waiting_link)
async def create_got_link(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("❌ Нужна текстовая ссылка. Попробуй ещё раз:")
        return
    raw = message.text.strip()
    clean_link = re.sub(r"^https?://", "", raw, flags=re.IGNORECASE)
    full_url = f"https://{clean_link}"
    await state.update_data(nft_link=full_url, clean_link=clean_link)
    await state.set_state(CreateOffer.choosing_currency)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="💎 Gram", callback_data="create_cur:gram"),
            InlineKeyboardButton(text="⭐ Stars", callback_data="create_cur:stars"),
        ]
    ])
    await message.answer(
        f"🔗 Ссылка: <code>{full_url}</code>\n\n💱 <b>Шаг 3/4.</b> Выбери валюту:",
        reply_markup=keyboard, disable_web_page_preview=True
    )

@dp.callback_query(F.data.startswith("create_cur:"), CreateOffer.choosing_currency)
async def create_cur_chosen(callback: types.CallbackQuery, state: FSMContext):
    currency = callback.data.split(":")[1]
    await state.update_data(currency=currency)
    await state.set_state(CreateOffer.waiting_amount)
    cur_label = "💎 Gram" if currency == "gram" else "⭐ Stars"
    await callback.message.edit_text(
        f"💱 Валюта: <b>{cur_label}</b>\n\n🔢 <b>Шаг 4/4.</b> Напиши количество {cur_label}:"
    )
    await callback.answer()

@dp.message(CreateOffer.waiting_amount)
async def create_got_amount(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("❌ Нужно число. Попробуй ещё раз:")
        return
    raw_amount = message.text.strip().replace(",", ".")
    if not re.match(r"^\d+(\.\d+)?$", raw_amount):
        await message.answer("❌ Введи число (например: <code>10</code> или <code>10.5</code>):")
        return

    data = await state.get_data()
    await state.clear()

    lang = data["lang"]
    nft_link = data["nft_link"]
    clean_link = data["clean_link"]
    currency = data["currency"]
    t = TEXTS[lang]
    price_text = f"{raw_amount} ⭐" if currency == "stars" else f"{raw_amount} 💎"
    nft_name_formatted = clean_link.split('/')[-1].replace('-', '').capitalize()

    offer_text = t["offer"].format(
        hidden=ZW * 3, nft_link=nft_link, user_link="{ПОЛЬЗОВАТЕЛЬ}",
        price=price_text, nft_name=nft_name_formatted
    )

    if lang == "ru":
        copy_text = (f"{nft_link}\nПользователь {{ПОЛЬЗОВАТЕЛЬ}}\n"
                     f"предлагает вам {price_text} за подарок\n\"{nft_name_formatted}\".\n\n"
                     f"Предложение действует еще 24h 00m.")
    elif lang == "en":
        copy_text = (f"{nft_link}\nUser {{USER}}\n"
                     f"offers you {price_text} for the gift\n\"{nft_name_formatted}\".\n\n"
                     f"Offer valid for another 24h 00m.")
    else:
        copy_text = (f"{nft_link}\n用户 {{USER}}\n"
                     f"向您提供 {price_text} 购买礼物\n\"{nft_name_formatted}\"。\n\n"
                     f"报价有效期为 24小时 00分钟。")

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Скопировать оффер", copy_text=CopyTextButton(text=copy_text))],
        [InlineKeyboardButton(text="🔄 Создать новый", callback_data="create_restart")]
    ])

    await message.answer(
        f"✅ <b>Готовый оффер:</b>\n\n<blockquote>{offer_text}</blockquote>\n\n"
        f"Нажми «📋 Скопировать оффер» — текст скопируется в буфер.",
        reply_markup=keyboard, disable_web_page_preview=True
    )

@dp.callback_query(F.data == "create_restart")
async def create_restart(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.delete()
    await open_create(callback, state)

# ---------------- /cancel ----------------
@dp.message(F.text == "/cancel")
async def cancel_create(message: types.Message, state: FSMContext):
    current = await state.get_state()
    if current is None:
        return
    await state.clear()
    await message.answer("❌ Создание оффера отменено.")

# ---------------- АДМИН-ПАНЕЛЬ ----------------
@dp.message(F.text == "/adminpanel")
async def admin_panel(message: types.Message):
    if get_user_role(message.from_user.id) != "admin":
        return
    text = (
        "👑 <b>Админ-панель</b>\n\n"
        "📋 <code>/list_users</code> — Список участников\n"
        "➕ <code>/add_admin ID|@username ...</code> — Назначить админами\n"
        "➕ <code>/add_user ID|@username ...</code> — Добавить пользователей\n"
        "❌ <code>/del ID|@username ...</code> — Удалить пользователей\n"
        "📥 <code>/download_db</code> — Скачать базу\n\n"
        "<i>Можно несколько через пробел.</i>"
    )
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📥 Скачать базу", callback_data="download_db")]
    ])
    await message.answer(text, reply_markup=keyboard)

@dp.message(F.text == "/list_users")
async def list_users(message: types.Message):
    if get_user_role(message.from_user.id) != "admin": return
    users = get_all_users()
    if not users: return
    text = "👥 <b>Участники:</b>\n\n"
    for u_id, role in users:
        icon = "👑" if role == "admin" else "👤"
        text += f"{icon} <code>{u_id}</code> — {role}\n"
    await message.answer(text)

# ---------------- МАССОВОЕ ДОБАВЛЕНИЕ / УДАЛЕНИЕ ----------------
async def process_add(message: types.Message, args: list, role: str):
    if get_user_role(message.from_user.id) != "admin":
        return
    if not args:
        await message.answer(
            f"❌ Формат: <code>/{'add_admin' if role == 'admin' else 'add_user'} "
            f"123456789 @username ...</code>"
        )
        return

    added, failed = [], []
    for raw in args:
        target_id = resolve_target(raw)
        if target_id is None:
            failed.append(f"{raw} (не найден)")
            continue
        add_user(target_id, role)
        added.append(f"<code>{target_id}</code> ({raw})")
        try:
            if role == "admin":
                await bot.send_message(
                    target_id,
                    "👑 <b>Вам выданы права администратора!</b>\n\nВыберите действие:",
                    reply_markup=main_menu_keyboard()
                )
            else:
                await bot.send_message(
                    target_id,
                    "🎉 <b>Вас приняли!</b>\n\nТеперь вам доступен конструктор офферов."
                )
                await bot.send_message(
                    target_id, "Выберите действие:",
                    reply_markup=main_menu_keyboard()
                )
        except Exception as e:
            logging.error(f"Не удалось уведомить {target_id}: {e}")

    report = ""
    if added:
        report += f"✅ <b>Добавлены ({len(added)}):</b>\n" + "\n".join(added) + "\n\n"
    if failed:
        report += f"❌ <b>Не найдены ({len(failed)}):</b>\n" + "\n".join(failed)
    await message.answer(report or "⚠️ Никого не добавлено.")

@dp.message(F.text.startswith("/add_user"))
async def add_user_cmd(message: types.Message):
    await process_add(message, message.text.split()[1:], "user")

@dp.message(F.text.startswith("/add_admin"))
async def add_admin_cmd(message: types.Message):
    await process_add(message, message.text.split()[1:], "admin")

@dp.message(F.text.startswith("/del"))
async def del_user_cmd(message: types.Message):
    if get_user_role(message.from_user.id) != "admin":
        return
    args = message.text.split()[1:]
    if not args:
        await message.answer("❌ Формат: <code>/del 123456789 @username</code>")
        return

    deleted, failed = [], []
    for raw in args:
        target_id = resolve_target(raw)
        if target_id is None:
            failed.append(f"{raw} (не найден)")
            continue
        if target_id == MAIN_ADMIN_ID:
            failed.append(f"{raw} (главный админ)")
            continue
        del_user(target_id)
        deleted.append(f"<code>{target_id}</code> ({raw})")

    report = ""
    if deleted:
        report += f"✅ <b>Удалены ({len(deleted)}):</b>\n" + "\n".join(deleted) + "\n\n"
    if failed:
        report += f"❌ <b>Не удалены ({len(failed)}):</b>\n" + "\n".join(failed)
    await message.answer(report or "⚠️ Никого не удалено.")

@dp.message(F.text == "/download_db")
async def download_db_cmd(message: types.Message):
    if get_user_role(message.from_user.id) != "admin": return
    try:
        await message.answer_document(FSInputFile("users.db"), caption="📦 База данных")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}")

@dp.callback_query(F.data == "download_db")
async def download_db_callback(callback: types.CallbackQuery):
    if get_user_role(callback.from_user.id) != "admin":
        await callback.answer(); return
    try:
        await callback.message.answer_document(FSInputFile("users.db"), caption="📦 База данных")
    except Exception as e:
        await callback.message.answer(f"❌ Ошибка: {e}")
    await callback.answer()

# ---------------- APPROVE / REJECT ----------------
@dp.callback_query(F.data.startswith("approve:"))
async def approve_user(callback: types.CallbackQuery):
    if get_user_role(callback.from_user.id) != "admin": return
    user_id = int(callback.data.split(":")[1])
    add_user(user_id, "user")
    await callback.message.edit_text(f"✅ Пользователь <code>{user_id}</code> одобрен.")
    try:
        await bot.send_message(
            user_id,
            "🎉 <b>Вас приняли!</b>\n\nТеперь вам доступен конструктор офферов."
        )
        await bot.send_message(
            user_id,
            "Выберите действие:",
            reply_markup=main_menu_keyboard()
        )
    except Exception as e:
        logging.error(f"Не удалось уведомить {user_id}: {e}")
    await callback.answer()

@dp.callback_query(F.data.startswith("reject:"))
async def reject_user(callback: types.CallbackQuery):
    if get_user_role(callback.from_user.id) != "admin": return
    user_id = int(callback.data.split(":")[1])
    await callback.message.edit_text(f"❌ Пользователь <code>{user_id}</code> отклонен.")
    await callback.answer()

# ---------------- /price (бизнес-чаты) ----------------
@dp.business_message(F.text.regexp(r"^/(price|prace|proce)\s+"))
async def handle_business_price(message: types.Message):
    if not message.business_connection_id: return
    if get_user_role(message.from_user.id) not in ["admin", "user"]: return
    edited = await edit_to_offer(message, message.business_connection_id)
    if edited: return
    sent = await send_new_offer(message, message.business_connection_id)
    if sent:
        try:
            await bot.delete_business_messages(
                business_connection_id=message.business_connection_id,
                message_ids=[message.message_id]
            )
        except Exception as e:
            logging.error(f"Не удалось удалить команду: {e}")

@dp.message(F.text.regexp(r"^/(price|prace|proce)\s+"))
async def price_wrong_chat(message: types.Message):
    if get_user_role(message.from_user.id) not in ["admin", "user"]: return
    await message.reply(
        "⚠️ Команда /price работает только в <b>автоматизации чатов</b> (бизнес-подключение)."
    )

# ---------------- ACCEPT / DECLINE ----------------
@dp.callback_query(F.data.startswith("accept:"))
async def accept_offer(callback: types.CallbackQuery):
    await callback.answer()
    try:
        parts = callback.data.split(":")
        price_str, lang = parts[1], parts[2]
        t = TEXTS[lang]
        gift_link = "tg://send_gift?to=portalNftReplayer"
        new_text = t["accepted"].format(transfer_bot="@portals_nftbot", price=price_str)
        new_keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=t["btn_transfer"], url=gift_link)]
        ])
        if callback.message.business_connection_id:
            await bot.edit_message_text(
                text=new_text, chat_id=callback.message.chat.id,
                message_id=callback.message.message_id,
                reply_markup=new_keyboard,
                business_connection_id=callback.message.business_connection_id
            )
        else:
            await bot.edit_message_text(
                text=new_text, chat_id=callback.message.chat.id,
                message_id=callback.message.message_id, reply_markup=new_keyboard
            )
    except Exception as e:
        logging.error(f"Ошибка в кнопке: {e}")

@dp.callback_query(F.data.startswith("decline:"))
async def decline_offer(callback: types.CallbackQuery):
    lang = callback.data.split(":")[1]
    msg = ("Вы отклонили предложение." if lang == "ru"
           else ("You have declined the offer." if lang == "en" else "您已拒绝该报价。"))
    await callback.answer(msg, show_alert=True)

# ---------------- ЗАПУСК ----------------
async def main():
    Thread(target=run_flask, daemon=True).start()
    asyncio.create_task(keep_alive())
    print("Бот запущен.")
    await dp.start_polling(
        bot,
        allowed_updates=["business_connection", "business_message", "callback_query", "message"]
    )

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Бот остановлен.")
