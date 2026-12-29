"""ИИ-куратор: выбор серверов, лимиты прокси и волны рекламы."""

import json
import os
import tempfile
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest import mock

from logic.curator import (
    Curator, CuratorError, MAX_PER_SERVER, MIN_PER_SERVER,
    PROXY_PER_SERVER, PROXY_TOTAL,
)
from logic.settings import Settings


SERVERS = [
    {"id": 1, "name": "BLACK RUSSIA | RED", "firstname": "RED",
     "online": 100, "maxonline": 1000},
    {"id": 2, "name": "BLACK RUSSIA | BLUE", "firstname": "BLUE",
     "online": 500, "maxonline": 600},
    {"id": 3, "name": "BLACK RUSSIA | FULL", "firstname": "FULL",
     "online": 800, "maxonline": 800},
]


class FakeResponse:
    def __init__(self, content):
        self.status_code = 200
        self.text = ""
        self._content = content

    def json(self):
        return {"choices": [{"message": {"content": self._content}}]}


class FakePool:
    def __init__(self, count=4):
        self.results = []
        for i in range(count):
            node = SimpleNamespace(key=f"p{i}", name=f"Proxy {i}")
            self.results.append(SimpleNamespace(
                proxy_url=f"socks5://127.0.0.1:{1000 + i}", node=node,
                usable=True, alive=True, status="", reason="", latency_ms=1))

    def usable(self):
        return list(self.results)

    def summary(self):
        return {"total": len(self.results), "usable": len(self.results)}

    def node_for_proxy(self, proxy):
        for result in self.results:
            if result.proxy_url == proxy:
                return result.node
        return None


class FakeManager:
    def __init__(self, settings, pool):
        self.project = "br"
        self.settings = settings
        self.proxy_pool = pool
        self.bots = {}
        self.next_id = 1
        self.added = []
        self.saved = 0

    def generate_random_nickname(self):
        return f"CuratorNick{self.next_id}"

    def add_bot(self, server, nickname, password, auto_regen_nick=False,
                default_task="lvl", proxy=""):
        bot = SimpleNamespace(
            bot_id=self.next_id,
            nickname=nickname or f"CuratorNick{self.next_id}",
            server_name=server.upper(),
            password=password,
            default_task_name=default_task,
            task_locked="ad" if default_task == "ad" else "",
            proxy=proxy,
            proxy_node="",
            is_banned=False,
            status="В игре (заспавнен)",
        )
        self.next_id += 1
        self.bots[bot.bot_id] = bot
        self.added.append({"server": server, "proxy": proxy, "task": default_task})
        return bot

    def save_accounts(self, force=False):
        self.saved += 1


def make_bot(bot_id, server, proxy="", node_key="", task="ad", banned=False):
    return SimpleNamespace(
        bot_id=bot_id,
        nickname=f"Existing{bot_id}",
        server_name=server,
        proxy=proxy,
        proxy_node=node_key,
        default_task_name=task,
        task_locked="ad" if task == "ad" else "",
        is_banned=banned,
        status="ЗАБАНЕН" if banned else "В игре (заспавнен)",
    )


class CuratorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        self._tmp.close()
        self.path = self._tmp.name
        self.settings = Settings(self.path)
        self.settings.curator_ai_base_url = "http://127.0.0.1:11434/v1"
        self.settings.curator_ai_model = "local-model"
        self.pool = FakePool(4)
        self.manager = FakeManager(self.settings, self.pool)
        self.curator = Curator(self.manager)
        self.generation = 1
        self.curator.running = True
        self.curator._generation = self.generation
        self.curator._stop.clear()

    def tearDown(self):
        self.curator.running = False
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def _run_wave(self, content='{"servers": ["RED", "BLUE"]}'):
        with mock.patch("logic.curator.br_servers.get_servers",
                        return_value=SERVERS), \
             mock.patch("logic.curator.requests.post",
                        return_value=FakeResponse(content)), \
             mock.patch("logic.curator.random.randint", return_value=3), \
             mock.patch("logic.curator.CREATE_PAUSE", 0):
            self.curator._run_wave(self.generation)

    def test_ai_selects_only_free_servers(self):
        with mock.patch("logic.curator.requests.post",
                        return_value=FakeResponse(
                            '{"servers": ["RED", "FULL"]}')):
            selected, source, _ = self.curator._select_servers(SERVERS)
        self.assertEqual([s["firstname"] for s in selected], ["RED"])
        self.assertEqual(source, "ai")

    def test_ai_failure_falls_back_to_all_free_servers(self):
        with mock.patch("logic.curator.requests.post",
                        side_effect=RuntimeError("network down")):
            selected, source, info = self.curator._select_servers(SERVERS)
        self.assertEqual([s["firstname"] for s in selected], ["RED", "BLUE"])
        self.assertEqual(source, "fallback")
        self.assertIn("network down", info["error"])

    def test_empty_ai_answer_is_respected(self):
        with mock.patch("logic.curator.requests.post",
                        return_value=FakeResponse('{"servers": []}')):
            selected, source, _ = self.curator._select_servers(SERVERS)
        self.assertEqual(selected, [])
        self.assertEqual(source, "ai")

    def test_full_servers_are_never_selected(self):
        with mock.patch("logic.curator.requests.post",
                        return_value=FakeResponse('{"servers": ["FULL"]}')):
            selected, source, _ = self.curator._select_servers(SERVERS)
        self.assertEqual(source, "fallback")
        self.assertEqual([s["firstname"] for s in selected], ["RED", "BLUE"])

    def test_wave_creates_two_to_three_ad_accounts_with_proxies(self):
        self._run_wave()
        self.assertEqual(len(self.manager.added), 6)
        self.assertTrue(all(item["proxy"] for item in self.manager.added))
        self.assertTrue(all(item["task"] == "ad" for item in self.manager.added))
        for server in ("RED", "BLUE"):
            count = sum(1 for b in self.manager.bots.values()
                        if b.server_name == server and not b.is_banned)
            self.assertGreaterEqual(count, MIN_PER_SERVER)
            self.assertLessEqual(count, MAX_PER_SERVER)
            self.assertEqual(count, 3)
        self.assertEqual(self.curator.wave_count, 1)
        self.assertEqual(self.curator.created_total, 6)
        self.assertEqual(len(self.curator.last_wave), 2)

    def test_per_proxy_per_server_cap_three(self):
        candidate_a = {"url": "socks5://127.0.0.1:1000", "key": "node:p0", "name": "A"}
        candidate_b = {"url": "socks5://127.0.0.1:1001", "key": "node:p1", "name": "B"}
        total = Counter({"node:p0": 5, "node:p1": 0})
        per_server = Counter({("node:p0", "RED"): PROXY_PER_SERVER})
        picked = self.curator._pick_proxy(
            "RED", [candidate_a, candidate_b], total, per_server)
        self.assertIs(picked, candidate_b)

    def test_per_proxy_total_cap_thirty(self):
        candidate_a = {"url": "socks5://127.0.0.1:1000", "key": "node:p0", "name": "A"}
        candidate_b = {"url": "socks5://127.0.0.1:1001", "key": "node:p1", "name": "B"}
        total = Counter({"node:p0": PROXY_TOTAL, "node:p1": 0})
        per_server = Counter()
        picked = self.curator._pick_proxy(
            "RED", [candidate_a, candidate_b], total, per_server)
        self.assertIs(picked, candidate_b)
        self.assertIsNone(self.curator._pick_proxy(
            "RED", [candidate_a], total, per_server))

    def test_no_proxy_means_no_accounts(self):
        self.manager.proxy_pool = FakePool(0)
        self._run_wave('{"servers": ["RED"]}')
        self.assertEqual(self.manager.added, [])
        self.assertEqual(self.curator.last_wave[0]["reason"],
                         "нет свободных прокси")

    def test_banned_accounts_are_not_counted_as_live(self):
        self.manager.bots[1] = make_bot(1, "RED", "socks5://127.0.0.1:1000", "p0")
        self.manager.bots[2] = make_bot(2, "RED", "socks5://127.0.0.1:1001", "p1")
        self.manager.bots[3] = make_bot(3, "RED", "socks5://127.0.0.1:1002",
                                        "p2", banned=True)
        self.manager.next_id = 4
        self._run_wave('{"servers": ["RED"]}')
        self.assertEqual(len(self.manager.added), 1)
        self.assertEqual(self.curator.last_wave[0]["live"], 2)
        self.assertEqual(self.curator.last_wave[0]["target"], 3)
        self.assertEqual(self.curator.last_wave[0]["added"], 1)

    def test_proxy_counters_include_all_accounts(self):
        self.manager.bots[1] = make_bot(1, "RED", "socks5://127.0.0.1:1000", "p0",
                                        task="lvl", banned=True)
        self.manager.bots[2] = make_bot(2, "BLUE", "socks5://127.0.0.1:1000")
        total, per_server, live = self.curator._existing_counts()
        self.assertEqual(total["node:p0"], 2)
        self.assertEqual(per_server[("node:p0", "RED")], 1)
        self.assertEqual(per_server[("node:p0", "BLUE")], 1)
        self.assertEqual(live["BLUE"], 1)
        self.assertEqual(live["RED"], 0)

    def test_start_requires_model_config(self):
        self.settings.curator_ai_model = ""
        self.curator.running = False
        with self.assertRaises(CuratorError):
            self.curator.start()

    def test_remote_provider_requires_api_key(self):
        self.settings.curator_ai_base_url = "https://api.openai.com/v1"
        self.curator.running = False
        with self.assertRaises(CuratorError):
            self.curator.start()

    def test_start_and_stop_thread(self):
        import threading

        called = threading.Event()
        self.curator.running = False
        with mock.patch.object(Curator, "_run_wave",
                               side_effect=lambda _generation: called.set()):
            started = self.curator.start()
            self.assertTrue(started["running"])
            self.assertTrue(called.wait(2.0))
            stopped = self.curator.stop()
        self.assertFalse(stopped["running"])

    def test_configure_hides_api_key(self):
        self.curator.configure({
            "curator_ai_api_key": "sk-secret",
            "curator_ai_model": "gpt-test",
            "curator_wave_interval": 60,
        })
        status = self.curator.status()
        self.assertTrue(status["config"]["has_key"])
        self.assertNotIn("api_key", status["config"])
        self.assertNotIn("sk-secret", json.dumps(status, ensure_ascii=False))
        self.assertEqual(status["config"]["model"], "gpt-test")
        self.assertEqual(status["config"]["key_hint"], "…cret")

    def test_bridge_commands_exist(self):
        from logic.web_bridge import WebBridge

        self.curator.running = False
        bridge = WebBridge.__new__(WebBridge)
        bridge.manager = self.manager
        bridge.log = lambda _message: None
        status = bridge._cmd_curator_status({})
        self.assertIn("running", status)
        result = bridge._cmd_curator_config({"curator_wave_interval": 30})
        self.assertEqual(self.settings.curator_wave_interval, 30.0)
        self.assertEqual(result["config"]["wave_interval"], 30.0)
        self.assertIsNotNone(self.manager.curator)


if __name__ == "__main__":
    unittest.main()
