"""Расшифрованный трафик BR: буфер, разбор пакетов, фильтры."""

import time
import unittest

from logic import packet_trace


CAPTCHA_IN = (bytes.fromhex('1b1a003e000000')
              + '{ "o": 1, "u": "https://bh-captcha-cdn2.srv00.com//z7Mi.png" }'.encode())
CAPTCHA_OUT = bytes.fromhex('1b1a00130000007b2273223a2232784c7739222c2274223a307d')
MENU_OUT = bytes.fromhex('1b0a00160000007b2272223a312c2269223a222333222c226c223a327d')
CLOSE = bytes.fromhex('1b1a000a0000007b202263223a2031207d')
RPC = bytes([0x0B, 0x3E]) + b'\x00\x00\x01\x00hello'


class TraceFormatTests(unittest.TestCase):

    def setUp(self):
        packet_trace.clear()

    def test_interface_packet_is_decoded_to_json(self):
        packet_trace.record('out', None, MENU_OUT)
        entry = packet_trace.snapshot(limit=1)[0]
        self.assertEqual(entry['dir'], 'out')
        self.assertIn('iid 10', entry['label'])
        self.assertIn('"#3"', entry['text'])
        self.assertEqual(entry['size'], len(MENU_OUT))

    def test_captcha_answer_is_readable(self):
        packet_trace.record('out', None, CAPTCHA_OUT)
        entry = packet_trace.snapshot(limit=1)[0]
        self.assertIn('капча', entry['label'])
        self.assertIn('2xLw9', entry['text'])

    def test_captcha_open_shows_the_url(self):
        packet_trace.record('in', None, CAPTCHA_IN)
        entry = packet_trace.snapshot(limit=1)[0]
        self.assertEqual(entry['dir'], 'in')
        self.assertIn('https://', entry['text'])

    def test_named_packet_keeps_given_name(self):
        packet_trace.record('out', None, MENU_OUT, name='interface_dialog_menu_select')
        entry = packet_trace.snapshot(limit=1)[0]
        self.assertEqual(entry['label'], 'interface_dialog_menu_select')

    def test_rpc_id_is_decoded_from_nine_bits(self):
        packet_trace.record('in', None, RPC)
        entry = packet_trace.snapshot(limit=1)[0]
        self.assertIn('rpc 11', entry['label'])

    def test_direction_filter(self):
        packet_trace.record('in', None, CLOSE)
        packet_trace.record('out', None, MENU_OUT)
        incoming = packet_trace.snapshot(direction='in')
        outgoing = packet_trace.snapshot(direction='out')
        self.assertEqual(len(incoming), 1)
        self.assertEqual(len(outgoing), 1)
        self.assertEqual(incoming[0]['dir'], 'in')

    def test_newest_first(self):
        packet_trace.record('in', None, CLOSE)
        packet_trace.record('out', None, MENU_OUT)
        entries = packet_trace.snapshot()
        self.assertEqual(entries[0]['dir'], 'out')

    def test_limit_keeps_tail(self):
        for _ in range(5):
            packet_trace.record('in', None, CLOSE)
        self.assertEqual(len(packet_trace.snapshot(limit=2)), 2)

    def test_counts(self):
        packet_trace.record('in', None, CLOSE)
        packet_trace.record('out', None, MENU_OUT)
        self.assertEqual(packet_trace.counts(), {'in': 1, 'out': 1, 'total': 2})

    def test_clear_empties_buffer(self):
        packet_trace.record('in', None, CLOSE)
        self.assertEqual(packet_trace.clear(), 1)
        self.assertEqual(packet_trace.snapshot(), [])

    def test_line_has_time_arrow_and_body(self):
        packet_trace.record('out', None, CAPTCHA_OUT)
        text = packet_trace.lines(limit=1)[0]
        self.assertIn('📤', text)
        self.assertIn('2xLw9', text)
        self.assertIn(':', text)

    def test_empty_body_is_ignored(self):
        packet_trace.record('in', None, b'')
        self.assertEqual(packet_trace.snapshot(), [])

    def test_position_sync_is_not_stored(self):
        """Синк позиции идёт 50 раз в секунду и забил бы весь буфер."""
        packet_trace.record('out', None, bytes([0x1E]) + b'\x00' * 70)
        packet_trace.record('out', None, bytes([0x20]) + b'\x00' * 20)
        self.assertEqual(packet_trace.snapshot(), [])

    def test_broken_body_does_not_raise(self):
        packet_trace.record('in', None, b'\x1b\x00')
        self.assertIsInstance(packet_trace.snapshot(), list)


class SessionFilterTests(unittest.TestCase):

    def setUp(self):
        packet_trace.clear()

    def test_other_session_entries_are_hidden(self):
        class Session:
            pass
        mine, other = Session(), Session()
        packet_trace.record('in', mine, CLOSE)
        packet_trace.record('in', other, MENU_OUT)
        self.assertEqual(len(packet_trace.snapshot(mine)), 1)
        self.assertEqual(len(packet_trace.snapshot()), 2)

    def test_clear_keeps_other_sessions(self):
        class Session:
            pass
        mine, other = Session(), Session()
        packet_trace.record('in', mine, CLOSE)
        packet_trace.record('in', other, MENU_OUT)
        self.assertEqual(packet_trace.clear(mine), 1)
        self.assertEqual(len(packet_trace.snapshot()), 1)


class BridgeCommandTests(unittest.TestCase):
    """Команда панели отдаёт те же пакеты, что и кнопка в телеграме."""

    class Bot:
        session = None

    def setUp(self):
        packet_trace.clear()
        from logic.web_bridge import WebBridge

        class Manager:
            def __init__(self):
                self.bots = {1: BridgeCommandTests.Bot}
                self._lock = __import__('threading').RLock()

        self.bridge = WebBridge.__new__(WebBridge)
        self.bridge.manager = Manager()
        self.bridge.log = lambda _m: None
        self.bridge._lock = __import__('threading').RLock()

    def test_trace_command_returns_lines(self):
        packet_trace.record('out', None, MENU_OUT)
        result = self.bridge._execute('packet_trace', {'id': 1, 'direction': 'all'})
        self.assertEqual(result['counts']['out'], 1)
        self.assertEqual(len(result['entries']), 1)
        self.assertIn('#3', result['entries'][0]['text'])
        self.assertTrue(result['lines'])

    def test_trace_command_filters_direction(self):
        packet_trace.record('in', None, CLOSE)
        packet_trace.record('out', None, MENU_OUT)
        incoming = self.bridge._execute('packet_trace', {'id': 1, 'direction': 'in'})
        self.assertEqual(len(incoming['entries']), 1)
        self.assertEqual(incoming['entries'][0]['dir'], 'in')

    def test_trace_command_rejects_bad_direction(self):
        with self.assertRaises(ValueError):
            self.bridge._execute('packet_trace', {'id': 1, 'direction': 'sideways'})

    def test_clear_command(self):
        packet_trace.record('in', None, CLOSE)
        self.assertEqual(self.bridge._execute('packet_clear', {'id': 1})['cleared'], 1)
        self.assertEqual(packet_trace.snapshot(), [])


if __name__ == '__main__':
    unittest.main()
