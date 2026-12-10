"""Ферма целиком, офлайн: проверяем, что уходит правильный ответ на меню.

Меню фермы приходит SA-MP диалогом style=5 (TABLIST_HEADERS). В такой
раскладке первая строка info — заголовок колонок, и list_item её НЕ
считает. Раньше это не учитывалось, и жёсткий индекс уезжал не туда.
Поэтому пункт ищется по тексту, а тесты проверяют именно текст.
"""

import time
import unittest

from logic import farm as farm_mod
from samp.constants import RPC
from samp.packets import PacketBuilder


MAIN_MENU = (
    "{E0584B}BLACK RUSSIA {FFFFFF}| Основное меню",
    "{E0584B}номер\t{E0584B}наименование\t{E0584B}доступное действие\n"
    "{E0584B}#1\t{FFFFFF}Информация о работах\t{AFAFAF}нажмите чтобы посмотреть\n"
    "{E0584B}#2\t{FFFFFF}Статистика фермера\t{AFAFAF}нажмите чтобы посмотреть\n"
    "{E0584B}#3\t{FFFFFF}Начать / Закончить работу\t{AFAFAF}нажмите для взаимодействия\n"
    "{E0584B}#4\t{FFFFFF}Аренда квадроциклов\t{AFAFAF}нажмите для подробностей",
    "Выбрать",
    "Закрыть",
)

JOB_MENU = (
    "{E0584B}BLACK RUSSIA {FFFFFF}| Выбор работы",
    "{E0584B}номер\t{E0584B}работа\n"
    "{E0584B}#1\t{FFFFFF}Сборщик урожая\n"
    "{E0584B}#2\t{FFFFFF}Пчеловод\n",
    "Выбрать",
    "Назад",
)

# Меню в другом порядке: сервер может переставить пункты, и поиск по
# тексту должен это пережить.
JOB_MENU_SHUFFLED = (
    "{E0584B}BLACK RUSSIA {FFFFFF}| Выбор работы",
    "{E0584B}номер\t{E0584B}работа\n"
    "{E0584B}#1\t{FFFFFF}Пчеловод\n"
    "{E0584B}#2\t{FFFFFF}Сборщик урожая\n",
    "Выбрать",
    "Назад",
)


class FakeSession:
    def __init__(self):
        self.answers = []
        self.json_sent = []
        self.connected = True

    def send_dialog_response(self, dialog_id, response=1, list_item=0, text=""):
        self.answers.append(
            {"id": dialog_id, "response": response, "item": list_item, "text": text}
        )
        return True

    def send_json(self, interface_id, payload, packet_name=""):
        self.json_sent.append((interface_id, payload, packet_name))
        return True


class FakeApi:
    def __init__(self, pos):
        self.pos = pos

    def getbotposition(self):
        return self.pos


class FakeStream:
    def __init__(self, pickups=None):
        self.pickups = pickups or {}

    def get_all_pickups(self):
        return self.pickups


class FakeBot:
    def __init__(self, pos=(1641.672, 1297.149, 12.140), pickups=None):
        self.session = FakeSession()
        self.session.stream = FakeStream(pickups)
        self.api = FakeApi(pos)


def make_runner(bot, travelled=None, hired=True):
    moves = travelled if travelled is not None else []

    def travel(b, target):
        moves.append(target)
        b.api.pos = target

    def hired_check():
        return (True, 'тест: чат «Вы устроились»') if hired else (False, '')

    runner = farm_mod.FarmRunner(bot, travel=travel, log=lambda m: None,
                                 hired=hired_check)
    runner.arrive_radius = 50.0  # на тесте не гоняем телепорт по карте
    return runner, moves


def open_main_menu(runner):
    """Довести раннер до состояния, где меню уже пришло."""
    runner.start()
    runner.step()  # to_farm -> to_npc
    runner.step()  # to_npc -> wait_menu
    runner.on_dialog(0, 5, *MAIN_MENU)
    runner.step()  # wait_menu -> pick_start


class ParseListDialogTests(unittest.TestCase):
    def test_header_row_is_not_counted(self):
        items = farm_mod.parse_list_dialog(MAIN_MENU[1], 5)
        self.assertEqual(len(items), 4)
        self.assertIn("Начать / Закончить работу", items[2])

    def test_colors_stripped(self):
        items = farm_mod.parse_list_dialog(MAIN_MENU[1], 5)
        for item in items:
            self.assertNotIn("{", item)
            self.assertNotIn("}", item)

    def test_plain_list_keeps_first_row(self):
        # style=2 — обычный список, заголовка нет, терять первую строку нельзя
        items = farm_mod.parse_list_dialog("Первый\nВторой", 2)
        self.assertEqual(items, ["Первый", "Второй"])

    def test_find_item_by_text(self):
        items = farm_mod.parse_list_dialog(MAIN_MENU[1], 5)
        self.assertEqual(farm_mod.find_item(items, "Начать / Закончить"), 2)

    def test_find_item_not_fooled_by_info_entry(self):
        """«Информация о работах» не должна ловиться на подстроку «работ»."""
        items = farm_mod.parse_list_dialog(MAIN_MENU[1], 5)
        self.assertEqual(
            farm_mod.find_item(items, farm_mod.MENU_START_WORK, farm_mod.MENU_START_WORK_ALT),
            2,
        )


class FarmMenuFlowTests(unittest.TestCase):
    def test_start_moves_to_farm(self):
        bot = FakeBot(pos=(0.0, 0.0, 0.0))
        runner, moves = make_runner(bot)
        runner.start()
        self.assertEqual(runner.state, farm_mod.S_TO_FARM)
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_TO_NPC)
        self.assertEqual(moves[-1], farm_mod.FARM_LOCATION)

    def test_main_menu_answered_with_item_index_2(self):
        bot = FakeBot()
        runner, _ = make_runner(bot)
        open_main_menu(runner)
        self.assertEqual(runner.state, farm_mod.S_PICK_START)

        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_PICK_JOB)
        # Меню фермы отвечается интерфейсом 10, не диалогом.
        self.assertEqual(len(bot.session.json_sent), 1)
        payload = bot.session.json_sent[0][1]
        # Пункт #3 в списке с нуля — это индекс 2.
        self.assertEqual(payload["l"], 2)
        self.assertEqual(payload["i"], "#3")
        self.assertEqual(payload["r"], 1)
        self.assertEqual(bot.session.answers, [])

    def test_job_menu_picks_harvester(self):
        bot = FakeBot()
        runner, _ = make_runner(bot)
        open_main_menu(runner)
        runner.step()
        runner.on_dialog(0, 5, *JOB_MENU)
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_CAPTCHA)
        self.assertEqual(bot.session.json_sent[-1][1]["l"], 0)
        self.assertEqual(bot.session.json_sent[-1][1]["i"], "#1")

    def test_job_menu_picks_by_text_not_position(self):
        """Пункты переставили — выбор должен остаться верным."""
        bot = FakeBot()
        runner, _ = make_runner(bot)
        open_main_menu(runner)
        runner.step()
        runner.on_dialog(0, 5, *JOB_MENU_SHUFFLED)
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_CAPTCHA)
        # «Сборщик урожая» теперь второй строкой -> индекс 1
        self.assertEqual(bot.session.json_sent[-1][1]["l"], 1)

    def test_second_menu_survives_being_queued(self):
        """Два меню подряд не должны затирать друг друга."""
        bot = FakeBot()
        runner, _ = make_runner(bot)
        open_main_menu(runner)
        runner.on_dialog(0, 5, *JOB_MENU)  # пришло раньше, чем мы ответили
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_PICK_JOB)
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_CAPTCHA)

    def test_missing_job_menu_waits_first(self):
        bot = FakeBot()
        runner, _ = make_runner(bot)
        open_main_menu(runner)
        runner.step()
        state, _ = runner.step()
        # Сразу — ждём, сервер присылает второе меню с задержкой.
        self.assertEqual(state, farm_mod.S_PICK_JOB)

    def test_missing_job_menu_means_no_job_and_retries(self):
        """Нет второго меню и нет капчи — работу не начали, повторяем.

        Раньше бот верил, что работа начата, и уезжал на ферму без
        профессии: в логе оставалось «второго меню не было», а на деле
        он просто не нажал «Сборщик урожая».
        """
        bot = FakeBot()
        runner, _ = make_runner(bot)
        open_main_menu(runner)
        runner.step()
        runner._pick_job_at = time.time() - farm_mod.MENU_WAIT - 1
        state, note = runner.step()
        self.assertEqual(state, farm_mod.S_RETRY)
        self.assertIn('не начали', note)

    def test_start_work_row_is_pressed_when_text_differs(self):
        """Текст пункта не совпал — жмём третью строку первого меню."""
        bot = FakeBot()
        runner, _ = make_runner(bot)
        runner.start()
        runner.step()
        runner.step()
        runner.on_dialog(0, 5, "Основное меню", "Работы\nСтатистика\nТрудоустройство\nМагазин",
                         "Выбрать", "Закрыть")
        state, _ = runner.step()  # wait_menu -> pick_start
        self.assertEqual(state, farm_mod.S_PICK_START)
        state, _ = runner.step()  # pick_start -> pick_job
        self.assertEqual(state, farm_mod.S_PICK_JOB)
        self.assertEqual(bot.session.json_sent[-1][1]['l'], 2,
                         'должна уйти третья строка (индекс 2)')

    def test_harvester_row_is_pressed_when_text_differs(self):
        """Второе меню без знакомого текста — жмём первую строку."""
        bot = FakeBot()
        runner, _ = make_runner(bot)
        open_main_menu(runner)
        runner.step()
        runner.on_dialog(0, 3, "Выбор работы", "Вакансии\nФрукты\nОвощи", "Готово", "")
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_CAPTCHA)
        self.assertEqual(bot.session.json_sent[-1][1]['l'], 0,
                         'должна уйти первая строка (индекс 0)')

    def test_menu_text_ignores_spaces(self):
        """«Начать/Закончить» и «Начать / Закончить» — один и тот же пункт."""
        items = ["Статистика", "Начать/Закончить работу"]
        self.assertEqual(farm_mod.find_item(items, "Начать / Закончить"), 1)

    def test_captcha_without_job_menu_goes_to_captcha(self):
        bot = FakeBot()
        runner, _ = make_runner(bot)
        open_main_menu(runner)
        runner.step()
        runner.on_dialog(0, 3, "ПРОВЕРКА", "tdHx", "Готово", "")
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_CAPTCHA)

    def test_expired_menu_reopens_instead_of_failing(self):
        bot = FakeBot()
        runner, _ = make_runner(bot)
        open_main_menu(runner)
        runner.dialogs.clear()  # меню протухло
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_WAIT_MENU)
        self.assertNotEqual(state, farm_mod.S_FAILED)

    def test_pickup_opens_menu_with_alt(self):
        """Подбор пикапа без ALT меню не открывает."""
        keys_pressed = []

        class Api(FakeApi):
            def SetKey(self, keys=0):
                keys_pressed.append(keys)

        bot = FakeBot(pickups={2048: {"x": 1641.3, "y": 1296.9, "z": 12.1}})
        bot.api = Api((1641.672, 1297.149, 12.140))
        bot.api.SendPickup = lambda pid: None
        bot.api.pickup_interact = lambda pid: None
        runner, _ = make_runner(bot)
        runner.start()
        runner.step()  # to_farm -> to_npc
        runner.step()  # to_npc -> wait_menu
        runner.step()  # wait_menu -> подбор пикапа
        self.assertIn(1, keys_pressed, "ALT должен нажиматься вместе с подбором")
        self.assertIn(0, keys_pressed, "ALT должен отпускаться")

    def test_retry_goes_to_farm_point_then_back(self):
        """Повтор: отойти на ближайшую точку фермы и вернуться к пикапу.

        Сервер открывает меню на вход в пикап. Стоя на нём, повторный
        SendPickup ничего не даёт — нужен выход из радиуса и новый вход.
        """
        bot = FakeBot(pickups={2048: {"x": 1641.3, "y": 1296.9, "z": 12.1}})
        runner, moves = make_runner(bot)
        runner.arrive_radius = 5.0
        runner.start()
        runner.step()  # to_farm -> to_npc
        runner.step()  # to_npc -> wait_menu
        runner._retry_at = 0.0
        runner.state = farm_mod.S_RETRY
        state, note = runner.step()
        self.assertEqual(state, farm_mod.S_RESET)
        self.assertIn('отхожу', note)
        state, note = runner.step()
        self.assertEqual(state, farm_mod.S_TO_NPC)
        self.assertIn("точку фермы", note)
        self.assertAlmostEqual(moves[-1][0], farm_mod.FARM_LOCATION[0])
        self.assertAlmostEqual(moves[-1][1], farm_mod.FARM_LOCATION[1])
        state, note = runner.step()
        self.assertEqual(state, farm_mod.S_WAIT_MENU)

    def test_pickup_five_meters_away_is_approached_first(self):
        """Подбор с пяти метров меню не открывает — сначала подойти."""
        picked = []

        class Api(FakeApi):
            def __init__(self, pos):
                super().__init__(pos)
                self.moves = []
            def MoveToCoord(self, *args, **kwargs):
                self.moves.append(args)
                self.pos = tuple(float(v) for v in args[:3])

        bot = FakeBot(pickups={2048: {"x": 1646.0, "y": 1297.1, "z": 12.1}})
        bot.api = Api((1641.672, 1297.149, 12.140))
        runner, _ = make_runner(bot)
        runner.pickup = lambda b, pid: picked.append(pid) or True
        runner.start()
        runner.step()  # to_farm -> to_npc
        runner.step()  # to_npc -> wait_menu
        runner.step()  # видит пикап в 4.3 м -> идёт к нему
        self.assertEqual(picked, [], "подбирать с четырёх метров нельзя")
        self.assertTrue(bot.api.moves, "не пошёл к пикапу")
        self.assertAlmostEqual(bot.api.moves[-1][0], 1646.0)
        runner.step()  # подошёл вплотную -> подбор
        self.assertEqual(picked, [2048])

    def test_pickup_at_reach_is_taken_immediately(self):
        picked = []
        bot = FakeBot(pickups={2048: {"x": 1641.3, "y": 1296.9, "z": 12.1}})
        runner, _ = make_runner(bot)
        runner.pickup = lambda b, pid: picked.append(pid) or True
        runner.start()
        runner.step()
        runner.step()
        runner.step()
        self.assertEqual(picked, [2048])


class FarmCaptchaTests(unittest.TestCase):
    def _runner_at_captcha(self):
        bot = FakeBot()
        runner, _ = make_runner(bot)
        open_main_menu(runner)
        runner.step()
        runner.on_dialog(0, 5, *JOB_MENU)
        runner.step()  # -> captcha
        return bot, runner

    def test_default_chain_has_vision_solver(self):
        """Ферма больше не застревает на капче-картинке: в цепочке есть ИИ."""
        _, runner = self._runner_at_captcha()
        self.assertEqual([solver.name for solver in runner.captcha_chain.solvers],
                         ["packet_text", "openai_vision", "manual"])

    def test_dialog_image_url_goes_to_vision_solver(self):
        bot, runner = self._runner_at_captcha()
        seen = []

        class Solver:
            name = "vision"

            def solve(self, challenge):
                seen.append(challenge.kind)
                return "ab12"

        runner.captcha_chain = farm_mod.captcha_mod.SolverChain([Solver()])
        runner.on_dialog(0, 3, "ПРОВЕРКА",
                         "Введите текст с картинки: https://cdn.example/c.png",
                         "Готово", "")
        state, _ = runner.step()
        self.assertEqual(seen, [farm_mod.captcha_mod.KIND_IMAGE_URL])
        # После ответа на капчу сначала подтверждение устройства, потом работа.
        self.assertEqual(state, farm_mod.S_HIRE)
        self.assertEqual(bot.session.answers[-1]["text"], "ab12")
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_TO_WORK)

    def test_captcha_with_text_is_solved_from_packet(self):
        bot, runner = self._runner_at_captcha()
        runner.on_dialog(0, 3, "ПРОВЕРКА", "tdHx", "Готово", "")
        state, note = runner.step()
        self.assertEqual(state, farm_mod.S_HIRE)
        self.assertEqual(bot.session.answers[-1]["text"], "tdHx")
        self.assertIn("tdHx", note)
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_TO_WORK)

    def test_captcha_challenge_is_reset_between_cycles(self):
        """На втором круге не должен уходить код с прошлого."""
        bot, runner = self._runner_at_captcha()
        runner.on_dialog(0, 3, "ПРОВЕРКА", "tdHx", "Готово", "")
        runner.step()
        self.assertIsNone(runner.challenge)
        # Новый круг: сервер снова открыл проверку
        runner.state = farm_mod.S_CAPTCHA
        runner.on_dialog(0, 3, "ПРОВЕРКА", "Qw9Z", "Готово", "")
        runner.step()
        self.assertEqual(bot.session.answers[-1]["text"], "Qw9Z")

    def test_captcha_without_text_retries_not_dies(self):
        bot, runner = self._runner_at_captcha()
        runner.on_dialog(0, 3, "ПРОВЕРКА", "Введите текст с картинки", "Готово", "")
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_RETRY)

    def test_no_captcha_waits_for_window_then_waits_for_hire(self):
        """Капча приходит с задержкой — сразу уходить на работу нельзя."""
        bot, runner = self._runner_at_captcha()
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_CAPTCHA)
        runner._captcha_deadline = time.time() - 1
        state, _ = runner.step()
        # Капчи не было — но и работы тоже: ждём подтверждения устройства.
        self.assertEqual(state, farm_mod.S_HIRE)
        state, note = runner.step()
        self.assertEqual(state, farm_mod.S_TO_WORK)
        self.assertIn('устроился', note)

    def test_without_hire_confirmation_still_goes_to_trees(self):
        """Чата может не быть: доказательство живёт у дерева.

        Раньше бот в этом месте уходил в повтор и стоял у НПС вечно.
        Теперь он честно пишет, что чата нет, и идёт проверять по
        подсказке дерева.
        """
        bot = FakeBot()
        runner, moves = make_runner(bot, hired=False)
        runner.start()
        runner.step()  # to_farm -> to_npc
        runner.step()  # to_npc -> wait_menu
        runner.state = farm_mod.S_HIRE
        runner._hire_at = time.time() - farm_mod.HIRE_WAIT - 1
        state, note = runner.step()
        self.assertEqual(state, farm_mod.S_TO_WORK)
        self.assertIn('чата об устройстве нет', note)
        state, _ = runner.step()
        self.assertIn(moves[-1], farm_mod.TREE_POINTS)

    def test_hire_confirmation_comes_from_chat(self):
        """Чат «Вы устроились» — доказательство, и он попадает в лог."""
        from logic.farm_task import FarmTask
        logs = []

        class Bot:
            api = None
            session = None
            def add_log(self, message):
                logs.append(message)

        task = FarmTask.__new__(FarmTask)
        import threading
        task._lock = threading.RLock()
        task.running = True
        task.bot = Bot()
        task._hired_at = 0.0
        task._hire_text = ''
        task.on_chat_message('{FFFFFF}Вы устроились на работу сборщиком урожая')
        self.assertTrue(task._hired_at)
        self.assertTrue(any('Устроился' in line for line in logs))

    def test_hire_marker_ignores_other_chat(self):
        from logic.farm_task import FarmTask
        import threading

        class Bot:
            api = None
            session = None
            def add_log(self, message):
                pass

        task = FarmTask.__new__(FarmTask)
        task._lock = threading.RLock()
        task.running = True
        task.bot = Bot()
        task._hired_at = 0.0
        task._hire_text = ''
        task.on_chat_message('Просто болтовня в общем чате')
        self.assertFalse(task._hired_at)


class TreeHopTests(unittest.TestCase):
    """Точки яблонь сняты с записи 10.12; дерево уходит на восстановление."""

    def test_tree_points_match_the_recording(self):
        self.assertEqual(farm_mod.FARM_WORK, (1218.98, 1259.06, 20.63))
        self.assertEqual(len(farm_mod.TREE_POINTS), 3)
        # все три точки лежат вдоль линии деревьев y ~ 1259
        for _x, y, _z in farm_mod.TREE_POINTS:
            self.assertAlmostEqual(y, 1259.3, delta=0.5)

    def test_to_work_goes_to_a_tree_not_to_old_point(self):
        bot = FakeBot()
        runner, moves = make_runner(bot)
        runner.start()
        runner.state = farm_mod.S_TO_WORK
        runner.step()
        self.assertIn(moves[-1], farm_mod.TREE_POINTS)

    def test_idle_tree_is_replaced_by_neighbour(self):
        bot = FakeBot()
        runner, moves = make_runner(bot)
        runner.state = farm_mod.S_MINIGAME
        runner.on_minigame = lambda r: False
        runner.minigame_started_at = time.time() - farm_mod.TREE_DWELL - 5
        runner.last_tree_move_at = time.time() - farm_mod.TREE_DWELL - 1
        runner.tree_index = 0
        state, note = runner.step()
        self.assertEqual(state, farm_mod.S_MINIGAME)
        self.assertIn('яблон', note)
        self.assertIn(moves[-1], farm_mod.TREE_POINTS)
        self.assertNotEqual(moves[-1], farm_mod.TREE_POINTS[0])

    def test_no_work_proof_at_trees_returns_to_npc(self):
        bot = FakeBot()
        runner, _ = make_runner(bot, hired=False)
        runner.state = farm_mod.S_MINIGAME
        runner.on_minigame = lambda r: False
        runner.minigame_started_at = time.time() - farm_mod.WORK_PROOF_WAIT - 1
        state, note = runner.step()
        self.assertEqual(state, farm_mod.S_RETRY)
        self.assertIn('работы нет', note)

    def test_work_proof_at_trees_keeps_collecting(self):
        bot = FakeBot()
        runner, _ = make_runner(bot, hired=True)
        runner.state = farm_mod.S_MINIGAME
        runner.on_minigame = lambda r: False
        runner.minigame_started_at = time.time() - farm_mod.WORK_PROOF_WAIT - 1
        runner.note_apple()
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_MINIGAME)

    def test_fresh_apple_keeps_bot_on_the_tree(self):
        bot = FakeBot()
        runner, moves = make_runner(bot)
        runner.state = farm_mod.S_MINIGAME
        runner.on_minigame = lambda r: False
        runner.minigame_started_at = time.time() - 60
        runner.note_apple()
        state, _ = runner.step()
        self.assertEqual(moves, [])

    def test_tree_tooltip_proves_the_job_started(self):
        """«Дерево с яблоками» на экране бывает только во время работы."""
        import threading
        from logic.farm_task import FarmTask

        class Bot:
            api = None
            session = None
            def add_log(self, message):
                pass

        task = FarmTask.__new__(FarmTask)
        task._lock = threading.RLock()
        task.running = True
        task.bot = Bot()
        task._hired_at = 0.0
        task._hire_text = ''
        task.runner = type('R', (), {'state': farm_mod.S_TO_WORK})()
        tooltip = ('{24ff53}Дерево с яблоками\n\n{FFFFFF}До восстановления '
                   'урожая: 14 сек.').encode('utf-8')
        task.on_receive_rpc(176, tooltip)
        self.assertTrue(task._hired_at)


class SecondCaptchaTests(unittest.TestCase):
    """После первой капчи может прийти вторая — проверяем всегда."""

    def test_second_captcha_after_answer_is_answered_too(self):
        bot = FakeBot()
        runner, _ = make_runner(bot)
        runner.start()
        runner.step()
        runner.step()
        open_main_menu(runner)
        runner.step()
        runner.on_dialog(0, 5, *JOB_MENU)
        runner.step()                 # ответ на меню -> капча
        runner.on_dialog(0, 3, "ПРОВЕРКА", "aa11", "Готово", "")
        state, _ = runner.step()      # первая капча
        self.assertEqual(state, farm_mod.S_HIRE)
        # Сервер прислал вторую проверку, пока ждали найм.
        runner.on_dialog(1, 3, "ПРОВЕРКА", "bb22", "Готово", "")
        state, note = runner.step()
        self.assertEqual(state, farm_mod.S_CAPTCHA)
        self.assertIn('вторая', note)
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_HIRE)
        self.assertEqual(bot.session.answers[-1]["text"], "bb22")
        self.assertEqual(runner.captchas_solved, 2)

    def test_captcha_during_work_returns_to_work(self):
        bot = FakeBot()
        runner, _ = make_runner(bot)
        runner.state = farm_mod.S_MINIGAME
        runner.minigame_started_at = time.time()
        runner.on_minigame = lambda r: False
        runner.on_captcha_json({'o': 1, 'u': 'https://cdn.example/x.png'})
        self.assertEqual(runner.state, farm_mod.S_CAPTCHA)
        self.assertEqual(runner._after_captcha, farm_mod.S_MINIGAME)
        runner._captcha_deadline = time.time() - 1
        from logic.captcha import get_answerer
        answerer = get_answerer()
        saved = answerer.last
        answerer.last = {'sent': True, 'answer': 'cc33', 'at': time.time()}
        try:
            state, note = runner.step()
        finally:
            answerer.last = saved
        self.assertIn('возвращаюсь', note)
        self.assertEqual(state, farm_mod.S_MINIGAME)

    def test_answered_captcha_is_not_counted_twice(self):
        bot, runner = self._at_hire()
        runner._captcha_answered_at = time.time()
        self.assertFalse(runner._captcha_waiting())

    def test_old_dialog_after_answer_is_not_new_captcha(self):
        bot, runner = self._at_hire()
        runner.on_dialog(0, 3, "ПРОВЕРКА", "aa11", "Готово", "")
        runner._captcha_answered_at = time.time() + 1
        self.assertFalse(runner._captcha_waiting())

    def _at_hire(self):
        bot = FakeBot()
        runner, _ = make_runner(bot)
        runner.state = farm_mod.S_HIRE
        runner._hire_at = time.time()
        return bot, runner


class AnsweredCaptchaTests(unittest.TestCase):
    """Ответ ушёл — из ожидания выходим сразу, а не через 45 секунд."""

    def _runner(self):
        bot = FakeBot()
        runner, _ = make_runner(bot)
        open_main_menu(runner)
        runner.step()
        runner.on_dialog(0, 5, *JOB_MENU)
        runner.step()
        return bot, runner

    def _stub_answerer(self, answer='zz99'):
        from logic.captcha import get_answerer
        answerer = get_answerer()
        saved = answerer.last
        answerer.last = {'sent': True, 'answer': answer, 'at': time.time()}
        return answerer, saved

    def test_answer_sent_leaves_window_immediately(self):
        """Раньше проверка стояла после ожидания — 45 с впустую."""
        bot, runner = self._runner()
        runner.on_captcha_json({'o': 1, 'u': 'https://cdn.example/a.png'})
        self.assertEqual(runner.state, farm_mod.S_CAPTCHA)
        answerer, saved = self._stub_answerer()
        try:
            state, note = runner.step()
        finally:
            answerer.last = saved
        self.assertEqual(state, farm_mod.S_HIRE)
        self.assertIn('ответ капчи ушёл', note)
        self.assertEqual(runner.captchas_solved, 1)

    def test_waiting_only_while_no_answer(self):
        bot, runner = self._runner()
        runner.on_captcha_json({'o': 1, 'u': 'https://cdn.example/a.png'})
        state, note = runner.step()
        self.assertEqual(state, farm_mod.S_CAPTCHA)
        self.assertIn('решатель ещё не ответил', note)

    def test_server_close_packet_means_passed(self):
        """{"c": 1} от сервера — проверка закрыта, ждать нечего."""
        bot, runner = self._runner()
        runner.on_captcha_json({'c': 1})
        self.assertTrue(runner._captcha_closed)
        state, note = runner.step()
        self.assertEqual(state, farm_mod.S_HIRE)
        self.assertIn('сервер закрыл', note)

    def test_stale_answer_from_previous_captcha_is_ignored(self):
        bot, runner = self._runner()
        from logic.captcha import get_answerer
        answerer = get_answerer()
        saved = answerer.last
        answerer.last = {'sent': True, 'answer': 'old1',
                         'at': time.time() - 60}
        runner.on_captcha_json({'o': 1, 'u': 'https://cdn.example/b.png'})
        try:
            state, note = runner.step()
        finally:
            answerer.last = saved
        self.assertEqual(state, farm_mod.S_CAPTCHA, 'старый ответ не засчитываем')
        self.assertIn('не ответил', note)


class RecordedMenuAnswerTests(unittest.TestCase):
    """Ответы на меню сверены с живой записью 10.12 (ферма).

    В записи клиент отвечает интерфейсом 10, хотя меню пришли диалогами:
        {"r":1,"i":"#3","l":2}   — третья строка первого меню
        {"r":1,"i":"#1","l":0}   — первая строка второго меню
    """

    def test_dialog_menu_is_answered_over_interface_10(self):
        bot = FakeBot()
        runner, _ = make_runner(bot)
        open_main_menu(runner)
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_PICK_JOB)
        self.assertTrue(bot.session.json_sent, 'ответ должен уйти интерфейсом 10')
        self.assertEqual(bot.session.json_sent[-1][0], 10)
        self.assertEqual(bot.session.answers, [], 'диалогом меню фермы не отвечают')

    def test_answer_payload_matches_the_recording(self):
        bot = FakeBot()
        runner, _ = make_runner(bot)
        open_main_menu(runner)
        runner.step()
        self.assertEqual(bot.session.json_sent[-1][1], {"r": 1, "i": "#3", "l": 2})
        runner.on_dialog(0, 5, *JOB_MENU)
        runner.step()
        self.assertEqual(bot.session.json_sent[-1][1], {"r": 1, "i": "#1", "l": 0})

    def test_token_keeps_number_from_item_text(self):
        items = ["#7\tНачать / Закончить работу", "Ещё"]
        self.assertEqual(farm_mod.FarmRunner._menu_token(None, items, 0), "#7")

    def test_token_uses_item_id_when_present(self):
        items = [{"i": "42", "n": "Сборщик урожая"}]
        self.assertEqual(farm_mod.FarmRunner._menu_token(None, items, 0), "42")

    def test_token_falls_back_to_row_number(self):
        items = ["Информация", "Статистика", "Начать / Закончить работу"]
        self.assertEqual(farm_mod.FarmRunner._menu_token(None, items, 2), "#3")

    def test_captcha_wait_covers_human_latency(self):
        """В записи ответ пришёл через 15.4 с — окно не должно быть короче."""
        self.assertGreaterEqual(farm_mod.CAPTCHA_WAIT, 20.0)


class HireGateTests(unittest.TestCase):
    """Устройство подтверждается фактом, а не надеждой."""

    def test_captcha_from_interface_26_is_seen_by_farm(self):
        """Капча iid 26 больше не «не приходит»: ферма её видит."""
        bot, runner = self._runner_at_pick_job()
        runner.on_captcha_json({'o': 1, 'u': 'https://cdn.example/c.png'})
        self.assertEqual(runner.state, farm_mod.S_CAPTCHA)
        self.assertIn('капча', runner._hire_timeline())

    def test_captcha_without_check_word_is_still_captcha(self):
        """Заголовок не «ПРОВЕРКА» — всё равно разбираем как капчу."""
        bot, runner = self._runner_at_pick_job()
        runner.on_dialog(0, 3, "Проверка на робота", "tdHx", "Готово", "")
        runner.step()  # pick_job видит проверку -> captcha
        state, note = runner.step()
        self.assertEqual(state, farm_mod.S_HIRE)
        self.assertEqual(bot.session.answers[-1]["text"], "tdHx")

    def test_answered_interface_captcha_leads_to_hire_wait(self):
        """Ответ ушёл через общий решатель — ферма ждёт устройство, а не едет."""
        from logic.captcha import get_answerer
        bot, runner = self._runner_at_pick_job()
        runner.on_captcha_json({'o': 1, 'u': 'https://cdn.example/c.png'})
        runner._captcha_deadline = time.time() - 1
        answerer = get_answerer()
        saved = answerer.last
        answerer.last = {'sent': True, 'answer': 'aB29', 'at': time.time()}
        try:
            state, note = runner.step()
        finally:
            answerer.last = saved
        self.assertEqual(state, farm_mod.S_HIRE)
        self.assertIn('жду подтверждения', note)

    def _runner_at_pick_job(self):
        bot = FakeBot()
        runner, _ = make_runner(bot)
        open_main_menu(runner)
        runner.step()  # pick_start -> pick_job
        self.assertEqual(runner.state, farm_mod.S_PICK_JOB)
        return bot, runner


class ManualCaptchaWindowTests(unittest.TestCase):
    """Ожидание ответа человека не должно убивать капчу таймаутом."""

    def test_pending_manual_answer_extends_deadline(self):
        from unittest.mock import patch
        bot = FakeBot()
        runner, _ = make_runner(bot)
        open_main_menu(runner)
        runner.step()
        runner.on_captcha_json({'o': 1, 'u': 'https://cdn.example/c.png'})
        runner._captcha_deadline = time.time() - 1
        with patch.object(farm_mod.FarmRunner, '_manual_pending', return_value=True):
            state, note = runner.step()
        self.assertEqual(state, farm_mod.S_CAPTCHA)
        self.assertIn('Telegram', note)
        self.assertGreater(runner._captcha_deadline, time.time())


class FarmJsonMenuTests(unittest.TestCase):
    """Если сервер отдаст меню интерфейсом iid=10 — путь тоже должен жить."""

    def test_json_menu_is_answered_over_interface(self):
        bot = FakeBot()
        runner, _ = make_runner(bot)
        runner.start()
        runner.step()
        runner.step()
        runner.on_dialog_menu(
            ["Информация о работах", "Начать / Закончить работу"], False, {"o": 1}
        )
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_PICK_START)
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_PICK_JOB)
        self.assertEqual(bot.session.json_sent[-1][0], 10)
        payload = bot.session.json_sent[-1][1]
        # Формат эталона: {"r":1,"i":"<текст пункта>","l":<индекс>}.
        self.assertEqual(payload["r"], 1)
        self.assertEqual(payload["l"], 1)
        # Номер строки с решёткой, как в живой записи, а не текст пункта.
        self.assertEqual(payload["i"], "#2")

    def test_menu_from_other_interface_is_still_seen(self):
        """Меню фермы ловим и не на iid=10: сервер может сменить канал."""
        bot = FakeBot()
        runner, _ = make_runner(bot)
        runner.start()
        runner.step()
        runner.step()
        runner.on_dialog_menu(["Начать / Закончить работу"], False, {})
        state, _ = runner.step()
        self.assertEqual(state, farm_mod.S_PICK_START)

    def test_closed_json_menu_is_dropped(self):
        bot = FakeBot()
        runner, _ = make_runner(bot)
        runner.on_dialog_menu(["Начать / Закончить работу"], False, {})
        runner.on_dialog_menu([], True, {"c": 1})
        self.assertEqual(len(runner.menus), 0)


class FarmRpcTests(unittest.TestCase):
    def test_answer_uses_fixed_dialog_rpc(self):
        """Раньше ответ уходил как RPC 2 из-за id 514 — меню молчали."""
        packet = PacketBuilder.rpc_build("dialog_response", 0, 1, 2, "")
        self.assertEqual(packet[1], RPC.DIALOG_RESPONSE & 0xFF)
        self.assertEqual(RPC.DIALOG_RESPONSE, 406)


if __name__ == "__main__":
    unittest.main(verbosity=2)
