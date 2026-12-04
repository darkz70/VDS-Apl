"""Тесты полного сценария бота на локальной имитации Telegram Bot API.

Реальный telebot работает с фейковым HTTP-сервером на 127.0.0.1,
поэтому тесты не требуют токена, интернета и живой сети Telegram.
"""
from __future__ import annotations

import atexit
import itertools
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
import shutil
import tempfile
import threading
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

TMP = tempfile.mkdtemp(prefix="vds-apl-tests-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)

os.environ["BOT_TOKEN"] = "123456789:" + "A" * 35
os.environ["ADMIN_IDS"] = "5992994003,1787475400"
os.environ["DATA_DIR"] = TMP
os.environ["COMMUNITY_NAME"] = "VoidSMP · Майнкилд"

import telebot  # noqa: E402
from telebot import types  # noqa: E402

import bot as botmod  # noqa: E402
import config as cfg  # noqa: E402
from storage import ApplicationStore, DraftStore  # noqa: E402

UPDATE_IDS = itertools.count(1)
BOT_USER = {"id": 999999, "is_bot": True, "first_name": "TestBot",
            "username": "vds_apl_test_bot"}


def _user(uid: int, name: str = "Тест", username: str = "tester") -> dict:
    return {"id": uid, "is_bot": False, "first_name": name,
            "last_name": "", "username": username}


def _message(uid: int, mid: int, text: str) -> dict:
    return {
        "message_id": mid,
        "from": _user(uid),
        "chat": {"id": uid, "type": "private", "first_name": "Тест"},
        "date": 1700000000,
        "text": text,
    }


def _message_update(uid: int, text: str, mid: int = 10) -> dict:
    return {"update_id": next(UPDATE_IDS), "message": _message(uid, mid, text)}


def plain(text: str) -> str:
    """Снимает MarkdownV2-экранирование для сравнений."""
    return re.sub(r"\\(.)", r"\1", text)


def _custom_emoji_update(uid: int, emoji_id: str = "5368324170671202286") -> dict:
    update = _message_update(uid, "🔥")
    update["message"]["entities"] = [{
        "type": "custom_emoji", "offset": 0, "length": 2,
        "custom_emoji_id": emoji_id,
    }]
    return update


def _callback_update(uid: int, data: str, mid: int) -> dict:
    return {
        "update_id": next(UPDATE_IDS),
        "callback_query": {
            "id": f"cb{next(UPDATE_IDS)}",
            "from": _user(uid),
            "chat_instance": "ci-1",
            "data": data,
            "message": {
                "message_id": mid,
                "from": BOT_USER,
                "chat": {"id": uid, "type": "private"},
                "date": 1700000000,
                "text": "сообщение с меню",
            },
        },
    }


class FakeAPI:
    """Записывает все вызовы Bot API и возвращает правдоподобные ответы."""

    def __init__(self):
        self.calls: list[dict] = []
        self._next_message_id = 1000
        self.lock = threading.Lock()

    def reset(self):
        with self.lock:
            self.calls.clear()
            self._next_message_id = 1000

    def handle(self, method: str, params: dict):
        with self.lock:
            self._next_message_id += 1
            new_id = self._next_message_id
        result = True
        if method in ("sendMessage", "editMessageText"):
            mid = int(params["message_id"]) if method == "editMessageText" else new_id
            result = {
                "message_id": mid,
                "date": 1700000000,
                "chat": {"id": int(params["chat_id"]), "type": "private",
                         "first_name": "Тест"},
                "from": BOT_USER,
                "text": params.get("text", ""),
            }
        with self.lock:
            self.calls.append({"method": method, "params": params, "result": result})
        return result


def _make_handler(api: FakeAPI):
    class Handler(BaseHTTPRequestHandler):
        def _process(self):
            parsed = urlparse(self.path)
            method = parsed.path.rstrip("/").split("/")[-1]
            params = {
                k: v[0] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()
            }
            length = int(self.headers.get("Content-Length", 0) or 0)
            if length:
                body = self.rfile.read(length).decode("utf-8")
                ctype = self.headers.get("Content-Type", "")
                if "application/json" in ctype and body:
                    params.update(json.loads(body))
                elif "form" in ctype and body:
                    params.update({k: v[0] for k, v in parse_qs(body).items()})
            response = json.dumps({"ok": True, "result": api.handle(method, params)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        do_GET = _process
        do_POST = _process

        def log_message(self, *args):
            pass

    return Handler


class ErrorCollector(telebot.ExceptionHandler):
    def __init__(self):
        self.errors: list[Exception] = []

    def handle(self, exception):
        self.errors.append(exception)
        return True


class BotFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = FakeAPI()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(cls.api))
        cls.port = cls.server.server_address[1]
        telebot.apihelper.API_URL = f"http://127.0.0.1:{cls.port}/bot{{0}}/{{1}}"
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        botmod.bot.threaded = False  # синхронная обработка для детерминизма тестов
        cls.errors = ErrorCollector()
        botmod.bot.exception_handler = cls.errors

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        telebot.apihelper.API_URL = None

    def setUp(self):
        self.api.reset()
        self.errors.errors.clear()
        with botmod._state_lock:
            botmod._states.clear()
            botmod._admin_states.clear()
        botmod.store = ApplicationStore(os.path.join(TMP, f"apps_{uuid.uuid4().hex}.json"))
        botmod.drafts = DraftStore(os.path.join(TMP, f"drafts_{uuid.uuid4().hex}.json"))

    # --- helpers ---------------------------------------------------------
    def push(self, raw: dict):
        botmod.bot.process_new_updates([types.Update.de_json(raw)])
        if self.errors.errors:
            raise AssertionError(
                f"Обработчик упал: {self.errors.errors[-1]!r}"
            ) from self.errors.errors[-1]

    def say(self, uid: int, text: str):
        self.push(_message_update(uid, text))

    def click(self, uid: int, data: str, mid: int | None = None):
        self.push(_callback_update(uid, data, mid or self.last_msg_id(uid)))

    def calls_to(self, uid: int, methods=("sendMessage", "editMessageText")) -> list[dict]:
        return [
            c for c in self.api.calls
            if c["method"] in methods and str(c["params"].get("chat_id")) == str(uid)
        ]

    def last_call(self, uid: int, methods=("sendMessage", "editMessageText")) -> dict:
        calls = self.calls_to(uid, methods)
        self.assertTrue(calls, f"Нет сообщений для {uid}")
        return calls[-1]

    def last_text(self, uid: int) -> str:
        return self.last_call(uid)["params"].get("text", "")

    @staticmethod
    def plain(text: str) -> str:
        """Снимает MarkdownV2-экранирование, чтобы сравнивать человеческий текст."""
        return re.sub(r"\\(.)", r"\1", text)

    def last_plain(self, uid: int) -> str:
        return self.plain(self.last_text(uid))

    def last_msg_id(self, uid: int) -> int:
        return self.last_call(uid)["result"]["message_id"]

    def last_buttons(self, uid: int) -> list[dict]:
        for call in reversed(self.calls_to(uid)):
            raw = call["params"].get("reply_markup")
            if raw:
                kb = json.loads(raw) if isinstance(raw, str) else raw
                return [b for row in kb.get("inline_keyboard", []) for b in row]
        return []

    def card_calls(self) -> list[dict]:
        return [
            c for c in self.api.calls
            if c["method"] == "sendMessage"
            and "Заявка №" in c["params"].get("text", "")
            and c["params"].get("text", "").startswith("🆕")
        ]

    def fill_answers(self, uid: int, answers: list[str] | None = None):
        """Отвечает на все оставшиеся вопросы текущей анкеты."""
        st = botmod.get_state(uid) or {}
        role = cfg.ROLES.get(st.get("role") or "")
        total = len(role["questions"]) if role else 6
        start = int(st.get("step") or 0)
        default = ["Ответ %d" % (i + 1) for i in range(total)]
        role_key = st.get("role")
        # Подставляем валидные ссылки туда, где они обязательны или ожидаются
        for idx in cfg.LINK_REQUIRED.get(role_key, []):
            default[idx] = "https://youtube.com/@test_channel"
        for idx in cfg.LINK_OPTIONAL.get(role_key, []):
            default[idx] = "https://voidsmp.fandom.com/wiki/User:Test"
        for text in answers if answers is not None else default[start:]:
            self.say(uid, text)

    def submit_helper(self, uid: int) -> int:
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.HELPER}")
        self.fill_answers(uid)
        self.click(uid, "form:submit")
        return botmod.store.recent(1)[0]["id"]

    # --- tests -----------------------------------------------------------
    def test_admin_ids_and_roles_config(self):
        self.assertEqual(cfg.ADMIN_IDS, (5992994003, 1787475400))
        self.assertEqual(set(cfg.PROJECTS), {"voidsmp", "minkild"})
        self.assertEqual(
            set(cfg.ROLES), {cfg.CONTENT_MAKER, cfg.HELPER, cfg.WIKI_EDITOR}
        )
        for role in cfg.ROLES.values():
            self.assertTrue(role["questions"])
        # Новый порядок: сначала канал (проверка YouTube/Twitch), потом опыт
        self.assertEqual(cfg.ROLES[cfg.CONTENT_MAKER]["questions"], [
            "Ваш канал -",
            "Сколько вы играете в майнкрафт -",
            "Ваш ник -",
            "Ваш возраст -",
            'Ваша заявка (стримерам писать тут "стримы") -',
            "Какой уровень активности стримов и/или видеороликов вы планируете на ближайшие полгода -",
        ])
        self.assertEqual(cfg.LINK_REQUIRED[cfg.CONTENT_MAKER], [0])

    def test_content_maker_both_projects_and_approval(self):
        uid = 111
        self.say(uid, "/start")
        self.assertIn("Официальный бот заявок", self.last_text(uid))
        self.assertIn("📝 Подать заявку", [b["text"] for b in self.last_buttons(uid)])

        self.click(uid, "menu:apply")
        role_labels = [b["text"] for b in self.last_buttons(uid)]
        self.assertTrue(any("Контент мейкер" in t for t in role_labels))
        self.assertTrue(any("Хелпер" in t for t in role_labels))
        self.assertTrue(any("Редактор Вики (Fandom)" in t for t in role_labels))

        self.click(uid, f"role:{cfg.CONTENT_MAKER}")
        self.assertIn("VoidSMP", self.last_text(uid))
        self.assertIn("Майнкилд", self.last_text(uid))
        buttons = self.last_buttons(uid)
        callbacks = [b["callback_data"] for b in buttons]
        labels = [b["text"] for b in buttons]
        self.assertIn("proj:toggle:voidsmp", callbacks)
        self.assertIn("proj:toggle:minkild", callbacks)
        # Кнопки «Оба варианта» больше нет: оба проекта отмечаются по отдельности
        self.assertNotIn("proj:both", callbacks)
        self.assertFalse(any("Оба варианта" in label for label in labels))

        # Кнопка без выбора проекта не пускает дальше
        self.click(uid, "proj:next")
        alerts = [
            c["params"] for c in self.api.calls
            if c["method"] == "answerCallbackQuery" and c["params"].get("show_alert")
        ]
        self.assertTrue(any("хотя бы один проект" in a.get("text", "") for a in alerts))

        self.click(uid, "proj:toggle:voidsmp")
        self.click(uid, "proj:toggle:minkild")
        self.assertIn("VoidSMP, Майнкилд", self.last_text(uid))
        self.click(uid, "proj:next")
        self.assertIn("Вопрос 1 из 6", self.last_text(uid))
        self.assertIn("Ваш канал", self.last_text(uid))
        self.assertIn("YouTube", self.last_text(uid))   # подсказка под вопросом

        self.fill_answers(uid)
        self.assertIn("Проверьте заявку", self.last_text(uid))
        self.click(uid, "form:submit")
        self.assertIn("отправлена", self.last_text(uid))

        apps = botmod.store.recent(1)
        self.assertEqual(len(apps), 1)
        app = apps[0]
        self.assertEqual(app["role"], cfg.CONTENT_MAKER)
        self.assertEqual(app["projects"], ["voidsmp", "minkild"])
        self.assertEqual(len(app["answers"]), 6)
        self.assertEqual(app["status"], "pending")

        # Заявка ушла ровно двум указанным людям и никому ещё
        cards = self.card_calls()
        self.assertEqual(len(cards), 2)
        self.assertEqual(
            {int(c["params"]["chat_id"]) for c in cards}, set(cfg.ADMIN_IDS)
        )
        for card in cards:
            buttons = [
                b["text"] for row in
                json.loads(card["params"]["reply_markup"])["inline_keyboard"]
                for b in row
            ]
            self.assertTrue(any("Принять" in b for b in buttons))
            self.assertTrue(any("Отклонить" in b for b in buttons))

        admin_id = cfg.ADMIN_IDS[0]
        self.click(admin_id, f"dec:accept:{app['id']}")
        self.assertEqual(botmod.store.get(app["id"])["status"], "approved")
        self.assertIn("одобрена", self.last_text(uid))
        # карточки обоих админов обновлены без кнопок
        for other in cfg.ADMIN_IDS:
            edited = [
                c for c in self.calls_to(other, methods=("editMessageText",))
                if "Статус" in c["params"].get("text", "")
            ]
            self.assertTrue(edited, f"Карточка админа {other} не обновлена")
            self.assertEqual(
                json.loads(edited[-1]["params"]["reply_markup"])["inline_keyboard"], []
            )

    def test_helper_and_wiki_forms(self):
        for index, role_key in enumerate((cfg.HELPER, cfg.WIKI_EDITOR)):
            with self.subTest(role=role_key):
                self.setUp()
                uid = 200 + index
                self.say(uid, "/start")
                self.click(uid, "menu:apply")
                self.click(uid, f"role:{role_key}")
                total = len(cfg.ROLES[role_key]["questions"])
                self.assertIn(f"Вопрос 1 из {total}", self.last_text(uid))
                self.assertNotIn("Выберите проект", self.last_text(uid))
                self.fill_answers(uid)
                self.click(uid, "form:submit")
                app = botmod.store.recent(1)[0]
                self.assertEqual(app["role"], role_key)
                self.assertEqual(app["projects"], [])
                self.assertEqual(
                    {int(c["params"]["chat_id"]) for c in self.card_calls()},
                    set(cfg.ADMIN_IDS),
                )

    def test_toggle_single_project_and_back_navigation(self):
        uid = 333
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.CONTENT_MAKER}")
        self.click(uid, "proj:toggle:minkild")
        self.assertIn("Майнкилд", self.last_text(uid))
        self.assertNotIn("VoidSMP, Майнкилд", self.last_text(uid))
        self.click(uid, "proj:next")
        self.assertIn("Вопрос 1 из 6", self.last_text(uid))
        self.say(uid, "https://twitch.tv/mynick")
        self.assertIn("Вопрос 2 из 6", self.last_text(uid))
        self.click(uid, "form:back")
        self.assertIn("Вопрос 1 из 6", self.last_text(uid))
        self.assertIn("twitch.tv/mynick", self.last_plain(uid))
        self.click(uid, "form:cancel")
        self.assertIn("Официальный бот заявок", self.last_text(uid))

    def test_non_admin_cannot_decide(self):
        uid = 444
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.HELPER}")
        self.fill_answers(uid)
        self.click(uid, "form:submit")
        app_id = botmod.store.recent(1)[0]["id"]
        card_mid = self.card_calls()[0]["result"]["message_id"]
        self.click(777777, f"dec:accept:{app_id}", mid=card_mid)
        self.assertEqual(botmod.store.get(app_id)["status"], "pending")
        alerts = [
            c["params"] for c in self.api.calls
            if c["method"] == "answerCallbackQuery" and c["params"].get("show_alert")
        ]
        self.assertTrue(any("только администраторам" in a.get("text", "") for a in alerts))

    def test_reject_with_reason(self):
        uid = 555
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.WIKI_EDITOR}")
        self.fill_answers(uid)
        self.click(uid, "form:submit")
        app_id = botmod.store.recent(1)[0]["id"]
        admin_id = cfg.ADMIN_IDS[1]
        self.click(admin_id, f"dec:reject:{app_id}")
        self.assertIn("Причина отказа", self.last_text(admin_id))
        self.say(admin_id, "Мало опыта в вики-разметке")
        self.assertEqual(botmod.store.get(app_id)["status"], "rejected")
        self.assertIn("отклонена", self.last_text(uid))
        self.assertIn("Мало опыта в вики-разметке", self.last_plain(uid))

    def test_markdown_injection_is_escaped(self):
        """Пользовательский текст не может сломать MarkdownV2-разметку."""
        uid = 666
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.HELPER}")
        payload = "*жирный* _курсив_ [ссылка](http://evil) `код` и <b>html</b>"
        self.say(uid, payload)
        total = len(cfg.ROLES[cfg.HELPER]["questions"])
        self.fill_answers(uid, ["Ответ %d" % i for i in range(2, total + 1)])
        self.click(uid, "form:submit")
        card_text = self.card_calls()[0]["params"]["text"]
        # Спецсимволы пользователя экранированы — токены не срабатывают
        self.assertIn(r"\*жирный\*", card_text)
        self.assertIn(r"\[ссылка\]", card_text)
        self.assertIn(r"\`код\`", card_text)
        self.assertNotIn("(http://evil)", card_text)
        # HTML-теги в MarkdownV2 — обычный текст, вреда не несут
        self.assertIn("<b>html</b>", self.plain(card_text))

    def test_no_second_pending_application(self):
        uid = 888
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.HELPER}")
        self.fill_answers(uid)
        self.click(uid, "form:submit")
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.assertIn("уже есть заявка", self.last_text(uid))


    def test_link_required_for_content_maker_channel(self):
        uid = 1010
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.CONTENT_MAKER}")
        self.click(uid, "proj:toggle:voidsmp")
        self.click(uid, "proj:next")
        self.assertIn("Ваш канал", self.last_text(uid))     # канал — первый вопрос
        self.say(uid, "Darkz")
        self.assertEqual(botmod.get_state(uid)["step"], 0)

        self.say(uid, "просто название канала без адреса")
        self.assertEqual(botmod.get_state(uid)["step"], 0)  # ответ не принят
        errors = [
            c["params"].get("text", "") for c in self.api.calls
            if c["method"] == "sendMessage"
            and str(c["params"].get("chat_id")) == str(uid)
        ]
        self.assertTrue(any("Нужна ссылка" in t for t in errors))
        self.assertTrue(any("только YouTube или Twitch" in t for t in errors))

        # Telegram-ссылка больше не проходит
        self.say(uid, "https://t.me/voidsmp")
        self.assertEqual(botmod.get_state(uid)["step"], 0)

        self.say(uid, "https://youtube.com/@darkz")
        self.assertEqual(botmod.get_state(uid)["step"], 1)
        self.assertIn("Вопрос 2 из 6", self.last_text(uid))
        self.say(uid, "5 лет")
        self.say(uid, "16")
        self.say(uid, "стримы")
        self.say(uid, "3 стрима в неделю")
        self.say(uid, "2 стрима в неделю и 1 видео в месяц")
        self.assertIn("Проверьте заявку", self.last_text(uid))
        self.click(uid, "form:submit")
        app = botmod.store.recent(1)[0]
        self.assertIn("youtube.com", app["answers"][0]["a"])

    def test_help_has_no_admin_section(self):
        uid = 1810
        self.say(uid, "/start")
        self.click(uid, "menu:help")
        text = self.last_plain(uid)
        self.assertIn("Как подать заявку", text)
        for word in ("администратор", "/apps", "/diag", "/getemoji"):
            self.assertNotIn(word, text.lower())

    def test_answer_message_deleted_and_shown_in_bot_message(self):
        """Ответ пользователя исчезает из чата и попадает в сообщение бота."""
        uid = 1610
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.HELPER}")
        total = len(cfg.ROLES[cfg.HELPER]["questions"])

        self.say(uid, "Тестовый ник")
        deletes = [
            c for c in self.api.calls if c["method"] == "deleteMessage"
            and str(c["params"].get("chat_id")) == str(uid)
        ]
        self.assertEqual(len(deletes), 1, "сообщение с ответом должно удаляться")
        self.assertTrue(deletes[0]["params"].get("message_id"))

        text = self.last_plain(uid)
        self.assertIn("Тестовый ник", text)          # ответ виден в сообщении бота
        self.assertIn("Записано", text)
        self.assertIn(f"Вопрос 2 из {total}", text)  # и сразу следующий вопрос

    def test_answer_not_deleted_when_invalid(self):
        """Невалидный ответ не удаляем — человеку нужно увидеть, что не так."""
        uid = 1620
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.CONTENT_MAKER}")
        self.click(uid, "proj:toggle:voidsmp")
        self.click(uid, "proj:next")
        self.say(uid, "нет канала")
        deletes = [c for c in self.api.calls if c["method"] == "deleteMessage"]
        self.assertEqual(deletes, [])
        self.assertEqual(botmod.get_state(uid)["step"], 0)

    def test_wiki_profile_link_optional(self):
        cases = [
            ("нет", True),
            ("мой профиль без адреса", False),
            ("https://voidsmp.fandom.com/wiki/User:Darkz", True),
        ]
        for index, (answer, should_pass) in enumerate(cases):
            with self.subTest(answer=answer):
                self.setUp()
                uid = 1100 + index
                self.say(uid, "/start")
                self.click(uid, "menu:apply")
                self.click(uid, f"role:{cfg.WIKI_EDITOR}")
                self.say(uid, "Тестер")
                self.assertEqual(botmod.get_state(uid)["step"], 1)
                self.say(uid, answer)
                self.assertEqual(
                    botmod.get_state(uid)["step"], 2 if should_pass else 1
                )

    def test_cooldown_one_hour(self):
        self.assertEqual(cfg.APPLICATION_COOLDOWN_SEC, 3600)
        uid = 1212
        app_id = self.submit_helper(uid)
        self.click(cfg.ADMIN_IDS[0], f"dec:accept:{app_id}")  # снимаем «на рассмотрении»

        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.assertIn("не чаще", self.last_text(uid))
        self.assertIn("мин.", self.last_plain(uid))
        self.assertNotIn("Выберите направление", self.last_text(uid))

        # Имитируем, что с момента отправки прошёл час с лишним
        old = (datetime.now(botmod._tz()) - timedelta(seconds=3700)).isoformat(
            timespec="seconds"
        )
        botmod.store.update(app_id, created_at=old)
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.assertIn("Выберите направление", self.last_text(uid))

    def test_cooldown_checked_on_submit(self):
        uid = 1313
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.HELPER}")
        self.fill_answers(uid)
        self.assertIn("Проверьте заявку", self.last_text(uid))
        # Пока пользователь заполнял анкету, от него уже ушла другая заявка
        botmod.store.create(
            user_id=uid, role=cfg.HELPER, status="approved",
            projects=[], answers=[], created_at=botmod.now_iso(),
        )
        self.click(uid, "form:submit")
        self.assertIn("не чаще", self.last_text(uid))
        self.assertEqual(len(botmod.store.by_user(uid)), 1)

    def test_my_shows_cooldown(self):
        uid = 1414
        self.submit_helper(uid)
        self.say(uid, "/my")
        self.assertIn("Следующую заявку", self.last_text(uid))


    def test_admin_decision_buttons_are_colored(self):
        self.submit_helper(1510)
        card = self.card_calls()[0]
        kb = json.loads(card["params"]["reply_markup"])
        styles = {b["text"]: b.get("style") for row in kb["inline_keyboard"] for b in row}
        self.assertEqual(styles["✅ Принять"], "success")
        self.assertEqual(styles["❌ Отклонить"], "danger")
        self.assertEqual(styles["💬 Написать заявителю"], "primary")

    def test_form_and_preview_semantic_colors(self):
        uid = 1520
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.HELPER}")
        total = len(cfg.ROLES[cfg.HELPER]["questions"])
        self.assertIn("▰", self.last_text(uid))       # полоса прогресса
        self.assertIn(f"Вопрос 1 из {total}", self.last_text(uid))
        self.assertIn("💡", self.last_text(uid))      # подсказка к вопросу
        buttons = {b["text"]: b for b in self.last_buttons(uid)}
        self.assertEqual(buttons["❌ Отмена"]["style"], "danger")
        self.fill_answers(uid)
        buttons = {b["text"]: b for b in self.last_buttons(uid)}
        self.assertEqual(buttons["📨 Отправить заявку"]["style"], "success")
        self.assertEqual(buttons["❌ Отмена"]["style"], "danger")


    def test_helper_and_wiki_questions_are_new(self):
        self.assertEqual(cfg.ROLES[cfg.HELPER]["questions"], [
            "Ваш ник -",
            "Сколько вам лет -",
            "Ваш часовой пояс (например, UTC+3) -",
            "Сколько часов в день готовы уделять серверу -",
            "Опыт хелпера или модератора: где, как долго и что делали (если нет — «нет») -",
            "Игрок нарушает правила, а старших модераторов нет онлайн. Ваши действия -",
            "Какие команды и плагины знаете, что умеете проверять (логи, жалобы, читы) -",
        ])
        self.assertEqual(cfg.ROLES[cfg.WIKI_EDITOR]["questions"], [
            "Ваш ник -",
            "Ссылка на профиль Fandom (если нет — напишите «нет») -",
            "Сколько вам лет -",
            "Опыт редактирования вики: где, что и как долго правили (если нет — «нет») -",
            "Какие разделы хотели бы вести (лор, персонажи, события, предметы…) -",
            "Умеете ли работать с шаблонами, категориями, таблицами и источниками -",
            "Сколько часов в неделю готовы уделять вики -",
        ])
        # Вопросы контент-мейкера остались ровно те, что задал заказчик
        self.assertEqual(len(cfg.ROLES[cfg.CONTENT_MAKER]["questions"]), 6)

    def test_preview_edit_buttons_and_answer_editing(self):
        uid = 1600
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.CONTENT_MAKER}")
        self.click(uid, "proj:toggle:voidsmp")
        self.click(uid, "proj:next")
        self.fill_answers(uid)
        self.assertIn("Проверьте заявку", self.last_text(uid))
        edit_buttons = [b["callback_data"] for b in self.last_buttons(uid)
                        if b["callback_data"].startswith("form:edit:")]
        self.assertEqual(len(edit_buttons), len(cfg.ROLES[cfg.CONTENT_MAKER]["questions"]))

        # Правим ответ №2 (канал) прямо из проверки
        self.click(uid, "form:edit:1")
        self.assertIn("Вопрос 2 из 6", self.last_text(uid))
        self.assertTrue(any("К проверке" in b["text"] for b in self.last_buttons(uid)))
        self.say(uid, "https://twitch.tv/new_channel")
        # Возвращаемся к проверке, правка уже в тексте
        self.assertIn("Проверьте заявку", self.last_text(uid))
        self.assertIn("twitch.tv/new_channel", self.last_plain(uid))

        self.click(uid, "form:submit")
        app = botmod.store.recent(1)[0]
        self.assertEqual(app["answers"][1]["a"], "https://twitch.tv/new_channel")
        self.assertEqual(len(app["answers"]), 6)

    def test_draft_survives_restart(self):
        uid = 1610
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.HELPER}")
        self.say(uid, "МойНик")
        self.say(uid, "17")
        self.assertEqual(botmod.get_state(uid)["step"], 2)
        draft = botmod.drafts.get(uid)
        self.assertEqual(draft["step"], 2)
        self.assertEqual(draft["answers"][:2], ["МойНик", "17"])

        # Имитируем перезапуск бота: память состояний пуста, файл черновика остался
        with botmod._state_lock:
            botmod._states.clear()
        self.say(uid, "/start")
        self.assertIn("Незаконченная заявка", self.last_text(uid))
        self.assertIn("▶️ Продолжить заявку", [b["text"] for b in self.last_buttons(uid)])

        self.click(uid, "menu:resume")
        self.assertIn("Вопрос 3 из 7", self.last_text(uid))
        self.assertEqual(botmod.get_state(uid)["answers"][:2], ["МойНик", "17"])
        self.fill_answers(uid)
        self.click(uid, "form:submit")
        app = botmod.store.recent(1)[0]
        self.assertEqual(app["answers"][0]["a"], "МойНик")
        self.assertIsNone(botmod.drafts.get(uid))

    def test_cancel_and_restart_clear_draft(self):
        uid = 1620
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.WIKI_EDITOR}")
        self.say(uid, "ВикиНик")
        self.assertIsNotNone(botmod.drafts.get(uid))
        self.click(uid, "form:cancel")
        self.assertIsNone(botmod.drafts.get(uid))
        self.assertIn("Официальный бот заявок", self.last_text(uid))

        # «Заполнить заново» тоже не оставляет старых ответов
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.WIKI_EDITOR}")
        self.say(uid, "ВикиНик")
        self.fill_answers(uid)
        self.click(uid, "form:restart")
        self.assertIn("Вопрос 1 из 7", self.last_text(uid))
        self.assertEqual(botmod.get_state(uid)["answers"][0], None)

    def test_stale_draft_is_ignored(self):
        uid = 1630
        path = os.path.join(TMP, "drafts_ttl.json")
        old = (datetime.now(timezone.utc)
               - timedelta(days=cfg.DRAFT_TTL_DAYS + 1)).isoformat()
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"drafts": {str(uid): {
                "role": cfg.HELPER, "projects": [], "step": 1,
                "answers": ["Ник"] + [None] * 6, "saved_at": old,
            }}}, fh, ensure_ascii=False)
        store = DraftStore(path)
        self.assertIsNone(store.get(uid))            # просроченный не отдаём
        with open(path, encoding="utf-8") as fh:
            self.assertNotIn(str(uid), json.load(fh)["drafts"])   # и удаляем
        # Свежий черновик работает как обычно
        store.save(uid, role=cfg.HELPER, projects=[], answers=["Ник"], step=1)
        self.assertIsNotNone(store.get(uid))

    def test_apply_with_draft_offers_continue_or_new(self):
        uid = 1650
        self.say(uid, "/start")
        self.click(uid, "menu:apply")
        self.click(uid, f"role:{cfg.HELPER}")
        self.say(uid, "Ник")
        self.click(uid, "menu:main")
        self.click(uid, "menu:apply")
        labels = [b["text"] for b in self.last_buttons(uid)]
        self.assertIn("▶️ Продолжить", labels)
        self.assertIn("🆕 Начать новую", labels)
        self.assertIn("Незаконченная заявка", self.last_text(uid))
        self.click(uid, "form:new")
        self.assertIn("Выберите направление", self.last_text(uid))
        self.assertIsNone(botmod.drafts.get(uid))

    def test_getemoji_requires_admin(self):
        self.say(1700, "/getemoji")
        self.assertIn("только администраторам", self.last_plain(1700))

    def test_premium_emoji_id_is_reported_to_admin(self):
        admin = cfg.ADMIN_IDS[0]
        self.push(_custom_emoji_update(admin, "5368324170671202286"))
        self.assertIn("5368324170671202286", self.last_text(admin))
        self.assertIn("PREMIUM_EMOJI", self.last_text(admin))

    def test_premium_emoji_in_photo_caption(self):
        admin = cfg.ADMIN_IDS[1]
        update = _custom_emoji_update(admin, "5368324170671202287")
        message = update["message"]
        message["caption"] = message.pop("text")
        message["caption_entities"] = message.pop("entities")
        message["photo"] = [{"file_id": "f", "file_unique_id": "u",
                             "width": 90, "height": 90}]
        self.push(update)
        self.assertIn("5368324170671202287", self.last_text(admin))

    def test_non_admin_does_not_get_emoji_ids(self):
        self.push(_custom_emoji_update(1800, "5368324170671202286"))
        self.assertNotIn("5368324170671202286", " ".join(
            c["params"].get("text", "") for c in self.api.calls
        ))

    def test_getemoji_help_explains_steps(self):
        admin = cfg.ADMIN_IDS[0]
        self.say(admin, "/getemoji")
        text = self.last_plain(admin)
        self.assertIn("Как узнать ID", text)
        self.assertIn("PREMIUM_EMOJI=", text)
        self.assertIn("Premium", text)

    def test_menu_has_no_color_picker_and_fixed_colors(self):
        uid = 1730
        self.say(uid, "/start")
        buttons = {b["text"]: b for b in self.last_buttons(uid)}
        self.assertFalse(any("Цвет" in text for text in buttons))
        self.assertNotIn("Тема:", self.last_plain(uid))
        self.assertEqual(buttons["📝 Подать заявку"]["style"], "primary")
        self.assertEqual(buttons["📂 Мои заявки"]["style"], "success")
        self.assertEqual(buttons["❓ Как это работает"]["style"], "danger")
        self.assertNotIn("style", buttons["ℹ️ О проектах"])
        # Колбэка выбора цвета больше нет
        self.assertNotIn("menu:style", [b["callback_data"] for b in buttons.values()])

    def test_diag_for_admin_and_denied_for_others(self):
        admin = cfg.ADMIN_IDS[0]
        self.say(admin, "/diag")
        text = self.last_plain(admin)
        self.assertIn("Диагностика", text)
        self.assertIn("pyTelegramBotAPI", text)
        self.assertIn("parse_mode", text)
        self.assertIn("Сборка", text)
        self.assertIn(botmod.BOT_VERSION, text)
        self.assertIn("Цветные кнопки", text)
        self.assertIn("Последний откат", text)
        self.say(1701, "/diag")
        self.assertIn("только администраторам", self.last_plain(1701))

    def test_colortest_is_admin_only_and_sends_three_styles(self):
        admin = cfg.ADMIN_IDS[0]
        self.say(admin, "/colortest")
        styles = [b["style"] for b in self.last_buttons(admin)]
        self.assertEqual(styles, ["primary", "success", "danger"])
        self.say(1711, "/colortest")
        self.assertIn("только администраторам", self.last_plain(1711))

    def test_admin_card_has_sections(self):
        self.submit_helper(1640)
        card = self.card_calls()[0]["params"]["text"]
        for expected in ("🆕 *Заявка №0001*", "Анкета", "вопросов: 7",
                         "Статус", "На рассмотрении"):
            with self.subTest(expected=expected):
                self.assertIn(expected, card)


class RenderTests(unittest.TestCase):
    """Мини-Markdown -> MarkdownV2: разметка, экранирование, премиум-эмодзи."""

    def test_plain_text_is_escaped(self):
        rendered = botmod.render("Цена 1.5! (важно) + ещё - ок")
        self.assertIn(r"1\.5\!", rendered)
        self.assertIn(r"\(важно\)", rendered)
        self.assertIn(r"\+", rendered)
        self.assertNotIn("\\.", rendered.replace(r"\\.", "", 1)[:0])

    def test_inline_tokens(self):
        rendered = botmod.render("**жирный** и __курсив__ и `код`")
        self.assertEqual(plain(rendered), "*жирный* и _курсив_ и `код`")
        self.assertTrue(rendered.startswith("*жирный*"))
        self.assertIn("_курсив_", rendered)
        self.assertIn("`код`", rendered)

    def test_link_token(self):
        rendered = botmod.render("[Тест](tg://user?id=42)")
        self.assertEqual(rendered, "[Тест](tg://user?id=42)")

    def test_user_text_cannot_inject_markup(self):
        payload = "**b** __i__ `c` [l](http://x)"
        rendered = botmod.render(botmod.esc(payload))
        self.assertNotIn("*b*", rendered)
        self.assertIn(r"\*\*b\*\*", rendered)
        self.assertIn(r"\[l\]", rendered)
        self.assertEqual(plain(rendered), payload)

    def test_premium_emoji_tokens(self):
        original = botmod.cfg.PREMIUM_EMOJI
        try:
            botmod.cfg.PREMIUM_EMOJI = {}
            self.assertEqual(botmod.render(":crown: готово"), "👑 готово")
            botmod.cfg.PREMIUM_EMOJI = {"crown": "5368324170671202286"}
            rendered = botmod.render(":crown: готово")
            self.assertIn("![👑](tg://emoji?id=5368324170671202286)", rendered)
            # при откате премиум-эмодзи заменяются обычными
            self.assertEqual(botmod.strip_premium(":crown: готово"), "👑 готово")
        finally:
            botmod.cfg.PREMIUM_EMOJI = original

    def test_unknown_emoji_token_disappears(self):
        self.assertNotIn(":", botmod.render("текст :unknown_key: текст"))

    def test_main_menu_uses_renderable_tokens(self):
        text = botmod.main_menu_text(1)
        self.assertIn(":bot:", text)
        rendered = botmod.render(text)
        self.assertNotIn(":bot:", rendered)
        self.assertIn("🏛", rendered)


class MarkdownValidityTests(unittest.TestCase):
    """Каждый экран должен быть валидным MarkdownV2.

    Telegram отклоняет сообщение, если вне сущностей остаётся неэкранированный
    служебный символ (частая причина: «.__» внутри __курсива__). Проверяем все
    экраны: ни одного «голого» служебного символа и парные разделители.
    """

    # Символы, которые у нас никогда не играют роль разметки
    BARE = ".!-+=#{}|>"
    PAIRS = ["*", "_", "~", "`"]

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="mdt-")
        os.environ.setdefault("BOT_TOKEN", "123456789:" + "A" * 35)
        os.environ["DATA_DIR"] = cls.tmp
        import importlib
        cls.mod = importlib.reload(botmod)
        cls.mod.store = ApplicationStore(os.path.join(cls.tmp, "apps.json"))
        cls.mod.drafts = DraftStore(os.path.join(cls.tmp, "drafts.json"))
        cls.mod._states.clear()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _screens(self):
        mod = self.mod
        cap = {}
        mod.show_screen = lambda uid, st, text, kb, flow: cap.update(text=text)
        user = {"id": 1, "name": "Тест", "username": "test"}
        out = {"menu": mod.main_menu_text(1)}

        mod.show_help(1, {"user": user}); out["help"] = cap["text"]
        mod.show_about(1, {"user": user}); out["about"] = cap["text"]
        mod.show_roles(1, {"user": user}); out["roles"] = cap["text"]
        mod.show_projects(1, {"user": user, "role": mod.cfg.CONTENT_MAKER},
                          ["voidsmp"]); out["projects"] = cap["text"]

        for role_key in mod.cfg.ROLES:
            total = len(mod.cfg.ROLES[role_key]["questions"])
            st = {
                "user": user, "role": role_key, "projects": ["voidsmp"],
                "answers": [None] * total, "step": 0, "flow": "form",
            }
            mod.show_question(1, st, note="Проверка (ответ).")
            out[f"question:{role_key}"] = cap["text"]

            st["answers"] = [f"Ответ {i + 1} (с точкой)." for i in range(total)]
            st["step"] = total
            mod.show_preview(1, st)
            out[f"preview:{role_key}"] = cap["text"]

        mod.show_my(1, {"user": user}); out["my"] = cap["text"]
        return out

    def test_screens_are_valid_markdown(self):
        for name, text in self._screens().items():
            with self.subTest(screen=name):
                rendered = self.mod.render(text)
                bare, escaped, idx = [], 0, 0
                while idx < len(rendered):
                    ch = rendered[idx]
                    if ch == "\\":
                        idx += 2
                        continue
                    if ch in self.BARE:
                        bare.append((ch, rendered[max(0, idx - 25):idx + 15]))
                    idx += 1
                self.assertEqual(bare, [], f"{name}: неэкранированные символы {bare}")
                for pair in self.PAIRS:
                    count = rendered.count(pair) - rendered.count("\\" + pair)
                    self.assertEqual(count % 2, 0, f"{name}: непарный {pair}")

    def test_dot_inside_italic_is_escaped(self):
        rendered = self.mod.render("__Нельзя подавать вторую.__")
        self.assertEqual(rendered, "_Нельзя подавать вторую\\._")

    def test_bold_with_dot_is_escaped(self):
        self.assertEqual(self.mod.render("**Шаг 2.**"), "*Шаг 2\\.*")

    def test_manual_escape_is_not_doubled(self):
        self.assertEqual(self.mod.render("**Готово\\.**"), "*Готово\\.*")


class PremiumFallbackTests(unittest.TestCase):
    def test_message_falls_back_without_custom_emoji(self):
        from unittest import mock
        from telebot.apihelper import ApiTelegramException

        sent = []

        def fake_send(chat_id, text, **kwargs):
            sent.append(text)
            if "tg://emoji" in text:
                raise ApiTelegramException(
                    "sendMessage", "https://api.telegram.org",
                    {"ok": False, "error_code": 400,
                     "description": "Bad Request: can't parse entities: custom emoji"},
                )
            return "ok"

        original = botmod.cfg.PREMIUM_EMOJI
        botmod.cfg.PREMIUM_EMOJI = {"crown": "5368324170671202286"}
        try:
            with mock.patch.object(botmod.bot, "send_message", fake_send):
                result = botmod.send_msg(1, ":crown: привет")
        finally:
            botmod.cfg.PREMIUM_EMOJI = original

        self.assertEqual(result, "ok")
        self.assertEqual(len(sent), 2)                    # премиум, затем откат
        self.assertIn("tg://emoji", sent[0])
        self.assertNotIn("tg://emoji", sent[1])
        self.assertIn("👑", sent[1])

    def test_other_errors_are_not_swallowed(self):
        from unittest import mock
        from telebot.apihelper import ApiTelegramException

        def fake_send(chat_id, text, **kwargs):
            raise ApiTelegramException(
                "sendMessage", "https://api.telegram.org",
                {"ok": False, "error_code": 400,
                 "description": "Bad Request: message is too long"},
            )

        with mock.patch.object(botmod.bot, "send_message", fake_send):
            with self.assertRaises(ApiTelegramException):
                botmod.send_msg(1, "текст")


class SendFallbackTests(unittest.TestCase):
    """Если Telegram отклонил разметку/цвета, сообщение всё равно уходит."""

    def setUp(self):
        from telebot.apihelper import ApiTelegramException
        self.ApiError = ApiTelegramException

    def _error(self, description: str):
        return self.ApiError(
            "sendMessage", "https://api.telegram.org",
            {"ok": False, "error_code": 400, "description": description},
        )

    def test_style_rejected_falls_back_to_plain_keyboard(self):
        from unittest import mock

        calls = []

        def has_style(markup):
            return any("style" in button
                       for row in markup.to_dict()["inline_keyboard"] for button in row)

        def fake_send(chat_id, text, **kwargs):
            calls.append((text, kwargs))
            markup = kwargs.get("reply_markup")
            if markup is not None and has_style(markup):
                raise self._error("Bad Request: BUTTON_STYLE_INVALID")
            return "ok"

        original_fallback = botmod._last_fallback
        botmod._last_fallback = None
        try:
            with mock.patch.object(botmod.bot, "send_message", fake_send):
                result = botmod.send_msg(1, "**Меню**", reply_markup=botmod.main_menu_kb(1))
            recorded = botmod._last_fallback
        finally:
            botmod._last_fallback = original_fallback

        self.assertEqual(result, "ok")
        # цвета не сдаём сразу: сначала пробуем обычный текст с теми же кнопками
        self.assertEqual(calls[1][0], "Меню")
        self.assertTrue(has_style(calls[1][1]["reply_markup"]))
        # а когда и так не вышло — убираем цвета
        final_kb = calls[-1][1]["reply_markup"].to_dict()["inline_keyboard"]
        self.assertFalse(any("style" in button for row in final_kb for button in row))
        self.assertIsNotNone(recorded)
        self.assertIn("BUTTON_STYLE_INVALID", recorded)

    def test_parse_error_falls_back_to_plain_text(self):
        from unittest import mock

        calls = []

        def fake_send(chat_id, text, **kwargs):
            calls.append((text, kwargs))
            if len(calls) == 1:
                raise self._error("Bad Request: can't parse entities")
            return "ok"

        original_mode = botmod.bot.parse_mode
        with mock.patch.object(botmod.bot, "send_message", fake_send):
            botmod.send_msg(1, "**Жирный** текст с точкой.")
        self.assertEqual(len(calls), 2)
        plain, _ = calls[1]
        self.assertEqual(plain, "Жирный текст с точкой.")
        self.assertNotIn("\\", plain)
        self.assertEqual(botmod.bot.parse_mode, original_mode)

    def test_keyboard_rejected_still_delivers_text(self):
        from unittest import mock

        calls = []

        def fake_send(chat_id, text, **kwargs):
            calls.append((text, kwargs))
            if "reply_markup" in kwargs:
                raise self._error("Bad Request: can't parse entities: unsupported keyboard")
            return "ok"

        with mock.patch.object(botmod.bot, "send_message", fake_send):
            result = botmod.send_msg(1, "**Меню**", reply_markup=botmod.main_menu_kb(1))
        self.assertEqual(result, "ok")
        self.assertNotIn("reply_markup", calls[-1][1])
        self.assertEqual(calls[-1][0], "Меню")

    def test_plain_text_conversion(self):
        text = "**Жирный** __курсив__ [ссылка](http://x) :crown: и `код`"
        plain = botmod.plain_text(text)
        self.assertEqual(plain, "Жирный курсив ссылка (http://x) 👑 и код")
        # экранирование снимается, разметка не показывается
        self.assertEqual(botmod.plain_text("Цена 1\\.5"), "Цена 1.5")

    def test_exception_reporter_reports_to_admins(self):
        from unittest import mock

        sent = []
        original_error = botmod._last_error
        botmod._error_reported_at.clear()

        def fake_send(chat_id, text, **kwargs):
            sent.append((chat_id, text))
            return "ok"

        try:
            with mock.patch.object(botmod.bot, "send_message", fake_send):
                handled = botmod.report_exception(RuntimeError("тестовая ошибка"))
            self.assertTrue(handled)
            self.assertIn("RuntimeError", botmod._last_error)
        finally:
            botmod._last_error = original_error
            botmod._error_reported_at.clear()

        self.assertEqual({chat for chat, _ in sent}, set(cfg.ADMIN_IDS))
        self.assertTrue(all("тестовая ошибка" in text for _, text in sent))


class PollingRecoveryTests(unittest.TestCase):
    """ReadTimeout на api.telegram.org не должен ронять бота и спамить админов."""

    def test_network_error_is_not_reported_to_admins(self):
        from unittest import mock
        import requests

        sent = []
        original_error = botmod._last_error
        botmod._error_reported_at.clear()
        try:
            with mock.patch.object(botmod.bot, "send_message",
                                   lambda chat_id, text, **kw: sent.append(chat_id)):
                handled = botmod.report_exception(
                    requests.exceptions.ReadTimeout(
                        "HTTPSConnectionPool(host='api.telegram.org', port=443): "
                        "Read timed out. (read timeout=30)"
                    )
                )
            self.assertTrue(handled)
            self.assertIn("ReadTimeout", botmod._last_error)
        finally:
            botmod._last_error = original_error

        self.assertEqual(sent, [], "админам не должно приходить сообщение о таймауте сети")

    def test_polling_restarts_after_timeout(self):
        from unittest import mock
        import requests

        calls = []
        slept = []

        def flaky(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise requests.exceptions.ReadTimeout("read timeout=45")

        with mock.patch.object(botmod.bot, "infinity_polling", flaky), \
                mock.patch.object(botmod.time, "sleep", slept.append):
            botmod.poll_forever()

        self.assertEqual(len(calls), 2, "после таймаута поллинг должен перезапуститься")
        self.assertEqual(slept, [3])
        self.assertEqual(calls[0]["long_polling_timeout"], 20)
        # read timeout заметно больше long polling, иначе сеть рвёт ожидание
        self.assertGreater(calls[0]["timeout"], calls[0]["long_polling_timeout"] + 10)


class SingleInstanceTests(unittest.TestCase):
    """409 Conflict: второй поллинг того же токена — объясняем и не спамим."""

    def test_conflict_is_explained_once(self):
        from unittest import mock

        sent = []
        original = botmod._conflict_reported
        botmod._conflict_reported = False

        def fake_send(chat_id, text, **kwargs):
            sent.append((chat_id, text))
            return "ok"

        try:
            with mock.patch.object(botmod.bot, "send_message", fake_send):
                watcher = botmod._ConflictCatcher(level=logging.ERROR)
                record = logging.LogRecord(
                    "telebot", logging.ERROR, __file__, 1,
                    "Infinity polling exception: A request to the Telegram API was "
                    "unsuccessful. Error code: 409. Description: Conflict: terminated "
                    "by other getUpdates request; make sure that only one bot instance "
                    "is running", None, None,
                )
                watcher.emit(record)
                self.assertEqual({chat for chat, _ in sent}, set(cfg.ADMIN_IDS))
                self.assertTrue(all("409" in text for _, text in sent))

                before = len(sent)
                watcher.emit(record)   # повторно не пишем
                self.assertEqual(len(sent), before)
        finally:
            botmod._conflict_reported = original

    def test_other_log_lines_are_ignored(self):
        from unittest import mock

        sent = []
        original = botmod._conflict_reported
        botmod._conflict_reported = False
        try:
            with mock.patch.object(botmod.bot, "send_message",
                                   lambda chat_id, text, **kw: sent.append(chat_id)):
                watcher = botmod._ConflictCatcher(level=logging.ERROR)
                watcher.emit(logging.LogRecord(
                    "telebot", logging.ERROR, __file__, 1, "Read timeout", None, None))
                self.assertEqual(sent, [])
                self.assertFalse(botmod._conflict_reported)
        finally:
            botmod._conflict_reported = original

    def test_instance_lock_lives_in_data_dir(self):
        self.assertTrue(botmod.LOCK_PATH.startswith(cfg.DATA_DIR))
        handle = botmod.acquire_instance_lock()
        self.assertIsNotNone(handle)
        self.assertTrue(os.path.exists(botmod.LOCK_PATH))
        handle.close()


class ValidationTests(unittest.TestCase):
    def test_has_link_generic(self):
        # Общий детектор ссылок используется только для необязательной ссылки
        # (профиль Fandom у редактора Вики). Канал КМ проверяется белым списком.
        for text in [
            "https://youtube.com/@darkz", "http://t.me/void", "www.example.com/c",
            "t.me/voidsmp", "youtube.com/watch?v=1", "канал.рф/void",
            "https://vk.com/id1", "discord.gg/abc",
        ]:
            with self.subTest(text=text):
                self.assertTrue(botmod.has_link(text))
        for text in [
            "нет", "просто название канала", "стримы", "1.20",
            "мой канал 5 раз", "https://x",
        ]:
            with self.subTest(text=text):
                self.assertFalse(botmod.has_link(text))

    def test_channel_accepts_only_youtube_and_twitch(self):
        accepted = [
            "https://youtube.com/@darkz",
            "https://www.youtube.com/channel/UC123",
            "m.youtube.com/watch?v=abc",
            "youtube.com/@darkz",
            "https://youtu.be/abc123",
            "youtu.be/abc123",
            "https://twitch.tv/darkz",
            "www.twitch.tv/darkz",
            "https://clips.twitch.tv/AbcDef",
            "Мой канал: youtube.com/@darkz и twitch.tv/darkz",
        ]
        rejected = [
            "нет канала", "просто текст", "@darkz",
            "https://t.me/voidsmp", "https://vk.com/id1",
            "https://tiktok.com/@darkz", "https://discord.gg/abc",
            "https://youtube.com", "https://twitch.tv/",
            "https://youtube.com.evil.com/@darkz",
            "https://notyoutube.com/@darkz", "https://x",
        ]
        for text in accepted:
            with self.subTest(accepted=text):
                self.assertIsNone(botmod.link_error(cfg.CONTENT_MAKER, 0, text))
        for text in rejected:
            with self.subTest(rejected=text):
                self.assertIsNotNone(botmod.link_error(cfg.CONTENT_MAKER, 0, text))

    def test_link_error_rules(self):
        self.assertIsNotNone(botmod.link_error(cfg.CONTENT_MAKER, 0, "нет канала"))
        self.assertIsNotNone(botmod.link_error(cfg.CONTENT_MAKER, 0, "t.me/voidsmp"))
        self.assertIsNone(botmod.link_error(cfg.CONTENT_MAKER, 1, "без ссылки"))
        self.assertIsNone(botmod.link_error(cfg.WIKI_EDITOR, 1, "нет"))
        # У вики ссылка на Fandom по-прежнему принимается
        self.assertIsNone(botmod.link_error(
            cfg.WIKI_EDITOR, 1, "https://voidsmp.fandom.com/wiki/User:Darkz"
        ))
        self.assertIsNotNone(botmod.link_error(cfg.WIKI_EDITOR, 1, "просто текст"))
        self.assertIsNone(botmod.link_error(cfg.HELPER, 1, "просто текст"))


class StoreTests(unittest.TestCase):
    def test_create_update_and_persist(self):
        path = os.path.join(TMP, f"store_{uuid.uuid4().hex}.json")
        store = ApplicationStore(path)
        app = store.create(user_id=42, role="helper", projects=[],
                           answers=[{"q": "Q", "a": "A"}], created_at="2026-11-10T12:00:00+03:00")
        self.assertEqual(app["id"], 1)
        self.assertEqual(store.pending_for_user(42)[0]["id"], 1)
        store.record_admin_message(1, 5992994003, 555)
        updated = store.update(1, status="approved", decided_by=5992994003)
        self.assertEqual(updated["status"], "approved")
        self.assertEqual(len(store.by_user(42)), 1)
        self.assertEqual(store.recent(1)[0]["id"], 1)

        reopened = ApplicationStore(path)
        self.assertEqual(reopened.get(1)["status"], "approved")
        self.assertEqual(reopened.get(1)["admin_messages"]["5992994003"], 555)
        self.assertEqual(reopened.create(user_id=43, role="helper")["id"], 2)
        self.assertFalse(reopened.pending_for_user(42))


if __name__ == "__main__":
    unittest.main(verbosity=2)
