"""Официальный Telegram-бот заявок VDS-Apl.

Сообщения отправляются в parse_mode=MarkdownV2: в исходниках используется
мини-разметка (**жирный**, __курсив__, `код`, [текст](ссылка), :emoji:),
которую render() превращает в MarkdownV2 с корректным экранированием.
Токены :ключ: рендерятся премиум-эмодзи, если для ключа задан ID в
PREMIUM_EMOJI; иначе подставляется обычный символ из EMOJI_FALLBACK.

Направления: Контент мейкер (VoidSMP и/или Майнкилд), Хелпер,
Редактор Вики (Fandom). Заявки уходят ТОЛЬКО администраторам из config.ADMIN_IDS.

Запуск на bothost.ru: `python bot.py` (см. README.md и bothost.json).
"""
from __future__ import annotations

import importlib.metadata
import logging
import math
import os
import re
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import requests
import telebot
from telebot import types

import config as cfg
from storage import ApplicationStore, DraftStore

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
)
log = logging.getLogger("vds-apl")

# Плейсхолдер нужен только затем, чтобы модуль можно было импортировать в тестах
# без реального токена. В main() наличие настоящего токена проверяется жёстко.
_PLACEHOLDER_TOKEN = "123456789:" + "A" * 35
bot = telebot.TeleBot(
    cfg.BOT_TOKEN or _PLACEHOLDER_TOKEN,
    parse_mode="MarkdownV2",
    skip_pending=True,
    num_threads=4,
)
store = ApplicationStore(cfg.DB_PATH)
drafts = DraftStore(cfg.DRAFTS_PATH, cfg.DRAFT_TTL_DAYS)

# Состояния анкет пользователей и отдельно — ожидание текста от админов.
_states: dict[int, dict] = {}
_admin_states: dict[int, dict] = {}
_state_lock = threading.RLock()


# =========================================================================
# Утилиты
# =========================================================================
_MD_SPECIALS = set("_*[]()~`>#+-=|{}.!\\")


def esc(value) -> str:
    """Экранирование любого текста для parse_mode=MarkdownV2."""
    text = str(value if value is not None else "")
    return "".join("\\" + ch if ch in _MD_SPECIALS else ch for ch in text)


def _escape_plain(chunk: str) -> str:
    """Экранирует «обычный» кусок, не трогая уже готовые \\-последовательности."""
    out, idx = [], 0
    while idx < len(chunk):
        ch = chunk[idx]
        if ch == "\\" and idx + 1 < len(chunk):
            out.append(chunk[idx:idx + 2])
            idx += 2
            continue
        out.append("\\" + ch if ch in _MD_SPECIALS else ch)
        idx += 1
    return "".join(out)


# Простые нежадные шаблоны: экранированные символы (\*, \_) никогда не дают
# двойных ** или __, поэтому пользовательский текст не может открыть разметку.
_TOKEN_RE = re.compile(
    r"\*\*(?P<bold>.+?)\*\*"          # **жирный**
    r"|__(?P<italic>.+?)__"            # __курсив__
    r"|`(?P<code>[^`\\\n]+)`"          # `код` (без \ — экранированный ` не станет кодом)
    r"|\[(?P<label>.+?)\]\((?P<url>[^)\s]+)\)"  # [текст](ссылка)
    r"|:(?P<emoji>[a-z_]+):",          # :crown: — премиум-эмодзи
    re.DOTALL,
)


def render(text: str, premium: bool = True) -> str:
    """Мини-Markdown -> MarkdownV2: **b**, __i__, `code`, [t](url), :emoji:."""
    text = str(text or "")
    out, pos = [], 0
    for match in _TOKEN_RE.finditer(text):
        out.append(_escape_plain(text[pos:match.start()]))
        bold = match.group("bold")
        italic = match.group("italic")
        code = match.group("code")
        label = match.group("label")
        url = match.group("url")
        emoji = match.group("emoji")
        if bold is not None:
            # внутри **…** символы всё равно нужно экранировать: Telegram
            # требует \. и вне, и внутри сущностей (кроме кода)
            out.append("*" + _escape_plain(bold) + "*")
        elif italic is not None:
            out.append("_" + _escape_plain(italic) + "_")
        elif code is not None:
            out.append("`" + code.replace("\\", "\\\\").replace("`", "\\`") + "`")
        elif label is not None:
            safe_url = url.replace("\\", "\\\\").replace(")", "\\)")
            out.append("[" + _escape_plain(label) + "](" + safe_url + ")")
        else:
            fallback = cfg.EMOJI_FALLBACK.get(emoji, "")
            emoji_id = cfg.PREMIUM_EMOJI.get(emoji)
            if emoji_id and premium:
                out.append(f"![{fallback}](tg://emoji?id={emoji_id})")
            else:
                out.append(_escape_plain(fallback))
        pos = match.end()
    out.append(_escape_plain(text[pos:]))
    return "".join(out)


_PREMIUM_TAG_RE = re.compile(r"!\[([^\]]*)\]\(tg://emoji\?id=\d+\)")


def strip_premium(text: str) -> str:
    """Убирает кастомные эмодзи, если Telegram их отклонил (нет Premium)."""
    return _PREMIUM_TAG_RE.sub(lambda m: m.group(1), render(text, premium=False))


def plain_text(text: str) -> str:
    """Мини-разметка -> обычный читаемый текст (без parse_mode)."""
    text = str(text or "")
    out, pos = [], 0
    for match in _TOKEN_RE.finditer(text):
        out.append(_unescape(text[pos:match.start()]))
        bold = match.group("bold")
        italic = match.group("italic")
        code = match.group("code")
        label = match.group("label")
        url = match.group("url")
        emoji = match.group("emoji")
        if bold is not None:
            out.append(_unescape(bold))
        elif italic is not None:
            out.append(_unescape(italic))
        elif code is not None:
            out.append(_unescape(code))
        elif label is not None:
            out.append(f"{_unescape(label)} ({url})")
        else:
            out.append(cfg.EMOJI_FALLBACK.get(emoji, ""))
        pos = match.end()
    out.append(_unescape(text[pos:]))
    return "".join(out)


def _unescape(chunk: str) -> str:
    return re.sub(r"\\(.)", r"\1", chunk, flags=re.DOTALL)


def _keyboard_buttons(kb) -> list:
    return [button for row in (getattr(kb, "keyboard", None) or []) for button in row]


def _keyboard_has_style(kb) -> bool:
    return any(getattr(button, "style", None) for button in _keyboard_buttons(kb))


def _without_styles(kb):
    """Копия клавиатуры без цветов — на случай, если Telegram их не принял."""
    try:
        data = kb.to_dict()
    except Exception:  # noqa: BLE001 — экзотическая клавиатура: отдаём как есть
        return kb
    for row in data.get("inline_keyboard", []):
        for button in row:
            button.pop("style", None)
    try:
        return types.InlineKeyboardMarkup.de_json(data)
    except Exception:  # noqa: BLE001
        return kb


def _call_without_parse_mode_call(call, text: str, kwargs: dict):
    """Последний рубеж: отправляем обычный текст без разметки."""
    old_mode = getattr(bot, "parse_mode", None)
    bot.parse_mode = None
    try:
        return call(text, kwargs)
    finally:
        bot.parse_mode = old_mode


def _call_without_parse_mode(func, args: tuple, text: str, kwargs: dict):
    return _call_without_parse_mode_call(
        lambda body, extra: func(*args, body, **extra), text, kwargs
    )


def _is_formatting_error(exc: Exception) -> bool:
    description = str(exc).lower()
    return any(marker in description for marker in (
        "parse entities", "can't parse", "can't find end", "unsupported start tag",
        "style", "button", "emoji", "entity",
    ))


_last_fallback: str | None = None


def _note_fallback(step: int, total: int, error: Exception | None) -> None:
    """Запоминаем, что сообщение ушло упрощённым: видно в /diag."""
    global _last_fallback
    _last_fallback = f"{step}/{total}: {error}"


def _send_with_fallbacks(call, text: str, kwargs: dict):
    """Отправка с пошаговым упрощением, чтобы сообщение не терялось.

    Порядок откатов выбран так, чтобы как можно дольше сохранять оформление:
    1. премиум-эмодзи + цветные кнопки + MarkdownV2;
    2. без премиум-эмодзи (если они настроены);
    3. обычный текст без разметки, но **с цветными кнопками**;
    4. обычный текст + кнопки без цветов;
    5. обычный текст вообще без клавиатуры.

    Ошибки, не связанные с оформлением (бот заблокирован, чат не найден),
    сразу пробрасываются наверх.
    """
    kb = kwargs.get("reply_markup")
    has_style = kb is not None and _keyboard_has_style(kb)
    no_style = (
        {**kwargs, "reply_markup": _without_styles(kb)} if has_style else dict(kwargs)
    )
    no_kb = {key: value for key, value in kwargs.items() if key != "reply_markup"}
    plain = plain_text(text)

    attempts: list[tuple[str, dict, bool]] = [(render(text), dict(kwargs), False)]
    if cfg.PREMIUM_EMOJI:
        attempts.append((strip_premium(text), dict(kwargs), False))
    attempts.append((plain, dict(kwargs), True))
    if has_style:
        attempts.append((plain, no_style, True))
    if kb is not None:
        # совсем крайний случай: клавиатура отклонена — доставляем хотя бы текст
        attempts.append((plain, no_kb, True))

    last_error: Exception | None = None
    for index, (body, extra, no_parse_mode) in enumerate(attempts):
        try:
            result = (
                _call_without_parse_mode_call(call, body, extra)
                if no_parse_mode else call(body, extra)
            )
            if index:
                _note_fallback(index + 1, len(attempts), last_error)
            return result
        except telebot.apihelper.ApiTelegramException as exc:
            if not _is_formatting_error(exc):
                raise
            last_error = exc
            log.warning(
                "Отправка не удалась (%s), пробую вариант %s/%s",
                exc, index + 2, len(attempts),
            )
    if last_error is not None:
        _note_fallback(len(attempts), len(attempts), last_error)
    raise last_error


def _send_rendered(func, args: tuple, text: str, kwargs: dict):
    return _send_with_fallbacks(lambda body, extra: func(*args, body, **extra), text, kwargs)


def send_msg(chat_id: int, text: str, **kwargs):
    return _send_rendered(bot.send_message, (chat_id,), text, kwargs)


# --- Диагностика ошибок ---------------------------------------------------
_last_error: str = ""
_error_reported_at: dict[str, float] = {}


# Версия сборки: меняется при каждом заметном обновлении кода, чтобы по /diag
# было видно, что на хостинге действительно новый файл, а не старый.
BOT_VERSION = "2026.11.10.7"


def build_stamp() -> str:
    """Версия + время изменения bot.py — помогает отличить старую сборку."""
    try:
        changed = datetime.fromtimestamp(
            os.path.getmtime(os.path.abspath(__file__))
        ).strftime("%d.%m.%Y %H:%M")
    except OSError:
        changed = "?"
    return f"{BOT_VERSION} · файл от {changed}"


def _lib_version() -> str:
    try:
        return importlib.metadata.version("pyTelegramBotAPI")
    except Exception:  # noqa: BLE001
        return "unknown"


def _supports_button_style() -> bool:
    """Умеет ли установленная версия библиотеки передавать цвет кнопок."""
    try:
        types.InlineKeyboardButton(text="t", callback_data="c", style="primary")
        return True
    except Exception:  # noqa: BLE001
        return False


def _notify_error(exception: Exception) -> None:
    """Пишем администраторам о падении обработчика (не чаще раза в 5 минут)."""
    key = f"{type(exception).__name__}:{str(exception)[:80]}"
    now = time.monotonic()
    last = _error_reported_at.get(key)
    # именно None, а не 0.0: на свежем контейнере monotonic() ещё маленький
    if last is not None and now - last < 300:
        return
    _error_reported_at[key] = now
    text = (
        "⚠️ Ошибка в боте\n"
        f"{type(exception).__name__}: {str(exception)[:600]}\n\n"
        "Подробности — в логах Bothost. /diag — диагностика."
    )
    for admin_id in cfg.ADMIN_IDS:
        try:
            _call_without_parse_mode(bot.send_message, (admin_id,), text, {})
        except Exception:  # noqa: BLE001 — нечего делать, если админ недоступен
            log.exception("Не удалось сообщить об ошибке админу %s", admin_id)


class _ErrorReporter(telebot.ExceptionHandler):
    def handle(self, exception):
        return report_exception(exception)


# --- один экземпляр бота и понятная ошибка 409 -----------------------------

LOCK_PATH = os.path.join(cfg.DATA_DIR, "bot.lock")
_instance_lock = None


def acquire_instance_lock(path: str = LOCK_PATH):
    """Блокировка на файле в DATA_DIR: второй процесс не начнёт поллинг.

    Возвращает открытый файл (держать ссылку, пока жив процесс) либо None,
    если платформа не поддерживает fcntl. Если блокировка занята — ждём,
    пока первый экземпляр не остановится, и подхватываем работу.
    """
    global _instance_lock
    try:
        import fcntl
    except ImportError:  # Windows/локальная разработка — блокировка не нужна
        return None
    try:
        handle = open(path, "a+", encoding="utf-8")
    except OSError as exc:
        log.warning("Не удалось открыть файл блокировки %s: %s", path, exc)
        return None
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.warning(
            "Уже работает другой экземпляр бота (блокировка %s). "
            "Ждём, пока он остановится — второй поллинг получит 409 Conflict.",
            path,
        )
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        except OSError as exc:
            log.error("Не удалось дождаться блокировки: %s", exc)
            return None
        log.info("Блокировка освободилась — продолжаем работу")
    _instance_lock = handle
    return handle


_conflict_reported = False


def notify_conflict() -> None:
    """Один раз за запуск объясняем админам, что такое 409 Conflict."""
    global _conflict_reported
    if _conflict_reported:
        return
    _conflict_reported = True
    text = (
        "⚠️ Telegram: код 409 Conflict\n"
        "Бот получает обновления из двух мест одновременно.\n\n"
        "Проверьте на Bothost: не запущен ли проект дважды (основной процесс + "
        "второй процесс/воркер), нет ли второй копии проекта и не запущен ли "
        "этот же токен локально. Оставьте один экземпляр и перезапустите его."
    )
    for admin_id in cfg.ADMIN_IDS:
        try:
            _call_without_parse_mode(bot.send_message, (admin_id,), text, {})
        except Exception:  # noqa: BLE001 — нечего делать, если админ недоступен
            log.exception("Не удалось сообщить о 409 админу %s", admin_id)


class _ConflictCatcher(logging.Handler):
    """telebot глушит 409 внутри infinity_polling — ловим его в логах."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001
            return
        if "409" not in message and "Conflict" not in message:
            return
        notify_conflict()


def install_conflict_catcher() -> None:
    telebot.logger.addHandler(_ConflictCatcher(level=logging.ERROR))


NETWORK_ERRORS = (
    requests.exceptions.RequestException,
    TimeoutError,
)


def is_network_error(exception: BaseException) -> bool:
    """Сетевые сбои Telegram — не баг бота: их нечего слать админам."""
    return isinstance(exception, NETWORK_ERRORS)


def report_exception(exception: Exception) -> bool:
    """Глобальный обработчик: логируем, сообщаем админам, не роняем поллинг."""
    global _last_error
    _last_error = f"{type(exception).__name__}: {str(exception)[:300]}"
    if is_network_error(exception):
        # ReadTimeout/ConnectionError случаются на любом хостинге — пишем в лог,
        # в личку админам не шлём, иначе бот засыпает их «ошибками» о сети.
        log.warning("Сетевая ошибка Telegram: %s", exception)
        return True
    log.exception("Ошибка при обработке обновления", exc_info=exception)
    _notify_error(exception)
    return True


bot.exception_handler = _ErrorReporter()


def edit_msg(text: str, **kwargs):
    return _send_rendered(bot.edit_message_text, (), text, kwargs)


def _tz():
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(cfg.BOT_TIMEZONE)
    except Exception:
        return timezone(timedelta(hours=3))


def now_iso() -> str:
    return datetime.now(_tz()).isoformat(timespec="seconds")


def fmt_dt(value: str | None) -> str:
    if not value:
        return "—"
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_tz()).strftime("%d.%m.%Y %H:%M %Z")
    except (ValueError, TypeError):
        return str(value)


# Проверяем НАЛИЧИЕ ссылки в тексте (не доступность сайта — бот не делает
# сетевых запросов). Для необязательной ссылки (профиль Fandom) подходит любая
# ссылка, для канала контент-мейкера — только YouTube / Twitch.
_URL_RE = re.compile(
    r"(?:https?://|www\.)\S+\.[^\s]*"
    r"|(?:\b[\w-]+\.)+[a-zа-яё]{2,}(?:/[^\s]*)?",
    re.IGNORECASE,
)


def _link_hosts(text: str) -> list[tuple[str, str]]:
    """Достаёт из текста пары (хост, путь) для всех похожих на URL токенов."""
    hosts = []
    for token in re.findall(r"\S+", text or ""):
        candidate = token.strip(".,;:!?()[]{}<>\"'«»")
        if not candidate:
            continue
        if "://" not in candidate:
            candidate = "https://" + candidate
        try:
            parsed = urlparse(candidate)
            host = (parsed.hostname or "").lower()
        except ValueError:
            continue
        if host and "." in host:
            hosts.append((host, parsed.path or ""))
    return hosts


def _host_allowed(host: str, allowed: tuple[str, ...] | list[str]) -> bool:
    return any(host == domain or host.endswith("." + domain) for domain in allowed)


def has_link(text: str, allowed_domains=None, require_path: bool = False) -> bool:
    """Есть ли в тексте ссылка.

    allowed_domains=None — любая ссылка; иначе только указанные домены
    (и их поддомены). require_path требует путь к каналу/видео, а не голый домен.
    """
    if allowed_domains is None:
        return bool(_URL_RE.search(text or ""))
    for host, path in _link_hosts(text):
        if _host_allowed(host, allowed_domains):
            if not require_path or path.strip("/"):
                return True
    return False


def link_mode(role_key: str, question_index: int) -> str | None:
    if question_index in cfg.LINK_REQUIRED.get(role_key, []):
        return "required"
    if question_index in cfg.LINK_OPTIONAL.get(role_key, []):
        return "optional"
    return None


def link_error(role_key: str, question_index: int, text: str) -> str | None:
    """Возвращает текст ошибки, если ссылка обязательна/ожидается, но её нет."""
    mode = link_mode(role_key, question_index)
    if not mode:
        return None
    cleaned = text.strip().lower().rstrip(".! ")
    if mode == "optional":
        if cleaned in cfg.NO_LINK_ANSWERS or has_link(text):
            return None
        return (
            "📎 Похоже, в ответе нет ссылки. Пришлите ссылку на профиль "
            "(https://..., fandom.com/...) или напишите «нет»."
        )
    # Обязательная ссылка на канал: только YouTube и Twitch, с путём к каналу.
    if has_link(
        text,
        allowed_domains=cfg.LINK_ALLOWED_DOMAINS,
        require_path=True,
    ):
        return None
    return (
        "🔗 **Нужна ссылка на канал: только YouTube или Twitch**.\n\n"
        "Например:\n"
        "`https://youtube.com/@ваш_канал`\n"
        "`https://youtu.be/...`\n"
        "`https://twitch.tv/ваш_канал`\n\n"
        "Ссылки на Telegram, VK, TikTok и другие площадки не принимаются. "
        "Отправьте ответ ещё раз."
    )


def last_submission_time(uid: int):
    """Время последней отправленной заявки пользователя (или None)."""
    latest = None
    for app in store.by_user(uid):
        raw = app.get("created_at")
        if not raw:
            continue
        try:
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            continue
        if latest is None or dt > latest:
            latest = dt
    return latest


def cooldown_left(uid: int) -> int:
    """Сколько секунд осталось до следующей заявки (0 = можно отправлять)."""
    limit = cfg.APPLICATION_COOLDOWN_SEC
    if limit <= 0:
        return 0
    last = last_submission_time(uid)
    if not last:
        return 0
    elapsed = (datetime.now(_tz()) - last.astimezone(_tz())).total_seconds()
    left = limit - elapsed
    return min(limit, int(left)) if left > 0 else 0


def cooldown_text(left: int) -> str:
    minutes = max(1, math.ceil(left / 60))
    until = (datetime.now(_tz()) + timedelta(seconds=left)).strftime("%H:%M %Z")
    return (
        "⏳ **Отправлять заявки можно не чаще одного раза в час.**\n\n"
        f"До следующей заявки осталось ≈{minutes} мин. "
        f"(можно после {esc(until)}).\n\n"
        "Это защита от спама. 📂 /my — статус предыдущей заявки."
    )


def show_blocked(uid: int, st: dict, text: str) -> None:
    show_screen(uid, st, text, markup([
        [("📂 Мои заявки", "menu:my")],
        [("🏠 Главное меню", "menu:main", None)],
    ], uid), "menu")


def user_info(user) -> dict[str, str]:
    full_name = getattr(user, "full_name", "") or " ".join(
        filter(None, [getattr(user, "first_name", ""), getattr(user, "last_name", "")])
    )
    return {
        "username": (getattr(user, "username", "") or "").lstrip("@"),
        "full_name": full_name or "Без имени",
    }


def project_labels(keys: list[str]) -> str:
    return esc(", ".join(cfg.PROJECTS.get(k, k) for k in keys)) or "—"


def markup(rows, uid: int | None = None) -> types.InlineKeyboardMarkup:
    """Inline-клавиатура. Цвет кнопки задаётся в кортеже: (текст, data, style).

    style: ``primary`` (синий), ``success`` (зелёный), ``danger`` (красный)
    или ``None`` — обычная кнопка. Пользователь цвет не выбирает, он зашит
    в логику экрана (Bot API 9.4).
    """
    kb = types.InlineKeyboardMarkup()
    for row in rows:
        buttons = []
        for item in row:
            text, data = item[0], item[1]
            style = item[2] if len(item) > 2 else None
            if style is None:
                buttons.append(types.InlineKeyboardButton(text=text, callback_data=data))
            else:
                buttons.append(
                    types.InlineKeyboardButton(text=text, callback_data=data, style=style)
                )
        kb.row(*buttons)
    return kb


def progress_bar(done: int, total: int, width: int = 10) -> str:
    """Полоса прогресса анкеты: ▰▰▰▱▱▱▱▱▱▱."""
    total = max(1, total)
    filled = max(0, min(width, round(width * done / total)))
    return "▰" * filled + "▱" * (width - filled)


def get_state(uid: int) -> dict | None:
    with _state_lock:
        st = _states.get(uid)
        return dict(st) if st else None


def set_state(uid: int, state: dict) -> None:
    with _state_lock:
        _states[uid] = state


def clear_state(uid: int) -> None:
    with _state_lock:
        _states.pop(uid, None)


def get_admin_state(uid: int) -> dict | None:
    with _state_lock:
        st = _admin_states.get(uid)
        return dict(st) if st else None


def set_admin_state(uid: int, state: dict) -> None:
    with _state_lock:
        _admin_states[uid] = state


def clear_admin_state(uid: int) -> None:
    with _state_lock:
        _admin_states.pop(uid, None)


def is_admin(uid: int) -> bool:
    return uid in cfg.ADMIN_IDS


def _edit_or_send(chat_id: int, message_id: int | None, text: str, kb) -> int:
    """Одно «живое» сообщение-меню на пользователя."""
    if message_id:
        try:
            edit_msg(
                text,
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=kb,
                    )
            return message_id
        except Exception as exc:  # noqa: BLE001 — сетевые/API ошибки не должны ломать сценарий
            if "message is not modified" in str(exc).lower():
                return message_id
            log.warning("Не удалось отредактировать сообщение %s: %s", message_id, exc)
    msg = send_msg(chat_id, text, reply_markup=kb)
    return msg.message_id


def show_screen(uid: int, st: dict, text: str, kb, flow: str) -> None:
    st["flow"] = flow
    st["message_id"] = _edit_or_send(uid, st.get("message_id"), text, kb)
    set_state(uid, st)


# =========================================================================
# Тексты и клавиатуры
# =========================================================================
DIVIDER = "─" * 18


def header(title: str, subtitle: str = "") -> str:
    line = f"**{title}**\n{DIVIDER}"
    return f"{line}\n{subtitle}" if subtitle else line


def main_menu_text(uid: int | None = None, draft: dict | None = None) -> str:
    draft_block = ""
    if draft:
        draft_block = (
            f"{DIVIDER}\n"
            "📝 **Незаконченная заявка**\n"
            f"{draft_progress(draft)}\n"
            "Черновик сохранён — можно продолжить с того же вопроса.\n\n"
        )
    return (
        f":bot: **Официальный бот заявок**\n"
        f"{DIVIDER}\n"
        f"**{esc(cfg.COMMUNITY_NAME)}** · набор в команду открыт\n\n"
        "🎬 **Контент мейкер** — VoidSMP и/или Майнкилд\n"
        "🛠 **Хелпер** — помощь игрокам и порядок на сервере\n"
        "📚 **Редактор Вики (Fandom)** — статьи, лор и оформление\n"
        f"{DIVIDER}\n"
        + draft_block
        + "Заявку видят только два администратора, ответ придёт в этот чат.\n\n"
        "Нажмите «Подать заявку», чтобы начать."
    )


def main_menu_kb(uid: int | None = None, draft: dict | None = None):
    rows = []
    if draft:
        rows.append([("▶️ Продолжить заявку", "menu:resume", "success")])
    rows += [
        [("📝 Подать заявку", "menu:apply", "primary")],
        [("📂 Мои заявки", "menu:my", "success"),
         ("❓ Как это работает", "menu:help", "danger")],
        [("ℹ️ О проектах", "menu:about")],
    ]
    return markup(rows, uid)


def show_main(uid: int, st: dict) -> None:
    draft = drafts.get(uid)
    show_screen(uid, st, main_menu_text(uid, draft), main_menu_kb(uid, draft), "menu")


def show_roles(uid: int, st: dict) -> None:
    st.pop("role", None)
    st.pop("projects", None)
    st.pop("answers", None)
    st.pop("step", None)
    st.pop("edit", None)
    lines = [
        header("📝 Выберите направление", "Шаг 1 из 2 · анкета займёт 2–3 минуты"),
        "",
    ]
    for number, role in zip(["1️⃣", "2️⃣", "3️⃣"], cfg.ROLES.values()):
        lines += [f"{number} {esc(role['label'])}", f"     __{esc(role['about'])}__", ""]
    lines.append("__Один человек может подать заявку только в одно направление за раз.__")
    kb = markup([
        [("🎬 Контент мейкер", f"role:{cfg.CONTENT_MAKER}", "primary")],
        [("🛠 Хелпер", f"role:{cfg.HELPER}", "success")],
        [("📚 Редактор Вики (Fandom)", f"role:{cfg.WIKI_EDITOR}", "danger")],
        [("◀️ Назад", "menu:main", None)],
    ], uid)
    show_screen(uid, st, "\n".join(lines), kb, "roles")


def show_projects(uid: int, st: dict, selected: list[str]) -> None:
    chosen = project_labels(selected) if selected else "__пока ничего__"
    text = "\n".join([
        header("🎬 Контент мейкер", "Шаг 1 из 2 · выберите проекты"),
        "",
        "Отметьте проект(ы), для которых хотите создавать контент:",
        "VoidSMP и Майнкилд можно выбрать вместе — нажмите обе кнопки.",
        "",
        f"**Выбрано:** {chosen}",
        "",
        "__Нажатие переключает проект, «Продолжить» открывает анкету.__",
    ])
    rows = []
    for key, label in cfg.PROJECTS.items():
        if key in selected:
            rows.append([(f"✅ {label}", f"proj:toggle:{key}", "success")])
        else:
            rows.append([(f"▫️ {label}", f"proj:toggle:{key}", None)])
    rows += [
        [("▶️ Продолжить", "proj:next", "success")],
        [("◀️ К направлениям", "nav:roles", None)],
    ]
    st["projects"] = list(selected)
    show_screen(uid, st, text, markup(rows, uid), "projects")


def show_help(uid: int, st: dict) -> None:
    text = "\n".join([
        header("❓ Как подать заявку", "Четыре простых шага"),
        "",
        "1️⃣ «Подать заявку» → выберите направление.",
        "2️⃣ Для **Контент мейкера** отметьте VoidSMP и/или Майнкилд (можно оба).",
        "3️⃣ Ответьте на вопросы анкеты текстовыми сообщениями.",
        "4️⃣ Проверьте ответы и нажмите «Отправить».",
        "",
        f"{DIVIDER}",
        "🔗 В вопросе про канал нужна ссылка только на **YouTube или Twitch**.",
        "⏳ Отправлять заявки можно **не чаще раза в час** — защита от спама.",
        "💾 Черновик анкеты сохраняется: можно закрыть чат и продолжить позже.",
        "✏️ На проверке любой ответ можно исправить кнопкой «✏️ N».",
        "",
        "**Команды**",
        "/start — главное меню",
        "/my — мои заявки и их статусы",
        "/cancel — отменить заполнение",
        "/help — эта справка",
        "",
        "__Пока заявка на рассмотрении, подать вторую нельзя.__",
    ])
    show_screen(uid, st, text, markup([[("◀️ В меню", "menu:main")]], uid), "menu")


def show_about(uid: int, st: dict) -> None:
    text = "\n".join([
        header(f"ℹ️ О проектах {cfg.COMMUNITY_NAME}"),
        "",
        "Это официальный бот для набора в команду. Мы ищем:",
        "",
        "🎬 **Контент мейкеров** — видео, стримы и посты по VoidSMP и Майнкилд "
        "(можно выбрать оба проекта).",
        "🛠 **Хелперов** — помощь игрокам, ответы на вопросы, порядок на сервере.",
        "📚 **Редакторов Вики** — ведение Fandom-вики: лор, персонажи, события, "
        "оформление.",
        "",
        "__Анкета не публикуется: её видят только два администратора.__",
    ])
    show_screen(uid, st, text, markup([[("◀️ В меню", "menu:main")]], uid), "menu")


def show_my(uid: int, st: dict) -> None:
    apps = store.by_user(uid)
    if not apps:
        text = "\n".join([
            header("📂 Мои заявки"),
            "",
            "У вас пока нет заявок.",
            "Нажмите «Подать заявку», чтобы отправить первую.",
        ])
    else:
        lines = [header("📂 Мои заявки"), ""]
        for app in sorted(apps, key=lambda a: a["id"], reverse=True)[:10]:
            role = cfg.ROLES.get(app["role"], {}).get("label", app["role"])
            lines.append(
                f"№{app['id']:04d} · {esc(role)}\n"
                f"     {esc(cfg.STATUS_LABELS.get(app['status'], app['status']))} · "
                f"{esc(fmt_dt(app.get('created_at')))}"
            )
        left = cooldown_left(uid)
        if left:
            lines += ["", f"⏳ Следующую заявку можно отправить примерно через "
                          f"{max(1, math.ceil(left / 60))} мин."]
        lines += ["", "__Решение по заявке приходит в этот чат автоматически.__"]
        text = "\n".join(lines)
    show_screen(uid, st, text, markup([
        [("📝 Подать заявку", "menu:apply", "success")],
        [("◀️ В меню", "menu:main")],
    ], uid), "menu")


# =========================================================================
# Анкета: вопросы, черновик, проверка и отправка
# =========================================================================
def draft_progress(draft: dict) -> str:
    """Короткая строка о состоянии черновика для главного меню."""
    role = cfg.ROLES.get(draft.get("role") or "", {})
    total = len(role.get("questions") or []) or 0
    step = min(int(draft.get("step") or 0), max(0, total - 1))
    answered = len([a for a in draft.get("answers") or [] if a])
    return (
        f"{esc(role.get('label', 'Заявка'))} · вопрос {step + 1} из {total} · "
        f"отвечено {answered} из {total}"
    )


def save_draft(uid: int, st: dict) -> None:
    """Черновик сохраняется после каждого ответа и переживает рестарт бота."""
    if not st.get("role") or st["role"] not in cfg.ROLES:
        return
    drafts.save(
        uid,
        role=st["role"],
        projects=list(st.get("projects") or []),
        answers=list(st.get("answers") or []),
        step=int(st.get("step") or 0),
    )


def start_form(uid: int, st: dict, role_key: str, projects: list[str],
               answers: list | None = None, step: int = 0) -> None:
    role = cfg.ROLES[role_key]
    answers = list(answers or [])
    answers += [None] * (len(role["questions"]) - len(answers))
    st.update({
        "role": role_key,
        "projects": list(projects),
        "step": max(0, min(int(step), len(role["questions"]) - 1)),
        "answers": answers,
        "edit": False,
    })
    set_state(uid, st)
    save_draft(uid, st)
    show_question(uid, st)


def delete_user_message(chat_id: int, message_id: int | None) -> None:
    """Убираем из чата сообщение с ответом — оно уже сохранено в анкете."""
    if not cfg.DELETE_ANSWER_MESSAGES or not message_id:
        return
    try:
        bot.delete_message(chat_id, message_id)
    except Exception as exc:  # noqa: BLE001 — старше 48 ч клиент удалить не даст
        log.debug("Не удалось удалить сообщение %s: %s", message_id, exc)


def show_question(uid: int, st: dict, note: str | None = None) -> None:
    role = cfg.ROLES[st["role"]]
    idx = st["step"]
    total = len(role["questions"])
    question = role["questions"][idx]
    percent = round((idx + 1) * 100 / max(1, total))
    lines = [
        header(f"📝 {role['title']}",
               f"Шаг 2 из 2 · вопрос {idx + 1} из {total}"),
    ]
    if st.get("projects"):
        lines.append(f"**Проекты:** {project_labels(st['projects'])}")
    lines += [
        "",
        f"{progress_bar(idx + 1, total)} **Вопрос {idx + 1} из {total}** · {percent}%",
        f"{DIVIDER}",
        f"**{esc(question)}**",
    ]
    if note:
        # Ответ уже сохранён и показан здесь — само сообщение пользователя удалено
        lines += ["", f":check: **Записано:** {esc(note)}"]
    hint = (cfg.HINTS.get(st["role"]) or {}).get(idx)
    if hint:
        lines += ["", f"💡 __{esc(hint)}__"]
    previous = st["answers"][idx]
    if previous:
        lines += ["", f"__Сейчас записано:__ {esc(previous[:200])}"]
    lines += [
        "",
        f"__Пришлите ответ одним сообщением (до {cfg.MAX_ANSWER_LEN} символов). "
        "Черновик сохраняется автоматически, /cancel — отменить.__",
    ]
    if st.get("edit"):
        first = ("◀️ К проверке", "form:preview", None)
    else:
        first = ("◀️ Назад", "form:back", None)
    kb = markup([
        [first, ("❌ Отмена", "form:cancel", "danger")],
    ], uid)
    show_screen(uid, st, "\n".join(lines), kb, "form")


def summary(st: dict) -> str:
    role = cfg.ROLES[st["role"]]
    lines = [f"**Направление:** {esc(role['label'])}"]
    if st.get("projects"):
        lines.append(f"**Проекты:** {project_labels(st['projects'])}")
    lines += ["", DIVIDER, ""]
    for idx, question in enumerate(role["questions"]):
        answer = st["answers"][idx] or "—"
        lines += [
            f"{idx + 1}. **{esc(question)}**",
            f"     {esc(answer)}",
            "",
        ]
    return "\n".join(lines).strip()


def edit_row(total: int) -> list[list[tuple[str, str, str]]]:
    """Кнопки «изменить ответ N» — по три в ряд."""
    rows: list[list[tuple[str, str, str]]] = []
    row: list[tuple[str, str, str]] = []
    for idx in range(total):
        row.append((f"✏️ {idx + 1}", f"form:edit:{idx}", None))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return rows


def show_preview(uid: int, st: dict) -> None:
    role = cfg.ROLES[st["role"]]
    total = len(role["questions"])
    answered = len([a for a in st["answers"] if a])
    text = "\n".join([
        header("🔍 Проверьте заявку перед отправкой",
               f"Отвечено {answered} из {total} · всё можно исправить"),
        "",
        summary(st),
        "",
        "__Нажмите «✏️ N», чтобы изменить конкретный ответ. "
        "Заявку увидят только администраторы.__",
    ])
    kb = markup(
        [[("📨 Отправить заявку", "form:submit", "success")]]
        + edit_row(total)
        + [
            [("✏️ Заполнить заново", "form:restart", None)],
            [("❌ Отмена", "form:cancel", "danger")],
        ],
        uid,
    )
    show_screen(uid, st, text, kb, "preview")


def handle_form_answer(message, st: dict, text: str) -> None:
    uid = message.from_user.id
    if len(text) < cfg.MIN_ANSWER_LEN:
        send_msg(uid, "Ответ слишком короткий — напишите чуть подробнее 🙂")
        return
    if len(text) > cfg.MAX_ANSWER_LEN:
        send_msg(
            uid,
            f"Слишком длинный ответ. Сократите до {cfg.MAX_ANSWER_LEN} символов "
            "и отправьте ещё раз.",
        )
        return
    link_problem = link_error(st["role"], st["step"], text)
    if link_problem:
        send_msg(uid, link_problem)
        return
    total = len(cfg.ROLES[st["role"]]["questions"])
    st["answers"][st["step"]] = text
    saved = text if len(text) <= cfg.CARD_ANSWER_LIMIT else text[:cfg.CARD_ANSWER_LIMIT] + "…"
    save_draft(uid, st)
    delete_user_message(message.chat.id, message.message_id)
    if st.get("edit"):
        # Правка отдельного ответа: возвращаемся к проверке заявки.
        st["edit"] = False
        show_preview(uid, st)
        return
    st["step"] += 1
    if st["step"] >= total:
        show_preview(uid, st)
    else:
        save_draft(uid, st)
        show_question(uid, st, note=saved)


def submit_application(uid: int, st: dict) -> None:
    if store.pending_for_user(uid):
        show_screen(
            uid, st,
            "⏳ У вас уже есть заявка на рассмотрении. Дождитесь решения — "
            "оно придёт в этот чат.\n\n📂 /my — статус заявки",
            markup([[("◀️ В меню", "menu:main", None)]], uid),
            "menu",
        )
        return
    left = cooldown_left(uid)
    if left:
        show_blocked(uid, st, cooldown_text(left))
        return
    role = cfg.ROLES[st["role"]]
    person = st.get("user") or {"username": "", "full_name": "Без имени"}
    app = store.create(
        user_id=uid,
        username=person.get("username", ""),
        full_name=person.get("full_name", "Без имени"),
        role=st["role"],
        projects=list(st.get("projects") or []),
        answers=[
            {"q": q, "a": st["answers"][i] or ""}
            for i, q in enumerate(role["questions"])
        ],
        created_at=now_iso(),
    )
    drafts.delete(uid)
    notify_admins(app)
    number = f"№{app['id']:04d}"
    text = "\n".join([
        header(f"✅ Заявка {number} отправлена!", "Спасибо, что хотите в команду"),
        "",
        f"**Направление:** {esc(role['label'])}",
        *([f"**Проекты:** {project_labels(app['projects'])}"] if app["projects"] else []),
        "",
        "Заявку рассматривают два администратора. Как только будет решение, "
        "бот напишет сюда.",
        "",
        "📂 /my — статус заявки",
    ])
    # Редактируем то же сообщение в подтверждение — меню остаётся «живым».
    message_id = st.get("message_id")
    st.clear()
    st.update({"flow": "menu", "message_id": message_id, "user": person})
    show_screen(uid, st, text, markup([
        [("🏠 Главное меню", "menu:main")],
        [("📂 Мои заявки", "menu:my", None)],
    ], uid), "menu")
    log.info("Новая заявка %s от %s (%s)", number, uid, app["role"])


# =========================================================================
# Рассылка администраторам и решения
# =========================================================================
def format_application(app: dict) -> str:
    """Карточка заявки для администраторов: заявитель, анкета, статус."""
    role = cfg.ROLES.get(app["role"], {"label": app["role"]})
    username = f" @{esc(app['username'])}" if app.get("username") else ""
    answers = app.get("answers") or []
    lines = [
        f"🆕 **Заявка №{app['id']:04d}** · {esc(role['label'])}",
        DIVIDER,
        f"👤 [{esc(app.get('full_name'))}](tg://user?id={app['user_id']}){username}",
        f"🆔 `{app['user_id']}`",
        f"🕓 {esc(fmt_dt(app.get('created_at')))}",
    ]
    if app.get("projects"):
        lines.append(f"🎬 **Проекты:** {project_labels(app['projects'])}")
    lines += ["", f"**Анкета** · вопросов: {len(answers)}", ""]
    for idx, item in enumerate(answers, 1):
        answer = str(item.get("a", "")) or "—"
        if len(answer) > cfg.CARD_ANSWER_LIMIT:
            answer = answer[: cfg.CARD_ANSWER_LIMIT] + "…"
        lines += [f"**{idx}. {esc(item.get('q', ''))}**", esc(answer), ""]
    status = cfg.STATUS_LABELS.get(app.get("status"), app.get("status", ""))
    lines += [DIVIDER, f"**Статус:** {esc(status)}"]
    if app.get("decided_at"):
        who = app.get("decided_by_name") or app.get("decided_by") or "администратор"
        lines.append(f"**Решение:** {esc(who)} · {esc(fmt_dt(app['decided_at']))}")
    if app.get("reason"):
        lines.append(f"**Причина отказа:** {esc(app['reason'])}")
    return "\n".join(lines).strip()


def admin_keyboard(app_id: int):
    """Кнопки решения: зелёная «Принять», красная «Отклонить»."""
    return markup([
        [("✅ Принять", f"dec:accept:{app_id}", "success"),
         ("❌ Отклонить", f"dec:reject:{app_id}", "danger")],
        [("💬 Написать заявителю", f"dec:reply:{app_id}", "primary")],
    ])


def notify_admins(app: dict) -> None:
    """Заявка уходит ТОЛЬКО в лички ADMIN_IDS (два человека)."""
    text = format_application(app)
    kb = admin_keyboard(app["id"])
    for admin_id in cfg.ADMIN_IDS:
        try:
            msg = send_msg(
                admin_id, text, reply_markup=kb
            )
            store.record_admin_message(app["id"], admin_id, msg.message_id)
        except Exception:  # noqa: BLE001 — один недоступный админ не должен блокировать второго
            log.exception(
                "Не удалось доставить заявку №%s администратору %s",
                app["id"], admin_id,
            )


def user_decision_text(app: dict) -> str:
    number = f"№{app['id']:04d}"
    role = cfg.ROLES.get(app["role"], {"label": app["role"]})
    head = (
        f"Направление: {esc(role['label'])}"
        + (f"\nПроекты: {project_labels(app['projects'])}" if app.get("projects") else "")
    )
    if app["status"] == "approved":
        return "\n".join([
            f"✅ **Заявка {number} одобрена!**",
            DIVIDER,
            head,
            "",
            "Поздравляем! Администрация свяжется с вами в ближайшее время "
            "для дальнейших шагов. Спасибо, что хотите быть частью "
            + esc(cfg.COMMUNITY_NAME) + "!",
        ])
    reason = app.get("reason") or ""
    lines = [f"❌ **Заявка {number} отклонена**", DIVIDER, head]
    if reason:
        lines += ["", f"**Причина:** {esc(reason)}"]
    lines += ["", "Вы можете подать новую заявку позже: /start"]
    return "\n".join(lines)


def finalize(app_id: int, status: str, admin_id: int, admin_name: str,
             reason: str = "") -> dict | None:
    app = store.get(app_id)
    if not app or app["status"] != "pending":
        return None
    app = store.update(
        app_id,
        status=status,
        decided_by=admin_id,
        decided_by_name=admin_name,
        decided_at=now_iso(),
        reason=reason[:1000],
    )
    if not app:
        return None
    try:
        send_msg(
            app["user_id"], user_decision_text(app)
        )
    except Exception:  # noqa: BLE001 — заявитель мог заблокировать бота
        log.exception("Не удалось уведомить заявителя %s", app["user_id"])
    card = format_application(app)
    for admin_key, message_id in app.get("admin_messages", {}).items():
        try:
            edit_msg(
                card,
                chat_id=int(admin_key),
                message_id=int(message_id),
                reply_markup=types.InlineKeyboardMarkup(),  # убираем кнопки решения
                    )
        except Exception:  # noqa: BLE001
            log.exception("Не удалось обновить карточку у %s", admin_key)
    log.info("Заявка №%s: %s (админ %s)", app_id, status, admin_id)
    return app


def handle_admin_callback(call, data: str) -> None:
    uid = call.from_user.id
    parts = data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    if not is_admin(uid):
        bot.answer_callback_query(
            call.id, "⛔ Эта кнопка доступна только администраторам.", show_alert=True
        )
        return
    if action == "canceladmin":
        st = get_admin_state(uid)
        clear_admin_state(uid)
        if st and st.get("message_id"):
            try:
                edit_msg(
                    "❌ Действие отменено.", chat_id=uid,
                    message_id=st["message_id"],
                    reply_markup=types.InlineKeyboardMarkup(),
                )
            except Exception:  # noqa: BLE001
                pass
        bot.answer_callback_query(call.id, "Отменено")
        return
    try:
        app_id = int(parts[2]) if len(parts) > 2 else 0
    except ValueError:
        app_id = 0
    app = store.get(app_id) if app_id else None
    if not app:
        bot.answer_callback_query(call.id, "Заявка не найдена", show_alert=True)
        return
    if app["status"] != "pending":
        bot.answer_callback_query(
            call.id,
            f"Заявка уже обработана: {cfg.STATUS_LABELS.get(app['status'], app['status'])}",
            show_alert=True,
        )
        return

    if action == "accept":
        finalize(app_id, "approved", uid, user_info(call.from_user)["full_name"])
        bot.answer_callback_query(call.id, f"✅ Заявка №{app_id:04d} принята")
        return

    if action == "reject":
        prompt = (
            f"✍️ **Причина отказа по заявке №{app_id:04d}**\n\n"
            "Напишите одним сообщением, что передать заявителю, "
            "или нажмите «Без причины»."
        )
        msg = send_msg(uid, prompt, reply_markup=markup([
            [("Без причины", f"dec:skipreason:{app_id}", "danger")],
            [("Отмена", "dec:canceladmin", None)],
        ]))
        set_admin_state(uid, {"flow": "reject_reason", "app_id": app_id,
                              "message_id": msg.message_id})
        bot.answer_callback_query(call.id)
        return

    if action == "skipreason":
        st = get_admin_state(uid)
        clear_admin_state(uid)
        finalize(app_id, "rejected", uid, user_info(call.from_user)["full_name"])
        if st:
            close_admin_prompt(uid, st, f"❌ Заявка №{app_id:04d} отклонена.")
        bot.answer_callback_query(call.id, f"❌ Заявка №{app_id:04d} отклонена")
        return

    if action == "reply":
        prompt = (
            f"💬 **Сообщение заявителю по заявке №{app_id:04d}**\n\n"
            "Напишите текст одним сообщением — бот перешлёт его в личку заявителя."
        )
        msg = send_msg(uid, prompt, reply_markup=markup([
            [("Отмена", "dec:canceladmin", "danger")],
        ]))
        set_admin_state(uid, {"flow": "admin_reply", "app_id": app_id,
                              "message_id": msg.message_id})
        bot.answer_callback_query(call.id)
        return

    bot.answer_callback_query(call.id)


def close_admin_prompt(uid: int, st: dict, text: str) -> None:
    """Убираем кнопки у служебного сообщения администратора."""
    if st.get("message_id"):
        try:
            edit_msg(
                text, chat_id=uid, message_id=st["message_id"],
                reply_markup=types.InlineKeyboardMarkup(),
            )
        except Exception:  # noqa: BLE001
            pass


def handle_admin_text(message, text: str) -> None:
    uid = message.from_user.id
    st = get_admin_state(uid)
    app_id = st["app_id"]
    app = store.get(app_id)
    if not app:
        clear_admin_state(uid)
        send_msg(uid, "Заявка не найдена.")
        return
    if app["status"] != "pending":
        clear_admin_state(uid)
        send_msg(uid, "Заявка уже обработана другим администратором.")
        return
    name = user_info(message.from_user)["full_name"]
    if st["flow"] == "reject_reason":
        clear_admin_state(uid)
        finalize(app_id, "rejected", uid, name, reason=text)
        close_admin_prompt(uid, st, f"❌ Отказ по заявке №{app_id:04d} отправлен заявителю.")
    elif st["flow"] == "admin_reply":
        clear_admin_state(uid)
        body = (
            f"💬 **Сообщение от администрации** (заявка №{app_id:04d})\n\n"
            + esc(text[:1500])
            + "\n\n__Это служебное сообщение. Новая заявка — /start.__"
        )
        try:
            send_msg(app["user_id"], body)
            close_admin_prompt(uid, st, "✅ Сообщение доставлено заявителю.")
        except Exception:  # noqa: BLE001
            log.exception("Не удалось доставить сообщение заявителю %s", app["user_id"])
            close_admin_prompt(
                uid, st,
                "⚠️ Не удалось доставить сообщение (возможно, бот заблокирован).",
            )


# =========================================================================
# Обработчики Telegram
# =========================================================================
def _private(message) -> bool:
    if message.chat.type == "private":
        return True
    send_msg(message.chat.id, "ℹ️ Бот работает только в личных сообщениях.")
    return False


@bot.message_handler(commands=["start"])
def cmd_start(message):
    if not _private(message):
        return
    uid = message.from_user.id
    clear_admin_state(uid)
    draft = drafts.get(uid)
    msg = send_msg(
        uid, main_menu_text(uid, draft), reply_markup=main_menu_kb(uid, draft),
    )
    set_state(uid, {
        "flow": "menu",
        "message_id": msg.message_id,
        "user": user_info(message.from_user),
    })
    log.info("/start от %s", uid)


@bot.message_handler(commands=["cancel"])
def cmd_cancel(message):
    if not _private(message):
        return
    uid = message.from_user.id
    clear_state(uid)
    clear_admin_state(uid)
    drafts.delete(uid)
    msg = send_msg(
        uid,
        "❌ Действие отменено. Черновик заявки удалён.\n\n" + main_menu_text(uid),
        reply_markup=main_menu_kb(uid),
    )
    set_state(uid, {
        "flow": "menu", "message_id": msg.message_id,
        "user": user_info(message.from_user),
    })


@bot.message_handler(commands=["help"])
def cmd_help(message):
    if not _private(message):
        return
    st = get_state(message.from_user.id) or {"user": user_info(message.from_user)}
    show_help(message.from_user.id, st)


@bot.message_handler(commands=["about"])
def cmd_about(message):
    if not _private(message):
        return
    st = get_state(message.from_user.id) or {"user": user_info(message.from_user)}
    show_about(message.from_user.id, st)


@bot.message_handler(commands=["my"])
def cmd_my(message):
    if not _private(message):
        return
    st = get_state(message.from_user.id) or {"user": user_info(message.from_user)}
    show_my(message.from_user.id, st)


@bot.message_handler(commands=["diag"])
def cmd_diag(message):
    uid = message.from_user.id
    if not is_admin(uid):
        send_msg(message.chat.id, "⛔ Команда доступна только администраторам.")
        return
    send_msg(
        message.chat.id,
        "\n".join([
            "🩺 **Диагностика**",
            DIVIDER,
            f"Сборка: `{build_stamp()}`",
            f"Python: `{sys.version.split()[0]}`",
            f"pyTelegramBotAPI: `{_lib_version()}`",
            f"parse_mode: `{bot.parse_mode}`",
            f"Цветные кнопки: `{'да' if _supports_button_style() else 'нет'}`",
            f"Премиум-эмодзи: `{len(cfg.PREMIUM_EMOJI)}`",
            f"Админы: `{', '.join(map(str, cfg.ADMIN_IDS))}`",
            f"Данные: `{cfg.DATA_DIR}`",
            f"Заявок: `{len(store.recent(10 ** 6))}` · "
            f"черновиков: `{drafts.count()}`",
            f"Последняя ошибка: `{_last_error or 'нет'}`",
            f"Последний откат: `{_last_fallback or 'нет'}`",
        ]),
    )


@bot.message_handler(commands=["colortest"])
def cmd_colortest(message):
    """Проверка: различает ли клиент цвета кнопок (Bot API 9.4)."""
    if not is_admin(message.from_user.id):
        send_msg(message.chat.id, "⛔ Команда доступна только администраторам.")
        return
    kb = markup([
        [("🔵 Синяя", "color:primary", "primary"),
         ("🟢 Зелёная", "color:success", "success"),
         ("🔴 Красная", "color:danger", "danger")],
    ])
    send_msg(
        message.chat.id,
        "🎨 **Проверка цветных кнопок**\n"
        f"{DIVIDER}"
        "Бот отправил три кнопки с разными `style`.\n"
        "Если все три серые — клиент Telegram не поддерживает цвета кнопок\n"
        "(нужна официальная версия от 9 февраля 2026 или новее).",
        reply_markup=kb,
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith("color:"))
def on_colorcheck(call):
    """Кнопки нужны только для вида — просто отвечаем на нажатие."""
    try:
        bot.answer_callback_query(call.id, "✅ Ваш клиент показывает цвета кнопок.")
    except Exception:  # noqa: BLE001
        pass


@bot.message_handler(commands=["id"])
def cmd_id(message):
    send_msg(
        message.chat.id,
        f"🆔 Ваш Telegram ID: `{message.from_user.id}`",
    )


@bot.message_handler(commands=["apps"])
def cmd_apps(message):
    uid = message.from_user.id
    if not is_admin(uid):
        send_msg(message.chat.id, "⛔ Команда доступна только администраторам.")
        return
    apps = store.recent(10)
    if not apps:
        send_msg(message.chat.id, "📋 Заявок пока нет.")
        return
    lines = ["📋 **Последние заявки**", ""]
    for app in apps:
        role = cfg.ROLES.get(app["role"], {}).get("label", app["role"])
        lines.append(
            f"№{app['id']:04d} · {esc(role)} · "
            f"{esc(cfg.STATUS_LABELS.get(app['status'], app['status']))} · "
            f"`{app['user_id']}`"
        )
    send_msg(message.chat.id, "\n".join(lines))


def _emoji_entities(message) -> list:
    """Все custom_emoji-сущности сообщения: в тексте и в подписи к медиа."""
    entities = list(message.entities or []) + list(
        getattr(message, "caption_entities", None) or []
    )
    return [e for e in entities
            if e.type == "custom_emoji" and getattr(e, "custom_emoji_id", None)]


def _utf16_slice(text: str, offset: int, length: int) -> str:
    """Telegram считает offsets в UTF-16, а Python — в символах."""
    data = (text or "").encode("utf-16-le")
    chunk = data[offset * 2:(offset + length) * 2]
    return chunk.decode("utf-16-le", "ignore")


def has_custom_emoji(message) -> bool:
    return bool(_emoji_entities(message))


@bot.message_handler(commands=["getemoji"])
def cmd_getemoji(message):
    uid = message.from_user.id
    if not is_admin(uid):
        send_msg(message.chat.id, "⛔ Команда доступна только администраторам.")
        return
    send_msg(
        message.chat.id,
        "\n".join([
            "🔎 **Как узнать ID премиум-эмодзи**",
            DIVIDER,
            "**1.** Откройте поле ввода и выберите премиум-эмодзи "
            "(в наборе эмодзи это раздел Premium — нужна подписка Telegram Premium).",
            "**2.** Отправьте его сюда обычным сообщением "
            "или перешлите сюда любое сообщение с премиум-эмодзи.",
            "**3.** Я отвечу списком `custom_emoji_id` — скопируйте нужный.",
            "",
            "**Как включить:** в панели Bothost добавьте переменную окружения, "
            "например:",
            "`PREMIUM_EMOJI=crown=5368324170671202286,fire=5368324170671202287`",
            "",
            f"Ключи берутся из `EMOJI_FALLBACK` в `config.py`: "
            f"`{', '.join(sorted(cfg.EMOJI_FALLBACK))}`.",
            "",
            "__Пока ID не задан, вместо премиум-эмодзи показывается обычный "
            "символ — бот работает как обычно.__",
        ]),
    )


@bot.message_handler(
    content_types=["text", "photo", "video", "document", "animation"],
    func=has_custom_emoji,
)
def on_custom_emoji(message):
    """Админ присылает премиум-эмодзи — показываем его ID для настройки."""
    if not is_admin(message.from_user.id):
        return
    entities = _emoji_entities(message)
    source = message.text or message.caption or ""
    lines, seen = [], set()
    for entity in entities:
        emoji_id = entity.custom_emoji_id
        if emoji_id in seen:
            continue
        seen.add(emoji_id)
        glyph = _utf16_slice(source, entity.offset, entity.length) or "🙂"
        lines.append(f"• {esc(glyph)} → `{emoji_id}`")
    send_msg(
        message.chat.id,
        "\n".join([
            "🆔 **Найденные премиум-эмодзи**",
            DIVIDER,
            *lines,
            "",
            "Вставьте в переменную окружения, например:",
            f"`PREMIUM_EMOJI=link={next(iter(seen))}`",
        ]),
    )


@bot.callback_query_handler(func=lambda call: True)
def on_callback(call):
    data = call.data or ""
    uid = call.from_user.id

    if data.startswith("dec:"):
        handle_admin_callback(call, data)
        return

    answered = [False]

    def ack(text: str | None = None, alert: bool = False) -> None:
        """Отвечаем на callback ровно один раз."""
        if not answered[0]:
            bot.answer_callback_query(call.id, text=text, show_alert=alert)
            answered[0] = True

    st = get_state(uid)
    if not st or st.get("message_id") != call.message.message_id:
        ack("⚠️ Это меню устарело. Нажмите /start, чтобы открыть актуальное.", True)
        return
    st.setdefault("user", user_info(call.from_user))
    parts = data.split(":")
    action = parts[0]

    try:
        # --- навигация по меню --------------------------------------------
        if data == "menu:main":
            show_main(uid, st)
        elif data == "menu:apply":
            left = cooldown_left(uid)
            if store.pending_for_user(uid):
                show_screen(
                    uid, st,
                    "⏳ У вас уже есть заявка на рассмотрении. Дождитесь решения.\n\n"
                    "📂 /my — статус",
                    markup([[("◀️ В меню", "menu:main", None)]], uid), "menu",
                )
            elif left:
                show_blocked(uid, st, cooldown_text(left))
            else:
                draft = drafts.get(uid)
                if draft:
                    show_screen(
                        uid, st,
                        "\n".join([
                            header("📝 Незаконченная заявка"),
                            "",
                            draft_progress(draft),
                            "",
                            "Можно продолжить с того же вопроса — ответы сохранены, "
                            "или начать заявку заново.",
                        ]),
                        markup([
                            [("▶️ Продолжить", "menu:resume", "success")],
                            [("🆕 Начать новую", "form:new", None)],
                            [("◀️ В меню", "menu:main", None)],
                        ], uid),
                        "menu",
                    )
                else:
                    show_roles(uid, st)
        elif data == "menu:about":
            show_about(uid, st)
        elif data == "menu:help":
            show_help(uid, st)
        elif data == "menu:resume":
            draft = drafts.get(uid)
            if not draft or draft.get("role") not in cfg.ROLES:
                ack("Черновик не найден — начните заявку заново.", True)
                show_main(uid, st)
                return
            if store.pending_for_user(uid):
                ack("У вас уже есть заявка на рассмотрении.", True)
                show_main(uid, st)
                return
            left = cooldown_left(uid)
            if left:
                show_blocked(uid, st, cooldown_text(left))
                return
            start_form(
                uid, st, draft["role"], list(draft.get("projects") or []),
                list(draft.get("answers") or []), int(draft.get("step") or 0),
            )
        elif data == "menu:my":
            show_my(uid, st)
        elif data == "nav:roles":
            show_roles(uid, st)


        # --- выбор направления ---------------------------------------------
        elif action == "role" and len(parts) > 1:
            role_key = parts[1]
            if role_key not in cfg.ROLES:
                return
            if role_key == cfg.CONTENT_MAKER:
                show_projects(uid, st, [])
            else:
                start_form(uid, st, role_key, [])

        # --- выбор проектов контент-мейкера (оба отмечаются отдельно) -----
        elif action == "proj" and len(parts) > 2 and parts[1] == "toggle":
            key = parts[2]
            selected = list(st.get("projects") or [])
            if key in cfg.PROJECTS:
                if key in selected:
                    selected.remove(key)
                else:
                    selected.append(key)
            show_projects(uid, st, selected)
        elif data == "proj:next":
            selected = list(st.get("projects") or [])
            if not selected:
                ack("Выберите хотя бы один проект: VoidSMP или Майнкилд.", True)
                return
            start_form(uid, st, cfg.CONTENT_MAKER, selected)

        # --- анкета --------------------------------------------------------
        elif data == "form:back":
            if st.get("flow") == "preview":
                st["step"] = len(cfg.ROLES[st["role"]]["questions"]) - 1
                st["edit"] = True
                show_question(uid, st)
            elif st.get("flow") == "form" and st.get("step", 0) > 0:
                st["step"] -= 1
                show_question(uid, st)
            elif st.get("role") == cfg.CONTENT_MAKER:
                show_projects(uid, st, list(st.get("projects") or []))
            else:
                show_roles(uid, st)
        elif data == "form:new":
            drafts.delete(uid)
            show_roles(uid, st)
        elif data == "form:restart":
            drafts.delete(uid)
            start_form(uid, st, st["role"], list(st.get("projects") or []))
        elif data == "form:cancel":
            drafts.delete(uid)
            show_main(uid, {"user": st.get("user"), "message_id": st.get("message_id")})
        elif data == "form:preview" and st.get("role"):
            st["edit"] = False
            show_preview(uid, st)
        elif action == "form" and len(parts) > 2 and parts[1] == "edit":
            if not st.get("role") or parts[2] not in {str(i) for i in
                                                      range(len(cfg.ROLES[st["role"]]["questions"]))}:
                return
            st["edit"] = True
            st["step"] = int(parts[2])
            show_question(uid, st)
        elif data == "form:submit" and st.get("flow") == "preview":
            submit_application(uid, st)
    finally:
        ack()


@bot.message_handler(func=lambda m: True, content_types=["text"])
def on_text(message):
    if not _private(message):
        return
    uid = message.from_user.id
    text = (message.text or "").strip()

    if is_admin(uid) and get_admin_state(uid):
        if text.startswith("/"):
            send_msg(uid, "Неизвестная команда. /help — список команд.")
            return
        handle_admin_text(message, text)
        return

    if text.startswith("/"):
        send_msg(uid, "Неизвестная команда. /help — список команд, /start — меню.")
        return

    st = get_state(uid)
    if not st:
        send_msg(uid, "Нажмите /start, чтобы открыть главное меню.")
        return
    if st.get("flow") == "form":
        handle_form_answer(message, st, text)
    else:
        send_msg(
            uid, "Сейчас бот ждёт нажатия кнопки в меню. /start — главное меню."
        )


@bot.message_handler(
    content_types=["photo", "video", "document", "sticker", "voice", "video_note",
                   "audio", "animation", "location", "contact", "poll"],
    func=lambda m: m.chat.type == "private",
)
def on_media(message):
    send_msg(
        message.chat.id,
        "📝 Анкета принимает только текстовые ответы. Отправьте ответ сообщением "
        "или нажмите /cancel, чтобы прервать заполнение.",
    )


# =========================================================================
# Точка входа
# =========================================================================
def main() -> None:
    if not cfg.BOT_TOKEN:
        print(
            "❌ Не задан BOT_TOKEN. Укажите токен от @BotFather в переменных "
            "окружения панели Bothost (или экспортируйте BOT_TOKEN локально).",
            file=sys.stderr,
        )
        sys.exit(1)
    log.info("Запуск бота %s. Администраторы заявок: %s",
             build_stamp(), ", ".join(map(str, cfg.ADMIN_IDS)))
    log.info("Хранилище: %s", cfg.DB_PATH)
    try:
        me = bot.get_me()
        log.info("Авторизован как @%s (id %s)", me.username, me.id)
        # Работаем через long polling: вебхук (если был) мешает getUpdates.
        bot.delete_webhook()
        # В списке команд только то, что нужно обычному человеку.
        # /apps, /diag, /getemoji и /colortest — служебные, их знают админы.
        bot.set_my_commands([

            types.BotCommand("start", "Главное меню и подача заявки"),
            types.BotCommand("my", "Мои заявки и их статусы"),
            types.BotCommand("help", "Как подать заявку"),
            types.BotCommand("about", "О проектах и ролях"),
            types.BotCommand("cancel", "Отменить заполнение анкеты"),
            types.BotCommand("id", "Показать мой Telegram ID"),
        ])
    except Exception as exc:  # noqa: BLE001 — сеть может подняться позже
        log.warning("Не удалось обновить настройки бота при старте: %s", exc)
    acquire_instance_lock()
    install_conflict_catcher()
    poll_forever()


def poll_forever() -> None:
    """Long polling с автоперезапуском: сеть до Telegram бывает нестабильной.

    ReadTimeout и обрывы соединения — штатная ситуация на хостинге, поэтому
    вместо падения процесса ждём пару секунд и продолжаем с того же места.
    """
    delay = 3
    while True:
        try:
            bot.infinity_polling(
                # read timeout заметно больше long_polling_timeout, иначе
                # медленная сеть рвёт ожидание (ReadTimeout ... read timeout=30)
                timeout=45,
                long_polling_timeout=20,
                skip_pending=True,
                restart_on_change=False,
                logger_level=logging.INFO,
            )
            return  # поллинг завершился сам (например, получен SIGINT)
        except KeyboardInterrupt:
            log.info("Остановка по Ctrl+C")
            return
        except Exception as exc:  # noqa: BLE001 — перезапускаем на любой сбой сети
            if not is_network_error(exc):
                log.exception("Поллинг упал, перезапускаю через %s с", delay)
            else:
                log.warning("Сеть недоступна (%s), перезапускаю через %s с",
                            exc, delay)
            time.sleep(delay)
            delay = min(delay * 2, 60)


if __name__ == "__main__":
    main()
