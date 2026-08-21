import asyncio
import logging
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import (
    Message,
    CallbackQuery,
    FSInputFile,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InputMediaPhoto,
    MenuButtonDefault
)
from aiogram.filters import StateFilter, Command, CommandObject
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Update
from aiogram import BaseMiddleware

from rsq import token
from config import BOT_TOKEN as ADMIN_BOT_TOKEN
from data import perfumes
from db import init_db, toggle_favorite, get_user_favorites, is_favorite, register_client

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / "cache"
CACHE_DIR.mkdir(exist_ok=True)

ITEMS_PER_PAGE = 5
bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()

# Middleware для логирования ошибок
class ErrorLoggingMiddleware(BaseMiddleware):
    async def __call__(self, handler, event: Update, data):
        try:
            return await handler(event, data)
        except Exception as e:
            logger.error(f"Ошибка в обработчике: {e}", exc_info=True)
            raise

dp.message.middleware(ErrorLoggingMiddleware())
dp.callback_query.middleware(ErrorLoggingMiddleware())

class SearchState(StatesGroup):
    waiting_query = State()
    waiting_note = State()
    waiting_brand = State()
    browsing = State()

async def resize_photo(photo_path: str, max_size: tuple = (1000, 1000), 
                      border_radius: int = 20, shadow_offset: int = 5) -> FSInputFile:
    """
    Создает фото со стильной рамкой как на примере
    max_size: (ширина, высота) в пикселях
    border_radius: радиус скругления углов
    shadow_offset: смещение тени
    """
    full_path = BASE_DIR / photo_path
    photo_name = Path(photo_path).stem
    cache_path = CACHE_DIR / f"{photo_name}_{max_size[0]}.jpg"

    if cache_path.exists():
        return FSInputFile(cache_path)
    
    with Image.open(full_path) as img:
        if img.mode in ('RGBA', 'LA', 'P'):
            background = Image.new('RGB', img.size, (255, 255, 255))
            if img.mode == 'RGBA':
                background.paste(img, mask=img.split()[3])
            else:
                background.paste(img)
            img = background
        
        original_width, original_height = img.size
        ratio = min(max_size[0] / original_width, max_size[1] / original_height)
        new_width = int(original_width * ratio)
        new_height = int(original_height * ratio)
        
        img = img.resize((new_width, new_height), Image.Resampling.LANCZOS)
        
        mask = Image.new('L', (new_width, new_height), 0)
        draw = ImageDraw.Draw(mask)
        
        draw.rounded_rectangle(
            [(0, 0), (new_width, new_height)],
            radius=border_radius,
            fill=255
        )
        
        img.putalpha(mask)
        
        shadow_size = (new_width + shadow_offset * 2, new_height + shadow_offset * 2)
        shadow_img = Image.new('RGBA', shadow_size, (0, 0, 0, 0))
        shadow_draw = ImageDraw.Draw(shadow_img)
        
        shadow_draw.rounded_rectangle(
            [(shadow_offset, shadow_offset), 
             (new_width + shadow_offset, new_height + shadow_offset)],
            radius=border_radius,
            fill=(50, 50, 50, 150)
        )
        
        shadow_img = shadow_img.filter(ImageFilter.GaussianBlur(radius=3))
        
        final_img = Image.new('RGBA', shadow_size, (255, 255, 255, 0))
        final_img.paste(shadow_img, (0, 0), shadow_img)
        
        main_img_position = (
            (shadow_size[0] - new_width) // 2,
            (shadow_size[1] - new_height) // 2
        )
        final_img.paste(img, main_img_position, img)
        
        temp_path = f"temp_{photo_path.split('/')[-1]}"
        final_img.save(temp_path, "PNG", quality=95, optimize=True)
        
        return FSInputFile(temp_path)

def order_keyboard(source: str, index: int):
    kb = InlineKeyboardBuilder()
    kb.button(
        text="📱 Сделать заказ",
        callback_data="order_info"
    )
    kb.button(
        text="⬅️ Назад",
        callback_data=f"order_back:{source}:{index}"
    )
    kb.adjust(1)
    return kb.as_markup()

@dp.callback_query(F.data.startswith("order_back:"))
async def order_back(callback: CallbackQuery, state: FSMContext):
    _, source, index = callback.data.split(":")
    index = int(index)
    
    data = await state.get_data()
    old_photo_id = data.get("order_photo_id")
    if old_photo_id:
        try:
            await callback.bot.delete_message(
                chat_id=callback.message.chat.id,
                message_id=old_photo_id
            )
        except:
            pass
        await state.update_data(order_photo_id=None)
    
    try:
        await callback.message.delete()
    except:
        pass

    original_card_id = data.get("original_card_id")
    
    if source == "catalog":
        perfume = perfumes[index]
        markup = catalog_card_keyboard(index, callback.from_user.id)
        
        framed_photo = await resize_photo(perfume["photo"], 
                                         border_radius=20, 
                                         shadow_offset=4)
        
        caption = (
            f"<b>{perfume['name']}</b>\n"
            f"Пол: {perfume['category']}\n"
            f"Объём: {perfume['volume']}\n"
        )
        
        if original_card_id:
            try:
                await callback.bot.edit_message_media(
                    chat_id=callback.message.chat.id,
                    message_id=original_card_id,
                    media=InputMediaPhoto(
                        media=framed_photo,
                        caption=caption,
                        parse_mode="HTML"
                    ),
                    reply_markup=markup
                )
            except TelegramBadRequest as e:
                if "message is not modified" in str(e):
                    pass
                else:
                    await callback.message.answer_photo(
                        photo=framed_photo, caption=caption, reply_markup=markup, parse_mode="HTML"
                    )
            except Exception:
                await callback.message.answer_photo(
                    photo=framed_photo, caption=caption, reply_markup=markup, parse_mode="HTML"
                )
        else:
            await callback.message.answer_photo(
                photo=framed_photo, caption=caption, reply_markup=markup, parse_mode="HTML"
            )
        
    elif source == "category":
        items = data.get("cat_items", [])
        perfume = items[index]
        prefix = data.get("back_prefix", "gender")
        
        categories = []
        category2 = perfume.get("category2", [])
        if isinstance(category2, str):
            categories = [category2]
        elif isinstance(category2, list):
            categories = category2
        else:
            categories = [perfume.get("category", "не указано")]
        
        categories_text = ", ".join(categories) if isinstance(categories, list) else str(categories)
        caption = (
            f"<b>{perfume['name']}</b>\n"
            f"Пол: {categories_text}\n"
            f"Объём: {perfume.get('volume', 'не указано')}"
        )
        
        markup = category_card_keyboard(index, len(items), prefix, perfume, callback.from_user.id)
        
        framed_photo = await resize_photo(
            perfume["photo"], 
            max_size=(800, 800), 
            border_radius=20, 
            shadow_offset=8
        )
        
        if original_card_id:
            try:
                await callback.bot.edit_message_media(
                    chat_id=callback.message.chat.id,
                    message_id=original_card_id,
                    media=InputMediaPhoto(
                        media=framed_photo,
                        caption=caption,
                        parse_mode="HTML"
                    ),
                    reply_markup=markup
                )
            except TelegramBadRequest as e:
                if "message is not modified" in str(e):
                    pass
                else:
                    await callback.message.answer_photo(
                        photo=framed_photo, caption=caption, reply_markup=markup, parse_mode="HTML"
                    )
            except Exception:
                await callback.message.answer_photo(
                    photo=framed_photo, caption=caption, reply_markup=markup, parse_mode="HTML"
                )
        else:
            await callback.message.answer_photo(
                photo=framed_photo, caption=caption, reply_markup=markup, parse_mode="HTML"
            )
        
    elif source == "search":
        results = data.get("search_results", [])
        perfume = results[index]
        
        caption = (
            f"<b>{perfume['name']}</b>\n"
            f"Пол: {perfume.get('category', 'не указано')}\n"
            f"Объём: {perfume.get('volume', 'не указано')}"
        )
        
        markup = search_card_keyboard(index, len(results), callback.from_user.id, perfume)
        
        framed_photo = await resize_photo(perfume["photo"], 
                                         max_size=(800, 800), 
                                         border_radius=20, 
                                         shadow_offset=8)
        
        if original_card_id:
            try:
                await callback.bot.edit_message_media(
                    chat_id=callback.message.chat.id,
                    message_id=original_card_id,
                    media=InputMediaPhoto(
                        media=framed_photo,
                        caption=caption,
                        parse_mode="HTML"
                    ),
                    reply_markup=markup
                )
            except TelegramBadRequest as e:
                if "message is not modified" in str(e):
                    pass
                else:
                    await callback.message.answer_photo(
                        photo=framed_photo, caption=caption, reply_markup=markup, parse_mode="HTML"
                    )
            except Exception:
                await callback.message.answer_photo(
                    photo=framed_photo, caption=caption, reply_markup=markup, parse_mode="HTML"
                )
        else:
            await callback.message.answer_photo(
                photo=framed_photo, caption=caption, reply_markup=markup, parse_mode="HTML"
            )
    
    else:
        await callback.answer("Ошибка возврата")
        return
    
    await callback.answer()

@dp.callback_query(F.data == "order_info")
async def order_info(callback: CallbackQuery):
    kb = InlineKeyboardBuilder()
    kb.button(
        text="⬅️ Назад",
        callback_data="order_back_to_description"
    )
    kb.adjust(1)

    await callback.message.answer(
        """<u>Для оформления заказа обратитесь к человеку</u> который <b>пригласил Вас в чат</b> -  https://t.me/

Или напишите Нашим администраторам

 - @
 - @

Арома гороскоп в подарок каждому участнику чата по запросу.

<b>🎁 При покупке двух и более ароматов подарок.</b> Расчет натальной карты и <u>ответы на 5 ключевых вопросов</u>
https://t.me
пишите <b>'хочу разбор'</b>

Наша компания международная и охватывает почти все страны мира. Офисы компании присутствуют в большинстве городов России и во всех странах СНГ. Доставка от компании возможна почти по всей России (уточняйте у администраторов). По Москве, Санкт-Петербургу и другим крупным городам России возможна курьерская доставка день в день.""",
        reply_markup=kb.as_markup(),
        parse_mode="HTML"
    )

    await callback.answer()

@dp.callback_query(F.data == "order_back_to_description")
async def order_back_to_description(callback: CallbackQuery):
    try:
        await callback.message.delete()
    except:
        pass

    await callback.answer()

@dp.callback_query(F.data.startswith("back_to_search_"))
async def back_to_search(callback: CallbackQuery, state: FSMContext):
    try:
        index = int(callback.data.replace("back_to_search_", ""))
    except ValueError:
        await callback.answer("Ошибка в данных")
        return
    
    data = await state.get_data()
    results = data.get("search_results", [])
    
    if not results or index >= len(results):
        await callback.answer("Результаты поиска не найдены")
        return
    
    await state.update_data(search_index=index)
    perfume = results[index]
    
    framed_photo = await resize_photo(perfume["photo"], 
                                     max_size=(800, 800), 
                                     border_radius=20, 
                                     shadow_offset=8)
    
    search_type = data.get("search_type", "поиска")
    caption = (
        f"<b>{perfume['name']}</b>\n"
        f"Пол: {perfume.get('category', 'не указано')}\n"
        f"Объём: {perfume.get('volume', 'не указано')}\n"
    )
    
    if search_type == "":
        caption += f"<i>Найдено по бренду: {data.get('search_query', '')}</i>"
    
    try:
        await callback.message.edit_media(
            media=InputMediaPhoto(
                media=framed_photo,
                caption=caption,
                parse_mode="HTML"
            ),
            reply_markup=search_card_keyboard(index, len(results), callback.from_user.id, perfume)
        )
    except:
        await callback.message.answer_photo(
            photo=framed_photo,
            caption=caption,
            reply_markup=search_card_keyboard(index, len(results), callback.from_user.id, perfume),
            parse_mode="HTML"
        )
    
    await callback.answer()

@dp.callback_query(F.data.startswith("back_to_category_"))
async def back_to_category(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split("_")
    
    if len(parts) < 5:
        await callback.answer("Ошибка в данных")
        return
    
    category_type = parts[3]
    category_index = int(parts[4])
    
    data = await state.get_data()
    items = data.get("cat_items", [])
    
    if not items or category_index >= len(items):
        await callback.answer("Категория не найдена")
        return
    
    perfume = items[category_index]
    
    await state.update_data(cat_index=category_index)
    
    categories = []
    category2 = perfume.get("category2", [])
    
    if isinstance(category2, str):
        categories = [category2]
    elif isinstance(category2, list):
        categories = category2
    elif not category2:
        categories = [perfume.get("category", "не указано")]
    
    if isinstance(categories, list) and len(categories) > 0:
        categories_text = ", ".join(categories)
    else:
        categories_text = str(categories)
    
    caption = (
        f"<b>{perfume['name']}</b>\n"
        f"Пол: {categories_text}\n"
        f"Объём: {perfume.get('volume', 'не указано')}"
    )
    
    framed_photo = await resize_photo(
        perfume["photo"], 
        max_size=(800, 800), 
        border_radius=20, 
        shadow_offset=8
    )
    
    try:
        await callback.message.edit_media(
            media=InputMediaPhoto(
                media=framed_photo,
                caption=caption,
                parse_mode="HTML"
            ),
            reply_markup=category_card_keyboard(category_index, len(items), category_type, perfume, callback.from_user.id)
        )
    except:
        await callback.message.answer_photo(
            photo=framed_photo,
            caption=caption,
            reply_markup=category_card_keyboard(category_index, len(items), category_type, perfume, callback.from_user.id),
            parse_mode="HTML"
        )
    
    await callback.answer()
    
def main_menu_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text="📦 Посмотреть весь каталог")
            ],
            [
                KeyboardButton(text="📂 Категории"),
                KeyboardButton(text="🔍 Поиск")
            ],
            [
                KeyboardButton(text="⭐ Избранное"),
            ],
        ],
        resize_keyboard=True,
        input_field_placeholder="Выберите действие"
    )

def favorite_button(telegram_id: int, perfume_id: int, source: str, index: int):
    if is_favorite(telegram_id, perfume_id):
        return (
            "❌ Удалить из избранного",
            f"fav_remove:{perfume_id}:{source}:{index}"
        )
    else:
        return (
            "⭐ Добавить в избранное",
            f"fav_add:{perfume_id}:{source}:{index}"
        )

def categories_keyboard():
    kb = InlineKeyboardBuilder()

    kb.button(text="👩 Для неё", callback_data="cat_gender_women")
    kb.button(text="👨 Для него", callback_data="cat_gender_men")
    kb.button(text="⚧ Унисекс", callback_data="cat_gender_unisex")

    kb.button(text="✨ Нишевые", callback_data="cat_scent_niche")
    kb.button(text="🌸 Цветочные", callback_data="cat_scent_floral")
    kb.button(text="🍋 Цитрусовые", callback_data="cat_scent_citrus")
    kb.button(text="🌳 Древесные", callback_data="cat_scent_woody")
    kb.button(text="🔥 Восточные", callback_data="cat_scent_oriental")
    kb.button(text="🍓 Фруктовые", callback_data="cat_scent_fruity")

    kb.adjust(2, 1, 1, 2, 2)
    return kb.as_markup()

def favorites_keyboard(index: int, total: int, uid: int):
    user_favs = get_user_favorites(uid)
    items = [p for p in perfumes if p["id"] in user_favs]
    perfume = items[index]

    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️", callback_data=f"fav_prev_{index}")
    kb.button(text=f"{index+1}/{total}", callback_data="noop")
    kb.button(text="➡️", callback_data=f"fav_next_{index}")
    kb.button(text="❌ Удалить", callback_data=f"fav_remove:{perfume['id']}:favorites:{index}")
    kb.adjust(3, 1)

    return kb.as_markup()

@dp.callback_query(F.data.regexp(r"^fav_(prev|next)_\d+$"))
async def fav_navigation(callback: CallbackQuery):
    uid = callback.from_user.id
    action, index = callback.data.split("_")[1:]
    index = int(index)

    user_favs = get_user_favorites(uid)
    items = [p for p in perfumes if p["id"] in user_favs]

    if not items:
        await callback.answer()
        return

    if action == "next" and index < len(items) - 1:
        index += 1
    elif action == "prev" and index > 0:
        index -= 1

    perfume = items[index]

    framed_photo = await resize_photo(perfume["photo"])

    caption = (
        f"<b>{perfume['name']}</b>\n"
        f"Пол: {perfume.get('category','не указано')}\n"
        f"Объём: {perfume.get('volume','не указано')}"
    )

    try:
        await callback.message.edit_media(
            media=InputMediaPhoto(
                media=framed_photo,
                caption=caption,
                parse_mode="HTML"
            ),
            reply_markup=favorites_keyboard(index, len(items), uid)
        )
    except TelegramBadRequest:
        await callback.message.answer_photo(
            photo=framed_photo,
            caption=caption,
            reply_markup=favorites_keyboard(index, len(items), uid),
            parse_mode="HTML"
        )

    await callback.answer()

@dp.message(F.text == "⭐ Избранное")
async def show_favorites(message: Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    fav_ids = list(get_user_favorites(uid))

    if not fav_ids:
        await message.answer("😔 У вас пока нет избранных ароматов")
        return

    index = 0
    perfume = next(p for p in perfumes if p["id"] == fav_ids[index])

    framed_photo = await resize_photo(perfume["photo"])
    caption = (
        f"<b>{perfume['name']}</b>\n"
        f"Пол: {perfume['category']}\n"
        f"Объём: {perfume['volume']}"
    )

    await message.answer_photo(
        photo=framed_photo,
        caption=caption,
        reply_markup=favorites_keyboard(index, len(fav_ids), uid),
        parse_mode="HTML"
    )

@dp.callback_query(F.data.startswith("fav_add:"))
async def fav_add(callback: CallbackQuery, state: FSMContext):
    _, perfume_id, source, index = callback.data.split(":")
    perfume_id = int(perfume_id)
    index = int(index)
    uid = callback.from_user.id

    toggle_favorite(uid, perfume_id)

    await update_fav_keyboard(callback, state, source, index, uid)
    await callback.answer("⭐ Добавлено в избранное")

@dp.callback_query(F.data.startswith("fav_remove:"))
async def fav_remove(callback: CallbackQuery, state: FSMContext):
    _, perfume_id, source, index = callback.data.split(":")
    perfume_id = int(perfume_id)
    index = int(index)
    uid = callback.from_user.id

    toggle_favorite(uid, perfume_id)

    if source == "favorites":
        user_favs = get_user_favorites(uid)
        items = [p for p in perfumes if p["id"] in user_favs]

        if not items:
            await callback.message.delete()
            await callback.message.answer(
                "😔 У вас больше нет избранных ароматов"
            )
            await callback.answer("Избранное пусто")
            return

        index = min(index, len(items) - 1)
        perfume = items[index]

        framed_photo = await resize_photo(perfume["photo"])

        await callback.message.edit_media(
            media=InputMediaPhoto(
                media=framed_photo,
                caption=f"<b>{perfume['name']}</b>",
                parse_mode="HTML"
            ),
            reply_markup=favorites_keyboard(index, len(items), uid)
        )

        await callback.answer("❌ Удалено из избранного")
        return

    await update_fav_keyboard(callback, state, source, index, uid)
    await callback.answer("❌ Удалено из избранного")

async def safe_edit_text(message, text, reply_markup):
    try:
        await message.edit_text(
            text,
            reply_markup=reply_markup,
            parse_mode="HTML"
        )
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            raise

async def update_fav_keyboard(callback, state: FSMContext, source, index, uid):
    if source == "catalog":
        markup = catalog_card_keyboard(index, uid)

    elif source == "category":
        data = await state.get_data()
        items = data.get("cat_items", [])
        prefix = data.get("back_prefix", "gender")

        markup = category_card_keyboard(
            index,
            len(items),
            prefix,
            items[index],
            uid
        )

    elif source == "search":
        data = await state.get_data()
        results = data.get("search_results", [])

        markup = search_card_keyboard(
            index,
            len(results),
            uid,
            results[index]
        )

    else:
        return

    await callback.message.edit_reply_markup(reply_markup=markup)

@dp.message(F.text == "📦 Посмотреть весь каталог")
async def catalog_start(message: Message, state: FSMContext):
    await state.clear()
    perfume = perfumes[0]

    framed_photo = await resize_photo(perfume["photo"], 
                                     border_radius=20, 
                                     shadow_offset=4)
    
    caption = (
        f"<b>{perfume['name']}</b>\n"
        f"Пол: {perfume['category']}\n"  
        f"Объём: {perfume['volume']}\n"  
    )

    await message.answer_photo(
        photo=framed_photo,
        caption=caption,
        reply_markup=catalog_card_keyboard(0, message.from_user.id),
        parse_mode="HTML"
    )

def back_keyboard():
    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️ Назад", callback_data="back")
    return kb.as_markup()

def search_perfumes(query: str):
    query = query.lower()
    results = []

    for p in perfumes:
        fields = []
        fields.append(p.get("name", ""))
        fields.append(p.get("brand2", ""))
        fields.append(p.get("brand", ""))
        
        scent = p.get("scent_category", [])
        if isinstance(scent, list):
            fields.extend(scent)
        elif isinstance(scent, str):
            fields.append(scent)

        if any(query in str(field).lower() for field in fields):
            results.append(p)

    return results

def search_card_keyboard(index: int, total: int, telegram_id: int, perfume):
    fav_text, fav_cb = favorite_button(telegram_id, perfume["id"], source="search", index=index)

    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️", callback_data=f"search_prev_{index}")
    kb.button(text=f"{index+1}/{total}", callback_data="noop")
    kb.button(text="➡️", callback_data=f"search_next_{index}")

    kb.button(
        text="ℹ️ Подробнее",
        callback_data=f"search_open_{index}"
    )
    kb.button(text=fav_text, callback_data=fav_cb)

    kb.adjust(3, 1, 1)
    return kb.as_markup()


@dp.message(Command("start"))
async def start(message: Message, command: CommandObject, state: FSMContext):
    # --- ЛОГИКА ПАРТНЕРКИ (регистрация клиента + пуш через админ-бота) ---
    ref_tag = command.args if command else None
    client_info = await asyncio.to_thread(
        register_client,
        message.from_user.id,
        message.from_user.username or "",
        ref_tag,
    )

    # Если это новый клиент и есть прикрепленный партнер — шлем пуш через админ-бота
    if client_info and client_info.get("is_new") and client_info.get("partner_tg_id"):
        partner_tg_id = client_info["partner_tg_id"]
        username_display = (
            f"@{message.from_user.username}"
            if message.from_user.username
            else f"ID_{message.from_user.id}"
        )
        admin_bot = Bot(
            token=ADMIN_BOT_TOKEN,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        try:
            await admin_bot.send_message(
                chat_id=partner_tg_id,
                text=f"🎉 По вашей ссылке перешел новый клиент: {username_display}",
            )
        except Exception:
            logger.exception("Не удалось отправить уведомление партнеру через админ-бота")
        finally:
            await admin_bot.session.close()
    # -----------------------------------------------

    await state.clear()
    text = """🌸 <b>Добро пожаловать в мир изысканных ароматов!</b> 🌸
Вы любите качественный парфюм, но не готовы переплачивать? У Нас — идеальное решение: премиальные ароматы, но по приятной цене. А также нишевая линейка ароматов от известного бренда.

<b>Почему Наши ароматы — Ваш лучший выбор?</b>
Ароматы созданы известными парфюмерами по мотивам известных брендов. Тот же характер, те же ноты, тот же шарм.

<b>Качественный состав</b> — используем проверенные парфюмерные компоненты, безопасные и стойкие.
Имеются все сертификаты качества и "честный знак".

<b>Отличная стойкость</b> — ароматы держат положенное время и более, не теряя глубины и шлейфа.

<b>Доступная цена!</b> Мы отказались от дорогостоящей коммерческой рекламы, для того чтобы Вы могли экономить до 90 % по сравнению с ценами на люксовые бренды.
<b>Отличный шанс обрести роскошный парфюм без переплат!</b>

Ниже для Вас доступен просмотр всего каталога - более 50ти ароматов; категории ароматов и поиск по совпадению слов."""

    await message.answer(
        text,
        reply_markup=main_menu_keyboard(),
        parse_mode="HTML"
    )

@dp.callback_query(F.data == "back_to_start")
async def back_to_start(callback: CallbackQuery):
    text = """🌸 <b>Добро пожаловать в мир изысканных ароматов!</b> 🌸
Вы любите качественный парфюм, но не готовы переплачивать? У Нас — идеальное решение: премиальные ароматы, но по приятной цене. А также нишевая линейка ароматов от известного бренда.

<b>Почему Наши ароматы — Ваш лучший выбор?</b>
Ароматы созданы известными парфюмерами по мотивам известных брендов. Тот же характер, те же ноты, тот же шарм.

<b>Качественный состав</b> — используем проверенные парфюмерные компоненты, безопасные и стойкие.
Имеются все сертификаты качества и "честный знак".

<b>Отличная стойкость</b> — ароматы держат положенное время и более, не теряя глубины и шлейфа.

<b>Доступная цена!</b> Мы отказались от дорогостоящей коммерческой рекламы, для того чтобы Вы могли  экономить до 90 % по сравнению с ценами на люксовые бренды.
<b>Отличный шанс обрести роскошный парфюм без переплат!</b>

Ниже для Вас доступен просмотр всего каталога - более 50ти ароматов; категории ароматов и поиск по совпадению слов."""
    
    await callback.message.answer(
        text,
        reply_markup=main_menu_keyboard(),
        parse_mode="HTML"
    )
    await callback.answer()

@dp.message(Command("catalog"))
async def catalog_command(message: Message, state: FSMContext):
    await state.clear()
    kb = InlineKeyboardBuilder()
    for p in perfumes:
        kb.button(text=p["name"], callback_data=f"perf_{p['id']}")
    kb.adjust(1)

    await message.answer(
        "📦 <b>Весь каталог:</b>",
        reply_markup=kb.as_markup(),
        parse_mode="HTML"
    )

@dp.message(Command("categories"))
async def show_categories_command(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "📂 В данном разделе Вы сможете выбрать нужную категорию ароматов:",
        reply_markup=categories_keyboard()
    )

@dp.callback_query(F.data.startswith("cat_gender_"))
async def show_gender_category_handler(callback: CallbackQuery, state: FSMContext):
    await state.set_data({})
    gender_type = callback.data.replace("cat_gender_", "")
    
    gender_map = {
        "women": "для неё",
        "men": "для него", 
        "unisex": "унисекс"
    }
    
    target_gender = gender_map.get(gender_type)
    if not target_gender:
        await callback.answer("Неизвестная категория")
        return
    
    items = []
    for p in perfumes:
        categories = p.get("category2", [])
        
        if isinstance(categories, str):
            if categories == target_gender:
                items.append(p)
        elif isinstance(categories, list):
            if target_gender in categories:
                items.append(p)
        else:
            if p.get("category") == target_gender:
                items.append(p)
    
    if not items:
        await callback.message.answer("😔 В этой категории пока нет товаров")
        await callback.answer()
        return
    
    await state.update_data(
        cat_items=items,
        cat_index=0,
        cat_type="gender"
    )
    
    perfume = items[0]
    
    categories = []
    category2 = perfume.get("category2", [])
    
    if isinstance(category2, str):
        categories = [category2]
    elif isinstance(category2, list):
        categories = category2
    elif not category2:
        categories = [perfume.get("category", "не указано")]
    
    if isinstance(categories, list) and len(categories) > 0:
        categories_text = ", ".join(categories)
    else:
        categories_text = str(categories)
    
    caption = (
        f"<b>{perfume['name']}</b>\n"
        f"Пол: {categories_text}\n"
        f"Объём: {perfume.get('volume', 'не указано')}"
    )
    
    framed_photo = await resize_photo(perfume["photo"], 
                                     max_size=(800, 800), 
                                     border_radius=20, 
                                     shadow_offset=8)
    
    await callback.message.answer_photo(
        photo=framed_photo,
        caption=caption,
        reply_markup=category_card_keyboard(
            0,
            len(items),
            "gender",
            perfume,
            callback.from_user.id
        ),
        parse_mode="HTML"
    )
    
    await callback.answer()

@dp.callback_query(F.data.regexp(r"^(gender|scent)_(prev|next)_\d+$"))
async def category_navigation_handler(callback: CallbackQuery, state: FSMContext):
    prefix, direction, current = callback.data.split("_")
    current = int(current)

    data = await state.get_data()
    items = data.get("cat_items", [])
    
    # Если данные улетели из памяти, пытаемся их не терять
    if not items:
        await callback.answer("Ошибка: данные категории потеряны. Вернитесь в меню.", show_alert=True)
        return

    if direction == "next" and current < len(items) - 1:
        index = current + 1
    elif direction == "prev" and current > 0:
        index = current - 1
    else:
        await callback.answer()
        return

    # Обновляем индекс в состоянии
    await state.update_data(cat_index=index)
    
    perfume = items[index]
    
    # ВАЖНО: Используем твой resize_photo для обновления картинки
    framed_photo = await resize_photo(perfume["photo"], max_size=(800, 800))
    
    caption = (
        f"<b>{perfume['name']}</b>\n"
        f"Пол: {perfume.get('category', 'не указано')}\n"
        f"Объём: {perfume.get('volume', 'не указано')}"
    )

    try:
        await callback.message.edit_media(
            media=InputMediaPhoto(
                media=framed_photo,
                caption=caption,
                parse_mode="HTML"
            ),
            reply_markup=category_card_keyboard(index, len(items), prefix, perfume, callback.from_user.id)
        )
    except Exception as e:
        logger.error(f"Ошибка при листании категорий: {e}")
        # Если не получилось отредактировать, просто отвечаем, чтобы убрать "часики"
        await callback.answer("Ошибка при загрузке фото")

    await callback.answer()

@dp.message(F.text == "📂 Категории")
async def show_categories(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "📂 В данном разделе Вы сможете выбрать нужную категорию ароматов:",
        reply_markup=categories_keyboard()
    )

def catalog_card_keyboard(index: int, telegram_id: int):
    perfume = perfumes[index]
    fav_text, fav_cb = favorite_button(telegram_id, perfume["id"], source="catalog", index=index)

    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️", callback_data=f"nav_prev_{index}")
    kb.button(text=f"{index+1}/{len(perfumes)}", callback_data="noop")
    kb.button(text="➡️", callback_data=f"nav_next_{index}")

    kb.button(text="ℹ️ Подробнее", callback_data=f"perf_{perfume['id']}")
    kb.button(text=fav_text, callback_data=fav_cb)
    
    kb.adjust(3, 1, 1)

    return kb.as_markup()

@dp.callback_query(F.data.startswith("perf_"))
async def show_perfume(callback: CallbackQuery, state: FSMContext):
    perfume_id = int(callback.data.replace("perf_", ""))
    perfume_index = next(i for i, p in enumerate(perfumes) if p["id"] == perfume_id)
    perfume = perfumes[perfume_index]

    original_card_id = callback.message.message_id
    
    await state.update_data(
        origin_view="catalog",
        origin_index=perfume_index,
        original_card_id=original_card_id
    )
    
    photo_path = BASE_DIR / perfume["photo2"]
    if not photo_path.exists():
        await callback.message.answer("Фото не найдено 😢")
        await callback.answer()
        return

    photo_msg = await callback.message.answer_photo(
        photo=FSInputFile(photo_path)
    )
    await state.update_data(order_photo_id=photo_msg.message_id)

    description_msg = await callback.message.answer(
        f"<b>Описание:</b>\n{perfume['description']}",
        reply_markup=order_keyboard("catalog", perfume_index),
        parse_mode="HTML"
    )
    
    await state.update_data(description_msg_id=description_msg.message_id)

    await callback.answer()

@dp.callback_query(F.data.regexp(r"^search_(prev|next)_\d+$"))
async def search_navigation(callback: CallbackQuery, state: FSMContext):
    _, direction, current = callback.data.split("_")
    current = int(current)

    data = await state.get_data()
    results = data["search_results"]
    index = data["search_index"]

    if direction == "next" and current < len(results) - 1:
        index = current + 1
    elif direction == "prev" and current > 0:
        index = current - 1
    else:
        await callback.answer()
        return

    await state.update_data(
        search_index=index,
        back_view="search",
        back_index=index,
        back_results=results
    )

    perfume = results[index]
    
    framed_photo = await resize_photo(perfume["photo"], 
                                     max_size=(800, 800), 
                                     border_radius=20, 
                                     shadow_offset=8)
    
    await callback.message.edit_media(
        media=InputMediaPhoto(
            media=framed_photo,
            caption=(
                f"<b>{perfume['name']}</b>\n"
                f"Пол: {perfume.get('category', 'не указано')}\n"
                f"Объём: {perfume.get('volume', 'не указано')}\n"
            ),
            parse_mode="HTML"
        ),
        reply_markup=search_card_keyboard(
            index,
            len(results),
            callback.from_user.id,
            perfume
        )
    )
    await callback.answer()

@dp.callback_query(F.data.startswith("search_open_"))
async def search_open(callback: CallbackQuery, state: FSMContext):
    index = int(callback.data.split("_")[-1])

    data = await state.get_data()
    results = data["search_results"]
    perfume = results[index]

    original_card_id = callback.message.message_id
    
    await state.update_data(
        origin_view="search",
        origin_index=index,
        original_card_id=original_card_id
    )
    
    photo_path = BASE_DIR / perfume["photo2"]
    if not photo_path.exists():
        await callback.message.answer("Фото не найдено 😢")
        await callback.answer()
        return
    
    photo_msg = await callback.message.answer_photo(
        photo=FSInputFile(photo_path)
    )
    await state.update_data(order_photo_id=photo_msg.message_id)

    await callback.message.answer(
        f"<b>Описание:</b>\n{perfume.get('description','')}",
        reply_markup=order_keyboard("search", index),
        parse_mode="HTML"
    )

    await callback.answer()

@dp.message(SearchState.waiting_query)
async def search_by_name_handler(message: Message, state: FSMContext):
    text = (message.text or "").strip()

    if text == "🔍 Поиск":
        await message.answer("🔍 Вы уже находитесь в поиске.\nВведите название аромата:")
        return

    query = text.lower()

    if not query:
        await message.answer("Введите название аромата для поиска:")
        return

    results = search_perfumes(query)

    if not results:
        await message.answer("😔 По Вашему запросу ничего не найдено. Попробуйте ещё раз:")
        return

    perfume = results[0]

    await state.update_data(
        search_results=results,
        search_index=0,
        search_type="mixed",
        search_query=query,
        back_view="search",
        back_index=0
    )

    framed_photo = await resize_photo(perfume["photo"])

    await message.answer_photo(
        photo=framed_photo,
        caption=(
            f"<b>{perfume['name']}</b>\n"
            f"Пол: {perfume.get('category', 'не указано')}\n"
            f"Объём: {perfume.get('volume', 'не указано')}"
        ),
        reply_markup=search_card_keyboard(0, len(results), message.from_user.id, perfume),
        parse_mode="HTML"
    )

@dp.callback_query(F.data == "back")
async def back(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.answer(
        "В данном разделе Вы сможете выбрать нужную категорию ароматов:",
        reply_markup=categories_keyboard()
    )

@dp.message(F.text == "🔍 Поиск", StateFilter("*"))
async def search_reply(message: Message, state: FSMContext):
    current_state = await state.get_state()

    if current_state == SearchState.waiting_query:
        await message.answer("🔍 Вы уже находитесь в поиске.\nВведите название аромата:")
        return

    await state.set_state(SearchState.waiting_query)
    await message.answer(
        "Поиск по названию Вашего любимого аромата известного бренда либо по названию аромата нашего бренда. Введите название:",
        parse_mode="HTML"
    )

@dp.callback_query(F.data.regexp(r"^nav_(prev|next)_\d+$"))
async def catalog_navigation(callback: CallbackQuery, state: FSMContext):
    
    parts = callback.data.split("_")
    
    if len(parts) != 3:
        await callback.answer("Неверный формат данных")
        return
    
    direction = parts[1]
    index = int(parts[2])

    data = await state.get_data()
    old_photo_id = data.get("order_photo_id")
    if old_photo_id:
        try:
            await callback.bot.delete_message(
                chat_id=callback.message.chat.id,
                message_id=old_photo_id
            )
        except:
            pass
        await state.update_data(order_photo_id=None)
    
    description_msg_id = data.get("description_msg_id")
    if description_msg_id:
        try:
            await callback.bot.delete_message(
                chat_id=callback.message.chat.id,
                message_id=description_msg_id
            )
        except:
            pass
        await state.update_data(description_msg_id=None)

    if direction == "next" and index < len(perfumes) - 1:
        index += 1
    elif direction == "prev" and index > 0:
        index -= 1
    else:
        await callback.answer()
        return

    perfume = perfumes[index]
    
    framed_photo = await resize_photo(perfume["photo"],  
                                     border_radius=20, 
                                     shadow_offset=4)

    media = InputMediaPhoto(
        media=framed_photo,
        caption=(
            f"<b>{perfume['name']}</b>\n"
            f"Пол: {perfume['category']}\n"
            f"Объём: {perfume['volume']}\n"
        ),
        parse_mode="HTML"
    )

    await callback.message.edit_media(
        media=media,
        reply_markup=catalog_card_keyboard(index=index, telegram_id=callback.from_user.id)
    )

    await callback.answer()

@dp.callback_query(F.data == "noop")
async def noop(callback: CallbackQuery):
    await callback.answer()

def category_card_keyboard(index: int, total: int, prefix: str, perfume, telegram_id: int):
    kb = InlineKeyboardBuilder()

    kb.button(text="⬅️", callback_data=f"{prefix}_prev_{index}")
    kb.button(text=f"{index+1}/{total}", callback_data="noop")
    kb.button(text="➡️", callback_data=f"{prefix}_next_{index}")

    kb.button(
        text="ℹ️ Подробнее",
        callback_data=f"cat_open_{prefix}_{index}"
    )
    fav_text, fav_cb = favorite_button(telegram_id, perfume["id"], source="category", index=index)

    kb.button(text=fav_text, callback_data=fav_cb)
    kb.adjust(3, 1, 1)
    return kb.as_markup()

@dp.callback_query(F.data.startswith("cat_scent_"))
async def show_scent_category_handler(callback: CallbackQuery, state: FSMContext):
    # 1. Добавлен await для корректной очистки состояния
    await state.set_data({}) 

    scent_map = {
        "floral": "цветочные",
        "citrus": "цитрусовые",
        "niche": "нишевые",
        "woody": "древесные",
        "oriental": "восточные",
        "fruity": "фруктовые",
    }

    key = callback.data.removeprefix("cat_scent_").strip().lower()

    if key not in scent_map:
        await callback.answer(f"❌ Неизвестная категория: {key}")
        return

    category = scent_map[key]
    category_lower = category.casefold()

    items = []
    for p in perfumes:
        scent_data = p.get("scent_category", "")
        if isinstance(scent_data, str):
            if category_lower in scent_data.casefold():
                items.append(p)
        elif isinstance(scent_data, list):
            for scent_item in scent_data:
                if isinstance(scent_item, str) and category_lower in scent_item.casefold():
                    items.append(p)
                    break

    if not items:
        await callback.message.answer("😔 В этой категории пока нет товаров")
        await callback.answer()
        return

    # 2. Добавлен back_prefix, чтобы работала кнопка "Назад" из карточки товара
    await state.update_data(
        cat_items=items, 
        cat_index=0,
        back_prefix="scent" 
    )

    perfume = items[0]

    # 3. Используем resize_photo, чтобы картинка была красивой и в одном стиле с каталогом
    framed_photo = await resize_photo(perfume["photo"], max_size=(800, 800))

    caption = (
        f"<b>{perfume['name']}</b>\n"
        f"Пол: {perfume.get('category', 'не указано')}\n"
        f"Объём: {perfume.get('volume', 'не указано')}"
    )

    await callback.message.answer_photo(
        photo=framed_photo,
        caption=caption,
        reply_markup=category_card_keyboard(
            0,
            len(items),
            "scent",
            perfume,
            callback.from_user.id
        ),
        parse_mode="HTML",
    )

    await callback.answer()

@dp.callback_query(F.data.startswith("cat_open_"))
async def category_open(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split("_")

    if len(parts) < 4:
        await callback.answer("Ошибка навигации", show_alert=True)
        return

    category_type = parts[2]
    index = int(parts[3])

    data = await state.get_data()
    items = data.get("cat_items", [])

    if index < 0 or index >= len(items):
        await callback.answer("Товар не найден", show_alert=True)
        return

    perfume = items[index]

    original_card_id = callback.message.message_id
    
    await state.update_data(
        back_view="category",
        back_items=items,
        back_index=index,
        back_prefix=category_type,
        origin_view="category",
        origin_index=index,
        original_card_id=original_card_id
    )
    
    photo_path = BASE_DIR / perfume["photo2"]
    if not photo_path.exists():
        await callback.message.answer("Фото не найдено 😢")
        await callback.answer()
        return
    
    photo_msg = await callback.message.answer_photo(
        photo=FSInputFile(photo_path)
    )
    await state.update_data(order_photo_id=photo_msg.message_id)

    await callback.message.answer(
        f"<b>Описание:</b>\n{perfume.get('description','')}",
        reply_markup=order_keyboard("category", index),
        parse_mode="HTML"
    )

    await callback.answer()

async def main():
    try:
        logger.info("Инициализация базы данных...")
        init_db()
        logger.info("База данных инициализирована успешно")
        
        logger.info("Настройка команд бота...")
        await bot.set_my_commands([])
        await bot.set_chat_menu_button(
            menu_button=MenuButtonDefault()
        )
        
        logger.info("Запуск бота...")
        await dp.start_polling(
            bot,
            allowed_updates=["message", "callback_query", "chat_member"],
        )
    except KeyboardInterrupt:
        logger.info("Получен сигнал остановки (Ctrl+C)")
    except Exception as e:
        logger.error(f"Критическая ошибка при работе бота: {e}", exc_info=True)
        raise
    finally:
        logger.info("Завершение работы бота...")
        await bot.session.close()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Бот остановлен пользователем")
    except Exception as e:
        logger.error(f"Фатальная ошибка: {e}", exc_info=True)
        sys.exit(1)
