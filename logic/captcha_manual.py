"""Ручной ввод капчи: картинка уходит в Telegram, ответ приходит сообщением.

Зачем: провайдер ИИ периодически отвечает 503/502, а капча живёт секунды.
Если включить ручной режим, бот присылает картинку в чат, человек пишет
ответ обычным сообщением, и бот вставляет его в игру тем же путём, что и
ответ ИИ. Ничего в игровом протоколе не меняется — меняется только
источник текста.

Режимы (logic/settings.py, ключ captcha_manual):
    off      — только ИИ;
    fallback — ИИ, а если он не смог, спросить человека;
    always   — спросить человека сразу, ИИ не дёргать.

Транспорт (Telegram) подключается через set_asker(): модуль ничего не
знает про telebot и остаётся тестируемым без сети.
"""
from __future__ import annotations

import queue
import threading
import time

from logic.captcha import KIND_IMAGE_URL, FIELD_MAX_LEN, clean_text, looks_like_answer

MODES = ("off", "fallback", "always")

# Сколько ждём ответ человека. Внутриигровое окно капчи живёт меньше
# минуты, дольше держать бессмысленно.
MANUAL_TIMEOUT = 45.0

_lock = threading.Lock()
_asker = None
_pending: list = []


def manual_mode() -> str:
    """Текущий режим из настроек. По умолчанию выключен."""
    try:
        from logic.settings import get_settings
        value = str(getattr(get_settings(), "captcha_manual", "off") or "off").strip().lower()
    except Exception:
        return "off"
    return value if value in MODES else "off"


class Request:
    """Одна капча, которую должен решить человек."""

    def __init__(self, caption: str, image: bytes, source: str = ""):
        self.caption = caption
        self.image = image
        self.source = source
        self.created = time.time()
        self._queue: queue.Queue = queue.Queue(maxsize=1)

    def wait(self, timeout: float | None = None):
        try:
            return self._queue.get(timeout=MANUAL_TIMEOUT if timeout is None else timeout)
        except queue.Empty:
            return None

    def answer(self, text: str) -> bool:
        try:
            self._queue.put_nowait(text)
            return True
        except queue.Full:
            return False


def set_asker(fn) -> None:
    """Зарегистрировать транспорт: fn(request) -> True, если отправил."""
    global _asker
    with _lock:
        _asker = fn


def pending_count() -> int:
    with _lock:
        return len(_pending)


def resolve(text: str):
    """Ответ человека: закрывает самую старую висящую капчу."""
    text = clean_text(text).strip()
    if not text:
        return None
    with _lock:
        request = _pending.pop(0) if _pending else None
    if request is None:
        return None
    request.answer(text)
    return request


def cancel_all() -> int:
    """Сбросить ожидания (например, по кнопке «Отмена»)."""
    with _lock:
        count = len(_pending)
        _pending.clear()
    return count


def ask(request: Request, timeout: float | None = None):
    """Отдать капчу транспорту и ждать текст. None — не дождались."""
    timeout = MANUAL_TIMEOUT if timeout is None else timeout
    with _lock:
        asker = _asker
    if asker is None:
        return None
    with _lock:
        _pending.append(request)
    try:
        if not asker(request):
            return None
        answer = request.wait(timeout)
    finally:
        with _lock:
            if request in _pending:
                _pending.remove(request)
    if not answer:
        return None
    answer = clean_text(answer).strip(' `"\'')
    if not looks_like_answer(answer, image=True):
        return None
    return answer[:FIELD_MAX_LEN]


class ManualCaptchaSolver:
    """Последний решатель в цепочке: спрашивает человека."""

    name = "manual"

    def __init__(self, *, log=None, mode=None):
        self.log = log or (lambda message: None)
        self._mode = mode

    def _enabled(self) -> bool:
        mode = self._mode if self._mode is not None else manual_mode()
        return mode in ("fallback", "always")

    def solve(self, challenge):
        if challenge is None or challenge.kind != KIND_IMAGE_URL:
            return None
        if not self._enabled():
            return None
        image = challenge.image
        if not image:
            try:
                from logic.captcha import download_image
                image = download_image(challenge.image_url)
            except Exception as exc:
                self.log(f"[КАПЧА] ручной ввод: не скачал картинку ({type(exc).__name__})")
                return None
            challenge.image = image
        if not image:
            return None

        caption = challenge.text or challenge.source or "капча"
        request = Request(caption=caption, image=image, source=challenge.source)
        self.log("[КАПЧА] жду ответ человека в Telegram")
        answer = ask(request)
        if not answer:
            self.log("[КАПЧА] человек не ответил за отведённое время")
            return None
        challenge.solved_by = self.name
        self.log(f"[КАПЧА] человек ввёл ответ: {answer}")
        return answer
