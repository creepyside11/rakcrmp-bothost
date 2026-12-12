"""Тесты задачи «Ледяные мосты»: сверка с записью и порядок пакетов."""

import math
import unittest
from unittest import mock

from logic import icebridge
from logic.icebridge import IceBridgeTask
from logic.settings import KNOWN_TASKS, QUIET_TASKS


# Позиция на старте моста — из записи, первый кадр после rpc 357.
START = (-1159.49, 76.28, 1224.49)


class FakeSession:
    connected = True

    def __init__(self):
        self.json_calls = []
        self.rpc_calls = []
        self.sync = mock.Mock(enabled=False)
        self.players = mock.Mock()

    def send_json(self, interface_id, data, **kwargs):
        self.json_calls.append((interface_id, dict(data)))
        return True

    def send_rpc_raw(self, rpc_id, payload=b"", name=""):
        self.rpc_calls.append((rpc_id, bytes(payload)))
        return True


class FakeBot:
    def __init__(self):
        self.session = FakeSession()
        self.api = mock.Mock()
        self.menu_answerer = mock.Mock()
        self.menu_answerer.answer = mock.Mock(return_value=True)
        self.stopping = False
        self.is_banned = False
        self.manual_web_control = False
        self.lua_ui_control = False
        self.position = START
        self.logs = []
        self.api.getbotposition = lambda: self.position

    def add_log(self, text):
        self.logs.append(text)


def make_task():
    """Задача с песочными часами: пауза двигает время, а не спит.

    Без этого проверка «не дождался» крутится настоящие пятнадцать секунд
    на реальных часах, хотя _sleep уже подменён и мгновенно возвращает
    True. Прогон раздувался до минут и всё равно проходил.
    """
    bot = FakeBot()
    task = IceBridgeTask(bot)
    task.running = True
    now = [1000.0]

    def fake_sleep(seconds):
        now[0] += max(0.0, float(seconds))
        return True

    task._clock = lambda: now[0]
    task._sleep = fake_sleep
    task._now = now
    return task, bot


class PacketShapes(unittest.TestCase):
    """Тела пакетов обязаны совпадать с записью побайтово."""

    def test_tablet_rpc_matches_the_capture(self):
        # В записи: >> rpc 413 0e00000004 — за 30 мс до планшета.
        self.assertEqual(icebridge.TABLET_RPC, 413)
        self.assertEqual(icebridge.TABLET_RPC_BODY, b"\x0e\x00\x00\x00\x04")

    def test_interface_payloads_match_the_capture(self):
        self.assertEqual(icebridge.TABLET_INTERFACE, 113)
        self.assertEqual(icebridge.TABLET_SECTION, {"a": 24, "o": 1})
        self.assertEqual(icebridge.MENU_INTERFACE, 30)
        self.assertEqual(icebridge.PLAY_PRESS, {"b": 4, "id": 2, "t": 5})
        self.assertEqual(icebridge.REWARD_INTERFACE, 128)
        self.assertEqual(icebridge.REWARD_CLOSE, {"c": 1})
        self.assertEqual(icebridge.MATCH_INTERFACE, 130)

    def test_game_gate_bodies(self):
        self.assertEqual(icebridge.GAME_RPC, 357)
        self.assertEqual(icebridge.GAME_ENTER, b"\x01")
        self.assertEqual(icebridge.GAME_LEAVE, b"\x00")

    def test_bridge_points(self):
        self.assertEqual(icebridge.CHECKPOINT, (-1159.5, 11.90, 1224.5))
        self.assertEqual(icebridge.FINISH, (-1159.4, -53.20, 1224.2))

    def test_checkpoint_is_the_middle_of_the_bridge(self):
        # Старт, чекпоинт и финиш из записи лежат на одной линии вдоль Y.
        before = START[1] - icebridge.CHECKPOINT[1]
        after = icebridge.CHECKPOINT[1] - icebridge.FINISH[1]
        self.assertAlmostEqual(before, after, delta=2.0)

    def test_speed_and_timings_agree(self):
        """Пауза в пять секунд обязана вытекать из скорости и расстояния.

        До чекпоинта 64 метра, бег 6.4 м/с — десять секунд. Значит идти
        надо на пятой секунде, ровно как в требованиях. Если кто-то
        поменяет скорость или координату, тест скажет, что тайминги
        разъехались.
        """
        distance = math.dist(START, icebridge.CHECKPOINT)
        walk = distance / icebridge.LEG_SPEED
        self.assertAlmostEqual(distance, 64.4, delta=1.0)
        # Задержка по умолчанию плюс перемещение = привычные пятнадцать.
        self.assertAlmostEqual(icebridge.DELAY_CHECKPOINT + walk,
                               icebridge.CHECKPOINT_AT, delta=1.0)

    def test_second_leg_fits_before_the_finish(self):
        # Пока идёт первая нога, сервер уже не двигает бота; вторая нога
        # должна успеть до финиша без разгона выше обычного бега.
        distance = math.dist(icebridge.CHECKPOINT, icebridge.FINISH)
        walk = distance / icebridge.LEG_SPEED
        self.assertAlmostEqual(walk, 10.2, delta=1.5)
        # Чекпоинт, задержка после него и вторая нога укладываются в
        # тридцать пять секунд.
        total = (icebridge.DELAY_CHECKPOINT
                 + math.dist(START, icebridge.CHECKPOINT) / icebridge.LEG_SPEED
                 + icebridge.DELAY_FINISH + walk)
        self.assertAlmostEqual(total, icebridge.FINISH_AT, delta=1.5)


class ServerReplies(unittest.TestCase):
    """Флаги ставятся по ответам сервера, а не по таймеру."""

    def test_tablet_open_needs_action_one(self):
        task, _ = make_task()
        task._consume(113, {"c": 1})
        self.assertFalse(task._tablet_ready)

        task._consume(113, {"a": 1, "o": 1, "d": {}})
        self.assertTrue(task._tablet_ready)

    def test_menu_open(self):
        task, _ = make_task()
        task._consume(30, {"a": 0, "bc": 172, "o": 1})
        self.assertTrue(task._menu_ready)

    def test_match_states(self):
        task, _ = make_task()
        task._consume(130, {"o": 1, "s": "search"})
        self.assertTrue(task._searching)
        self.assertFalse(task._match_found)

        task._consume(130, {"s": "match_found"})
        self.assertTrue(task._match_found)

    def test_reward_window(self):
        task, _ = make_task()
        task._consume(128, {"o": 1, "rar": 1, "tit": "Поздравляем! Ты занял 1 место!"})
        self.assertTrue(task._reward_ready)

    def test_cooldown_is_read_from_the_notification(self):
        task, _ = make_task()
        task._consume(13, {"t": 2, "d": 4, "i": "Игра Вам недоступна. Осталось: 0:18"})
        # Запрошен запас: 18 секунд сервера меньше минуты пятнадцати.
        self.assertEqual(task._cooldown_left, icebridge.COOLDOWN)

    def test_cooldown_keeps_a_long_server_value(self):
        task, _ = make_task()
        task._consume(13, {"i": "Игра Вам недоступна. Осталось: 3:05"})
        self.assertEqual(task._cooldown_left, 185.0)

    def test_checkpoint_notice_is_not_a_cooldown(self):
        task, _ = make_task()
        task._consume(13, {"t": 3, "d": 3, "i": "Тебе начислена награда за чекпоинт"})
        self.assertEqual(task._cooldown_left, 0.0)

    def test_colour_codes_do_not_break_the_cooldown(self):
        task, _ = make_task()
        task._consume(13, {"i": "Игра Вам {FFFF00}недоступна. {FFFFFF}Осталось: {FFFF00}0:42"})
        self.assertEqual(task._cooldown_left, icebridge.COOLDOWN)

    def test_odd_payloads_do_not_raise(self):
        task, _ = make_task()
        for payload in (None, "text", 42, [], {}):
            task.on_receive_json(113, payload)
            task.on_receive_json(13, payload)


class CycleOrder(unittest.TestCase):
    """Полный цикл: порядок интерфейсов и RPC как в записи."""

    def _run(self, task, bot):
        # Сервер отвечает на каждый шаг, как на живой игре.
        def send_json(interface_id, data, **kwargs):
            bot.session.json_calls.append((interface_id, dict(data)))
            if interface_id == icebridge.TABLET_INTERFACE:
                task._consume(icebridge.MENU_INTERFACE, {"a": 0, "o": 1})
            elif interface_id == icebridge.MENU_INTERFACE:
                task._consume(icebridge.MATCH_INTERFACE, {"o": 1, "s": "search"})
                task._consume(icebridge.MATCH_INTERFACE, {"s": "match_found"})
            return True

        def send_rpc_raw(rpc_id, payload=b"", name=""):
            bot.session.rpc_calls.append((rpc_id, bytes(payload)))
            if rpc_id == icebridge.TABLET_RPC:
                task._consume(icebridge.TABLET_INTERFACE, {"a": 1, "o": 1})
            elif rpc_id == icebridge.GAME_RPC and bytes(payload) == icebridge.GAME_ENTER:
                bot.position = (-1159.49, 76.28, 1224.49)
            return True

        bot.session.send_json = send_json
        bot.session.send_rpc_raw = send_rpc_raw

        walked = []

        def walk_to(target, start_at, name="точки"):
            walked.append((target, start_at))
            # Настоящая нога сначала ждёт срока, и часы до него доходят.
            # Без этого замер «сколько прошло после чекпоинта» сравнивал
            # бы два числа, снятых в один и тот же миг.
            task._now[0] = max(task._now[0], start_at)
            bot.position = tuple(float(v) for v in target)
            if target == icebridge.FINISH:
                task._consume(
                    icebridge.REWARD_INTERFACE,
                    {"o": 1, "tit": "Поздравляем! Ты занял 1 место!"},
                )
            return True

        task._walk_to = walk_to
        task._cycle()
        return walked

    def test_interfaces_and_rpcs_go_in_the_capture_order(self):
        task, bot = make_task()
        self._run(task, bot)

        # Отчёты о прогрессе идут своим потоком с частотой, их порядок
        # проверяется отдельно: здесь важен каркас забега.
        skeleton = [call for call in bot.session.rpc_calls
                    if call[0] in (icebridge.TABLET_RPC, icebridge.GAME_RPC)]
        self.assertEqual(
            skeleton,
            [
                (413, icebridge.TABLET_RPC_BODY),
                (357, icebridge.GAME_ENTER),
                (357, icebridge.GAME_LEAVE),
            ],
        )
        self.assertEqual(
            bot.session.json_calls,
            [
                (113, icebridge.TABLET_SECTION),
                (30, icebridge.MODE_PRESS),
                (30, icebridge.PLAY_PRESS),
                (128, icebridge.REWARD_CLOSE),
            ],
        )

    def test_both_legs_are_walked(self):
        task, bot = make_task()
        walked = self._run(task, bot)

        self.assertEqual([step[0] for step in walked], [icebridge.CHECKPOINT, icebridge.FINISH])

    def test_the_checkpoint_waits_for_the_delay_from_the_settings(self):
        # Старт первой ноги — это задержка из настроек от начала забега,
        # а не срок минус время перемещения.
        task, bot = make_task()
        moment = {}

        def delays():
            # _delays зовётся первым делом в _run_course, до любого
            # ожидания: это и есть начало забега.
            moment["start"] = task._now[0]
            return 12.5, 3.0

        task._delays = delays
        walked = self._run(task, bot)

        self.assertAlmostEqual(walked[0][1] - moment["start"], 12.5, places=3)

    def test_the_finish_waits_for_the_delay_after_the_checkpoint(self):
        task, bot = make_task()
        task._delays = lambda: (5.0, 7.0)
        walked = self._run(task, bot)

        # Вторая нога стартует через задержку после прихода на чекпоинт.
        self.assertAlmostEqual(walked[1][1] - walked[0][1], 7.0, places=3)

    def test_zero_delays_go_straight_away(self):
        task, bot = make_task()
        task._delays = lambda: (0.0, 0.0)
        walked = self._run(task, bot)

        self.assertEqual(len(walked), 2)

    def test_a_win_is_counted(self):
        task, bot = make_task()
        self._run(task, bot)

        self.assertEqual(task.runs, 1)
        self.assertEqual(task.wins, 1)

    def test_the_arena_is_left_even_when_the_course_fails(self):
        task, bot = make_task()
        task._walk_to = lambda target, start_at, name="точки": False
        task._consume = lambda interface_id, data: None

        def send_json(interface_id, data, **kwargs):
            bot.session.json_calls.append((interface_id, dict(data)))
            if interface_id == icebridge.TABLET_INTERFACE:
                task._menu_ready = True
            elif interface_id == icebridge.MENU_INTERFACE:
                task._match_found = True
            return True

        def send_rpc_raw(rpc_id, payload=b"", name=""):
            bot.session.rpc_calls.append((rpc_id, bytes(payload)))
            if rpc_id == icebridge.TABLET_RPC:
                task._tablet_ready = True
            elif rpc_id == icebridge.GAME_RPC and bytes(payload) == icebridge.GAME_ENTER:
                bot.position = (-1159.49, 76.28, 1224.49)
            return True

        bot.session.send_json = send_json
        bot.session.send_rpc_raw = send_rpc_raw
        task._cycle()

        self.assertIn((357, icebridge.GAME_LEAVE), bot.session.rpc_calls)
        self.assertEqual(task.wins, 0)

    def test_cooldown_stops_the_press(self):
        task, bot = make_task()

        def send_json(interface_id, data, **kwargs):
            bot.session.json_calls.append((interface_id, dict(data)))
            if interface_id == icebridge.TABLET_INTERFACE:
                task._menu_ready = True
            elif interface_id == icebridge.MENU_INTERFACE:
                task._consume(13, {"i": "Игра Вам недоступна. Осталось: 0:30"})
            return True

        def send_rpc_raw(rpc_id, payload=b"", name=""):
            bot.session.rpc_calls.append((rpc_id, bytes(payload)))
            if rpc_id == icebridge.TABLET_RPC:
                task._tablet_ready = True
            return True

        bot.session.send_json = send_json
        bot.session.send_rpc_raw = send_rpc_raw

        self.assertFalse(task._press_play())
        # В игру не заходим, RPC входа не уходит.
        self.assertNotIn((357, icebridge.GAME_ENTER), bot.session.rpc_calls)


class WindowsOnTop(unittest.TestCase):
    """Окно лимита подарков закрывается, капча — нет."""

    def test_plain_window_is_closed(self):
        task, bot = make_task()
        task.on_dialog(5, 0, "Лимит подарков", "Вы получили максимум подарков сегодня", "Ок", "")

        bot.menu_answerer.answer.assert_called_once()
        kwargs = bot.menu_answerer.answer.call_args.kwargs
        self.assertEqual(kwargs["response"], 1)

    def test_captcha_is_left_alone(self):
        task, bot = make_task()
        task.on_dialog(5, 0, "Проверка", "Введите капчу", "Ок", "")

        bot.menu_answerer.answer.assert_not_called()

    def test_lists_are_not_touched(self):
        # style != 0 — список или ввод: у них кнопки значат выбор, а не «ок».
        task, bot = make_task()
        task.on_dialog(5, 2, "Лимит подарков", "текст", "Ок", "Отмена")

        bot.menu_answerer.answer.assert_not_called()

    def test_stopped_task_answers_nothing(self):
        task, bot = make_task()
        task.running = False
        task.on_dialog(5, 0, "Лимит подарков", "текст", "Ок", "")

        bot.menu_answerer.answer.assert_not_called()


class OnTheWire(unittest.TestCase):
    """Собранный пакет обязан читаться обратно теми же полями.

    Проверяем не константы, а весь путь: заголовок RPC (9 бит id, длина),
    JSON-интерфейс и разбор. Ошибка в битах заголовка даёт валидный пакет с
    чужим номером — сервер молчит, а в логе всё выглядит отправленным.
    """

    def test_tablet_rpc_round_trips(self):
        from samp.packets import PacketBuilder, RPCBuilder
        from samp.parsers import parse_packet

        packet = PacketBuilder.rpc(RPCBuilder.create(icebridge.TABLET_RPC, icebridge.TABLET_RPC_BODY))
        parsed = parse_packet(packet)

        self.assertEqual(parsed.get("rpc_id"), icebridge.TABLET_RPC)
        self.assertEqual(parsed.get("payload"), icebridge.TABLET_RPC_BODY)

    def test_game_gate_round_trips(self):
        from samp.packets import PacketBuilder, RPCBuilder
        from samp.parsers import parse_packet

        for body in (icebridge.GAME_ENTER, icebridge.GAME_LEAVE):
            packet = PacketBuilder.rpc(RPCBuilder.create(icebridge.GAME_RPC, body))
            parsed = parse_packet(packet)
            self.assertEqual(parsed.get("rpc_id"), icebridge.GAME_RPC)
            self.assertEqual(parsed.get("payload"), body)

    def test_interface_payloads_round_trip(self):
        from samp.interfaces import build_json_packet
        from samp.parsers import parse_packet

        pairs = (
            (icebridge.TABLET_INTERFACE, icebridge.TABLET_SECTION),
            (icebridge.MENU_INTERFACE, icebridge.PLAY_PRESS),
            (icebridge.REWARD_INTERFACE, icebridge.REWARD_CLOSE),
        )
        for interface_id, data in pairs:
            parsed = parse_packet(build_json_packet(interface_id, data))
            self.assertEqual(parsed.get("interface_id"), interface_id)
            self.assertEqual(parsed.get("json"), data)



class LoopPauses(unittest.TestCase):
    """Пауза между попытками зависит от того, был ли забег на самом деле."""

    def _run_once(self, cycle):
        task, bot = make_task()
        bot.position = (846.16, 795.21, 13.43)  # в мире: спавн пройден
        task._sleep = lambda seconds: True       # пауза после спавна не наша
        task._cycle = cycle
        waited = []
        task._stop_event = mock.Mock()
        task._stop_event.is_set.return_value = False

        def stop_after_first_pause(seconds):
            waited.append(seconds)
            return True

        task._stop_event.wait.side_effect = stop_after_first_pause
        task._run_loop()
        return waited

    def test_nothing_played_means_a_short_retry(self):
        waited = self._run_once(lambda: None)

        self.assertEqual(waited[0], icebridge.RETRY_PAUSE)
        self.assertLess(waited[0], icebridge.COOLDOWN)

    def test_a_played_run_waits_the_full_cooldown(self):
        task, bot = make_task()
        bot.position = (846.16, 795.21, 13.43)
        task._sleep = lambda seconds: True
        waited = []
        task._stop_event = mock.Mock()
        task._stop_event.is_set.return_value = False
        task._stop_event.wait.side_effect = lambda s: (waited.append(s), True)[1]
        task._cycle = lambda: setattr(task, "runs", task.runs + 1)

        task._run_loop()

        self.assertEqual(waited[0], icebridge.COOLDOWN)

    def test_the_server_number_wins(self):
        task, bot = make_task()
        bot.position = (846.16, 795.21, 13.43)
        task._sleep = lambda seconds: True
        waited = []
        task._stop_event = mock.Mock()
        task._stop_event.is_set.return_value = False
        task._stop_event.wait.side_effect = lambda s: (waited.append(s), True)[1]

        def cycle():
            task._cooldown_left = 42.0

        task._cycle = cycle
        task._run_loop()

        self.assertEqual(waited[0], 42.0)



class SpawnGate(unittest.TestCase):
    """Задача поднимается на коннекте, а играть должна после спавна."""

    def test_auth_zone_is_not_the_world(self):
        task, bot = make_task()
        bot.position = (0.0, 0.0, 0.0)
        self.assertFalse(task._in_world())

    def test_arena_is_not_the_world(self):
        # Мост висит в небе: in_sky считает его небом, и это правильно —
        # открывать планшет оттуда нельзя.
        task, bot = make_task()
        bot.position = (-1159.5, 11.9, 1224.5)
        self.assertFalse(task._in_world())

    def test_lobby_is_the_world(self):
        task, bot = make_task()
        bot.position = (846.16, 795.21, 13.43)
        self.assertTrue(task._in_world())

    def test_cycle_does_not_start_before_spawn(self):
        # Три минуты ждать спавн в тесте нечем: срок сжат до нуля, и
        # проверяется главное — цикл не пошёл и в игру не полез.
        task, bot = make_task()
        bot.position = (0.0, 0.0, 0.0)
        task.SPAWN_TIMEOUT = 0.0
        task._cycle = mock.Mock()
        task._stop_event = mock.Mock()
        task._stop_event.is_set.return_value = False
        task._stop_event.wait.side_effect = lambda s: True

        task._run_loop()

        task._cycle.assert_not_called()

    def test_cycle_starts_after_spawn(self):
        task, bot = make_task()
        bot.position = (846.16, 795.21, 13.43)
        task._sleep = lambda seconds: True
        task._cycle = mock.Mock()
        task._stop_event = mock.Mock()
        task._stop_event.is_set.return_value = False
        task._stop_event.wait.side_effect = lambda s: True

        task._run_loop()

        task._cycle.assert_called_once()

    def test_settle_happens_once_per_cycle(self):
        task, bot = make_task()
        bot.position = (846.16, 795.21, 13.43)
        slept = []
        task._sleep = lambda seconds: (slept.append(seconds), True)[1]
        task._cycle = mock.Mock()
        task._stop_event = mock.Mock()
        task._stop_event.is_set.return_value = False
        task._stop_event.wait.side_effect = lambda s: True

        task._run_loop()

        self.assertEqual(slept[0], icebridge.SPAWN_SETTLE)



class EntryFromSecondCapture(unittest.TestCase):
    """Сверка с записью 18:08 — там нажатия видны по отдельности.

    Аккаунт третьего уровня на 80.66.82.124: планшет открылся, меню пришло,
    но забег не начался — сервер ответил «Нужен 4 уровень». Заодно видно,
    что в меню жмут дважды и что окно надо закрывать.
    """

    def test_mode_press_comes_before_play(self):
        self.assertEqual(icebridge.MODE_PRESS, {"b": 4, "t": 5})
        self.assertEqual(icebridge.PLAY_PRESS, {"b": 4, "id": 2, "t": 5})

    def test_notice_close_matches_the_capture(self):
        self.assertEqual(
            icebridge.NOTICE_CLOSE, {"c": 13, "t": 1, "s": -1, "b": 0}
        )

    def test_menu_close(self):
        self.assertEqual(icebridge.MENU_CLOSE, {"c": 1})

    def test_blocked_menu_has_no_play_press(self):
        task, bot = make_task()
        task._consume(30, {"a": 0, "bc": 0, "d": 0, "do": 0, "i": 1, "lc": 0, "o": 1})

        self.assertTrue(task._menu_ready)
        self.assertTrue(task._menu_blocked)

    def test_open_menu_is_not_blocked(self):
        # В рабочей записи 15:46 ключа i нет вовсе.
        task, bot = make_task()
        task._consume(30, {"a": 0, "bc": 172, "d": 2, "do": 300, "lc": 1000, "ln": 1, "o": 1})

        self.assertFalse(task._menu_blocked)

    def test_level_notice_is_read(self):
        task, bot = make_task()
        task._consume(13, {"o": 1, "t": 2, "i": "Нужен 4 уровень", "d": 4})

        self.assertEqual(task._level_needed, 4)
        self.assertEqual(task._cooldown_left, 0.0)

    def test_notice_is_closed_with_the_client_payload(self):
        task, bot = make_task()
        task._consume(13, {"o": 1, "t": 2, "i": "Нужен 4 уровень", "d": 4})

        self.assertIn((13, icebridge.NOTICE_CLOSE), bot.session.json_calls)

    def test_a_window_without_body_is_not_answered(self):
        # c=1 — это уже закрытие, отвечать на него нечем.
        task, bot = make_task()
        task._consume(13, {"o": 1, "c": 1})

        self.assertEqual(bot.session.json_calls, [])

    def test_blocked_section_closes_the_menu_and_stops(self):
        task, bot = make_task()

        def send_json(interface_id, data, **kwargs):
            bot.session.json_calls.append((interface_id, dict(data)))
            if interface_id == icebridge.TABLET_INTERFACE:
                task._consume(30, {"a": 0, "i": 1, "o": 1})
            return True

        bot.session.send_json = send_json
        task._tablet_ready = True

        self.assertFalse(task._choose_section())
        self.assertIn((30, icebridge.MENU_CLOSE), bot.session.json_calls)
        self.assertNotIn((30, icebridge.MODE_PRESS), bot.session.json_calls)

    def test_level_gives_a_long_pause_not_a_cooldown(self):
        task, bot = make_task()
        bot.position = (846.16, 795.21, 13.43)
        waited = []
        task._stop_event = mock.Mock()
        task._stop_event.is_set.return_value = False
        task._stop_event.wait.side_effect = lambda s: (waited.append(s), True)[1]

        def cycle():
            task._level_needed = 4

        task._cycle = cycle
        task._run_loop()

        self.assertEqual(waited[0], icebridge.LEVEL_PAUSE)

    def test_mode_is_selected_once_per_session(self):
        # В записи 15:46 второй заход обошёлся без нажатия вкладки.
        task, bot = make_task()
        task._match_found = True

        task._press_play()
        first = [call for call in bot.session.json_calls if call[1] == icebridge.MODE_PRESS]
        bot.session.json_calls.clear()
        task._press_play()
        second = [call for call in bot.session.json_calls if call[1] == icebridge.MODE_PRESS]

        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])

    def test_a_failed_search_selects_the_mode_again(self):
        task, bot = make_task()
        task._match_found = False
        task.MATCH_TIMEOUT = 0.0

        task._press_play()
        self.assertFalse(task._mode_selected)

    def test_presses_are_two_seconds_apart(self):
        task, bot = make_task()
        slept = []
        task._sleep = lambda seconds: (slept.append(seconds), True)[1]
        task._searching = False
        task._match_found = True

        task._press_play()

        self.assertEqual(slept, [icebridge.PRESS_GAP])



class TabletRetries(unittest.TestCase):
    """Планшет открывается не с первого раза, и повтор не должен его закрыть."""

    def test_settle_happens_after_open(self):
        task, bot = make_task()
        slept = []
        task._sleep = lambda seconds: (slept.append(seconds), True)[1]
        task._tablet_ready = True

        self.assertTrue(task._open_tablet())
        self.assertEqual(slept, [icebridge.TABLET_SETTLE])

    def test_a_failed_open_closes_the_tablet_before_retrying(self):
        # rpc 413 по открытому планшету — переключатель: повтор без
        # закрытия просто выключил бы его.
        task, bot = make_task()
        task.TABLE_TIMEOUT = 0.0
        task.TABLET_ATTEMPTS = 2

        opened = []

        def rpc(rpc_id, payload=b"", name=""):
            opened.append(rpc_id)
            return True

        bot.session.send_rpc_raw = rpc
        task._open_tablet()

        self.assertEqual(opened, [413, 413])
        self.assertIn((113, {"c": 1}), bot.session.json_calls)

    def test_each_attempt_has_its_own_log_line(self):
        task, bot = make_task()
        task.TABLE_TIMEOUT = 0.0
        task.TABLET_ATTEMPTS = 2
        task._tablet_ready = False

        task._open_tablet()

        attempts = [line for line in bot.logs if "попытка" in line]
        self.assertEqual(len(attempts), 2)
        self.assertIn("попытка 1", attempts[0])
        self.assertIn("попытка 2", attempts[1])

    def test_the_failure_log_names_what_arrived(self):
        task, bot = make_task()
        task.TABLE_TIMEOUT = 0.0
        task._tablet_ready = False
        task._seen = [113, 13, 112]

        task._open_tablet()

        failure = [line for line in bot.logs if "не дождался" in line]
        self.assertTrue(failure)
        self.assertIn("113", failure[0])
        self.assertIn("112", failure[0])

    def test_seen_list_is_capped(self):
        task, bot = make_task()
        for interface_id in range(100, 130):
            task.on_receive_json(interface_id, {})

        self.assertEqual(len(task._seen), 12)
        self.assertEqual(task._seen[-1], 129)

    def test_a_failed_cycle_closes_the_tablet(self):
        task, bot = make_task()
        task._open_tablet = lambda: False

        task._cycle()

        self.assertIn((113, {"c": 1}), bot.session.json_calls)


    def test_our_json_payload_is_byte_identical_to_the_client(self):
        # Сверено с записью 15:46: клиент шлёт ровно эти байты.
        from samp.interfaces import build_json_packet

        self.assertEqual(
            build_json_packet(113, {"a": 24, "o": 1}).hex(),
            "1b71000e0000007b2261223a32342c226f223a317d",
        )
        self.assertEqual(
            build_json_packet(30, {"b": 4, "t": 5}).hex(),
            "1b1e000d0000007b2262223a342c2274223a357d",
        )
        self.assertEqual(
            build_json_packet(30, {"b": 4, "id": 2, "t": 5}).hex(),
            "1b1e00140000007b2262223a342c226964223a322c2274223a357d",
        )
        self.assertEqual(
            build_json_packet(128, {"c": 1}).hex(),
            "1b8000070000007b2263223a317d",
        )


    def test_section_press_is_retried_until_the_menu_answers(self):
        # В логе с живой игры после нажатия не пришло ничего: сервер
        # проглотил его молча. Значит жать надо ещё раз.
        task, bot = make_task()
        task.SECTION_ATTEMPTS = 3
        task._tablet_ready = True

        presses = []

        def send_json(interface_id, data, **kwargs):
            bot.session.json_calls.append((interface_id, dict(data)))
            if interface_id == icebridge.TABLET_INTERFACE and data == icebridge.TABLET_SECTION:
                presses.append(dict(data))
                if len(presses) == 3:
                    task._consume(30, {"a": 0, "o": 1})
            return True

        bot.session.send_json = send_json

        self.assertTrue(task._choose_section())
        self.assertEqual(len(presses), 3)

    def test_section_gives_up_after_the_last_attempt(self):
        task, bot = make_task()
        task.SECTION_ATTEMPTS = 2
        task.TABLE_TIMEOUT = 0.0
        task._tablet_ready = True

        self.assertFalse(task._choose_section())

    def test_the_tablet_payload_is_logged(self):
        # Без содержимого планшета нельзя понять, есть ли у аккаунта
        # раздел событий: в логе был только номер интерфейса.
        task, bot = make_task()
        task._consume(113, {"a": 1, "o": 1, "n": [{"id": 3}, {"id": 22}, {"id": 21}]})

        self.assertTrue(task._tablet_payload)
        logged = " ".join(bot.logs)
        self.assertIn("планшет:", logged)
        self.assertIn('"n"', logged)


class DeliveryParams(unittest.TestCase):
    """Надёжность доставки JSON-интерфейсов сверена с записями.

    Клиент шлёт их как RELIABLE (2), без канала: 21 из 21 в 15:46, 9 из 9
    в 19:29, 14 из 14 в 18:08. У нас было RELIABLE_ORDERED в канале 0 —
    общий ordered-поток, где разрыв держит пакет в буфере и сервер не
    доводит его до приложения.
    """

    def test_interface_sync_is_plain_reliable(self):
        from samp.constants import PacketReliability
        from samp.sender import get_delivery_params

        reliability, _, _ = get_delivery_params(packet_name="interface_sync")
        self.assertEqual(reliability, PacketReliability.RELIABLE)

    def test_interface_sync_is_not_ordered(self):
        from samp.constants import PacketReliability
        from samp.sender import get_delivery_params

        reliability, _, _ = get_delivery_params(packet_name="interface_sync")
        self.assertNotEqual(reliability, PacketReliability.RELIABLE_ORDERED)

    def test_interface_sync_uses_system_priority(self):
        # На MEDIUM сервер пакет получает, а обработчик его игнорирует.
        # Это записано в sender.py про авторизацию, и «Ледяные мосты»
        # встали ровно на этом: планшет открывался, нажатие пропадало.
        from samp.constants import PacketPriority
        from samp.sender import get_delivery_params

        _, priority, _ = get_delivery_params(packet_name="interface_sync")
        self.assertEqual(priority, PacketPriority.SYSTEM_PRIORITY)

    def test_every_working_interface_uses_the_same_mode(self):
        # Один и тот же режим у всех интерфейсов, которые обязаны
        # доходить до обработчика сервера.
        from samp.constants import PacketPriority, PacketReliability
        from samp.sender import PACKET_DELIVERY

        working = (
            "interface_spawn_select",
            "interface_auth_password",
            "interface_notification_response",
            "interface_close_reward",
            "interface_sync",
        )
        for name in working:
            reliability, priority, _ = PACKET_DELIVERY[name]
            self.assertEqual(reliability, PacketReliability.RELIABLE, name)
            self.assertEqual(priority, PacketPriority.SYSTEM_PRIORITY, name)

    def test_device_info_matches_the_same_rule(self):
        from samp.constants import PacketReliability
        from samp.sender import get_delivery_params

        reliability, _, _ = get_delivery_params(packet_name="interface_device_info")
        self.assertEqual(reliability, PacketReliability.RELIABLE)



class ProgressReports(unittest.TestCase):
    """Отчёты о прогрессе: без них забег не закрывается.

    Клиент не просто стоит на точке — пока идёт этап, он раз в полсекунды
    сообщает серверу, что он на этапе. Позиция на месте, а этап не закрыт:
    бот стоит на финише, игра идёт, награды нет. Именно это и было видно
    вживую.
    """

    def test_the_checkpoint_reports_at_the_capture_cadence(self):
        # 123.64 приход, дальше 314 f501 каждые 0.51 с — 30 штук за 15 с.
        task, bot = make_task()
        task._checkpoint_hold(15.0)

        reports = [call for call in bot.session.rpc_calls if call[0] == 314]
        self.assertGreaterEqual(len(reports), 29)
        self.assertLessEqual(len(reports), 31)
        self.assertEqual(reports[0][1], b"\xf5\x01")

    def test_the_finish_reports_at_the_capture_cadence(self):
        # 138.84 приход, дальше 436 01080000 каждые 0.31 с.
        task, bot = make_task()
        task.REWARD_TIMEOUT = 9.0
        task._await_reward()

        reports = [call for call in bot.session.rpc_calls if call[0] == 436]
        self.assertGreaterEqual(len(reports), 28)
        self.assertLessEqual(len(reports), 31)
        self.assertEqual(reports[0][1], b"\x01\x08\x00\x00")

    def test_the_first_checkpoint_report_goes_out_even_without_a_delay(self):
        # Без отчёта сервер не видит, что этап взят, поэтому он уходит
        # и при нулевой задержке.
        task, bot = make_task()
        task._checkpoint_hold(0.0)

        self.assertEqual([call[0] for call in bot.session.rpc_calls], [314])

    def test_the_first_finish_report_goes_out_before_the_reward_is_ready(self):
        task, bot = make_task()
        task._reward_ready = True
        self.assertTrue(task._await_reward())

        self.assertEqual([call[0] for call in bot.session.rpc_calls], [436])

    def test_reports_stop_when_the_reward_arrives(self):
        task, bot = make_task()
        task.REWARD_TIMEOUT = 60.0
        sent = []

        def send_rpc_raw(rpc_id, payload=b"", name=""):
            sent.append(rpc_id)
            if len(sent) == 5:
                task._reward_ready = True
            return True

        bot.session.send_rpc_raw = send_rpc_raw

        self.assertTrue(task._await_reward())
        self.assertEqual(len(sent), 5)

    def test_a_stopped_session_stops_the_reports(self):
        task, bot = make_task()
        task.REWARD_TIMEOUT = 60.0
        task.running = False

        self.assertFalse(task._await_reward())
        self.assertEqual(bot.session.rpc_calls, [])


class Registry(unittest.TestCase):
    def test_task_is_known_and_quiet(self):
        self.assertIn(icebridge.TASK_KEY, KNOWN_TASKS)
        self.assertIn(icebridge.TASK_KEY, QUIET_TASKS)


if __name__ == "__main__":
    unittest.main()
