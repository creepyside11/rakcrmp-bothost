"""Настройки бота, которые задаются из Telegram и переживают перезапуск.

Здесь лежат пароль по умолчанию для новых аккаунтов, задача по умолчанию
и настройки капчи через ИИ (Base URL, токен, модель, медиа-вход). Те же
настройки читает мини-приложение — второй копии в другом файле нет.

Зачем пароль отдельной настройкой. При автозамене забаненного аккаунта
новый создавался с паролем старого, а при массовой регистрации пароль
вводился руками каждый раз. Хранить его в одном месте — и в реестре не
плодятся разные пароли, и в accounts.json не уезжает пустая строка, из-за
которой add_bot вообще отказывался создавать аккаунт.

Файл: bot_settings.json рядом с accounts.json.
"""

from __future__ import annotations

import json
import os
import re
import threading
from urllib.parse import urlsplit

from runtime_paths import state_path

SETTINGS_FILE = state_path("bot_settings.json")

# Задача, с которой создаётся новый аккаунт, если ничего не выбрано.
DEFAULT_TASK = "lvl"

# Задачи, которые вообще имеет смысл ставить новому аккаунту.
KNOWN_TASKS = ("lvl", "quest", "mine", "factory", "bus", "farm", "level_check",
               "ad", "gather", "gather2", "icebridge", "stop")

# Задачи, которым не нужны ни опрос статистики через /mm, ни выход в мир:
# у них свой экран и свои тайминги.
#
# «Проверка уровня» здесь потому, что она и есть проверка: сама себя она
# не запускает. «Ледяные мосты» — по прямой просьбе: /mm и переход в мир
# на событии шлют пакеты в чужой интерфейс и сбивают забег, который
# укладывается в тридцать пять секунд.
QUIET_TASKS = ("level_check", "icebridge")

# Задачи, с которых аккаунт нельзя переключить. Реклама — отдельный
# способ: аккаунты под неё создаются пачкой, живут в своей вкладке и
# переключение режима у них запрещено. Иначе «рекламный» аккаунт уезжает
# в качку, и пул рекламы молча пустеет.
LOCKED_TASKS = ("ad",)

# Реклама в общем чате: пул сообщений и тайминги.
# AD_DELAY — сколько ждать после подтверждения спавна и игроков, прежде
# чем сказать первое сообщение. AD_INTERVAL — промежуток между отправками.
AD_DELAY = 20.0
AD_INTERVAL = 20.0
# Сообщение длиннее этого сервер обрезает сам, и в чат уезжает обрубок.
AD_MESSAGE_LIMIT = 128
AD_MESSAGES_MAX = 40

# «Ледяные мосты»: сколько секунд ждать перед перемещением на чекпоинт и
# сколько — после чекпоинта, перед перемещением на финиш. Мост проходится
# телепортом, поэтому время задаётся задержкой, а не сроком «успеть к
# секунде». Значения дают привычные 15 и 35 секунд от начала забега.
ICE_DELAY_CHECKPOINT = 5.0
ICE_DELAY_FINISH = 10.0

# Пароль по умолчанию. Он же подставляется в мастер массовой регистрации,
# если человек не ввёл свой.
DEFAULT_PASSWORD = "55337q"

# Капча-картинка через ИИ. Модель должна принимать изображения (Chat
# Completions + image_url), поэтому Base URL по умолчанию — OpenAI.
DEFAULT_CAPTCHA_BASE_URL = "https://api.openai.com/v1"

# Модель и деньги не проверяются на «похожесть»: список провайдеров и их
# идентификаторов не помещается в константу. Проверяем только форму.
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$")

# ИИ-куратор рекламной фермы. Это отдельная модель, не капча и не
# «ИИ Командир»: у куратора свой ключ и свой Base URL. Пустой ключ
# допустим для локального провайдера без авторизации.
DEFAULT_CURATOR_BASE_URL = "https://api.openai.com/v1"
DEFAULT_CURATOR_MODEL = "gpt-4o-mini"
DEFAULT_CURATOR_WAVE_INTERVAL = 120.0
CURATOR_WAVE_INTERVAL_MIN = 15.0
CURATOR_WAVE_INTERVAL_MAX = 86400.0


def clean_curator_base_url(value: str) -> str:
    """Проверить Base URL куратора.

    В отличие от капчи, тут разрешён http: куратор может стоять на
    локальном Ollama/vLLM. Логин, query и fragment запрещены — ключ и
    запрос не должны утекать в URL.
    """
    value = (value or "").strip().rstrip("/")
    if not value:
        return ""
    parts = urlsplit(value)
    if (parts.scheme not in ("http", "https") or not parts.hostname
            or parts.username or parts.password or parts.query or parts.fragment):
        raise ValueError("Base URL должен быть http/https-адресом без логина и параметров")
    return value


def clean_captcha_base_url(value: str) -> str:
    """Проверить Base URL. Пустая строка — «взять из окружения».

    Только HTTPS и без учётных данных: по этому адресу уходит ключ и
    картинка капчи, и http/встроенный логин утекли бы в открытом виде.
    """
    value = (value or "").strip().rstrip("/")
    if not value:
        return ""
    parts = urlsplit(value)
    if (parts.scheme != "https" or not parts.hostname or parts.username
            or parts.password or parts.query or parts.fragment):
        raise ValueError("Base URL должен быть HTTPS-адресом без логина и параметров")
    return value


class Settings:
    """Простое хранилище настроек в JSON с сохранением на диск."""

    def __init__(self, path: str | None = None, *, log=None):
        self.path = path or SETTINGS_FILE
        self.log = log or (lambda _m: None)
        self._lock = threading.RLock()
        self._data: dict = {
            "base_password": DEFAULT_PASSWORD,
            "default_task": DEFAULT_TASK,
            # Сколько аккаунтов разрешено создавать одной партией.
            "batch_limit": 50,
            # Какой прокси ставить новому аккаунту при автозамене
            # забаненного. "inherit" — тот же, что был у старого;
            # "pool" — взять рабочий узел из пула; "none" — своё IP;
            # иначе это готовая строка прокси или имя сохранённого.
            "replace_proxy": "inherit",
            # Капча-картинка через ИИ. Пустые base_url/model/ключ означают
            # «взять из CAPTCHA_* в окружении или .env» — старые установки
            # продолжают работать без переноса настроек.
            "captcha_ai_enabled": True,
            "captcha_ai_media": True,
            "captcha_ai_base_url": "",
            "captcha_ai_api_key": "",
            "captcha_ai_model": "",
            # Ручной ввод капчи в Telegram: "off" | "fallback" | "always".
            # fallback — ИИ пробует сам, при ошибке (503/лимит/пустой ответ)
            # картинка уходит в чат и человек пишет ответ сообщением.
            "captcha_manual": "off",
            # Реклама в общем чате. Пул: каждый раз берётся одно случайное
            # сообщение, чтобы в чат не уходила одна и та же строка.
            "ad_messages": [],
            "ad_delay": AD_DELAY,
            "ad_interval": AD_INTERVAL,
            # Задержки «Ледяных мостов»: пауза до чекпоинта и пауза
            # после него.
            "ice_delay_checkpoint": ICE_DELAY_CHECKPOINT,
            "ice_delay_finish": ICE_DELAY_FINISH,
            # ИИ-куратор рекламной фермы. Волна идёт сама; интервал —
            # пауза между волнами, а не задержка перед первым запуском.
            "curator_ai_base_url": DEFAULT_CURATOR_BASE_URL,
            "curator_ai_api_key": "",
            "curator_ai_model": DEFAULT_CURATOR_MODEL,
            "curator_wave_interval": DEFAULT_CURATOR_WAVE_INTERVAL,
        }
        self.load()

    # --- чтение/запись ---

    def load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as exc:
            self.log(f"[НАСТРОЙКИ] не прочитал {self.path}: {exc}")
            return
        if not isinstance(data, dict):
            return
        with self._lock:
            for key in ("base_password", "default_task", "batch_limit",
                        "replace_proxy", "captcha_ai_enabled",
                        "captcha_ai_media", "captcha_ai_base_url",
                        "captcha_ai_api_key", "captcha_ai_model",
                        "captcha_manual", "ad_messages", "ad_delay",
                        "ad_interval", "ice_delay_checkpoint",
                        "ice_delay_finish", "curator_ai_base_url",
                        "curator_ai_api_key", "curator_ai_model",
                        "curator_wave_interval"):
                if key in data:
                    self._data[key] = data[key]

    def save(self) -> None:
        with self._lock:
            payload = dict(self._data)
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except Exception as exc:
            self.log(f"[НАСТРОЙКИ] не сохранил {self.path}: {exc}")

    # --- поля ---

    @property
    def base_password(self) -> str:
        with self._lock:
            return str(self._data.get("base_password") or "").strip()

    @base_password.setter
    def base_password(self, value: str) -> None:
        value = (value or "").strip()
        with self._lock:
            self._data["base_password"] = value
        self.save()

    @property
    def default_task(self) -> str:
        with self._lock:
            task = str(self._data.get("default_task") or DEFAULT_TASK).strip().lower()
        return task if task in KNOWN_TASKS else DEFAULT_TASK

    @default_task.setter
    def default_task(self, value: str) -> None:
        value = (value or "").strip().lower()
        if value not in KNOWN_TASKS:
            value = DEFAULT_TASK
        with self._lock:
            self._data["default_task"] = value
        self.save()

    @property
    def replace_proxy(self) -> str:
        with self._lock:
            return str(self._data.get("replace_proxy") or "inherit").strip()

    @replace_proxy.setter
    def replace_proxy(self, value: str) -> None:
        value = (value or "inherit").strip() or "inherit"
        with self._lock:
            self._data["replace_proxy"] = value
        self.save()

    @property
    def batch_limit(self) -> int:
        with self._lock:
            try:
                return max(1, int(self._data.get("batch_limit") or 50))
            except (TypeError, ValueError):
                return 50

    @batch_limit.setter
    def batch_limit(self, value) -> None:
        try:
            number = max(1, min(500, int(value)))
        except (TypeError, ValueError):
            return
        with self._lock:
            self._data["batch_limit"] = number
        self.save()

    # --- капча через ИИ -------------------------------------------------

    @property
    def captcha_ai_enabled(self) -> bool:
        with self._lock:
            return bool(self._data.get("captcha_ai_enabled", True))

    @captcha_ai_enabled.setter
    def captcha_ai_enabled(self, value) -> None:
        with self._lock:
            self._data["captcha_ai_enabled"] = bool(value)
        self.save()

    @property
    def captcha_ai_media(self) -> bool:
        """Отправлять ли саму картинку модели (vision-вход)."""
        with self._lock:
            return bool(self._data.get("captcha_ai_media", True))

    @captcha_ai_media.setter
    def captcha_ai_media(self, value) -> None:
        with self._lock:
            self._data["captcha_ai_media"] = bool(value)
        self.save()

    @property
    def captcha_ai_base_url(self) -> str:
        with self._lock:
            return str(self._data.get("captcha_ai_base_url") or "").strip()

    @captcha_ai_base_url.setter
    def captcha_ai_base_url(self, value: str) -> None:
        value = clean_captcha_base_url(value)
        with self._lock:
            self._data["captcha_ai_base_url"] = value
        self.save()

    @property
    def captcha_ai_api_key(self) -> str:
        with self._lock:
            return str(self._data.get("captcha_ai_api_key") or "").strip()

    @captcha_ai_api_key.setter
    def captcha_ai_api_key(self, value: str) -> None:
        value = (value or "").strip()
        if len(value) > 4096:
            raise ValueError("Ключ длиннее 4096 символов — это не ключ")
        with self._lock:
            self._data["captcha_ai_api_key"] = value
        self.save()

    @property
    def captcha_ai_model(self) -> str:
        with self._lock:
            return str(self._data.get("captcha_ai_model") or "").strip()

    @captcha_ai_model.setter
    def captcha_ai_model(self, value: str) -> None:
        value = (value or "").strip()
        if value and not _MODEL_RE.match(value):
            raise ValueError("ID модели: латиница, цифры и . _ : / -")
        with self._lock:
            self._data["captcha_ai_model"] = value
        self.save()

    # --- ИИ-куратор рекламы ------------------------------------------

    @property
    def curator_ai_base_url(self) -> str:
        with self._lock:
            return str(self._data.get("curator_ai_base_url") or "").strip()

    @curator_ai_base_url.setter
    def curator_ai_base_url(self, value: str) -> None:
        value = clean_curator_base_url(value)
        with self._lock:
            self._data["curator_ai_base_url"] = value
        self.save()

    @property
    def curator_ai_api_key(self) -> str:
        with self._lock:
            return str(self._data.get("curator_ai_api_key") or "").strip()

    @curator_ai_api_key.setter
    def curator_ai_api_key(self, value: str) -> None:
        value = (value or "").strip()
        if len(value) > 4096:
            raise ValueError("Ключ длиннее 4096 символов — это не ключ")
        with self._lock:
            self._data["curator_ai_api_key"] = value
        self.save()

    @property
    def curator_ai_model(self) -> str:
        with self._lock:
            return str(self._data.get("curator_ai_model") or "").strip()

    @curator_ai_model.setter
    def curator_ai_model(self, value: str) -> None:
        value = (value or "").strip()
        if value and not _MODEL_RE.match(value):
            raise ValueError("ID модели: латиница, цифры и . _ : / -")
        with self._lock:
            self._data["curator_ai_model"] = value
        self.save()

    @property
    def curator_wave_interval(self) -> float:
        """Пауза между волнами куратора, секунды."""
        with self._lock:
            raw = self._data.get("curator_wave_interval", DEFAULT_CURATOR_WAVE_INTERVAL)
        return self._clamp_seconds(
            raw, DEFAULT_CURATOR_WAVE_INTERVAL,
            CURATOR_WAVE_INTERVAL_MIN, CURATOR_WAVE_INTERVAL_MAX)

    @curator_wave_interval.setter
    def curator_wave_interval(self, value) -> None:
        with self._lock:
            self._data["curator_wave_interval"] = self._clamp_seconds(
                value, DEFAULT_CURATOR_WAVE_INTERVAL,
                CURATOR_WAVE_INTERVAL_MIN, CURATOR_WAVE_INTERVAL_MAX)
        self.save()

    def curator_public(self) -> dict:
        """Настройки куратора для панели: ключ наружу не отдаётся."""
        key = self.curator_ai_api_key
        return {
            "base_url": self.curator_ai_base_url,
            "model": self.curator_ai_model,
            "has_key": bool(key),
            "key_hint": ("…" + key[-4:]) if key else "",
            "wave_interval": self.curator_wave_interval,
        }

    @property
    def captcha_manual(self) -> str:
        """Режим ручного ввода: off, fallback или always."""
        with self._lock:
            value = str(self._data.get("captcha_manual") or "off").strip().lower()
        return value if value in ("off", "fallback", "always") else "off"

    @captcha_manual.setter
    def captcha_manual(self, value) -> None:
        value = str(value or "off").strip().lower()
        if value not in ("off", "fallback", "always"):
            raise ValueError("Режим ручного ввода: off, fallback или always")
        with self._lock:
            self._data["captcha_manual"] = value
        self.save()

    # --- реклама ------------------------------------------------------

    @property
    def ad_messages(self) -> list:
        """Пул сообщений. Пустые строки и дубли отбрасываются."""
        with self._lock:
            raw = self._data.get("ad_messages") or []
        if isinstance(raw, str):
            raw = raw.splitlines()
        clean = []
        for item in raw if isinstance(raw, (list, tuple)) else ():
            text = str(item or "").strip()
            if text and text not in clean:
                clean.append(text[:AD_MESSAGE_LIMIT])
            if len(clean) >= AD_MESSAGES_MAX:
                break
        return clean

    @ad_messages.setter
    def ad_messages(self, value) -> None:
        if isinstance(value, str):
            value = value.splitlines()
        clean = []
        for item in value if isinstance(value, (list, tuple)) else ():
            text = str(item or "").strip()
            if text and text not in clean:
                clean.append(text[:AD_MESSAGE_LIMIT])
            if len(clean) >= AD_MESSAGES_MAX:
                break
        with self._lock:
            self._data["ad_messages"] = clean
        self.save()

    @staticmethod
    def _clamp_seconds(raw, default: float, low: float, high: float) -> float:
        """Секунды из чего угодно: мусор даёт значение по умолчанию."""
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = float(default)
        if value != value:  # nan
            value = float(default)
        return max(low, min(high, value))

    @property
    def ad_delay(self) -> float:
        """Пауза после подтверждения спавна перед первым сообщением."""
        with self._lock:
            raw = self._data.get("ad_delay", AD_DELAY)
        return self._clamp_seconds(raw, AD_DELAY, 0.0, 3600.0)

    @ad_delay.setter
    def ad_delay(self, value) -> None:
        with self._lock:
            self._data["ad_delay"] = self._clamp_seconds(value, AD_DELAY, 0.0, 3600.0)
        self.save()

    @property
    def ad_interval(self) -> float:
        """Промежуток между сообщениями в чат."""
        with self._lock:
            raw = self._data.get("ad_interval", AD_INTERVAL)
        return self._clamp_seconds(raw, AD_INTERVAL, 5.0, 3600.0)

    @ad_interval.setter
    def ad_interval(self, value) -> None:
        with self._lock:
            self._data["ad_interval"] = self._clamp_seconds(value, AD_INTERVAL, 5.0, 3600.0)
        self.save()

    def ad_public(self) -> dict:
        """Настройки рекламы для мини-приложения и Telegram."""
        return {
            "messages": self.ad_messages,
            "delay": self.ad_delay,
            "interval": self.ad_interval,
            "message_limit": AD_MESSAGE_LIMIT,
            "messages_max": AD_MESSAGES_MAX,
        }

    # --- ледяные мосты ------------------------------------------------

    @property
    def ice_delay_checkpoint(self) -> float:
        """Пауза от начала забега до перемещения на чекпоинт."""
        with self._lock:
            raw = self._data.get("ice_delay_checkpoint", ICE_DELAY_CHECKPOINT)
        return self._clamp_seconds(raw, ICE_DELAY_CHECKPOINT, 0.0, 600.0)

    @ice_delay_checkpoint.setter
    def ice_delay_checkpoint(self, value) -> None:
        with self._lock:
            self._data["ice_delay_checkpoint"] = self._clamp_seconds(
                value, ICE_DELAY_CHECKPOINT, 0.0, 600.0)
        self.save()

    @property
    def ice_delay_finish(self) -> float:
        """Пауза от прихода на чекпоинт до перемещения на финиш."""
        with self._lock:
            raw = self._data.get("ice_delay_finish", ICE_DELAY_FINISH)
        return self._clamp_seconds(raw, ICE_DELAY_FINISH, 0.0, 600.0)

    @ice_delay_finish.setter
    def ice_delay_finish(self, value) -> None:
        with self._lock:
            self._data["ice_delay_finish"] = self._clamp_seconds(
                value, ICE_DELAY_FINISH, 0.0, 600.0)
        self.save()

    def ice_public(self) -> dict:
        """Задержки мостов и геометрия ног для панели.

        Расстояния и время перемещения считаются в задаче по координатам:
        второй копии этих чисел здесь нет, иначе панель и бот разъедутся
        при первой же правке координат.
        """
        payload = {
            "delay_checkpoint": self.ice_delay_checkpoint,
            "delay_finish": self.ice_delay_finish,
            "legs": [],
        }
        try:
            from logic.icebridge import LEG_SPEED, legs

            payload["legs"] = legs()
            payload["speed"] = LEG_SPEED
        except Exception:
            payload["legs"] = []
        return payload

    def captcha_ai_public(self) -> dict:
        """Настройки капчи для интерфейсов. Ключ наружу не отдаётся."""
        key = self.captcha_ai_api_key
        return {
            "enabled": self.captcha_ai_enabled,
            "media": self.captcha_ai_media,
            "manual": self.captcha_manual,
            "base_url": self.captcha_ai_base_url,
            "model": self.captcha_ai_model,
            "has_key": bool(key),
            "key_hint": ("…" + key[-4:]) if key else "",
        }

    # --- удобства ---

    def password_or(self, fallback: str = "") -> str:
        """Пароль для нового аккаунта: базовый, иначе переданный, иначе дефолт."""
        return self.base_password or (fallback or "").strip() or DEFAULT_PASSWORD

    def as_dict(self) -> dict:
        with self._lock:
            return dict(self._data)


# Один экземпляр на процесс: настройки читают и менеджер, и Telegram.
_settings: Settings | None = None
_settings_lock = threading.Lock()


def get_settings(path: str | None = None, *, log=None) -> Settings:
    global _settings
    with _settings_lock:
        if _settings is None:
            _settings = Settings(path, log=log)
        return _settings


def reset_settings() -> None:
    """Сбросить синглтон (тесты)."""
    global _settings
    with _settings_lock:
        _settings = None
