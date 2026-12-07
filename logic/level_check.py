"""Однократная проверка статистики после входа и спавна."""

import re
import threading
import time

from logic import stats
from logic.bot_tasks import BaseTask
from logic.menu import dialog_signature
from logic.npc_dialog import clean
from logic.spawn import is_spawned_position


TASK_KEY = "level_check"
_INTRO = re.compile(r"\b(?:дяд\w* слав\w*|слава|вячеслав|пролог\w*|обучен\w*|вводн\w* квест\w*)\b")
_PROTECTED = re.compile(r"капч|captcha|античит|anti[ -]?cheat|проверка на бота|проверка администрац")
_SKIP = re.compile(r"^(?:пропустить|да,\s*пропустить|отказаться|прервать)\b")
_CONFIRM_SKIP = re.compile(r"(?:уверен|подтверд|хотит|желае).*(?:пропуст|прерват|отказ)")
_DISMISS = {"нет", "не сейчас", "не хочу", "позже", "отмена", "закрыть"}


def _skip_button(title, text, buttons):
    """Выбрать только подписанную кнопку пропуска вводного диалога."""
    prompt = clean(text).casefold()
    context = f"{clean(title).casefold()} {prompt}"
    if not _INTRO.search(context) or _PROTECTED.search(context):
        return None
    labels = [(key, clean(label).casefold().rstrip(" .!?")) for key, label in buttons]
    for key, label in labels:
        if _SKIP.search(label):
            return key
    alternatives = {"да", "подтвердить"} if _CONFIRM_SKIP.search(prompt) else _DISMISS
    return next((key for key, label in labels if label in alternatives), None)


class LevelCheckTask(BaseTask):
    SPAWN_TIMEOUT = 120.0
    QUIET_SECONDS = 3.0

    def __init__(self, bot):
        super().__init__(bot)
        self.name = "Проверка уровня"
        self._stop_event = threading.Event()
        self._lock = threading.RLock()
        self._last_dialog_at = time.monotonic()
        self._npc_reply = None
        self._checking = False
        self._verification = False

    def _active(self):
        return (
            self.running and self.bot.session is self.session
            and self.session is not None and self.session.connected
            and not self.bot.stopping and not self.bot.is_banned
            and not getattr(self.bot, "manual_web_control", False)
            and not getattr(self.bot, "lua_ui_control", False)
        )

    def stop(self):
        with self._lock:
            super().stop()
            self._stop_event.set()

    def on_receive_json(self, interface_id, data):
        if interface_id == 26 and isinstance(data, dict):
            with self._lock:
                if self._active():
                    if data.get("c") == 1:
                        self._verification = False
                        self._last_dialog_at = time.monotonic()
                    elif data.get("u"):
                        if not self._verification:
                            self.bot.add_log("[ПРОВЕРКА УРОВНЯ] Ожидаю завершения проверки входа")
                        self._verification = True

    def on_npc_dialog(self, name, text, model, buttons):
        with self._lock:
            if not self._active() or self._checking or self._verification:
                return
            options = [(int(button["key"]), button.get("text")) for button in buttons or ()
                       if isinstance(button, dict) and str(button.get("key")).isdecimal()]
            key = _skip_button(name, text, options)
            now = time.monotonic()
            signature = (clean(name), clean(text), key)
            if key is not None and (signature != self._npc_reply or now - self._last_dialog_at >= 2.0):
                if self.api.send_npc_dialog_response(key):
                    self._npc_reply = signature
                    self._last_dialog_at = now
                    self.bot.add_log("[ПРОВЕРКА УРОВНЯ] Пропущен вводный диалог НПС")

    def on_dialog(self, dialog_id, style, title, info, button1, button2):
        # У списков и полей ввода другой смысл кнопок; здесь только сообщения.
        if style != 0:
            return
        with self._lock:
            if not self._active() or self._checking or self._verification:
                return
            choice = _skip_button(title, info, ((1, button1), (0, button2)))
            if choice is not None and self.bot.menu_answerer.answer(
                self.session, dialog_id, response=choice, signature=dialog_signature(style, title, info),
                note="пропуск обучения",
            ):
                self._last_dialog_at = time.monotonic()

    def _wait_until_ready(self):
        deadline = time.monotonic() + self.SPAWN_TIMEOUT
        spawned_since = None
        while time.monotonic() < deadline:
            with self._lock:
                if not self._active():
                    return False
                now = time.monotonic()
                if is_spawned_position(self.api.getbotposition()):
                    if spawned_since is None:
                        spawned_since = now
                    if not self._verification and now - max(spawned_since, self._last_dialog_at) >= self.QUIET_SECONDS:
                        self._checking = True
                        return True
                else:
                    spawned_since = None
            self._stop_event.wait(0.25)
        self.bot.add_log("[ПРОВЕРКА УРОВНЯ] Вход или спавн не подтвердился вовремя")
        return False

    def _run_loop(self):
        try:
            if not self._wait_until_ready() or not self._active():
                return
            self.bot.add_log("[ПРОВЕРКА УРОВНЯ] Запрашиваю статистику через /mm")
            result = stats.refresh(self.bot, log=self.bot.add_log)
            if self._active():
                if result["ok"]:
                    self.bot.add_log(
                        f"[ПРОВЕРКА УРОВНЯ] Готово: {result['level']}, баланс: {self.bot.get_balance_str()}"
                    )
                else:
                    self.bot.add_log(f"[ПРОВЕРКА УРОВНЯ] {result['error']}")
        except Exception as exc:
            self.bot.add_log(f"[ПРОВЕРКА УРОВНЯ] Сбой: {exc}")
        finally:
            self.running = False
