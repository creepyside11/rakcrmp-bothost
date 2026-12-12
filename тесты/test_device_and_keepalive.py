"""Отпечаток устройства, взгляд камеры и пустой пульс.

Числа взяты из записей PCAPdroid (сервер 80.66.82.124, 324 с):

    id 0x26  AIM_SYNC      258 раз, шаг 1.01 с, длина 32 байта
    id 0x01  пустое тело    46 раз, шаг 5.00 с
    iid 38 t=9              2 раза после ввода пароля

Проверяется не «код запускается», а совпадение с клиентом: длина пакета,
хвост, единичная длина вектора и связь поворота тела с направлением шага.
"""

from __future__ import annotations

import base64
import json
import math
import os
import tempfile
import unittest
import uuid
from unittest import mock

from logic import device_id, keepalive

# Настоящий отпечаток из записи 12.12 — эталон форматов.
CAPTURE_DEVICE = {
    "id": "fP_09VyjRXCRngG1_HN5pj",
    "firebase_app_instance_id": "940e293d316a7063b617655e1a5f9019",
    "appmetrica_device_id": "13963853393609422418",
    "adjust_id": "f961cd6ade41a3deaed47208218fe444",
    "android_id": "fffd489be26459c3",
    "ad_id": "600e4aa3-1b06-45cd-b156-32bb795f5e85",
}

# Первый пакет взгляда из записи: режим 15 (кинематик), камера в небе.
CAPTURE_AIM = bytes.fromhex(
    "0f6d6a2ebfb32b3b3f9323113dbcccb6c352d921450000c041000000003f1e"
)

class TempState(unittest.TestCase):
    """Отпечаток пишется в state_path — уводим его во временный каталог."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(
            device_id, "device_ids_path",
            return_value=os.path.join(self.tmp.name, "device_ids.json"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

class DeviceFormats(TempState):

    def test_new_device_matches_capture_formats(self):
        device = device_id.new_device()

        self.assertEqual(len(device["id"]), len(CAPTURE_DEVICE["id"]))
        self.assertEqual(len(device["firebase_app_instance_id"]), 32)
        self.assertEqual(len(device["adjust_id"]), 32)
        self.assertEqual(len(device["android_id"]), 16)

        raw = base64.urlsafe_b64decode(device["id"] + "==")
        self.assertEqual(len(raw), 16)

        self.assertTrue(device["appmetrica_device_id"].isdigit())
        self.assertIn(len(device["appmetrica_device_id"]), (19, 20))

        parsed = uuid.UUID(device["ad_id"])
        self.assertEqual(parsed.version, 4)

    def test_capture_device_passes_the_same_checks(self):
        # Эталон должен проходить ровно те же проверки, иначе тесты выше
        # ничего не доказывают про настоящий клиент.
        self.assertEqual(len(base64.urlsafe_b64decode(CAPTURE_DEVICE["id"] + "==")), 16)
        self.assertTrue(CAPTURE_DEVICE["appmetrica_device_id"].isdigit())
        self.assertEqual(uuid.UUID(CAPTURE_DEVICE["ad_id"]).version, 4)

    def test_fields_are_unique_per_device(self):
        first = device_id.new_device()
        second = device_id.new_device()
        for field in device_id.DEVICE_FIELDS:
            self.assertNotEqual(first[field], second[field], field)

class DevicePersistence(TempState):

    def test_same_account_keeps_the_same_device(self):
        key = device_id.device_key("blackrussia", "RED", "Cendy_Brohers")

        first = device_id.ensure_device(key)
        second = device_id.ensure_device(key)

        self.assertEqual(first, second)

    def test_different_accounts_get_different_devices(self):
        one = device_id.ensure_device(device_id.device_key("br", "RED", "Alpha"))
        two = device_id.ensure_device(device_id.device_key("br", "RED", "Beta"))

        self.assertNotEqual(one["android_id"], two["android_id"])

    def test_survives_bot_restart(self):
        key = device_id.device_key("br", "RED", "Alpha")
        device_id.ensure_device(key)

        # Перезапуск бота = модуль читает файл заново, кэша в памяти нет.
        with mock.patch.object(device_id, "_lock", device_id.threading.RLock()):
            again = device_id.ensure_device(key)

        self.assertIn(key, device_id.load_devices())
        self.assertEqual(again, device_id.load_devices()[key])

    def test_key_is_case_insensitive_on_nickname(self):
        self.assertEqual(
            device_id.device_key("br", "red", "Cendy"),
            device_id.device_key("br", "RED", "cendy"),
        )

    def test_broken_file_does_not_break_login(self):
        path = device_id.device_ids_path()
        with open(path, "w", encoding="utf-8") as f:
            f.write("{это не json")

        device = device_id.ensure_device("br|RED|Alpha")

        self.assertEqual(set(device), set(device_id.DEVICE_FIELDS))

    def test_incomplete_record_is_regenerated(self):
        key = "br|RED|Alpha"
        with open(device_id.device_ids_path(), "w", encoding="utf-8") as f:
            json.dump({key: {"id": "only-this"}}, f)

        device = device_id.ensure_device(key)

        self.assertEqual(set(device), set(device_id.DEVICE_FIELDS))

    def test_unwritable_file_still_returns_device(self):
        with mock.patch.object(device_id, "_write", side_effect=OSError("нет места")):
            device = device_id.ensure_device("br|RED|Alpha")

        self.assertEqual(set(device), set(device_id.DEVICE_FIELDS))

class DevicePayload(unittest.TestCase):

    def test_payload_has_type_nine_and_all_fields(self):
        payload = device_id.auth_payload(CAPTURE_DEVICE)

        self.assertEqual(payload["t"], 9)
        for field in device_id.DEVICE_FIELDS:
            self.assertEqual(payload[field], CAPTURE_DEVICE[field])

    def test_empty_device_gives_empty_payload(self):
        self.assertEqual(device_id.auth_payload({}), {})
        self.assertEqual(device_id.auth_payload(None), {})

    def test_values_are_strings_even_if_file_has_numbers(self):
        device = dict(CAPTURE_DEVICE)
        device["appmetrica_device_id"] = 13963853393609422418

        payload = device_id.auth_payload(device)

        self.assertIsInstance(payload["appmetrica_device_id"], str)

class AimPacket(unittest.TestCase):

    def test_length_matches_client(self):
        packet = keepalive.build_aim((0.0, 1.0, 0.0), (10.0, 20.0, 30.0))

        # У клиента ровно 32 байта: id + режим + два вектора + хвост.
        self.assertEqual(len(packet), 32)
        self.assertEqual(len(CAPTURE_AIM) + 1, 32)

    def test_header_and_tail_match_client(self):
        packet = keepalive.build_aim((0.0, 1.0, 0.0), (10.0, 20.0, 30.0))

        self.assertEqual(packet[0], 0x26)
        self.assertEqual(packet[1], keepalive.AIM_MODE_NORMAL)
        self.assertEqual(packet[-6:], CAPTURE_AIM[-6:])
        self.assertEqual(packet[-6:], bytes.fromhex("000000003f1e"))

    def test_direction_is_a_unit_vector(self):
        for yaw in (0.0, 45.0, 90.0, 180.0, 269.0, 359.9):
            direction = keepalive.direction_from_yaw(yaw)
            length = math.sqrt(sum(component * component for component in direction))
            self.assertAlmostEqual(length, 1.0, places=6)

    def test_forward_matches_the_movement_module(self):
        """Формула обязана совпадать с logic/movement.py.

        Там шаг считается как (-sin, +cos) от player.rotation. Другая
        формула развела бы камеру с направлением реального движения.
        """
        direction = keepalive.direction_from_yaw(269.0)

        self.assertAlmostEqual(direction[0], -math.sin(math.radians(269.0)), places=6)
        self.assertAlmostEqual(direction[1], math.cos(math.radians(269.0)), places=6)

    def test_never_moving_bot_has_a_direction(self):
        # Отрицание отрицания: стоящий бот, который ещё не двигался, всё
        # равно обязан получить нормальный единичный вектор.
        direction = keepalive.direction_from_yaw(0.0)
        self.assertAlmostEqual(direction[0], 0.0, places=6)
        self.assertAlmostEqual(direction[1], 1.0, places=6)

    def test_cinematic_mode_is_fifteen(self):
        packet = keepalive.build_aim(
            (0.0, 1.0, 0.0), (0.0, 0.0, 0.0), keepalive.AIM_MODE_CINEMATIC
        )

        self.assertEqual(packet[1], 15)

    def test_pulse_is_one_empty_byte(self):
        self.assertEqual(keepalive.build_pulse(), b"\x01")

    def test_rebuilds_a_real_client_packet_byte_for_byte(self):
        """Главная проверка: из чисел клиента получается его же пакет.

        Если формат разобран верно, сборка из тех же входных данных обязана
        дать ровно те же 32 байта. Здесь ловится любая ошибка в порядке
        полей, размере или хвосте.
        """
        import struct

        mode = CAPTURE_AIM[0]
        direction = struct.unpack_from("<3f", CAPTURE_AIM, 1)
        camera = struct.unpack_from("<3f", CAPTURE_AIM, 13)

        rebuilt = keepalive.build_aim(direction, camera, mode)

        # CAPTURE_AIM — тело без байта id, build_aim возвращает пакет целиком.
        self.assertEqual(rebuilt, b"\x26" + CAPTURE_AIM)

    def test_capture_direction_is_a_unit_vector(self):
        # Проверка, что распаковка не сдвинута: у клиента вектор единичный.
        import struct

        direction = struct.unpack_from("<3f", CAPTURE_AIM, 1)
        length = math.sqrt(sum(component * component for component in direction))
        self.assertAlmostEqual(length, 1.0, places=5)

    def test_capture_camera_is_in_the_sky(self):
        # Первый пакет сессии: камера кинематика висит на z ~ 2589, отдельно
        # от персонажа. Если поля перепутаны, здесь окажется не то число.
        import struct

        camera = struct.unpack_from("<3f", CAPTURE_AIM, 13)
        self.assertGreater(camera[1], 2000.0)


class FakeBot:
    def __init__(self, x=2711.5, y=-2302.25, z=18.0, rotation=269.0):
        self.x = x
        self.y = y
        self.z = z
        self.rotation = rotation
        self.velocity_x = 0.0
        self.velocity_y = 0.0

class FakePlayers:
    def __init__(self, bot):
        self.bot = bot

class FakeSender:
    def __init__(self):
        self.sent = []

    def send(self, payload, *, packet_name=None, rpc_name=None, event_name=None):
        self.sent.append((packet_name, payload))

class FakeSession:
    def __init__(self, bot=None):
        self.connected = True
        self.players = FakePlayers(bot if bot is not None else FakeBot())
        self._sender = FakeSender()
        self.cinematic_state = ""

class AimDirection(unittest.TestCase):

    def test_moving_bot_looks_where_it_goes(self):
        bot = FakeBot()
        bot.velocity_x = 3.0
        bot.velocity_y = -4.0

        direction = keepalive.aim_direction(bot)

        self.assertAlmostEqual(direction[0], 0.6, places=6)
        self.assertAlmostEqual(direction[1], -0.8, places=6)

    def test_standing_bot_looks_where_it_faces(self):
        bot = FakeBot(rotation=90.0)

        direction = keepalive.aim_direction(bot)

        self.assertAlmostEqual(direction[0], -1.0, places=6)
        self.assertAlmostEqual(direction[1], 0.0, places=6)

    def test_stopped_bot_keeps_the_last_movement_direction(self):
        # Камера не должна прыгать в сторону, когда бот встал.
        bot = FakeBot(rotation=0.0)
        fallback = (0.6, -0.8, 0.0)

        direction = keepalive.aim_direction(bot, fallback)

        self.assertEqual(direction, fallback)

    def test_keepalive_remembers_the_direction(self):
        session = FakeSession()
        clock = [1000.0]
        alive = keepalive.KeepAlive(session, clock=lambda: clock[0])
        alive.start()

        session.players.bot.velocity_x = 3.0
        session.players.bot.velocity_y = -4.0
        alive.tick()

        session.players.bot.velocity_x = 0.0
        session.players.bot.velocity_y = 0.0
        clock[0] += 1.0
        alive.tick()

        aims = [p for name, p in session._sender.sent if name == "aim_sync"]
        self.assertEqual(len(aims), 2)
        # Направление второго совпадает с первым — бот встал, взгляд нет.
        self.assertEqual(aims[0][2:14], aims[1][2:14])

    def test_zero_position_has_no_camera(self):
        self.assertFalse(keepalive.has_camera(FakeBot(x=0.0, y=0.0, z=0.0)))
        self.assertFalse(keepalive.has_camera(None))
        self.assertTrue(keepalive.has_camera(FakeBot()))

class KeepAliveTicking(unittest.TestCase):

    def _make(self):
        session = FakeSession()
        clock = [1000.0]
        alive = keepalive.KeepAlive(session, clock=lambda: clock[0])
        return session, clock, alive

    def test_does_nothing_before_start(self):
        session, clock, alive = self._make()

        alive.tick()

        self.assertEqual(session._sender.sent, [])

    def test_sends_aim_every_second(self):
        session, clock, alive = self._make()
        alive.start()

        for _ in range(5):
            alive.tick()
            clock[0] += 1.0

        aims = [p for name, p in session._sender.sent if name == "aim_sync"]
        self.assertEqual(len(aims), 5)

    def test_sends_pulse_every_five_seconds(self):
        session, clock, alive = self._make()
        alive.start()

        for _ in range(11):
            alive.tick()
            clock[0] += 1.0

        pulses = [p for name, p in session._sender.sent if name == "keepalive_pulse"]
        self.assertEqual(len(pulses), 3)

    def test_no_aim_before_spawn(self):
        session = FakeSession(FakeBot(x=0.0, y=0.0, z=0.0))
        clock = [1000.0]
        alive = keepalive.KeepAlive(session, clock=lambda: clock[0])
        alive.start()

        alive.tick()

        names = [name for name, _ in session._sender.sent]
        self.assertNotIn("aim_sync", names)
        # Пульс от позиции не зависит — он идёт всегда.
        self.assertIn("keepalive_pulse", names)

    def test_disconnected_session_sends_nothing(self):
        session, clock, alive = self._make()
        session.connected = False
        alive.start()

        alive.tick()

        self.assertEqual(session._sender.sent, [])

    def test_mode_is_normal_on_foot(self):
        # Кинематик бот закрывает сразу, поэтому режим всегда 4.
        session, clock, alive = self._make()
        alive.start()

        alive.tick()

        aim = [p for name, p in session._sender.sent if name == "aim_sync"][0]
        self.assertEqual(aim[1], keepalive.AIM_MODE_NORMAL)
        self.assertEqual(aim[1], 4)

    def test_long_stall_does_not_produce_a_burst(self):
        session, clock, alive = self._make()
        alive.start()

        # Поток простоял 10 секунд: догонять пачкой из десяти взглядов нельзя.
        clock[0] += 10.0
        alive.tick()
        alive.tick()

        aims = [p for name, p in session._sender.sent if name == "aim_sync"]
        self.assertEqual(len(aims), 1)

    def test_cadence_stays_even(self):
        session, clock, alive = self._make()
        alive.start()

        stamps = []
        # Пять секунд шагом 0.25 — ровно шесть отправок на 1000..1005.
        for _ in range(21):
            before = len(session._sender.sent)
            alive.tick()
            if len(session._sender.sent) > before:
                stamps.append(round(clock[0], 3))
            clock[0] += 0.25

        self.assertEqual(stamps, [1000.0, 1001.0, 1002.0, 1003.0, 1004.0, 1005.0])

class LoginSendsDevice(unittest.TestCase):
    """Отпечаток уходит сразу после подтверждения пароля, а не когда-нибудь."""

    def _registration(self, device):
        from logic.registration import AutoRegistration, RegistrationConfig

        sent = []

        class Session:
            connected = True
            device = None

            def send_json(self, interface_id, data, packet_name="interface_sync"):
                sent.append((int(interface_id), dict(data), packet_name))
                return True

            def _emit_callback(self, *args, **kwargs):
                pass

        # В теле класса замыкание не видно — ставим поле после объявления.
        Session.device = device
        config = RegistrationConfig(enabled=True, auto_login=True, password="55337q")
        return AutoRegistration(Session(), config), sent

    def _login(self, reg, sent):
        """Провести вход целиком: меню -> пароль -> подтверждение."""
        reg.handle({"interface_id": 38, "json": {"o": 1, "r": 1, "p": 0, "f": 0}})
        self.assertEqual(sent, [])

        reg.next_send = 0.0
        reg.tick()
        self.assertEqual(sent[-1][1]["t"], 6)

        reg.handle({"interface_id": 38, "json": {"t": 0}})

    def test_device_goes_out_after_password_ack(self):
        reg, sent = self._registration(dict(CAPTURE_DEVICE))

        self._login(reg, sent)

        reg.next_send = 0.0
        reg.tick()

        interface_id, data, packet_name = sent[-1]
        self.assertEqual(interface_id, 38)
        self.assertEqual(data["t"], 9)
        self.assertEqual(data["android_id"], CAPTURE_DEVICE["android_id"])
        self.assertEqual(packet_name, "interface_device_info")

    def test_device_never_precedes_the_password(self):
        reg, sent = self._registration(dict(CAPTURE_DEVICE))

        self._login(reg, sent)

        # После пароля и до подтверждения в очереди только сам пароль.
        self.assertEqual([data["t"] for _, data, _ in sent], [6])

    def test_no_device_no_packet(self):
        reg, sent = self._registration({})

        self._login(reg, sent)
        reg.next_send = 0.0
        reg.tick()

        self.assertEqual([data["t"] for _, data, _ in sent], [6])

class TraceStaysUseful(unittest.TestCase):
    """Взгляд и пульс не должны вытеснять из буфера меню и капчу."""

    def _fresh(self):
        from logic import packet_trace

        packet_trace._ring.clear()
        self.addCleanup(packet_trace._ring.clear)
        return packet_trace

    def test_aim_and_pulse_are_not_recorded(self):
        trace = self._fresh()
        session = mock.Mock()

        trace.record("out", session, keepalive.build_aim((0.0, 1.0, 0.0), (1.0, 2.0, 3.0)),
                     name="aim_sync")
        trace.record("out", session, keepalive.build_pulse(), name="keepalive_pulse")

        self.assertEqual(len(trace._ring), 0)

    def test_real_packets_still_reach_the_buffer(self):
        trace = self._fresh()
        session = mock.Mock()

        trace.record("out", session, b"\x0b\x06\x01\x02", name="interface_auth_password")

        self.assertEqual(len(trace._ring), 1)
        self.assertEqual(trace._ring[0]["label"], "interface_auth_password")

    def test_buffer_is_not_eaten_by_a_minute_of_aim(self):
        trace = self._fresh()
        session = mock.Mock()

        # Минута взгляда и пульса, плюс одно полезное событие.
        for _ in range(60):
            trace.record("out", session, keepalive.build_aim((0.0, 1.0, 0.0), (1.0, 2.0, 3.0)),
                         name="aim_sync")
        for _ in range(12):
            trace.record("out", session, keepalive.build_pulse(), name="keepalive_pulse")
        trace.record("out", session, b"\x0b\x06\x01\x02", name="interface_auth_password")

        self.assertEqual(len(trace._ring), 1)


class PortByteOrder(unittest.TestCase):

    def test_new_incoming_connection_uses_little_endian_port(self):
        from samp.packets import PacketBuilder

        payload = PacketBuilder.new_incoming_connection("80.66.82.124", 5125)

        # Клиент: id 14 | 50 42 52 7c | 05 14 | 00
        self.assertEqual(payload, bytes.fromhex("145042527c051400"))

    def test_second_server_from_capture(self):
        from samp.packets import PacketBuilder

        payload = PacketBuilder.new_incoming_connection("80.66.82.83", 5125)

        self.assertEqual(payload, bytes.fromhex("1450425253051400"))
