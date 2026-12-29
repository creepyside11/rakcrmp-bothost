"""Настройки бота: базовый пароль и задача по умолчанию.

Базовый пароль нужен, чтобы при автозамене забаненного аккаунта и при
массовой регистрации не приходилось вводить пароль руками каждый раз.
"""

import json
import os
import tempfile
import unittest

from logic.settings import DEFAULT_PASSWORD, DEFAULT_TASK, KNOWN_TASKS, Settings


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        self._tmp.close()
        self.path = self._tmp.name
        self.s = Settings(self.path)

    def tearDown(self):
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def test_defaults(self):
        self.assertEqual(self.s.base_password, DEFAULT_PASSWORD)
        self.assertEqual(self.s.default_task, DEFAULT_TASK)
        self.assertEqual(self.s.batch_limit, 50)

    def test_password_survives_reload(self):
        self.s.base_password = "superpass1"
        again = Settings(self.path)
        self.assertEqual(again.base_password, "superpass1")

    def test_password_is_stripped(self):
        self.s.base_password = "  pass with spaces  "
        self.assertEqual(self.s.base_password, "pass with spaces")

    def test_task_survives_reload(self):
        self.s.default_task = "farm"
        self.assertEqual(Settings(self.path).default_task, "farm")

    def test_unknown_task_falls_back(self):
        self.s.default_task = "неведомая"
        self.assertEqual(self.s.default_task, DEFAULT_TASK)

    def test_all_known_tasks_accepted(self):
        for task in KNOWN_TASKS:
            self.s.default_task = task
            self.assertEqual(self.s.default_task, task)

    def test_batch_limit_clamped(self):
        self.s.batch_limit = 0
        self.assertEqual(self.s.batch_limit, 1)
        self.s.batch_limit = 99999
        self.assertEqual(self.s.batch_limit, 500)
        self.s.batch_limit = "abc"
        self.assertEqual(self.s.batch_limit, 500)

    def test_password_or_prefers_base(self):
        self.s.base_password = "base123"
        self.assertEqual(self.s.password_or("другой"), "base123")

    def test_password_or_uses_fallback_when_base_empty(self):
        self.s.base_password = ""
        self.assertEqual(self.s.password_or("другой"), "другой")

    def test_password_or_never_empty(self):
        """Пустой пароль — это отказ add_bot создавать аккаунт."""
        self.s.base_password = ""
        self.assertTrue(self.s.password_or(""))

    def test_broken_file_does_not_crash(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{не json")
        s = Settings(self.path)
        self.assertEqual(s.base_password, DEFAULT_PASSWORD)

    def test_non_dict_file_does_not_crash(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(["список"], f)
        s = Settings(self.path)
        self.assertEqual(s.base_password, DEFAULT_PASSWORD)

    def test_save_leaves_valid_json(self):
        self.s.base_password = "x1"
        with open(self.path, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["base_password"], "x1")
        self.assertFalse(os.path.exists(self.path + ".tmp"))


class CaptchaAiSettingsTests(unittest.TestCase):
    """Капча ИИ: интерфейс мини-апп и Telegram пишет в этот же файл."""

    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        self._tmp.close()
        self.path = self._tmp.name
        self.s = Settings(self.path)

    def tearDown(self):
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def test_defaults(self):
        self.assertTrue(self.s.captcha_ai_enabled)
        self.assertTrue(self.s.captcha_ai_media)
        self.assertEqual(self.s.captcha_ai_base_url, "")
        self.assertEqual(self.s.captcha_ai_model, "")
        self.assertEqual(self.s.captcha_ai_api_key, "")

    def test_values_survive_reload(self):
        self.s.captcha_ai_enabled = False
        self.s.captcha_ai_media = False
        self.s.captcha_ai_base_url = "https://openrouter.ai/api/v1"
        self.s.captcha_ai_api_key = "sk-test"
        self.s.captcha_ai_model = "qwen/qwen2.5-vl-72b-instruct"
        again = Settings(self.path)
        self.assertFalse(again.captcha_ai_enabled)
        self.assertFalse(again.captcha_ai_media)
        self.assertEqual(again.captcha_ai_base_url, "https://openrouter.ai/api/v1")
        self.assertEqual(again.captcha_ai_api_key, "sk-test")
        self.assertEqual(again.captcha_ai_model, "qwen/qwen2.5-vl-72b-instruct")

    def test_base_url_must_be_https_without_credentials(self):
        for bad in ("http://api.example.com/v1", "https://user:pass@api.example.com/v1",
                    "https://api.example.com/v1?x=1", "ftp://api.example.com"):
            with self.assertRaises(ValueError, msg=bad):
                self.s.captcha_ai_base_url = bad
        self.assertEqual(self.s.captcha_ai_base_url, "")

    def test_base_url_trailing_slash_and_empty(self):
        self.s.captcha_ai_base_url = "https://api.openai.com/v1/"
        self.assertEqual(self.s.captcha_ai_base_url, "https://api.openai.com/v1")
        self.s.captcha_ai_base_url = ""
        self.assertEqual(self.s.captcha_ai_base_url, "")

    def test_model_shape_is_checked(self):
        with self.assertRaises(ValueError):
            self.s.captcha_ai_model = "модель с пробелом"
        with self.assertRaises(ValueError):
            self.s.captcha_ai_model = "x" * 130
        self.s.captcha_ai_model = ""
        self.assertEqual(self.s.captcha_ai_model, "")

    def test_public_view_never_returns_the_key(self):
        self.s.captcha_ai_api_key = "sk-secret-1234"
        public = self.s.captcha_ai_public()
        self.assertNotIn("sk-secret-1234", str(public))
        self.assertNotIn("captcha_ai_api_key", public)
        self.assertTrue(public["has_key"])
        self.assertTrue(public["key_hint"].endswith("1234"))


class SettingsCommandTests(unittest.TestCase):
    """Команда settings из мини-приложения: маска ключа и валидация."""

    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        self._tmp.close()
        self.settings = Settings(self._tmp.name)
        from logic.web_bridge import WebBridge
        self.bridge = WebBridge.__new__(WebBridge)
        self.bridge.manager = type("M", (), {"settings": self.settings})()
        self.bridge.log = lambda _m: None

    def tearDown(self):
        try:
            os.unlink(self._tmp.name)
        except OSError:
            pass

    def test_saves_and_masks_key(self):
        result = self.bridge._cmd_settings({
            "captcha_ai_enabled": True,
            "captcha_ai_media": True,
            "captcha_ai_base_url": "https://api.openai.com/v1",
            "captcha_ai_api_key": "sk-live-secret",
            "captcha_ai_model": "gpt-4o-mini",
        })
        self.assertTrue(result["captcha_ai"]["has_key"])
        self.assertNotIn("sk-live-secret", str(result))
        self.assertEqual(self.settings.captcha_ai_base_url, "https://api.openai.com/v1")
        self.assertEqual(self.settings.captcha_ai_model, "gpt-4o-mini")

    def test_empty_key_keeps_saved_one(self):
        self.settings.captcha_ai_api_key = "sk-keep"
        self.bridge._cmd_settings({"captcha_ai_api_key": ""})
        self.assertEqual(self.settings.captcha_ai_api_key, "sk-keep")

    def test_clear_key_flag_removes_it(self):
        self.settings.captcha_ai_api_key = "sk-drop"
        result = self.bridge._cmd_settings({"captcha_ai_clear_key": True})
        self.assertEqual(self.settings.captcha_ai_api_key, "")
        self.assertFalse(result["captcha_ai"]["has_key"])

    def test_manual_mode_is_saved_and_shown(self):
        result = self.bridge._cmd_settings({"captcha_manual": "fallback"})
        self.assertEqual(self.settings.captcha_manual, "fallback")
        self.assertEqual(result["captcha_ai"]["manual"], "fallback")

    def test_bad_base_url_is_rejected(self):
        with self.assertRaises(ValueError):
            self.bridge._cmd_settings({"captcha_ai_base_url": "http://plain-http.example"})


class CuratorSettingsTests(unittest.TestCase):
    """Настройки ИИ-куратора: своя модель, http для локального провайдера."""

    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        self._tmp.close()
        self.path = self._tmp.name
        self.s = Settings(self.path)

    def tearDown(self):
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def test_defaults(self):
        self.assertEqual(self.s.curator_ai_base_url, "https://api.openai.com/v1")
        self.assertEqual(self.s.curator_ai_model, "gpt-4o-mini")
        self.assertEqual(self.s.curator_ai_api_key, "")
        self.assertEqual(self.s.curator_wave_interval, 120.0)

    def test_values_survive_reload(self):
        self.s.curator_ai_base_url = "http://127.0.0.1:11434/v1/"
        self.s.curator_ai_api_key = "sk-curator"
        self.s.curator_ai_model = "qwen2.5:7b"
        self.s.curator_wave_interval = 45
        again = Settings(self.path)
        self.assertEqual(again.curator_ai_base_url, "http://127.0.0.1:11434/v1")
        self.assertEqual(again.curator_ai_api_key, "sk-curator")
        self.assertEqual(again.curator_ai_model, "qwen2.5:7b")
        self.assertEqual(again.curator_wave_interval, 45.0)

    def test_base_url_allows_http_but_rejects_credentials_and_query(self):
        self.s.curator_ai_base_url = "http://localhost:8080/v1"
        self.assertEqual(self.s.curator_ai_base_url, "http://localhost:8080/v1")
        for bad in ("ftp://api.example.com", "https://user:pass@api.example.com/v1",
                    "https://api.example.com/v1?x=1",
                    "https://api.example.com/v1#frag"):
            with self.assertRaises(ValueError, msg=bad):
                self.s.curator_ai_base_url = bad

    def test_wave_interval_is_clamped(self):
        self.s.curator_wave_interval = 1
        self.assertEqual(self.s.curator_wave_interval, 15.0)
        self.s.curator_wave_interval = 999999
        self.assertEqual(self.s.curator_wave_interval, 86400.0)
        self.s.curator_wave_interval = "чепуха"
        self.assertEqual(self.s.curator_wave_interval, 120.0)

    def test_public_view_hides_api_key(self):
        self.s.curator_ai_api_key = "sk-curator-secret"
        public = self.s.curator_public()
        self.assertNotIn("sk-curator-secret", str(public))
        self.assertNotIn("api_key", public)
        self.assertTrue(public["has_key"])
        self.assertEqual(public["key_hint"], "…cret")


class IceBridgeSettingsTests(unittest.TestCase):
    """Задержки «Ледяных мостов»: хранение, границы и геометрия в панели."""

    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        self._tmp.close()
        self.path = self._tmp.name
        self.s = Settings(self.path)

    def tearDown(self):
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def test_defaults_give_fifteen_and_thirty_five_seconds(self):
        from logic import icebridge

        checkpoint, finish = icebridge.legs()
        self.assertAlmostEqual(self.s.ice_delay_checkpoint + checkpoint["travel"],
                               icebridge.CHECKPOINT_AT, delta=1.0)
        self.assertAlmostEqual(self.s.ice_delay_checkpoint + checkpoint["travel"]
                               + self.s.ice_delay_finish + finish["travel"],
                               icebridge.FINISH_AT, delta=1.5)

    def test_delays_survive_reload(self):
        self.s.ice_delay_checkpoint = 7.5
        self.s.ice_delay_finish = 2.0
        again = Settings(self.path)
        self.assertEqual(again.ice_delay_checkpoint, 7.5)
        self.assertEqual(again.ice_delay_finish, 2.0)

    def test_garbage_falls_back_to_the_default(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"ice_delay_checkpoint": "чепуха",
                       "ice_delay_finish": None}, f)
        again = Settings(self.path)
        self.assertEqual(again.ice_delay_checkpoint, 5.0)
        self.assertEqual(again.ice_delay_finish, 10.0)

    def test_negative_and_huge_delays_are_clamped(self):
        self.s.ice_delay_checkpoint = -30
        self.s.ice_delay_finish = 99999
        self.assertEqual(self.s.ice_delay_checkpoint, 0.0)
        self.assertEqual(self.s.ice_delay_finish, 600.0)

    def test_public_view_carries_distance_and_travel_time(self):
        # Панель показывает расстояние и время перемещения рядом с полями.
        legs = self.s.ice_public()["legs"]
        self.assertEqual([leg["key"] for leg in legs], ["checkpoint", "finish"])
        for leg in legs:
            self.assertGreater(leg["distance"], 0)
            self.assertAlmostEqual(leg["travel"], leg["distance"] / 6.4, delta=0.05)

    def test_command_saves_and_returns_the_delays(self):
        from logic.web_bridge import WebBridge

        bridge = WebBridge.__new__(WebBridge)
        bridge.manager = type("M", (), {"settings": self.s})()
        bridge.log = lambda _m: None

        result = bridge._cmd_settings({"ice_delay_checkpoint": 3,
                                       "ice_delay_finish": 6})
        self.assertEqual(self.s.ice_delay_checkpoint, 3.0)
        self.assertEqual(self.s.ice_delay_finish, 6.0)
        self.assertEqual(result["ice"]["delay_checkpoint"], 3.0)
        self.assertEqual(result["ice"]["delay_finish"], 6.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
