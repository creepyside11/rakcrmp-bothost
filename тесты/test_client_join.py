"""Версия игрового клиента в RPC CLIENT_JOIN (67).

Сервер проверяет первые десять байт тела RPC. Если они от старой сборки,
после CLIENT_JOIN приходит CONNECTION_REJECTED с reason_kick = 1
(Incorrect client version). Эталон снят с живой записи 28.12.2026.
"""

import unittest

from samp.packets import CLIENT_JOIN_PREFIX, RPCBuilder
from samp.parsers import parse_packet


NICKNAME = "Cendy_Brohers"
CAPTURE_PREFIX = bytes.fromhex("864A8B6B016B06000000")
CAPTURE_PAYLOAD = bytes.fromhex(
    "864A8B6B016B06000000"
    "0D"
    "43656E64795F42726F68657273"
)


class ClientJoinVersionTests(unittest.TestCase):
    def test_prefix_is_current_client_version(self):
        self.assertEqual(CLIENT_JOIN_PREFIX, CAPTURE_PREFIX)

    def test_payload_matches_capture_byte_for_byte(self):
        payload, bitlen = RPCBuilder.payload_client_join(NICKNAME)
        self.assertEqual(payload, CAPTURE_PAYLOAD)
        self.assertEqual(bitlen, len(payload) * 8)

    def test_built_rpc_decodes_back_without_shift(self):
        body = bytes([0x0B]) + RPCBuilder.build("client_join", NICKNAME)
        parsed = parse_packet(body)
        self.assertEqual(parsed["rpc_id"], 67)
        self.assertEqual(parsed["payload"], CAPTURE_PAYLOAD)


if __name__ == "__main__":
    unittest.main()
