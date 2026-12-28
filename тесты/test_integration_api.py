"""HTTP and filesystem bridge tests. No network access outside the loopback server."""

import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

import projects
import br_servers
from logic import web_bridge
from logic.vpn_sub import VpnNode
from web.auth import Auth
from web.server import App, Handler, PanelServer


class Manager:
    def __init__(self):
        self.bots = {}
        self.project = projects.active_project()
        self.settings = SimpleNamespace(default_task="quest", batch_limit=5)
        self.calls = []
        self.saved = False

    def add_bot(self, server, nickname, password, default_task, proxy=""):
        number = len(self.bots) + 1
        self.calls.append(("add", server))
        bot = SimpleNamespace(
            bot_id=number, nickname=nickname or f"Random_{number}", password=password,
            server_name="RED", default_task_name=default_task, task_locked="", is_banned=False,
            proxy=proxy, proxy_node="", status="В игре", account_tail=[],
        )
        bot.set_task = lambda task: setattr(bot, "default_task_name", task)
        self.bots[number] = bot
        return bot

    def start_bot(self, number):
        self.calls.append(("start", number))

    def stop_bot(self, number):
        self.calls.append(("stop", number))

    def save_accounts(self, force=False):
        self.saved = True


class IntegrationAPI(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "auth.json"
        self.auth = Auth(str(self.path))
        self.session = {"X-Rak-Token": self.auth.start_session()}
        self.manager = Manager()
        self.project = self.manager.project.key
        for name in ("BASE_DIR", "INBOX", "OUTBOX", "STATE_FILE"):
            control = patch.object(web_bridge, name, str(self.path.parent / name))
            control.start()
            self.addCleanup(control.stop)
        self.bridge = web_bridge.WebBridge(self.manager)
        self.addCleanup(self.bridge.stop)
        web_bridge._ensure_dirs()
        stop = threading.Event()

        def run():
            while not stop.wait(.005):
                self.bridge._drain()

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 1)
        self.addCleanup(stop.set)
        self.server = PanelServer(("127.0.0.1", 0), Handler)
        self.server.app = App(self.auth, hosted=True, password_login=False)
        thread = threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        online = patch("br_servers.get_servers", return_value=[
            {"id": 2, "name": "GREEN", "online": 0, "maxonline": 90, "ip": "private"},
            {"id": 1, "name": "RED", "online": 20, "maxonline": 100}])
        online.start()
        self.addCleanup(online.stop)

    def call(self, path, body=None, headers=None, status=200, method=None, raw=None):
        headers = dict(headers if headers is not None else self.bearer)
        if body is not None:
            raw = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        with closing(http.client.HTTPConnection(*self.server.server_address, timeout=7)) as conn:
            conn.request(method or ("GET" if raw is None else "POST"), "/api/" + path,
                         body=raw, headers=headers)
            response = conn.getresponse()
            data = json.loads(response.read())
            self.assertEqual(status, response.status, data)
            self.assertEqual("no-store", response.getheader("Cache-Control"))
            if status >= 400 and path.startswith(("v1/", "access-key")):
                self.assertFalse(data["ok"])
                self.assertTrue(data["code"])
            return data

    def issue(self):
        data = self.call("access-key/create", {}, self.session, 201)
        self.bearer = {"Authorization": "Bearer " + data["secret"]}
        return data

    def test_key_issued_once_persists_rotates_and_revokes(self):
        self.assertIsNone(self.call("access-key", headers=self.session)["key"])
        data = self.issue()
        self.assertNotIn(data["secret"], self.path.read_text())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertTrue(Auth(str(self.path)).check_api_key(data["secret"]))
        self.assertEqual(self.call("access-key", headers=self.session), {"ok": True, "key": data["key"]})
        self.assertNotIn("digest", data["key"])
        self.call("access-key/create", {}, self.session, 409)
        key_id = {"id": data["key"]["id"]}
        updated = self.call("access-key/rotate", key_id, self.session, 201)
        self.call("v1/bots", status=401)
        self.bearer = {"Authorization": "Bearer " + updated["secret"]}
        self.call("access-key/revoke", key_id, self.session, 409)
        self.call("v1/bots")
        self.call("access-key/revoke", {"id": updated["key"]["id"]}, self.session)
        self.call("v1/bots", status=401)
        self.assertFalse(Auth(str(self.path)).check_api_key(updated["secret"]))

    def test_no_session_or_legacy_token_escalation(self):
        with patch.dict(os.environ, {"PANEL_TOKEN": "read-only"}):
            legacy = {"X-Panel-Token": "read-only"}
            for headers in ({}, legacy, self.session):
                self.call("v1/bots", {"server": 1}, headers, 401)
            self.call("access-key/create", {}, legacy, 401)
            self.call("access-key/create", raw="{}", headers=self.session, status=415)
            data = self.issue()
            self.call("access-key", status=401)
            self.call("access-key/create", {}, status=401)
            self.call("start", {"id": 1}, status=401)
            self.call("v1/bots?access_token=" + data["secret"], headers={}, status=401)
            self.call("v1/bots/1/delete", {}, status=404)
            self.call("v1/bots/1/start", status=405)
            self.assertFalse(self.manager.calls)

    def test_named_random_accounts_and_safe_bot_list(self):
        self.issue()
        first = self.call("v1/bots", {"server": "RED", "nickname": "Alpha_One",
                                     "task": "mine", "password": "no_echo"}, status=201)
        self.assertEqual(first["project"], self.project)
        self.assertEqual(first["bots"][0]["task"], "mine")
        self.assertNotIn("no_echo", str(first))
        self.call("v1/bots", {"server": 1, "nickname": "alpha_one"}, status=409)
        self.call("v1/bots", {"server": 1}, status=201)
        result = self.call("v1/bots")
        self.assertNotIn("proxy", str(result))
        self.assertNotIn("no_echo", str(result))
        self.assertEqual([b["nickname"] for b in result["bots"]], ["Alpha_One", "Random_2"])
        self.assertEqual(result["bots"][1]["task"], "quest")
        self.assertEqual(self.manager.calls, [("add", "1"), ("add", "1")])

    def test_batch_and_partial_result(self):
        self.issue()
        with patch("web.integration.time", wraps=time) as clock:
            clock.sleep.side_effect = lambda _: None
            self.assertEqual(len(self.call("v1/bots", {"server": "1", "count": 2}, status=201)["bots"]), 2)
            result = self.call("v1/bots", {"server": 1, "nicknames": ["Named", "Random_2", "Last"]},
                               status=207)
            self.assertEqual(clock.sleep.call_count, 2)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "duplicate_nickname")
        self.assertEqual(result["failed_index"], 1)
        self.assertEqual(result["bots"][0]["nickname"], "Named")
        self.assertEqual(len(self.manager.bots), 3)

    def test_control_tasks_and_project_isolation(self):
        self.issue()
        bot = self.manager.add_bot("1", "One", "", "lvl")
        self.call("v1/bots/1/start", method="POST", status=202)
        self.call("v1/bots/1/stop", {})
        self.assertEqual(self.manager.calls[-2:], [("start", 1), ("stop", 1)])
        self.assertIn("quest", self.call("v1/tasks")["tasks"])
        self.call("v1/bots/1/task", {"task": "quest"})
        self.assertEqual(bot.default_task_name, "quest")
        self.assertTrue(self.manager.saved)
        bot.task_locked = "ad"
        bot.is_banned = True
        self.call("v1/bots/1/task", {"task": "mine"}, status=409)
        self.call("v1/bots/1/start", {}, status=409)
        self.call("v1/bots/9/stop", {}, status=404)
        self.call("v1/bots/1/task", {"task": "bad"}, status=400)
        self.call("v1/bots/1/stop", {}, {**self.bearer, "X-Rak-Project": "other"}, 409)
        self.manager.project = SimpleNamespace(key="other")
        self.call("v1/bots/1/stop", {}, status=409)
        self.assertEqual(self.manager.calls.count(("stop", 1)), 1)

    def test_log_scope_redaction_and_limit(self):
        key = self.issue()["secret"]
        first = self.manager.add_bot("1", "One", "pAssWord", "lvl")
        second = self.manager.add_bot("1", "Two", "", "lvl")
        first.account_tail = ["old", "login pAssWord", key, "token=abc"]
        second.account_tail = ["private"]
        data = self.call("v1/bots/1/logs?limit=3")
        self.assertEqual(len(data["lines"]), 3)
        for hidden in ["private", "old", "pAssWord", key, "abc"]:
            self.assertNotIn(hidden, str(data))
        self.call("v1/bots/9/logs", status=404)
        for query in ("limit=201", "limit=-1", "limit=0", "limit=1&limit=2", "file=x"):
            self.call("v1/bots/1/logs?" + query, status=400)

    def test_servers_and_rejected_inputs(self):
        self.issue()
        with patch("br_servers.get_servers", return_value=[{"id": "01", "name": "RED"}]):
            self.assertEqual(br_servers.find_server("1")["name"], "RED")
        servers = self.call("v1/servers")["servers"]
        self.assertEqual([s["id"] for s in servers], [1, 2])
        self.assertNotIn("ip", servers[1])
        self.assertEqual(self.call("v1/servers?id=2")["servers"][0]["online"], 0)
        self.call("v1/servers?id=3", status=404)
        for bad in [{"count": True}, {"count": 0}, {"count": 6}, {"nickname": ""},
                    {"nickname": "One", "count": 2}, {"nicknames": ["A", "a"]},
                    {"nicknames": [None]}, {"task": "not-a-task"}, {"server": False},
                    {"password": None}, {"proxy": "secret"}]:
            self.call("v1/bots", {"server": 1, **bad}, status=400)
        self.call("v1/bots", {"server": 3}, status=422)
        self.call("v1/bots", [], status=400)
        self.call("v1/bots", raw="{" * 20000, status=413)
        self.call("v1/bots", raw="{}", status=415)
        self.assertFalse(self.manager.calls)

    def test_pool_selection_for_new_and_existing_accounts(self):
        self.issue()
        self.assertEqual(self.call("v1/connections")["connections"], [])
        proxy = VpnNode("Office", "socks5", "local", 1080, login="private", password="secret")
        vpn = VpnNode("West", "vless", "host", 443, login="uuid-secret", raw="vless://private")
        nodes = [proxy, vpn]
        working = [SimpleNamespace(node=n, checked_at=123, latency_ms=12) for n in nodes]
        self.manager.proxy_pool = SimpleNamespace(
            nodes=lambda: nodes, usable=lambda: working, is_banned=lambda key: False,
            socks_url_for=lambda node: "socks5://private:secret@local:1080" if node is proxy else "socks5://localhost:9000")
        rows = self.call("v1/connections")["connections"]
        self.assertEqual([r["type"] for r in rows], ["proxy", "vpn"])
        self.assertNotIn("private", str(rows))
        self.assertNotIn("secret", str(rows))
        selected = rows[1]["id"]
        created = self.call("v1/bots", {"server": 1, "connection": selected}, status=201)
        self.assertEqual(created["bots"][0]["connection"], selected)
        bot = self.manager.bots[1]
        self.assertEqual(bot.proxy_node, vpn.key)
        self.assertEqual(bot.proxy, "socks5://localhost:9000")

        def change(number, url, reconnect):
            self.assertTrue(reconnect)
            self.assertEqual(number, 1)
            bot.proxy, bot.proxy_node = ("", "") if url == "direct" else (url, "")
            return True

        self.manager.set_bot_proxy = change
        route = "v1/bots/1/connection"
        self.call(route, {"connection": rows[0]["id"]})
        self.assertEqual(self.call("v1/bots")["bots"][0]["connection"], rows[0]["id"])
        self.assertNotIn("secret", str(self.call("v1/bots")))
        working.pop()
        self.call(route, {"connection": selected}, status=409)
        self.assertEqual(bot.proxy_node, proxy.key)
        self.call("v1/bots", {"server": 1, "connection": selected}, status=409)
        self.assertEqual(len(self.manager.bots), 1)
        self.call(route, {"connection": "socks5://example"}, status=400)
        self.assertEqual(self.call(route, {"connection": "direct"})["bot"]["connection"], "direct")

    def test_contract_uses_public_examples_and_no_secret(self):
        key = self.issue()["secret"]
        contract = self.call("v1/openapi.json", headers={})
        self.assertNotIn(key, json.dumps(contract))
        self.assertEqual(10, sum(len(item) for item in contract["paths"].values()))
        self.assertEqual(contract["security"], [{"bearerAuth": []}])
        with patch.object(web_bridge, "submit", return_value={"ok": False, "error": "secret"}):
            self.assertNotIn("secret", str(self.call("v1/bots", status=503)))
        with patch.object(self.server.app, "allow_attempt", return_value=False):
            self.call("v1/bots", status=429)
