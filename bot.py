"""
Telegram-бот визитка с FSM-диалогом и SQLite.
Зависимости: aiogram>=3.0
Запуск:
    Windows:   set BOT_TOKEN=ваш_токен && python bot.py
    Linux/Mac: BOT_TOKEN=ваш_токен python bot.py
"""

import asyncio
import logging
import os
import re
import sqlite3
from datetime import datetime

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------

BOT_TOKEN: str = os.environ["BOT_TOKEN"]
DB_PATH: str   = "leads.db"
LEADS_LIMIT    = 50
ADMIN_ID       = 5170046468  # ← [ПРАВКА 1] замените на свой Telegram user_id

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# База данных
# ---------------------------------------------------------------------------

def init_db() -> None:
    """Создаёт таблицу leads, если она не существует."""
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS leads (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    INTEGER NOT NULL,
                name       TEXT    NOT NULL,
                phone      TEXT    NOT NULL,
                interest   TEXT    NOT NULL,
                created_at TEXT    NOT NULL
            )
        """)
        conn.commit()
    logger.info("БД инициализирована: %s", DB_PATH)


def db_save_lead(user_id: int, name: str, phone: str, interest: str) -> int:
    """Сохраняет заявку и возвращает её id."""
    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.execute(
            "INSERT INTO leads (user_id, name, phone, interest, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, name, phone, interest, created_at),
        )
        conn.commit()
        return cur.lastrowid


def db_get_leads(limit: int = LEADS_LIMIT) -> list[sqlite3.Row]:
    """Возвращает последние `limit` заявок, новые — первыми."""
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            "SELECT id, name, phone, interest, created_at "
            "FROM leads ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return cur.fetchall()

# ---------------------------------------------------------------------------
# [ПРАВКИ 5, 6] Валидация — вспомогательные функции
# ---------------------------------------------------------------------------

# Допустимые символы для имени: кириллица, латиница, пробел, дефис
_NAME_ALLOWED = re.compile(r'^[а-яёА-ЯЁa-zA-Z \-]+$')

# Множества гласных и согласных (кириллица + латиница)
_VOWELS = frozenset("аеёиоуыэюяАЕЁИОУЫЭЮЯaeiouAEIOU")
_CONSONANTS = frozenset(
    "бвгджзйклмнпрстфхцчшщъьБВГДЖЗЙКЛМНПРСТФХЦЧШЩЪЬ"
    "bcdfghjklmnpqrstvwxyzBCDFGHJKLMNPQRSTVWXYZ"
)


def _is_nonsense(
    text: str,
    max_same: int   = 4,  # макс. одинаковых символов подряд
    max_vowels: int = 4,  # макс. гласных подряд
    max_cons: int   = 5,  # макс. согласных подряд
                          # NOTE: порог 5, а не 4, потому что в русском языке
                          # существуют обычные слова с 4-мя согласными подряд:
                          # «встреча» (встр=4), «взгляд» (взгл=4).
                          # Явный мусор вроде «fmskfjs» (7 согласных) отклоняется.
                          # Для поля «имя» передаём max_cons=4 явно.
) -> bool:
    """
    Возвращает True, если текст содержит бессмысленный паттерн:
      ● max_same+   одинаковых символов подряд  (аааа, 1111)
      ● max_vowels+ гласных подряд              (аоуи, ояяя)
      ● max_cons+   согласных подряд            (fmskfjs, стртмн)
    Пробелы и дефисы сбрасывают счётчики гласных/согласных.
    """
    # 1. Одинаковые символы подряд: (.)\1{max_same-1,}
    if re.search(rf'(.)\1{{{max_same - 1},}}', text, re.IGNORECASE):
        return True

    # 2. Гласные / согласные подряд
    v_streak = 0
    c_streak = 0
    for ch in text:
        if ch in _VOWELS:
            v_streak += 1
            c_streak  = 0
            if v_streak >= max_vowels:
                return True
        elif ch in _CONSONANTS:
            c_streak += 1
            v_streak  = 0
            if c_streak >= max_cons:
                return True
        else:
            # пробел, дефис и т.д. — сброс
            v_streak = 0
            c_streak = 0

    return False

# ---------------------------------------------------------------------------
# FSM — состояния диалога
# ---------------------------------------------------------------------------

class LeadForm(StatesGroup):
    name     = State()
    phone    = State()
    interest = State()

# ---------------------------------------------------------------------------
# Клавиатура главного меню
# ---------------------------------------------------------------------------

MAIN_KB = ReplyKeyboardMarkup(
    keyboard=[
        [
            KeyboardButton(text="📝 Оставить заявку"),
            KeyboardButton(text="📞 Контакты"),
        ]
    ],
    resize_keyboard=True,
    input_field_placeholder="Выберите действие…",
)

# ---------------------------------------------------------------------------
# Роутер и хендлеры
# ---------------------------------------------------------------------------

router = Router()

# ── /start ──────────────────────────────────────────────────────────────────

@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        f"👋 Привет, <b>{message.from_user.full_name}</b>!\n\n"
        "Я бот-визитка нашей компании.\n\n"
        "• 📝 <b>Оставить заявку</b> — мы перезвоним\n"
        "• 📞 <b>Контакты</b> — как нас найти",
        parse_mode="HTML",
        reply_markup=MAIN_KB,
    )
@router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(
        "📖 <b>Справка по командам</b>\n\n"
        "👤 <b>Для клиентов:</b>\n"
        "• /start — Главное меню\n\n"
        "👑 <b>Для администратора:</b>\n"
        "• /leads — Показать все заявки\n"
        "• /help — Эта справка\n\n"
        "💡 <i>Заявки приходят вам в личку автоматически.</i>",
        parse_mode="HTML",
        reply_markup=MAIN_KB,
    )
# ── [ПРАВКА 3] /cancel — зарегистрирован ПЕРЕД всеми FSM-хендлерами,
#              работает в любом состоянии (нет фильтра по State) ─────────────

@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    if await state.get_state() is None:
        await message.answer("ℹ️ Нечего отменять.", reply_markup=MAIN_KB)
        return
    await state.clear()                              # сброс FSM-состояния
    await message.answer("❌ Заявка отменена.", reply_markup=MAIN_KB)

# ── [ПРАВКА 4] Контакты — обновлён телефон, сайт и название ─────────────────

@router.message(F.text == "📞 Контакты")
async def show_contacts(message: Message) -> None:
    await message.answer(
        "📞 <b>Студия «Визит»</b>\n\n"
        "📱 Телефон: <code>+7 (999) 111-22-33</code>\n"
        "📧 E-mail: info@vizit-studio.ru\n"
        "🌐 Сайт: https://vizit-studio.ru\n"
        "💬 Telegram: @vizit_studio\n"
        "📍 Адрес: г. Москва, ул. Примерная, д. 1\n\n"
        "🕐 Пн–Пт, 9:00–18:00",
        parse_mode="HTML",
        reply_markup=MAIN_KB,
    )

# ── FSM шаг 1: запрос имени ─────────────────────────────────────────────────

@router.message(F.text == "📝 Оставить заявку")
async def lead_start(message: Message, state: FSMContext) -> None:
    await state.set_state(LeadForm.name)
    await message.answer(
        "📝 <b>Шаг 1 из 3</b> — Введите ваше <b>имя</b>:\n\n"
        "<i>/cancel — отменить заявку</i>",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardRemove(),
    )

# ── [ПРАВКА 5] FSM шаг 1: обработка имени с расширенной валидацией ───────────

@router.message(LeadForm.name)
async def lead_name(message: Message, state: FSMContext) -> None:
    name = message.text.strip()

    # Минимальная длина
    if len(name) < 2:
        await message.answer("⚠️ Имя слишком короткое. Введите ещё раз:")
        return

    # Только буквы (кириллица / латиница), пробел и дефис.
    # Цифры, эмодзи и спецсимволы — запрещены.
    if not _NAME_ALLOWED.match(name):
        await message.answer(
            "⚠️ Имя может содержать только <b>буквы</b> "
            "(кириллица или латиница), пробелы и дефисы.\n"
            "Цифры, эмодзи и спецсимволы не допускаются.\n\n"
            "Введите имя заново:",
            parse_mode="HTML",
        )
        return

    # Проверка на бессмысленный набор.
    # Для имён используем max_cons=4 — русские имена не имеют
    # длинных кластеров согласных (Дмитрий, Александр — проходят).
    if _is_nonsense(name, max_cons=4):
        await message.answer(
            "⚠️ Имя выглядит некорректным.\n"
            "Пожалуйста, введите ваше настоящее имя:"
        )
        return

    await state.update_data(name=name)
    await state.set_state(LeadForm.phone)
    await message.answer(
        f"✅ Имя: <b>{name}</b>\n\n"
        "📝 <b>Шаг 2 из 3</b> — Введите <b>номер телефона</b>:\n"
        "<i>Пример: +79991234567</i>\n\n"
        "<i>/cancel — отменить заявку</i>",
        parse_mode="HTML",
    )

# ── FSM шаг 2: телефон с валидацией ─────────────────────────────────────────

_PHONE_STRIP = re.compile(r"[\s\-\(\)\+]")  # допустимые нецифровые символы


@router.message(LeadForm.phone)
async def lead_phone(message: Message, state: FSMContext) -> None:
    raw    = message.text.strip()
    digits = _PHONE_STRIP.sub("", raw)  # оставляем только цифры

    if not digits.isdigit():
        await message.answer(
            "⚠️ Номер должен содержать <b>только цифры</b>\n"
            "(допустимо также: пробел, дефис, +, скобки).\n\n"
            "Введите номер заново:",
            parse_mode="HTML",
        )
        return

    if not (10 <= len(digits) <= 15):
        await message.answer(
            "⚠️ Неверная длина номера (нужно 10–15 цифр).\n\n"
            "Введите номер заново:",
        )
        return

    await state.update_data(phone=raw)
    await state.set_state(LeadForm.interest)
    await message.answer(
        f"✅ Телефон: <b>{raw}</b>\n\n"
        "📝 <b>Шаг 3 из 3</b> — Опишите, <b>что вас интересует</b>:\n\n"
        "<i>/cancel — отменить заявку</i>",
        parse_mode="HTML",
    )

# ── [ПРАВКИ 2, 6] FSM шаг 3: интерес → валидация → сохранение → уведомление ─

@router.message(LeadForm.interest)
async def lead_interest(message: Message, state: FSMContext, bot: Bot) -> None:
    # [ПРАВКА 6] bot: Bot — aiogram 3.x автоматически инжектирует экземпляр бота
    interest = message.text.strip()
        # Если пользователь ввел команду вместо интереса — отменяем заявку
    if interest.startswith("/"):
        await message.answer("❌ Действие отменено. Вы вернулись в меню.", reply_markup=MAIN_KB)
        await state.clear()
        return

    if len(interest) < 3:
        await message.answer("⚠️ Слишком коротко, напишите подробнее:")
        return

    # [ПРАВКА 6] Проверка на бессмысленный текст.
    # max_cons=5 по умолчанию — не блокирует слова «встреча» (встр=4), «взгляд».
    if _is_nonsense(interest):
        await message.answer(
            "⚠️ Описание выглядит некорректным.\n"
            "Пожалуйста, опишите ваш интерес подробнее:"
        )
        return

    data    = await state.get_data()
    name    = data["name"]
    phone   = data["phone"]
    lead_id = db_save_lead(message.from_user.id, name, phone, interest)
    await state.clear()

    logger.info(
        "Заявка #%d | user_id=%d | %s | %s",
        lead_id, message.from_user.id, name, phone,
    )

    # [ПРАВКА 2] Уведомление администратора сразу после сохранения
    try:
        await bot.send_message(
            ADMIN_ID,
            f"🔔 Новая заявка:\n"
            f"👤 {name}\n"
            f"📱 {phone}\n"
            f"💬 {interest}",
        )
    except Exception as exc:
        # Не прерываем работу, если админ не запустил бота или заблокировал его
        logger.warning("Не удалось уведомить администратора (id=%d): %s", ADMIN_ID, exc)

    await message.answer(
        "🎉 <b>Спасибо, заявка принята!</b>\n\n"
        f"📋 <b>Заявка #{lead_id}:</b>\n"
        f"👤 Имя:      {name}\n"
        f"📱 Телефон:  {phone}\n"
        f"💬 Интерес: {interest}\n\n"
        "Мы свяжемся с вами в ближайшее время! 😊",
        parse_mode="HTML",
        reply_markup=MAIN_KB,
    )

# ── [ПРАВКА 1] /leads — только для администратора ────────────────────────────

@router.message(Command("leads"))
async def cmd_leads(message: Message) -> None:
    # Первая строка — проверка прав доступа
    if message.from_user.id != ADMIN_ID:
        await message.answer("⛔ У вас нет прав для просмотра заявок.")
        return

    leads = db_get_leads()

    if not leads:
        await message.answer("📭 Заявок пока нет.")
        return

    lines = [f"📋 <b>Последние заявки (макс. {LEADS_LIMIT}):</b>\n"]
    for row in leads:
        lines.append(
            f"<b>#{row['id']}</b> | {row['name']} | "
            f"<code>{row['phone']}</code> | {row['interest']}"
        )

    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:3980] + "\n\n<i>…список обрезан</i>"

    await message.answer(text, parse_mode="HTML")

# ---------------------------------------------------------------------------
# Точка входа
# ---------------------------------------------------------------------------

async def main() -> None:
    init_db()
    bot = Bot(token=BOT_TOKEN)
    dp  = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    logger.info("Бот запущен. Остановка — Ctrl+C")
    await dp.start_polling(bot)


if __name__ == "__main__":
    print("--- ПОПЫТКА ЗАПУСКА БОТА ---")
    try:
        asyncio.run(main())
    except Exception as e:
        print("!!! ОШИБКА ПРИ ЗАПУСКЕ !!!")
        import traceback
        traceback.print_exc()