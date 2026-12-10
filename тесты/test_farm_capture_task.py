import unittest
from unittest.mock import patch

from logic.farm import S_MINIGAME, S_RETRY
from logic.farm_task import FarmTask


class Api:
    def __init__(self):
        self.sent = []
    def SendRPC(self, rpc, payload):
        self.sent.append((rpc, payload))


class Bot:
    def __init__(self):
        self.api = Api()
        self.session = object()
    def add_log(self, message):
        pass


class FarmCaptureTaskTest(unittest.TestCase):
    def setUp(self):
        self.bot = Bot()
        self.task = FarmTask(self.bot)
        self.task.running = True
        self.task.runner.state = S_MINIGAME

    def test_only_live_apple_show_triggers_selection(self):
        apple = bytes.fromhex('0408') + b'\0' * 70 + b'\x14\x00gui:fruitpickerapple'
        self.task.on_receive_rpc(349, apple)
        self.assertEqual(self.bot.api.sent, [])
        self.task.on_receive_rpc(418, apple)
        self.assertEqual(self.bot.api.sent, [(437, bytes.fromhex('0408'))])
        self.task.on_receive_rpc(418, b'\x04\x08' + b'\0' * 70 + b'\x14\x00gui:fruitpickerfield')
        self.assertEqual(len(self.bot.api.sent), 1)

    def test_real_counter_controls_delivery(self):
        text = b'2.0_/_5.0_kg'
        self.task.on_receive_rpc(349, b'\x0d\x08' + len(text).to_bytes(2, 'little') + text)
        self.assertEqual(self.task.runner.kg, 2.0)
        self.task._last_apple_at = 1
        self.assertFalse(self.task._minigame(self.task.runner))
        text = b'5.0_/_5.0_kg'
        self.task.on_receive_rpc(349, b'\x0d\x08' + len(text).to_bytes(2, 'little') + text)
        with patch('logic.farm_task.time.monotonic', return_value=3):
            self.assertTrue(self.task._minigame(self.task.runner))

    def test_timeout_does_not_assume_harvest_succeeded(self):
        self.task.runner.minigame_started_at = 1
        with patch('logic.farm.time.time', return_value=300):
            self.task.runner.step()
        self.assertEqual(self.task.runner.state, S_RETRY)
        self.assertEqual(self.task.runner.cycles, 0)


class SpawnWaitTest(unittest.TestCase):
    """Ферма ждёт настоящий спавн, а не команду подключения."""

    class Api:
        def __init__(self, pos):
            self.pos = pos
        def getbotposition(self):
            return self.pos

    class Session:
        connected = True

    class Bot:
        def __init__(self, pos):
            self.api = SpawnWaitTest.Api(pos)
            self.session = SpawnWaitTest.Session()
            self.logs = []
        def add_log(self, message):
            self.logs.append(message)

    def _task(self, pos):
        task = FarmTask(self.Bot(pos))
        task.running = True
        return task

    def test_station_position_counts_as_spawn(self):
        task = self._task((-2152.833, 1558.348, 9.884))
        task.SPAWN_SETTLE = 0.0
        self.assertTrue(task._wait_spawn_settle())

    def test_auth_zone_does_not_count_as_spawn(self):
        task = self._task((13.703, 485.29, -20.0))
        task.SPAWN_TIMEOUT = 0.0
        self.assertFalse(task._wait_spawn_settle())
        self.assertIn('не подтвердился', task.bot.logs[-1])

    def test_stopped_task_does_not_wait(self):
        task = self._task((13.703, 485.29, -20.0))
        task.running = False
        self.assertFalse(task._wait_spawn_settle())


class TravelLogTest(unittest.TestCase):
    """Переход на точку пишет в лог координаты и способ движения."""

    TARGET = (1652.665, 1301.039, 12.119)

    class Api:
        def __init__(self, start):
            self.pos = tuple(start)
            self.moves = []
        def getbotposition(self):
            return self.pos
        def MoveToCoord(self, *args, **kwargs):
            self.moves.append(args)
            self.pos = tuple(float(v) for v in args[:3])
            return 7
        def StopMoveToCoord(self, *args, **kwargs):
            pass

    class Session:
        connected = True

        class sync:
            enabled = False

    class Bot:
        def __init__(self, start):
            self.api = TravelLogTest.Api(start)
            self.session = TravelLogTest.Session()
            self.logs = []
        def add_log(self, message):
            self.logs.append(message)

    def _task(self, start):
        task = FarmTask(self.Bot(start))
        task.running = True
        return task

    def test_already_on_point_logs_coords(self):
        task = self._task(self.TARGET)
        task._travel(task.bot, self.TARGET)
        self.assertIn('Уже на точке', task.bot.logs[-1])
        self.assertIn('1652.7', task.bot.logs[-1])

    def test_walk_fallback_reports_start_and_arrival(self):
        task = self._task((0.0, 0.0, 0.0))
        task.DELTA_MIN_DISTANCE = 40.0
        task._travel(task.bot, self.TARGET)
        joined = '\n'.join(task.bot.logs)
        self.assertIn('Иду шагом', joined)
        self.assertIn('0.0, 0.0, 0.0', joined)
        self.assertIn('На месте (шаг)', joined)
        self.assertTrue(task.bot.api.moves, 'движение не отправлено')

    def test_delta_used_for_long_distance(self):
        task = self._task((0.0, 0.0, 0.0))
        task.bot.api._delta_sync_sender = object()
        task.bot.session.players = type('P', (), {'bot': object()})()
        task.bot.session.connected = True
        calls = {}

        class FakeEngine:
            def __init__(self, *args, **kwargs):
                calls['engine'] = self
                self.on_progress = kwargs.get('on_progress')
            def run(self, target):
                calls['target'] = target
                return {'status': 'ok', 'distance': 100.0, 'elapsed': 12.0}

        with patch('logic.delta_teleport.DeltaTeleport', FakeEngine):
            task._travel(task.bot, self.TARGET)
        joined = '\n'.join(task.bot.logs)
        self.assertIn('Иду delta-переходом', joined)
        self.assertIn('На месте (delta)', joined)
        self.assertEqual(calls['target'], self.TARGET)

    def test_delta_failure_falls_back_to_walk(self):
        task = self._task((0.0, 0.0, 0.0))
        task.bot.api._delta_sync_sender = object()
        task.bot.session.players = type('P', (), {'bot': object()})()

        class FakeEngine:
            def __init__(self, *args, **kwargs):
                pass
            def run(self, target):
                return {'status': 'aborted', 'reason': 'server_reset'}

        with patch('logic.delta_teleport.DeltaTeleport', FakeEngine):
            task._travel(task.bot, self.TARGET)
        joined = '\n'.join(task.bot.logs)
        self.assertIn('delta не дошла', joined)
        self.assertIn('Иду шагом', joined)


if __name__ == '__main__':
    unittest.main()
