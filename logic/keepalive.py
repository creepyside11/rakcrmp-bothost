"""Пакеты, которые живой клиент шлёт постоянно, а мы не слали.

Разобрано по записи PCAPdroid (сервер 80.66.82.124, 324 секунды):

    id 0x26  AIM_SYNC        258 раз, шаг ровно 1.01 с
    id 0x01  пустое тело      46 раз, шаг 5.00 с

Без первого бот стоит с застывшим взглядом: тело повёрнуто туда, куда
попал при спавне, и не меняется никогда. Без второго между действиями
ботов наступает тишина — живой клиент раз в пять секунд подаёт признак
жизни.

AIM_SYNC (32 байта):

    0x26 | режим u8 | направление 3f | позиция камеры 3f | 00 00 00 00 3f 1e

Режим: 4 — обычный, 15 — кинематик. Направление — единичный вектор
(|v| = 1.000 во всех 258 замерах). Хвост из шести байт одинаков во всех
записях, поэтому отправляется константой.

Куда смотрит камера, выведено из данных. Проверено на записи: когда
клиент идёт, его вектор взгляда совпадает с направлением шага.

    137 пакетов взгляда в движении, ошибка против направления шага:
    медиана 3.8°, 87% меньше 15°, 96% меньше 45°

Поэтому направление берётся из скорости — это единственный источник,
который сервер может перепроверить по дельтам позиции, и он же самый
правдоподобный.

Из поворота тела направление НЕ выводится. Проверял: на 5505 замерах
формула (sin, -cos) от угла корпуса даёт медианную ошибку 46°, то есть
связи нет — в записи человек вёл камеру рукой, и она уходила от корпуса
на десятки градусов. Совпадение в отдельных кадрах было случайным.

Пока бот не сдвинулся ни разу, направления нет вовсе. Тогда берётся
поворот тела по правилу из logic/movement.py — вперёд это (-sin, +cos),
чтобы камера смотрела туда же, куда бот поедет, когда тронется.
"""

import math
import struct
import time

AIM_PACKET_ID = 0x26
PULSE_PACKET_ID = 0x01

# Режим 4 — обычная камера за спиной. 15 (кинематик) в записи встретился
# ровно один раз: самый первый пакет сессии, пока играет вступительная
# сцена и камера висит в небе отдельно от персонажа. Наши боты закрывают
# кинематик сразу (JSON.auto_close_cinematic), поэтому в этом состоянии не
# бывают и режим 15 слать не должны.
AIM_MODE_NORMAL = 4
AIM_MODE_CINEMATIC = 15

# Хвост одинаков во всех 258 пакетах записи: 000000003f1e.
AIM_TAIL = b"\x00\x00\x00\x00\x3f\x1e"

AIM_INTERVAL = 1.0
PULSE_INTERVAL = 5.0

# Ниже этой скорости бот считается стоящим: скорость на месте — это шум
# от коррекций позиции, и брать из неё направление нельзя, вектор будет
# дёргаться. Стоящий бот держит последнее направление шага.
MOVING_SPEED = 0.5


def _unit(dx: float, dy: float, dz: float = 0.0) -> tuple[float, float, float]:
    length = math.sqrt(dx * dx + dy * dy + dz * dz)
    if not math.isfinite(length) or length < 1e-6:
        return (0.0, 1.0, 0.0)
    return (dx / length, dy / length, dz / length)


def direction_from_yaw(yaw_degrees: float) -> tuple[float, float, float]:
    """Единичный вектор по повороту тела (градусы).

    Вперёд — (-sin, +cos), как в logic/movement.py: там шаг считается
    ровно этими выражениями от player.rotation. Другая формула развела бы
    камеру с направлением, в котором бот реально поедет.

    Используется только до первого движения: как только появляется
    скорость, направление берётся из неё.
    """
    if not math.isfinite(yaw_degrees):
        return (0.0, 1.0, 0.0)
    yaw = math.radians(yaw_degrees)
    return _unit(-math.sin(yaw), math.cos(yaw))


def movement_direction(bot):
    """Направление движения или None, если бот стоит."""
    vx = float(getattr(bot, "velocity_x", 0.0) or 0.0)
    vy = float(getattr(bot, "velocity_y", 0.0) or 0.0)
    if math.hypot(vx, vy) < MOVING_SPEED:
        return None
    return _unit(vx, vy)


def aim_direction(bot, fallback=None) -> tuple[float, float, float]:
    """Куда смотрит бот.

    Идёт — направление шага. Стоит — последнее направление шага: камера не
    должна прыгать на месте. Не двигался ни разу — поворот тела.
    """
    moving = movement_direction(bot)
    if moving is not None:
        return moving
    if fallback is not None:
        return fallback
    rotation = float(getattr(bot, "rotation", 0.0) or 0.0)
    return direction_from_yaw(rotation)


def build_aim(
    direction: tuple[float, float, float],
    camera: tuple[float, float, float],
    mode: int = AIM_MODE_NORMAL,
) -> bytes:
    """Собрать AIM_SYNC ровно того же размера, что у клиента (32 байта)."""
    return (
        bytes([AIM_PACKET_ID, int(mode) & 0xFF])
        + struct.pack("<3f", *direction)
        + struct.pack("<3f", *camera)
        + AIM_TAIL
    )


def build_pulse() -> bytes:
    """Пустой пакет 0x01 — признак жизни."""
    return bytes([PULSE_PACKET_ID])


def has_camera(bot) -> bool:
    """Есть ли у бота настоящая позиция.

    На (0, 0, 0) камеры нет: это станция до спавна или только что
    созданный объект. Отправлять оттуда взгляд с координатами нуля —
    ровно то, чего не делает ни один живой клиент.
    """
    if bot is None:
        return False
    for axis in ("x", "y", "z"):
        value = getattr(bot, axis, None)
        if value is None:
            return False
        try:
            if not math.isfinite(float(value)):
                return False
        except (TypeError, ValueError):
            return False
    return not (
        abs(float(bot.x)) < 1e-6
        and abs(float(bot.y)) < 1e-6
        and abs(float(bot.z)) < 1e-6
    )


class KeepAlive:
    """Взгляд раз в секунду и пустой пакет раз в пять.

    Тикается из того же места, что и синхронизация позиции, — но со своими
    сроками: синк идёт по сетке кадров, а эти два пакета по секундам.
    """

    def __init__(self, session, clock=time.monotonic):
        self.session = session
        self.clock = clock
        self.enabled = False
        self._next_aim = 0.0
        self._next_pulse = 0.0
        # Последнее направление шага: камера смотрит туда же, когда бот
        # остановился. None — бот ещё ни разу не двигался.
        self._last_direction = None
        self.aim_sent = 0
        self.pulse_sent = 0

    def start(self) -> None:
        self.enabled = True
        now = self.clock()
        self._next_aim = now
        self._next_pulse = now

    def stop(self) -> None:
        self.enabled = False

    def reset(self) -> None:
        self.enabled = False
        self._next_aim = 0.0
        self._next_pulse = 0.0

    @staticmethod
    def _advance(deadline: float, now: float, interval: float) -> float:
        """Следующий срок отправки.

        Обычно шаг ровный: deadline + interval. Но если поток простоял
        дольше одного интервала (сеть, пауза, тяжёлый пакет), догонять
        пачкой нельзя — сервер увидит три взгляда подряд с одним временем.
        В этом случае расписание переставляется на now + interval.
        """
        if now - deadline > interval:
            return now + interval
        return deadline + interval

    def tick(self) -> None:
        if not self.enabled or not getattr(self.session, "connected", False):
            return

        now = self.clock()

        if now >= self._next_aim:
            self.send_aim()
            self._next_aim = self._advance(self._next_aim, now, AIM_INTERVAL)

        if now >= self._next_pulse:
            self.send_pulse()
            self._next_pulse = self._advance(self._next_pulse, now, PULSE_INTERVAL)

    def send_aim(self) -> bool:
        bot = getattr(self.session.players, "bot", None)
        if not has_camera(bot):
            return False

        direction = aim_direction(bot, self._last_direction)
        if movement_direction(bot) is not None:
            self._last_direction = direction
        camera = (float(bot.x), float(bot.y), float(bot.z))

        self.session._sender.send(
            build_aim(direction, camera, AIM_MODE_NORMAL),
            packet_name="aim_sync",
        )
        self.aim_sent += 1
        return True

    def send_pulse(self) -> bool:
        self.session._sender.send(build_pulse(), packet_name="keepalive_pulse")
        self.pulse_sent += 1
        return True
