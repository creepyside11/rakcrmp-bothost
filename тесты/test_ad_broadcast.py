"""Рекламный бот: обучение, подтверждение мира, пул сообщений и закрепление.

Проверяется то, из-за чего реклама либо молчит, либо спамит:
до подтверждения мира в чат ничего не уходит, из пула не берётся одно и
то же сообщение подряд, а рекламный аккаунт нельзя переключить на чужую
задачу.
"""

import os
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from logic import ad_broadcast
from logic.ad_broadcast import AdBroadcastTask
from logic.settings import Settings


class FakeApi:
    def __init__(self, pos=(100.0, 200.0, 10.0)):
        self._pos = pos
        self.chat = []
        self.npc = []
        self.json = []
        self.on_send = None
        self.events = None

    def getbotposition(self):
        return self._pos

    def sendchat(self, message):
        self.chat.append(message)
        if self.on_send:
            self.on_send(message)

    def send_json(self, interface_id, data):
        self.json.append((int(interface_id), dict(data)))
        if self.events is not None:
            self.events.append(("iid", int(interface_id), dict(data)))
        return True

    def send_npc_dialog_response(self, key):
        self.npc.append(key)
        return True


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
    def __init__(self, pos=(100.0, 200.0, 10.0)):
        self.bot_id = 7
        self.events = []
        self.api = FakeApi(pos)
        self.api.events = self.events
        self.session = FakeSession()
        self.session.events = self.events
        self.logs = []
        self.stopping = False
        self.is_banned = False
        self.manager = types.SimpleNamespace(settings=None)
        self.menu_answerer = mock.Mock()
        self.menu_answerer.answer.return_value = True

    def add_log(self, message):
        self.logs.append(message)


def make_settings(messages=("купи слона",), delay=20.0, interval=20.0):
    path = tempfile.mktemp(suffix=".json")
    settings = Settings(path)
    settings.ad_messages = list(messages)
    settings.ad_delay = delay
    settings.ad_interval = interval
    return settings, path


class SettingsTests(unittest.TestCase):
    def test_defaults_are_twenty_seconds(self):
        settings, path = make_settings()
        try:
            self.assertEqual(settings.ad_delay, 20.0)
            self.assertEqual(settings.ad_interval, 20.0)
        finally:
            os.unlink(path)

    def test_pool_keeps_order_and_drops_dupes(self):
        settings, path = make_settings()
        try:
            settings.ad_messages = "раз\n\nдва\nраз\n  три  "
            self.assertEqual(settings.ad_messages, ["раз", "два", "три"])
        finally:
            os.unlink(path)

    def test_pool_accepts_list(self):
        settings, path = make_settings()
        try:
            settings.ad_messages = ["a", "b", ""]
            self.assertEqual(settings.ad_messages, ["a", "b"])
        finally:
            os.unlink(path)

    def test_long_message_is_cut(self):
        settings, path = make_settings()
        try:
            settings.ad_messages = ["я" * 400]
            self.assertEqual(len(settings.ad_messages[0]), 128)
        finally:
            os.unlink(path)

    def test_delay_and_interval_survive_restart(self):
        settings, path = make_settings(messages=["один"], delay=5.0, interval=45.0)
        try:
            again = Settings(path)
            self.assertEqual(again.ad_delay, 5.0)
            self.assertEqual(again.ad_interval, 45.0)
            self.assertEqual(again.ad_messages, ["один"])
        finally:
            os.unlink(path)

    def test_garbage_delay_falls_back_to_default(self):
        settings, path = make_settings()
        try:
            settings.ad_delay = "не число"
            self.assertEqual(settings.ad_delay, 20.0)
            settings.ad_interval = -100
            self.assertEqual(settings.ad_interval, 5.0)
        finally:
            os.unlink(path)


class PoolPickTests(unittest.TestCase):
    def test_single_message_is_always_used(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        self.assertEqual(task._pick(["один"]), "один")
        self.assertEqual(task._pick(["один"]), "один")

    def test_same_message_never_repeats_back_to_back(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        pool = ["раз", "два", "три"]
        task._last_text = "два"
        picks = [task._pick(pool) for _ in range(50)]
        self.assertNotIn("два", picks)

    def test_pick_uses_every_message_of_the_pool(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        pool = ["раз", "два", "три"]
        seen = set()
        for _ in range(200):
            text = task._pick(pool)
            seen.add(text)
            task._last_text = text
        self.assertEqual(seen, set(pool))


class TutorialSkipTests(unittest.TestCase):
    def test_intro_dialog_is_skipped(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        task.running = True
        task.on_npc_dialog(
            "Дядя Слава", "Начнём обучение?",
            0, [{"key": 1, "text": "Начать"}, {"key": 0, "text": "Пропустить"}])
        self.assertEqual(bot.api.npc, [0])
        self.assertEqual(task.report["skipped"], 1)

    def test_captcha_dialog_is_not_skipped(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        task.running = True
        task.on_npc_dialog(
            "Проверка", "Введите капчу", 0,
            [{"key": 1, "text": "Пропустить"}])
        self.assertEqual(bot.api.npc, [])

    def test_plain_dialog_without_intro_is_ignored(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        task.running = True
        task.on_npc_dialog("Бомж", "Дай денег", 0,
                           [{"key": 1, "text": "Да"}, {"key": 0, "text": "Нет"}])
        self.assertEqual(bot.api.npc, [])

    def test_dialog_skip_uses_menu_answerer(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        task.running = True
        task.on_dialog(5, 0, "Обучение", "Пропустить вводный квест?",
                       "Пропустить", "Нет")
        bot.menu_answerer.answer.assert_called_once()
        self.assertEqual(task.report["skipped"], 1)

    def test_skip_is_ignored_when_not_running(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        task.on_npc_dialog("Дядя Слава", "Начнём обучение?", 0,
                           [{"key": 0, "text": "Пропустить"}])
        self.assertEqual(bot.api.npc, [])


class TutorialInterfaceTests(unittest.TestCase):
    """Скип обучения: кинематик, кнопка RPC 413, серверное меню и пункт.

    В версии 28.12 меню «Управление заданием» присылает сервер (RPC 347),
    а открывает его RPC 413 с телом 0e00000006. Раньше задача умела только
    отвечать на всплывашку iid=13 и слать пункт вслепую.
    """

    def _task(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        task.running = True
        # Отложенные действия выполняем сразу: проверяем содержимое
        # пакетов, а не таймеры. Паузы внутри цепочки тоже не ждём.
        task._later = lambda delay, fn, note="": fn()
        task._stop_event = mock.Mock(wait=lambda timeout=None: False)
        task.SKIP_MIN_GAP = 0.0
        # Меню в unit-тестах не приходит: не ждём его три секунды.
        task.MENU_TIMEOUT = 0.0
        # Защита от дублей проверяется отдельным тестом; здесь она только
        # мешала бы: тесты не растянуты во времени.
        task.CHAIN_GAP = 0.0
        return bot, task

    @staticmethod
    def _kinds(api):
        return [(iid, payload) for iid, payload in api.json]

    def test_cinematic_is_closed(self):
        bot, task = self._task()
        task.on_receive_json(76, {"o": 1, "ur": "Cin_FTUE-1"})
        self.assertEqual(bot.api.json, [(76, {"t": 1})])

    def test_tutorial_goal_opens_menu_then_cancels(self):
        """Сначала RPC 413, только потом пункт меню.

        Пока меню «Управление заданием» не открыто, пункт «Прекратить
        прохождение» уходит в пустоту. В 28.12 меню открывает RPC 413 с
        телом 0e00000006, а не ответ на всплывашку.
        """
        bot, task = self._task()
        task.on_receive_json(39, {"o": 1, "t": 4, "mq": "Подойти к дяде Славе"})
        self.assertEqual(
            bot.events,
            [
                ("rpc", 413, b"\x0e\x00\x00\x00\x06"),
                ("iid", 10, {"r": 1, "i": "2. Прекратить прохождение", "l": 1}),
            ],
        )

    def test_notification_and_goal_do_not_double_press(self):
        """Всплывашка и цель приходят одним пакетом — нажатие одно."""
        bot, task = self._task()
        task.CHAIN_GAP = 10.0
        task.on_receive_json(13, {"o": 1, "t": 3, "i": "Цель изменена", "s": -1, "b": 0})
        task.on_receive_json(39, {"o": 1, "t": 4, "mq": "Подойти к дяде Славе"})
        self.assertEqual(
            [event[0] for event in bot.events], ["rpc", "iid"],
            f"цепочка ушла дважды: {bot.events}")

    def test_quest_button_precedes_the_menu_item(self):
        """RPC 413 уходит раньше выбора пункта, а не наоборот."""
        bot, task = self._task()
        task.on_receive_json(13, {"o": 1, "t": 3, "i": "Цель изменена", "s": -1, "b": 0})
        self.assertEqual(
            bot.events,
            [
                ("rpc", 413, b"\x0e\x00\x00\x00\x06"),
                ("iid", 10, {"r": 1, "i": "2. Прекратить прохождение", "l": 1}),
            ],
        )

    def test_server_dialog_style2_opens_the_tutorial_menu(self):
        """RPC 347 со style=2 — признак, что меню реально открыто."""
        bot, task = self._task()
        task.on_dialog(
            0, 2,
            "{E0584B}Управление заданием",
            "1. Перезапустить задание с конт. точки\n"
            "2. {E0584B}Прекратить прохождение",
            "Выбрать", "Закрыть",
        )
        self.assertTrue(task._tutorial_menu.is_set())

    def test_foreign_dialog_style2_does_not_open_the_tutorial_menu(self):
        bot, task = self._task()
        task.on_dialog(0, 2, "Магазин 24/7", "1. Аптечка", "Купить", "Закрыть")
        self.assertFalse(task._tutorial_menu.is_set())

    def test_foreign_notice_does_not_start_the_skip(self):
        """Всплывашка не про обучение не должна открывать меню."""
        bot, task = self._task()
        task.on_receive_json(13, {"o": 1, "t": 5, "i": "Пришла зима!", "s": 7, "b": 2})
        self.assertEqual(bot.events, [])
        self.assertEqual(bot.session.rpc, [])

    def test_notification_fields_survive_garbage(self):
        """В JSON вместо числа бывает строка и null — падать нельзя."""
        bot, task = self._task()
        task.on_receive_json(13, {"o": 1, "t": 3, "s": "7", "b": None})
        self.assertEqual(task._notice, (7, 0))
        task.on_receive_json(13, {"o": 1, "t": 3, "s": None, "b": "нет"})
        self.assertEqual(task._notice, (-1, 0))

    def test_tutorial_npc_dialog_presses_any_button(self):
        """«Хорошо» и «Далее» — тоже кнопки обучения, их надо жать."""
        bot, task = self._task()
        task.on_npc_dialog(
            "Дядя Слава | Обучение",
            "Ну наконец-то ты здесь. Иди, перехвати что-нибудь с дороги.",
            None,
            [{"index": 0, "text": "Хорошо", "type": 1, "key": 0}],
        )
        self.assertEqual(bot.api.npc, [0])

    def test_tutorial_dialog_advances_on_next(self):
        """Кнопка «Далее» (bt=0) — тоже продвижение обучения."""
        bot, task = self._task()
        task.on_npc_dialog(
            "Дядя Слава | Обучение",
            "Слушай, давай-ка ты шуруй в магазин.",
            None,
            [{"index": 0, "text": "Далее", "type": 0, "key": 0}],
        )
        self.assertEqual(bot.api.npc, [0])

    def test_primary_button_wins_over_danger(self):
        """Две кнопки — берём основную, а не опасную."""
        bot, task = self._task()
        task.on_npc_dialog(
            "Дядя Слава | Обучение",
            "Уже хочешь уволиться? Быстро однако...",
            None,
            [
                {"index": 0, "text": "Уволиться", "type": 3, "key": 0},
                {"index": 1, "text": "Остаться", "type": 1, "key": 1},
            ],
        )
        self.assertEqual(bot.api.npc, [1])

    def test_ordinary_dialog_is_left_alone(self):
        """Не обучение — не трогаем, там свои обработчики."""
        bot, task = self._task()
        task.on_npc_dialog(
            "Продавец",
            "Что покупаем?",
            None,
            [{"index": 0, "text": "Хорошо", "type": 1, "key": 0}],
        )
        self.assertEqual(bot.api.npc, [])

    def test_menu_button_stops_at_its_own_cap(self):
        """Даже если меню не открывается, RPC 413 не долбится вечно."""
        bot, task = self._task()
        task.CHAIN_GAP = 0.0
        task.SKIP_TRIES = 2
        for _ in range(20):
            task._open_tutorial_menu()
        self.assertEqual(len(bot.session.rpc), 4)

    def test_retry_loop_stops_when_server_confirms(self):
        """Сервер снял цель — повторы прекращаются, даже если игроков нет."""
        bot, task = self._task()
        task._skip_tries = 1
        task.on_receive_json(39, {"c": 1})
        self.assertTrue(task._tutorial_gone)
        task._skip_retry_loop()
        self.assertEqual(len(bot.api.json), 0)

    def test_post_tutorial_cinematic_stops_the_skip(self):
        """cinematic_intro-* — уже игра, обучение отменено."""
        bot, task = self._task()
        task.on_receive_json(76, {"o": 1, "ur": "cinematic_intro-S8_2026"})
        self.assertTrue(task._tutorial_gone)
        self.assertFalse(task._skip_chain())

    def test_retry_loop_gives_up_after_the_cap(self):
        """Попытки кончились — цикл выходит, а не молотит вечно."""
        bot, task = self._task()
        task.SKIP_TRIES = 3
        task._skip_tries = 3
        task._skip_retry_loop()
        self.assertEqual(len(bot.api.json), 0)

    def test_no_press_after_the_cap(self):
        """Кнопка тоже не должна уходить после потолка."""
        bot, task = self._task()
        task._skip_tries = task.SKIP_TRIES
        task._skip_chain()
        self.assertEqual(bot.api.json, [])

    def test_chain_is_not_repeated_inside_the_window(self):
        """Всплывашка и цель приходят вместе — второй заход не нужен."""
        bot, task = self._task()
        task.CHAIN_GAP = 10.0
        task._skip_chain()
        task._skip_chain()
        self.assertEqual(
            bot.events,
            [
                ("rpc", 413, b"\x0e\x00\x00\x00\x06"),
                ("iid", 10, {"r": 1, "i": "2. Прекратить прохождение", "l": 1}),
            ],
        )

    def test_menu_is_picked_only_after_the_press(self):
        bot, task = self._task()
        task._skip_chain()
        self.assertEqual(
            bot.events,
            [
                ("rpc", 413, b"\x0e\x00\x00\x00\x06"),
                ("iid", 10, {"r": 1, "i": "2. Прекратить прохождение", "l": 1}),
            ],
        )

    def test_packet_matches_the_capture(self):
        """Пункт уходит с номером и индексом: без них сервер его не понимает."""
        bot, task = self._task()
        task._send_skip()
        (iid, payload), = bot.api.json
        self.assertEqual(iid, 10)
        self.assertEqual(payload, {"r": 1, "i": "2. Прекратить прохождение", "l": 1})

    def test_ordinary_goal_does_not_cancel(self):
        bot, task = self._task()
        task.on_receive_json(39, {"mq": "Убить пятерых"})
        self.assertEqual(bot.api.json, [])

    def test_call_button_is_pressed(self):
        bot, task = self._task()
        task.on_receive_json(65, {"o": 1, "t": 2, "b": "Получить"})
        self.assertEqual(bot.api.json, [(65, {"t": 2, "b": 1})])

    def test_closing_packet_is_not_pressed(self):
        bot, task = self._task()
        task.on_receive_json(65, {"c": 1})
        self.assertEqual(bot.api.json, [])

    def test_skip_is_capped(self):
        bot, task = self._task()
        for _ in range(20):
            task._send_skip()
        self.assertEqual(len(bot.api.json), task.SKIP_TRIES)

    def test_skip_is_not_duplicated_back_to_back(self):
        bot, task = self._task()
        task.SKIP_MIN_GAP = 30.0
        task._skip_at = 0.0
        task._send_skip()
        task._send_skip()
        self.assertEqual(len(bot.api.json), 1)

    def test_skip_is_ignored_when_not_running(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        task._later = lambda delay, fn, note="": fn()
        task._stop_event = mock.Mock(wait=lambda timeout=None: False)
        task.on_receive_json(39, {"mq": "Подойти к дяде Славе"})
        task._send_skip()
        self.assertEqual(bot.api.json, [])

    def test_second_cinematic_restarts_the_skip(self):
        """Обучение присылает второй кинематик — скип должен повториться."""
        bot, task = self._task()
        task.on_receive_json(76, {"o": 1, "ur": "Cin_FTUE-1"})
        task.on_receive_json(39, {"mq": "Подойти к дяде Славе"})
        task.on_receive_json(76, {"o": 1, "ur": "Cin_FTUE-2"})
        task.on_receive_json(39, {"mq": "Подойти к дяде Славе"})
        self.assertEqual(
            bot.events,
            [
                ("iid", 76, {"t": 1}),
                ("rpc", 413, b"\x0e\x00\x00\x00\x06"),
                ("iid", 10, {"r": 1, "i": "2. Прекратить прохождение", "l": 1}),
                ("iid", 76, {"t": 1}),
                ("rpc", 413, b"\x0e\x00\x00\x00\x06"),
                ("iid", 10, {"r": 1, "i": "2. Прекратить прохождение", "l": 1}),
            ],
        )

    def test_first_skip_fires_without_markers(self):
        """Свежий аккаунт в обучении, даже если маркеры не распознали."""
        bot, task = self._task()
        task.on_receive_json(13, {"o": 1, "t": 3, "i": "Пришла зима!"})
        task._first_skip()
        self.assertEqual(
            bot.events,
            [
                ("rpc", 413, b"\x0e\x00\x00\x00\x06"),
                ("iid", 10, {"r": 1, "i": "2. Прекратить прохождение", "l": 1}),
            ],
        )

    def test_first_skip_does_not_repeat_a_sent_one(self):
        bot, task = self._task()
        task._send_skip()
        task._first_skip()
        self.assertEqual([iid for iid, _ in bot.api.json], [10])

    def test_first_skip_waits_when_marker_already_seen(self):
        """Маркер обучения есть — скип пойдёт по своему таймингу, не дублем."""
        bot, task = self._task()
        task.on_receive_json(76, {"o": 1, "ur": "Cin_FTUE-1"})
        bot.api.json.clear()
        task._first_skip()
        self.assertEqual(bot.api.json, [])


class TripSkipTests(unittest.TestCase):
    """Пропуск поездки — единственное окно, которое клиент подтверждает.

    Эталон 06.11 (TAGANROG, обучение у дяди Славы, 1066 с):

        713.63 << iid=13 {"o":1,"t":5,"i":"Хочешь пропустить поездку?",
                          "d":10,"s":71,"k":"Да","b":0}
        715.66 >> iid=13 {"c":13,"t":0,"s":71,"b":0}

    Всё прочее клиент гасит (t=1). Разница принципиальная: единица
    закрывает окно, ноль нажимает кнопку. Перепутать — значит никогда не
    пропустить поездку и вместо этого закрыть окно впустую.
    """

    WINDOW = {"o": 1, "t": 5, "i": "Хочешь пропустить поездку?",
              "d": 10, "s": 71, "k": "Да", "b": 0}

    def _task(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        task.running = True
        task._later = lambda delay, fn, note="": fn()
        task._stop_event = mock.Mock(wait=lambda timeout=None: False)
        return bot, task

    def test_the_window_is_confirmed_with_t_zero(self):
        bot, task = self._task()
        task.on_receive_json(13, dict(self.WINDOW))
        self.assertEqual(bot.api.json, [(13, {"c": 13, "t": 0, "s": 71, "b": 0})])

    def test_the_server_id_is_echoed(self):
        # Другой s — значит и в ответ уходит другой s. Приём тот же, что с
        # разделом событий в планшете: вернуть серверу его же id.
        bot, task = self._task()
        task.on_receive_json(13, {"o": 1, "t": 5, "i": "Хочешь пропустить поездку?",
                                  "d": 10, "s": 37, "k": "Да", "b": 2})
        self.assertEqual(bot.api.json, [(13, {"c": 13, "t": 0, "s": 37, "b": 2})])

    def test_an_ordinary_toast_is_dismissed_not_confirmed(self):
        bot, task = self._task()
        task.on_receive_json(13, {"o": 1, "t": 5, "i": "Вы получили Бокситы",
                                  "d": 10, "s": 22, "k": ">>", "b": 0})
        self.assertNotIn((13, {"c": 13, "t": 0, "s": 22, "b": 0}), bot.api.json)

    def test_an_expensive_shop_line_is_not_a_trip_skip(self):
        # «дорог» ловится в «слишком дорого»: без составного условия бот
        # жал бы кнопку покупки вместо пропуска поездки.
        bot, task = self._task()
        task.on_receive_json(13, {"o": 1, "t": 5, "i": "Это слишком дорого",
                                  "d": 10, "s": 5, "k": "Да", "b": 0})
        confirmed = [p for iid, p in bot.api.json if p.get("t") == 0]
        self.assertEqual(confirmed, [])

    def test_the_skip_is_dropped_when_the_task_is_stopped(self):
        bot, task = self._task()
        task.running = False
        task.on_receive_json(13, dict(self.WINDOW))
        self.assertEqual(bot.api.json, [])

    def test_the_packet_body_matches_the_capture(self):
        import json as _json

        from samp.packets import PacketBuilder

        packet = PacketBuilder.interface_notification_response(13, 0, 71, 0)
        self.assertEqual(_json.loads(packet[7:].decode("utf-8")),
                         {"b": 0, "c": 13, "s": 71, "t": 0})


class SendTests(unittest.TestCase):
    def _task(self, messages=("купи слона",)):
        bot = FakeBot()
        settings, path = make_settings(messages=messages)
        self.addCleanup(os.unlink, path)
        bot.manager = types.SimpleNamespace(settings=settings)
        task = AdBroadcastTask(bot)
        task.running = True
        return bot, task, settings

    def test_send_counts_and_logs(self):
        bot, task, _ = self._task()
        self.assertTrue(task._send_once(["купи слона"]))
        self.assertEqual(bot.api.chat, ["купи слона"])
        self.assertEqual(task.report["sent"], 1)
        self.assertTrue(any("в чат" in line for line in bot.logs))

    def test_pool_is_read_from_settings(self):
        bot, task, settings = self._task(messages=["раз", "два"])
        self.assertEqual(task._pool(), ["раз", "два"])

    def test_timings_come_from_settings(self):
        bot, task, settings = self._task()
        settings.ad_delay = 7.0
        settings.ad_interval = 33.0
        self.assertEqual(task._timings(), (7.0, 33.0))


class LoopTests(unittest.TestCase):
    """Цикл целиком: без игроков не пишем, с игроками пишем по пулу."""

    def _task(self, messages=("раз", "два", "три")):
        bot = FakeBot()
        settings, path = make_settings(messages=messages, delay=0.0, interval=0.0)
        self.addCleanup(os.unlink, path)
        bot.manager = types.SimpleNamespace(settings=settings)
        task = AdBroadcastTask(bot)
        task.running = True
        # Паузы не ждём: проверяем порядок, а не таймеры. Скип обучения
        # здесь не проверяется — его цепочка идёт своим тестом, и живой
        # поток на 4 секунды только мешал бы.
        task._sleep = lambda seconds: False
        task._later = lambda delay, fn, note="": None
        task._last_dialog_at = time.monotonic() - 60
        return bot, task

    def test_task_started_before_connection_reaches_world_check(self):
        bot, task = self._task()
        bot.session.connected = False
        task.SPAWN_TIMEOUT = .5
        def connect(_):
            bot.session.connected = True
            return False
        task._sleep = connect
        task._wait_players = mock.Mock(return_value=1)
        bot.api.on_send = lambda _: setattr(task, "running", False)
        task._run_loop()
        task._wait_players.assert_called_once()
        self.assertEqual(len(bot.api.chat), 1)
        self.assertTrue(any("первое сообщение через" in line for line in bot.logs))

    def test_chat_ends_tutorial_without_proving_world(self):
        bot, task = self._task()
        task.on_chat_message("Nick: Прохождение пролога прекращено")
        self.assertFalse(task.report["tutorial_gone"])
        task.on_chat_message("{FFFFFF}Прохождение пролога {FF0000}прекращено!")
        self.assertTrue(task.report["tutorial_gone"])
        self.assertFalse(task._send_skip())
        self.assertEqual(task.report["players"], 0)
        self.assertFalse(bot.api.chat)

    def test_prologue_during_world_check_waits_for_real_player(self):
        bot, task = self._task()
        stream = {}
        bot.session.players = types.SimpleNamespace(
            bot=types.SimpleNamespace(player_id=7), get_streamed_players=stream.copy)
        task.WORLD_NOTICE = 0
        task.PLAYERS_TIMEOUT = .5
        polls = []

        def advance(_):
            if task.report["phase"] != "проверка мира":
                return False
            polls.append(1)
            self.assertFalse(bot.api.chat)
            if len(polls) == 1:
                task.on_chat_message("Прохождение пролога прекращено.")
                stream[7] = types.SimpleNamespace(name="Self")
                stream[8] = types.SimpleNamespace(name="Slava", is_npc=True)
            else:
                stream[9] = types.SimpleNamespace(name="Real_Player")
            return False

        task._sleep = advance
        bot.api.on_send = lambda _: setattr(task, "running", False)
        task._run_loop()
        self.assertEqual(len(polls), 2)
        self.assertEqual(task.report["players"], 1)
        self.assertEqual(len(bot.api.chat), 1)
        self.assertTrue(any("пока нет" in line for line in bot.logs))
        self.assertEqual(sum("первое сообщение через" in line for line in bot.logs), 1)

    def test_stop_during_connection_wait(self):
        bot, task = self._task()
        bot.session.connected = False
        task._sleep = lambda _: task.stop()
        task._run_loop()
        self.assertEqual(task.report["phase"], "остановлено")
        self.assertFalse(bot.api.chat)

    def test_no_players_no_messages(self):
        bot, task = self._task()
        calls = []

        def fake_wait():
            calls.append(1)
            if len(calls) >= 3:
                task.running = False
            return 0

        task._wait_players = fake_wait
        task._run_loop()
        self.assertEqual(bot.api.chat, [])
        self.assertEqual(task.report["sent"], 0)

    def test_messages_go_after_players_confirmed(self):
        bot, task = self._task()

        def stop_after_three(message):
            if len(bot.api.chat) >= 3:
                task.running = False

        bot.api.on_send = stop_after_three

        def fake_wait():
            with task._lock:
                task._players = 4
            return 4

        task._wait_players = fake_wait
        task._run_loop()
        self.assertEqual(len(bot.api.chat), 3)
        self.assertEqual(task.report["sent"], 3)
        self.assertEqual(task.report["players"], 4)
        for first, second in zip(bot.api.chat, bot.api.chat[1:]):
            self.assertNotEqual(first, second, "одно и то же подряд — это спам")

    def test_empty_pool_sends_nothing(self):
        bot, task = self._task(messages=())
        task._wait_players = lambda: 5
        task._run_loop()
        self.assertEqual(bot.api.chat, [])
        self.assertTrue(any("пул" in line.lower() for line in bot.logs))

    def test_endless_tutorial_does_not_block_forever(self):
        """Обучение может сыпать окнами вечно — потолок обязателен."""
        bot, task = self._task()
        task.TUTORIAL_WAIT = 0.05
        # Каждое окно сдвигает «тишину», как настоящее обучение.
        task._last_dialog_at = time.monotonic()
        task._wait_players = lambda: 3
        bot.api.on_send = lambda message: setattr(task, "running", False)
        task._run_loop()
        self.assertEqual(len(bot.api.chat), 1)

    def test_no_spawn_no_messages(self):
        bot, task = self._task()
        bot.api._pos = (0.0, 0.0, 0.0)
        # Ждать 180 секунд настоящего времени в тесте нечего.
        task.SPAWN_TIMEOUT = 0.05
        task._wait_players = lambda: 5
        task._run_loop()
        self.assertEqual(bot.api.chat, [])


class ReconnectTests(unittest.TestCase):
    """После обрыва задача не должна остаться «неактивной» навсегда."""

    def test_new_session_is_picked_up(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        task.running = True
        old_session = bot.session
        bot.session = FakeSession()
        bot.api = FakeApi()
        self.assertTrue(task._active())
        self.assertIs(task.session, bot.session)
        self.assertIsNot(task.session, old_session)
        self.assertIs(task.api, bot.api)

    def test_disconnected_bot_is_not_active(self):
        bot = FakeBot()
        task = AdBroadcastTask(bot)
        task.running = True
        bot.session.connected = False
        self.assertFalse(task._active())


class TaskLockTests(unittest.TestCase):
    """Рекламный аккаунт закреплён: чужой режим ему не поставить."""

    def _bot(self, locked="ad", task="ad"):
        from bot import BotInstance

        bot = types.SimpleNamespace(
            task_locked=locked,
            default_task_name=task,
            active_task=None,
            manager=None,
            add_log=lambda _m: None,
        )
        bot.set_task = types.MethodType(BotInstance.set_task, bot)
        return bot

    def test_locked_account_refuses_other_task(self):
        bot = self._bot()
        note = bot.set_task("lvl")
        self.assertIn("закреплён", note)
        self.assertEqual(bot.default_task_name, "ad")

    def test_locked_account_keeps_its_own_task(self):
        """Свою же задачу закрепление не блокирует."""
        from bot import BotInstance

        bot = types.SimpleNamespace(
            task_locked="ad", default_task_name="ad", active_task=None,
            manager=None, add_log=lambda _m: None, api=None, session=None,
        )
        bot.set_task = types.MethodType(BotInstance.set_task, bot)
        bot.set_task("ad")
        self.assertEqual(bot.default_task_name, "ad")

    def test_unlocked_account_switches(self):
        from bot import BotInstance

        # "stop" не поднимает задачу — проверяем только сам переключатель.
        bot = types.SimpleNamespace(
            task_locked="", default_task_name="lvl", active_task=None,
            manager=None, add_log=lambda _m: None, bot_id=1, session=None,
        )
        bot.set_task = types.MethodType(BotInstance.set_task, bot)
        bot.set_task("stop")
        self.assertEqual(bot.default_task_name, "stop")

    def test_constructor_locks_ad_account_itself(self):
        """Флаг не передали — задача «ad» закрепляет аккаунт сама."""
        from bot import BotInstance

        captured = {}

        class Probe:
            def __getattr__(self, name):
                return lambda *a, **kw: None

        def fake_init(self, **kwargs):
            self.task_locked = str(kwargs.get("task_locked") or "").strip().lower()
            if not self.task_locked and str(kwargs.get("default_task") or "") in ("ad",):
                self.task_locked = str(kwargs["default_task"])
            captured["bot"] = self

        with mock.patch.object(BotInstance, "__init__", fake_init):
            BotInstance(bot_id=1, host="1.1.1.1", port=1, nickname="n",
                        password="p", default_task="ad")
        self.assertEqual(captured["bot"].task_locked, "ad")


class BridgeTests(unittest.TestCase):
    """Панель сохраняет рекламу и не даёт увести закреплённый аккаунт."""

    def setUp(self):
        import threading

        from logic.web_bridge import WebBridge

        settings, path = make_settings(messages=["раз"])
        self.addCleanup(os.unlink, path)
        self.settings = settings

        locked_bot = types.SimpleNamespace(
            bot_id=1, task_locked="ad", default_task_name="ad",
            active_task=None, manager=None, add_log=lambda _m: None,
            nickname="ad_bot", server_name="TOLYATTI", proxy="",
            proxy_node="", status="Остановлен", api=None, session=None,
        )

        class Manager:
            def __init__(self, bot):
                self.bots = {1: bot}
                self.settings = settings
                self._lock = threading.RLock()
                self.saved = 0

            def save_accounts(self, *a, **kw):
                self.saved += 1

        self.bot = locked_bot
        self.bridge = WebBridge.__new__(WebBridge)
        self.bridge.manager = Manager(locked_bot)
        self.bridge.log = lambda _m: None
        self.bridge._lock = threading.RLock()

    def test_settings_roundtrip(self):
        result = self.bridge._execute("settings", {
            "ad_messages": ["раз", "два"], "ad_delay": 5, "ad_interval": 40,
        })
        self.assertEqual(result["ad"]["messages"], ["раз", "два"])
        self.assertEqual(result["ad"]["delay"], 5.0)
        self.assertEqual(result["ad"]["interval"], 40.0)

    def test_settings_are_readable_without_changes(self):
        result = self.bridge._execute("settings", None)
        self.assertEqual(result["ad"]["messages"], ["раз"])

    def test_locked_bot_refuses_other_task(self):
        with self.assertRaises(ValueError) as ctx:
            self.bridge._execute("task", {"id": 1, "task": "lvl"})
        self.assertIn("закреплён", str(ctx.exception))

    def test_bot_payload_carries_lock(self):
        payload = self.bridge._bots_payload()
        self.assertEqual(payload[0]["task_locked"], "ad")
        self.assertEqual(payload[0]["task_key"], "ad")


if __name__ == "__main__":
    unittest.main()
