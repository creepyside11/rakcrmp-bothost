"""Прогон задачи по настоящим записям сервера.

Фикстуры сняты из PCAPdroid через `_diag/pcap_fixture.py`, это дословная
последовательность интерфейсов, а не пересказ. Смысл: проверять задачу
против того, что сервер реально присылал, а не против представления о нём.

Записи:
  data_tutorial_ad.json      — 11.12, вход и нажатие кнопки всплывашки;
  data_tutorial_dialogs.json — 06.11, диалоги обучения и цели квестов;
  data_tutorial_skip.json    — 28.12, полный скип обучения: кинематик,
                               RPC 413, RPC 347, пункт меню, второй кинематик.
"""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

from logic.ad_broadcast import AdBroadcastTask

DATA = os.path.dirname(os.path.abspath(__file__))


def load(name: str) -> list:
    with open(os.path.join(DATA, name), encoding="utf-8") as fh:
        return json.load(fh)["frames"]


class FakeApi:
    def __init__(self):
        self.json = []
        self.npc = []
        self.chat = []
        self.events = None

    def send_json(self, interface_id, data):
        self.json.append((int(interface_id), dict(data)))
        if self.events is not None:
            self.events.append(("iid", int(interface_id), dict(data)))
        return True

    def send_npc_dialog_response(self, key):
        self.npc.append(int(key))
        return True

    def sendchat(self, message):
        self.chat.append(message)
        return True

    def getbotposition(self):
        return (828.0, 770.0, 10.0)


class FakeSession:
    def __init__(self):
        self.connected = True
        self.rpc = []
        self.events = None

    def send_rpc_raw(self, rpc_id, payload=b"", name=""):
        self.rpc.append((int(rpc_id), bytes(payload), name))
        if self.events is not None:
            self.events.append(("rpc", int(rpc_id), bytes(payload)))
        return True


class FakeBot:
    def __init__(self):
        self.events = []
        self.api = FakeApi()
        self.api.events = self.events
        self.stopping = False
        self.is_banned = False
        self.manual_web_control = False
        self.lua_ui_control = False
        self.session = FakeSession()
        self.session.events = self.events
        self.manager = None
        self.logs = []

    def add_log(self, text):
        self.logs.append(text)


class ReplayTests(unittest.TestCase):
    def _task(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        task.running = True
        # Отложенные действия выполняем сразу: проверяем содержимое и
        # порядок пакетов, а не выдержанность пауз.
        task._later = lambda delay, fn, note="": fn()
        task._stop_event = mock.Mock(wait=lambda timeout=None: False)
        task.SKIP_MIN_GAP = 0.0
        task.CHAIN_GAP = 0.0
        # В unit-тестах меню отдельным событием не приходит.
        task.MENU_TIMEOUT = 0.0
        return bot, task

    @staticmethod
    def feed(task, frames):
        """Скормить задаче только то, что пришло от сервера."""
        for frame in frames:
            if frame["dir"] != "dn":
                continue
            if "rpc_id" in frame:
                if frame["rpc_id"] == 347:
                    task.on_dialog(
                        frame.get("dialog_id", 0),
                        frame.get("style", 0),
                        frame.get("title", ""),
                        frame.get("info", ""),
                        frame.get("button1", ""),
                        frame.get("button2", ""),
                    )
                continue
            iid, data = frame["iid"], frame["data"]
            if iid == 63 and data.get("o") == 1:
                buttons = [
                    {"index": index, "text": str(button.get("bn", "")),
                     "type": button.get("bt"), "key": button.get("bk")}
                    for index, button in enumerate(data.get("b") or [])
                    if isinstance(button, dict)
                ]
                task.on_npc_dialog(data.get("n", ""), data.get("d", ""),
                                   data.get("m"), buttons)
                continue
            task.on_receive_json(iid, data)

    def test_cinematic_is_closed(self):
        bot, task = self._task()
        self.feed(task, load("data_tutorial_ad.json"))
        self.assertIn((76, {"t": 1}), bot.api.json)

    def test_tutorial_dialogs_are_closed(self):
        """06.11: у дяди Славы кнопка «Хорошо», её надо нажать."""
        bot, task = self._task()
        self.feed(task, load("data_tutorial_dialogs.json"))
        self.assertTrue(bot.api.npc, "ни один диалог обучения не закрыт")

    def test_press_waits_for_the_cinematic_to_close(self):
        """Кинематик и цель пришли одновременно — кнопка не уходит раньше."""
        bot, task = self._task()
        task._later = lambda delay, fn, note="": None   # закрытие не сразу
        task.on_receive_json(76, {"o": 1, "ur": "Cin_FTUE-1"})
        task.on_receive_json(13, {"o": 1, "t": 3, "i": "Цель изменена", "s": -1, "b": 0})
        self.assertEqual(bot.events, [], "нажатие ушло до закрытия кинематика")

        # Кинематик закрылся — цепочка получает право работать.
        task._later = lambda delay, fn, note="": fn()
        task._close_cinematic()
        task._skip_chain()
        self.assertEqual(
            bot.events,
            [
                ("iid", 76, {"t": 1}),
                ("rpc", 413, b"\x0e\x00\x00\x00\x06"),
                ("iid", 10, {"r": 1, "i": "2. Прекратить прохождение", "l": 1}),
            ],
        )

    def test_ordinary_goal_does_not_trigger_a_skip(self):
        """«Перекусить в уличном киоске» — не обучение, отменять нечего.

        Раньше сюда прилетал пункт меню на любую цель, и обучение
        отменялось посреди уже нормальной игры.
        """
        bot, task = self._task()
        task.on_receive_json(
            39, {"o": 1, "t": 4, "mq": "Перекусить в уличном киоске"})
        self.assertEqual([iid for iid, _ in bot.api.json if iid == 10], [])

    def test_server_confirmation_stops_the_retries(self):
        """Сервер снял цель — цикл повторов обязан встать."""
        bot, task = self._task()
        self.feed(task, load("data_tutorial_dialogs.json"))
        task._skip_tries = 1
        task.on_receive_json(39, {"c": 1})
        before = len(bot.api.json)
        task._skip_retry_loop()
        self.assertEqual(len(bot.api.json), before,
                         "после подтверждения сервера повторы продолжаются")


class SkipFromTheNewCapture(unittest.TestCase):
    """28.12, 23:11 — скип обучения, снятый с живого клиента целиком.

    Кадры dir=up в фикстуре — то, что отправил живой клиент. Значит есть
    с чем сверяться посимвольно, а не «примерно так».

    28.12: всплывашка в 65.594 -> RPC 413 в 67.217 (1.62 с) -> меню
    RPC 347 в 67.239 -> пункт iid=10 в 69.029 (1.79 с после меню) ->
    второй кинематик в 72.431 -> закрытие в 74.427.
    """

    def _task(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        task.running = True
        task._later = lambda delay, fn, note="": fn()
        task._stop_event = mock.Mock(wait=lambda timeout=None: False)
        task.MENU_TIMEOUT = 0.0
        # CHAIN_GAP и SKIP_MIN_GAP оставляем боевые: цель и всплывашка
        # приходят одним пакетом, и без дедупа уходит два скипа подряд.
        return bot, task

    @staticmethod
    def feed(task, frames):
        for frame in frames:
            if frame["dir"] != "dn":
                continue
            if "rpc_id" in frame:
                if frame["rpc_id"] == 347:
                    task.on_dialog(
                        frame.get("dialog_id", 0),
                        frame.get("style", 0),
                        frame.get("title", ""),
                        frame.get("info", ""),
                        frame.get("button1", ""),
                        frame.get("button2", ""),
                    )
                continue
            iid, data = frame["iid"], frame["data"]
            if iid == 63 and data.get("o") == 1:
                buttons = [
                    {"index": index, "text": str(button.get("bn", "")),
                     "type": button.get("bt"), "key": button.get("bk")}
                    for index, button in enumerate(data.get("b") or [])
                    if isinstance(button, dict)
                ]
                task.on_npc_dialog(data.get("n", ""), data.get("d", ""),
                                   data.get("m"), buttons)
                continue
            task.on_receive_json(iid, data)

    def test_we_send_exactly_what_the_client_sent(self):
        """Интерфейс, тело и порядок — один в один с записью."""
        frames = load("data_tutorial_skip.json")
        reference = []
        for frame in frames:
            if frame["dir"] != "up":
                continue
            if "rpc_id" in frame:
                reference.append(("rpc", frame["rpc_id"],
                                  bytes.fromhex(frame["payload"])))
            else:
                reference.append(("iid", frame["iid"], frame["data"]))
        self.assertEqual(len(reference), 4, f"эталон изменился: {reference}")

        bot, task = self._task()
        self.feed(task, frames)
        self.assertEqual(bot.events, reference)

    def test_notice_to_menu_button_fits_the_capture(self):
        frames = load("data_tutorial_skip.json")
        gap = _gap(frames, ("dn", 13), ("up", "rpc", 413))
        self.assertAlmostEqual(gap, 1.62, places=2)
        low, high = AdBroadcastTask.NOTICE_PRESS_DELAY
        self.assertLessEqual(low, gap, "нижняя граница паузы больше эталона")
        self.assertGreaterEqual(high, gap, "верхняя граница паузы меньше эталона")

    def test_menu_button_to_menu_fits_the_capture(self):
        frames = load("data_tutorial_skip.json")
        gap = _gap(frames, ("up", "rpc", 413), ("dn", "rpc", 347))
        self.assertAlmostEqual(gap, 0.02, places=2)
        self.assertLess(gap, AdBroadcastTask.MENU_TIMEOUT)

    def test_menu_item_follows_the_server_menu(self):
        frames = load("data_tutorial_skip.json")
        gap = _gap(frames, ("dn", "rpc", 347), ("up", 10))
        self.assertAlmostEqual(gap, 1.79, places=2)
        low, high = AdBroadcastTask.MENU_PICK_DELAY
        self.assertLessEqual(low, gap, "нижняя граница паузы больше эталона")
        self.assertGreaterEqual(high, gap, "верхняя граница паузы меньше эталона")

    def test_the_server_clears_the_goal_right_after_the_skip(self):
        """Через 2.52 с сервер снимает цель — признак, что скип прошёл."""
        frames = load("data_tutorial_skip.json")
        gap = _gap(frames, ("up", 10), ("dn", 39, "c"))
        self.assertAlmostEqual(gap, 2.52, places=2)

    def test_cinematic_close_fits_the_capture(self):
        low, high = AdBroadcastTask.CINEMATIC_DELAY
        self.assertLessEqual(low, 2.11)
        self.assertGreaterEqual(high, 3.00)

    def test_two_triggers_produce_one_skip(self):
        """Цель и всплывашка приходят вместе — скип всё равно один."""
        bot, task = self._task()
        frames = load("data_tutorial_skip.json")
        self.feed(task, frames)
        buttons = [e for e in bot.events if e[0] == "rpc" and e[1] == 413]
        menu = [p for iid, p in bot.api.json if iid == 10]
        self.assertEqual(len(buttons), 1, f"кнопка ушла {len(buttons)} раза: {buttons}")
        self.assertEqual(len(menu), 1, f"скип ушёл {len(menu)} раза: {menu}")


def _gap(frames, first, second):
    """Расстояние между двумя кадрами фикстуры.

    Ключ — (направление, интерфейс) плюс необязательный признак, потому
    что один интерфейс встречается несколько раз за проход. Для RPC:
    (направление, "rpc", id).
    """
    def find(spec):
        dir_ = spec[0]
        if spec[1] == "rpc":
            rid = spec[2]
            for frame in frames:
                if frame.get("dir") == dir_ and frame.get("rpc_id") == rid:
                    return frame["t"]
            raise AssertionError(f"кадра {spec} нет в фикстуре")
        iid = spec[1]
        want_final = spec[2] if len(spec) > 2 else None
        for frame in frames:
            if frame.get("dir") != dir_ or frame.get("iid") != iid:
                continue
            if want_final is None:
                return frame["t"]
            # Третий элемент — поле, которое должно быть в теле. Так
            # различаются «цель поставлена» и «цель снята»: у второй "c".
            if want_final in frame.get("data", {}):
                return frame["t"]
        raise AssertionError(f"кадра {spec} нет в фикстуре")

    return find(second) - find(first)



if __name__ == "__main__":
    unittest.main()
