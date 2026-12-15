"""Разбор текстдравов: карты казино, кириллица и раскладка Black Russia.

Снято с PCAPdroid_15_дек._14_14_57.pcap (BlackJack, сервер 80.66.82.21).
Пока show_text_draw читался по SA-MP-раскладке, без лишнего поля u16,
текст всех 359 текстдравов сессии приходил пустым: карты не разбирались
вообще, а капча в текстдраве не распознавалась.
"""

import unittest

from core.bitstream import BitStream
from samp.parsers import RPCParser


# 418 show_text_draw, текстдрав 155: туз пик.
CARD_ACE_OF_SPADES = bytes.fromhex(
    "9b00028fc2f53e295c8f3fffffffff0000a442c275dc42808080800200000000ff04002d3393"
    "4000005543000000000000000000000000000000000000803fffffffff0b006775693a636172"
    "64736173"
)

# Текстдрав 383: девятка пик.
CARD_NINE_OF_SPADES = bytes.fromhex(
    "7f01028fc2f53e295c8f3fffffffff0000a442c275dc42808080800200000000ff04002d3393"
    "4000005543000000000000000000000000000000000000803fffffffff0b006775693a636172"
    "64733973"
)

# Текстдрав 385: двойка треф.
CARD_TWO_OF_CLUBS = bytes.fromhex(
    "8101028fc2f53e295c8f3fffffffff0000a442c275dc42808080800200000000ff0400706642"
    "4200005543000000000000000000000000000000000000803fffffffff0b006775693a636172"
    "64733263"
)

# Текстдрав 434: семёрка пик, дилер добрал после раскрытия.
CARD_SEVEN_OF_SPADES = bytes.fromhex(
    "b201028fc2f53e295c8f3fffffffff0000014300002f43808080800200000000ff040011e299"
    "43316a3643000000000000000000000000000000000000803fffffffff0b006775693a636172"
    "64733773"
)

# Текстдрав 205: рубашка, карта дилера закрыта.
CARD_BACK = bytes.fromhex(
    "cd00028fc2f53e295c8f3fffffffff0000014300002f43808080800200000000ff04002f4467"
    "43316a3643000000000000000000000000000000000000803fffffffff0d006775693a636172"
    "647363617264"
)

# 349 text_draw_set_string, текстдрав 154: «Дилер выдал себе карту».
DEALER_DREW = bytes.fromhex(
    "9a002900d094d0b8d0bbd0b5d1805fd0b2d18bd0b4d0b0d0bb5fd181d0b5d0b1d0b55fd0ba"
    "d0b0d180d182d183"
)

# 349 text_draw_set_string, текстдрав 161: «очки: 21».
SCORE_21 = bytes.fromhex("a1000c00d0bed187d0bad0b83a5f3231")


class CardTextTests(unittest.TestCase):
    """Карта приходит текстурой в тексте текстдрава, а не номером в пакете."""

    def test_card_face_is_read(self):
        draw = RPCParser.show_text_draw(BitStream(CARD_ACE_OF_SPADES))
        self.assertIsNotNone(draw)
        self.assertEqual(draw["textdraw_id"], 155)
        self.assertEqual(draw["text"], "gui:cardsas")
        self.assertEqual(draw["style"], 4)

    def test_closed_card_is_the_back_texture(self):
        draw = RPCParser.show_text_draw(BitStream(CARD_BACK))
        self.assertEqual(draw["text"], "gui:cardscard")

    def test_packet_is_consumed_to_the_last_bit(self):
        bs = BitStream(CARD_ACE_OF_SPADES)
        RPCParser.show_text_draw(bs)
        self.assertEqual(bs.remaining_bits, 0)

    def test_a_hand_reads_in_order(self):
        texts = [
            RPCParser.show_text_draw(BitStream(payload))["text"]
            for payload in (
                CARD_NINE_OF_SPADES,
                CARD_TWO_OF_CLUBS,
                CARD_SEVEN_OF_SPADES,
            )
        ]
        self.assertEqual(texts, ["gui:cards9s", "gui:cards2c", "gui:cards7s"])


class StringTextTests(unittest.TestCase):
    """Строки текстдравов: кириллица приходит в UTF-8, не в cp1251."""

    def test_score_line_is_utf8(self):
        entry = RPCParser.text_draw_set_string(BitStream(SCORE_21))
        self.assertEqual(entry["textdraw_id"], 161)
        self.assertEqual(entry["text"], "очки:_21")

    def test_dealer_line_is_utf8(self):
        entry = RPCParser.text_draw_set_string(BitStream(DEALER_DREW))
        self.assertEqual(entry["text"], "Дилер_выдал_себе_карту")

    def test_old_cp1251_line_is_still_readable(self):
        raw = "Дилер".encode("cp1251")
        payload = (7).to_bytes(2, "little") + len(raw).to_bytes(2, "little") + raw
        entry = RPCParser.text_draw_set_string(BitStream(payload))
        self.assertEqual(entry["text"], "Дилер")


def _samp_text_draw(text: str, textdraw_id: int = 7) -> bytes:
    """Текстдрав в старом формате SA-MP: без лишнего поля Black Russia."""
    raw = text.encode("utf-8")
    bs = BitStream()
    bs.write_uint16(textdraw_id)
    bs.write_uint8(2)
    bs.write_float(0.48)
    bs.write_float(1.12)
    bs.write_uint32(0xFFFFFFFF)
    bs.write_float(120.0)
    bs.write_float(20.0)
    bs.write_uint32(0x80808080)
    bs.write_uint8(2)
    bs.write_uint8(0)
    bs.write_uint32(0xFF000000)
    bs.write_uint8(4)
    bs.write_uint8(1)
    bs.write_float(10.0)
    bs.write_float(10.0)
    bs.write_uint16(0)
    bs.write_float(0.0)
    bs.write_float(0.0)
    bs.write_float(0.0)
    bs.write_float(1.0)
    bs.write_uint16(0xFFFF)
    bs.write_uint16(0xFFFF)
    bs.write_uint16(len(raw))
    bs.write_bytes(raw)
    return bs.get_bytes()


class SampLayoutFallbackTests(unittest.TestCase):
    """Раскладка без лишнего поля — второй проход, а не поломка разбора."""

    def test_textdraw_without_the_br_field_still_parses(self):
        draw = RPCParser.show_text_draw(BitStream(_samp_text_draw("брасс")))
        self.assertIsNotNone(draw)
        self.assertEqual(draw["textdraw_id"], 7)
        self.assertEqual(draw["text"], "брасс")

    def test_br_and_samp_layouts_do_not_mix(self):
        br = RPCParser.show_text_draw(BitStream(CARD_ACE_OF_SPADES))
        samp = RPCParser.show_text_draw(BitStream(_samp_text_draw("gui:cardsas")))
        self.assertEqual(br["text"], samp["text"])
        self.assertEqual(samp["extra"], 0)
