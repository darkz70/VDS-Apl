"""Настройки официального бота заявок VDS-Apl (VoidSMP / Майнкилд).

Все изменяемые тексты, вопросы и получатели заявок собраны здесь.
На bothost.ru значения задаются в разделе «Переменные окружения» панели.
"""
from __future__ import annotations

import os


def _load_dotenv() -> None:
    """Лёгкая поддержка .env для локального запуска без python-dotenv.

    Переменные, уже заданные в окружении (например, панелью Bothost),
    имеют приоритет и не перезаписываются.
    """
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


_load_dotenv()


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    try:
        return max(0, int(raw)) if raw else default
    except ValueError:
        return default


def _admin_ids() -> tuple[int, ...]:
    """По умолчанию заявки уходят ТОЛЬКО этим двум людям."""
    raw = _env("ADMIN_IDS") or "5992994003,1787475400"
    ids = []
    for part in raw.replace(" ", "").split(","):
        if part.lstrip("-").isdigit():
            value = int(part)
            if value not in ids:
                ids.append(value)
    return tuple(ids) or (5992994003, 1787475400)


# --- Токен ---------------------------------------------------------------
# Bothost обычно подставляет BOT_TOKEN сам; для локального запуска задайте
# переменную окружения BOT_TOKEN (например, через .env при локальном запуске).
BOT_TOKEN = _env("BOT_TOKEN") or _env("TELEGRAM_BOT_TOKEN") or _env("TOKEN")

# Telegram ID администраторов, которым приходят заявки (ровно два по ТЗ)
ADMIN_IDS = _admin_ids()

# --- Хранение данных -----------------------------------------------------
# На Bothost укажите DATA_DIR=/app/data, если подключено постоянное хранилище.
DATA_DIR = _env("DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(DATA_DIR, "applications.json")
BOT_TIMEZONE = _env("BOT_TIMEZONE") or "Europe/Moscow"

# --- Брендинг ------------------------------------------------------------
COMMUNITY_NAME = _env("COMMUNITY_NAME") or "VoidSMP · Майнкилд"

# --- Проекты: контент-мейкер отмечает их отдельными кнопками --------------
# (можно отметить и VoidSMP, и Майнкилд; отдельной кнопки «оба» нет)
PROJECTS: dict[str, str] = {
    "voidsmp": "VoidSMP",
    "minkild": "Майнкилд",
}

CONTENT_MAKER = "content_maker"
HELPER = "helper"
WIKI_EDITOR = "wiki_editor"

ROLES: dict[str, dict] = {
    CONTENT_MAKER: {
        "label": "🎬 Контент мейкер",
        "title": "Контент мейкер",
        "about": "Снимаете видео, стримите или делаете посты по VoidSMP и/или Майнкилд.",
        # Порядок специально такой: сначала проект (см. экран выбора), затем
        # канал с проверкой YouTube/Twitch, потом опыт и остальное.
        "questions": [
            "Ваш канал -",
            "Сколько вы играете в майнкрафт -",
            "Ваш ник -",
            "Ваш возраст -",
            'Ваша заявка (стримерам писать тут "стримы") -',
            "Какой уровень активности стримов и/или видеороликов вы планируете на ближайшие полгода -",
        ],
    },
    HELPER: {
        "label": "🛠 Хелпер",
        "title": "Хелпер",
        "about": "Помогаете игрокам, отвечаете на вопросы и следите за порядком на серверах.",
        "questions": [
            "Ваш ник -",
            "Сколько вам лет -",
            "Ваш часовой пояс (например, UTC+3) -",
            "Сколько часов в день готовы уделять серверу -",
            "Опыт хелпера или модератора: где, как долго и что делали (если нет — «нет») -",
            "Игрок нарушает правила, а старших модераторов нет онлайн. Ваши действия -",
            "Какие команды и плагины знаете, что умеете проверять (логи, жалобы, читы) -",
        ],
    },
    WIKI_EDITOR: {
        "label": "📚 Редактор Вики (Fandom)",
        "title": "Редактор Вики (Fandom)",
        "about": "Ведёте Fandom-вики проектов: статьи, лор, персонажи, события и оформление.",
        "questions": [
            "Ваш ник -",
            "Ссылка на профиль Fandom (если нет — напишите «нет») -",
            "Сколько вам лет -",
            "Опыт редактирования вики: где, что и как долго правили (если нет — «нет») -",
            "Какие разделы хотели бы вести (лор, персонажи, события, предметы…) -",
            "Умеете ли работать с шаблонами, категориями, таблицами и источниками -",
            "Сколько часов в неделю готовы уделять вики -",
        ],
    },
}

# Подсказки под вопросом анкеты (индекс вопроса -> короткая подсказка).
HINTS: dict[str, dict[int, str]] = {
    CONTENT_MAKER: {
        0: "Только YouTube или Twitch и обязательно со ссылкой: "
           "youtube.com/@ник, youtu.be/…, twitch.tv/ник. Другие платформы не принимаются.",
        1: "Примерно: полгода, два года, с 2019-го. Если не помните — напишите «давно».",
        2: "Игровой ник, как вас зовут на сервере.",
        3: "Полных лет числом.",
        4: "Коротко о себе и о том, что хотите снимать/стримить. "
           "Стримерам здесь писать «стримы».",
        5: "Например: 2 стрима в неделю и 1 видео в месяц.",
    },
    HELPER: {
        0: "Ник в игре или имя, которым вас зовут.",
        2: "Например: UTC+3 (Москва) или UTC+1.",
        4: "Сервер, срок, обязанности. Если опыта нет — напишите «нет».",
        5: "Коротко и по шагам.",
        6: "Плагины, команды, проверки логов и жалоб.",
    },
    WIKI_EDITOR: {
        1: "Например: https://voidsmp.fandom.com/wiki/User:Ник — или «нет».",
        3: "Какая вики, какая тематика, примеры правок. Если опыта нет — «нет».",
        6: "Хотя бы примерно.",
    },
}

# Удалять сообщение пользователя с ответом: чат остаётся чистым, а сам ответ
# показывается в сообщении бота («✅ Записано: …»).
DELETE_ANSWER_MESSAGES = True

MAX_ANSWER_LEN = 450           # лимит одного ответа в анкете
MIN_ANSWER_LEN = 2
CARD_ANSWER_LIMIT = 300        # обрезка длинного ответа в карточке для админов

# --- Проверка ссылок ------------------------------------------------------
# Индексы вопросов (с нуля), где ссылка ОБЯЗАТЕЛЬНА: без неё ответ не примется.
LINK_REQUIRED: dict[str, list[int]] = {
    CONTENT_MAKER: [0],        # «Ваш канал -» — теперь первый вопрос
}
# Где ссылка ожидается, но разрешён честный ответ «нет».
LINK_OPTIONAL: dict[str, list[int]] = {
    WIKI_EDITOR: [1],          # «Ссылка на профиль Fandom ... Если нет — напишите «нет»»
}
NO_LINK_ANSWERS = (
    "нет", "нету", "нет ссылки", "нету ссылки", "ссылки нет", "ссылки нету",
    "без ссылки", "отсутствует", "не указана", "не имеется", "не имею",
    "не знаю", "пока нет", "—", "-",
)
# Для обязательной ссылки («Ваш канал» у контент-мейкера) принимаются ТОЛЬКО
# эти площадки: сам домен или его поддомены (www., m., clips. и т.д.).
# Ответ «https://youtube.com» без пути к каналу/видео тоже не считается ссылкой.
LINK_ALLOWED_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "twitch.tv",
)

# --- Антиспам: кулдаун на отправку заявок (по умолчанию 1 час) ------------
APPLICATION_COOLDOWN_SEC = _env_int("APPLICATION_COOLDOWN_SEC", 3600)

# --- Премium-эмодзи и «плоские» замены -----------------------------------
# В текстах бота можно писать токены вида :crown: — если для ключа задан ID
# премиум-эмодзи, он отправится как кастомный эмодзи (MarkdownV2: ![emoji](tg://emoji?id=...)).
# Если ID нет (или Telegram его не принял), подставится обычный символ из EMOJI_FALLBACK.
EMOJI_FALLBACK: dict[str, str] = {
    "bot": "🏛",
    "apply": "📝",
    "docs": "📚",
    "staff": "🛠",
    "check": "✅",
    "cross": "❌",
    "clock": "⏳",
    "link": "🔗",
    "fire": "🔥",
    "crown": "👑",
    "style": "🎨",
    "user": "👤",
}


def _premium_emoji() -> dict[str, str]:
    """PREMIUM_EMOJI="crown=5368324170671202286,fire=5368324170671202287"."""
    result: dict[str, str] = {}
    for pair in _env("PREMIUM_EMOJI").split(","):
        key, _, value = pair.partition("=")
        key, value = key.strip().lstrip(":").rstrip(":"), value.strip()
        if key and value.isdigit():
            result[key] = value
    return result


PREMIUM_EMOJI: dict[str, str] = _premium_emoji()

# --- Оформление кнопок ----------------------------------------------------
# Цвета кнопок Bot API 9.4 (danger/success/primary) заданы жёстко в bot.py,
# пользователь их не выбирает. Фото-обложки нет — только текст и кнопки.
# Незаконченные анкеты: пользователь может вернуться и продолжить с того же вопроса.
DRAFTS_PATH = os.path.join(DATA_DIR, "drafts.json")
DRAFT_TTL_DAYS = _env_int("DRAFT_TTL_DAYS", 7)

STATUS_LABELS = {
    "pending": "🕓 На рассмотрении",
    "approved": "✅ Принята",
    "rejected": "❌ Отклонена",
}
