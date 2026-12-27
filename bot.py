"""
Сова — добрый помощник Telegram-группы 🦉
"""

import asyncio
import json
import logging
import os
import random
import threading
from datetime import datetime, timezone, timedelta
from collections import defaultdict
from http.server import HTTPServer, BaseHTTPRequestHandler

from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    ContextTypes,
    MessageHandler,
    CommandHandler,
    filters,
)

from config import TELEGRAM_TOKEN, GEMINI_API_KEY, BOT_NAME, SYSTEM_PROMPT
from holidays import holidays_context
import morning
from tagging import (
    can_tag_all, looks_like_tag_request, sanitize, tag_marker, enforce_tag_rules,
)


# ─── Веб-сервер для Render (чтобы не засыпал) ─────────────────
class HealthHandler(BaseHTTPRequestHandler):
    """Обработчик health check запросов от UptimeRobot."""
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.end_headers()
        self.wfile.write(b"OK - Sova is alive!")

    def do_HEAD(self):
        # UptimeRobot (бесплатный) проверяет сайт HEAD-запросом
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.end_headers()

    def log_message(self, format, *args):
        # Отключаем логи health check чтобы не засорять
        pass


def start_web_server():
    """Запускает простой веб-сервер на порту 8080."""
    port = int(os.getenv("PORT", 8080))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    logger.info("🌐 Веб-сервер запущен на порту %d", port)
    server.serve_forever()

# ─── Логирование ─────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)
# httpx пишет в лог каждый запрос вместе с токеном бота — скрываем
logging.getLogger("httpx").setLevel(logging.WARNING)

# ─── Постоянное хранилище истории ─────────────────────────────
HISTORY_DIR = os.path.join(os.path.dirname(__file__), "chat_history")
HISTORY_LEN = 100  # Храним последние 100 сообщений на чат

os.makedirs(HISTORY_DIR, exist_ok=True)

chat_histories: dict[int, list[dict]] = defaultdict(list)

# Множество приветствий за сегодня (чтобы не приветствовать дважды)
greeted_users: set[str] = set()


def _history_path(chat_id: int) -> str:
    """Путь к файлу истории чата."""
    return os.path.join(HISTORY_DIR, f"chat_{chat_id}.json")


def load_history(chat_id: int) -> list[dict]:
    """Загружает историю чата из файла."""
    path = _history_path(chat_id)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                logger.info("Загружена история чата %s: %d сообщений", chat_id, len(data))
                return data
        except Exception as e:
            logger.warning("Ошибка загрузки истории чата %s: %s", chat_id, e)
    return []


def save_history(chat_id: int, history: list[dict]) -> None:
    """Сохраняет историю чата в файл."""
    path = _history_path(chat_id)
    # Ограничиваем длину
    trimmed = history[-HISTORY_LEN:]
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(trimmed, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning("Ошибка сохранения истории чата %s: %s", chat_id, e)


# Загружаем истории при старте
def _load_all_histories() -> None:
    """Загружает все истории из файлов."""
    if not os.path.exists(HISTORY_DIR):
        return
    for filename in os.listdir(HISTORY_DIR):
        if filename.startswith("chat_") and filename.endswith(".json"):
            chat_id = int(filename.replace("chat_", "").replace(".json", ""))
            chat_histories[chat_id] = load_history(chat_id)


# Загружаем при импорте модуля
_load_all_histories()

# ─── Зеркальное время (петарды!) ──────────────────────────────
# Сколько петард отправлено сегодня в каждом чате
firework_count_today: dict[int, dict] = {}  # chat_id -> {"date": "YYYY-MM-DD", "count": 3, "times": ["01:10", "02:20"]}
# Лог петард за сегодня: chat_id -> [{"time": "01:10", "message": "...", "sender": "Сова"}]
firework_log_today: dict[int, list] = {}

MOSCOW_TZ = timezone(timedelta(hours=3))

# Варианты сообщений для зеркального времени с пожеланиями
FIREWORK_MESSAGES = [
    "🎆🔥 Зеркальное время! Пусть этот момент принесёт тебе радость и вдохновение! ✨",
    "🎇✨ Огоньки в зеркальное время! Желаю тебе лёгкости и гармонии во всём! 💫",
    "🔥🔥🔥 Зеркальчик! Пусть всё задуманное сбудется! 🎆",
    "🎆💫 Петарды полетели! Желаю здоровья, любви и удачи! ✨",
    "✨🎇 Зеркальное время! Пусть каждый день приносит маленькие чудеса! 🎆",
    "🚀🎆 Ракета в зеркальное время! Желаю веры в себя и своих сил! 💥",
    "💥🎆 Бум! Зеркальное время! Пусть будет вкусное печенье и хорошее настроение! 🍪✨",
    "🔥✨ Искры летят! Желаю тебе тепла, добра и уютного вечера! 🦉💫",
    "🎇🔥 Зеркальное время! Пусть всё получится и будет здорово! 🎉✨",
    "✨🎆 Огоньки! Желаю тебе ярких моментов и тёплых встреч! 💖",
]


def is_mirror_time() -> bool:
    """Проверяет, зеркальное ли сейчас время по МСК."""
    now = datetime.now(MOSCOW_TZ)
    h, m = now.hour, now.minute

    # Формат HH:MM — проверяем зеркальность
    time_str = f"{h:02d}{m:02d}"
    return time_str == time_str[::-1]


def get_firework_count_today(chat_id: int) -> int:
    """Получаем количество петард, отправленных сегодня в этот чат."""
    now = datetime.now(MOSCOW_TZ)
    today = now.strftime("%Y-%m-%d")
    data = firework_count_today.get(chat_id)
    if data and data.get("date") == today:
        return data.get("count", 0)
    return 0


def already_sent_at_this_time(chat_id: int, time_str: str) -> bool:
    """Проверяем, отправляли ли уже петарду в это конкретное время сегодня."""
    now = datetime.now(MOSCOW_TZ)
    today = now.strftime("%Y-%m-%d")
    data = firework_count_today.get(chat_id)
    if data and data.get("date") == today:
        return time_str in data.get("times", [])
    return False


async def maybe_send_firework(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    """Отправляет петарду в зеркальное время (до 3 раз в день)."""
    if not is_mirror_time():
        return

    now = datetime.now(MOSCOW_TZ)
    today = now.strftime("%Y-%m-%d")
    time_str = f"{now.hour:02d}:{now.minute:02d}"

    # Проверяем, не отправляли ли уже в это время
    if already_sent_at_this_time(chat_id, time_str):
        return

    # Проверяем, не превышен ли лимит (3 раза в день)
    count = get_firework_count_today(chat_id)
    if count >= 3:
        return

    # 40% шанс отправить петарду в зеркальное время
    if random.random() > 0.4:
        return

    wish = random.choice(FIREWORK_MESSAGES)
    message = f"{wish} ({time_str} МСК)"
    await context.bot.send_message(chat_id=chat_id, text=message)

    # Обновляем счётчик
    if chat_id not in firework_count_today or firework_count_today[chat_id].get("date") != today:
        firework_count_today[chat_id] = {"date": today, "count": 1, "times": [time_str]}
    else:
        firework_count_today[chat_id]["count"] += 1
        firework_count_today[chat_id]["times"].append(time_str)

    # Логируем петарду
    if chat_id not in firework_log_today or firework_log_today[chat_id][0].get("date") != today:
        firework_log_today[chat_id] = [{"date": today}]
    firework_log_today[chat_id].append({"time": time_str, "message": wish, "sender": "Сова"})

    logger.info("Петарда #%d отправлена в чат %s в %s МСК", firework_count_today[chat_id]["count"], chat_id, time_str)

# ─── Шаблоны ответов (fallback без OpenAI) ───────────────────
FRIENDLY_RESPONSES = {
    "greeting": [
        "Привет-привет! 🦉 Как дела, дорогой?",
        "О, привет! Рада тебя видеть! ✨",
        "Приветики! Как настроение? 🌸",
    ],
    "thanks": [
        "Всегда пожалуйста! 🦉💜",
        "Рада помочь! Обращайся ещё ☺️",
        "Не за что, милейший! ✨",
    ],
    "how_are_you": [
        "Сова в деле! 🦉 Как ваши дела?",
        "Отлично, спасибо что спрашиваешь! А у тебя как? 🌟",
        "Бодрствую и готова помогать! 💪🦉",
    ],
    "positive": [
        "Ого, как здорово! 🎉",
        "Какая приятная новость! Рада за тебя! ✨",
        "Вот это класс! Продолжай в том же духе! 💪",
    ],
    "comfort": [
        "Не переживай, всё наладится! 🦉💜",
        "Совушка рядом, не волнуйся! Мы справимся! 💪",
        "Бывает тяжко, но ты сильнее, чем думаешь! 🌟",
    ],
    "default": [
        "Интересно! Расскажи больше? 🦉",
        "Ого, не знал(а)! Спасибо, что поделился(ась)! ✨",
        "Хм, хороший вопрос! Думаю над этим 🦉",
        "Понимаю! А что думаешь об этом? 💭",
    ],
}


def get_fallback_response(text: str) -> str:
    """Генерирует ответ на основе ключевых слов без Gemini."""
    text_lower = text.lower()

    # Приветствия
    if any(w in text_lower for w in ("привет", "здравствуй", "добрый", "хай", "хей", "hello", "hi")):
        return random.choice(FRIENDLY_RESPONSES["greeting"])

    # Благодарности
    if any(w in text_lower for w in ("спасибо", "благодар", "спс", "thanks", "thank")):
        return random.choice(FRIENDLY_RESPONSES["thanks"])

    # Как дела
    if any(w in text_lower for w in ("как дела", "как ты", "как живёшь", "how are you")):
        return random.choice(FRIENDLY_RESPONSES["how_are_you"])

    # Позитив
    if any(w in text_lower for w in ("ура", "класс", "супер", "отлично", "круто", "здорово", "yay")):
        return random.choice(FRIENDLY_RESPONSES["positive"])

    # Утешение
    if any(w in text_lower for w in (
        "плохо", "грустно", "печально", "тяжело", "сложно",
        "хуже", "ужасно", "стресс", "устал", "нет сил",
    )):
        return random.choice(FRIENDLY_RESPONSES["comfort"])

    return random.choice(FRIENDLY_RESPONSES["default"])


# ─── Google Gemini (бесплатный тариф!) ───────────────────────

GEMINI_MODEL = "gemini-3.5-flash-lite"

# Кэш для клиента (создаём один раз)
_gemini_client = None

def _get_gemini_client():
    """Получить или создать клиент Gemini (с кэшированием)."""
    global _gemini_client
    if _gemini_client is None and GEMINI_API_KEY:
        from google import genai
        _gemini_client = genai.Client(api_key=GEMINI_API_KEY)
    return _gemini_client


async def ask_ai(user_message: str, history: list[dict], sender_name: str, allowed_tag_all: bool = False) -> str | None:
    """Отправляет запрос в Google Gemini с таймаутом.

    allowed_tag_all — может ли этот участник просить Сову тегать многих (Алёна и Денис).
    """
    if not GEMINI_API_KEY:
        return None

    try:
        from google.genai import types

        client = _get_gemini_client()
        if client is None:
            return None

        # Текущая дата и время по МСК
        now = datetime.now(MOSCOW_TZ)
        date_str = now.strftime("%d.%m.%Y")
        time_str = now.strftime("%H:%M")
        weekday_names = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
        weekday = weekday_names[now.weekday()]

        # Формируем историю для Gemini (последние 20 сообщений для скорости)
        contents = []
        for msg in history[-20:]:
            role = "user" if msg["role"] == "user" else "model"
            # Разговор для Gemini должен начинаться с реплики пользователя
            if not contents and role == "model":
                continue
            contents.append({"role": role, "parts": [{"text": sanitize(msg["content"])}]})

        # Убираем из текста участника поддельные служебные пометки
        user_message = sanitize(user_message)

        # Добавляем информацию о текущем времени к сообщению
        full_message = f"[Сейчас: {weekday}, {date_str}, {time_str} МСК] [{sender_name}]: {user_message}"

        # Если просят кого-то тегнуть — сообщаем Сове, можно ли этому человеку тегать всех
        if looks_like_tag_request(user_message):
            full_message = f"{tag_marker(allowed_tag_all)}\n{full_message}"

        # Если спрашивают про праздники — подсказываем готовый календарь (чтобы не путала даты)
        holidays_hint = holidays_context(user_message, now)
        if holidays_hint:
            full_message = f"{holidays_hint}\n{full_message}"
            logger.info("Добавлен календарь праздников для вопроса от %s", sender_name)
        contents.append({"role": "user", "parts": [{"text": full_message}]})

        # До двух попыток: Gemini на бесплатном тарифе иногда отвечает «высокий спрос» (503) или «лимит» (429)
        response = None
        for attempt in range(2):
            try:
                response = await asyncio.wait_for(
                    client.aio.models.generate_content(
                        model=GEMINI_MODEL,
                        contents=contents,
                        config=types.GenerateContentConfig(
                            system_instruction=SYSTEM_PROMPT,
                            # Сова не вызывает функции — отключаем, чтобы не было лишних предупреждений
                            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                        ),
                    ),
                    timeout=30,  # на каждую попытку
                )
                break
            except Exception as e:
                busy = any(code in str(e) for code in ("503", "429", "UNAVAILABLE", "RESOURCE_EXHAUSTED"))
                if attempt == 0 and busy:
                    logger.info("Gemini занят (%s), пробую ещё раз через 3 сек", str(e)[:60])
                    await asyncio.sleep(3)
                    continue
                raise
        if not response.text:
            logger.warning("Gemini вернул пустой ответ для %s", sender_name)
            return None
        return response.text.strip()
    except asyncio.TimeoutError:
        logger.warning("Gemini: таймаут (45 сек) для сообщения от %s", sender_name)
        return None
    except Exception as e:
        logger.warning("Gemini ошибка: %s", e)
        return None


# ─── Обработчики Telegram ────────────────────────────────────

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Команда /start — приветствие."""
    name = update.effective_user.first_name
    await update.message.reply_text(
        f"Привет, {name}! 🦉 Я Сова — помощница этого чата.\n"
        f"Просто напиши что-нибудь, и я постараюсь поддержать беседу! ✨"
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Команда /help."""
    await update.message.reply_text(
        "🦉 Я Сова — добрая помощница чата!\n\n"
        "Что я умею:\n"
        "• Поддерживаю позитивные беседы 💬\n"
        "• Помогаю, когда грустно 💜\n"
        "• Радуюсь, когда весело! 🎉\n"
        "• Отвечаю на вопросы ✨\n\n"
        "Просто пиши — и я отвечу! 😊"
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Обрабатывает каждое сообщение в группе."""
    try:
        message = update.message
        if not message:
            return

        chat_id = message.chat_id
        sender = message.from_user
        sender_name = sender.first_name if sender else "Кто-то"

        # ─── Проверяем зеркальное время для петард ─────────────
        await maybe_send_firework(context, chat_id)

        # Получаем текст: из текста или из подписи к картинке/видео
        text = ""
        if message.text:
            text = message.text.strip()
        elif message.caption:
            text = message.caption.strip()

        # Игнорируем пустые и слишком длинные
        if len(text) < 2 or len(text) > 500:
            return

        # ─── Проверяем хештег #обмен (ВСЕГДА, без зависимости от Gemini) ───
        if "#обмен" in text.lower():
            logger.info("Обнаружен #обмен от %s в чате %s", sender_name, chat_id)

            # Случайные варианты поздравления
            exchange_messages = [
                "🎉🏆 ОГО! @{username}, ты собрал(а) КОМБО! Кажется, у нас тут ОБМЕН! 🔄✨\n\n@Kolibry8, АЛЕНА! Срочно сюда! Тут движ! 🦉💫",
                "⚡🔄 УРА! @{username} активировал(а) обмен! 🔥\n\n@Kolibry8, Аленочка, посмотри что тут творится! У нас тут комбо-момент! 🎰✨",
                "🦉✨ УХ-ТЫ! @{username} собрал(а) все фишки и запустил(а) ОБМЕН! 🎰\n\n@Kolibry8, Ален, выхожи! Тут нужен твой экспертный взгляд! 👀💫",
                "🎊🔄 БИНГО! @{username} поймал(а) комбо и требует обмена! 🏅\n\n@Kolibry8, Аленчик, бегом сюда — у нас тут праздничный хаос! 🦉🎉",
                "🚀🔄 Ё-МОЁ! @{username} собрал(а) КОМБО! 🎉\n\n@Kolibry8, Ален, это celebration — тут обмен! Выходи на связь! 📞🦉",
            ]

            response = random.choice(exchange_messages).format(username=sender_name)
            await message.reply_text(response)
            return  # Не обрабатываем дальше

        # Определяем, обращаются ли к боту
        bot_username = context.bot.username
        text_lower = text.lower()

        # Проверяем разные варианты обращения к боту
        is_mentioned = (
            f"@{bot_username}" in text  # @имя_бота
            or "совa" in text_lower  # сова (с любой буквой а/я)
            or "сова" in text_lower  # сова
            or "сову" in text_lower  # сову (винительный падеж)
            or "совой" in text_lower  # совой (творительный падеж)
            or "сове" in text_lower  # сове (дательный падеж)
            or "совы" in text_lower  # совы (родительный падеж)
            or (message.reply_to_message and message.reply_to_message.from_user.id == context.bot.id)
        )

        # ─── СОХРАНЯЕМ ВСЕ сообщения в историю ВСЕГДА ───
        # (чтобы бот помнил чат, даже когда не отвечает)
        chat_histories[chat_id].append({
            "role": "user",
            "content": f"[{sender_name}]: {text}",
        })
        # Ограничиваем длину истории
        if len(chat_histories[chat_id]) > HISTORY_LEN:
            chat_histories[chat_id] = chat_histories[chat_id][-HISTORY_LEN:]
        # Сохраняем в файл
        save_history(chat_id, chat_histories[chat_id])

        logger.info("Сообщение от %s (ID: %s) в чате %s: %s", sender_name, sender.id, chat_id, text[:80])

        # ─── Приветствие для Ольги @volha_boksha ───
        if sender.username and sender.username.lower() == "volha_boksha":
            # Проверяем, не приветствовали ли мы её уже в этом чате сегодня
            today = datetime.now(MOSCOW_TZ).strftime("%Y-%m-%d")
            greet_key = f"volha_{chat_id}_{today}"
            if greet_key not in greeted_users:
                greeted_users.add(greet_key)
                greetings = [
                    "Ольга! 🌸 Наша дорогая гостья! Как здорово, что ты к нам заглянула! Ламповых посиделок тебе и душевного тепла! ✨🦉",
                    "Ольга! 💫 Это же наша чудесная Ольга! Рада тебя видеть! Пусть сегодня будет день наполнен балансом и гармонией! 🌸🦉",
                    "Оля! 🌺 Наша звезда! Ты нам очень нужна! Добро пожаловать в наш уютный уголок! ✨🦉",
                ]
                await message.reply_text(random.choice(greetings))
                logger.info("Приветствие отправлено для Ольги (volha_boksha)")

        # В группе отвечаем только если:
        # 1. Бота упомянули / ответили на его сообщение
        # 2. Это ответ на сообщение бота (чтобы поддерживать диалог)
        if message.chat.type in ("group", "supergroup") and not is_mentioned:
            logger.debug("Сообщение от %s проигнорировано (нет упоминания бота)", sender_name)
            return

        # Пробуем Gemini (только если бота упомянули)
        allowed_tag_all = can_tag_all(sender.id if sender else None, sender.username if sender else None)
        ai_response = await ask_ai(text, chat_histories[chat_id], sender_name, allowed_tag_all)

        if ai_response:
            # Страховка: обычному участнику нельзя много тегов, даже если нейросеть ошиблась
            ai_response, was_replaced = enforce_tag_rules(
                ai_response, allowed_tag_all, context.bot.username, sender.username if sender else None, text,
            )
            if was_replaced:
                logger.info("Ответ Совы с тегами для %s (ID: %s) исправлен по правилам тегов", sender_name, sender.id)
            chat_histories[chat_id].append({
                "role": "assistant",
                "content": ai_response,
            })
            save_history(chat_id, chat_histories[chat_id])
            await message.reply_text(ai_response)
            logger.info("Ответ отправлен для %s: %s", sender_name, ai_response[:50])
        else:
            logger.warning("Gemini не ответил для %s (ID: %s) — отвечаю шаблоном", sender_name, sender.id)
            # Чтобы Сова не молчала, если нейросеть недоступна
            await message.reply_text(get_fallback_response(text))

    except Exception as e:
        logger.error("Критическая ошибка в handle_message: %s", e, exc_info=True)
        # Пытаемся отправить сообщение об ошибке
        try:
            if update.message:
                await update.message.reply_text("🦉 Ой, что-то пошло не так... Попробуйте ещё раз!")
        except Exception:
            pass


# ─── Утреннее приветствие ─────────────────────────────────────

async def send_morning_greeting(bot) -> None:
    """Пишет утреннее приветствие в общую ветку чата."""
    chat_id = morning.MORNING_CHAT_ID
    now = datetime.now(MOSCOW_TZ)
    text = await ask_ai(morning.build_prompt(now), [], "Утро")
    text = morning.clean_morning_text(text) if text else ""
    if not text:
        logger.warning("Утреннее приветствие: Gemini не ответил — беру заготовку")
        text = morning.fallback_text()
    await bot.send_message(chat_id=chat_id, text=text)
    # Запоминаем, что Сова написала утром (чтобы могла поддержать разговор про свою игру)
    chat_histories[chat_id].append({"role": "assistant", "content": text})
    save_history(chat_id, chat_histories[chat_id])
    logger.info("Утреннее приветствие отправлено: %s", text[:60])


async def morning_loop(bot) -> None:
    """Каждый день в 8:00 МСК отправляет приветствие. Если бот был выключен в это время — пропускает день."""
    while True:
        try:
            target = morning.next_morning(datetime.now(MOSCOW_TZ))
            logger.info("Следующее утреннее приветствие: %s МСК", target.strftime("%d.%m %H:%M"))
            # Спим короткими шагами — так время не собьётся, даже если часы подскочат
            while datetime.now(MOSCOW_TZ) < target:
                await asyncio.sleep(min(30, max(1, (target - datetime.now(MOSCOW_TZ)).total_seconds())))
            # Если проспали больше 15 минут (хостинг «уснул») — день пропускаем
            if (datetime.now(MOSCOW_TZ) - target).total_seconds() > 15 * 60:
                logger.warning("Утреннее приветствие пропущено: опоздание больше 15 минут")
                continue
            await send_morning_greeting(bot)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("Ошибка утреннего приветствия: %s", e, exc_info=True)
            await asyncio.sleep(60)  # не крутимся в бесконечной ошибке
            # target уже в прошлом → следующий круг возьмёт завтрашнее утро


async def on_startup(app) -> None:
    app.bot_data["morning_task"] = asyncio.create_task(morning_loop(app.bot))


async def on_shutdown(app) -> None:
    task = app.bot_data.get("morning_task")
    if task:
        task.cancel()


# ─── Запуск ───────────────────────────────────────────────────

def main() -> None:
    if not TELEGRAM_TOKEN:
        raise RuntimeError(
            "Не задан TELEGRAM_TOKEN!\n"
            "Создай бота через @BotFather и добавь токен в .env файл:\n"
            "  TELEGRAM_TOKEN=твой_токен"
        )

    # Запускаем веб-сервер в отдельном потоке (для Railway/UptimeRobot)
    web_thread = threading.Thread(target=start_web_server, daemon=True)
    web_thread.start()

    app = ApplicationBuilder().token(TELEGRAM_TOKEN).post_init(on_startup).post_shutdown(on_shutdown).build()

    # Команды
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))

    # Текстовые сообщения
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    # Картинки, видео, документы (обрабатываем подпись)
    app.add_handler(MessageHandler(filters.PHOTO | filters.VIDEO | filters.Document.ALL, handle_message))

    # Глобальный обработчик ошибок
    async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        logger.error("Исключение при обработке обновления: %s", context.error, exc_info=context.error)

    app.add_error_handler(error_handler)

    logger.info("🦉 Сова запускается...")
    app.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,  # Пропускаем старые сообщения при перезапуске
    )


if __name__ == "__main__":
    main()
