"""Прогон задачи по настоящим записям сервера.

Фикстуры сняты из PCAPdroid через `_diag/pcap_fixture.py`, это дословная
последовательность интерфейсов, а не пересказ. Смысл: проверять задачу
против того, что сервер реально присылал, а не против представления о нём.

Записи:
  data_tutorial_ad.json      — 11.12, вход и нажатие кнопки всплывашки;
  data_tutorial_dialogs.json — 06.11, диалоги обучения и цели квестов;
  data_tutorial_skip.json    — 13.12, полный скип обучения: кинематик,
                               всплывашка, пункт меню, второй кинематик.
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

    def send_json(self, interface_id, data):
        self.json.append((int(interface_id), dict(data)))
        return True

    def send_npc_dialog_response(self, key):
        self.npc.append(int(key))
        return True

    def sendchat(self, message):
        self.chat.append(message)
        return True

    def getbotposition(self):
        return (828.0, 770.0, 10.0)


class FakeBot:
    def __init__(self):
        self.api = FakeApi()
        self.stopping = False
        self.is_banned = False
        self.manual_web_control = False
        self.lua_ui_control = False
        self.session = mock.Mock(connected=True)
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
        return bot, task

    @staticmethod
    def feed(task, frames):
        """Скормить задаче только то, что пришло от сервера."""
        for frame in frames:
            if frame["dir"] != "dn":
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

    def test_entry_press_is_the_one_from_the_capture(self):
        """11.12: всплывашка «Цель изменена» -> нажатие -> пункт меню.

        Пакет нажатия обязан совпасть с записанным: сервер сверяет s и b,
        и с чужим s нужное окно не закрывается.
        """
        bot, task = self._task()
        self.feed(task, load("data_tutorial_ad.json"))
        sent = [entry for entry in bot.api.json]
        self.assertIn(
            (13, {"c": 13, "t": 1, "s": -1, "b": 0}), sent,
            f"нажатие не ушло так, как в записи: {sent}")
        self.assertIn(
            (10, {"r": 1, "i": "2. Прекратить прохождение", "l": 1}), sent,
            f"пункт меню не ушёл: {sent}")

    def test_cinematic_is_closed(self):
        bot, task = self._task()
        self.feed(task, load("data_tutorial_ad.json"))
        self.assertIn((76, {"t": 1}), bot.api.json)

    def test_notification_press_keeps_its_own_fields(self):
        """Ранняя всплывашка «непрочитанные» не подменяет s у нажатия."""
        bot, task = self._task()
        self.feed(task, load("data_tutorial_ad.json"))
        for iid, payload in bot.api.json:
            if iid == 13:
                self.assertEqual(payload["s"], -1,
                                 f"нажатие ушло с чужим s: {payload}")

    def test_tutorial_dialogs_are_closed(self):
        """06.11: у дяди Славы кнопка «Хорошо», её надо нажать."""
        bot, task = self._task()
        self.feed(task, load("data_tutorial_dialogs.json"))
        self.assertTrue(bot.api.npc, "ни один диалог обучения не закрыт")

    def test_press_waits_for_the_cinematic_to_close(self):
        """Живой лог 11.12: кинематик и цель пришли одновременно.

        Нажатие ушло в :42, кинематик закрылся в :44 — попытка в пустоту.
        Теперь цепочка ждёт закрытия и только потом жмёт.
        """
        bot, task = self._task()
        task._later = lambda delay, fn, note="": None   # закрытие не сразу
        task.on_receive_json(76, {"o": 1, "ur": "Cin_FTUE-1"})
        task.on_receive_json(13, {"o": 1, "t": 3, "i": "Цель изменена", "s": -1, "b": 0})
        self.assertEqual(bot.api.json, [], "нажатие ушло до закрытия кинематика")

        # Кинематик закрылся — цепочка получает право работать.
        task._later = lambda delay, fn, note="": fn()
        task._close_cinematic()
        task._skip_chain()
        self.assertIn((13, {"c": 13, "t": 1, "s": -1, "b": 0}), bot.api.json)
        self.assertIn((10, {"r": 1, "i": "2. Прекратить прохождение", "l": 1}),
                      bot.api.json)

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
    """13.12, 19:25 — скип обучения, снятый с живого клиента целиком.

    Кадры dir=up в фикстуре — это то, что отправил живой клиент. Значит
    есть с чем сверяться посимвольно, а не «примерно так».

    Пункт меню уходит через 0.50 с после гашения всплывашки (66.82 ->
    67.32). В старой записи 10.12 на том же месте 5.42 с — человек читал
    меню. Бот ждал 1.2-2.0 с, то есть заведомо медленнее живого клиента.
    """

    def _task(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        task.running = True
        task._later = lambda delay, fn, note="": fn()
        task._stop_event = mock.Mock(wait=lambda timeout=None: False)
        # CHAIN_GAP и SKIP_MIN_GAP оставляем боевые: цель и всплывашка
        # приходят одним пакетом, и без дедупа уходит два скипа подряд.
        return bot, task

    @staticmethod
    def feed(task, frames):
        for frame in frames:
            if frame["dir"] != "dn":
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
        reference = [(f["iid"], f["data"]) for f in frames if f["dir"] == "up"]
        self.assertEqual(len(reference), 4, f"эталон изменился: {reference}")

        bot, task = self._task()
        self.feed(task, frames)
        self.assertEqual(bot.api.json, reference)

    def test_the_menu_item_follows_the_notice_without_a_human_pause(self):
        frames = load("data_tutorial_skip.json")
        gap = _gap(frames, ("up", 13), ("up", 10))
        self.assertAlmostEqual(gap, 0.50, places=2)
        low, high = AdBroadcastTask.MENU_OPEN_DELAY
        self.assertLessEqual(low, gap, "нижняя граница паузы больше эталона")
        self.assertGreaterEqual(high, gap, "верхняя граница паузы меньше эталона")

    def test_the_notice_dismiss_fits_the_capture(self):
        frames = load("data_tutorial_skip.json")
        gap = _gap(frames, ("dn", 13), ("up", 13))
        self.assertAlmostEqual(gap, 3.30, places=2)
        low, high = AdBroadcastTask.NOTICE_PRESS_DELAY
        self.assertLessEqual(low, gap)
        self.assertGreaterEqual(high, gap)

    def test_the_server_clears_the_goal_right_after_the_skip(self):
        """Через 2.53 с сервер снимает цель — признак, что скип прошёл."""
        frames = load("data_tutorial_skip.json")
        gap = _gap(frames, ("up", 10), ("dn", 39, "c"))
        self.assertAlmostEqual(gap, 2.53, places=2)

    def test_cinematic_close_fits_the_capture(self):
        low, high = AdBroadcastTask.CINEMATIC_DELAY
        self.assertLessEqual(low, 2.11)
        self.assertGreaterEqual(high, 3.00)

    def test_two_triggers_produce_one_skip(self):
        """Цель и всплывашка приходят вместе — скип всё равно один."""
        bot, task = self._task()
        frames = load("data_tutorial_skip.json")
        self.feed(task, frames)
        menu = [p for iid, p in bot.api.json if iid == 10]
        self.assertEqual(len(menu), 1, f"скип ушёл {len(menu)} раза: {menu}")


def _gap(frames, first, second):
    """Расстояние между двумя кадрами фикстуры.

    Ключ — (направление, интерфейс) плюс необязательный признак, потому
    что один интерфейс встречается несколько раз за проход.
    """
    def find(spec):
        dir_, iid = spec[0], spec[1]
        want_final = spec[2] if len(spec) > 2 else None
        for frame in frames:
            if frame["dir"] != dir_ or frame["iid"] != iid:
                continue
            if want_final is None:
                return frame["t"]
            # Третий элемент — поле, которое должно быть в теле. Так
            # различаются «цель поставлена» и «цель снята»: у второй "c".
            if want_final in frame["data"]:
                return frame["t"]
        raise AssertionError(f"кадра {spec} нет в фикстуре")

    return find(second) - find(first)



if __name__ == "__main__":
    unittest.main()
