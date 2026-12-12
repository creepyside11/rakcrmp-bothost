"""Второй маршрут сбора: двенадцать точек в другом районе.

Числа из записи PCAPdroid_12_дек._11_57_45.pcap (сервер 80.66.82.124,
324 с). Из пятнадцати нажатий подбора двенадцать дали выдачу; три были
повторами на тех же местах и в маршрут не попали.

Фикстура `data_gather2.json` — дословные интерфейсы 13 из той же записи.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from unittest import mock

from logic import gather_route
from logic.gather_route import (GatherRouteTask, ROUTES, ROUTE_POINTS,
                                ROUTE_POINTS_2, load_points, parse_grant,
                                route_key, save_points)

DATA = os.path.dirname(os.path.abspath(__file__))


def load() -> list:
    with open(os.path.join(DATA, "data_gather2.json"), encoding="utf-8") as fh:
        return json.load(fh)["frames"]


class FakeApi:
    def __init__(self, pos):
        self.pos = tuple(pos)
        self.json = []
        self.pickups = 0

    def getbotposition(self):
        return self.pos

    def send_json(self, interface_id, data):
        self.json.append((int(interface_id), dict(data)))
        return True

    def pickup_ground(self):
        self.pickups += 1
        return True


class FakeBot:
    def __init__(self, pos=(-1477.2, 2119.9, 9.6)):
        self.api = FakeApi(pos)
        self.session = type("S", (), {"connected": True})()
        self.logs = []
        self.manager = None
        self.server_name = "IRKUTSK"
        self.nickname = "Oleg_Lazarev"

    def add_log(self, text):
        self.logs.append(text)


class RouteDefinitionTests(unittest.TestCase):
    def test_second_route_has_twelve_points(self):
        self.assertEqual(len(ROUTE_POINTS_2), 12)

    def test_first_route_untouched(self):
        """Первый маршрут остался прежним: три точки."""
        self.assertEqual(len(ROUTE_POINTS), 3)

    def test_routes_are_in_different_areas(self):
        """Два маршрута не должны пересекаться — иначе это один район."""
        from logic.gather_route import ANCHORS
        from logic.gather_route import distance2d
        self.assertGreater(
            distance2d(ANCHORS["gather"], ANCHORS["gather2"]), 1000.0)

    def test_routes_registry(self):
        self.assertIs(ROUTES["gather"], ROUTE_POINTS)
        self.assertIs(ROUTES["gather2"], ROUTE_POINTS_2)

    def test_no_duplicate_points(self):
        """Повторы подбора в записи схлопнуты: точки не совпадают."""
        seen = set()
        for point in ROUTE_POINTS_2:
            key = tuple(round(v, 1) for v in point)
            self.assertNotIn(key, seen, f"точка повторяется: {point}")
            seen.add(key)

    def test_every_point_is_near_its_anchor(self):
        from logic.gather_route import ANCHOR_2, ANCHOR_RADIUS, distance2d
        for point in ROUTE_POINTS_2:
            self.assertLessEqual(distance2d(point, ANCHOR_2), ANCHOR_RADIUS,
                                 f"точка вне площадки: {point}")


class TaskModeTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"RAKCRMP_DATA_DIR": self.dir})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def _task(self, route="gather2"):
        bot = FakeBot()
        task = GatherRouteTask(bot, route)
        task.running = True
        task._stop_event = threading.Event()
        return bot, task

    def test_second_mode_takes_second_route(self):
        bot, task = self._task("gather2")
        self.assertEqual(task.route, "gather2")
        self.assertEqual(len(task._points), 12)
        self.assertEqual(task._points[0], tuple(ROUTE_POINTS_2[0]))

    def test_first_mode_still_three_points(self):
        bot, task = self._task("gather")
        self.assertEqual(task.route, "gather")
        self.assertEqual(len(task._points), 3)

    def test_unknown_route_falls_back_to_first(self):
        bot, task = self._task("нет такого")
        self.assertEqual(task.route, "gather")
        self.assertEqual(len(task._points), 3)

    def test_titles_differ(self):
        _, first = self._task("gather")
        _, second = self._task("gather2")
        self.assertNotEqual(first.name, second.name)
        self.assertIn("#2", second.name)

    def test_routes_are_stored_separately(self):
        """Один аккаунт на двух маршрутах — две независимые записи."""
        first = route_key("irkutsk", "IRKUTSK", "Oleg", "gather")
        second = route_key("irkutsk", "IRKUTSK", "Oleg", "gather2")
        self.assertNotEqual(first, second)

    def test_second_route_calibration_does_not_touch_first(self):
        _, second = self._task("gather2")
        second._calibrate(0, (-1475.0, 2121.0, 9.6))
        # Первый маршрут того же аккаунта остался умолчанием.
        first_key = route_key("", "IRKUTSK", "Oleg_Lazarev", "gather")
        self.assertEqual(load_points(first_key, ROUTE_POINTS),
                         [tuple(p) for p in ROUTE_POINTS])

    def test_report_carries_route(self):
        bot, task = self._task("gather2")
        self.assertEqual(task.report()["route"], "gather2")
        self.assertEqual(task.report()["points"], 12)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"RAKCRMP_DATA_DIR": self.dir})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def _task(self):
        bot = FakeBot()
        task = GatherRouteTask(bot, "gather2")
        task.running = True
        task._stop_event = threading.Event()
        return bot, task

    def test_twelve_grants_in_the_capture(self):
        grants = [f for f in load()
                  if f["dir"] == "dn" and f["iid"] == 13
                  and f["data"].get("t") == 5]
        self.assertEqual(len(grants), 12)

    def test_route_matches_the_capture_count(self):
        """Точек в маршруте ровно столько, сколько выдач в записи."""
        grants = [f for f in load()
                  if f["dir"] == "dn" and f["iid"] == 13
                  and f["data"].get("t") == 5]
        self.assertEqual(len(ROUTE_POINTS_2), len(grants))

    def test_all_grants_are_recognised(self):
        bot, task = self._task()
        for frame in load():
            if frame["dir"] != "dn" or frame["iid"] != 13:
                continue
            data = frame["data"]
            task.on_receive_json(frame["iid"], data)
            if data.get("t") == 5:
                self.assertTrue(task._granted.is_set(),
                                f"выдача не распознана: {data}")
                self.assertEqual(task._grant_s, 22)
                task._granted.clear()

    def test_items_from_the_capture(self):
        bot, task = self._task()
        for frame in load():
            if frame["dir"] != "dn" or frame["iid"] != 13:
                continue
            data = frame["data"]
            if data.get("t") == 5:
                task._record(parse_grant(data.get("i")))
        report = task.report()
        self.assertEqual(report["total"], 12)
        self.assertEqual(report["items"], {
            "Бокситы": 2,
            "Радиодетали": 1,
            "Металлолом": 2,
            "Обрезки резины": 1,
            "Шкура животного": 1,
            "Текстильное волокно": 1,
            "Железная руда": 1,
            "Древесина": 3,
        })

    def test_close_matches_the_capture(self):
        """В записи закрытие идёт с s=22 — тем же, что в выдаче."""
        bot, task = self._task()
        task.on_receive_json(13, {"o": 1, "t": 5, "i": "Вы получили Бокситы",
                                  "d": 10, "s": 22, "b": 0})
        task._press_grant()
        self.assertEqual(bot.api.json,
                         [(13, {"c": 13, "t": 1, "s": 22, "b": 0})])

    def test_foreign_notice_does_not_steal_s(self):
        """Уведомление с чужим s не подменяет s у закрытия выдачи."""
        bot, task = self._task()
        for frame in load():
            if frame["dir"] != "dn" or frame["iid"] != 13:
                continue
            task.on_receive_json(frame["iid"], frame["data"])
        self.assertEqual(task._grant_s, 22)


if __name__ == "__main__":
    unittest.main()
