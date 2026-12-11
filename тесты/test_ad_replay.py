"""Прогон задачи по настоящим записям сервера.

Фикстуры сняты из PCAPdroid через `_diag/pcap_fixture.py`, это дословная
последовательность интерфейсов, а не пересказ. Смысл: проверять задачу
против того, что сервер реально присылал, а не против представления о нём.

Записи:
  data_tutorial_ad.json      — 11.12, вход и нажатие кнопки всплывашки;
  data_tutorial_dialogs.json — 06.11, диалоги обучения и цели квестов.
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


if __name__ == "__main__":
    unittest.main()
