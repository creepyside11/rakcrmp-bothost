import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bothost import configure, prepare_data
from tg_controller import TelegramBotController


class BothostTests(unittest.TestCase):
    def test_platform_defaults_and_admins_are_shared(self):
        settings = configure({"BOT_TOKEN": "123:test", "TG_ADMIN_ID": "15; 20",
                              "TG_ADMIN_IDS": "20, 99"})
        self.assertEqual(settings["TG_BOT_TOKEN"], "123:test")
        self.assertEqual(settings["BR_MINIAPP_URL"], "https://neonav.bothost.tech/")
        self.assertEqual(settings["BR_WEB_PORT"], "3000")
        self.assertEqual(settings["TG_ADMIN_ID"], "15,20,99")
        self.assertEqual(settings["TG_ADMIN_IDS"], settings["TG_ADMIN_ID"])

    def test_invalid_admin_or_url_blocks_startup(self):
        base = {"BOT_TOKEN": "123:test", "TG_ADMIN_ID": "123"}
        for overrides in ({"TG_ADMIN_ID": "0"}, {"BR_MINIAPP_URL": "http://example.test/"},
                          {"PORT": "65536"}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                configure(base | overrides)

    def test_samples_preserve_user_data_after_restart(self):
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            prepare_data(data)
            example = data / "scripts/lua/hello_addon.lua"
            self.assertTrue(example.is_file())
            example.write_text("-- local version", encoding="utf-8")
            (data / "scripts/routes/example.json").unlink()
            prepare_data(data)
            self.assertEqual(example.read_text(encoding="utf-8"), "-- local version")
            self.assertFalse((data / "scripts/routes/example.json").exists())

    def test_mini_app_button_is_available_in_admin_private_chat(self):
        manager = SimpleNamespace(_lock=threading.Lock(), bots={})
        controller = TelegramBotController("123:test", manager, admin_id=[15])
        url = "https://neonav.bothost.tech/"
        with patch.dict(os.environ, {"BR_MINIAPP_URL": url}):
            for chat_id, expected in ((15, [url]), (16, []), (-3333, [])):
                with self.subTest(chat_id=chat_id):
                    _, markup = controller._list_text(1, chat_id)
                    self.assertEqual([button.web_app.url for row in markup.keyboard
                                      for button in row if button.web_app], expected)
