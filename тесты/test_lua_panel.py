"""Offline checks for Mini App settings and the per-account Lua process."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from logic import lua_engine, lua_runtime, lua_settings, web_bridge


class LuaPanelTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.scripts = self.root / 'scripts' / 'lua'
        self.scripts.mkdir(parents=True)
        for context in (
            patch.dict(os.environ, RAKCRMP_DATA_DIR=tmp.name),
            patch.object(lua_settings, 'ROOT', self.root / 'old'),
            patch.object(lua_runtime, 'SCRIPT_DIR', str(self.scripts)),
        ):
            context.start()
            self.addCleanup(context.stop)
        self.bridge = web_bridge.WebBridge(SimpleNamespace(bots={}))
        self.script = self.scripts / 'example.lua'
        self.script.write_text('function on_tick() br.log("value=" .. tostring(br.setting("delay", 7))) end')

    def request(self, **args):
        data = self.bridge._execute("settings", {"lua": args})
        self.assertEqual(list(data), ['lua'])
        return data['lua']

    def save(self, data, **args):
        return self.request(save=data, revision=self.request(**args)['revision'], **args)

    def test_existing_defaults_and_limits(self):
        self.assertEqual(self.request()['limits'], dict(tick_ms=250, timeout_ms=2000,
                                                       events=1000, actions=32, timers=256))
        new = dict(tick_ms=125, timeout_ms=1500, events=50, actions=4, timers=8)
        self.save(new)
        self.assertEqual(lua_settings.launch_limits(), new)
        with patch.object(lua_runtime, 'lua_log_sink', return_value=lambda _: None), \
                patch.object(lua_engine, 'find_lua', return_value='lua'):
            runtime = lua_runtime.LuaRuntime(SimpleNamespace(bot_id=3), self.script)
            self.assertEqual(runtime.tick, .125)
            self.assertEqual(runtime.script.engine.call_timeout, 1.5)
            self.assertEqual(runtime.script.engine.max_actions, 4)
            for _ in range(50):
                self.assertTrue(runtime._enqueue('on_tick', {}))
            self.assertFalse(runtime._enqueue('on_tick', {}))
            for _ in range(8):
                runtime.schedule(1, 'on_tick', {})
            with self.assertRaises(lua_engine.LuaScriptError):
                runtime.schedule(1, 'on_tick', {})

    def test_invalid_or_stale_update_preserves_saved_data(self):
        prev = self.request()
        new = dict(prev['limits'], tick_ms=500)
        self.save(new)
        with self.assertRaisesRegex(ValueError, 'изменились'):
            self.request(save=prev['limits'], revision=prev['revision'])
        for key, value in [('actions', True), ('tick_ms', 49), ('events', 1001),
                           ('timeout_ms', 5001), ('timers', '20'), ('unknown', 0)]:
            with self.assertRaises(ValueError):
                self.save(dict(new, **{key: value}))
        self.assertEqual(self.request()['limits'], new)
        with patch.object(os, 'replace', side_effect=OSError):
            with self.assertRaises(ValueError):
                self.save(prev['limits'])
        self.assertEqual(self.request()['limits'], new)

    def test_file_boundaries(self):
        (self.scripts/'link.lua').symlink_to(self.script)
        self.assertEqual(self.request()['scripts'], ['example.lua'])
        for name in ['no.lua', '../example.lua', 'link.lua', 'a/b.lua', None]:
            with self.assertRaises(ValueError):
                self.request(script=name)
        for values in [{'x':'x' * 17000}, {str(i):i for i in range(65)},
                       {'  ':2}, {'x':float('inf')}, {'a':[[[[[[[1]]]]]]]}]:
            with self.assertRaises(ValueError):
                self.save(dict(enabled=True, values=values), script=self.script.name)
        self.assertEqual(lua_settings.load_settings(self.script), {})
        (self.root/'.lua-settings').symlink_to(self.scripts)
        with self.assertRaises(ValueError):
            self.request(script=self.script.name)

    def test_legacy_and_disabled_values(self):
        legacy = lua_settings.ROOT/'.lua-settings'/'example.lua.json'
        legacy.parent.mkdir(parents=True)
        legacy.write_text(json.dumps({'delay':5, 'active':False}))
        options = dict(script=self.script.name)
        self.assertEqual(self.request(**options)['values'], {'delay':5,'active':False})
        values = {'delay':3.5, 'route':['A', 'Б'], 'skip':False}
        self.save(dict(enabled=False, values=values), **options)
        self.assertEqual(lua_settings.load_settings(self.script), {})
        self.assertEqual(self.request(**options)['values'], values)
        self.save(dict(enabled=True, values=values), **options)
        self.assertEqual(lua_settings.load_settings(self.script), values)
        self.assertEqual(lua_settings.load_settings('other.lua'), {})

    @unittest.skipUnless(lua_engine.find_lua(), 'Requires Lua 5.4')
    def test_running_script_receives_updates(self):
        log = []
        script = lua_engine.LuaScript(self.script, armed=False, log=log.append)
        try:
            script.load()
            for enabled, expected in [(True, 11), (False, 7)]:
                self.save(dict(enabled=enabled, values={'delay':11}), script=self.script.name)
                script.tick()
                self.assertIn('value=' + str(expected), log[-1])
        finally:
            script.close(force=True)
