"""Сбор по трём точкам: телепорт к точке, подбор, 20 секунд, следующая.

Снято с записи PCAPdroid_11_дек._21_58_48.pcap (сервер 80.66.82.83,
144 с). Живой игрок ХОДИЛ, телепортов в записи нет — маршрут собран по
позициям в момент подбора:

    62.55  RPC 413 тело 18   (2744.2, -2316.6, 18.1)  «Вы получили Реагенты»
    89.76  RPC 413 тело 18   (2708.4, -2393.6, 17.9)  «Вы получили Древесина»
   136.40  RPC 413 тело 18   (2680.9, -2197.0, 17.9)  «Вы получили Древесина»

Все три подбора — один и тот же пакет: RPC 413 с телом 18. Id предмета в
нём нет, сервер сам решает, что лежит под игроком. Значит боту не нужно
знать, ЧТО он поднимает — нужно стоять на точке и нажать.

ЧТО ЗАМЕТНО В ЗАПИСИ

    Выдача приходит через 20 мс после нажатия: интерфейс 13, t=5,
    «Вы получили <предмет>». Это единственный источник правды о том, что
    подбор удался, и единственное место, где назван предмет.

    Всплывашку выдачи надо закрывать: клиент шлёт интерфейс 13 с тем же
    s, что был во всплывашке (22), через ~10 с. Не закрыть — окно висит
    и перекрывает следующие.

    Тело RPC 413 в записи — 12000000, то есть 18. Совпадает с
    RPC.GROUND_PICKUP_CONST побайтово.

КООРДИНАТЫ СНИМАЮТСЯ НА ХОДУ

    Точки в ROUTE_POINTS — стартовые, из записи. Когда подбор реально
    удался, задача записывает позицию бота в этот момент и подтягивает
    точку под себя: сервер ставит бота не ровно туда, и со временем
    координаты уезжают. Записанное лежит в gather_route.json и
    переживает перезапуск.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time

from logic.bot_tasks import BaseTask
from runtime_paths import state_path

# --- протокол ---------------------------------------------------------------

INTERFACE_NOTIFY = 13          # всплывашки, в том числе «Вы получили»
GRANT_TYPE = 5                 # {"o":1,"t":5,"i":"Вы получили ..."}
# «Вы получили Реагенты» -> «Реагенты». Хвост в фигурных скобках — цвет
# {FFFF00}, он в название предмета не входит.
_GRANT = re.compile(r"^\s*вы\s+получили\s+(.+?)\s*$", re.IGNORECASE)
_COLOR = re.compile(r"\{[0-9a-fA-F]{6}\}")

# --- маршруты ---------------------------------------------------------------

# Порядок — как шёл живой игрок. Замер в момент отправки RPC 413.
ROUTE_POINTS: list[tuple[float, float, float]] = [
    (2744.2, -2316.6, 18.1),   # реагенты, старт маршрута
    (2708.4, -2393.6, 17.9),   # древесина
    (2680.9, -2197.0, 17.9),   # древесина
]

# Второй маршрут — другой район, двенадцать точек. Снят с записи
# PCAPdroid_12_дек._11_57_45.pcap (сервер 80.66.82.124, 324 с): из
# пятнадцати нажатий подбора двенадцать дали выдачу, остальные три были
# повторами на тех же местах и в маршрут не попали.
#
# Строки — позиции в момент подбора и то, что выдал сервер. Предмет
# хранится в комментарии только для человека: подбор его не использует,
# сервер сам решает, что лежит под игроком.
ROUTE_POINTS_2: list[tuple[float, float, float]] = [
    (-1477.2, 2119.9, 9.6),    # бокситы
    (-1526.6, 2113.9, 9.6),    # радиодетали
    (-1576.2, 2105.9, 9.6),    # металлолом
    (-1523.3, 2138.2, 15.7),   # обрезки резины
    (-1639.0, 2201.6, 9.7),    # бокситы
    (-1650.8, 2243.3, 9.7),    # шкура животного
    (-1606.3, 2212.6, 16.7),   # металлолом
    (-1581.5, 2220.7, 23.3),   # текстильное волокно
    (-1575.0, 2201.4, 9.7),    # железная руда
    (-1488.3, 2205.3, 9.7),    # древесина
    (-1431.9, 2224.1, 9.8),    # древесина
    (-1428.5, 2209.8, 16.1),   # древесина
]

# Режим -> маршрут. Ключ совпадает с ключом задачи в bot.set_task.
ROUTES: dict[str, list[tuple[float, float, float]]] = {
    "gather": ROUTE_POINTS,
    "gather2": ROUTE_POINTS_2,
}

# Центр площадки: по нему решаем, «мы на месте» или «нас занесло».
ANCHOR: tuple[float, float, float] = (2711.0, -2302.0, 18.0)
# Центр второго района. Считан по крайним точкам: x от -1650.8 до
# -1428.5, y от 2105.9 до 2243.3.
ANCHOR_2: tuple[float, float, float] = (-1539.7, 2174.6, 12.0)

ANCHORS: dict[str, tuple[float, float, float]] = {
    "gather": ANCHOR,
    "gather2": ANCHOR_2,
}

# Дальше этого от центра считаем, что бот не на площадке.
ANCHOR_RADIUS = 400.0

# --- тайминги ---------------------------------------------------------------

# Сколько стоять после подбора, прежде чем лететь к следующей точке.
STAND_SECONDS = 20.0
# Сколько ждать выдачу после нажатия. В записи 20 мс; запас на лаг сети.
GRANT_TIMEOUT = 4.0
# Сколько раз жать подбор на одной точке, если выдачи не было.
PICKUP_TRIES = 2
# Пауза между нажатиями подбора.
PICKUP_RETRY = 1.5
# Дошли до точки, если ближе этого.
ARRIVE_RADIUS = 2.5
# Сколько ждать перелёта, прежде чем считать его неудачным.
TRAVEL_TIMEOUT = 180.0
# Опрос позиции и остановки.
POLL = 0.25
# Сколько ждём подтверждения мира после входа.
SPAWN_TIMEOUT = 180.0
# Тишина после спавна: пока идут окна входа, спавн ещё не финальный.
SPAWN_SETTLE = 20.0
# Насколько точка может уехать от записанной, прежде чем подтянуть её.
CALIBRATE_STEP = 0.5
# Потолок записанного сдвига: дальше — это уже другая точка, а не поправка.
CALIBRATE_LIMIT = 25.0

S_WAIT = "ожидание мира"
S_TRAVEL = "перелёт"
S_PICKUP = "подбор"
S_STAND = "стоит"
S_DONE = "остановлена"


def distance(a, b) -> float:
    return math.dist(tuple(a), tuple(b))


def distance2d(a, b) -> float:
    return math.hypot(float(a[0]) - float(b[0]), float(a[1]) - float(b[1]))


def parse_grant(text) -> str | None:
    """Название предмета из «Вы получили Реагенты». Иначе None."""
    if not isinstance(text, str):
        return None
    clean = _COLOR.sub("", text).strip()
    match = _GRANT.match(clean)
    if not match:
        return None
    name = match.group(1).strip().rstrip(".!").strip()
    return name or None


def on_ground(pos, *, anchor=ANCHOR, radius=ANCHOR_RADIUS) -> bool:
    """Бот на площадке сбора."""
    if not pos or len(pos) < 3:
        return False
    return distance2d(pos, anchor) <= float(radius)


def has_position(pos) -> bool:
    """Мир загружен: позиция есть и она не заглушка.

    До спавна PlayerInfo держит ровно (0, 0, 0), и отличить это от
    настоящей точки на карте нельзя ничем, кроме самого значения.
    """
    if not pos or len(pos) < 3:
        return False
    try:
        return any(abs(float(v)) > 0.01 for v in pos[:3])
    except (TypeError, ValueError):
        return False


def route_key(project: str, server: str, nickname: str, route: str = "gather") -> str:
    """Ключ записи точек: у каждого аккаунта и маршрута свой.

    Режим в ключе обязателен: один и тот же аккаунт может стоять и на
    первом маршруте, и на втором, и точки одного не должны затирать
    точки другого.
    """
    parts = (project, server, nickname, route)
    return "|".join(str(piece or "").casefold() for piece in parts)


def route_path() -> str:
    return state_path("gather_route.json")


def load_points(key: str, default=None) -> list:
    """Точки маршрута из файла. Битые строки отбрасываются."""
    base = [tuple(float(v) for v in point) for point in (ROUTE_POINTS if default is None else default)]
    try:
        with open(route_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return base
    raw = data.get(key) if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return base
    points = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 3:
            continue
        try:
            points.append(tuple(float(v) for v in item))
        except (TypeError, ValueError):
            continue
    # Длина должна совпадать с маршрутом: иначе нумерация разъедется.
    return points if len(points) == len(base) else base


def save_points(key: str, points) -> None:
    """Записать точки маршрута. Ошибки диска не роняют задачу."""
    path = route_path()
    data = {}
    try:
        with open(path, encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            data = loaded
    except (OSError, ValueError):
        data = {}
    data[key] = [[round(float(v), 2) for v in point] for point in points]
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except OSError:
        pass


# Человеческие названия режимов. Совпадают с TASK_NAMES в app.js.
TASK_TITLES = {
    "gather": "Сбор по точкам",
    "gather2": "Сбор по точкам #2",
}


class GatherRouteTask(BaseTask):
    """Круг по точкам: перелёт -> подбор -> выдача -> 20 с -> следующая.

    Два маршрута, оба сняты с живой игры. Режим задаётся при создании:
    `gather` — три точки, `gather2` — двенадцать в другом районе.
    """

    # Тайминги переопределяемы: в тестах ждать двадцать секунд нечего.
    STAND = STAND_SECONDS
    GRANT_WAIT = GRANT_TIMEOUT
    TRIES = PICKUP_TRIES
    RETRY_GAP = PICKUP_RETRY
    ARRIVE = ARRIVE_RADIUS
    TRAVEL_LIMIT = TRAVEL_TIMEOUT
    SETTLE = SPAWN_SETTLE
    SPAWN_LIMIT = SPAWN_TIMEOUT

    def __init__(self, bot_instance, route: str = "gather"):
        super().__init__(bot_instance)
        self.route = route if route in ROUTES else "gather"
        self.name = TASK_TITLES[self.route]
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        default_points = ROUTES[self.route]
        self._points = [tuple(p) for p in default_points]
        self._index = 0
        self._phase = S_WAIT
        self._items: dict[str, int] = {}
        self._rounds = 0
        self._last = ""
        self._next_at = 0.0
        self._grant_s = 0
        self._grant_at = 0.0
        self._granted = threading.Event()
        self._misses = 0
        project = ""
        manager = getattr(bot_instance, "manager", None)
        project_obj = getattr(manager, "project", None)
        project = getattr(project_obj, "key", "") or ""
        self._key = route_key(project, getattr(bot_instance, "server_name", ""),
                              getattr(bot_instance, "nickname", ""), self.route)
        self._anchor = ANCHORS.get(self.route, ANCHOR)
        try:
            self._points = load_points(self._key, default_points)
        except Exception:
            self._points = [tuple(p) for p in default_points]

    # --- служебное ----------------------------------------------------

    def _say(self, message: str) -> None:
        try:
            self.bot.add_log(f"[СБОР] {message}")
        except Exception:
            pass

    def _active(self) -> bool:
        if not getattr(self, "running", False):
            return False
        session = getattr(self.bot, "session", None)
        return bool(session and getattr(session, "connected", False))

    def _pos(self):
        api = getattr(self.bot, "api", None)
        if api is None:
            return None
        try:
            pos = api.getbotposition()
        except Exception:
            return None
        if not pos or len(pos) < 3:
            return None
        try:
            return tuple(float(v) for v in pos[:3])
        except (TypeError, ValueError):
            return None

    def _wait(self, seconds: float) -> bool:
        """Пауза с выходом по остановке. True — задачу остановили."""
        return bool(self._stop_event.wait(max(0.0, float(seconds))))

    # --- маршрут ------------------------------------------------------

    def _travel(self, point) -> bool:
        """Перелёт на точку обычным delta-переходом."""
        if not self._active():
            return False
        self._set_phase(S_TRAVEL)
        self._say(f"лечу на точку #{self._index + 1}/{len(self._points)} "
                  f"({point[0]:.1f}, {point[1]:.1f})")
        try:
            from logic.lvl_engine import travel_to_point
            result = travel_to_point(self.bot, point, log=self._say)
        except Exception as exc:
            self._say(f"перелёт упал: {exc!r}")
            return False
        status = (result or {}).get("status")
        # DeltaTeleport отдаёт ok / already_there / aborted. Первые два —
        # мы на месте, третий — перелёт прервали.
        if status not in ("ok", "already_there"):
            self._say(f"перелёт не дошёл: {status}")
            return False
        return True

    def _pickup(self) -> bool:
        """Один пакет: RPC 413 с телом 18. Id предмета не нужен."""
        api = getattr(self.bot, "api", None)
        if api is None:
            return False
        try:
            return bool(api.pickup_ground())
        except Exception as exc:
            self._say(f"подбор упал: {exc!r}")
            return False

    def _press_grant(self) -> bool:
        """Закрыть всплывашку выдачи. Тот же s, что был в ней."""
        api = getattr(self.bot, "api", None)
        if api is None:
            return False
        try:
            return bool(api.send_json(INTERFACE_NOTIFY, {
                "c": 13, "t": 1, "s": int(self._grant_s), "b": 0}))
        except Exception as exc:
            self._say(f"закрытие выдачи упало: {exc!r}")
            return False

    def _calibrate(self, index: int, pos) -> None:
        """Подтянуть точку под фактическую позицию подбора."""
        if not pos or not (0 <= index < len(self._points)):
            return
        old = self._points[index]
        if distance2d(old, pos) > CALIBRATE_LIMIT:
            # Слишком далеко: это не поправка, а другая точка. Молча не
            # трогаем, но в лог пишем — пусть будет видно.
            self._say(f"точка #{index + 1} не подтянута: "
                      f"{distance2d(old, pos):.0f} м от записанной")
            return
        new = tuple(round(float(v), 2) for v in pos)
        if distance(old, new) < CALIBRATE_STEP:
            return
        self._points[index] = new
        try:
            save_points(self._key, self._points)
        except Exception:
            pass
        self._say(f"точка #{index + 1} подтянута под подбор: "
                  f"({new[0]:.1f}, {new[1]:.1f}, {new[2]:.1f})")

    # --- состояние ----------------------------------------------------

    def _set_phase(self, phase: str) -> None:
        with self._lock:
            self._phase = phase

    def _record(self, name: str) -> None:
        name = str(name or "").strip()
        if not name:
            return
        with self._lock:
            self._items[name] = self._items.get(name, 0) + 1
            self._rounds += 1
            self._last = name

    def report(self) -> dict:
        """Что показывает карточка: сколько и чего собрано."""
        with self._lock:
            items = dict(self._items)
            next_in = max(0.0, self._next_at - time.monotonic()) if self._next_at else 0.0
            return {
                "route": self.route,
                "phase": self._phase,
                "point": self._index + 1,
                "points": len(self._points),
                "items": items,
                "total": sum(items.values()),
                "rounds": self._rounds,
                "misses": self._misses,
                "next_in": round(next_in, 1),
                "last": self._last,
                "points_list": [[round(float(v), 1) for v in p] for p in self._points],
            }

    # --- входящие -----------------------------------------------------

    def on_receive_json(self, interface_id, data) -> None:
        """Выдача «Вы получили X» — единственное подтверждение подбора."""
        if int(interface_id or 0) != INTERFACE_NOTIFY:
            return
        if not isinstance(data, dict) or data.get("o") != 1:
            return
        if int(data.get("t") or 0) != GRANT_TYPE:
            return
        name = parse_grant(data.get("i"))
        if not name:
            return
        # s нужен, чтобы закрыть именно эту всплывашку.
        try:
            self._grant_s = int(data.get("s", 0))
        except (TypeError, ValueError):
            self._grant_s = 0
        self._grant_at = time.monotonic()
        self._granted.set()

    def _take_grant(self) -> bool:
        """Ждём выдачу после нажатия. True — подбор удался.

        Флаг снимает вызывающий, до нажатия: здесь уже поздно — выдача
        приходит через 20 мс и попадает в щель между пакетом и сбросом.
        """
        deadline = time.monotonic() + float(self.GRANT_WAIT)
        while time.monotonic() < deadline:
            if self._stop_event.is_set() or not self._active():
                return False
            if self._granted.wait(POLL):
                return True
        return False

    # --- цикл ---------------------------------------------------------

    def _wait_world(self) -> bool:
        """Дождаться, что мир загружен.

        Признак — не «бот уже на площадке», а «позиция перестала быть
        заглушкой». Ждать площадку нельзя: аккаунт входит на вокзал,
        который может быть в километре от района сбора, и такая проверка
        съедала бы весь таймаут на каждом запуске. До площадки доводит
        обычный перелёт.
        """
        self._set_phase(S_WAIT)
        deadline = time.monotonic() + float(self.SPAWN_LIMIT)
        while time.monotonic() < deadline:
            if self._stop_event.is_set():
                return False
            pos = self._pos()
            if has_position(pos):
                where = "на площадке" if on_ground(pos, anchor=self._anchor) else "не на площадке"
                self._say(f"мир загружен ({pos[0]:.0f}, {pos[1]:.0f}) — {where}")
                if self._wait(self.SETTLE):
                    return False
                return True
            if self._wait(POLL):
                return False
        self._say("мир не подтвердился — начинаю всё равно")
        return True

    def _run_loop(self) -> None:
        if not self._wait_world():
            return
        total = len(self._points)
        while not self._stop_event.is_set() and self._active():
            index = self._index % total
            point = self._points[index]
            if not self._travel(point):
                if self._stop_event.is_set() or not self._active():
                    break
                self._say("перелёт не удался — повтор через 15 с")
                if self._wait(15.0):
                    break
                continue

            self._set_phase(S_PICKUP)
            granted = False
            for attempt in range(1, int(self.TRIES) + 1):
                if not self._active() or self._stop_event.is_set():
                    break
                # Флаг снимаем ДО нажатия: выдача приходит через 20 мс и
                # могла бы прийти между отправкой и началом ожидания.
                self._granted.clear()
                if not self._pickup():
                    self._say("подбор не отправился")
                    break
                self._say(f"нажал подбор на точке #{index + 1} "
                          f"(попытка {attempt})")
                if self._take_grant():
                    granted = True
                    break
                if attempt < int(self.TRIES):
                    if self._wait(self.RETRY_GAP):
                        break

            if self._stop_event.is_set() or not self._active():
                break

            if granted:
                with self._lock:
                    name = self._last
                pos = self._pos()
                self._calibrate(index, pos)
                self._say(f"подобрано: {name} "
                          f"(всего {self.report()['total']})")
                # Всплывашку закрываем: иначе она висит и перекрывает
                # следующую. Клиент делает то же самое.
                self._press_grant()
            else:
                with self._lock:
                    self._misses += 1
                self._say(f"на точке #{index + 1} ничего не подобрано")

            # Стоим. Двадцать секунд по умолчанию, но не меньше остатка,
            # если подбор затянулся.
            self._set_phase(S_STAND)
            with self._lock:
                self._next_at = time.monotonic() + float(self.STAND)
            self._say(f"стою {self.STAND:.0f} с, дальше точка "
                      f"#{((index + 1) % total) + 1}")
            if self._wait(self.STAND):
                break
            with self._lock:
                self._next_at = 0.0
                self._index = (index + 1) % total

        self._set_phase(S_DONE)

    def start(self):
        if self.running:
            return
        self._stop_event.clear()
        self._set_phase(S_WAIT)
        self.running = True
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()
        self.bot.add_log(f"[TASK] Задача '{self.name}' запущена")
        self._say(f"маршрут «{self.name}»: {len(self._points)} точек, "
                  f"стоянка {self.STAND:.0f} с")

    def stop(self):
        self.running = False
        self._stop_event.set()
        self._set_phase(S_DONE)
        self.bot.add_log(f"[TASK] Задача '{self.name}' остановлена")
