"""Прогон сбора по настоящей записи сервера.

Фикстура `data_gather.json` снята из PCAPdroid_11_дек._21_58_48.pcap
через `_diag/pcap_fixture.py`: дословные интерфейсы 13, включая выдачи и
закрытия. Смысл тот же, что у replay-тестов рекламы — проверять задачу
против того, что сервер реально присылал.

В записи три выдачи:

    62.57  «Вы получили Реагенты»    закрыта в 72.87 с тем же s=22
    89.78  «Вы получили Древесина»   закрыта в 99.85 с тем же s=22
   136.43  «Вы получили Древесина»   запись кончилась до закрытия

Между первой и второй выдачей сервер успевает прислать два уведомления
про PayDay с чужим s=-1. Если задача ловит «последнюю всплывашку», она
закроет не ту и оставит выдачу висеть.
"""

from __future__ import annotations

import json
import os
import threading
import unittest

from logic.gather_route import GatherRouteTask

DATA = os.path.dirname(os.path.abspath(__file__))


def load() -> list:
    with open(os.path.join(DATA, "data_gather.json"), encoding="utf-8") as fh:
        return json.load(fh)["frames"]


class FakeApi:
    def __init__(self):
        self.json = []

    def getbotposition(self):
        return (2744.2, -2316.6, 18.1)

    def send_json(self, interface_id, data):
        self.json.append((int(interface_id), dict(data)))
        return True

    def pickup_ground(self):
        return True


class FakeBot:
    def __init__(self):
        self.api = FakeApi()
        self.session = type("S", (), {"connected": True})()
        self.logs = []
        self.manager = None
        self.server_name = "IRKUTSK"
        self.nickname = "Oleg_Lazarev"

    def add_log(self, text):
        self.logs.append(text)


class ReplayTests(unittest.TestCase):
    def _task(self):
        bot = FakeBot()
        task = GatherRouteTask(bot)
        task.running = True
        task._stop_event = threading.Event()
        return bot, task

    def test_three_grants_in_the_capture_are_recognised(self):
        bot, task = self._task()
        for frame in load():
            if frame["dir"] != "dn":
                continue
            task.on_receive_json(frame["iid"], frame["data"])
            if frame["iid"] == 13 and frame["data"].get("t") == 5:
                self.assertTrue(task._granted.is_set(),
                                f"выдача не распознана: {frame['data']}")
                task._granted.clear()

    def test_payday_notifications_do_not_break_the_grant(self):
        """Уведомление с чужим s не должно подменить s у закрытия."""
        bot, task = self._task()
        for frame in load():
            if frame["dir"] != "dn":
                continue
            task.on_receive_json(frame["iid"], frame["data"])
        self.assertEqual(task._grant_s, 22,
                         "s выдачи затёрт уведомлением PayDay")

    def test_close_matches_the_capture(self):
        """В записи закрытие идёт с тем же s=22, что и выдача."""
        bot, task = self._task()
        task.on_receive_json(13, {"o": 1, "t": 5, "i": "Вы получили Реагенты",
                                  "d": 10, "s": 22, "b": 0})
        task._press_grant()
        expected = [(13, {"c": 13, "t": 1, "s": 22, "b": 0})]
        self.assertEqual(bot.api.json, expected)

    def test_items_from_the_capture(self):
        """Считаем ровно то, что в записи: реагенты один раз, древесина два."""
        from logic.gather_route import parse_grant

        bot, task = self._task()
        for frame in load():
            data = frame["data"]
            if frame["dir"] != "dn" or frame["iid"] != 13:
                continue
            if data.get("t") != 5:
                continue
            task._record(parse_grant(data.get("i")))
        report = task.report()
        self.assertEqual(report["items"], {"Реагенты": 1, "Древесина": 2})
        self.assertEqual(report["total"], 3)

    def test_capture_gives_exactly_three_pickups(self):
        """Три точки в маршруте — не догадка, а три выдачи в записи."""
        grants = [f for f in load()
                  if f["dir"] == "dn" and f["iid"] == 13
                  and f["data"].get("t") == 5]
        self.assertEqual(len(grants), 3)


if __name__ == "__main__":
    unittest.main()
