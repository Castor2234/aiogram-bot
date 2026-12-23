from aiogram import Router, Bot
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    Message,
    CallbackQuery,
    ReplyKeyboardMarkup,
    KeyboardButton,
    FSInputFile,
    InputMediaPhoto,
    BufferedInputFile
)
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramRetryAfter, TelegramForbiddenError, TelegramBadRequest
from handlers.inline_keyboards import *

from asyncio import sleep

import logging

from os import getenv
from dotenv import load_dotenv
load_dotenv()
ADM_IDS=getenv('ADMIN_ID')


import aiosqlite

# --- База данных

DB_NAME = "redlinebot.sql"
DB_MESSAGES_NAME = "messages.sql"
MAX_MESSAGES = 200

_schema_ready = False

async def init_db():
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("""
                        CREATE TABLE IF NOT EXISTS users (
                                        id INTEGER PRIMARY KEY,
                                        user_id INTEGER UNIQUE,
                                        full_name TEXT,
                                        username TEXT
                        )
                        """)
        # Миграция: добавляем колонку username в уже существующую таблицу
        cursor = await db.execute("PRAGMA table_info(users)")
        columns = [row[1] for row in await cursor.fetchall()]
        if "username" not in columns:
            await db.execute("ALTER TABLE users ADD COLUMN username TEXT")
        await db.commit()
    async with aiosqlite.connect(DB_MESSAGES_NAME) as db1:
        await db1.execute("""
                        CREATE TABLE IF NOT EXISTS messages (
                                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                                        user_id INTEGER,
                                        full_name TEXT,
                                        message TEXT
                        )
                        """)
        # Миграция: добавляем колонку user_id в уже существующую таблицу
        cursor = await db1.execute("PRAGMA table_info(messages)")
        msg_columns = [row[1] for row in await cursor.fetchall()]
        if "user_id" not in msg_columns:
            await db1.execute("ALTER TABLE messages ADD COLUMN user_id INTEGER")
        await db1.commit()

async def ensure_schema():
    """Один раз за запуск бота проверяет, что в таблице users есть колонка username."""
    global _schema_ready
    if not _schema_ready:
        await init_db()
        _schema_ready = True

async def add_message_to_db(user_id: int, full_name: str, message_text: str):
    await ensure_schema()
    async with aiosqlite.connect(DB_MESSAGES_NAME) as db:
        await db.execute(
            "INSERT INTO messages (user_id, full_name, message) VALUES (?, ?, ?)",
            (user_id, full_name, message_text)
        )
        # Ограничение: храним не более MAX_MESSAGES последних сообщений
        await db.execute(
            f"DELETE FROM messages WHERE id NOT IN (SELECT id FROM messages ORDER BY id DESC LIMIT {MAX_MESSAGES})"
        )
        await db.commit()

async def get_messages():
    await ensure_schema()
    async with aiosqlite.connect(DB_MESSAGES_NAME) as db:
        cursor = await db.execute("SELECT user_id, full_name, message FROM messages")
        result = await cursor.fetchall()
        return result

async def get_games():
    await ensure_schema()
    async with aiosqlite.connect(DB_MESSAGES_NAME) as db:
        cursor = await db.execute("SELECT id, user_id, full_name, message FROM messages ORDER BY id")
        result = await cursor.fetchall()
        return result

async def delete_message_by_id(message_id: int) -> int:
    await ensure_schema()
    async with aiosqlite.connect(DB_MESSAGES_NAME) as db:
        cursor = await db.execute("DELETE FROM messages WHERE id = ?", (message_id,))
        await db.commit()
        return cursor.rowcount

async def add_user(user_id, full_name, username=None):
    await ensure_schema()
    async with aiosqlite.connect(DB_NAME) as db:
        # Если пользователь уже есть - обновляем имя и username
        await db.execute(
            """INSERT INTO users (user_id, full_name, username) VALUES(?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                   full_name = excluded.full_name,
                   username = excluded.username""",
            (user_id, full_name, username)
        )
        await db.commit()

async def get_username_from_db(user_id):
    """Возвращает (found, username). found=False, если пользователя нет в базе."""
    await ensure_schema()
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT username FROM users WHERE user_id = ?", (user_id,))
        row = await cursor.fetchone()
        if row is None:
            return False, None
        return True, row[0]

async def remove_user(user_id):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("DELETE FROM users WHERE user_id = ?",(user_id,))
        await db.commit()


async def get_users():
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT COUNT(DISTINCT id) FROM users")
        result = await cursor.fetchall()
        return result


async def get_all_users():
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT user_id, full_name FROM users")
        result = await cursor.fetchall()
        return result


async def get_chats():
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT user_id FROM users")
        result = await cursor.fetchall()

        if not result:
            return 0

        chats = []
        for i in result:
            chats.append(i[0])
        return chats


# --- Конец базы данных

router = Router()

# --- FSM context machine начало

class Form(StatesGroup):
    br_message = State()
    yes_or_no = State()
    suggest_game = State()

# --- FSM context machine конец


# Тут начинаются callback_query

@router.callback_query(lambda c: c.data == "menu")
async def on_menu(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/redline_shop_1.png"),
                              caption="Для просмотра цен на донаты нажмите на кнопку <b>Каталог</b> под сообщением 😎\n"
                                      "\n"
                                      'Чтобы купить донат напишите <a href="https://t.me/Mobile_Game_YT1">Артуру</a> в лс название доната и способ, которым вы хотите его купить. \n'
                                      '\n'
                                      'Для покупки акции, которой нет в списке, скиньте <b>фото/скриншот</b> акции <a href="https://t.me/Mobile_Game_YT1">Артуру</a> в лс.',
                              parse_mode="HTML"),
        reply_markup=start_inline_keyboard()
    )
    await callback.answer()


@router.callback_query(lambda c: c.data == "catalog")
async def on_catalog(callback: CallbackQuery):
    # if callback.data == ""
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/redline_shop_1.png"),
                              caption="<b>Выберите игру из каталога товаров:</b>",
                              parse_mode="HTML"),
        reply_markup=catalog_inline_keyboard()
    )
    await callback.answer()

@router.callback_query(lambda c: c.data == "clash_royal")
async def on_brawl_67(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/clash_royale.jpg"),
                              caption="🤩 Новый сезон в Clash Royale 🤩\n"
                                      "\n"
                                      "Способы покупки Pass Royale:\n"
                                      "📩 Заходом по почте и коду:\n"
                                      "• Pass Royale — 2399 ₽ / 90 BYN\n"
                                      "🛒 Через Supercell Store:\n"
                                      "• Pass Royale — 2599 ₽ / 97 BYN\n"
                                      "🎁 Подарком через Supercell ID:\n"
                                      "• Pass Royale — 3299 ₽ / 125 BYN\n"
                                      "\n"
                                      "Для покупки любой другой акции отправьте фото акции <a href='https://t.me/Mobile_Game_YT1'>Артуру</a> при покупке"
                                      ,parse_mode="HTML"),
        reply_markup=backward_inline_keyboard()
    )
    await callback.answer()

@router.callback_query(lambda c: c.data == "sim_city")
async def on_brawl_67(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/SimCity.jpg"),
                              caption="👊Новый Пропуск в Sim City Buildit👊"
                                      "\n"
                                      "• Абонемент мэра - 1399 руб - 52 BYN\n"
                                      "Абонемент мэра+ - 2199 руб - 82 BYN\n"
                                      "Повышение сезонной валюты - 1899 руб - 74 byn\n"
                                      '\n'
                                      '• Элитный абонемент By 1 - 1199 руб - 45 BYN \n'
                                      'Элитный абонемент By 2 - 1999 руб - 80 BYN \n'
                                      'Элитный абонемент By 3 - 3599 руб - 137 BYN \n'
                                      'Элитный абонемент By 4 - ??? \n'
                                      '\n'
                                      '• 250 SimCash - 1199 руб - 45 BYN\n'
                                        '550 SimCash - 2199 руб - 82 BYN\n'
                                        '1300 SimCash - 3999 руб - 148 BYN\n'
                                        '2625 SimCash - 7499 руб - 277 BYN\n'
                                        '4000 SimCash - 10499 руб - 387 BYN\n'
                                        '8500 SimCash - 18999 руб - 698 BYN\n'
                                      '\n'
                                      '• 1800 Симолеоны - 599 руб - 23 BYN\n'
                                        '19.200 Симолеоны - 1499 руб - 56 BYN\n'
                                        '68.000 Симолеоны - 3399 руб - 125 BYN\n'
                                        '129.600 Симолеоны - 5499 руб - 203 BYN\n'
                                        '228.000 Симолеоны - 8499 руб - 313 BYN\n'
                                        '480.000 Симолеоны - 12999 руб - 479 BYN\n'
                                      "Любые другие акции также доступны для покупки"
                                      ),
        reply_markup=backward_inline_keyboard()
    )
    await callback.answer()

@router.callback_query(lambda c: c.data == "brawl")
async def on_brawl_stars(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/brawlgems.jpg"),
                              caption='Заходом на аккаунт через почту:\n'
                            '• Бравл Пасс - 1799 руб - 70 BYN\n'
                            '• Бравл Пасс Плюс - 2599 руб - 100 BYN\n'
                            '• Улучшение до Бравл Пасс Плюс - 999 руб - 40 BYN\n'
                            '• Про Пасс - 4999 руб - 190 BYN\n'
                            '\n'
                            'Через Supercell Store:\n'
                            '• Brawl Pass - 1999 руб - 80 BYN\n'
                            '• Brawl Pass Plus - 2899 руб - 112 BYN\n'
                            '• Про Пасс - 5499 руб - 210 BYN\n'
                            '\n'
                            'Подарком через Supercell Id:\n'
                            '• Brawl Pass Plus - 3999 руб - 151 BYN\n'
                            '• Про Пасс - 6999 руб - 265 BYN\n'
                            '• 30 гемов - 449 руб - 18 BYN\n'
                            '• 80 гемов - 999 руб - 38 BYN\n'
                            '• 170 гемов - 1999 руб - 75 BYN\n'
                            '• 360 гемов - 3937 руб - 147 BYN\n'
                            '• 950 гемов - 9907 руб - 365 BYN\n'
                            '• 2000 гемов - 19927 руб - 735 BYN\n'
                            '\n'
                            'Для покупки любой другой акции отправьте фото акции <a href="https://t.me/Mobile_Game_YT1">Артуру</a> при покупке',
                              parse_mode="HTML"
                              ),
        reply_markup=brawl_inline_keyboard()
    )
    await callback.answer()

@router.callback_query(lambda c: c.data == "67brawl")
async def on_brawl_67(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/67meme.jpg"),
                              caption="67 гемов - 967 руб"),
        reply_markup=back_to_brawl_inline_keyboard()
    )
    await callback.answer()

@router.callback_query(lambda c: c.data == "brawl_boost")
async def on_brawl_boost(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/brawl_boost.jpg"),
                              caption="""
🔥БУСТ КУБКОВ, РАНГОВ И ЛИГ В BRAWL STARS!

Напоминаем, что в ReDLine Shop доступен сервис профессиональной прокачки аккаунтов Brawl Stars!
🏆Наши услуги:
🔴Буст кубков на отдельных бойцах
🔴Поднятие общих кубков аккаунта
🔴Буст праймов — от 1 до 3 прайма
🔴Прокачка с персональным бустером в команде
🔴Ап мастерства, побед подряд и любые другие вопросы решаем.
<blockquote>💎СТОИМОСТЬ И СРОКИ
У нас премиальный сервис, поэтому стоимость рассчитывается индивидуально. Цена зависит от выбранного бойца, уровня прокачки, текущего количества кубков и сложности заказа.
⏳Срок выполнения: от 1 до 7 суток и более, в зависимости от сложности буста.
Прокачкой занимается команда опытных бустеров, а не я лично.
Можно заказать совместную игру с бустером на своём аккаунте. Это более безопасный вариант, однако стоимость выше, а выполнение может занять больше времени.</blockquote>
⚠️ВАЖНО: При передаче аккаунта всегда существует риск блокировки со стороны разработчиков игры. Заказывая услугу, вы принимаете этот риск.
""", parse_mode="HTML"),
        reply_markup=back_to_brawl_inline_keyboard()
    )
    await callback.answer()

@router.callback_query(lambda c: c.data == "brawl_cheats")
async def on_brawl_boost(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/brawl_cheats.jpg"),
                              caption="""
🔥ЧИТЫ ДЛЯ BRAWL STARS!

🎮 Теперь у нас можно приобрести читы для Brawl Stars!
🌟Навсегда чит: 2999 руб - 115 BYN - 40 $

⚡️ Дополнительные возможности и функции: Aim - авто наводка, авто уклонение, новый визуал и не только.
⚠️ ВАЖНО! ПЕРЕД ПОКУПКОЙ ОЗНАКОМЬТЕСЬ!
<blockquote>
🚨 Использование читов нарушает правила Brawl Stars.
❗️ Бан может быть как временным, так и навсегда, с потерей всего прогресса, скинов, покупок и достижений.
🛡 НАША РЕКОМЕНДАЦИЯ:
Используйте только дополнительные аккаунты (твинки).
Не рискуйте своим основным аккаунтом.
Помните, что даже использование читов на твинке не гарантирует безопасность других аккаунтов.
Все риски блокировки необходимо учитывать заранее.
</blockquote>
<a href="https://youtu.be/XuiJFCxjj-U?si=pEVCI2j8np_UUY9z">подробный ролик</a>
""", parse_mode="HTML"),
        reply_markup=back_to_brawl_inline_keyboard()
    )
    await callback.answer()

@router.callback_query(lambda c: c.data == "stalker2")
async def on_brawl_stars(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/stalker2.jpg"),
                              caption='Хочешь купить S.T.A.L.K.E.R. 2: Heart of Chornobyl в России или Беларуси? Поможем быстро оформить игру на твой Steam-аккаунт или создадим новый аккаунт с нужным регионом.\n'
                            'Цены:\n'
                            '• Standard Edition — 8999 ₽ - 350 BYN\n'
                            '• Deluxe Edition — 12499 ₽ - 480 BYN\n'
                            '• Ultimate Edition — 15999 ₽ - 595 BYN\n'
                            '\n'
                            '<b>Для покупки необходимо:</b>\n'
                            '• Сменить регион вашего Steam-аккаунта 1999 ₽ / 75 BYN\n\n'
                            'или\n\n'
                            '• Создать новый Steam-аккаунт с нужным регионом на ваши данные:\n'
                            '1499 ₽ / 58 BYN — при покупке игры\n'
                            '1799 ₽ / 68 BYN — без покупки игры\n',
                              parse_mode="HTML"
                              ),
        reply_markup=backward_inline_keyboard()
    )
    await callback.answer()

@router.callback_query(lambda c: c.data == "gta5")
async def on_brawl_stars(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/gta5.jpg"),
                              caption='''
В стим подарком - 8999 руб - 340 byn
Ключ - 3999 руб - 160 byn
                              ''',
                              parse_mode="HTML"
                              ),
        reply_markup=backward_inline_keyboard()
    )
    await callback.answer()

@router.callback_query(lambda c: c.data == "butcher_hero")
async def on_butcher_hero(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/butcher_hero.jpg"),
                              caption="""
💎Хочешь приобрести донат в Butcher Hero, но не получается оплатить покупку из России или Беларуси? Мы поможем!

200 самоцветов - 899 руб - 35 BYN
500 самоцветов - 1599 руб - 62 BYN
1200 самоцветов - 2999 руб - 117 BYN
2500 самоцветов - 5999 руб - 230 BYN
6500 самоцветов - 12499 руб - 480 BYN
14000 самоцветов - 24999 руб - 940 BYN
Пассы, рекламу, акции тоже покупаю!

<blockquote>
🔥ЧТО МОЖНО ЗАКАЗАТЬ?
💎Игровую валюту и ресурсы
📦Специальные наборы и паки
👑Премиум-предложения
🎟Боевые пропуски
🎁Акционные предложения и многое другое!
</blockquote>

                              """,
                              parse_mode="HTML"
                              ),
        reply_markup=backward_inline_keyboard()
    )
    await callback.answer()

@router.callback_query(lambda c: c.data == "tiktok")
async def on_tiktok(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/tiktok.jpg"),
                              caption="""
Валюта:
• 70 монет - 899 руб - 35 BYN
• 330 монет - 1599 руб - 61 BYN
• 660 монет - 2799 руб - 106 BYN
• 1321 монет - 4999 руб - 188 BYN
• 3500 монет - 12499 руб - 465 BYN
• 7000 монет - 24999 руб - 920 BYN

<b>Возможна покупка любого количества, при большем количестве лучше курс</b>
""",
                              parse_mode="HTML"
                              ),
        reply_markup=backward_inline_keyboard()
    )
    await callback.answer()

@router.callback_query(lambda c: c.data == "telegram")
async def on_telegram(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/telegram.jpg"),
                              caption="""
Звезды по id - @ или подарком:
• 50 звезд - 699 руб - 25 BYN
• 100 звезд - 800 руб - 32 BYN
• 150 звезд - 1199 руб - 46 BYN
• 250 звезд - 1749 руб - 68 BYN
• 500 звезд - 2999 руб - 117 BYN
• 1000 звезд - 5999 руб - 225 BYN
• 2500 звезд - 12499 руб - 470 BYN
• 5000 звезд - 24999 руб - 935 BYN

<b>Возможна покупка любого количества, при большем количестве лучше курс</b>

Telegram премиум:
• 1 месяц заходом - 1499 руб - 55 BYN
Подарком:
• 3 месяца  - 3999 руб - 150 BYN
• 6 месяца - 4999 руб - 188 BYN
• 1 год - 9999 руб - 375 BYN

• Буст Telegram каналов: 5 шт 1 месяц - 1499 руб - 55 BYN
Подробнее, любое кол-во и срок обговариваемый в лс

Всё необходимое для вашего Telegram — в одном месте 💙
⭐️ Telegram Stars — покупайте звёзды для подарков, оплаты контента и сервисов внутри Telegram.
💎Telegram Premium — больше возможностей, повышенные лимиты, эксклюзивные функции и оформление.
🚀Telegram Бусты — прокачивайте каналы и открывайте дополнительные возможности.
""",
                              parse_mode="HTML"
                              ),
        reply_markup=backward_inline_keyboard()
    )
    await callback.answer()

@router.callback_query(lambda c: c.data == "gpt")
async def on_gpt(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/gpt.jpg"),
                              caption="""
1 Месяц:
• Plus подписка на ваш аккаунт: 4499 руб - 170 BYN

<b>Для покупки также доступны версии: Go, Pro, Business. На любой срок от 1 месяца до 1 года и любое кол-во аккаунтов!</b>

Хочешь больше возможностей от ChatGPT? Подключай ChatGPT Plus и используй ИИ для работы, учёбы, контента, идей, текстов, кода и других задач 🚀
""",
                              parse_mode="HTML"
                              ),
        reply_markup=backward_inline_keyboard()
    )
    await callback.answer()

@router.callback_query(lambda c: c.data == "vpn")
async def on_gpt(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/vpn.jpg"),
                              caption="""
🚀 ЗАПУСК - 👑ReDLine VPN — СВОБОДА В ИНТЕРНЕТЕ!

👑 Premium VPN для комфортного сёрфинга, стабильного соединения и доступа к нужным ресурсам!

💎 СТОИМОСТЬ:
• 1 месяц VPN - 1199 руб - 50 BYN - 18 $

<blockquote>Более скоростные тарифы, длительнее, больше стран в VIP ВЕРСИИ - подробнее лс</blockquote>
""",
                              parse_mode="HTML"
                              ),
        reply_markup=backward_inline_keyboard()
    )
    await callback.answer()

@router.callback_query(lambda c: c.data == "design")
async def on_gpt(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/design.png"),
                              caption="""
Графический дизайн - <b>Превью, любые картинки, GFX</b>
Цена от 4099 руб / 150 byn
Все индивидуально
""",
                              parse_mode="HTML"
                              ),
        reply_markup=backward_inline_keyboard()
    )
    await callback.answer()

@router.callback_query(lambda c: c.data == "referal")
async def on_referal(callback: CallbackQuery):
    await callback.message.edit_media(
        media=InputMediaPhoto(media=FSInputFile("Images/referal.jpg"),
                              caption="""
💎 <b>РЕФЕРАЛЬНАЯ ПРОГРАММА ReDLine Shop</b>

🔥 Приглашай друзей и получай <b>10% с каждого их заказа!</b>
Рекомендуй наш магазин — донат в игры, подписки и другие цифровые товары — и зарабатывай. Никаких регистраций и вложений!
━━━━━━━━━━━━━━━━
🚀 <b>КАК ЭТО РАБОТАЕТ?</b>
1️⃣ Рекомендуешь ReDLine Shop друзьям или своей аудитории.
2️⃣ Друг при заказе называет, от кого пришёл: твои имя и фамилию («Я от Ивана Иванова») или Telegram-ник («Я от @username»). Это и есть твой реферальный код.
3️⃣ Мы вручную записываем заказ и твоё вознаграждение.
4️⃣ После выполнения и оплаты заказа получаешь <b>10% от полной суммы</b> покупки, а не от прибыли магазина.

Вывод — на карту или на заказ. В программе участвует вся продукция магазина!
<blockquote>📩 <b>КАК НАЧАТЬ?</b>
Напиши нам, что хочешь участвовать, и укажи имя и фамилию или Telegram-ник — и можно приглашать!</blockquote>
""",
                              parse_mode="HTML"
                              ),
        reply_markup=backward_inline_keyboard()
    )
    await callback.answer()


@router.callback_query(lambda c: c.data == "suggest")
async def on_suggest(callback: CallbackQuery, state: FSMContext):
    await state.set_state(Form.suggest_game)
    await callback.message.answer(
        "Введите название игры, которую вы хотите предложить добавить в каталог:"
    )
    await callback.answer()


# Отсюда начинаются команды

@router.message(Command("start"))
async def on_start(message: Message):
    await init_db()
    await add_user(message.from_user.id, message.from_user.full_name, message.from_user.username)

    await message.answer_photo(photo=FSInputFile("Images/redline_shop_1.png"),caption='Добро пожаловать, вас встречает бот магазина [ReDLine Shop 🤑](https://t.me/mobilegemss) \n'
                         '\n'
                         'Для просмотра цен на донаты нажмите на кнопку Каталог под сообщением 😎 \n'
                         '\n'
                         'Для покупки любого доната или при проблемах с ботом писать [Артуру](https://t.me/Mobile_Game_YT1) 🤖'
                         ,reply_markup=start_inline_keyboard()
                         ,parse_mode="MarkdownV2")

@router.message(Command("catalog"))
async def on_catalog_command(message: Message):
    await message.answer_photo(photo=FSInputFile("Images/redline_shop_1.png"),
                               caption='<b>Выберите игру из каталога товаров:</b>',
                               reply_markup=catalog_inline_keyboard(),
                               parse_mode="HTML")

@router.message(Command("users"))
async def on_users(message: Message):
    if str(message.from_user.id) in ADM_IDS:
        users = await get_users()
        all_users = await get_all_users()

        if not users:
            await message.answer("В базе нет пользователей")
            return

        content = "\n".join(f"{user_id} - {full_name}" for user_id, full_name in all_users)
        file = BufferedInputFile(content.encode("utf-8"), filename="users.txt")

        await message.answer_document(
            document=file,
            caption=f"Всего пользователей: {len(all_users)}"
        )
    else:
        await message.answer("Нет доступа к админ панели")

# Команда /username <id> - показывает @username пользователя по его id

@router.message(Command("username"))
async def on_username(message: Message, command: CommandObject, bot: Bot):
    if str(message.from_user.id) not in ADM_IDS:
        await message.answer("Нет доступа к админ панели")
        return

    if not command.args or not command.args.strip().isdigit():
        await message.answer("Использование: /username <id>")
        return

    uid = int(command.args.strip())

    # 1. Спрашиваем у Telegram актуальный username
    try:
        chat = await bot.get_chat(uid)
        username = chat.username
        full_name = chat.full_name
        # Обновляем данные в базе, только если пользователь там уже есть
        found, _ = await get_username_from_db(uid)
        if found:
            await add_user(uid, full_name, username)
    except (TelegramBadRequest, TelegramForbiddenError):
        # 2. Если Telegram отказал - берём сохранённое значение из базы
        found, username = await get_username_from_db(uid)
        if not found:
            await message.answer("Пользователь не найден.")
            return

    if username:
        await message.answer(f"@{username}")
    else:
        await message.answer("У этого пользователя нет username.")

@router.message(Command("messages"))
async def on_messages(message: Message):
    if str(message.from_user.id) in ADM_IDS:
        rows = await get_messages()

        if not rows:
            await message.answer("В базе нет сообщений")
            return

        content = "\n".join(f"{user_id or '?'} | {full_name}: {text}" for user_id, full_name, text in rows)
        file = BufferedInputFile(content.encode("utf-8"), filename="messages.txt")

        await message.answer_document(
            document=file,
            caption=f"Всего сообщений: {len(rows)}"
        )
    else:
        await message.answer("Нет доступа к админ панели")


@router.message(Command("games"))
async def on_games(message: Message):
    if str(message.from_user.id) in ADM_IDS:
        rows = await get_games()

        if not rows:
            await message.answer("В базе нет предложений игр")
            return

        content = "\n".join(f"{row_id} - {text}" for row_id, _, _, text in rows)
        file = BufferedInputFile(content.encode("utf-8"), filename="games.txt")

        await message.answer_document(
            document=file,
            caption=f"Всего предложений: {len(rows)}"
        )
    else:
        await message.answer("Нет доступа к админ панели")


@router.message(Command("delete"))
async def on_delete(message: Message, command: CommandObject):
    if str(message.from_user.id) not in ADM_IDS:
        await message.answer("Нет доступа к админ панели")
        return

    if not command.args or not command.args.strip().isdigit():
        await message.answer("Использование: /delete <id>")
        return

    message_id = int(command.args.strip())
    deleted = await delete_message_by_id(message_id)

    if deleted:
        await message.answer(f"Сообщение с ID {message_id} удалено из базы.")
    else:
        await message.answer(f"Сообщение с ID {message_id} не найдено.")


@router.message(Form.suggest_game)
async def on_suggest_game(message: Message, state: FSMContext):
    game_name = (message.text or "").strip()
    if not game_name:
        await message.answer("Пожалуйста, введите текстовое название игры.")
        return

    await add_message_to_db(message.from_user.id, message.from_user.full_name, game_name)
    await state.clear()
    await message.answer(f"Спасибо! Предложение «{game_name}» отправлено.")


# Broadcast начало

@router.message(Command("broadcast"))
async def on_broadcast(message: Message,state: FSMContext):
    if str(message.from_user.id) in ADM_IDS:
        await message.answer('Введите сообщение, которое будет переслано всем пользователям бота.')
        await state.set_state(Form.br_message)
    else:
        await message.answer("Нет доступа к админ панели")


@router.message(Form.br_message)
async def broadcast_message(message: Message,state: FSMContext):
    await state.update_data(br_id=message.message_id)
    await message.copy_to(chat_id=message.chat.id)
    await message.answer('<b>Вы уверены, что хотите переслать это сообщение? Напишите Рассылка, если уверены.</b>',parse_mode='HTML')
    await state.set_state(Form.yes_or_no)

@router.message(Form.yes_or_no)
async def broadcast_confirm(message: Message,state: FSMContext):
    if message.text.lower() != 'рассылка':
        await message.answer(f'Рассылка не была подтверждена. {message.text.lower()}')
        await state.clear()
    else:
        data = await state.get_data()
        br_text_id = data.get('br_id')
        await state.clear()
        chats = await get_chats()
        count=0
        remove_count=0
        await message.answer('Рассылка в процессе...')
        for user_id in chats:
            try:
                await message.bot.copy_message(chat_id=user_id, from_chat_id=message.chat.id,message_id=br_text_id)
                count+=1
                await sleep(0.05)
            except TelegramForbiddenError:
                logging.warning(f"Target [ID:{user_id}]: blocked by user. Removing from DB.")
                await remove_user(user_id)
                remove_count+=1



            except TelegramRetryAfter as e:
                logging.error(f"Target [ID:{user_id}]: Flood limit hit. Sleeping for {e.retry_after}s")
                await sleep(e.retry_after)

                try:
                    await message.bot.copy_message(chat_id=user_id, from_chat_id=message.chat.id,message_id=br_text_id)
                    count += 1
                except Exception:
                    logging.error(f"Target [ID:{user_id}]: Second attempt failed.")

            except Exception as e:
                logging.error(f"Target [ID:{user_id}]: Failed to send message. Error: {e}")


        await message.answer(f"Рассылка завершена. Сообщение успешно отправлено {count} пользователям. Из базы данных удалено {remove_count} пользователей.")


# Broadcast конец


@router.message()
async def on_any_message(message: Message):
    await add_message_to_db(message.from_user.id, message.from_user.full_name, message.text)