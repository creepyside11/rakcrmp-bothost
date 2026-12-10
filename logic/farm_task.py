"""Harvest task: server textdraw events, farm menus, checkpoints and one-hour limit."""
import math
import re
import threading
import time

from logic.bot_tasks import BaseTask
from logic.farm import (FarmRunner, FARM_WORK, HIRE_MARKERS, S_TO_WORK, S_MINIGAME,
                        S_TO_DROPOFF, S_HIRE, S_RETRY, S_IDLE)
from logic import immortal

_APPLE = b'gui:fruitpickerapple'
_PROGRESS = re.compile(rb'(\d+(?:[.,]\d+)?)_\s*/_\s*(\d+(?:[.,]\d+)?)')

# Подсказка яблони из живой записи 10.12: «Дерево с яблоками / До
# восстановления урожая: N сек. / Подойдите ближе чтобы собрать». Она есть
# только когда бот уже работает, поэтому это ещё одно доказательство
# устройства.
TREE_TEXT_MARKERS = ('Дерево с яблоками', 'восстановления урожая')
_TREE_TEXT_BYTES = tuple(marker.encode('utf-8') for marker in TREE_TEXT_MARKERS)
_COOLDOWN = re.compile(rb'(\d+)\s*\xd1\x81\xd0\xb5\xd0\xba')


class FarmTask(BaseTask):
    DURATION = 3600.0
    # Задача стартует на onconnect, то есть ещё до выбора вокзала. Раньше
    # MoveToCoord уходил в этот момент и пропадал вместе с телепортом на
    # спавн: бот стоял на вокзале, а задача ждала его на ферме 10 минут.
    # Теперь сначала ждём настоящий спавн, потом выдерживаем паузу.
    SPAWN_SETTLE = 30.0
    # Дольше трёх минут спавн не ждём: если сервер молчит, пробуем идти.
    SPAWN_TIMEOUT = 180.0
    # Нет прогресса столько секунд — команду движения повторяем.
    TRAVEL_STUCK = 12.0
    # Как часто писать в лог, где бот сейчас. Раньше в логе была одна
    # строка «телепорт на точку фермы» и дальше тишина: понять, идёт бот
    # или стоит, было нельзя.
    TRAVEL_LOG_EVERY = 5.0
    # Дальше этого расстояния идём delta-переходом, ближе — шагом.
    DELTA_MIN_DISTANCE = 40.0

    def __init__(self, bot_instance):
        super().__init__(bot_instance)
        self.name = 'Сборщик урожая'
        self.runner = FarmRunner(self.bot, travel=self._travel, log=self.bot.add_log,
                                 on_minigame=self._minigame, hired=self._hired)
        self._lock = threading.RLock()
        self._work_started = None
        self._checkpoint = None
        self._checkpoint_seq = 0
        self._last_checkpoint_seq = 0
        self._last_apple_at = 0.0
        self._last_move_at = 0.0
        self._apple_count = 0
        self._target_kg = 5.0
        self._timer = None
        # Подтверждение устройства: без него раннер не едет на точку сбора.
        self._hired_at = 0.0
        self._hire_text = ""

    def _position(self):
        try:
            return self.api.getbotposition()
        except Exception:
            return None

    def _wait_spawn_settle(self):
        """Дождаться спавна и выдержать паузу после него.

        Возвращает True, если спавн увидели. Позиция проверяется напрямую:
        spawned_at не сбрасывается при реконнекте и после переподключения
        указывал бы на прошлый заход.
        """
        from logic.spawn import is_spawned_position

        started = time.monotonic()
        seen_at = None
        while self.running and self.session.connected:
            if is_spawned_position(self._position()):
                if seen_at is None:
                    seen_at = time.monotonic()
                    self.bot.add_log(
                        f'[ФЕРМА] Спавн есть, стартую через {self.SPAWN_SETTLE:.0f} с')
                if time.monotonic() - seen_at >= self.SPAWN_SETTLE:
                    return True
            elif time.monotonic() - started > self.SPAWN_TIMEOUT:
                self.bot.add_log(
                    '[ФЕРМА] Спавн не подтвердился за 3 минуты, пробую идти')
                return False
            time.sleep(0.5)
        return False

    def _coords(self, pos=None):
        """Строка координат для лога: «1652.7, 1301.0, 12.1»."""
        pos = self._position() if pos is None else pos
        if not pos or len(pos) < 3:
            return 'координат нет'
        return f'{float(pos[0]):.1f}, {float(pos[1]):.1f}, {float(pos[2]):.1f}'

    def _travel_delta(self, target, distance, log):
        """Переход delta-методом. Возвращает True, если дошли.

        Тот же движок, что у качки и выхода с вокзала: пачка коротких
        прирощений по OnFootSync, шаг = скорость * интервал. На 1.2 км
        обычный MoveToCoord идёт минутами и молчит в логе, а delta идёт
        ровно и докладывает прогресс.
        """
        from logic.delta_teleport import DeltaTeleport, SAFE_SPEED, step_for_speed

        api = getattr(self.bot, 'api', None)
        session = self.session
        if api is None or not hasattr(api, '_delta_sync_sender'):
            return False

        log(f'[ФЕРМА] Иду delta-переходом: {distance:.0f} м, '
            f'{self._coords()} -> {target[0]:.1f}, {target[1]:.1f}, {target[2]:.1f}')

        started = time.monotonic()
        last_log = [started]

        def on_progress(info):
            now = time.monotonic()
            if now - last_log[0] < self.TRAVEL_LOG_EVERY:
                return
            last_log[0] = now
            elapsed = max(0.001, now - started)
            speed = info['travelled'] / elapsed
            log(f"[ФЕРМА] В пути (delta): {self._coords(info['position'])} · "
                f'осталось {info["remaining"]:.0f} м · {speed:.1f} м/с')

        engine = DeltaTeleport(
            session.players.bot,
            api._delta_sync_sender,
            step=step_for_speed(SAFE_SPEED, 0.02),
            interval=0.02,
            velocity_mode='consistent',
            jitter=0.12,
            settle_packets=1,
            abort_check=lambda: (not self.running) or (not session.connected),
            on_progress=on_progress,
        )
        was_enabled = bool(getattr(session.sync, 'enabled', False))
        if was_enabled:
            session.sync.stop()
        try:
            result = engine.run(tuple(float(v) for v in target))
        except Exception as exc:
            log(f'[ФЕРМА] delta-переход упал: {type(exc).__name__}: {exc}')
            return False
        finally:
            if was_enabled and session.connected:
                session.sync.start()

        status = result.get('status')
        if status in ('ok', 'already_there'):
            log(f"[ФЕРМА] На месте (delta): {self._coords()} · "
                f"{result.get('distance', 0):.0f} м за "
                f"{result.get('elapsed', 0):.0f} с")
            return True
        log(f"[ФЕРМА] delta не дошла ({status}/{result.get('reason')}), "
            f"осталось {self._distance_to(target):.0f} м — иду шагом")
        return False

    def _distance_to(self, target):
        pos = self._position()
        if not pos:
            return float('inf')
        try:
            return math.dist(pos, target)
        except Exception:
            return float('inf')

    def _travel(self, bot, target):
        target = tuple(float(v) for v in target)
        log = self.bot.add_log
        distance = self._distance_to(target)
        if distance <= 3.0:
            log(f'[ФЕРМА] Уже на точке {self._coords(target)}')
            return
        if distance >= self.DELTA_MIN_DISTANCE and self._travel_delta(target, distance, log):
            return

        movement_id = None
        started = time.monotonic()
        best = distance
        last_progress = started
        last_log = started
        log(f'[ФЕРМА] Иду шагом: {distance:.0f} м, '
            f'{self._coords()} -> {target[0]:.1f}, {target[1]:.1f}, {target[2]:.1f}')

        def restart_movement():
            nonlocal movement_id, last_progress
            if movement_id is not None:
                try:
                    self.api.StopMoveToCoord(movement_id, reason='farm_restart')
                except Exception:
                    pass
            movement_id = self.api.MoveToCoord(*target, mode='walk',
                                               completion_distance=2.0,
                                               stop_on_dialog=True)
            last_progress = time.monotonic()
            log(f'[ФЕРМА] Движение переотправлено, сейчас {self._coords()}')

        try:
            while self.running and self.session.connected:
                pos = self._position()
                if pos is None:
                    time.sleep(0.5)
                    continue
                distance = math.dist(pos, target)
                if distance <= 3.0:
                    log(f'[ФЕРМА] На месте (шаг): {self._coords()} · '
                        f'за {time.monotonic() - started:.0f} с')
                    return
                # Прошли хотя бы полметра — считаем, что движение живое.
                if distance < best - 0.5:
                    best = distance
                    last_progress = time.monotonic()
                now = time.monotonic()
                if now - last_log >= self.TRAVEL_LOG_EVERY:
                    last_log = now
                    log(f'[ФЕРМА] В пути (шаг): {self._coords()} · '
                        f'осталось {distance:.0f} м')
                if (movement_id is None
                        or now - last_progress > self.TRAVEL_STUCK):
                    # Телепорт на вокзал или сброс движения сервером
                    # оставляет нас стоять с живым id. Повторяем команду.
                    restart_movement()
                    best = distance
                if now - started > 600:
                    raise RuntimeError('не удалось добраться до точки за 10 минут')
                time.sleep(0.5)
            raise RuntimeError('задача остановлена или соединение разорвано')
        finally:
            if movement_id is not None:
                try:
                    self.api.StopMoveToCoord(movement_id, reason='farm_end')
                except Exception:
                    pass

    def stop(self):
        if not self.running:
            return
        self.running = False
        if self._timer is not None:
            self._timer.cancel()
        try:
            self.api.StopMoveToCoord(reason='farm_stopped')
        except Exception:
            pass
        self.runner.stop()
        immortal.stop(self.bot, log=self.bot.add_log)
        self.bot.add_log('[ФЕРМА] Задача остановлена')

    def _time_up(self):
        self.bot.add_log('[ФЕРМА] Час работы завершён')
        self.bot.default_task_name = 'stop'
        manager = getattr(self.bot, 'manager', None)
        if manager is not None:
            try:
                manager.save_accounts()
            except Exception as exc:
                self.bot.add_log(f'[ФЕРМА] Не удалось сохранить остановку: {exc}')
        self.stop()

    def on_dialog(self, dialog_id, style, title, info, button1='', button2=''):
        if self.running:
            self.runner.on_dialog(dialog_id, style, title, info, button1, button2)

    def on_receive_json(self, interface_id, data):
        if not self.running or not isinstance(data, dict):
            return
        if interface_id == 26:
            # Капча-картинка. Отвечает общий решатель, но ферма должна
            # знать, что проверка пришла — иначе уходила на точку сбора
            # без устройства.
            self.runner.on_captcha_json(data)
            return
        if interface_id == 31:
            # Мини-игра «Сборщик фруктов» — это и есть рабочая форма.
            self._mark_hired('открылась рабочая форма (iid 31)')
            return
        items = data.get('m') or []
        items = items if isinstance(items, list) else [items]
        if interface_id == 10:
            self.runner.on_dialog_menu(items, closed=data.get('c') == 1, payload=data)
            return

        # Меню фермы ждём на iid=10, но сервер может прислать его другим
        # интерфейсом. Если в пунктах есть работа/урожай — это точно наше
        # меню, отдаём раннеру и пишем, каким iid оно пришло.
        if not items or interface_id in (26, 31):
            return
        try:
            from logic.farm import item_text
            text = ' '.join(item_text(item).lower() for item in items)
        except Exception:
            return
        if 'работ' not in text and 'урожай' not in text:
            return
        self.bot.add_log(
            f'[ФЕРМА] меню пришло как iid={interface_id}: '
            f'{[item_text(item) for item in items][:6]}')
        self.runner.on_dialog_menu(items, closed=data.get('c') == 1, payload=data)

    def on_checkpoint(self, x, y, z, radius):
        if not self.running or self.runner.state not in (S_TO_WORK, S_MINIGAME, S_TO_DROPOFF):
            return
        try:
            point = (float(x), float(y), float(z))
            if math.dist(point, FARM_WORK) > 350:
                return
            with self._lock:
                self._checkpoint = point
                self._checkpoint_seq += 1
        except (ValueError, TypeError):
            return

    def on_receive_rpc(self, rpc_id, payload):
        if not self.running or self.runner.state not in (S_HIRE, S_TO_WORK, S_MINIGAME):
            return

        if any(marker in payload for marker in _TREE_TEXT_BYTES):
            self._mark_hired('подсказка яблони на экране (работа идёт)')
        if not isinstance(payload, (bytes, bytearray)):
            return
        payload = bytes(payload)
        # 349 sends all reserved names in advance; only 418 shows the live apple.
        if rpc_id == 418 and len(payload) >= 24 and payload.endswith(b'\x14\x00' + _APPLE):
            apple_id = int.from_bytes(payload[:2], 'little')
            if not 0x800 <= apple_id <= 0x80c:
                return
            try:
                self.api.SendRPC(437, apple_id.to_bytes(2, 'little'))
                with self._lock:
                    self._last_apple_at = time.monotonic()
                    self._apple_count += 1
                self._mark_hired('пришло яблоко с дерева (сбор идёт)')
                self.runner.note_apple()
                self.bot.add_log(f'[ФЕРМА] Яблоко {apple_id:#x}: отправлен сбор')
            except Exception as exc:
                self.bot.add_log(f'[ФЕРМА] Ошибка сбора яблока: {exc}')
        elif rpc_id == 349 and len(payload) >= 4:
            text_len = int.from_bytes(payload[2:4], 'little')
            if text_len != len(payload) - 4:
                return
            match = _PROGRESS.search(payload[4:])
            if match:
                try:
                    kg = float(match.group(1).replace(b',', b'.'))
                    target = float(match.group(2).replace(b',', b'.'))
                    if 0 <= kg <= target <= 100 and target > 0:
                        with self._lock:
                            self.runner.kg = kg
                            self._target_kg = target
                        # Эта же форма появляется только после устройства:
                        # до работы сервер её не шлёт.
                        self._mark_hired(f'рабочая форма {kg:g}/{target:g} кг')
                except ValueError:
                    pass

    def _hired(self):
        """Устроился ли бот. Возвращает (да/нет, чем подтверждено)."""
        with self._lock:
            if self._hired_at:
                return True, self._hire_text
        return False, ""

    def _mark_hired(self, text):
        with self._lock:
            if self._hired_at:
                return
            self._hired_at = time.time()
            self._hire_text = str(text)[:160]
        self.bot.add_log(f'[ФЕРМА] Устроился: {text}')

    def on_chat_message(self, message):
        """Устройство на работу сервер подтверждает сообщением в чат."""
        if not self.running:
            return
        text = re.sub(r'\{[0-9a-fA-F]{6}\}', '', str(message or ''))
        lowered = text.lower()
        for marker in HIRE_MARKERS:
            if marker in lowered:
                self._mark_hired(text.strip()[:160])
                return

    def _minigame(self, runner):
        with self._lock:
            kg, target = runner.kg, self._target_kg
            last_apple, checkpoint = self._last_apple_at, self._checkpoint
            seq = self._checkpoint_seq
        if kg >= target and last_apple and time.monotonic() - last_apple > 1.0:
            return True
        # When the current tree is finished the server points to the next one.
        if (checkpoint is not None and seq > self._last_checkpoint_seq
                and (not last_apple or time.monotonic() - last_apple > 1.5)
                and time.monotonic() - self._last_move_at > 2):
            self._last_checkpoint_seq = seq
            self._last_move_at = time.monotonic()
            self.bot.add_log('[ФЕРМА] Иду к отметке следующего дерева')
            self._travel(self.bot, checkpoint)
            runner.note_tree_move()
            runner.minigame_started_at = time.time()
        return False

    def _run_loop(self):
        try:
            immortal.enable(self.bot, log=self.bot.add_log)
            # Движение до спавна бессмысленно: сервер телепортирует бота на
            # вокзал и команда сбрасывается. Ждём спавн и 30 секунд тишины.
            if not self._wait_spawn_settle():
                if not self.running or not self.session.connected:
                    return
            self.runner.start()
            while self.running and self.session.connected:
                if self.runner.state in (S_TO_WORK, S_MINIGAME, S_TO_DROPOFF) and self._work_started is None:
                    self._work_started = time.monotonic()
                    self._timer = threading.Timer(self.DURATION, self._time_up)
                    self._timer.daemon = True
                    self._timer.start()
                    self.bot.add_log('[ФЕРМА] Смена началась: остановка через 1 час')
                previous = self.runner.state
                self.runner.step()
                if previous == S_TO_DROPOFF and self.runner.state == S_TO_WORK:
                    with self._lock:
                        self.runner.kg = 0.0
                        self._last_apple_at = 0.0
                        self._last_checkpoint_seq = self._checkpoint_seq
                time.sleep(0.25 if self.runner.state == S_MINIGAME else 0.8)
        except Exception as exc:
            self.bot.add_log(f'[ФЕРМА] Ошибка: {exc}')
        finally:
            self.stop()
