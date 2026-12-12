"""Сбор по трём точкам: маршрут, подбор, выдача, стоянка.

Числа и последовательность взяты из записи 11.12 (сервер 80.66.82.83):
три подбора RPC 413 с телом 18, три выдачи «Вы получили X».
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from unittest import mock

from logic import gather_route
from logic.gather_route import (GatherRouteTask, parse_grant, load_points,
                                save_points, route_key)


class FakeApi:
    def __init__(self, pos=(2744.2, -2316.6, 18.1)):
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


class FakeSession:
    def __init__(self):
        self.connected = True


class FakeBot:
    def __init__(self, pos=(2744.2, -2316.6, 18.1)):
        self.api = FakeApi(pos)
        self.session = FakeSession()
        self.logs = []
        self.manager = None
        self.server_name = "IRKUTSK"
        self.nickname = "Oleg_Lazarev"

    def add_log(self, text):
        self.logs.append(text)


class GrantParseTests(unittest.TestCase):
    def test_real_grant(self):
        self.assertEqual(parse_grant("Вы получили Реагенты"), "Реагенты")

    def test_colour_codes_stripped(self):
        self.assertEqual(
            parse_grant("Вы получили {FFFF00}Древесина{FFFFFF}"), "Древесина")

    def test_trailing_dot_removed(self):
        self.assertEqual(parse_grant("Вы получили Древесина."), "Древесина")

    def test_other_notification_is_not_a_grant(self):
        self.assertIsNone(parse_grant("Цель изменена"))
        self.assertIsNone(parse_grant("Время выплаты! Чтобы получить PayDay"))

    def test_garbage_is_none(self):
        for value in (None, 5, {}, [], "Вы получили", "Вы получили   "):
            self.assertIsNone(parse_grant(value))


class ReceiveTests(unittest.TestCase):
    def _task(self, pos=(2744.2, -2316.6, 18.1)):
        bot = FakeBot(pos)
        task = GatherRouteTask(bot)
        task.running = True
        task._stop_event = threading.Event()
        return bot, task

    def test_grant_sets_flag_and_s(self):
        bot, task = self._task()
        task.on_receive_json(13, {"o": 1, "t": 5, "i": "Вы получили Реагенты",
                                  "d": 10, "s": 22, "b": 0})
        self.assertTrue(task._granted.is_set())
        self.assertEqual(task._grant_s, 22)

    def test_non_grant_does_not_set_flag(self):
        bot, task = self._task()
        task.on_receive_json(13, {"o": 1, "t": 3, "i": "Цель изменена", "s": -1})
        self.assertFalse(task._granted.is_set())

    def test_other_interface_ignored(self):
        bot, task = self._task()
        task.on_receive_json(39, {"o": 1, "t": 5, "i": "Вы получили Реагенты"})
        self.assertFalse(task._granted.is_set())

    def test_grant_closed_with_its_own_s(self):
        """В записи выдача закрывается тем же s, что была во всплывашке."""
        bot, task = self._task()
        task.on_receive_json(13, {"o": 1, "t": 5, "i": "Вы получили Реагенты",
                                  "s": 22, "b": 0})
        task._press_grant()
        self.assertEqual(bot.api.json, [(13, {"c": 13, "t": 1, "s": 22, "b": 0})])


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"RAKCRMP_DATA_DIR": self.dir})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def _task(self, pos=(2744.2, -2316.6, 18.1)):
        bot = FakeBot(pos)
        task = GatherRouteTask(bot)
        task.running = True
        task._stop_event = threading.Event()
        return bot, task

    def test_point_follows_real_pickup(self):
        bot, task = self._task()
        before = task._points[0]
        task._calibrate(0, (2745.9, -2315.1, 18.1))
        self.assertNotEqual(task._points[0], before)
        self.assertAlmostEqual(task._points[0][0], 2745.9, places=1)

    def test_calibration_survives_restart(self):
        bot, task = self._task()
        task._calibrate(1, (2710.0, -2391.0, 17.9))
        again = load_points(task._key)
        self.assertAlmostEqual(again[1][0], 2710.0, places=1)

    def test_far_jump_is_not_applied(self):
        """Скачок на километр — это не поправка, а чужая точка."""
        bot, task = self._task()
        before = tuple(task._points[2])
        task._calibrate(2, (999.0, 999.0, 18.0))
        self.assertEqual(tuple(task._points[2]), before)
        self.assertTrue(any("не подтянута" in line for line in bot.logs))

    def test_short_move_is_ignored(self):
        """Меньше порога — не дёргаем файл на каждый подбор."""
        bot, task = self._task()
        before = tuple(task._points[0])
        task._calibrate(0, (before[0] + 0.05, before[1], before[2]))
        self.assertEqual(tuple(task._points[0]), before)

    def test_broken_file_gives_defaults(self):
        path = os.path.join(self.dir, "gather_route.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{не json")
        self.assertEqual(load_points("нет такого"), list(gather_route.ROUTE_POINTS))

    def test_short_route_in_file_is_ignored(self):
        """Длина маршрута в файле не совпала — берём умолчания."""
        save_points("ключ", [(1.0, 2.0, 3.0)])
        self.assertEqual(load_points("ключ"), list(gather_route.ROUTE_POINTS))

    def test_route_is_per_account(self):
        a = route_key("irkutsk", "IRKUTSK", "Oleg")
        b = route_key("irkutsk", "IRKUTSK", "Oleg")
        c = route_key("irkutsk", "IRKUTSK", "Другой")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)


class WorldTests(unittest.TestCase):
    """Подтверждение мира не должно ждать площадку."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"RAKCRMP_DATA_DIR": self.dir})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def _task(self, pos):
        bot = FakeBot(pos)
        task = GatherRouteTask(bot)
        task.running = True
        task._stop_event = threading.Event()
        task.SETTLE = 0.0
        task.SPAWN_LIMIT = 5.0
        return bot, task

    def test_zero_position_is_not_world(self):
        self.assertFalse(gather_route.has_position((0.0, 0.0, 0.0)))
        self.assertFalse(gather_route.has_position(None))
        self.assertFalse(gather_route.has_position((0.0, 0.0)))

    def test_real_position_is_world(self):
        self.assertTrue(gather_route.has_position((2744.2, -2316.6, 18.1)))

    def test_station_far_from_area_still_confirms_world(self):
        """Вокзал в километре — это не «мир не загружен», а «надо лететь».

        Раньше здесь ждалось попадание на площадку, и запуск на вокзале
        съедал весь таймаут целиком.
        """
        bot, task = self._task((500.0, 500.0, 10.0))
        task._wait = lambda seconds: False
        self.assertTrue(task._wait_world())
        self.assertTrue(any("не на площадке" in line for line in bot.logs),
                        f"в логе нет пометки: {bot.logs}")

    def test_at_area_confirms_world(self):
        bot, task = self._task((2744.2, -2316.6, 18.1))
        task._wait = lambda seconds: False
        self.assertTrue(task._wait_world())
        self.assertTrue(any("на площадке" in line for line in bot.logs))

    def test_zero_position_waits_then_gives_up(self):
        bot, task = self._task((0.0, 0.0, 0.0))
        # Таймаут короткий: цикл крутится вживую, ждать пять секунд нечего.
        task.SPAWN_LIMIT = 0.2
        task._wait = lambda seconds: False
        self.assertTrue(task._wait_world())
        self.assertTrue(any("не подтвердился" in line for line in bot.logs))


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"RAKCRMP_DATA_DIR": self.dir})
        self.env.start()
        self.travels = []
        self.pickups = []
        self.stands = []

    def tearDown(self):
        self.env.stop()

    def _task(self):
        bot = FakeBot()
        task = GatherRouteTask(bot)
        task.running = True
        task._stop_event = threading.Event()
        task.STAND = 0.0
        task.SETTLE = 0.0
        task.GRANT_WAIT = 0.0
        task.RETRY_GAP = 0.0
        task._travel = lambda point: (self.travels.append(tuple(point)), True)[1]
        task._pickup = lambda: (self.pickups.append(1), True)[1]
        task._take_grant = lambda: True
        task._press_grant = lambda: True
        # Стоянку считаем, но не ждём. После нужного числа кругов
        # останавливаем цикл, иначе он бесконечный.
        def fake_wait(seconds):
            self.stands.append(seconds)
            if len(self.stands) >= self.limit:
                task._stop_event.set()
                return True
            return False
        task._wait = fake_wait
        task._wait_world = lambda: True
        return bot, task

    def test_route_goes_in_order_and_wraps(self):
        self.limit = 4
        bot, task = self._task()
        task._run_loop()
        self.assertEqual(len(self.travels), 4)
        self.assertEqual(self.travels[0], tuple(gather_route.ROUTE_POINTS[0]))
        self.assertEqual(self.travels[1], tuple(gather_route.ROUTE_POINTS[1]))
        self.assertEqual(self.travels[2], tuple(gather_route.ROUTE_POINTS[2]))
        # Четвёртый перелёт — снова первая точка, круг замкнулся.
        self.assertEqual(self.travels[3], tuple(gather_route.ROUTE_POINTS[0]))

    def test_stands_twenty_seconds_after_each_pickup(self):
        self.limit = 3
        bot, task = self._task()
        task.STAND = 20.0
        task._run_loop()
        self.assertEqual(self.stands[:3], [20.0, 20.0, 20.0])

    def test_pickup_once_per_point(self):
        self.limit = 3
        bot, task = self._task()
        task._run_loop()
        self.assertEqual(len(self.pickups), 3)

    def test_report_counts_by_item(self):
        self.limit = 6
        bot, task = self._task()
        names = iter(["Реагенты", "Древесина", "Древесина"])
        def fake_take():
            name = next(names, "Древесина")
            task._record(name)
            return True
        task._take_grant = fake_take
        task._run_loop()
        report = task.report()
        self.assertEqual(report["items"], {"Реагенты": 1, "Древесина": 5})
        self.assertEqual(report["total"], 6)

    def test_miss_counts_when_no_grant(self):
        self.limit = 2
        bot, task = self._task()
        task._take_grant = lambda: False
        task.TRIES = 1
        task._run_loop()
        self.assertEqual(task.report()["misses"], 2)

    def test_report_shape_for_card(self):
        self.limit = 1
        bot, task = self._task()
        task._run_loop()
        report = task.report()
        for key in ("phase", "point", "points", "items", "total", "rounds",
                    "misses", "next_in", "last", "points_list"):
            self.assertIn(key, report)
        self.assertEqual(report["points"], 3)
        self.assertEqual(len(report["points_list"]), 3)

    def test_stop_ends_the_loop(self):
        self.limit = 1
        bot, task = self._task()
        task._run_loop()
        self.assertTrue(task._stop_event.is_set())

    def test_calibration_happens_on_pickup(self):
        """Координаты снимаются в момент подтверждённого подбора."""
        self.limit = 1
        bot, task = self._task()
        bot.api.pos = (2750.0, -2320.0, 18.1)
        task._run_loop()
        self.assertAlmostEqual(task._points[0][0], 2750.0, places=1)


if __name__ == "__main__":
    unittest.main()
