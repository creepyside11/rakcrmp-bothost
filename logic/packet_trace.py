"""Расшифрованный трафик BR: что ушло и что пришло.

Один кольцевой буфер на процесс. Пишется ровно в двух местах, где поток
пакетов проходит через одну точку:

* входящие — ``samp.packet_handler.SampPacketHandler._emit_receive_event``
  и ``_emit_receive_rpc_event`` (там уже есть разобранный rpc_id и payload);
* исходящие — ``samp.sender.PacketSender.send`` (через него уходит всё,
  включая ответы на меню и капчу из ``session.send_json``).

Зачем: в игре не видно, на каком шаге бот расходится с живым клиентом.
Капча приходит, ответ уходит, а работы нет — и понять, что сервер получил,
а что нет, можно только по пакетам. Панель и телеграм показывают этот же
буфер, поэтому картинка всегда одна.
"""

from __future__ import annotations

import json
import struct
import threading
import time
from collections import deque

# Хвост на 900 записей: хватает на весь цикл устройства (меню -> капча ->
# работа) и не жрёт память на длинной сессии.
MAX_ENTRIES = 900

_ring: deque = deque(maxlen=MAX_ENTRIES)
_lock = threading.RLock()

# Названия, которые встречались в записях фермы и шахты. Неизвестные
# показываются номером — по номеру видно, что прилетело что-то новое.
INTERFACE_NAMES = {
    10: "меню",
    24: "вход",
    26: "капча",
    30: "выбор",
    31: "мини-игра",
    38: "клиент",
    39: "задание",
    50: "таймер",
    65: "чекпоинт",
    100: "идентификатор",
    111: "кеш мира",
    117: "закрыть",
}

RPC_NAMES = {
    61: "диалог: показать",
    62: "диалог: ответ",
    93: "чат",
    349: "текстдрав",
    418: "яблоко",
}

_DIRECTIONS = {"in": "📥", "out": "📤"}

# Синхронизация позиции идёт 50 раз в секунду и вытеснила бы из буфера
# меню и капчу за пару секунд. Для разбора устройства она бесполезна,
# поэтому в трафик не пишется.
NOISE_PACKETS = frozenset({0x1C, 0x1D, 0x1E, 0x20, 0x26})

# Постоянный фон не по id, а по имени: взгляд раз в секунду и пустой пульс
# раз в пять секунд. Разбирать в них нечего, зато буфер на 900 записей они
# выедают целиком — при таком темпе полезная история кончается за
# пятнадцать минут, и в панели вместо меню с капчей остаётся один взгляд.
QUIET_NAMES = frozenset({"aim_sync", "keepalive_pulse"})


def _printable(body: bytes) -> str:
    """Текст из тела пакета: JSON как есть, иначе печатные куски."""
    text = body.decode("utf-8", "ignore")
    stripped = text.strip("\x00\r\n \t")
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            return json.dumps(json.loads(stripped), ensure_ascii=False)
        except Exception:
            return stripped
    printable = "".join(ch if ch.isprintable() else "." for ch in text)
    compact = " ".join(printable.split())
    # Бинарные RPC (позиция, текстдравы) в тексте нечитаемы: для них
    # полезнее hex, по нему видно состав пакета.
    letters = sum(1 for ch in compact if ch.isalnum() or ch in " .,:-_")
    if not compact or letters < len(compact) // 2:
        return "hex " + body[:80].hex()
    return compact


def _interface(body: bytes) -> tuple[int, str]:
    """Разобрать пакет интерфейса: [0x1b][iid u16][size u32][json]."""
    interface_id = struct.unpack_from("<H", body, 1)[0]
    size = struct.unpack_from("<I", body, 3)[0]
    payload = body[7:7 + size]
    return interface_id, _printable(payload)


def _rpc(body: bytes) -> tuple[int, str]:
    """Разобрать RPC: id в 9 битах после заголовка, дальше payload."""
    if len(body) < 2:
        return -1, ""
    rpc_id = body[0] | ((body[1] & 0x01) << 8)
    return rpc_id, _printable(body[2:])


def record(direction: str, session, body: bytes, *, name: str | None = None) -> None:
    """Положить пакет в буфер. Ошибки тут никого не должны ронять."""
    try:
        if not body:
            return
        packet_id = body[0]
        if packet_id in NOISE_PACKETS or name in QUIET_NAMES:
            return
        if name:
            label = name
        elif packet_id == 0x1B and len(body) >= 7:
            interface_id = _interface(body)[0]
            suffix = INTERFACE_NAMES.get(interface_id)
            label = "iid %d%s" % (interface_id, " · " + suffix if suffix else "")
        elif packet_id == 0x0B and len(body) >= 2:
            rpc_id = _rpc(body)[0]
            suffix = RPC_NAMES.get(rpc_id)
            label = "rpc %d%s" % (rpc_id, " · " + suffix if suffix else "")
        else:
            label = "packet 0x%02x" % packet_id

        if packet_id == 0x1B and len(body) >= 7:
            text = _interface(body)[1]
        elif packet_id == 0x0B and len(body) >= 2:
            text = _rpc(body)[1]
        else:
            text = _printable(body[1:])

        entry = {
            "at": time.time(),
            "dir": "in" if direction == "in" else "out",
            "label": label,
            "text": text[:400],
            "size": len(body),
            "sid": id(session) if session is not None else 0,
        }
    except Exception:
        return

    with _lock:
        _ring.append(entry)


def snapshot(session=None, direction: str | None = None, limit: int = 60) -> list[dict]:
    """Последние пакеты: новые сверху."""
    with _lock:
        entries = list(_ring)
    if session is not None:
        sid = id(session)
        entries = [e for e in entries if e["sid"] in (sid, 0)]
    if direction in ("in", "out"):
        entries = [e for e in entries if e["dir"] == direction]
    if limit:
        entries = entries[-int(limit):]
    return list(reversed(entries))


def line(entry: dict) -> str:
    """Одна строка для панели и телеграма."""
    stamp = time.strftime("%H:%M:%S", time.localtime(entry["at"]))
    arrow = _DIRECTIONS.get(entry["dir"], "•")
    text = entry["text"] or f"{entry['size']} байт"
    return f"{stamp} {arrow} {entry['label']}: {text}"


def lines(session=None, direction=None, limit=40) -> list[str]:
    return [line(entry) for entry in snapshot(session, direction, limit)]


def clear(session=None) -> int:
    """Очистить буфер (весь или только по сессии)."""
    with _lock:
        if session is None:
            count = len(_ring)
            _ring.clear()
            return count
        sid = id(session)
        keep = [e for e in _ring if e["sid"] != sid]
        count = len(_ring) - len(keep)
        _ring.clear()
        _ring.extend(keep)
        return count


def counts(session=None) -> dict:
    """Сколько входящих и исходящих лежит в буфере."""
    entries = snapshot(session, None, 0)
    return {
        "in": sum(1 for e in entries if e["dir"] == "in"),
        "out": sum(1 for e in entries if e["dir"] == "out"),
        "total": len(entries),
    }
