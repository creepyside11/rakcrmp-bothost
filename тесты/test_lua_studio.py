import base64
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from web.lua_studio import LuaStudio, StudioError
from web.pcap_summary import summarize_capture


def classic_capture():
    raw = b"packet data"
    return (struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 101)
            + struct.pack("<IIII", 10, 0, len(raw), len(raw)) + raw)


def block(kind, body):
    length = len(body) + 12
    return struct.pack("<II", kind, length) + body + struct.pack("<I", length)


class CaptureTests(unittest.TestCase):
    def test_classic_summary_rejects_truncation(self):
        capture = classic_capture()
        self.assertEqual(summarize_capture(capture), {
            "format": "PCAP", "packets": 1, "captured_bytes": 11,
            "duration_seconds": 0.0, "packets_by_link_type": {101: 1},
        })
        with self.assertRaises(ValueError):
            summarize_capture(capture[:-1])

    def test_pcapng_uses_interface_timestamp_units(self):
        header = block(0x0A0D0D0A, struct.pack("<IHHq", 0x1A2B3C4D, 1, 0, -1))
        interface = block(1, struct.pack("<HHIHHBBBB", 1, 0, 65535, 9, 1, 9, 0, 0, 0))
        first = block(6, struct.pack("<IIIII", 0, 0, 1000, 4, 4) + b"\x00" * 4)
        second = block(6, struct.pack("<IIIII", 0, 0, 1100001000, 4, 4) + b"\x00" * 4)
        summary = summarize_capture(header + interface + first + second)
        self.assertEqual(summary["duration_seconds"], 1.1)
        self.assertEqual(summary["packets_by_link_type"], {1: 2})


class StudioTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.studio = LuaStudio(self.root)
        self.project = self.studio.create({"name": "QA"})
        self.id = self.project["id"]

    def test_capture_is_retained_only_as_metadata(self):
        project = self.studio.upload({"id": self.id, "revision": 0, "name": "test.pcap",
                                      "data": base64.b64encode(classic_capture()).decode()})
        file_id = project["files"][0]["id"]
        self.assertEqual([path.name for path in (self.root / self.id).iterdir()], ["project.json"])
        _, summary = self.studio._tool(project, "", "read_file", {"id": file_id})
        self.assertEqual(summary["packets"], 1)
        self.assertNotIn("packet data", (self.root / self.id / "project.json").read_text())

    def test_save_checks_revision_and_restores_older_code(self):
        first = self.studio.save({"id": self.id, "revision": 0, "code": "return 1"})
        second = self.studio.save({"id": self.id, "revision": first["revision"], "code": "return 2"})
        with self.assertRaises(StudioError) as error:
            self.studio.save({"id": self.id, "revision": first["revision"], "code": "return 3"})
        self.assertEqual(error.exception.status, 409)
        restored = self.studio.restore({"id": self.id, "revision": second["revision"], "version": 1})
        self.assertEqual(restored["code"], "return 1")

    def test_agent_edits_draft_in_its_own_workspace(self):
        requests = []

        def fake_provider(config, messages, deadline):
            requests.append(messages[:])
            if len(requests) == 1:
                return {"tool_calls": [
                    {"id": "read", "function": {"name": "read_file",
                                                "arguments": '{"id":"../../ai_config.json"}'}},
                    {"id": "write", "function": {"name": "write_draft",
                                                 "arguments": json.dumps({"code": "return 42"})}},
                ]}
            self.assertIn("не найден", messages[-2]["content"])
            return {"content": "Готово"}

        with patch("web.lua_studio._get_message", fake_provider), patch(
            "web.lua_studio._provider_config", return_value=("https://test.invalid", "token", "model")
        ):
            project = self.studio.chat({"id": self.id, "revision": 0, "message": "Сделай черновик"})
        self.assertEqual(project["code"], "return 42")
        self.assertEqual([item["role"] for item in project["messages"]], ["user", "assistant"])
        self.assertNotIn("token", (self.root / self.id / "project.json").read_text())


if __name__ == "__main__":
    unittest.main()
