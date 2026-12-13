"""Рекламный бот: зашёл, скипнул обучение, дождался мира и говорит в чат.

ЗАЧЕМ ОТДЕЛЬНАЯ ЗАДАЧА
    Прокачка уровня и реклама расходятся в самом начале. Качке нужна
    точка на вокзале и /bg, рекламе — только общий мир: бот стоит там,
    куда его высадил сервер, и пишет в чат. Смешивать это в одной задаче
    значило бы тащить в рекламу переходы и /bg, которые ей не нужны.

ПОРЯДОК
    1. Ждём настоящий спавн (не небо, не зона авторизации).
    2. Скипаем обучение — как именно, раздел ниже.
    3. Подтверждаем мир по стриму игроков. Спавн сам по себе ничего не
       значит: сервер отдаёт позицию и чат раньше, чем пускает в поток
       игроков. Если рядом никого — ждём дальше и в чат не пишем.
    4. Пауза AD_DELAY (по умолчанию 20 с) — чтобы бот не сказал первое
       сообщение в ту же секунду, как оказался в мире.
    5. Дальше цикл: взять сообщение из пула, отправить, подождать
       AD_INTERVAL (по умолчанию 20 с), снова.

СКИП ОБУЧЕНИЯ
    Обучение в BR не про диалоги. Это отдельные интерфейсы, и отменяется
    оно пунктом клиентского меню. Снято с записи 13.12, 19:25 — там
    клиент жмёт пункт машинно, без человеческой паузы:

        60.50  << iid=76 {"o":1,"ur":"Cin_FTUE-1"}      интро-кинематик
        63.50  >> iid=76 {"t":1}                         закрыт через 3.00 с
        63.52  << iid=39 {"mq":"Подойти к дяде Славе"}   цель обучения
        63.52  << iid=13 {"i":"Цель изменена"}           всплывашка
        66.82  >> iid=13 {"c":13,"t":1,"s":-1,"b":0}     погашена через 3.30 с
        67.32  >> iid=10 {"r":1,"i":"2. Прекратить прохождение","l":1}
        69.85  << iid=39 {"c":1}                         сервер снял цель
        72.03  << iid=76 {"o":1,"ur":"cinematic_intro-S8_2026"}
        74.14  >> iid=76 {"t":1}                         закрыт через 2.11 с

    То есть скип — это три пакета: закрыть кинематик, ответить на
    всплывашку и выбрать в меню «Прекратить прохождение». Пункт уходит
    вместе с номером («2. ») и индексом 1: сервер сверяет текст, и
    «Прекратить прохождение» без номера не подходит.

    Между гашением всплывашки и пунктом меню здесь 0.50 с. В старой
    записи 10.12 на том же месте 5.42 с — это человек читал меню, а не
    требование протокола. Ориентир теперь 0.50 с, иначе бот всегда
    отстаёт почти на две секунды от живого клиента.

    Почему раньше «не скипалось»: спавн в обучении выглядит настоящим
    (Арзамас, 828/770), is_spawned_position его принимает, а игроков в
    стриме нет — обучение идёт отдельной сессией. Задача считала, что
    «спавн подтверждён, жду игроков», и висела так до таймаута, ни разу
    не отправив пункт меню.

    Пункт долбим повторно, пока не появятся игроки: обучение присылает
    второй кинематик и второй раз показывает цель. Потолок попыток
    (SKIP_TRIES) обязателен — иначе бот засыпал бы сервер пакетами.

ПРОПУСК ПОЕЗДКИ
    Отдельное окно, и отвечается оно не так, как все остальные:

        713.63  << iid=13 {"o":1,"t":5,"i":"Хочешь пропустить поездку?",
                           "d":10,"s":71,"k":"Да","b":0}
        715.66  >> iid=13 {"c":13,"t":0,"s":71,"b":0}

    Здесь t=0, а не 1. Единица — это «погасить», ноль — «нажать кнопку».
    Всё остальное клиент гасит: тосты, «Вы получили Бокситы», «Цель
    изменена», «непрочитанные уведомления». Подтверждается ровно одно
    окно — пропуск поездки, и оно единственное, где в ответе нужен t=0.

    s повторяется из окна, иначе сервер не поймёт, какую кнопку нажали.
    Приём тот же, что с разделом событий в планшете: вернуть серверу его
    собственный идентификатор.

    Записи с этим окном: только 06.11 (TAGANROG, обучение у дяди Славы,
    1066 с). В деках скип не записан, поэтому тайминг взят оттуда: между
    окном и ответом 2.03 с.

ПУЛ СООБЩЕНИЙ
    Сообщений может быть сколько угодно (до AD_MESSAGES_MAX). Каждый раз
    берётся одно случайное, и подряд одно и то же не повторяется: два
    одинаковых сообщения подряд в чате выглядят как спам-скрипт.
    Одно сообщение в пуле — оно и берётся, повтор неизбежен.
"""

from __future__ import annotations

import random
import re
import threading
import time

from logic.bot_tasks import BaseTask
from logic.level_check import _INTRO, _PROTECTED, _skip_button
from logic.menu import dialog_signature
from logic.npc_dialog import clean
from logic.spawn import is_spawned_position

TASK_KEY = "ad"

# Всплывашка, которую клиент показывает перед меню отмены обучения. Именно
# её кнопку жмут, чтобы меню открылось.
_TUTORIAL_NOTICE = re.compile(r"цель\s+изменен|прогресс\s+сохран")

# Кинематик, который идёт уже после обучения. Его появление — признак того,
# что отмена сработала.
_POST_TUTORIAL = re.compile(r"cinematic_intro|после\s+обучен")

# «Хочешь пропустить поездку?» — единственное окно, которое клиент
# подтверждает. Условие составное намеренно: одного «дорог» мало, оно
# ловится в «слишком дорого», и бот жал бы кнопку покупки.
_TRIP_SKIP = re.compile(r"пропустить\s+(?:поездк|дорог)")


def _tutorial_button(name, text, buttons):
    """Кнопка вводного диалога — любая осмысленная, не только «Пропустить».

    Обучение BR идёт диалогами с кнопками «Хорошо», «Далее», «За работу!».
    Искать среди них «Пропустить» бессмысленно: пока диалог не закрыт,
    обучение стоит на месте, а пункт меню отмены относится уже не к чему.
    """
    context = f"{clean(name).casefold()} {clean(text).casefold()}"
    if not _INTRO.search(context) or _PROTECTED.search(context):
        return None
    pairs = [
        (int(button["key"]), button.get("type"))
        for button in buttons or ()
        if isinstance(button, dict) and str(button.get("key")).isdecimal()
    ]
    if not pairs:
        return None
    # bt=1 — основная кнопка («Хорошо», «Да», «За работу!»), bt=0 — «Далее».
    primary = [key for key, kind in pairs if kind == 1]
    return primary[0] if primary else pairs[0][0]


def _as_int(value, fallback: int) -> int:
    """Число из поля интерфейса. В JSON там бывает строка, а бывает ничего."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(fallback)

# --- интерфейсы обучения -------------------------------------------------
CINEMATIC_IID = 76      # интро-кинематик; закрывается {"t": 1}
QUEST_IID = 39          # панель цели квеста, текст в "mq"
NOTIFICATION_IID = 13   # всплывашка с кнопкой; ответ {"c":13,"t":1,"s":..,"b":..}
CALL_IID = 65           # звонок; ответ {"t": 2, "b": 1}

# Пункт клиентского меню обучения. Сервер сверяет текст пункта, поэтому
# уходит ровно та строка, что была у живого клиента, — вместе с номером.
TUTORIAL_MENU_ITEM = "2. Прекратить прохождение"
TUTORIAL_MENU_INDEX = 1

# Паузы — измеренные расстояния в записи, а не выдуманные числа.
# Кинематик закрывается через 2.11-3.00 с (13.12). В старой записи 10.12
# было 6.02 и 7.64 — там человек досматривал вставку.
CINEMATIC_DELAY = (2.0, 3.2)     # 60.50 -> 63.50, 72.03 -> 74.14
NOTICE_PRESS_DELAY = (2.9, 3.7)  # 78.03 -> 81.28, всплывашка -> нажатие
# Нажатие открывает меню на клиенте — сервер в этот момент не присылает
# ничего (проверено: после нажатия в записи ни одного интерфейса). Значит
# ждать нечего: живой клиент жмёт пункт через 0.50 с после гашения
# всплывашки (13.12, 66.82 -> 67.32). В старой записи 10.12 на том же
# месте 5.42 с — это человек читал меню, а не требование протокола.
MENU_OPEN_DELAY = (0.4, 0.7)
# Запасной путь: если всплывашку не поймали, но цель обучения видна —
# вся цепочка целиком укладывается в это окно (12.73 -> 21.42).
SKIP_DELAY = (8.0, 9.5)
CALL_DELAY = (1.9, 2.2)          # как у звонков в сюжетке

# Поля ответа на всплывашку, если саму всплывашку не поймали. -1 и 0 —
# ровно то, что уходило в записи: {"c":13,"t":1,"s":-1,"b":0}.
NOTICE_DEFAULT = (-1, 0)

# Окно пропуска поездки. Отвечается иначе, чем все прочие всплывашки:
# t=0 (подтвердить), а не t=1 (погасить), и s повторяется из окна.
TRIP_SKIP_DELAY = (1.9, 2.2)     # 713.63 -> 715.66
NOTICE_CONFIRM = 0              # поле t в ответе: 0 — нажать, 1 — погасить

# Запасной заход по обучению, если маркеры не распознались. Ждём заметно
# дольше, чем идут маркеры: всплывашка «Цель изменена» появляется примерно
# через 6 с после спавна, и нажатие раньше неё уходит в пустоту, сжигая
# попытку из общего потолка.
FIRST_SKIP_DELAY = 16.0
# Повтор пункта, пока игроков нет.
SKIP_RETRY = 12.0
SKIP_TRIES = 6
# Две попытки подряд в одну секунду — это не повтор, а дубль.
SKIP_MIN_GAP = 3.0
# Всплывашка и цель обучения приходят одним пакетом, и обе ставят цепочку
# в очередь. Второй заход в это окно — это дубль, а не повтор.
CHAIN_GAP = 10.0
# Сколько ждать закрытия кинематика, прежде чем пробовать скип без него.
CINEMATIC_WAIT = 12.0


class AdBroadcastTask(BaseTask):
    """Реклама в общем чате с подтверждением мира перед первой отправкой."""

    # Сколько ждём спавн после входа.
    SPAWN_TIMEOUT = 180.0
    # Тишина по диалогам после спавна: пока идут окна обучения, спавн ещё
    # не финальный.
    QUIET_SECONDS = 3.0
    # Сколько ждём игроков в стриме, прежде чем попробовать снова.
    PLAYERS_TIMEOUT = 120.0
    # Пауза между попытками подтвердить мир, если игроков не было.
    PLAYERS_RETRY = 30.0
    # Сколько раз проверять мир, прежде чем честно сдаться. Без потолка
    # задача ждала бы пустой мир вечно и молчала в панели.
    PLAYERS_TRIES = 20
    # Опрос позиции и остановки.
    POLL = 0.25
    # Сколько максимум ждём тишину по диалогам обучения. Обучение может
    # сыпать окнами бесконечно (каждое пропускается, приходит следующее),
    # и без потолка задача стояла бы в этом цикле вечно.
    TUTORIAL_WAIT = 90.0

    # Тайминги скипа. Те же числа, что в записи, но переопределяемые:
    # в тестах ждать восемь секунд нечего.
    CINEMATIC_DELAY = CINEMATIC_DELAY
    NOTICE_PRESS_DELAY = NOTICE_PRESS_DELAY
    MENU_OPEN_DELAY = MENU_OPEN_DELAY
    SKIP_DELAY = SKIP_DELAY
    CALL_DELAY = CALL_DELAY
    FIRST_SKIP_DELAY = FIRST_SKIP_DELAY
    SKIP_RETRY = SKIP_RETRY
    SKIP_TRIES = SKIP_TRIES
    SKIP_MIN_GAP = SKIP_MIN_GAP
    CINEMATIC_WAIT = CINEMATIC_WAIT
    CHAIN_GAP = CHAIN_GAP
    # Пункт клиентского меню обучения.
    TUTORIAL_MENU_ITEM = TUTORIAL_MENU_ITEM
    TUTORIAL_MENU_INDEX = TUTORIAL_MENU_INDEX
    NOTICE_DEFAULT = NOTICE_DEFAULT
    TRIP_SKIP_DELAY = TRIP_SKIP_DELAY
    NOTICE_CONFIRM = NOTICE_CONFIRM

    def __init__(self, bot_instance):
        super().__init__(bot_instance)
        self.name = "Реклама в чате"
        self._stop_event = threading.Event()
        self._lock = threading.RLock()
        self._last_dialog_at = time.monotonic()
        self._verification = False
        self._skipped = 0
        # Обучение отменено — сервер подтвердил. Пока флага нет, повторы
        # имеют смысл; после — любой повтор это уже мусор в логе.
        self._tutorial_gone = False
        # Кинематик перекрывает всё окно. Пока он на экране, кнопка
        # всплывашки и пункт меню уходят в закрытое окно и пропадают.
        # Событие взведено, когда кинематика нет — тогда ждать нечего.
        self._cinematic_closed = threading.Event()
        self._cinematic_closed.set()
        # Какие интерфейсы вообще видели. Нужно для разбора: если маркеров
        # обучения не было, в лог уходит список того, что пришло.
        self._seen_iids = set()
        self._npc_reply = None
        self._sent = 0
        self._last_text = ""
        self._phase = "ожидание входа"
        self._next_at = 0.0
        self._players = 0
        self._started_at = time.time()
        # Обучение: когда последний раз был его маркер и сколько раз уже
        # отправляли отмену прохождения.
        self._tutorial_at = time.monotonic()
        self._tutorial_seen = False
        self._skip_at = 0.0
        self._skip_tries = 0
        self._presses = 0
        self._chain_at = 0.0
        self._notice = NOTICE_DEFAULT
        # Поля именно той всплывашки, что открывает меню обучения. Общие
        # _notice перезаписываются любой следующей — и нажатие уходило с
        # чужим s, не закрывая нужное окно.
        self._tutorial_notice = None
        self._retry_started = False

    # --- состояние ----------------------------------------------------

    def start(self):
        if self.running:
            return
        self.running = True
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()
        self.bot.add_log(f"[TASK] Задача '{self.name}' запущена")

    def stop(self):
        with self._lock:
            super().stop()
            self._stop_event.set()
            self._phase = "остановлено"

    @property
    def report(self) -> dict:
        with self._lock:
            return {
                "phase": self._phase,
                "skipped": self._skipped,
                "tries": self._skip_tries,
                "tutorial_gone": self._tutorial_gone,
                "presses": self._presses,
                "sent": self._sent,
                "players": self._players,
                "next_in": max(0.0, round(self._next_at - time.time(), 1)),
                "last": self._last_text,
            }

    def _say(self, message: str) -> None:
        try:
            self.bot.add_log(f"[РЕКЛАМА] {message}")
        except Exception:
            pass

    def _active(self) -> bool:
        """Жива ли задача и можно ли сейчас работать с ботом.

        Сессию берём у бота, а не ту, что была в конструкторе: после
        первого обрыва приходит новый объект, и жёсткая привязка к
        старому оставила бы задачу «неактивной» навсегда — бот висел бы
        в цикле переподключения и не сказал ни строки.
        """
        if not self.running or self.bot.stopping or self.bot.is_banned:
            return False
        if getattr(self.bot, "manual_web_control", False):
            return False
        if getattr(self.bot, "lua_ui_control", False):
            return False
        session = getattr(self.bot, "session", None)
        if session is None or not getattr(session, "connected", False):
            return False
        if session is not self.session:
            self.session = session
            self.api = getattr(self.bot, "api", None)
        return True

    def _sleep(self, seconds: float) -> bool:
        """Пауза с остановкой. True — задачу остановили."""
        return self._stop_event.wait(max(0.0, seconds))

    # --- обучение -----------------------------------------------------

    def on_receive_json(self, interface_id, data):
        """Интерфейсы обучения и капча входа.

        Капча (iid 26): пока она висит, спавн не финальный.
        Кинематик (76), цель обучения (39) и всплывашка (65) — это и есть
        обучение. Каждый маркер заново запускает скип: обучение присылает
        второй кинематик и второй раз показывает цель.
        """
        if not isinstance(data, dict):
            return
        if interface_id == 26:
            with self._lock:
                if data.get("c") == 1:
                    self._verification = False
                    self._last_dialog_at = time.monotonic()
                elif data.get("u"):
                    if not self._verification:
                        self._say("проверка входа — жду её закрытия")
                    self._verification = True
            return

        with self._lock:
            if not self._active():
                return
            self._seen_iids.add(int(interface_id))
            if interface_id == CINEMATIC_IID and data.get("o") == 1:
                self._tutorial_at = time.monotonic()
                name = str(data.get("ur") or "")
                # cinematic_intro-* — это уже игра после обучения. Значит,
                # отмена прошла, и повторять её больше не надо.
                if _POST_TUTORIAL.search(name.casefold()):
                    self._note_tutorial_gone(f"пошёл вводный кинематик «{name}»")
                else:
                    self._tutorial_seen = True
                self._cinematic_closed.clear()
                self._say(f"кинематик «{name or 'без имени'}» — закрываю")
                self._later(random.uniform(*self.CINEMATIC_DELAY), self._close_cinematic)
                return
            if interface_id == QUEST_IID:
                # {"c":1} — сервер снял панель цели. В записи это приходит
                # через 2.5 с после пункта меню: отмена принята.
                if data.get("c") == 1 and self._skip_tries:
                    self._note_tutorial_gone("сервер снял цель обучения")
                    return
                goal = clean(data.get("mq"))
                if goal and _INTRO.search(goal.casefold()):
                    self._tutorial_at = time.monotonic()
                    self._tutorial_seen = True
                    self._say(f"цель обучения «{goal}» — отменяю прохождение")
                    self._later(random.uniform(*self.SKIP_DELAY), self._skip_chain)
                    return
            if interface_id == NOTIFICATION_IID and data.get("o") == 1:
                # Всплывашку запоминаем: ответ на неё должен повторить её
                # же s и b. Без этого поля уходят наугад.
                self._notice = (_as_int(data.get("s"), NOTICE_DEFAULT[0]),
                                _as_int(data.get("b"), NOTICE_DEFAULT[1]))
                # Всплывашка «Цель изменена» — это и есть та кнопка, после
                # которой открывается меню обучения. Ждём её, а не таймер
                # от спавна: нажатие раньше всплывашки уходит в пустоту.
                text = clean(data.get("i"))
                if text and _TRIP_SKIP.search(text.casefold()):
                    s_field = _as_int(data.get("s"), NOTICE_DEFAULT[0])
                    b_field = _as_int(data.get("b"), NOTICE_DEFAULT[1])
                    self._say(f"окно «{text}» — пропускаю поездку")
                    self._later(
                        random.uniform(*self.TRIP_SKIP_DELAY),
                        lambda: self._confirm_trip(s_field, b_field),
                        f"поездка пропущена (s={s_field}, b={b_field})",
                    )
                    return
                if text and _TUTORIAL_NOTICE.search(text.casefold()):
                    self._tutorial_at = time.monotonic()
                    self._tutorial_seen = True
                    self._tutorial_notice = self._notice
                    self._say(f"всплывашка «{text}» — жму кнопку и отменяю прохождение")
                    self._later(random.uniform(*self.NOTICE_PRESS_DELAY), self._skip_chain)
                return
            if interface_id == CALL_IID and data.get("b"):
                self._tutorial_seen = True
                self._later(random.uniform(*self.CALL_DELAY), self._press_call)

    # --- пакеты скипа -------------------------------------------------

    def _json(self, interface_id: int, payload: dict) -> bool:
        api = getattr(self.bot, "api", None)
        if api is None:
            return False
        try:
            return bool(api.send_json(int(interface_id), dict(payload)))
        except Exception as exc:
            self._say(f"iid={interface_id} не ушёл: {exc!r}")
            return False

    def _close_cinematic(self) -> bool:
        ok = self._json(CINEMATIC_IID, {"t": 1})
        if ok:
            self._say("кинематик закрыт")
        # Взводим в любом случае: если закрыть не вышло, ждать его вечно
        # всё равно бессмысленно — скип должен попробовать.
        self._cinematic_closed.set()
        return ok

    def _press_call(self) -> bool:
        return self._json(CALL_IID, {"t": 2, "b": 1})

    def _press_notification(self) -> bool:
        """Нажать кнопку всплывашки — без этого меню обучения не откроется.

        В записи кнопку жмут один раз (81.28) и меню открывается сразу —
        сервер на нажатие не отвечает ничем, окно рисует клиент. Поля s и b
        повторяют всплывашку: сервер сверяет их с тем, что показывал, и с
        чужим s нужное окно не закрывается.
        """
        with self._lock:
            if not self._active() or self._tutorial_gone:
                return False
            if self._presses >= self.SKIP_TRIES + 2:
                return False
            # Только своя всплывашка или записанное значение. Брать
            # последнюю попавшуюся нельзя: в записи до «Цель изменена»
            # приходит «непрочитанные уведомления» со своим s=10, и
            # нажатие с ним нужное окно не закрывает.
            s, b = self._tutorial_notice or NOTICE_DEFAULT
            self._presses += 1
        ok = self._json(NOTIFICATION_IID, {"c": 13, "t": 1, "s": int(s), "b": int(b)})
        if ok:
            self._say(f"нажал кнопку всплывашки (s={s}, b={b})")
        return ok

    def _confirm_trip(self, s: int, b: int) -> bool:
        """Нажать «Да» в окне пропуска поездки.

        t=0, а не 1: единица гасит окно, ноль нажимает кнопку. s и b
        повторяют окно — сервер сверяет их с тем, что показывал.
        """
        with self._lock:
            if not self._active():
                return False
        ok = self._json(
            NOTIFICATION_IID,
            {"c": NOTIFICATION_IID, "t": self.NOTICE_CONFIRM,
             "s": int(s), "b": int(b)},
        )
        if not ok:
            self._say("пропуск поездки не ушёл")
        return ok

    def _skip_chain(self) -> bool:
        """Кинематик закрыт -> кнопка всплывашки -> пауза -> пункт меню.

        Три условия, все сняты с записи и все обязательны:

        1. кинематик перекрывает окно — пока он на экране, нажатие
           уходит в никуда (живой лог: нажали в :42, кинематик закрылся
           в :44, попытка ушла в пустоту);
        2. кнопку всплывашки надо нажать — без неё меню не откроется;
        3. пункт меню выбирается уже в открытом меню.
        """
        if not self._active():
            return False
        with self._lock:
            if self._tutorial_gone:
                return False
            if self._skip_tries >= self.SKIP_TRIES:
                return False
            now = time.monotonic()
            if self._chain_at and now - self._chain_at < self.CHAIN_GAP:
                return False
            self._chain_at = now
        # Кинематик перекрывает окно: пока он на экране, нажатие уходит
        # в никуда. В записи нажатие идёт через 3.27 с после его закрытия,
        # а не через 3 с после всплывашки — ждём именно закрытия.
        if not self._cinematic_closed.wait(self.CINEMATIC_WAIT):
            self._say("кинематик не закрылся — пробую скип всё равно")
        if self._stop_event.wait(random.uniform(*self.NOTICE_PRESS_DELAY)):
            return False
        self._press_notification()
        if self._stop_event.wait(random.uniform(*self.MENU_OPEN_DELAY)):
            return False
        return self._send_skip()

    def _note_tutorial_gone(self, reason: str) -> None:
        """Отмена принята: снимаем флаг и прекращаем повторы."""
        with self._lock:
            if self._tutorial_gone:
                return
            self._tutorial_gone = True
            self._phase = "обучение отменено"
        self._say(f"обучение отменено ({reason}) — повторы прекращены")

    def _send_skip(self) -> bool:
        """Отменить прохождение обучения — пакет как у живого клиента.

        Повторы ограничены: пока игроков нет, обучение может висеть, но
        засыпать сервер пунктом меню нельзя.
        """
        with self._lock:
            if not self._active():
                return False
            now = time.monotonic()
            if self._skip_tries >= self.SKIP_TRIES:
                return False
            if self._skip_at and now - self._skip_at < self.SKIP_MIN_GAP:
                return False
            self._skip_at = now
            self._skip_tries += 1
            attempt = self._skip_tries
        payload = {"r": 1, "i": self.TUTORIAL_MENU_ITEM, "l": self.TUTORIAL_MENU_INDEX}
        ok = self._json(10, payload)
        if ok:
            with self._lock:
                self._skipped += 1
            self._say(f"отменил прохождение обучения (попытка {attempt})")
        else:
            self._say("пункт «Прекратить прохождение» не ушёл")
        return ok

    def _later(self, delay: float, fn, note: str = "") -> None:
        """Выполнить через delay секунд, не блокируя разбор пакетов."""

        def _run():
            if self._stop_event.wait(max(0.0, float(delay))):
                return
            try:
                fn()
                if note:
                    self._say(note)
            except Exception as exc:
                self._say(f"отложенное действие упало: {exc!r}")

        threading.Thread(target=_run, daemon=True).start()

    def on_npc_dialog(self, name, text, model, buttons):
        """Диалог НПС: скипаем только подписанный пропуск обучения."""
        with self._lock:
            if not self._active() or self._verification:
                return
            options = [
                (int(button["key"]), button.get("text"))
                for button in buttons or ()
                if isinstance(button, dict) and str(button.get("key")).isdecimal()
            ]
            # Сначала подписанный пропуск, потом любая кнопка обучения.
            key = _skip_button(name, text, options)
            if key is None:
                key = _tutorial_button(name, text, buttons)
            if key is None:
                return
            now = time.monotonic()
            signature = (clean(name), clean(text), key)
            if signature == self._npc_reply and now - self._last_dialog_at < 2.0:
                return
            if self.api.send_npc_dialog_response(key):
                self._npc_reply = signature
                self._last_dialog_at = now
                self._skipped += 1
                self._say(f"пропущен вводный диалог «{clean(name) or 'НПС'}» (кнопка {key})")

    def on_dialog(self, dialog_id, style, title, info, button1="", button2=""):
        """SA-MP диалог. У списков и полей ввода другой смысл кнопок."""
        if style != 0:
            return
        with self._lock:
            if not self._active() or self._verification:
                return
            choice = _skip_button(title, info, ((1, button1), (0, button2)))
            if choice is None:
                # Тот же случай, что и у диалогов НПС: у обучения кнопки
                # «Хорошо»/«Далее», а не «Пропустить».
                context = f"{clean(title).casefold()} {clean(info).casefold()}"
                if _INTRO.search(context) and not _PROTECTED.search(context):
                    choice = 1
            if choice is None:
                return
            try:
                ok = self.bot.menu_answerer.answer(
                    self.session, dialog_id, response=choice,
                    signature=dialog_signature(style, title, info),
                    note="пропуск обучения",
                )
            except Exception as exc:
                self._say(f"пропуск диалога не ушёл: {exc!r}")
                return
            if ok:
                self._last_dialog_at = time.monotonic()
                self._skipped += 1
                self._say(f"пропущен вводный диалог «{clean(title)}»")

    # --- ожидания -----------------------------------------------------

    def _wait_spawn(self) -> bool:
        """Дождаться настоящего спавна. True — бот в мире."""
        deadline = time.monotonic() + self.SPAWN_TIMEOUT
        announced = False
        while time.monotonic() < deadline:
            if self._stop_event.is_set() or not self._active():
                return False
            try:
                pos = self.api.getbotposition()
            except Exception:
                pos = None
            if is_spawned_position(pos):
                if not announced:
                    coords = ", ".join(f"{float(v):.1f}" for v in pos[:3])
                    self._say(f"спавн подтверждён ({coords})")
                    announced = True
                return True
            self._sleep(self.POLL)
        self._say("спавн не подтвердился за отведённое время")
        return False

    def _wait_players(self) -> int:
        """Игроки в стриме — единственное доказательство общего мира."""
        from logic.real_world import wait_players

        found = wait_players(
            self.bot, self.PLAYERS_TIMEOUT, log=self._say,
            expected_session=self.session,
        )
        with self._lock:
            self._players = len(found)
        return len(found)

    # --- сообщения ----------------------------------------------------

    def _pool(self) -> list:
        settings = getattr(getattr(self.bot, "manager", None), "settings", None)
        if settings is None:
            return []
        try:
            return list(settings.ad_messages)
        except Exception:
            return []

    def _pick(self, pool: list) -> str:
        """Случайное сообщение из пула, не то же, что в прошлый раз."""
        if len(pool) == 1:
            return pool[0]
        choices = [text for text in pool if text != self._last_text] or pool
        return random.choice(choices)

    def _timings(self):
        settings = getattr(getattr(self.bot, "manager", None), "settings", None)
        delay = 20.0
        interval = 20.0
        if settings is not None:
            try:
                delay = float(settings.ad_delay)
                interval = float(settings.ad_interval)
            except Exception:
                pass
        return delay, interval

    def _send_once(self, pool: list) -> bool:
        text = self._pick(pool)
        try:
            self.api.sendchat(text)
        except Exception as exc:
            self._say(f"сообщение не ушло: {exc!r}")
            return False
        with self._lock:
            self._sent += 1
            self._last_text = text
        self._say(f"в чат: {text!r} (всего {self._sent})")
        return True

    def _first_skip(self) -> None:
        """Первый заход по обучению, когда маркеров ещё не было.

        Если маркеры пришли, скип уже стоит в очереди по своему таймингу —
        дублировать его незачем.
        """
        with self._lock:
            if self._skip_tries or self._tutorial_seen or self._tutorial_gone:
                return
            seen = sorted(self._seen_iids)
        if not seen:
            self._say("ни одного интерфейса от сервера — скип невозможен")
            return
        self._say(f"маркеров обучения не было, пробую наугад (видел iid {seen})")
        self._skip_chain()

    def _skip_retry_loop(self) -> None:
        """Повторять отмену прохождения, пока она не сработает.

        Выход по трём причинам: игроки появились, сервер подтвердил отмену,
        или попытки кончились. Без последних двух условий цикл молотил бы
        вечно — обучение уже снято, а игроков в пустом мире всё равно нет.
        """
        while self.running and self._active():
            with self._lock:
                if self._players or self._tutorial_gone:
                    return
                if self._skip_tries >= self.SKIP_TRIES:
                    self._say(
                        f"обучение не отменилось за {self.SKIP_TRIES} попыток — "
                        "больше не долблю сервер"
                    )
                    self._phase = "обучение не отменилось"
                    return
            if self._stop_event.wait(self.SKIP_RETRY):
                return
            with self._lock:
                if self._players or self._tutorial_gone:
                    return
            self._skip_chain()

    def _start_retry(self) -> None:
        with self._lock:
            if self._retry_started:
                return
            self._retry_started = True
        threading.Thread(target=self._skip_retry_loop, daemon=True).start()

    # --- цикл ---------------------------------------------------------

    def _run_loop(self):
        try:
            if not self._wait_spawn() or not self._active():
                return

            # Спавн в обучении выглядит настоящим (Арзамас, 828/770), и
            # is_spawned_position его принимает. Поэтому отмену прохождения
            # пробуем сразу, не дожидаясь маркеров: если обучение есть,
            # игроков всё равно не будет.
            self._later(self.FIRST_SKIP_DELAY, self._first_skip)

            # Обучение может доигрывать окнами и после спавна. Ждём тишину:
            # пока идут диалоги, спавн не финальный и мир не подтверждён.
            tutorial_deadline = time.monotonic() + self.TUTORIAL_WAIT
            while self.running:
                quiet = time.monotonic() - self._last_dialog_at
                if quiet >= self.QUIET_SECONDS and not self._verification:
                    break
                if time.monotonic() > tutorial_deadline:
                    self._say(f"обучение не затихло за {self.TUTORIAL_WAIT:.0f}с — иду дальше")
                    break
                with self._lock:
                    self._phase = "пропуск обучения"
                self._sleep(self.POLL)

            delay, interval = self._timings()
            pool = self._pool()
            if not pool:
                self._say("пул сообщений пуст — реклама не пойдёт, заполни его в настройках")
                with self._lock:
                    self._phase = "нет сообщений"
                return

            # Мир. Без игроков в чат не пишем: сообщение в пустоту — это
            # лишний признак бота и никакой рекламы.
            self._start_retry()
            tries = 0
            while self.running and self._active():
                with self._lock:
                    self._phase = "проверка мира"
                players = self._wait_players()
                if players:
                    self._say(f"игроки есть ({players}) — всё ок, мир подтверждён")
                    break
                tries += 1
                if tries >= self.PLAYERS_TRIES:
                    self._say(
                        f"игроков так и нет за {tries} проверок — реклама не пойдёт"
                    )
                    with self._lock:
                        self._phase = "игроков нет"
                    return
                self._say(f"игроков рядом нет — жду и повторяю проверку ({tries})")
                if self._sleep(self.PLAYERS_RETRY):
                    return
            else:
                return
            if not self._active():
                return

            with self._lock:
                self._phase = "пауза перед первым сообщением"
                self._next_at = time.time() + delay
            self._say(f"первое сообщение через {delay:.0f}с")
            if self._sleep(delay):
                return

            while self.running and self._active():
                # Пул перечитываем каждый раз: правки в настройках должны
                # работать без перезапуска бота.
                pool = self._pool()
                if not pool:
                    self._say("пул сообщений опустел — стою")
                    with self._lock:
                        self._phase = "нет сообщений"
                    return
                delay, interval = self._timings()
                with self._lock:
                    self._phase = "отправка"
                self._send_once(pool)
                with self._lock:
                    self._phase = "пауза между сообщениями"
                    self._next_at = time.time() + interval
                if self._sleep(interval):
                    return
                # Соединение могло упасть: ждём переподключения, а не
                # сыпем в закрытую сессию.
                while self.running and not self._active():
                    if self._sleep(5.0):
                        return
                    if not self._wait_spawn() or not self._active():
                        continue
        except Exception as exc:
            self._say(f"цикл упал: {exc!r}")
        finally:
            with self._lock:
                if self._phase != "остановлено":
                    self._phase = "завершено"
