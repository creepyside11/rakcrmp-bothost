"""Сборщик урожая на ферме Black Russia.

Полный цикл:

    спавн
      -> точка фермы (1652.665, 1301.039, 12.119)
      -> НПС (1641.672, 1297.149, 12.140)
         меню "Основное меню"  -> пункт "Начать / Закончить работу"
         меню "Выбор работы"   -> пункт "Сборщик урожая"
         окно "ПРОВЕРКА"       -> капча, решается через logic.captcha
      -> подтверждение устройства (чат «Вы устроились» или рабочая форма)
      -> точка работы (1188.963, 1267.451, 19.153)
         мини-игра "Сборщик фруктов": тапать яблоки, набрать 5.0 кг
      -> точка сдачи (1189.129, 1313.498, 18.644)
      -> снова к точке работы

ВАЖНО про транспорт. Меню фермы приходят JSON-интерфейсом iid=10
(USER_INTERFACE_SYNC), а НЕ SA-MP диалогом через RPC 347. Это два разных
механизма, и раньше модуль слушал не тот: диалогов не было никогда, а
ответ уходил RPC 62, который сервер для меню игнорирует.

Пункты меню выбираются по ТЕКСТУ, а не по номеру. Номер — догадка, и она
уже подводила: пункт "Начать / Закончить работу" меняет смысл на каждом
цикле, а порядок пунктов сервер может переставить.

Ответ на меню — ВСЕГДА интерфейс 10, даже если меню пришло диалогом.
Снято с живой записи фермы (PCAPdroid 10.12):

    {"r":1,"i":"#3","l":2}   первое меню, третья строка
    {"r":1,"i":"#1","l":0}   второе меню, первая строка
    {"s":"2xLw9","t":0}      ответ на капчу, интерфейс 26

"i" — номер строки с решёткой, а не текст пункта. Ответ диалогом (RPC 62)
сервер для этих меню игнорирует: бот жал «Начать / Закончить работу»,
ничего не происходило, второго меню и капчи не было, работы тоже.
"""

from __future__ import annotations

import math
import re
import time
from collections import deque

from . import captcha as captcha_mod

FARM_LOCATION = (1652.665, 1301.039, 12.119)
FARM_NPC = (1641.672, 1297.149, 12.140)

# Точки яблонь сняты с живой записи фермы (PCAPdroid 10.12): человек стоит
# на них по 3-4 секунды и собирает. Раньше точка работы была на 17 м в
# стороне — бот приходил в пустоту и «не видел» деревьев.
TREE_POINTS = (
    (1218.98, 1259.06, 20.63),
    (1211.19, 1259.31, 20.38),
    (1203.49, 1259.31, 20.25),
)
# Первая яблоня от НПС. Старое значение (1188.9, 1267.5) промахивалось.
FARM_WORK = TREE_POINTS[0]
FARM_MINIGAME = TREE_POINTS[-1]
FARM_DROPOFF = (1189.129, 1313.498, 18.644)

# Дерево после сбора уходит на восстановление («До восстановления урожая:
# N сек.» в подсказке). Если яблок нет столько секунд — идём к соседнему.
TREE_DWELL = 18.0
# Сколько ждём доказательства работы уже на точке сбора, прежде чем
# вернуться к НПС и пройти блок меню заново.
WORK_PROOF_WAIT = 60.0

# Тексты пунктов. Ищем по подстроке, регистр не важен.
MENU_START_WORK = "Начать / Закончить"
MENU_START_WORK_ALT = "Начать работу"
MENU_JOB_HARVESTER = "Сборщик урожая"
MENU_JOB_HARVESTER_ALT = "Сборщик фруктов"
CAPTCHA_TITLE = "ПРОВЕРКА"
MINIGAME_TITLE = "Сборщик фруктов"

# Старые имена оставлены: на них ссылаются тесты и агент.
MENU_MAIN_TITLE = MENU_START_WORK
MENU_JOB_TITLE = MENU_JOB_HARVESTER
ITEM_START_WORK = 3
ITEM_JOB_HARVESTER = 1

MINIGAME_TARGET_KG = 5.0

# Сколько ждать меню после подбора пикапа и сколько всего попыток подбора.
MENU_WAIT = 6.0
MENU_POKES = 8
# На каком расстоянии сервер засчитывает подбор пикапа. С пяти метров
# SendPickup уходит в пустоту, поэтому бот сначала подходит вплотную.
PICKUP_APPROACH = 1.6
# Окно ожидания капчи: сервер присылает её на 100-300мс позже ответа на
# "Выбор работы". Без окна бот уходил на работу, не пройдя проверку.
# В записи 10.12 человек отвечал 15.4 с, так что 10 с мало даже для ИИ.
CAPTCHA_WAIT = 45.0
# Дедлайн на весь блок меню. После него — не смерть раннера, а перезаход.
MENU_DEADLINE = 120.0
# Сколько ждём подтверждения, что бот действительно устроился. Без него
# ехать на точку сбора нельзя: сервер без работы не начнёт сбор, и бот
# простоит там весь час.
HIRE_WAIT = 25.0

# Слова в чате, которыми сервер сообщает об устройстве на работу.
HIRE_MARKERS = ("устроил", "устроен", "принят на работ", "вы работаете",
                "теперь вы работ", "начали работ", "сборщик урожая",
                "сборщиком урожая")

# Состояния
S_IDLE = "idle"
S_TO_FARM = "to_farm"
S_TO_NPC = "to_npc"
S_WAIT_MENU = "wait_menu"
S_PICK_START = "pick_start"
S_PICK_JOB = "pick_job"
S_CAPTCHA = "captcha"
S_TO_WORK = "to_work"
S_MINIGAME = "minigame"
S_TO_DROPOFF = "to_dropoff"
S_RETRY = "retry"
S_RESET = "reset"
S_HIRE = "hire"
S_DONE = "done"
S_FAILED = "failed"


COLOR_TAG = re.compile(r"\{[0-9A-Fa-f]{6}\}|\{[0-9A-Fa-f]{8}\}")
STYLE_TABLIST_HEADERS = 5
STYLE_TABLIST = 4
STYLE_LIST = 2


def strip_colors(text) -> str:
    """Убрать SA-MP цветовые теги: {E0584B}, {FFFFFF} и подобные."""
    return COLOR_TAG.sub("", str(text or "")).strip()


def parse_list_dialog(info, style=STYLE_TABLIST_HEADERS) -> list[str]:
    """Строки списка из диалога style 2/4/5.

    Для TABLIST_HEADERS первая строка — заголовок колонок, и list_item её
    НЕ считает. Именно поэтому жёсткий индекс 2 попадал не туда: он не
    учитывал, что строк на одну меньше, чем строк текста.
    """
    rows = [line for line in str(info or "").split("\n") if line.strip()]
    if style == STYLE_TABLIST_HEADERS and rows:
        rows = rows[1:]
    return [strip_colors(row) for row in rows]


def item_text(item) -> str:
    """Текст пункта меню из строки или объекта."""
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        for key in ("t", "n", "name", "text", "title", "v"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value
        return str(item)
    return str(item)


def _squash(text) -> str:
    """Текст без пробелов и регистра — для сравнения пунктов меню."""
    return re.sub(r"\s+", "", str(text or "").lower())


def find_item(items, *needles) -> int | None:
    """Индекс пункта, чей текст содержит любую из подстрок.

    Пробелы не важны: сервер шлёт то «Начать / Закончить работу», то
    «Начать/Закончить работу», то «НАЧАТЬ РАБОТУ». Раньше сравнение шло
    по точной подстроке с пробелами, и первый вариант не находился —
    бот не нажимал «Начать / Закончить» и уезжал без работы.
    """
    lowered = [_squash(needle) for needle in needles if needle]
    for index, item in enumerate(items):
        text = _squash(item_text(item))
        for needle in lowered:
            if needle and needle in text:
                return index
    return None


def find_item_id(items, *needles):
    """Значение идентификатора пункта, если сервер кладёт его в объект.

    В меню вокзалов пункты несут id, и отвечать надо именно им, а не
    индексом. Для строк id нет — вернётся None.
    """
    index = find_item(items, *needles)
    if index is None:
        return None
    item = items[index]
    if isinstance(item, dict):
        for key in ("id", "i", "s", "v"):
            value = item.get(key)
            if isinstance(value, (int, str)) and not isinstance(value, bool):
                return value
    return None


class FarmRunner:
    """Ведёт бота по циклу фермы, по одному переходу за step()."""

    def __init__(
        self,
        bot,
        *,
        travel,
        log=None,
        captcha_chain=None,
        on_minigame=None,
        pickup=None,
        answer=None,
        arrive_radius=3.0,
        hired=None,
    ):
        self.bot = bot
        self.travel = travel
        self.pickup = pickup or _default_pickup
        self.answer = answer or self._send_menu_answer
        self.log = log or (lambda msg: None)
        # Тот же порядок, что в шахте: текст из пакета, потом картинка
        # через настроенную vision-модель. Раньше здесь был только
        # PacketTextSolver, и капча-картинка на ферме не решалась вовсе.
        self.captcha_chain = captcha_chain or captcha_mod.default_chain(log=self.log)
        self.on_minigame = on_minigame
        # Проверка «бот устроился». Возвращает (bool, чем подтверждено).
        # Без подтверждения раннер не поедет на точку сбора.
        self.hired = hired or (lambda: (False, ""))
        self.arrive_radius = float(arrive_radius)

        self.state = S_IDLE
        self.started_at = None
        self.cycles = 0

        # Очередь, а не один слот: два меню могут прийти в одном тике, и
        # раньше второе затирало первое.
        self.menus: deque = deque(maxlen=8)
        self.dialogs: deque = deque(maxlen=8)
        self.dialog = None
        self.dialog_at = 0.0
        self.challenge = None
        self.minigame_active = False
        self.minigame_started_at = 0.0
        self.kg = 0.0
        self._poked = False
        self._pokes = 0
        self._menu_deadline = 0.0
        self._pick_job_at = 0.0
        self._start_sent = False
        self._raw_menu = None
        self._captcha_json_at = 0.0
        self._captcha_json = None
        # Когда ответ на капчу уже ушёл. Всё, что пришло позже, — новая
        # проверка, её надо решать заново.
        self._captcha_answered_at = 0.0
        self._captcha_closed = False
        # Куда вернуться после капчи. Вторая проверка может прийти уже
        # после устройства, и тогда возвращаемся не в ожидание найма.
        self._after_captcha = None
        self.captchas_solved = 0
        self._hire_at = 0.0
        self._hire_events: list = []
        self.hired_evidence = ""
        # Тайминги для перехода между деревьями.
        self.last_apple_at = 0.0
        self.last_tree_move_at = 0.0
        self.tree_index = 0

    # ---- события -----------------------------------------------------

    def on_dialog_menu(self, items, closed=False, payload=None):
        """JSON-меню iid=10. Именно так приходят меню фермы."""
        if closed:
            self.menus.clear()
            self.log("[farm] меню закрыто сервером")
            return
        if not items:
            return
        entry = {
            "items": list(items),
            "payload": payload or {},
            "at": time.time(),
        }
        self.menus.append(entry)
        self._raw_menu = payload
        self._event(f"меню iid 10 (пунктов {len(items)})")
        self.log(f"[farm] меню iid=10: {[item_text(i) for i in items]}")

    def on_captcha_json(self, data):
        """Капча пришла интерфейсом 26, а не диалогом.

        Такую капчу отвечает общий решатель (logic/captcha.py), но ферма
        обязана о ней знать: иначе шаг «проверка» считал, что капчи не
        было, и уходил на точку сбора без работы.
        """
        self._captcha_json = data if isinstance(data, dict) else {}
        url = ""
        if isinstance(self._captcha_json, dict):
            url = str(self._captcha_json.get("u") or "")[:120]

        if not url and self._captcha_json.get("c"):
            # {"c": 1} — сервер закрыл проверку. Это и есть «капча пройдена»,
            # раньше пакет молча проглатывался.
            self._captcha_closed = True
            self._event("капча iid 26: сервер закрыл проверку")
            self.log("[farm] сервер закрыл проверку капчи")
            return

        self._captcha_json_at = time.time()
        self._captcha_closed = False
        self._event(f"капча iid 26: {url or 'без ссылки'}")
        self.log(f"[farm] капча пришла интерфейсом 26: {url or 'без ссылки'}")
        if self.state not in (S_CAPTCHA, S_IDLE, S_DONE, S_FAILED):
            # Возвращаться надо туда, где были: проверка может прийти и во
            # время сбора, и после устройства.
            self._after_captcha = self.state
            self.log(f"[farm] после капчи вернусь в {self.state}")
        if self.state in (S_PICK_JOB, S_MINIGAME, S_TO_WORK, S_HIRE, S_CAPTCHA):
            self.state = S_CAPTCHA
            self._captcha_deadline = time.time() + CAPTCHA_WAIT

    def on_dialog(self, dialog_id, style, title, info, button1="", button2=""):
        """SA-MP диалог. Меню фермы и капча приходят именно так.

        style 5 — TABLIST_HEADERS (меню с колонками), style 4 — TABLIST,
        style 2 — обычный список. Строки берём через parse_list_dialog,
        чтобы первая строка-заголовок не сдвигала индексы.
        """
        entry = {
            "dialog_id": dialog_id,
            "style": style,
            "title": strip_colors(title),
            "raw_title": title or "",
            "info": info or "",
            "items": parse_list_dialog(info, style),
            "button1": button1 or "",
            "button2": button2 or "",
            "at": time.time(),
        }
        self.dialog = entry
        self.dialog_at = time.time()
        self.dialogs.append(entry)
        self._event(f"диалог {entry['title']!r} (пунктов {len(entry['items'])})")
        self.log(
            f"[farm] диалог id={dialog_id} style={style} title={entry['title']!r} "
            f"пунктов={len(entry['items'])}"
        )

    def on_minigame_packet(self, kg=None, active=None):
        if kg is not None:
            self.kg = float(kg)
        if active is not None:
            self.minigame_active = bool(active)
            if self.minigame_active and not self.minigame_started_at:
                self.minigame_started_at = time.time()

    # ---- служебное ---------------------------------------------------

    def _pos(self):
        return self.bot.api.getbotposition()

    def _dist(self, target):
        try:
            return math.dist(self._pos(), target)
        except Exception:
            return 99999.0

    def _pos_str(self):
        """Текущие координаты для лога."""
        try:
            pos = self._pos()
            return f"{float(pos[0]):.1f}, {float(pos[1]):.1f}, {float(pos[2]):.1f}"
        except Exception:
            return "координат нет"

    def _goto(self, target, label):
        d = self._dist(target)
        if d <= self.arrive_radius:
            return f"уже на {label} ({d:.1f}м)"
        self.travel(self.bot, target)
        # Точку называем вместе с координатами: по логу видно, куда именно
        # задача ушла и где бот оказался, а не только «перешёл на точку».
        tx, ty, tz = (float(v) for v in target)
        return (f"перешёл на {label} ({tx:.1f}, {ty:.1f}, {tz:.1f}), "
                f"было {d:.0f}м, сейчас {self._pos_str()}")

    def _take_menu(self, *needles, window=MENU_WAIT):
        """Взять из очереди меню, где есть нужный пункт.

        Смотрим и диалоги (основной путь), и JSON-меню iid=10 — если сервер
        когда-нибудь переедет на интерфейсы, меню не потеряется.
        """
        now = time.time()
        for source in (self.dialogs, self.menus):
            while source and now - source[0]["at"] > window:
                source.popleft()
            for entry in list(source):
                if find_item(entry["items"], *needles) is not None:
                    source.remove(entry)
                    return entry
        return None

    def _peek_menu(self, *needles):
        """Посмотреть, есть ли меню с нужным пунктом, не забирая его."""
        for source in (self.dialogs, self.menus):
            for entry in source:
                if find_item(entry["items"], *needles) is not None:
                    return entry
        return None

    def _fresh_menus(self):
        """Меню, пришедшие в пределах окна MENU_WAIT, свежие сверху."""
        now = time.time()
        fresh = []
        for source in (self.dialogs, self.menus):
            while source and now - source[0]["at"] > MENU_WAIT:
                source.popleft()
            fresh.extend(entry for entry in source if now - entry["at"] <= MENU_WAIT)
        fresh.sort(key=lambda entry: entry["at"], reverse=True)
        return fresh

    # Слова, по которым понятно, что меню фермерское, даже если пункты
    # переименовали. Нужны, чтобы не принять за него служебное окно.
    MENU_HINTS = ("меню", "работ", "урожай", "ферм", "нпс", "труд",
                  "професс", "сбор", "вакан")

    def _peek_any_menu(self, min_items=1, newer_than=None):
        for entry in self._fresh_menus():
            if len(entry["items"]) < min_items:
                continue
            if newer_than is not None and entry["at"] < newer_than:
                continue
            blob = _squash(entry.get("title", ""))
            blob += " ".join(_squash(item_text(item)) for item in entry["items"])
            if any(_squash(hint) in blob for hint in self.MENU_HINTS):
                return entry
        return None

    def _take_any_menu(self, min_items=1, newer_than=None):
        entry = self._peek_any_menu(min_items, newer_than)
        if entry is None:
            return None
        for source in (self.dialogs, self.menus):
            if entry in source:
                source.remove(entry)
        return entry

    def _menu_token(self, items, index) -> str:
        """Поле "i" ответа на меню фермы.

        Снято с живой записи (10.12, ферма): клиент отвечает
        {"r":1,"i":"#3","l":2} и {"r":1,"i":"#1","l":0} — то есть номер
        строки с решёткой, а не текст пункта. Текст сервер не понимает и
        меню не закрывает.
        """
        row = int(index) + 1
        item = items[index] if 0 <= index < len(items) else None
        if isinstance(item, dict):
            for key in ("i", "id", "s", "v"):
                value = item.get(key)
                if isinstance(value, bool):
                    continue
                if isinstance(value, str) and value.strip():
                    return value.strip()
                if isinstance(value, int):
                    return str(value)
        match = re.match(r"\s*#\s*(\d+)", item_text(item))
        if match:
            return "#" + match.group(1)
        return f"#{row}"

    def _answer_menu(self, entry, index) -> bool:
        """Ответ на меню фермы. Всегда интерфейсом 10, даже если меню пришло диалогом.

        Запись 10.12: оба меню фермы пришли SA-MP диалогами (RPC 61), а
        эталон отвечает интерфейсом 10 — {"r":1,"i":"#3","l":2}. Ответ
        диалогом (RPC 62) сервер для этих меню игнорирует: бот нажимал
        «Начать / Закончить работу», ничего не происходило, второго меню
        и капчи не было, работы тоже.
        """
        ok = self.answer(index, entry["items"])
        if ok:
            return True
        # Если интерфейс почему-то не ушёл — пробуем старый путь, чтобы
        # не потерять меню совсем.
        if "dialog_id" in entry:
            self.log("[farm] ответ iid 10 не ушёл, пробую ответ диалогом")
            return self._answer(entry["dialog_id"], 1, index)
        return False

    def _fresh_dialog(self, title_contains, window=180.0):
        if not self.dialog:
            return None
        if time.time() - self.dialog_at > window:
            return None
        if title_contains and title_contains.lower() not in str(self.dialog["title"]).lower():
            return None
        return self.dialog

    def _send_menu_answer(self, index: int, items) -> bool:
        """Ответ на JSON-меню iid=10.

        Формат снят с эталона (logic/slava.py, MENU_PICK):
        {"r": 1, "i": "<текст пункта>", "l": <индекс>}. Раньше здесь
        уходило "r": index+1 и "l": 0 — сервер такой ответ не понимал,
        и меню просто не закрывалось.
        """
        session = getattr(self.bot, "session", None)
        if session is None:
            return False
        token = self._menu_token(items, index)
        self.log(f"[farm] ответ меню: r=1 i={token!r} l={index}")
        try:
            return bool(
                session.send_json(
                    10,
                    {
                        "r": 1,
                        "i": token,
                        "l": int(index),
                    },
                    packet_name="interface_dialog_menu_select",
                )
            )
        except Exception as exc:
            self.log(f"[farm] ответ меню не ушёл: {exc!r}")
            return False

    def _answer(self, dialog_id, response, list_item=0, text=""):
        ok = self.bot.session.send_dialog_response(dialog_id, response, list_item, text)
        self.log(f"[farm] ответ диалога id={dialog_id} r={response} item={list_item} -> {ok}")
        self.dialog = None
        return ok

    def _clear(self):
        self.menus.clear()
        self.dialogs.clear()
        self.dialog = None
        self.challenge = None
        self._start_sent = False
        self._pickup_move = None

    # ---- шаги --------------------------------------------------------

    def start(self):
        self.state = S_TO_FARM
        self.started_at = time.time()
        self.cycles = 0
        self._clear()
        self._menu_deadline = time.time() + MENU_DEADLINE
        self.log(f"[farm] старт цикла, состояние {self.state}")
        return self.state

    def stop(self):
        self.state = S_IDLE
        self.minigame_active = False
        self._clear()
        self.log("[farm] остановлен")
        return self.state

    def step(self):
        """Сделать ровно один переход. Возвращает (состояние, описание)."""
        handler = {
            S_TO_FARM: self._step_to_farm,
            S_TO_NPC: self._step_to_npc,
            S_WAIT_MENU: self._step_wait_menu,
            S_PICK_START: self._step_pick_start,
            S_PICK_JOB: self._step_pick_job,
            S_CAPTCHA: self._step_captcha,
            S_TO_WORK: self._step_to_work,
            S_MINIGAME: self._step_minigame,
            S_TO_DROPOFF: self._step_to_dropoff,
            S_RETRY: self._step_retry,
            S_RESET: self._step_reset,
            S_HIRE: self._step_hire,
        }.get(self.state)

        if handler is None:
            return self.state, f"состояние {self.state} без обработчика"

        try:
            note = handler()
        except Exception as exc:
            self.log(f"[farm] шаг упал: {exc!r}")
            # Не терминальный отказ: возвращаемся к меню, а не умираем.
            self.state = S_RETRY
            self._clear()
            return self.state, f"ошибка: {exc!r}"

        self.log(f"[farm] {self.state}: {note}")
        return self.state, note

    def _step_retry(self):
        """Восстановление после сбоя: отойти и заново прийти к пикапу.

        Сервер открывает меню на событие входа в пикап. Если стоять на
        нём и дёргать SendPickup, событие не повторяется — нужно выйти из
        радиуса и войти снова. Поэтому сначала уходим на ближайшую точку
        фермы, потом возвращаемся.
        """
        if time.time() < getattr(self, "_retry_at", 0):
            return "пауза перед повтором"
        self.state = S_RESET
        self._pokes = 0
        self._menu_deadline = time.time() + MENU_DEADLINE
        return "повтор: отхожу на точку фермы и вернусь к пикапу"

    def _reset_point(self):
        """Ближайшая точка фермы дальше 8 м и ближе 100 м — для разгона."""
        try:
            pos = self._pos()
        except Exception:
            return None
        points = (FARM_LOCATION, FARM_NPC, FARM_WORK, FARM_MINIGAME, FARM_DROPOFF)
        best = None
        for point in points:
            d = math.dist(pos, point)
            if d <= 8.0 or d > 100.0:
                continue
            if best is None or d < best[0]:
                best = (d, point)
        return best[1] if best else None

    def _step_reset(self):
        """Отойти от пикапа, чтобы вернуться в него на своих ногах."""
        target = self._reset_point()
        if target is None:
            self.state = S_TO_NPC
            return "точки сброса рядом нет — сразу к НПС"
        note = self._goto(target, "точку фермы для повтора")
        self.state = S_TO_NPC
        self._pickup_move = None
        return note

    def _step_to_farm(self):
        note = self._goto(FARM_LOCATION, "точку фермы")
        self.state = S_TO_NPC
        return note

    def _step_to_npc(self):
        note = self._goto(FARM_NPC, "НПС")
        self.state = S_WAIT_MENU
        self._clear()
        self._pokes = 0
        self._menu_deadline = time.time() + MENU_DEADLINE
        return note

    def _nearest_pickup(self, radius=8.0):
        """Ближайший пикап и его координаты.

        Радиус поиска шире радиуса взаимодействия: бот может стоять в
        пяти метрах от пикапа, видеть его в стриме и «подбирать» без
        эффекта — сервер открывает меню только вплотную.
        """
        try:
            picks = self.bot.session.stream.get_all_pickups() or {}
        except Exception as exc:
            self.log(f"[farm] стрим пикапов недоступен: {exc!r}")
            return None
        pos = self._pos()
        best = None
        for pid, pk in picks.items():
            try:
                coords = (float(pk["x"]), float(pk["y"]), float(pk["z"]))
                d = math.dist(coords, pos)
            except Exception:
                continue
            if d <= radius and (best is None or d < best[0]):
                best = (d, pid, coords)
        return best

    def _approach_pickup(self, pid, coords, dist):
        """Подойти к пикапу. Подбор с пяти метров меню не открывает."""
        now = time.time()
        last = getattr(self, "_pickup_move", None)
        if last and last[0] == pid and now - last[1] < 3.0:
            return
        self._pickup_move = (pid, now)
        try:
            self.bot.api.MoveToCoord(
                *coords, mode="walk", completion_distance=0.5,
                stop_on_dialog=True)
            self.log(
                f"[farm] подхожу к пикапу #{pid}: "
                f"{coords[0]:.1f}, {coords[1]:.1f}, {coords[2]:.1f} · было {dist:.1f} м")
        except Exception as exc:
            # API не умеет — не запираем цикл, пробуем подобрать как есть.
            self.log(f"[farm] не смог пойти к пикапу #{pid}: {exc!r}")
            self._pickup_move = None

    def _step_wait_menu(self):
        entry = self._peek_menu(MENU_START_WORK, MENU_START_WORK_ALT)
        if entry is not None:
            # НЕ забираем: меню нужно следующему шагу, чтобы ответить.
            self._poked = False
            self._pokes = 0
            self._pickup_move = None
            self.state = S_PICK_START
            return f"меню открылось, пунктов {len(entry['items'])}"

        # Текст пунктов мог измениться. Стоим на пикапе НПС — значит,
        # открылось именно его меню: разбираем по строкам следующего шага.
        other = self._peek_any_menu(min_items=max(ITEM_START_WORK, ITEM_JOB_HARVESTER))
        if other is not None:
            self._poked = False
            self._pokes = 0
            self._pickup_move = None
            self.state = S_PICK_START
            return (f"меню без знакомого текста, пунктов {len(other['items'])} — "
                    f"беру по номерам строк")

        if time.time() > self._menu_deadline:
            self.state = S_RETRY
            self._retry_at = time.time() + 5.0
            return "меню не пришло за отведённое время"

        found = self._nearest_pickup()
        if found is None:
            if self._pokes >= MENU_POKES:
                self.state = S_RETRY
                self._retry_at = time.time() + 10.0
                return f"рядом нет пикапа за {MENU_POKES} попыток"
            self._pokes += 1
            return f"рядом нет пикапа (попытка {self._pokes}/{MENU_POKES})"

        dist, pid, coords = found
        if dist > PICKUP_APPROACH:
            self._approach_pickup(pid, coords, dist)
            return f"подхожу к пикапу #{pid}, осталось {dist:.1f} м"

        if self._pokes >= MENU_POKES:
            self.state = S_RETRY
            self._retry_at = time.time() + 10.0
            return f"меню не пришло за {MENU_POKES} попыток подбора пикапа"
        self._pokes += 1
        ok = self.pickup(self.bot, pid)
        return f"подобрал пикап #{pid} ({dist:.1f}м) -> {ok}, попытка {self._pokes}/{MENU_POKES}"

    def _menu_index(self, entry, row: int, *needles, label="пункт"):
        """Индекс пункта: по тексту, а если текст не совпал — по номеру строки.

        Номер строки — страховка: на ферме «Начать / Закончить работу»
        всегда третья строка первого меню, а «Сборщик урожая» — первая
        строка второго. Если сервер переименует пункт, бот всё равно
        нажмёт нужную строку и напишет об этом в лог.
        """
        items = entry["items"]
        index = find_item(items, *needles)
        if index is not None:
            return index
        index = int(row) - 1
        if 0 <= index < len(items):
            self.log(f"[farm] {label}: знакомого текста нет, жму строку "
                     f"#{row} из {len(items)}: {[item_text(i) for i in items]}")
            return index
        return None

    def _step_pick_start(self):
        entry = self._take_menu(MENU_START_WORK, MENU_START_WORK_ALT)
        if entry is None:
            entry = self._take_any_menu(min_items=ITEM_START_WORK)
        if entry is None:
            self.state = S_WAIT_MENU
            return "меню 'Основное меню' пропало — заново открываю"
        index = self._menu_index(entry, ITEM_START_WORK,
                                 MENU_START_WORK, MENU_START_WORK_ALT,
                                 label="Начать / Закончить работу")
        if index is None:
            self.state = S_RETRY
            self._retry_at = time.time() + 5.0
            return f"меню без нужной строки: {[item_text(i) for i in entry['items']]}"
        ok = self._answer_menu(entry, index)
        if not ok:
            return "ответ на меню не ушёл, пробую снова"
        self._pick_job_at = time.time()
        self._hire_events = []
        self.state = S_PICK_JOB
        return f"выбрал пункт #{index + 1} {item_text(entry['items'][index])!r}"

    def _step_pick_job(self):
        entry = self._take_menu(MENU_JOB_HARVESTER, MENU_JOB_HARVESTER_ALT)
        if entry is None:
            entry = self._take_any_menu(min_items=ITEM_JOB_HARVESTER,
                                        newer_than=getattr(self, "_pick_job_at", 0))
        if entry is None:
            # Сервер не обязан присылать второе меню. После «Начать работу»
            # он может сразу открыть проверку или вообще ничего не прислать
            # (работа уже начата). Раньше любой из этих случаев уводил в
            # retry и заново дёргал «Начать / Закончить», то есть выключал
            # только что начатую работу.
            if self._fresh_dialog(CAPTCHA_TITLE, window=CAPTCHA_WAIT) is not None:
                self.state = S_CAPTCHA
                return "второго меню нет, но пришла проверка"
            if time.time() - self._pick_job_at > MENU_WAIT:
                # Раньше здесь стояло «считаю, что работа начата» и бот
                # уезжал на ферму без профессии. Без второго меню и без
                # проверки доказательств нет — повторяем блок заново.
                self.state = S_RETRY
                self._retry_at = time.time() + 2.0
                return ("второго меню нет — работу не начали, "
                        "повторяю блок меню")
            return "жду меню 'Выбор работы'"
        index = self._menu_index(entry, ITEM_JOB_HARVESTER,
                                 MENU_JOB_HARVESTER, MENU_JOB_HARVESTER_ALT,
                                 label="Сборщик урожая")
        if index is None:
            self.state = S_RETRY
            self._retry_at = time.time() + 5.0
            return f"меню без 'Сборщик урожая': {[item_text(i) for i in entry['items']]}"
        ok = self._answer_menu(entry, index)
        if not ok:
            return "ответ на меню не ушёл, пробую снова"
        self._captcha_deadline = time.time() + CAPTCHA_WAIT
        self.state = S_CAPTCHA
        return f"выбрал пункт #{index + 1} {item_text(entry['items'][index])!r}"

    def _event(self, text):
        """Запомнить событие блока устройства для разбора в логе."""
        self._hire_events.append((time.time(), str(text)[:120]))
        del self._hire_events[:-12]

    def _hire_timeline(self):
        if not self._hire_events:
            return 'событий не было'
        started = self._hire_events[0][0]
        return '; '.join(f'+{at - started:.1f}с {text}'
                         for at, text in self._hire_events)

    def _captcha_json_answer(self):
        """Ответ, который общий решатель уже отправил в интерфейс 26.

        Возвращает (был_ли_ответ, текст). Ферма не отправляет второй раз:
        на капчу нужен ровно один ответ, повторный сервер считает ошибкой.
        """
        try:
            from logic.captcha import get_answerer
            answerer = get_answerer()
        except Exception:
            return False, ""
        last = getattr(answerer, "last", None)
        if not isinstance(last, dict) or not last.get("sent"):
            return False, ""
        sent_at = float(last.get("at") or 0.0)
        if not sent_at:
            return False, ""
        # Ответ должен быть свежее предыдущей закрытой проверки, иначе на
        # втором круге засчитается старый.
        if self._captcha_answered_at and sent_at <= self._captcha_answered_at:
            return False, ""
        if self._captcha_json_at and sent_at < self._captcha_json_at - 2.0:
            return False, ""
        return True, str(last.get("answer") or "")

    def note_apple(self):
        """Пришло яблоко — дерево живо, уходить не надо."""
        self.last_apple_at = time.time()

    def note_tree_move(self):
        """Уже идём к дереву: свой переход не запускаем, чтобы не дёргаться."""
        self.last_tree_move_at = time.time()

    def _next_tree(self):
        """Ближайшая яблоня, кроме той, на которой стоим."""
        try:
            pos = self._pos()
        except Exception:
            pos = None
        best, best_dist = FARM_WORK, 1e9
        for index, point in enumerate(TREE_POINTS):
            if pos is not None and index == self.tree_index:
                continue
            dist = math.dist(pos, point) if pos is not None else 0.0
            if dist < best_dist:
                best, best_dist = point, dist
                self.tree_index = index
        return best

    def _captcha_waiting(self) -> bool:
        """Пришла ли новая проверка: свежий диалог или свежий iid 26.

        После первой капчи сервер может прислать вторую. Раньше бот это не
        проверял: отвечал один раз и ждал найм, а вторая проверка висела
        без ответа — работы не было.
        """
        if self._captcha_json_at > self._captcha_answered_at:
            return True
        dlg = self.dialog
        if not dlg or "captcha" in dlg.get("title", "").lower():
            return False
        if self.dialog_at <= self._captcha_answered_at:
            return False
        return captcha_mod.from_dialog(
            dlg["dialog_id"], dlg["title"], dlg["info"],
            dlg["button1"], dlg["button2"]) is not None

    def _captcha_exit(self):
        """Куда идти после ответа на капчу."""
        target = self._after_captcha
        self._after_captcha = None
        # В блоке меню возвращаться некуда: проверка там и есть часть
        # устройства, поэтому ждём найм. Во время сбора — возвращаемся.
        if target in (S_TO_WORK, S_MINIGAME, S_TO_DROPOFF):
            return target
        return S_HIRE

    def _captcha_dialog(self):
        """Свежий диалог проверки.

        Заголовок не единственный признак: сервер вправе назвать окно
        иначе. Поэтому вторым проходом берём самый свежий диалог и
        спрашиваем у from_dialog, капча это или нет.
        """
        dlg = self._fresh_dialog(CAPTCHA_TITLE, window=120.0)
        if dlg is not None:
            return dlg
        if not self.dialog or time.time() - self.dialog_at > 120.0:
            return None
        probe = self.dialog
        challenge = captcha_mod.from_dialog(
            probe["dialog_id"], probe["title"], probe["info"],
            probe["button1"], probe["button2"])
        if challenge is None:
            return None
        self.log(f"[farm] капча в диалоге без слова ПРОВЕРКА: {probe['title']!r}")
        return probe

    def _manual_pending(self) -> bool:
        """Человек ещё не ответил на капчу в Telegram.

        Пока ждём его, окно проверки продлеваем: иначе таймаут в 10 с
        убивал живую капчу, которую человек как раз печатает.
        """
        try:
            from logic import captcha_manual
            return captcha_manual.pending_count() > 0
        except Exception:
            return False

    def _captcha_passed(self, text):
        """Ответ ушёл — уходим из ожидания сразу, не выжидая окно."""
        self.log(f"[farm] ответ на капчу ушёл ({text!r}), проверка закрыта")
        self._captcha_json_at = 0.0
        self._captcha_closed = False
        self._captcha_answered_at = time.time()
        self.captchas_solved += 1
        self.state = self._captcha_exit()
        self._hire_at = time.time()
        reason = f" ({text})" if text else ""
        if self.state == S_HIRE:
            return f"ответ капчи ушёл{reason}, жду подтверждения устройства"
        return f"ответ капчи ушёл{reason}, возвращаюсь в {self.state}"

    def _step_captcha(self):
        dlg = self._captcha_dialog()
        if dlg is None:
            # 1. Ответ уже ушёл (решатель или ручной ввод) — ждать нечего.
            #    Раньше эта проверка стояла ПОСЛЕ ожидания окна, и бот
            #    висел «жду ответ решателя» все 45 секунд после того, как
            #    ответ давно отправился.
            answered, text = self._captcha_json_answer()
            if answered:
                return self._captcha_passed(text)
            # 2. Сервер закрыл проверку сам: {"c": 1}.
            if self._captcha_closed:
                return self._captcha_passed("сервер закрыл проверку")
            # 3. Человек печатает ответ в Telegram — окно продлеваем.
            if self._manual_pending():
                self._captcha_deadline = time.time() + CAPTCHA_WAIT
                return "жду ответ человека на капчу в Telegram"
            # 4. Ещё не пришло ни капчи, ни ответа — ждём окно.
            if time.time() < getattr(self, "_captcha_deadline", 0):
                if self._captcha_json_at:
                    return "капча пришла, решатель ещё не ответил"
                return "жду окно проверки"
            if self._captcha_json_at:
                self.state = S_RETRY
                self._retry_at = time.time() + 3.0
                self._captcha_json_at = 0.0
                return "капча iid 26 без ответа — повторяю блок"
            # Капчи не было вовсе. Раньше здесь стоял переход на работу, и
            # бот уезжал на ферму без устройства: рабочая форма не
            # появлялась, сбор не начинался. Теперь ждём подтверждения
            # устройства, а не молча едем.
            self._captcha_answered_at = time.time()
            self.state = self._captcha_exit()
            self._hire_at = time.time()
            return "капчи не было, жду подтверждения устройства"

        if self.challenge is None:
            self.challenge = captcha_mod.from_dialog(
                dlg["dialog_id"],
                dlg["title"],
                dlg["info"],
                dlg["button1"],
                dlg["button2"],
            )
            self.log(f"[farm] капча: {self.challenge!r}")

        answer = self.captcha_chain.solve(self.challenge)
        if not answer:
            self.state = S_RETRY
            self._retry_at = time.time() + 5.0
            return f"капчу не решил: {self.challenge!r}"

        ok = self._answer(dlg["dialog_id"], 1, 0, answer)
        self.log(f"[farm] капча решена ({self.challenge.solved_by}): {answer}, "
                 f"ответ ушёл -> {ok}")
        # Без сброса на втором цикле уходил код с прошлого круга.
        self.challenge = None
        self._captcha_answered_at = time.time()
        self.captchas_solved += 1
        self.state = self._captcha_exit()
        self._hire_at = time.time()
        if self.state == S_HIRE:
            return f"отправил ответ капчи {answer!r}, жду устройства"
        return f"отправил ответ капчи {answer!r}, возвращаюсь в {self.state}"

    def _step_hire(self):
        """Ждём подтверждения, что бот действительно устроился.

        Пока его нет — на точку сбора не едем: без работы сервер сбор не
        начнёт, и бот простоит там весь час. В лог пишется, чем именно
        подтвердилось устройство.
        """
        if self._captcha_waiting():
            self.log("[farm] пришла ещё одна проверка — отвечаю перед наймом")
            self._after_captcha = S_HIRE
            self.state = S_CAPTCHA
            self._captcha_deadline = time.time() + CAPTCHA_WAIT
            return "вторая проверка, отвечаю"
        ok, evidence = self.hired()
        if ok:
            self.hired_evidence = evidence or 'подтверждено'
            self.log(f"[farm] устроился: {self.hired_evidence}")
            self.state = S_TO_WORK
            return f"устроился ({evidence or 'подтверждено'}) — иду на точку сбора"
        waited = time.time() - self._hire_at
        if waited > HIRE_WAIT:
            # Чата с «Вы устроились» может не быть вовсе: в записи сервер
            # молчит, а доказательство появляется только у дерева — там
            # приходит подсказка «Дерево с яблоками» и прогресс сбора.
            # Поэтому не повторяем блок сразу, а идём на точку сбора и
            # проверяем уже там. Если и там тишина — _step_minigame вернёт
            # в повтор. В лог пишется, что именно успело прийти.
            timeline = self._hire_timeline()
            self.log(f"[farm] устройство не подтвердилось за {waited:.0f} с, "
                     f"что пришло: {timeline}")
            self.log("[farm] иду на точку сбора без чата — проверю по подсказке дерева")
            self.state = S_TO_WORK
            return ("чата об устройстве нет — иду на точку сбора, "
                    "проверю по подсказке дерева")
        return (f"жду подтверждения устройства ({waited:.0f} с): "
                f"ни чата «Вы устроились», ни формы сбора пока нет")

    def _step_to_work(self):
        note = self._goto(self._next_tree(), "ближайшую яблоню")
        self.state = S_MINIGAME
        self.minigame_started_at = time.time()
        return note

    def _step_minigame(self):
        elapsed = time.time() - self.minigame_started_at
        if self.on_minigame is not None:
            done = self.on_minigame(self)
            if done:
                self.state = S_TO_DROPOFF
                self.cycles += 1
                return f"мини-игра закрыта, собрано {self.kg:.1f} кг"
            if elapsed > 180.0:
                self.state = S_RETRY
                self._retry_at = time.time() + 10.0
                return f"нет подтверждения сбора за {elapsed:.0f}с, повторяю"
            if elapsed > WORK_PROOF_WAIT and not self.hired()[0]:
                # На точке сбора тоже ни подсказки дерева, ни яблока, ни
                # прогресса — значит работы нет. Возвращаемся к НПС.
                self.log(f"[farm] на точке сбора за {elapsed:.0f} с нет ни "
                         f"подсказки дерева, ни сбора — работы нет")
                self.state = S_RETRY
                self._retry_at = time.time() + 3.0
                return "работы нет на точке сбора — повторяю блок меню"
            idle = time.time() - max(self.last_apple_at, self.last_tree_move_at,
                                     self.minigame_started_at)
            if idle > TREE_DWELL:
                self.last_tree_move_at = time.time()
                point = self._next_tree()
                note = self._goto(point, "соседнюю яблоню")
                return (f"{note}; на прошлой пусто {idle:.0f}с, "
                        f"собрано {self.kg:.1f} кг")
            return f"играю, собрано {self.kg:.1f} кг"

        if elapsed > 180.0:
            self.state = S_TO_DROPOFF
            self.cycles += 1
            return f"мини-игра не подтвердилась за {elapsed:.0f}с, иду сдавать"
        return f"мини-игра: нет обработчика, жду ({elapsed:.0f}с)"

    def _step_to_dropoff(self):
        note = self._goto(FARM_DROPOFF, "точку сдачи")
        self.state = S_TO_WORK
        return note

    # ---- состояние ---------------------------------------------------

    def status(self):
        try:
            pos = self._pos()
        except Exception:
            pos = (0.0, 0.0, 0.0)
        return {
            "state": self.state,
            "cycles": self.cycles,
            "pos": tuple(round(v, 2) for v in pos),
            "to_work": round(self._dist(FARM_WORK), 1),
            "to_dropoff": round(self._dist(FARM_DROPOFF), 1),
            "kg": round(self.kg, 2),
            "minigame": self.minigame_active,
            "menu": (self.dialogs[-1]["title"] if self.dialogs else None),
            "dialog": (self.dialog or {}).get("title"),
            "captcha": repr(self.challenge) if self.challenge else None,
            "hired": self.hired_evidence or None,
            "captchas": self.captchas_solved,
        }


def _default_pickup(bot, pickup_id: int) -> bool:
    """Подбор пикапа. Меню открывает ПАРА пакетов, не один.

    SendPickup(436) без picked_up_interact(413) меню не открывает — это
    уже проверено на шахте, там шлются оба.

    Внимание: это про пикапы с меню (шахта, ферма). Предмет с земли
    поднимается иначе и одним пакетом — RPC 413 с телом 18.
    Подробности и доказательства: PICKUP_PROTOCOL.md.
    """
    session = getattr(bot, "session", None)
    if session is None:
        return False
    ok = False
    try:
        bot.api.SendPickup(pickup_id)
        ok = True
    except Exception:
        pass
    try:
        bot.api.pickup_interact(pickup_id)
        ok = True
    except Exception:
        pass
    # ALT. Без нажатия взаимодействия меню НПС не открывается — на шахте
    # ровно та же пара SendPickup + SetKey.
    try:
        bot.api.SetKey(keys=1)
        time.sleep(0.2)
        bot.api.SetKey(keys=0)
        ok = True
    except Exception:
        pass
    return ok
