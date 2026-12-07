"""Summarize capture metadata without retaining packet data."""
from __future__ import annotations

import math
import struct
from collections import Counter

CLASSIC = {
    b"\xd4\xc3\xb2\xa1": ("<", 1_000_000),
    b"\xa1\xb2\xc3\xd4": (">", 1_000_000),
    b"\x4d\x3c\xb2\xa1": ("<", 1_000_000_000),
    b"\xa1\xb2\x3c\x4d": (">", 1_000_000_000),
}
SECTION = b"\x0a\x0d\x0d\x0a"


class Capture:
    def __init__(self):
        self.packets = 0
        self.bytes = 0
        self.links = Counter()
        self.start = math.inf
        self.end = -math.inf

    def add(self, link, length, timestamp=None):
        self.packets += 1
        self.bytes += length
        self.links[link] += 1
        if timestamp is not None:
            self.start = min(self.start, timestamp)
            self.end = max(self.end, timestamp)

    def summary(self, format_name):
        return {
            "format": format_name,
            "packets": self.packets,
            "captured_bytes": self.bytes,
            "duration_seconds": round(self.end - self.start, 6) if self.start != math.inf else None,
            "packets_by_link_type": dict(self.links),
        }


def summarize_capture(data: bytes) -> dict:
    magic = data[:4]
    if magic in CLASSIC:
        return _classic(data, *CLASSIC[magic])
    if magic == SECTION:
        return _pcapng(data)
    raise ValueError("Ожидается файл PCAP или PCAPNG.")


def _classic(data, order, scale):
    if len(data) < 24:
        raise ValueError("Обрезан заголовок PCAP.")
    _, major, _, _, _, _, link = struct.unpack_from(order + "IHHIIII", data)
    if major != 2:
        raise ValueError("Версия PCAP не поддерживается.")
    capture = Capture()
    offset = 24
    while offset < len(data):
        if len(data) - offset < 16:
            raise ValueError("Обрезана запись PCAP.")
        seconds, fraction, size, original = struct.unpack_from(order + "IIII", data, offset)
        offset += 16 + size
        if offset > len(data) or size > original or fraction >= scale:
            raise ValueError("Повреждена запись PCAP.")
        capture.add(link & 0xFFFF, size, seconds + fraction / scale)
    return capture.summary("PCAP")


def _interface(body, order):
    if len(body) < 8:
        raise ValueError("Обрезан интерфейс PCAPNG.")
    link, _, snaplen = struct.unpack_from(order + "HHI", body)
    offset = 8
    scale = 1_000_000
    shift = 0
    while offset + 4 <= len(body):
        option, length = struct.unpack_from(order + "HH", body, offset)
        offset += 4
        if offset + length > len(body):
            raise ValueError("Повреждена опция PCAPNG.")
        if option == 0:
            break
        if option == 9 and length == 1:
            exponent = body[offset]
            scale = 2 ** (exponent & 127) if exponent & 128 else 10 ** exponent
        if option == 14 and length == 8:
            shift, = struct.unpack_from(order + "q", body, offset)
        offset += (length + 3) & ~3
    return link, snaplen, scale, shift


def _pcapng(data):
    capture = Capture()
    order = "<"
    interfaces = []
    offset = 0
    view = memoryview(data)
    while offset < len(data):
        if len(data) - offset < 12:
            raise ValueError("Обрезан блок PCAPNG.")
        if data[offset:offset + 4] == SECTION:
            order = {b"\x4d\x3c\x2b\x1a": "<", b"\x1a\x2b\x3c\x4d": ">"}.get(data[offset + 8:offset + 12])
            if order is None:
                raise ValueError("Повреждён заголовок PCAPNG.")
            interfaces = []
        kind, length = struct.unpack_from(order + "II", data, offset)
        end = offset + length
        if length < 12 or length % 4 or end > len(data):
            raise ValueError("Некорректная длина блока PCAPNG.")
        if struct.unpack_from(order + "I", data, end - 4)[0] != length:
            raise ValueError("Повреждён блок PCAPNG.")
        body = view[offset + 8:end - 4]
        if kind == 0x0A0D0D0A and len(body) < 16:
            raise ValueError("Обрезан заголовок PCAPNG.")
        if kind == 1:
            interfaces.append(_interface(body, order))
        if kind in (2, 6):
            if len(body) < 20:
                raise ValueError("Обрезана запись PCAPNG.")
            index = struct.unpack_from(order + ("H" if kind == 2 else "I"), body)[0]
            high, low, size, original = struct.unpack_from(order + "IIII", body, 4)
            if index >= len(interfaces) or 20 + ((size + 3) & ~3) > len(body) or size > original:
                raise ValueError("Повреждена запись PCAPNG.")
            link, _, scale, shift = interfaces[index]
            capture.add(link, size, ((high << 32) + low) / scale + shift)
        if kind == 3:
            if len(body) < 4 or not interfaces:
                raise ValueError("Обрезана простая запись PCAPNG.")
            original, = struct.unpack_from(order + "I", body)
            link, snaplen, _, _ = interfaces[0]
            size = min(original, snaplen) if snaplen else original
            if 4 + ((size + 3) & ~3) != len(body):
                raise ValueError("Повреждена простая запись PCAPNG.")
            capture.add(link, size)
        offset = end
    return capture.summary("PCAPNG")
