"""Мост между веб-панелью и живым процессом бота.

Панель — отдельный процесс на своём порту. Она НЕ импортирует bot.py и не
поднимает второй менеджер: второй менеджер полез бы в accounts.json и в те
же аккаунты, а два клиента на одном нике — это кик «уже в сети» и драка за
файл реестра.

Вместо этого панель кладёт JSON-команды в очередь, а бот забирает их своим
потоком и исполняет теми же методами менеджера, которыми пользуется
Telegram-контроллер. Запущенные сессии при этом не трогаются: команда либо
касается конкретного бота, либо это чтение.

Файлы:

    _web/inbox/   <id>.json   — команды, ждущие исполнения
    _web/outbox/  <id>.json   — ответы на них
    _web/state.json           — снимок состояния (пишет бот, читает панель)

Команда:
    {"id": "...", "cmd": "list", "args": {...}, "ts": 1234567.8}

Ответ:
    {"id": "...", "ok": true, "result": ..., "error": null}
"""

from __future__ import annotations

import json
import os
import threading
import time
import traceback
import uuid
from runtime_paths import runtime_path

BASE_DIR = runtime_path("_web")
INBOX = os.path.join(BASE_DIR, "inbox")
OUTBOX = os.path.join(BASE_DIR, "outbox")
STATE_FILE = os.path.join(BASE_DIR, "state.json")

# Сколько живёт файл команды, прежде чем считаться мусором.
STALE_SECONDS = 120.0
# Как часто бот проверяет очередь и обновляет снимок.
POLL_INTERVAL = 0.5
SNAPSHOT_INTERVAL = 2.0


def _ensure_dirs() -> None:
    for path in (BASE_DIR, INBOX, OUTBOX):
        os.makedirs(path, exist_ok=True)


def _write_atomic(path: str, payload: dict) -> None:
    tmp = f"{path}.tmp.{os.getpid()}"
    # Commands may contain an account password. Keep the queue owner-only.
    with open(tmp, "w", encoding="utf-8",
              opener=lambda name, flags: os.open(name, flags, 0o600)) as fh:
        json.dump(payload, fh, ensure_ascii=False)
    os.replace(tmp, path)


def submit(cmd: str, args: dict | None = None, timeout: float = 20.0) -> dict:
    """Положить команду в очередь и дождаться ответа. Используется панелью."""
    _ensure_dirs()
    cmd_id = uuid.uuid4().hex
    path = os.path.join(INBOX, f"{cmd_id}.json")
    _write_atomic(path, {
        "id": cmd_id,
        "cmd": cmd,
        "args": args or {},
        "ts": time.time(),
    })

    reply_path = os.path.join(OUTBOX, f"{cmd_id}.json")
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        if os.path.exists(reply_path):
            try:
                with open(reply_path, encoding="utf-8") as fh:
                    reply = json.load(fh)
            except Exception:
                time.sleep(0.05)
                continue
            try:
                os.unlink(reply_path)
            except OSError:
                pass
            return reply
        time.sleep(0.05)

    try:
        os.unlink(path)
    except OSError:
        pass
    return {"id": cmd_id, "ok": False, "result": None,
            "error": "бот не ответил за отведённое время"}



def _as_bool(value) -> bool:
    """Флаг из JSON/формы: панель шлёт bool, но строка тоже бывает."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "да")
    return bool(value)


def _start_vpn_refresh(pool) -> None:
    """Проверить узлы в фоне, не задерживая ответ панели."""
    import threading

    def _worker():
        try:
            pool.refresh()
        except Exception as exc:
            print(f"[ПРОКСИ] фоновая проверка после добавления упала: {exc!r}", flush=True)

    try:
        threading.Thread(target=_worker, daemon=True).start()
    except Exception:
        pass

class WebBridge:
    """Сторона бота: читает очередь, исполняет, пишет снимок состояния."""

    def __init__(self, manager, *, log=None):
        self.manager = manager
        self.log = log or (lambda _m: None)
        self.running = False
        self._thread = None
        self._last_snapshot = 0.0
        self._lock = threading.Lock()
        from logic.manual_web import ManualWeb
        self.manual = ManualWeb(manager)

    def start(self) -> None:
        if self.running:
            return
        _ensure_dirs()
        self._sweep()
        self.running = True
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="web-bridge")
        self._thread.start()
        self.log(f"[WEB] мост панели запущен, очередь {INBOX}")

    def stop(self) -> None:
        self.running = False
        self.manual.close()

    def _sweep(self) -> None:
        """Убрать протухшие файлы: панель могла умереть, не дождавшись."""
        now = time.time()
        for folder in (INBOX, OUTBOX):
            try:
                names = os.listdir(folder)
            except OSError:
                continue
            for name in names:
                if not name.endswith(".json"):
                    continue
                path = os.path.join(folder, name)
                try:
                    if now - os.path.getmtime(path) > STALE_SECONDS:
                        os.unlink(path)
                except OSError:
                    pass

    def _loop(self) -> None:
        while self.running:
            try:
                self._drain()
                if time.time() - self._last_snapshot >= SNAPSHOT_INTERVAL:
                    self._last_snapshot = time.time()
                    self._snapshot()
            except Exception as exc:
                self.log(f"[WEB] мост: {exc!r}")
            time.sleep(POLL_INTERVAL)

    def _drain(self) -> None:
        try:
            names = sorted(os.listdir(INBOX))
        except OSError:
            return
        for name in names:
            if not name.endswith(".json"):
                continue
            path = os.path.join(INBOX, name)
            try:
                with open(path, encoding="utf-8") as fh:
                    request = json.load(fh)
            except Exception:
                # Недописанный или битый файл: не трогаем, уберёт sweep.
                continue
            try:
                os.unlink(path)
            except OSError:
                continue

            cmd_id = request.get("id") or name[:-5]
            try:
                result = self._execute(request.get("cmd"), request.get("args") or {})
                reply = {"id": cmd_id, "ok": True, "result": result, "error": None}
            except Exception as exc:
                reply = {"id": cmd_id, "ok": False, "result": None,
                         "error": f"{exc}"}
                self.log(f"[WEB] команда {request.get('cmd')} упала: "
                         f"{traceback.format_exc(limit=3)}")
            try:
                _write_atomic(os.path.join(OUTBOX, f"{cmd_id}.json"), reply)
            except OSError as exc:
                self.log(f"[WEB] ответ не записался: {exc!r}")

    # --- исполнение ---------------------------------------------------

    def _execute(self, cmd: str, args: dict):
        handler = getattr(self, f"_cmd_{cmd}", None)
        if handler is None:
            raise ValueError(f"неизвестная команда: {cmd}")
        with self._lock:
            return handler(args)

    def _manual_bot(self, args):
        bot = self.manager.bots.get(int(args['id']))
        if bot is None: raise ValueError('аккаунт не найден')
        return bot

    def _cmd_manual_start(self,args):
        bot=self._manual_bot(args);self.manual.begin(bot);return {'ok':True}

    def _cmd_manual_stop(self,args):
        bot=self._manual_bot(args);self.manual.stop(bot);return {'ok':True}

    def _cmd_manual_state(self,args):
        return self.manual.state(self._manual_bot(args))

    def _cmd_manual_chat(self,args):
        self.manual.chat(self._manual_bot(args),args.get('text',''));return {'ok':True}

    def _cmd_manual_answer(self,args):
        self.manual.answer(self._manual_bot(args),args);return {'ok':True}

    def _cmd_ping(self, args):
        return {"pong": True, "pid": os.getpid()}

    def _cmd_list(self, args):
        return {"bots": self._bots_payload(), "project": self._project_payload()}

    def _cmd_api_v1(self, args):
        from logic.integration_api import execute, ApiError

        try:
            return execute(self, args)
        except ApiError as exc:
            return {"error": str(exc), "code": exc.code, "status": exc.status}

    def _cmd_account_logs(self, args):
        from logic import account_log

        bot = self._manual_bot(args)
        project = getattr(getattr(self.manager, "project", None), "key", "")
        if args.get("project") != project or args.get("nickname") != bot.nickname:
            raise ValueError("Аккаунт или проект изменился. Откройте логи заново.")
        limit = max(1, min(account_log.MAX_LINES, int(args.get("limit", account_log.MAX_LINES))))
        path = getattr(bot, "account_log_file", None)
        lines = account_log.read(path, limit) if path is not None else []
        if not lines:
            lines = list(getattr(bot, "account_tail", ()))[-limit:]
        return {"lines": lines}

    def _project_payload(self) -> dict:
        """Активный проект для панели: имя, ключ, файл реестра."""
        project = getattr(self.manager, "project", None)
        if project is None:
            return {}
        payload = project.as_dict()
        payload["accounts_file"] = os.path.basename(
            getattr(self.manager, "accounts_file", "") or "")
        return payload

    def _cmd_switch_project(self, args):
        """Переключить проект из панели.

        Идёт синхронно и может занять секунды: менеджер сохраняет реестр,
        останавливает ботов и поднимает аккаунты нового проекта. Панель
        шлёт команду и ждёт — она это умеет, в отличие от молчаливого
        переключения, после которого непонятно, что стало с фермой.
        """
        key = str(args.get("project") or args.get("key") or "").strip()
        if not key:
            raise ValueError("не указан проект")
        # KeyError несёт кавычки в тексте, а это сообщение уходит прямо в
        # панель — переводим в нормальную фразу.
        try:
            report = self.manager.switch_project(key)
        except KeyError:
            raise ValueError(f"неизвестный проект: {key}")
        payload = self._project_payload()
        return {
            "changed": bool(report.get("changed")),
            "stopped": int(report.get("stopped") or 0),
            "loaded": int(report.get("loaded") or 0),
            "project": payload,
            "previous": report.get("previous") or {},
        }

    def _cmd_start(self, args):
        bot_id = int(args["id"])
        bot = self.manager.bots.get(bot_id)
        if bot is None:
            raise ValueError(f"бот #{bot_id} не найден")
        self.manager.start_bot(bot_id)
        return {"started": bot_id}

    # --- пачки -------------------------------------------------------
    #
    # Панель умеет выделять несколько аккаунтов. Каждая команда ниже
    # принимает список id и запускает работу в своём потоке: мост живёт
    # в потоке бота, и ждать в нём полсотни подключений нельзя — панель
    # отвалилась бы по таймауту, а бот перестал бы отвечать на всё
    # остальное.

    def _ids(self, args) -> list[int]:
        raw = args.get("ids")
        if raw is None and args.get("id") is not None:
            raw = [args["id"]]
        if not isinstance(raw, (list, tuple)):
            raise ValueError("нужен список ids")
        ids = []
        for value in raw:
            try:
                ids.append(int(value))
            except (TypeError, ValueError):
                continue
        if not ids:
            raise ValueError("пустой список ids")
        return ids

    def _bulk(self, ids: list[int], action: str, name: str) -> dict:
        known = [i for i in ids if i in self.manager.bots]

        def run():
            for bot_id in known:
                try:
                    action(bot_id)
                except Exception as exc:
                    self.log(f"[WEB] {name} #{bot_id}: {exc!r}")

        threading.Thread(target=run, daemon=True,
                         name=f"web-bulk-{name}").start()
        return {"queued": known, "count": len(known),
                "skipped": [i for i in ids if i not in known]}

    def _cmd_start_many(self, args):
        ids = self._ids(args)
        return self._bulk(ids, self.manager.start_bot, "start")

    def _cmd_stop_many(self, args):
        ids = self._ids(args)
        return self._bulk(ids, self.manager.stop_bot, "stop")

    def _cmd_delete_many(self, args):
        ids = self._ids(args)
        return self._bulk(ids, self.manager.delete_bot, "delete")

    def _cmd_stats(self, args):
        """Обновить уровень и опыт через /mm. Работает в фоне."""
        from logic import stats as stats_mod

        ids = self._ids(args) if (args.get("ids") or args.get("id")) else [
            b.bot_id for b in list(self.manager.bots.values())
        ]
        queued = []
        for bot_id in ids:
            bot = self.manager.bots.get(bot_id)
            if bot is None or not bot.session or not bot.session.connected:
                continue

            def run(target=bot):
                try:
                    stats_mod.refresh(target, log=self.log)
                except Exception as exc:
                    self.log(f"[WEB] статистика #{target.bot_id}: {exc!r}")

            threading.Thread(target=run, daemon=True,
                             name=f"web-stats-{bot_id}").start()
            queued.append(bot_id)
        return {"queued": queued, "count": len(queued)}

    def _cmd_real_world(self, args):
        """Вывести ботов в общий мир: спавн плюс проверка стрима."""
        from logic import real_world

        ids = self._ids(args) if (args.get("ids") or args.get("id")) else [
            b.bot_id for b in list(self.manager.bots.values())
        ]
        queued = []
        for bot_id in ids:
            bot = self.manager.bots.get(bot_id)
            if bot is None or not bot.session or not bot.session.connected:
                continue
            real_world.ensure_async(bot, log=self.log)
            queued.append(bot_id)
        return {"queued": queued, "count": len(queued)}


    def _cmd_stop(self, args):
        bot_id = int(args["id"])
        bot = self.manager.bots.get(bot_id)
        if bot is None:
            raise ValueError(f"бот #{bot_id} не найден")
        self.manager.stop_bot(bot_id)
        return {"stopped": bot_id}

    def _cmd_restart(self, args):
        bot_id = int(args["id"])
        self.manager.stop_bot(bot_id)
        time.sleep(1.0)
        self.manager.start_bot(bot_id)
        return {"restarted": bot_id}

    def _cmd_goto(self, args):
        bot_id = int(args["id"])
        bot = self.manager.bots.get(bot_id)
        if bot is None or not bot.api or not bot.session or not bot.session.connected:
            raise ValueError(f"бот #{bot_id} не подключён")
        x, y, z = (float(args[k]) for k in ("x", "y", "z"))
        mode = str(args.get("mode") or "walk")
        movement_id = bot.api.MoveToCoord(x, y, z, mode=mode)
        return {"movement_id": movement_id, "target": [x, y, z], "mode": mode}

    def _cmd_delta_goto(self, args):
        import threading
        from logic.delta_teleport import DeltaTeleport, SAFE_SPEED, step_for_speed

        bot_id = int(args["id"])
        bot = self.manager.bots.get(bot_id)
        if bot is None or not bot.api or not bot.session or not bot.session.connected:
            raise ValueError(f"бот #{bot_id} не подключён")
        target = tuple(float(args[k]) for k in ("x", "y", "z"))
        session = bot.session
        add_log = getattr(bot, "add_log", None) or (lambda _m: None)

        def where():
            try:
                pos = bot.api.getbotposition()
                return f"{float(pos[0]):.1f}, {float(pos[1]):.1f}, {float(pos[2]):.1f}"
            except Exception:
                return "координат нет"

        add_log(f"[ПАНЕЛЬ] delta-переход на "
                f"{target[0]:.1f}, {target[1]:.1f}, {target[2]:.1f} · от {where()}")
        engine = DeltaTeleport(
            session.players.bot,
            bot.api._delta_sync_sender,
            step=step_for_speed(SAFE_SPEED, 0.02),
            interval=0.02,
            velocity_mode="consistent",
            jitter=0.0,
            settle_packets=1,
            abort_check=lambda: not session.connected,
        )
        def run():
            was_enabled = bool(getattr(session.sync, "enabled", False))
            if was_enabled:
                session.sync.stop()
            try:
                result = engine.run(target)
                add_log(f"[ПАНЕЛЬ] delta-переход {result.get('status')}: "
                        f"{result.get('distance', 0):.0f} м за "
                        f"{result.get('elapsed', 0):.0f} с · сейчас {where()}")
            except Exception as exc:
                add_log(f"[ПАНЕЛЬ] delta-переход упал: {type(exc).__name__}: {exc}")
            finally:
                if was_enabled and session.connected:
                    session.sync.start()
        threading.Thread(target=run, daemon=True, name=f"agent-delta-goto-{bot_id}").start()
        return {"started": True, "target": list(target), "speed": SAFE_SPEED}

    def _cmd_unban(self, args):
        bot_id = int(args["id"])
        self.manager.unban_bot(bot_id)
        return {"unbanned": bot_id}

    def _cmd_delete(self, args):
        bot_id = int(args["id"])
        self.manager.delete_bot(bot_id)
        return {"deleted": bot_id}

    def _cmd_task(self, args):
        bot_id = int(args["id"])
        task = str(args.get("task") or "lvl")
        bot = self.manager.bots.get(bot_id)
        if bot is None:
            raise ValueError(f"бот #{bot_id} не найден")
        locked = getattr(bot, "task_locked", "") or ""
        if locked and str(task).strip().lower() != locked:
            raise ValueError(
                f"Аккаунт закреплён за режимом «{locked}» — сменить задачу нельзя"
            )
        note = bot.set_task(task)
        self.manager.save_accounts()
        return {"task": task, "note": note}

    def _cmd_add(self, args):
        # "none" — это «своё IP». Без нормализации строка "none" уехала бы
        # в bot.proxy, и бот пытался бы подключиться к прокси с именем none.
        raw_proxy = str(args.get("proxy") or "").strip()
        node_key = str(args.get("node") or "").strip()
        if node_key:
            pool = getattr(self.manager, "proxy_pool", None)
            node = pool.find_node(node_key) if pool else None
            if node is None:
                raise ValueError("узел не найден")
            raw_proxy = pool.socks_url_for(node) or ""
            if not raw_proxy:
                raise ValueError(f"{node.name}: узел не поднялся (нужен мост)")
        if raw_proxy.lower() in ("none", "off", "direct", "-"):
            raw_proxy = ""
        bot = self.manager.add_bot(
            str(args["server"]),
            str(args.get("nickname") or ""),
            str(args.get("password") or ""),
            default_task=str(args.get("task") or "lvl"),
            proxy=raw_proxy,
        )
        if bot is None:
            raise ValueError("аккаунт не создан — проверь сервер и пароль")
        return {"id": bot.bot_id, "nickname": bot.nickname,
                "server": bot.server_name}

    def _cmd_proxy_bot(self, args):
        bot_id = int(args["id"])
        proxy = str(args.get("proxy") or "")
        if not args.get("reconnect") and not args.get("node"):
            if not self.manager.set_bot_proxy(bot_id, proxy):
                raise ValueError("прокси не годится")
            return {"id": bot_id, "proxy": proxy}

        project = str(args.get("project") or "")
        bot = self.manager.bots.get(bot_id)
        if (bot is None or str(args.get("nickname") or "") != bot.nickname
                or project != (self._project_payload().get("key") or "")):
            raise ValueError("Аккаунт или проект изменился. Открой настройки прокси заново.")
        node_key = str(args.get("node") or "")
        if node_key:
            pool = getattr(self.manager, "proxy_pool", None)
            node = pool.find_node(node_key) if pool else None
            if node is None or node.key != node_key or pool.is_banned(node_key):
                raise ValueError("Выбранный узел недоступен")
            proxy = pool.socks_url_for(node)
            if not proxy:
                raise ValueError("Не удалось запустить VPN-узел")
        ok = self.manager.set_bot_proxy(bot_id, proxy, reconnect=True)
        if not ok:
            raise ValueError("прокси не годится")
        return {"id": bot_id}

    def _cmd_proxy_all(self, args):
        proxy = str(args.get("proxy") or "")
        result = self.manager.apply_proxy_to_bots(
            proxy, bot_ids=args.get("ids"))
        return result

    def _cmd_goal_many(self, args):
        """Цель по уровню пачке аккаунтов. level=0 снимает цель."""
        ids = self._ids(args)
        level = args.get("level")
        if level is None:
            level = 0
        changed = self.manager.set_target_level(ids, level)
        return {"changed": changed, "count": len(changed), "level": int(level or 0)}

    def _cmd_add_many(self, args):
        """Создать партию аккаунтов, сразу с прокси.

        Прокси берётся одним из трёх способов:
        proxy — конкретная строка или имя сохранённого (на всех);
        node — узел пула (на всех, через мост);
        пусто и spread=true — рабочие узлы вразброс, как при запуске.
        """
        count = int(args.get("count") or 1)
        if count < 1:
            raise ValueError("количество должно быть больше нуля")
        server = str(args.get("server") or "").strip()
        if not server:
            raise ValueError("не указан сервер")

        proxies: list[str] = []
        pool = getattr(self.manager, "proxy_pool", None)
        node_key = str(args.get("node") or "").strip()
        raw = str(args.get("proxy") or "").strip()

        if node_key:
            node = pool.find_node(node_key) if pool else None
            if node is None:
                raise ValueError("узел не найден")
            url = pool.socks_url_for(node) or ""
            if not url:
                raise ValueError(f"{node.name}: узел не поднялся (нужен мост)")
            proxies = [url] * count
        elif raw and raw not in ("none", "spread"):
            proxies = [raw] * count
        elif raw == "spread" or args.get("spread"):
            if pool is not None:
                try:
                    spread = pool.rotate(count)
                except Exception:
                    spread = []
                proxies = [item for item in spread if item]

        created = self.manager.add_bots_batch(
            server, count,
            password=str(args.get("password") or ""),
            default_task=str(args.get("task") or "lvl"),
            proxies=proxies or None,
        )
        ok = [b for b in created if getattr(b, "nickname", None)]
        return {
            "count": len(ok),
            "ids": [b.bot_id for b in ok],
            "with_proxy": len([b for b in ok if getattr(b, "proxy", "")]),
        }

    def _cmd_proxy_many(self, args):
        """Прокси на выбранные аккаунты.

        Принимает либо готовую строку (proxy), либо ключ узла из пула
        (node). Во втором случае узел проходит через socks_url_for —
        для VLESS/VMess он поднимает мост и отдаёт локальный socks5.
        """
        ids = self._ids(args)
        raw = str(args.get("proxy") or "").strip()
        node_key = str(args.get("node") or "").strip()
        pool = getattr(self.manager, "proxy_pool", None)

        if node_key:
            node = pool.find_node(node_key) if pool else None
            if node is None:
                raise ValueError("узел не найден")
            raw = pool.socks_url_for(node) or ""
            if not raw:
                raise ValueError(
                    f"{node.name}: узел не поднялся (нужен мост sing-box)")
        if not raw:
            raise ValueError("не указан прокси")

        def run():
            for bot_id in ids:
                try:
                    self.manager.set_bot_proxy(bot_id, raw)
                except Exception as exc:
                    self.log(f"[WEB] proxy #{bot_id}: {exc!r}")

        threading.Thread(target=run, daemon=True,
                         name="web-bulk-proxy").start()
        return {"queued": ids, "count": len(ids)}

    def _cmd_vpn_status(self, args):
        if args.get("catalog") is True:
            return self._vpn_payload(per_page=None, only_usable=True)
        return self._vpn_payload(
            page=int(args.get("page") or 1),
            per_page=int(args.get("per_page") or 24),
            search=str(args.get("search") or ""),
            only_usable=bool(args.get("only_usable")),
        )

    def _cmd_vpn_refresh(self, args):
        pool = getattr(self.manager, "proxy_pool", None)
        if pool is None:
            raise ValueError("пул прокси не запущен")
        # Полная проверка — это подъём моста под каждый узел, минуты работы.
        # Держать мост всё это время нельзя: панель отвалится по таймауту и
        # покажет ошибку, хотя проверка идёт. Запускаем в фоне и отвечаем
        # сразу текущим списком — он обновится, когда проверка закончится.
        threading.Thread(target=self._refresh_vpn_bg, args=(pool,),
                         daemon=True, name="vpn-refresh").start()
        return self._vpn_payload(
            page=int(args.get("page") or 1),
            per_page=int(args.get("per_page") or 24),
        )

    def _refresh_vpn_bg(self, pool) -> None:
        try:
            pool.refresh()
        except Exception as exc:
            self.log(f"[ПРОКСИ] фоновая проверка упала: {exc}")

    def _cmd_vpn_ban(self, args):
        """Пометить адрес забаненным вручную."""
        pool = getattr(self.manager, "proxy_pool", None)
        if pool is None:
            raise ValueError("пул прокси не запущен")
        target = str(args.get("key") or args.get("proxy") or "")
        if not target:
            raise ValueError("не указан узел")
        keys = pool.mark_banned(target, reason=str(args.get("reason") or "вручную"))
        return {"banned": keys, "count": len(keys)}

    def _cmd_vpn_unban(self, args):
        """Снять бан вручную: адрес мог смениться или бан был ошибкой."""
        pool = getattr(self.manager, "proxy_pool", None)
        if pool is None:
            raise ValueError("пул прокси не запущен")
        target = str(args.get("key") or args.get("proxy") or "")
        ok = pool.unban(target)
        if not ok:
            raise ValueError("этот адрес не забанен")
        return {"unbanned": target}

    def _cmd_vpn_use(self, args):
        pool = getattr(self.manager, "proxy_pool", None)
        if pool is None:
            raise ValueError("пул прокси не запущен")
        key = str(args["key"])
        node = pool.find_node(key)
        if node is None:
            raise ValueError("узел не найден")
        url = pool.socks_url_for(node)
        if not url:
            raise ValueError(f"{node.name}: узел нерабочий или мост не поднялся")
        return self.manager.apply_proxy_to_bots(url)

    def _cmd_vpn_sub_add(self, args):
        pool = getattr(self.manager, "proxy_pool", None)
        if pool is None:
            raise ValueError("пул прокси не запущен")
        name = str(args.get("name") or "подписка")
        url = str(args["url"])
        nodes = pool.add_subscription(url, name)
        # Проверку запускаем сразу и в фоне, как это делает Telegram.
        # Без неё из панели подписка добавлялась «в пустоту»: узлы лежали в
        # пуле непроверенными до ближайшего обновления по таймеру, а до тех
        # пор список выглядел пустым.
        _start_vpn_refresh(pool)
        return {"added": name, "nodes": len(nodes)}

    def _cmd_vpn_sub_del(self, args):
        pool = getattr(self.manager, "proxy_pool", None)
        if pool is None:
            raise ValueError("пул прокси не запущен")
        url = str(args.get("url") or args.get("name") or "").strip()
        if not url:
            raise ValueError("не указана подписка")
        if not pool.remove_subscription(url):
            raise ValueError("подписка не найдена")
        return {"removed": url}

    def _cmd_packet_trace(self, args):
        """Расшифрованный трафик BR: что ушло и что пришло.

        Отдельная кнопка в панели: по ней видно, дошёл ли ответ на меню и
        на капчу, и что сервер прислал в ответ.
        """
        from logic import packet_trace

        bot = self._manual_bot(args)
        direction = str(args.get("direction") or "all")
        if direction not in ("all", "in", "out"):
            raise ValueError("direction: all, in или out")
        limit = max(1, min(200, int(args.get("limit", 60))))
        session = getattr(bot, "session", None)
        entries = packet_trace.snapshot(
            session, None if direction == "all" else direction, limit)
        return {
            "direction": direction,
            "counts": packet_trace.counts(session),
            "entries": [
                {"at": time.strftime("%H:%M:%S", time.localtime(e["at"])),
                 "dir": e["dir"], "label": e["label"], "text": e["text"],
                 "size": e["size"]}
                for e in entries
            ],
            "lines": [packet_trace.line(e) for e in entries],
        }

    def _cmd_packet_clear(self, args):
        from logic import packet_trace

        bot = self._manual_bot(args)
        session = getattr(bot, "session", None)
        return {"cleared": packet_trace.clear(session)}

    def _cmd_settings(self, args):
        if "lua" in args:
            from logic.lua_settings import panel
            try:
                return {"lua": panel(args["lua"])}
            except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
                raise ValueError("Не удалось прочитать или записать настройки Lua. Проверьте файлы и права доступа.") from None
        settings = getattr(self.manager, "settings", None)
        if settings is None:
            raise ValueError("настройки недоступны")
        if args:
            if args.get("base_password"):
                settings.base_password = str(args["base_password"])
            if args.get("default_task"):
                settings.default_task = str(args["default_task"])
            # Капча через ИИ. Панель присылает только изменённые поля;
            # пустой ключ означает «не трогать», а не «стереть» — стереть
            # можно явным флагом clear_key.
            if "captcha_ai_enabled" in args:
                settings.captcha_ai_enabled = _as_bool(args["captcha_ai_enabled"])
            if "captcha_ai_media" in args:
                settings.captcha_ai_media = _as_bool(args["captcha_ai_media"])
            if "captcha_ai_base_url" in args:
                settings.captcha_ai_base_url = str(args["captcha_ai_base_url"] or "")
            if args.get("captcha_ai_clear_key"):
                settings.captcha_ai_api_key = ""
            elif args.get("captcha_ai_api_key"):
                settings.captcha_ai_api_key = str(args["captcha_ai_api_key"])
            if "captcha_ai_model" in args:
                settings.captcha_ai_model = str(args["captcha_ai_model"] or "")
            if "captcha_manual" in args:
                settings.captcha_manual = str(args["captcha_manual"] or "off")
            # Реклама: пул сообщений строкой (по одному в строке) или
            # списком, пауза после входа и промежуток между отправками.
            if "ad_messages" in args:
                settings.ad_messages = args["ad_messages"] or []
            if "ad_delay" in args:
                settings.ad_delay = args["ad_delay"]
            if "ad_interval" in args:
                settings.ad_interval = args["ad_interval"]
            # «Ледяные мосты»: задержка до чекпоинта и после него. Обе
            # читаются задачей перед каждым забегом, поэтому перезапускать
            # аккаунт после правки не нужно.
            if "ice_delay_checkpoint" in args:
                settings.ice_delay_checkpoint = args["ice_delay_checkpoint"]
            if "ice_delay_finish" in args:
                settings.ice_delay_finish = args["ice_delay_finish"]
        return {"base_password": settings.password_or(),
                "default_task": settings.default_task,
                "captcha_ai": settings.captcha_ai_public(),
                "ad": settings.ad_public(),
                "ice": settings.ice_public()}

    # --- снимки -------------------------------------------------------

    def _bots_payload(self) -> list:
        from logic import stats as stats_mod
        from logic.vpn_sub import parse_link

        bots = []
        for bot in list(self.manager.bots.values()):
            try:
                pos = bot.api.getbotposition() if bot.api else None
            except Exception:
                pos = None
            task = getattr(bot.active_task, "name", None) if bot.active_task else None
            level = stats_mod.snapshot(bot)
            # Куда движок качки поставил бота: панель и Telegram показывают
            # вокзал и точку, а не просто «качается».
            lvl = {}
            try:
                lvl = {
                    "station": getattr(bot, "lvl_spawn_name", None),
                    "target": getattr(bot, "lvl_target", None),
                    "target_index": getattr(bot, "lvl_target_index", None),
                    "phase": getattr(bot, "lvl_phase", None),
                    "report": getattr(bot.active_task, "report", None)
                    if bot.active_task else None,
                }
            except Exception:
                lvl = {}
            # Сбор по точкам: что и сколько бот уже подобрал. Отчёт
            # берём только у этой задачи, чтобы не дёргать чужие.
            gather = None
            active = getattr(bot, "active_task", None)
            if active is not None and hasattr(active, "report"):
                try:
                    report = active.report
                    report = report() if callable(report) else report
                    if isinstance(report, dict) and "items" in report:
                        gather = report
                except Exception:
                    gather = None
            proxy = getattr(bot, "proxy", "") or ""
            proxy_node = getattr(bot, "proxy_node", "") or ""
            # Старые записи могут хранить только URL прокси.
            legacy_proxy = parse_link(proxy) if proxy and not proxy_node else None
            bots.append({
                "id": bot.bot_id,
                "nickname": bot.nickname,
                "server": bot.server_name,
                "status": bot.status,
                "banned": bool(getattr(bot, "is_banned", False)),
                "level": level["level"],
                "level_num": level["level_num"],
                "exp_cur": level["exp_cur"],
                "exp_next": level["exp_next"],
                "exp_left": level["exp_left"],
                "exp_percent": level["exp_percent"],
                "stats_updated_at": level["stats_updated_at"],
                "money": getattr(bot, "money", 0),
                "task": task or bot.default_task_name or "нет",
                # Ключ задачи отдельно от человеческого названия: по нему
                # панель решает, какие кнопки у карточки активны.
                "task_key": getattr(bot, "default_task_name", "") or "",
                "gather": gather,
                "task_locked": getattr(bot, "task_locked", "") or "",
                "proxy": proxy,
                "proxy_node": proxy_node,
                "proxy_key": proxy_node or (legacy_proxy.key if legacy_proxy else ""),
                "position": list(pos) if pos else None,
                "lvl": lvl,
                "logs": list(getattr(bot, "account_tail", ()))[-8:],
            })
        bots.sort(key=lambda b: b["id"])
        return bots

    def _vpn_payload(self, page: int = 1, per_page: int | None = 24,
                     search: str = "", only_usable: bool = False) -> dict:
        """Узлы с постраничной выдачей.

        Раньше отдавались все разом, и на большом пуле панель рисовала
        сотни карточек одним куском. Теперь страницами: счётчик и номера
        страниц считаются по всему пулу, а в ответ едет только текущая.
        """
        pool = getattr(self.manager, "proxy_pool", None)
        if pool is None:
            return {"available": False, "nodes": [], "summary": {},
                    "subscriptions": [], "page": 1, "pages": 0, "total": 0}
        from logic.vpn_probe import ProbeResult
        from logic.vpn_sub import parse_link

        # Подписки: панель показывает их списком и даёт удалять. URL нужен
        # как идентификатор — имена могут совпадать.
        subscriptions = []
        for item in list(getattr(pool, "subscriptions", None) or []):
            try:
                url = str(item.get("url") or "")
                if not url:
                    continue
                subscriptions.append({
                    "url": url,
                    "name": str(item.get("name") or url),
                    "nodes": int(item.get("nodes") or 0),
                })
            except Exception:
                continue

        nodes = []
        summary = {}
        try:
            statuses = pool.statuses()
        except Exception:
            statuses = []
        # Назначенные и сохранённые вручную прокси видны до первой проверки.
        manual = list(getattr(pool, "manual", None) or [])
        endpoints = {str(item.get("proxy") or ""): str(item.get("name") or "") for item in manual}
        for bot in list(getattr(self.manager, "bots", {}).values()):
            proxy = getattr(bot, "proxy", "")
            if proxy and not getattr(bot, "proxy_node", ""):
                endpoints.setdefault(proxy, "")
        checked = {res.node.key for res in statuses}
        unchecked = []
        for url, name in endpoints.items():
            node = parse_link(url)
            if node and node.key not in checked:
                node.name = name or node.name
                unchecked.append(ProbeResult(node=node))
                checked.add(node.key)
        statuses = [*statuses, *unchecked]
        # Поиск и фильтр применяются до нарезки на страницы: иначе поиск
        # искал бы только внутри открытой страницы и «не находил» узлы,
        # которые на других страницах.
        needle = str(search or "").strip().lower()
        if needle:
            statuses = [
                res for res in statuses
                if needle in (res.node.name or "").lower()
                or needle in (res.node.address or "").lower()
                or needle in f"{res.node.address}:{res.node.port}".lower()
                or needle in (res.node.protocol or "").lower()
            ]
        if only_usable:
            statuses = [res for res in statuses if res.usable]

        total = len(statuses)
        per_page = max(1, total if per_page is None else int(per_page))
        pages = max(1, (total + per_page - 1) // per_page)
        page = max(1, min(int(page or 1), pages))
        start = (page - 1) * per_page
        window = statuses[start:start + per_page]

        for res in window:
            node = res.node
            nodes.append({
                "key": node.key,
                "name": node.name,
                "protocol": node.protocol,
                "address": f"{node.address}:{node.port}",
                "usable": bool(res.usable),
                "alive": bool(res.alive),
                "status": getattr(res, "status", ""),
                "reason": str(getattr(res, "reason", "") or ""),
                "latency": round(res.latency_ms) if res.latency_ms else None,
            })
        try:
            summary = pool.summary()
            summary["total"] = summary.get("total", 0) + len(unchecked)
        except Exception:
            summary = {
                "total": len(nodes),
                "usable": sum(1 for n in nodes if n["usable"]),
            }
        # Сохранённые вручную прокси: панель строит из них выпадашку
        # «применить к выбранным», чтобы не вводить строку каждый раз.
        saved = []
        for item in manual:
            try:
                proxy = str(item.get("proxy") or "")
                node = parse_link(proxy)
                saved.append({
                    "name": str(item.get("name") or ""),
                    "proxy": proxy,
                    "key": node.key if node else "",
                })
            except Exception:
                continue
        return {"available": True, "nodes": nodes, "summary": summary,
                "subscriptions": subscriptions, "saved": saved,
                "page": page, "pages": pages,
                "total": total, "per_page": per_page}

    # --- ИИ-куратор рекламы ------------------------------------------

    def _curator(self):
        curator = getattr(self.manager, "curator", None)
        if curator is None:
            from logic.curator import Curator
            curator = Curator(self.manager)
            self.manager.curator = curator
        return curator

    def _cmd_curator_status(self, args):
        return self._curator().status()

    def _cmd_curator_start(self, args):
        return self._curator().start()

    def _cmd_curator_stop(self, args):
        return self._curator().stop()

    def _cmd_curator_config(self, args):
        return self._curator().configure(args or {})

    def _snapshot(self) -> None:
        """Снимок для панели, когда её нет или бот занят."""
        try:
            payload = {
                "ts": time.time(),
                "bots": self._bots_payload(),
                "vpn": self._vpn_payload(),
                # Проект в снимке: панель по нему рисует, чьи это аккаунты,
                # даже когда бот не отвечает.
                "project": self._project_payload(),
            }
            _write_atomic(STATE_FILE, payload)
        except Exception as exc:
            self.log(f"[WEB] снимок не записался: {exc!r}")
