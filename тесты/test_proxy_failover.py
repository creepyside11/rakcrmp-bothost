import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from bot import BotManager
from logic.web_bridge import WebBridge


OLD = "socks5://127.0.0.1:10001"
NEW = "socks5://127.0.0.1:10002"


class ProxyFailoverTests(unittest.TestCase):
    def setUp(self):
        self.manager = BotManager.__new__(BotManager)
        self.account = SimpleNamespace(
            bot_id=1, nickname="Account", proxy=OLD, proxy_node="old",
            is_banned=False, stopping=False,
            _connection_lock=threading.RLock(), _proxy_recovery_armed=True,
            _proxy_check_failures=0, status="В игре",
            session=SimpleNamespace(connected=True),
            stop=Mock(), start=Mock(), add_log=Mock(),
        )
        self.manager._lock = threading.Lock()
        self.manager.bots = {1: self.account}
        self.manager.save_accounts = Mock()
        self.pool = Mock()
        self.manager.proxy_pool = self.pool
        self.pool.is_banned.return_value = False
        self.pool.transport_ok.side_effect = lambda url: url == NEW
        self.pool.socks_url_for.return_value = NEW
        self.pool.usable.return_value = [
            SimpleNamespace(proxy_url=NEW, node=SimpleNamespace(key="new", name="Backup"))
        ]

    def test_confirmed_transport_failure_saves_backup_and_reconnects(self):
        self.manager._proxy_watch_pass()
        self.account.stop.assert_not_called()
        self.manager._proxy_watch_pass()
        self.assertEqual((self.account.proxy, self.account.proxy_node), (NEW, "new"))
        self.manager.save_accounts.assert_called_once_with(force=True)
        self.account.stop.assert_called_once()
        self.account.start.assert_called_once()
        self.manager._proxy_watch_pass()
        self.account.start.assert_called_once()

    def test_stopped_and_server_rejected_accounts_are_not_rotated(self):
        self.account._proxy_recovery_armed = False
        self.manager._proxy_watch_pass()
        self.account._proxy_recovery_armed = True
        self.account._proxy_recovery_blocked = True
        self.manager._proxy_watch_pass()
        self.pool.transport_ok.assert_not_called()
        self.account.start.assert_not_called()

    def test_missing_backup_keeps_original_proxy(self):
        self.pool.usable.return_value = []
        self.manager._proxy_watch_pass()
        self.manager._proxy_watch_pass()
        self.assertEqual(self.account.proxy, OLD)
        self.account.stop.assert_not_called()
        self.account.start.assert_not_called()

    def test_transport_recovers_without_changing_node(self):
        self.account.status = "Прокси не работает: таймаут"
        self.account.session.connected = False
        self.pool.transport_ok.return_value = True
        self.pool.transport_ok.side_effect = None
        self.manager._proxy_watch_pass()
        self.assertEqual(self.account.proxy, OLD)
        self.account.stop.assert_not_called()
        self.account.start.assert_called_once()

    def test_interactive_change_restarts_only_an_active_account(self):
        self.manager.resolve_proxy = Mock(return_value=NEW)
        self.pool.node_for_proxy.return_value = SimpleNamespace(key="new")
        self.pool.verify_before_connect.return_value = (True, "")
        self.assertTrue(self.manager.set_bot_proxy(1, NEW, reconnect=True))
        self.assertEqual(self.account.proxy_node, "new")
        self.account.start.assert_called_once()
        self.account.stopping = True
        self.assertTrue(self.manager.set_bot_proxy(1, "none", reconnect=True))
        self.assertEqual(self.account.proxy, "")
        self.account.start.assert_called_once()

    def test_persistence_failure_preserves_running_connection(self):
        self.manager.save_accounts.side_effect = OSError("disk unavailable")
        with self.assertRaises(OSError):
            self.manager.set_bot_proxy(1, "none", reconnect=True)
        self.assertEqual((self.account.proxy, self.account.proxy_node), (OLD, "old"))
        self.account.stop.assert_not_called()

    def test_web_selection_resolves_exact_node_for_current_account(self):
        bridge = WebBridge.__new__(WebBridge)
        bridge.manager = self.manager
        bridge._project_payload = Mock(return_value={"key": "current"})
        self.manager.set_bot_proxy = Mock(return_value=True)
        self.pool.find_node.return_value = SimpleNamespace(key="new")
        args = {"id": 1, "nickname": "Account", "node": "new", "reconnect": True}
        with self.assertRaisesRegex(ValueError, "Аккаунт или проект изменился"):
            bridge._cmd_proxy_bot({**args, "project": "previous"})
        self.manager.set_bot_proxy.assert_not_called()
        bridge._cmd_proxy_bot({**args, "project": "current"})
        self.manager.set_bot_proxy.assert_called_once_with(1, NEW, reconnect=True)


if __name__ == "__main__":
    unittest.main()
