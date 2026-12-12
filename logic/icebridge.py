"""Ледяные мосты: забег на событии — чекпоинт, подарок, награда.

Разобрано по записи PCAPdroid_12_дек._15_46_47.pcap (283 с, сервер
80.66.82.21). Арена висит в небе отдельно от мира: x -1159, z 1224, мост
тянется вдоль Y от 76 до -53. Мир в это время остаётся на 846/795.

Вход в игру по интерфейсам, а не по кнопкам: планшет 113, меню 30,
поиск 130. Порядок ровно как в записи:

    rpc 413 0e00000004          открыть планшет
    << iid 113 {"a":1,...}      сервер прислал содержимое
    >> iid 113 {"a":24,"o":1}   раздел событий
    << iid 30  {"a":0,...}      меню мини-игры
    >> iid 30  {"b":4,"id":2,"t":5}  играть
    << iid 130 {"o":1,"s":"search"}       поиск
    << iid 130 {"s":"match_found"}        нашли через 8-12 с
    >> rpc 357 01               вход на арену

Конец забега:

    >> rpc 314 f501             отчёт: стою на чекпоинте, каждые 0.5 с
    >> rpc 436 01080000         отчёт: я на финише, каждые 0.31 с
    << iid 128 {... "Поздравляем! Ты занял 1 место!" ...}
    >> iid 128 {"c":1}          закрыть окно награды
    >> rpc 357 00               выйти с арены

Этапы закрываются не одной позицией, а отчётами. Клиент стоит на
чекпоинте и раз в полсекунды шлёт rpc 314 f501; встал на финиш — и так
же шлёт rpc 436 01080000 каждые 0.31 с, пока сервер не пришлёт итог.
Пропустить их нельзя: позиция на месте, а забег для сервера идёт, и
награды нет. Ровно на этом задача и встала вживую.

Тридцать секунд — предел, за который награду не дают, поэтому финиш
укладывается в тридцать пять. Между забегами кулдаун минута пятнадцать:
если нажать раньше, сервер отвечает «Игра Вам недоступна. Осталось: 0:18»
и играть не даёт.

Время задаётся двумя задержками из настроек: сколько ждать от начала
забега до перемещения на чекпоинт и сколько — от прихода на чекпоинт до
перемещения на финиш. По умолчанию пять и десять секунд.

Задержка выбрана вместо срока «успеть к пятнадцатой секунде» намеренно.
Обратная задача требует знать расстояние, а оно меняется: бота
спавнит не ровно на старте моста, и старт уезжал вместе с позицией.
Снаружи это выглядело так, будто тайминги плавают сами по себе.

Скорость шага 6.4 м/с — обычный бег в SA-MP, она постоянная. Отсюда
время перемещения: до чекпоинта 64.4 м — 10.1 с, от чекпоинта до финиша
65.1 м — 10.2 с. Панель считает это из координат и показывает рядом с
полями задержки, чтобы не подбирать числа наугад.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time

from logic.bot_tasks import BaseTask
from logic.menu import dialog_signature
from logic.npc_dialog import clean


TASK_KEY = "icebridge"

# Интерфейсы события. Числа из записи, в InterfaceID их не было: 113 —
# планшет, 30 — меню мини-игры, 130 — поиск соперника, 128 — награда.
TABLET_INTERFACE = 113
MENU_INTERFACE = 30
MATCH_INTERFACE = 130
REWARD_INTERFACE = 128
NOTIFICATION_INTERFACE = 13

# Открытие планшета — не интерфейс, а RPC взаимодействия: id 14, действие 4.
# Тот же RPC уходит и на другие объекты события, поэтому здесь только он.
TABLET_RPC = 413
TABLET_RPC_BODY = b"\x0e\x00\x00\x00\x04"
TABLET_SECTION = {"a": 24, "o": 1}

# В меню два нажатия, а не одно. Первое — t=5 без id, второе — t=5 с id=2.
# В записи 18:08 они идут парой с зазором в две секунды, и после второго
# сервер ищет игру. Второе без первого не работает: меню открылось, а
# забег не начался — это и было видно вживую.
MODE_PRESS = {"b": 4, "t": 5}
PLAY_PRESS = {"b": 4, "id": 2, "t": 5}
PRESS_GAP = 2.0

# Пауза после того, как планшет открылся. В записях человек жмёт раздел
# через 2.4 и 3.9 секунды после появления планшета. Мгновенное нажатие
# уходит в ещё не открытый экран, и сервер молча его глотает: планшет
# остаётся висеть, меню не приходит.
TABLET_SETTLE = 1.5

# Сколько раз пробовать открыть планшет за цикл, прежде чем сдаться.
TABLET_ATTEMPTS = 2

# Сколько раз жать раздел. Сервер молча глотает нажатие, пришедшее в ещё
# не готовый экран, и повторить его дешевле, чем потерять забег.
SECTION_ATTEMPTS = 3
SECTION_GAP = 2.5

# Закрыть меню: клиент так делает, когда нажатие не прошло, чтобы сбросить
# экран перед следующей попыткой.
MENU_CLOSE = {"c": 1}
REWARD_CLOSE = {"c": 1}

# Закрыть уведомление. В обеих записях клиент отвечает на каждое окно
# именно так: c=13, t=1, s=-1, b=0. Незакрытое окно висит поверх меню и
# перекрывает нажатия — в том числе окно лимита подарков.
NOTICE_CLOSE = {"c": 13, "t": 1, "s": -1, "b": 0}

# Отчёты о прогрессе. Клиент не просто стоит на точке: пока идёт этап,
# он раз в полсекунды сообщает серверу, что он на этапе. Без отчёта
# позиция на месте, а забег не закрывается — бот стоит на финише, игра
# идёт, награды нет.
#
# Оба окна видны в записи посимвольно:
#   123.64 приход на чекпоинт -> 314 f501 каждые 0.51 с, 30 штук
#   138.49 прыжок на финиш    -> отчёты 314 прекращаются
#   138.84 приход на финиш    -> 436 01080000 каждые 0.31 с, 29 штук
#   145.11 награда приходит через 6.3 с после начала отчётов
CHECKPOINT_RPC = 314
CHECKPOINT_RPC_BODY = b"\xf5\x01"
CHECKPOINT_RPC_INTERVAL = 0.51

FINISH_RPC = 436
FINISH_RPC_BODY = b"\x01\x08\x00\x00"
FINISH_RPC_INTERVAL = 0.31

# Вход на арену и выход с неё. Тело — один байт.
GAME_RPC = 357
GAME_ENTER = b"\x01"
GAME_LEAVE = b"\x00"

# Точки на мосту, снятые из позиций в записи. Чекпоинт ровно посередине
# между стартом и финишем, все три лежат на одной линии вдоль Y.
CHECKPOINT = (-1159.5, 11.90, 1224.5)
FINISH = (-1159.4, -53.20, 1224.2)

# Старт моста: первая позиция на нём в записи. Отсюда считается первая
# нога, когда панель показывает расстояние до чекпоинта.
BRIDGE_START = (-1159.5, 76.28, 1224.5)

# Выше этой высоты бот на арене: мост висит на 1224, мир живёт на 13.
ARENA_Z = 1200.0

LEG_SPEED = 6.4

# Задержки телепорта, в секундах.
#
# Раньше время было зашито как «быть на чекпоинте к пятнадцатой секунде»,
# и момент старта считался назад от срока через расстояние и скорость.
# Обратная задача неудобна: поменялось расстояние — поменялся старт, а
# человек этого не видит. Теперь время задаётся прямо: сколько секунд
# подождать, а потом начинать перемещение.
#
# Значения по умолчанию дают те же пятнадцать и тридцать пять секунд:
# 5 + 64.4/6.4 = 15.1 до чекпоинта, дальше 10 + 65.1/6.4 = 20.2 до финиша.
DELAY_CHECKPOINT = 5.0
DELAY_FINISH = 10.0

# Сколько времени занимает перемещение и сколько метров до точки. Считается
# из координат, а не вписано числом: если точка переедет, ответ поедет за
# ней, и панель не начнёт врать.
CHECKPOINT_AT = 15.0
FINISH_AT = 35.0


def legs() -> list:
    """Две ноги моста: расстояние и время перемещения.

    Панель показывает это рядом с полями задержки, чтобы задержку
    выбирали по арифметике, а не наугад.
    """
    distance_checkpoint = math.dist(BRIDGE_START, CHECKPOINT)
    distance_finish = math.dist(CHECKPOINT, FINISH)
    return [
        {
            "key": "checkpoint",
            "name": "чекпоинт",
            "distance": round(distance_checkpoint, 1),
            "travel": round(distance_checkpoint / LEG_SPEED, 1),
        },
        {
            "key": "finish",
            "name": "финиш",
            "distance": round(distance_finish, 1),
            "travel": round(distance_finish / LEG_SPEED, 1),
        },
    ]

# Кулдаун между забегами. В записи между выходом и удачным нажатием прошло
# 42 секунды, а сообщение показывало остаток 18 — сервер считает от конца
# забега. Берём с запасом, иначе половина попыток уходит в «недоступна».
COOLDOWN = 75.0

# Сколько ждать каждый шаг. Всё с большим запасом: сервер на событии
# задумчивый, а лишняя секунда ожидания дешевле сорванного забега.
TABLE_TIMEOUT = 15.0
MATCH_TIMEOUT = 120.0
ARENA_TIMEOUT = 15.0
REWARD_TIMEOUT = 25.0

# Пауза, если забег не состоялся: планшет не открылся, поиск не нашёл
# игру, сервер промолчал. Пятнадцать секунд ожидания кулдауна — это
# потерянный забег на ровном месте, а полная минута с четвертью — слишком
# дорого, чтобы ждать её после обычного таймаута.
RETRY_PAUSE = 10.0

# Событие закрыто по уровню: через десять секунд ничего не изменится.
LEVEL_PAUSE = 300.0

# Ждём спавн, а не коннект: задача поднимается на onconnect, когда впереди
# ещё выбор вокзала и капча. Планшет, отправленный из зоны авторизации,
# уходит в пустоту.
SPAWN_TIMEOUT = 180.0

# Пауза после спавна. Идти никуда не надо — вход на арену это телепорт,
# поэтому десять секунд, а не тридцать, как на ферме: ждать дольше нечего,
# а настройки сервера за это время доезжают.
SPAWN_SETTLE = 10.0

# «Осталось: 0:18» из уведомления о кулдауне.
_COOLDOWN = re.compile(r"осталось\D{0,3}(\d+)\s*:\s*(\d{1,2})", re.IGNORECASE)
_UNAVAILABLE = re.compile(r"недоступна|недоступно", re.IGNORECASE)

# «Нужен 4 уровень» — событие не по рангу. Уровень растёт часами, поэтому
# это не кулдаун на минуту: ждём долго и пишем в лог причину.
_LEVEL_NEEDED = re.compile(r"нужен\s+(\d+)\s*уров", re.IGNORECASE)

# Окна, которые закрывать нельзя ни при каких условиях: это не «лимит
# подарков», а проверка на бота.
_PROTECTED = re.compile(r"капч|captcha|античит|anti[ -]?cheat|проверка на бота")


class IceBridgeTask(BaseTask):
    """Забег «Ледяные мосты» по кругу: вход, чекпоинт, финиш, награда."""

    # Сроки и паузы — атрибутами класса, как у остальных задач. Модульные
    # константы читаются один раз при импорте, и подменить их в тесте
    # нельзя: прогон молча ждал реальные сто двадцать секунд вместо того,
    # чтобы упасть на проверке. Внутри задач — только self.
    TABLE_TIMEOUT = TABLE_TIMEOUT
    MATCH_TIMEOUT = MATCH_TIMEOUT
    ARENA_TIMEOUT = ARENA_TIMEOUT
    REWARD_TIMEOUT = REWARD_TIMEOUT
    SPAWN_TIMEOUT = SPAWN_TIMEOUT
    SPAWN_SETTLE = SPAWN_SETTLE
    PRESS_GAP = PRESS_GAP
    TABLET_SETTLE = TABLET_SETTLE
    TABLET_ATTEMPTS = TABLET_ATTEMPTS
    SECTION_ATTEMPTS = SECTION_ATTEMPTS
    SECTION_GAP = SECTION_GAP
    DELAY_CHECKPOINT = DELAY_CHECKPOINT
    DELAY_FINISH = DELAY_FINISH
    CHECKPOINT_RPC_INTERVAL = CHECKPOINT_RPC_INTERVAL
    FINISH_RPC_INTERVAL = FINISH_RPC_INTERVAL
    COOLDOWN = COOLDOWN
    RETRY_PAUSE = RETRY_PAUSE
    LEVEL_PAUSE = LEVEL_PAUSE

    def __init__(self, bot_instance):
        super().__init__(bot_instance)
        self.name = "Ледяные мосты"
        # Часы задачи. В проде это time.monotonic; тест подставляет свои,
        # иначе проверка «не дождался» крутится реальные пятнадцать секунд.
        self._clock = time.monotonic
        self._lock = threading.RLock()
        self._stop_event = threading.Event()

        # Что сервер уже прислал. Флаги, а не гонка по времени: на событии
        # ответы приходят пачкой, и порядок важнее секунд.
        self._tablet_ready = False
        self._menu_ready = False
        self._searching = False
        self._match_found = False
        self._reward_ready = False
        self._cooldown_left = 0.0
        self._told_search = False
        # Меню пришло с i=1 — событие закрыто. Причина в уведомлении.
        self._menu_blocked = False
        self._level_needed = 0
        # Последние увиденные интерфейсы: печатаются при неудаче.
        self._seen = []
        # Содержимое планшета: по нему видно, есть ли у аккаунта раздел
        # событий. Без него разбор упирается в догадки.
        self._tablet_payload = {}
        # Режим выбирается один раз за сессию: в записи 15:46 второй заход
        # обошёлся одним нажатием, потому что вкладка уже стояла. Флаг
        # сбрасывается, если забег не начался, — тогда выбираем заново.
        self._mode_selected = False

        self.runs = 0
        self.wins = 0

    # --- состояние задачи ------------------------------------------------

    def _active(self) -> bool:
        return (
            self.running
            and self.bot.session is self.session
            and self.session is not None
            and self.session.connected
            and not self.bot.stopping
            and not self.bot.is_banned
            and not getattr(self.bot, "manual_web_control", False)
            and not getattr(self.bot, "lua_ui_control", False)
        )

    def stop(self):
        with self._lock:
            super().stop()
            self._stop_event.set()

    def _log(self, text: str) -> None:
        try:
            self.bot.add_log(f"[МОСТЫ] {text}")
        except Exception:
            pass

    def _reset_cycle(self):
        with self._lock:
            self._tablet_ready = False
            self._menu_ready = False
            self._searching = False
            self._match_found = False
            self._reward_ready = False
            self._cooldown_left = 0.0
            self._told_search = False
            self._menu_blocked = False
            self._level_needed = 0
            self._tablet_payload = {}

    # --- приём от сервера ------------------------------------------------

    def on_receive_json(self, interface_id, data):
        """Следить за шагами события по ответам сервера."""
        try:
            if self.running:
                # Короткая летопись того, что приходит. Без неё разбор
                # упирается в догадки: видно «не дождался меню», а что
                # сервер прислал вместо него — нет.
                with self._lock:
                    self._seen.append(int(interface_id))
                    del self._seen[:-12:]
            self._consume(interface_id, data)
        except Exception as exc:
            self._log(f"разбор iid={interface_id} упал: {type(exc).__name__}: {exc}")

    def _consume(self, interface_id, data):
        with self._lock:
            if interface_id == TABLET_INTERFACE and isinstance(data, dict):
                # a=1 — сервер открыл планшет и прислал данные. Остальные
                # действия бывают только наши, их не считаем.
                if data.get("a") == 1:
                    self._tablet_ready = True
                    self._tablet_payload = dict(data)
                    self._log(f"планшет: {json.dumps(data, ensure_ascii=False)[:300]}")
                return
            if interface_id == MENU_INTERFACE and isinstance(data, dict):
                if "o" in data:
                    self._menu_ready = True
                    self._log(f"меню: {json.dumps(data, ensure_ascii=False)[:300]}")
                    # i=1 в записи 18:08 пришло вместе с «Нужен 4 уровень».
                    # В рабочей записи 15:46 этого ключа нет вовсе.
                    self._menu_blocked = bool(data.get("i"))
                return
            if interface_id == MATCH_INTERFACE and isinstance(data, dict):
                state = str(data.get("s") or "")
                if state == "search":
                    self._searching = True
                elif state == "match_found":
                    self._match_found = True
                return
            if interface_id == REWARD_INTERFACE and isinstance(data, dict):
                if data.get("tit") or data.get("o"):
                    self._reward_ready = True
                return
            if interface_id == NOTIFICATION_INTERFACE and isinstance(data, dict):
                notice = str(data.get("i") or "")
                self._read_notification(notice)
                if data.get("o") and notice:
                    # Окно висит поверх экрана, пока его не закроют. В
                    # обеих записях клиент отвечает на каждое одинаково.
                    self.session.send_json(NOTIFICATION_INTERFACE, dict(NOTICE_CLOSE))

    def _read_notification(self, text: str) -> None:
        """Кулдаун и отказ сервера приходят уведомлением, а не ошибкой."""
        if not text:
            return
        if _UNAVAILABLE.search(text):
            left = 0.0
            match = _COOLDOWN.search(text)
            if match:
                left = int(match.group(1)) * 60 + int(match.group(2))
            self._cooldown_left = max(left, self.COOLDOWN)
            self._log(f"игра недоступна, жду {self._cooldown_left:.0f} с")
            return
        level = _LEVEL_NEEDED.search(text)
        if level:
            self._level_needed = int(level.group(1))
            self._log(f"событие закрыто: нужен {self._level_needed} уровень")
            return
        if "награда за чекпоинт" in text.casefold():
            self._log("чекпоинт засчитан")

    def on_dialog(self, dialog_id, style, title, info, button1, button2):
        """Закрыть окно, которое сервер повесил поверх события.

        Лимит подарков приходит обычным окном, как статистика: одна кнопка,
        ничего не спрашивает. Отвечаем левой, как человек, который прочитал
        и нажал «ок».

        style != 0 — это список или поле ввода, у них кнопки значат другое,
        их не трогаем. Капчу и античит тоже: их закрытие — это отказ.
        """
        if style != 0 or not self._active():
            return
        context = f"{clean(title).casefold()} {clean(info).casefold()}"
        if _PROTECTED.search(context):
            return
        signature = dialog_signature(style, title, info)
        if self.bot.menu_answerer.answer(
            self.session,
            dialog_id,
            response=1,
            signature=signature,
            note="закрытие окна события",
        ):
            self._log("закрыл окно поверх события")

    # --- ожидание --------------------------------------------------------

    def _sleep(self, seconds: float) -> bool:
        """Пауза с возможностью прервать задачу. False — задачу остановили."""
        if seconds <= 0:
            return self._active()
        if self._stop_event.wait(seconds):
            return False
        return self._active()

    def _wait_until(self, deadline: float) -> bool:
        return self._sleep(deadline - self._clock())

    def _await(self, check, timeout: float, what: str) -> bool:
        """Дождаться условия. Возвращает False по таймауту или остановке."""
        end = self._clock() + float(timeout)
        while True:
            if not self._active():
                return False
            # Условие проверяется до срока: флаг мог встать ещё до вызова.
            if check():
                return True
            if self._clock() >= end:
                break
            if not self._sleep(0.2):
                return False
        with self._lock:
            seen = list(self._seen)
        self._log(f"не дождался: {what} · видел iid {seen or 'ничего'}")
        return False

    # --- движение --------------------------------------------------------

    def _position(self):
        try:
            position = self.api.getbotposition()
        except Exception:
            return None
        if not position or len(position) < 3:
            return None
        return tuple(float(value) for value in position[:3])

    def _in_world(self) -> bool:
        """Бот в мире, а не в авторизации и не на арене.

        Арена висит в небе на 1224, и in_sky считает её небом — поэтому
        эта проверка стоит только перед циклом, а не в _active: иначе
        задача гасила бы себя ровно в момент забега.
        """
        from logic.spawn import is_spawned_position

        return is_spawned_position(self._position())

    def _wait_in_world(self) -> bool:
        """Дождаться спавна и выдержать паузу. False — задачу остановили."""
        end = self._clock() + self.SPAWN_TIMEOUT
        while self._clock() < end:
            if not self._active():
                return False
            if self._in_world():
                self._log(f"бот в мире, пауза {self.SPAWN_SETTLE:.0f} с")
                return self._sleep(self.SPAWN_SETTLE)
            if self._stop_event.wait(0.5):
                return False
        self._log("спавна не дождался за три минуты")
        return False

    def _delays(self):
        """Задержки из настроек. Настроек нет — значения по умолчанию.

        Настройки читаются каждый забег, а не один раз при запуске: их
        меняют в панели, пока задача крутится, и перезапускать аккаунт
        ради двух чисел — лишняя работа.
        """
        try:
            from logic.settings import get_settings

            settings = get_settings()
            return float(settings.ice_delay_checkpoint), float(settings.ice_delay_finish)
        except Exception:
            return self.DELAY_CHECKPOINT, self.DELAY_FINISH

    def _on_arena(self) -> bool:
        position = self._position()
        return bool(position) and position[2] > ARENA_Z

    def _walk_to(self, target, start_at: float, name: str = "точки") -> bool:
        """Дождаться срока и переместиться в точку.

        Срок — это когда начинать движение, а не когда быть на месте:
        время задаётся задержкой из настроек. Если срок уже прошёл, идём
        сразу — лучше опоздать, чем бежать быстрее обычного бега.
        """
        from logic.delta_teleport import DeltaTeleport, step_for_speed

        position = self._position()
        if position is None:
            self._log("нет позиции, идти некуда")
            return False

        target = tuple(float(v) for v in target)
        distance = math.dist(position, target)
        travel = distance / LEG_SPEED
        self._log(
            f"до {name} {distance:.0f} м, перемещение {travel:.1f} с, "
            f"жду {max(0.0, start_at - self._clock()):.1f} с"
        )
        if not self._wait_until(start_at):
            return False

        api = getattr(self.bot, "api", None)
        session = self.session
        if api is None or not hasattr(api, "_delta_sync_sender"):
            self._log("движок delta недоступен")
            return False

        engine = DeltaTeleport(
            session.players.bot,
            api._delta_sync_sender,
            step=step_for_speed(LEG_SPEED, 0.02),
            interval=0.02,
            velocity_mode="consistent",
            jitter=0.0,
            settle_packets=1,
            abort_check=lambda: (not self.running) or (not session.connected),
        )

        was_enabled = bool(getattr(session.sync, "enabled", False))
        if was_enabled:
            session.sync.stop()
        try:
            result = engine.run(target)
        except Exception as exc:
            self._log(f"переход упал: {type(exc).__name__}: {exc}")
            return False
        finally:
            if was_enabled and session.connected:
                session.sync.start()

        status = result.get("status")
        if status in ("ok", "already_there"):
            return True
        self._log(f"переход не вышел: {status}/{result.get('reason')}")
        return False

    # --- шаги забега -----------------------------------------------------

    def _open_tablet(self) -> bool:
        for attempt in range(1, self.TABLET_ATTEMPTS + 1):
            self._log(f"открываю планшет (попытка {attempt})")
            if not self.session.send_rpc_raw(TABLET_RPC, TABLET_RPC_BODY, "ice_tablet"):
                return False
            if not self._await(lambda: self._tablet_ready, self.TABLE_TIMEOUT, "планшет"):
                # Планшет мог уже открыться и остаться висеть. Повторный
                # rpc 413 по открытому — это переключатель, он его закроет,
                # и следующая попытка начнётся с пустого экрана.
                self._close_tablet()
                if not self._wait_closed():
                    return False
                continue
            # Клиент жмёт раздел не сразу: планшет ещё дорисовывается.
            if not self._sleep(self.TABLET_SETTLE):
                return False
            return True
        return False

    def _close_tablet(self) -> None:
        self.session.send_json(TABLET_INTERFACE, {"c": 1})

    def _wait_closed(self) -> bool:
        """Дождаться, что планшет закрылся, прежде чем открывать заново."""
        with self._lock:
            self._tablet_ready = False
        return self._sleep(1.0)

    def _choose_section(self) -> bool:
        for attempt in range(1, self.SECTION_ATTEMPTS + 1):
            self._log(f"раздел событий (попытка {attempt})")
            if not self.session.send_json(TABLET_INTERFACE, dict(TABLET_SECTION)):
                return False
            if self._await(lambda: self._menu_ready, self.TABLE_TIMEOUT, "меню мини-игры"):
                break
            # Нажатие ушло в пустоту: экран ещё не готов. Ждём и жмём снова.
            if attempt < self.SECTION_ATTEMPTS and not self._sleep(self.SECTION_GAP):
                return False
        else:
            return False
        if self._menu_blocked:
            reason = f"нужен {self._level_needed} уровень" if self._level_needed else "меню закрыто"
            self._log(f"игра недоступна: {reason}")
            self.session.send_json(MENU_INTERFACE, dict(MENU_CLOSE))
            return False
        return True

    def _press_play(self) -> bool:
        """Выбрать режим, нажать «играть», дождаться соперника.

        Два нажатия, а не одно: сначала вкладка режима (b=4, t=5), через
        две секунды играть (b=4, id=2, t=5). В записи 18:08 видно, что
        вкладка нужна — без неё меню открылось, а забег не начался.

        Возвращает False, если сервер сказал про кулдаун или про уровень:
        тогда цикл уходит в паузу, а не в повторное тыканье кнопки.
        """
        if not self._mode_selected:
            self._log("выбираю режим")
            if not self.session.send_json(MENU_INTERFACE, dict(MODE_PRESS)):
                return False
            if not self._sleep(self.PRESS_GAP):
                return False
            self._mode_selected = True

        self._log("жму играть")
        if not self.session.send_json(MENU_INTERFACE, dict(PLAY_PRESS)):
            return False

        end = self._clock() + self.MATCH_TIMEOUT
        while self._clock() < end:
            if not self._active():
                return False
            with self._lock:
                if self._cooldown_left:
                    return False
                if self._match_found:
                    self._log("соперник найден")
                    return True
                if self._searching and not self._told_search:
                    self._told_search = True
                    self._log("поиск игры пошёл")
            if not self._sleep(0.2):
                return False
        self._log("поиск игры не завершился")
        # Вкладка могла слететь: в следующий раз выбираем режим заново.
        self._mode_selected = False
        return False

    def _enter_game(self) -> bool:
        self._log("захожу на арену")
        if not self.session.send_rpc_raw(GAME_RPC, GAME_ENTER, "ice_enter"):
            return False
        return self._await(self._on_arena, self.ARENA_TIMEOUT, "телепорт на арену")

    def _report(self, rpc_id: int, body: bytes, name: str) -> bool:
        if not self.session.send_rpc_raw(rpc_id, body, name):
            self._log(f"отчёт rpc {rpc_id} не ушёл")
            return False
        return True

    def _checkpoint_hold(self, seconds: float) -> bool:
        """Простоять на чекпоинте, отчитываясь серверу.

        Клиент в это время шлёт rpc 314 f501 каждые полсекунды. Отчёт
        уходит сразу при приходе и дальше в такт: в записи первый 314
        стоит на той же миллисекунде, что и прыжок на чекпоинт.

        Даже при нулевой задержке отчёт отправляется один раз — без него
        сервер не видит, что этап взят.
        """
        end = self._clock() + max(0.0, float(seconds))
        while True:
            if not self._active():
                return False
            if not self._report(CHECKPOINT_RPC, CHECKPOINT_RPC_BODY, "ice_checkpoint_report"):
                return False
            remaining = end - self._clock()
            if remaining <= 0.0:
                return True
            if not self._sleep(min(self.CHECKPOINT_RPC_INTERVAL, remaining)):
                return False

    def _await_reward(self) -> bool:
        """Ждать награду, отчитываясь о финише.

        С прихода на финиш клиент шлёт rpc 436 01080000 каждые 0.31 с, и
        итог приходит только через несколько секунд таких отчётов. Без
        них бот стоит на финише, а забег для сервера продолжается.
        """
        end = self._clock() + self.REWARD_TIMEOUT
        while True:
            if not self._active():
                return False
            # Отчёт уходит первым, как у клиента: в записи 436 стоит на
            # той же миллисекунде, что и прыжок на финиш.
            if not self._report(FINISH_RPC, FINISH_RPC_BODY, "ice_finish_report"):
                return False
            if self._reward_ready:
                return True
            if self._clock() >= end:
                break
            if not self._sleep(self.FINISH_RPC_INTERVAL):
                return False
        with self._lock:
            seen = list(self._seen)
        self._log(f"не дождался: окно награды · видел iid {seen or 'ничего'}")
        return False

    def _run_course(self) -> bool:
        """Задержка, чекпоинт, отчёт, задержка, финиш.

        Обе задержки берутся из настроек: сколько секунд ждать от начала
        забега до перемещения на чекпоинт и сколько — от прихода на
        чекпоинт до перемещения на финиш.
        """
        started = self._clock()
        delay_checkpoint, delay_finish = self._delays()
        self._log(
            f"забег начался · задержка до чекпоинта {delay_checkpoint:.1f} с, "
            f"после чекпоинта {delay_finish:.1f} с"
        )
        if not self._walk_to(CHECKPOINT, started + delay_checkpoint, "чекпоинта"):
            return False
        self._log(f"чекпоинт на {self._clock() - started:.1f} с")
        if not self._checkpoint_hold(delay_finish):
            return False
        if not self._walk_to(FINISH, self._clock(), "финиша"):
            return False
        self._log(f"финиш на {self._clock() - started:.1f} с")
        return True

    def _take_reward(self) -> bool:
        """Дождаться окна награды и закрыть его.

        Окно лимита подарков — другое: оно приходит диалогом поверх экрана,
        его закрывает on_dialog. Здесь именно итог забега с местом и
        призами.
        """
        if not self._await_reward():
            return False
        with self._lock:
            self.wins += 1
        self._log("награда есть, закрываю")
        self.session.send_json(REWARD_INTERFACE, dict(REWARD_CLOSE))
        return True

    def _leave_game(self) -> None:
        self.session.send_rpc_raw(GAME_RPC, GAME_LEAVE, "ice_leave")

    def _cycle(self) -> None:
        self._reset_cycle()
        if not self._open_tablet():
            self._close_tablet()
            return
        if not self._choose_section():
            self._close_tablet()
            return
        if not self._press_play():
            self.session.send_json(MENU_INTERFACE, dict(MENU_CLOSE))
            self._close_tablet()
            return
        if not self._enter_game():
            self._leave_game()
            self._close_tablet()
            return

        self.runs += 1
        try:
            if self._run_course():
                self._take_reward()
        finally:
            self._leave_game()

    # --- основной цикл ---------------------------------------------------

    def _run_loop(self):
        self._log("задача запущена")
        while self.running and not self._stop_event.is_set():
            if not self._active():
                if self._stop_event.wait(1.0):
                    break
                continue
            if not self._wait_in_world():
                # Спавна нет или задачу остановили. Пауза в любом случае:
                # иначе цикл крутится на месте и жжёт процессор.
                if self._stop_event.wait(self.RETRY_PAUSE):
                    break
                continue

            played_before = self.runs
            try:
                self._cycle()
            except Exception as exc:
                self._log(f"цикл упал: {type(exc).__name__}: {exc}")

            with self._lock:
                played = self.runs > played_before
                if self._cooldown_left:
                    # Сервер сам сказал, сколько ждать: его слово точнее.
                    pause = self._cooldown_left
                elif self._level_needed:
                    # Событие не по рангу: за десять секунд уровень не
                    # вырастет, а долбить сервер незачем.
                    pause = self.LEVEL_PAUSE
                elif played:
                    pause = self.COOLDOWN
                else:
                    # Забега не было — кулдаун не наступил, ждать нечего.
                    pause = self.RETRY_PAUSE
                self._cooldown_left = 0.0
            self._log(f"забегов {self.runs}, побед {self.wins}, пауза {pause:.0f} с")
            if self._stop_event.wait(pause):
                break
        self._log("задача остановлена")
