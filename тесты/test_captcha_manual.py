import threading
import time
import unittest
from unittest.mock import patch

from logic.captcha import KIND_IMAGE_URL, CaptchaChallenge, default_chain
from logic import captcha_manual


PNG = b'\x89PNG\r\n\x1a\n' + b'\0' * 32


class ManualSolverTests(unittest.TestCase):
    def setUp(self):
        self.logs = []
        captcha_manual.cancel_all()

    def tearDown(self):
        captcha_manual.set_asker(None)
        captcha_manual.cancel_all()

    def challenge(self):
        return CaptchaChallenge(KIND_IMAGE_URL, image=PNG,
                                image_url='https://example.com/c.png',
                                source='ферма')

    def test_off_mode_does_not_ask(self):
        asked = []
        captcha_manual.set_asker(lambda request: asked.append(request) or True)
        solver = captcha_manual.ManualCaptchaSolver(log=self.logs.append, mode='off')
        self.assertIsNone(solver.solve(self.challenge()))
        self.assertEqual(asked, [])

    def test_answer_from_chat_is_returned(self):
        asked = []

        def asker(request):
            asked.append(request)
            return True

        captcha_manual.set_asker(asker)
        solver = captcha_manual.ManualCaptchaSolver(log=self.logs.append, mode='fallback')

        def answer_later():
            time.sleep(0.1)
            captcha_manual.resolve('aB29')

        threading.Thread(target=answer_later, daemon=True).start()
        self.assertEqual(solver.solve(self.challenge()), 'aB29')
        self.assertEqual(len(asked), 1)
        self.assertIn('aB29', ' '.join(self.logs))

    def test_timeout_returns_none_and_clears_pending(self):
        captcha_manual.set_asker(lambda request: True)
        solver = captcha_manual.ManualCaptchaSolver(log=self.logs.append, mode='fallback')
        with patch.object(captcha_manual, 'MANUAL_TIMEOUT', 0.2):
            self.assertIsNone(solver.solve(self.challenge()))
        self.assertEqual(captcha_manual.pending_count(), 0)

    def test_transport_failure_returns_none(self):
        captcha_manual.set_asker(lambda request: False)
        solver = captcha_manual.ManualCaptchaSolver(log=self.logs.append, mode='fallback')
        self.assertIsNone(solver.solve(self.challenge()))
        self.assertEqual(captcha_manual.pending_count(), 0)

    def test_answer_is_sanitized(self):
        captcha_manual.set_asker(lambda request: True)
        solver = captcha_manual.ManualCaptchaSolver(log=self.logs.append, mode='fallback')
        threading.Thread(
            target=lambda: (time.sleep(0.1), captcha_manual.resolve('` Ab29 `')),
            daemon=True,
        ).start()
        self.assertEqual(solver.solve(self.challenge()), 'Ab29')

    def test_reply_without_pending_is_ignored(self):
        self.assertIsNone(captcha_manual.resolve('aB29'))

    def test_chain_contains_manual_solver(self):
        names = [solver.name for solver in default_chain(log=lambda m: None).solvers]
        self.assertIn('manual', names)


class SettingsModeTests(unittest.TestCase):
    def test_mode_cycles_and_rejects_garbage(self):
        import tempfile, os
        from logic.settings import Settings
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'bot_settings.json')
            settings = Settings(path)
            self.assertEqual(settings.captcha_manual, 'off')
            settings.captcha_manual = 'fallback'
            self.assertEqual(Settings(path).captcha_manual, 'fallback')
            settings.captcha_manual = 'always'
            self.assertEqual(settings.captcha_ai_public()['manual'], 'always')
            with self.assertRaises(ValueError):
                settings.captcha_manual = 'sometimes'


if __name__ == '__main__':
    unittest.main()
