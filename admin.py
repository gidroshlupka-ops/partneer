import asyncio
import logging
import sqlite3
import html
import random
import string
from typing import Optional, Tuple, List
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import CommandObject, Command
from aiogram.types import (
    ReplyKeyboardMarkup,
    KeyboardButton,
    BotCommand,
    ReplyKeyboardRemove,
    ChatMemberUpdated,
    BotCommandScopeDefault,
    BotCommandScopeChat,
)
from config import BOT_TOKEN, ADMIN_ID, GROUP_ID
import db

# Настройка логирования
logging.basicConfig(level=logging.INFO)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# Имя основного бота-каталога для формирования ссылок
CATALOG_BOT_USERNAME = ""

try:
    FINAL_ADMIN_ID = int(ADMIN_ID)
except Exception:
    FINAL_ADMIN_ID = 0


async def set_commands(bot: Bot):
    commands = [
        BotCommand(command="start", description="Личный кабинет и подсказки"),
        BotCommand(command="stats", description="Статистика по партнерам"),
        BotCommand(command="add_partner", description="Инвайт для нового партнера"),
    ]
    # Очищаем команды по умолчанию для всех
    await bot.set_my_commands([], scope=BotCommandScopeDefault())
    # Команды только для админа в его личном чате
    if FINAL_ADMIN_ID:
        await bot.set_my_commands(commands, scope=BotCommandScopeChat(chat_id=FINAL_ADMIN_ID))


def _generate_code(length: int = 6) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(random.choices(alphabet, k=length))


def generate_unique_short_code(conn: sqlite3.Connection) -> str:
    while True:
        code = _generate_code(6)
        exists = conn.execute(
            "SELECT 1 FROM partners WHERE short_code = ?",
            (code,),
        ).fetchone()
        if not exists:
            return code


def generate_unique_invite_payload(conn: sqlite3.Connection) -> str:
    """
    Генерирует payload вида invite_XXXXXX и гарантирует его уникальность
    в таблице pending_partners.
    """
    while True:
        suffix = _generate_code(8)
        payload = f"invite_{suffix}"
        exists = conn.execute(
            "SELECT 1 FROM pending_partners WHERE payload = ?",
            (payload,),
        ).fetchone()
        if not exists:
            return payload


def get_partner_row(conn: sqlite3.Connection, user_id: int, username: Optional[str]):
    return conn.execute(
        "SELECT * FROM partners WHERE tg_id = ? OR tag = ?",
        (user_id, username or ""),
    ).fetchone()


def compute_partner_stats(
    conn: sqlite3.Connection, short_code: str
) -> Tuple[int, int, int, List[str], List[str]]:
    """
    Возвращает:
        total_clients, bot_clients, chat_clients, all_usernames, chat_usernames
    """
    # Все клиенты партнера
    total_row = conn.execute(
        "SELECT COUNT(*) FROM users WHERE referrer_tag = ?",
        (short_code,),
    ).fetchone()
    total_clients = total_row[0] if total_row else 0

    # Клиенты, пришедшие через чат (по событиям)
    chat_row = conn.execute(
        """
        SELECT COUNT(DISTINCT e.user_id)
        FROM events e
        JOIN users u ON u.tg_id = e.user_id
        WHERE u.referrer_tag = ? AND e.event_type = 'from_chat'
        """,
        (short_code,),
    ).fetchone()
    chat_clients = chat_row[0] if chat_row else 0

    bot_clients = max(total_clients - chat_clients, 0)

    all_usernames_rows = conn.execute(
        "SELECT username FROM users WHERE referrer_tag = ?",
        (short_code,),
    ).fetchall()
    all_usernames = [r["username"] for r in all_usernames_rows]

    chat_usernames_rows = conn.execute(
        """
        SELECT DISTINCT u.username
        FROM events e
        JOIN users u ON u.tg_id = e.user_id
        WHERE u.referrer_tag = ? AND e.event_type = 'from_chat'
        """,
        (short_code,),
    ).fetchall()
    chat_usernames = [r["username"] for r in chat_usernames_rows]

    return total_clients, bot_clients, chat_clients, all_usernames, chat_usernames


# --- КЛАВИАТУРА ПАРТНЕРА ---
def get_partner_kb():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔗 Мои ссылки"), KeyboardButton(text="📊 Моя статистика")],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


# --- БЛОК НИКОЛАЯ (АДМИНА) ---

@dp.message(Command("stats"))
async def admin_stats_handler(message: types.Message, command: CommandObject):
    """
    Статистика для администратора.
    /stats            — сводка по партнерам
    /stats @username  — детали по партнеру
    """
    if message.from_user.id != FINAL_ADMIN_ID:
        return

    # Детальная статистика по одному партнеру
    if command.args:
        partner_username = command.args.replace("@", "").strip()
        if not partner_username:
            await message.answer(
                "Укажите партнера: <code>/stats @username</code>",
                parse_mode="HTML",
            )
            return

        conn = db.get_db()
        try:
            partner = conn.execute(
                "SELECT short_code, username FROM partners WHERE username = ? OR tag = ?",
                (partner_username, partner_username),
            ).fetchone()
            if not partner or not partner["short_code"]:
                await message.answer(
                    f"Партнер @{html.escape(partner_username)} не найден или для него еще не создан код приглашения.",
                    parse_mode="HTML",
                )
                return

            short_code = partner["short_code"]
            total_clients, bot_clients, chat_clients, all_usernames, chat_usernames = compute_partner_stats(
                conn, short_code
            )

            if not total_clients:
                await message.answer(
                    f"📊 У партнера @{html.escape(partner_username)} пока нет клиентов.",
                    parse_mode="HTML",
                )
                return

            clients_lines = []
            for uname in all_usernames:
                if uname.startswith("ID_"):
                    clients_lines.append(f"• {html.escape(uname)}")
                else:
                    clients_lines.append(f"• @{html.escape(uname)}")

            chat_set = set(chat_usernames)
            clients_lines_marked: List[str] = []
            for uname in all_usernames:
                base = f"@{uname}" if not uname.startswith("ID_") else uname
                if uname in chat_set:
                    clients_lines_marked.append(f"• {html.escape(base)} (чат)")
                else:
                    clients_lines_marked.append(f"• {html.escape(base)} (бот)")

            text = (
                f"📊 <b>Статистика партнера @{html.escape(partner_username)}</b>\n\n"
                f"Всего клиентов: <code>{total_clients}</code>\n"
                f"Из них через бота каталога: <code>{bot_clients}</code>\n"
                f"Из них через чат: <code>{chat_clients}</code>\n\n"
                f"<b>Клиенты:</b>\n" + "\n".join(clients_lines_marked)
            )
            await message.answer(text, parse_mode="HTML")
            return
        finally:
            conn.close()

    # Общая статистика по всем партнерам
    report_data = db.get_admin_report()

    if not report_data:
        await message.answer("📊 <b>Статистика пока пуста</b>", parse_mode="HTML")
        return

    msg_lines = ["🚀 <b>Сводный отчет по партнерам</b>", ""]

    grand_total = 0
    for row in report_data:
        partner_name, count, _ = row[0], row[1], row[2]
        grand_total += count
        name_esc = html.escape(str(partner_name or "без имени"))
        msg_lines.append(f"👤 <b>Партнер:</b> <code>@{name_esc}</code>")
        msg_lines.append(f"   Клиентов всего: <code>{count}</code>")
        msg_lines.append("")

    msg_lines.append(f"💎 <b>Всего клиентов по сети:</b> <code>{grand_total}</code>")
    msg_lines.append("")
    msg_lines.append("Для детализации используйте: <code>/stats @username</code>")

    await message.answer("\n".join(msg_lines), parse_mode="HTML")


@dp.message(Command("add_partner"))
async def add_partner_handler(message: types.Message, command: CommandObject):
    """
    Администратор создает именную инвайт‑ссылку для будущего партнера.
    """
    if message.from_user.id != FINAL_ADMIN_ID:
        return

    conn = db.get_db()
    try:
        payload = generate_unique_invite_payload(conn)
        conn.execute(
            "INSERT INTO pending_partners (payload) VALUES (?)",
            (payload,),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        await message.answer("❌ Не удалось создать инвайт, попробуйте еще раз.")
        conn.close()
        return

    try:
        me = await bot.get_me()
        admin_username = me.username
    except Exception:
        admin_username = "admin_bot"

    link = f"https://t.me/{admin_username}?start={payload}"
    link_esc = html.escape(link)
    await message.answer(
        "Инвайт для нового партнера создан.\n"
        "Отправьте эту ссылку кандидату:\n\n"
        f"<code>{link_esc}</code>",
        parse_mode="HTML",
    )

    conn.close()


# --- БЛОК ПАРТНЕРА (ОБРАБОТКА КНОПОК) ---

@dp.message(F.text == "🔗 Мои ссылки")
async def partner_links_handler(message: types.Message):
    """
    Выдает партнеру две ссылки:
    - на бота‑каталог
    - на чат
    """
    username = message.from_user.username
    if not username:
        await message.answer("Установите Username в Telegram, чтобы получать партнерские ссылки.")
        return

    conn = db.get_db()
    try:
        partner = get_partner_row(conn, message.from_user.id, username)
        if not partner:
            await message.answer("Ваш профиль партнера не найден. Обратитесь к администратору.")
            return

        short_code = partner["short_code"]
        if not short_code:
            short_code = generate_unique_short_code(conn)
            conn.execute(
                "UPDATE partners SET short_code = ? WHERE tg_id = ?",
                (short_code, message.from_user.id),
            )
            conn.commit()

        # Публичный slug для редирект-сервера:
        # при наличии username используем его (читабельный вид),
        # иначе отдаем short_code.
        public_slug = partner["username"] or short_code

        # Сокращенная ссылка на каталог через домен 
        catalog_link = f"https://"ВАШ ДОМЕН"/{public_slug}"

        # Ссылка на чат
        chat_link_text = "не удалось создать ссылку на чат, проверьте права бота в группе"
        try:
            invite = await bot.create_chat_invite_link(
                chat_id=GROUP_ID,
                name=short_code,
            )
            chat_link_text = invite.invite_link
        except Exception:
            logging.exception("Ошибка при создании инвайт-ссылки на группу")

        await message.answer(
            "<b>Ваши активные ссылки:</b>\n\n"
            f"Каталог:\n<code>{html.escape(catalog_link)}</code>\n\n"
            f"Чат:\n<code>{html.escape(chat_link_text)}</code>\n",
            parse_mode="HTML",
        )
    finally:
        conn.close()


@dp.message(F.text == "📊 Моя статистика")
async def text_stats_handler(message: types.Message):
    username = message.from_user.username
    if not username:
        await message.answer("❌ У вас не установлен Username в настройках Telegram.")
        return

    conn = db.get_db()
    try:
        partner = get_partner_row(conn, message.from_user.id, username)
        if not partner or not partner["short_code"]:
            await message.answer("Ваш профиль партнера не найден или код приглашения еще не создан.")
            return

        short_code = partner["short_code"]
        total_clients, bot_clients, chat_clients, all_usernames, chat_usernames = compute_partner_stats(
            conn, short_code
        )

        if not total_clients:
            await message.answer(
                "📊 По вашим ссылкам еще не зафиксировано клиентов.",
                parse_mode="HTML",
            )
            return

        chat_set = set(chat_usernames)
        clients_lines: List[str] = []
        for uname in all_usernames:
            base = f"@{uname}" if not uname.startswith("ID_") else uname
            if uname in chat_set:
                clients_lines.append(f"• {html.escape(base)} (чат)")
            else:
                clients_lines.append(f"• {html.escape(base)} (бот)")

        await message.answer(
            "📊 <b>Ваша партнерская статистика</b>\n\n"
            f"Клиентов всего: <code>{total_clients}</code>\n"
            f"Через бота каталога: <code>{bot_clients}</code>\n"
            f"Через чат: <code>{chat_clients}</code>\n\n"
            "<b>Клиенты:</b>\n" + "\n".join(clients_lines),
            parse_mode="HTML",
        )
    finally:
        conn.close()


# --- СТАРТ И ЛИЧНЫЙ КАБИНЕТ ---

@dp.message(Command("start"))
async def start_handler(message: types.Message, command: CommandObject):
    """Личный кабинет партнера или приветствие админа/обычного пользователя"""
    user_id = message.from_user.id
    username = message.from_user.username
    args = command.args if command else None

    # 1. Если зашел Админ
    if user_id == FINAL_ADMIN_ID:
        await message.answer(
            "<b>Режим администратора.</b>\n\n"
            "Команды:\n"
            "• <code>/add_partner</code> — инвайт для нового партнера\n"
            "• <code>/stats</code> — сводка по партнерам\n"
            "• <code>/stats @username</code> — статистика по партнеру",
            parse_mode="HTML",
            reply_markup=ReplyKeyboardRemove(),
        )
        return

    conn = db.get_db()
    try:
        # 2. Если пришли по инвайт‑ссылке вида /start invite_XXX
        if args and args.startswith("invite_"):
            if not username:
                await message.answer("Для подключения к партнерской программе установите Username в Telegram.")
            else:
                # Проверяем, не является ли он уже партнером
                existing_partner = get_partner_row(conn, user_id, username)
                if not existing_partner:
                    pending = conn.execute(
                        "SELECT id FROM pending_partners WHERE payload = ?",
                        (args,),
                    ).fetchone()
                    if pending:
                        short_code = generate_unique_short_code(conn)
                        conn.execute(
                            "INSERT OR REPLACE INTO partners (tg_id, username, tag, short_code) VALUES (?, ?, ?, ?)",
                            (user_id, username, username, short_code),
                        )
                        conn.execute(
                            "DELETE FROM pending_partners WHERE id = ?",
                            (pending["id"],),
                        )
                        conn.commit()
                        await message.answer(
                            "Вы подключены к партнерской программе.",
                            parse_mode="HTML",
                        )
                        # Уведомляем администратора о новом партнере
                        if FINAL_ADMIN_ID:
                            try:
                                await bot.send_message(
                                    chat_id=FINAL_ADMIN_ID,
                                    text=f"Новый партнер подключен: @{username} (id={user_id}).",
                                )
                            except Exception:
                                logging.exception("Не удалось отправить уведомление администратору о новом партнере")

        # 3. Проверка, является ли пользователь партнером
        partner = get_partner_row(conn, user_id, username)
    finally:
        conn.close()

    if not partner:
        await message.answer(
            "Это бот партнерской программы.\n\n"
            "Чтобы стать партнером, запросите у администратора именную инвайт‑ссылку.",
            parse_mode="HTML",
            reply_markup=ReplyKeyboardRemove(),
        )
        return

    # Кабинет партнера с нижними кнопками
    await message.answer(
        f"Здравствуйте, @{username or 'партнер'}.\n"
        f"Ниже доступны ваши ссылки и статистика.",
        reply_markup=get_partner_kb(),
    )


# --- ОБРАБОТКА ВСТУПЛЕНИЙ В ГРУППУ ---

@dp.chat_member()
async def chat_member_updated(event: ChatMemberUpdated):
    """
    Если человек вступает в группу по ссылке, созданной ботом, фиксируем его как клиента
    за конкретным партнером по name=short_code инвайта и отправляем пуш партнеру.
    """
    if event.chat.id != GROUP_ID:
        return

    old_status = event.old_chat_member.status
    new_status = event.new_chat_member.status

    # Нас интересует только новое вступление
    if old_status in ("member", "administrator", "creator") or new_status not in ("member", "restricted"):
        return

    user = event.new_chat_member.user
    if user.is_bot:
        return

    invite = event.invite_link
    if not invite or not invite.name:
        return

    short_code = invite.name

    # Регистрируем клиента (First Click хранится в db.register_client)
    await asyncio.to_thread(db.register_client, user.id, user.username or "", short_code)

    # Если клиент уже существовал без партнера и впервые пришел по партнерской ссылке через чат,
    # привязываем его к этому партнеру (referrer_tag только если было NULL).
    conn_fix = db.get_db()
    try:
        conn_fix.execute(
            "UPDATE users SET referrer_tag = COALESCE(referrer_tag, ?) WHERE tg_id = ?",
            (short_code, user.id),
        )
        conn_fix.commit()
    finally:
        conn_fix.close()

    # Фиксируем событие входа через чат для последующей статистики
    try:
        await asyncio.to_thread(db.add_event, user.id, "from_chat")
    except Exception:
        logging.exception("Не удалось записать событие from_chat")

    # Находим партнера по short_code
    conn = db.get_db()
    try:
        partner = conn.execute(
            "SELECT tg_id FROM partners WHERE short_code = ?",
            (short_code,),
        ).fetchone()
    finally:
        conn.close()

    if not partner:
        return

    partner_tg_id = partner["tg_id"]
    username_display = f"@{user.username}" if user.username else f"ID_{user.id}"
    try:
        await bot.send_message(
            chat_id=partner_tg_id,
            text=f"Клиент {username_display} вступил в чат по вашей партнерской ссылке.",
        )
    except Exception:
        logging.exception("Не удалось отправить сообщение партнеру о вступлении в группу")


async def main():
    db.init_db()
    await set_commands(bot)
    print(f"--- Бот-админка запущен! ---")
    await dp.start_polling(
        bot,
        allowed_updates=["message", "callback_query", "chat_member"],
    )


if __name__ == "__main__":
    asyncio.run(main())