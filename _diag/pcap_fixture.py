#!/usr/bin/env python3
"""Снять последовательность интерфейсов из записи PCAPdroid в фикстуру.

Зачем: живой сервер под рукой не всегда, а настоящая последовательность
пакетов — единственный источник правды о том, что бот должен слать. Один
раз сняли в JSON, дальше он лежит в тестах и ловит регрессии.

    python3 _diag/pcap_fixture.py запись.pcap 80.66.82.51 тесты/data_x.json

Порты 5125 (игровой) и 5127 (надёжный канал) разбираются одним парсером
на каждое направление: один общий теряет пакеты встречной стороны.
"""

import json
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.protocol import RakNetProtocol  # noqa: E402


class _Sink:
    def send(self, data):
        pass


def read_pcap(path):
    """UDP-датаграммы из файла: (время, откуда, порт, куда, порт, данные).

    PCAPdroid пишет link type 101 (сырой IP), обычный tcpdump — 1
    (Ethernet с заголовком кадра). Оба варианта встречаются, поэтому
    смотрим на тип, а не угадываем.
    """
    with open(path, "rb") as fh:
        blob = fh.read()
    magic = blob[:4]
    if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        endian = "<"
    elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        endian = ">"
    else:
        raise SystemExit("не PCAP: %s" % magic.hex())
    link = struct.unpack_from(endian + "I", blob, 20)[0]
    out = []
    offset = 24
    while offset + 16 <= len(blob):
        ts_sec, ts_usec, incl, _orig = struct.unpack_from(endian + "IIII", blob, offset)
        offset += 16
        frame = blob[offset:offset + incl]
        offset += incl
        ip = frame if link == 101 else frame[14:]
        if len(ip) < 20 or ip[0] >> 4 != 4 or ip[9] != 17:
            continue
        ihl = (ip[0] & 0x0F) * 4
        src = ".".join(str(b) for b in ip[12:16])
        dst = ".".join(str(b) for b in ip[16:20])
        udp = ip[ihl:]
        if len(udp) < 8:
            continue
        sport, dport, ulen, _ = struct.unpack_from(">HHHH", udp, 0)
        out.append((ts_sec + ts_usec / 1e6, src, sport, dst, dport, udp[8:ulen]))
    return out


def frames(path, server, keep=None, window=None):
    """Интерфейсы в обе стороны: список словарей {t, dir, iid, data}."""
    udp = read_pcap(path)
    if not udp:
        return []
    t0 = min(item[0] for item in udp)
    rows = []
    for direction in ("dn", "up"):
        proto = RakNetProtocol(_Sink(), None)
        for ts, src, sport, dst, dport, payload in udp:
            if direction == "up" and dst != server:
                continue
            if direction == "dn" and src != server:
                continue
            rel = ts - t0
            # Парсер кормим ВСЕМ потоком, даже за пределами окна: без
            # начала потока не собираются split-пакеты и не сходится
            # порядок доставки, и окно возвращает пустоту.
            for packet in proto.parse_datagram(payload):
                if window and not (window[0] <= rel <= window[1]):
                    continue
                body = packet.get("data") or b""
                if len(body) < 7 or body[0] != 0x1B:
                    continue
                iid = struct.unpack_from("<H", body, 1)[0]
                if keep and iid not in keep:
                    continue
                size = struct.unpack_from("<I", body, 3)[0]
                try:
                    data = json.loads(body[7:7 + size].decode("utf-8", "replace"))
                except ValueError:
                    continue
                rows.append({"t": round(rel, 2), "dir": direction,
                             "iid": iid, "data": data})
    rows.sort(key=lambda row: (row["t"], row["dir"] != "dn"))
    return rows


def main():
    if len(sys.argv) < 4:
        raise SystemExit(__doc__)
    path, server, out = sys.argv[1], sys.argv[2], sys.argv[3]
    keep = None
    window = None
    for arg in sys.argv[4:]:
        if arg.startswith("keep="):
            keep = tuple(int(v) for v in arg[5:].split(","))
        elif arg.startswith("window="):
            low, high = arg[7:].split("..")
            window = (float(low), float(high))
    rows = frames(path, server, keep, window)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({"source": os.path.basename(path), "frames": rows}, fh,
                  ensure_ascii=False, indent=1)
    print(f"{len(rows)} интерфейсов -> {out}")


if __name__ == "__main__":
    main()
