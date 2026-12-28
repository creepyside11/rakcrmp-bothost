"""Allowlisted v1 operations, executed under the existing worker bridge lock."""

from __future__ import annotations

import hashlib
import re

from logic import account_log
from logic.settings import KNOWN_TASKS


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


def check_task(value):
    if value not in KNOWN_TASKS:
        raise ApiError(400, "invalid_task", "Выберите задачу из GET /api/v1/tasks.")
    return value


def _clean(text, bot):
    value = account_log.redact(text, getattr(bot, "password", ""))
    return re.sub(r"rak_[A-Za-z0-9_-]{43}", "[скрыто]", value)


def _connection_id(key):
    # Pool keys can contain logins, UUIDs and subscription fingerprints.
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def _working(manager):
    pool = getattr(manager, "proxy_pool", None)
    if pool is None:
        return
    configured = {n.key: n for n in pool.nodes()}
    for result in pool.usable():
        node = configured.get(result.node.key)
        if node is not None and node.raw == result.node.raw:
            yield _connection_id(node.key), node, result


def _connections(manager):
    rows = []
    for ident, node, result in _working(manager):
        name = str(node.name or "")
        if ("://" in name or "@" in name or node.key in name
                or any(v and v in name for v in (node.login, node.password))):
            name = ""
        rows.append({"id": ident, "type": "proxy" if node.is_direct else "vpn",
                     "name": name or f"{node.protocol} · {ident[:8]}",
                     "protocol": node.protocol, "checked_at": result.checked_at,
                     "latency_ms": result.latency_ms})
    return {"connections": rows}


def _resolve(manager, ident):
    if ident == "direct":
        return "", ""
    for candidate, node, _ in _working(manager):
        if candidate == ident:
            pool = manager.proxy_pool
            if not pool.is_banned(node.key):
                url = pool.socks_url_for(node)
                if url:
                    return url, node.key
            break
    raise ApiError(409, "connection_unavailable", "Обновите список рабочих подключений.")


def _public_bot(bot):
    # Do not serialize the panel's full bot object (proxy, positions, logs, etc.).
    return {
        "id": bot.bot_id, "nickname": bot.nickname, "server": bot.server_name,
        "status": _clean(bot.status, bot), "banned": bool(bot.is_banned),
        "task": bot.default_task_name or "stop",
        "task_locked": getattr(bot, "task_locked", "") or "",
        "connection": (_connection_id(bot.proxy_node) if getattr(bot, "proxy_node", "")
                       else "custom" if getattr(bot, "proxy", "") else "direct"),
    }


def _remember_node(manager, bot, url, key):
    # A local bridge port may change after a restart. Direct SOCKS URLs
    # with credentials also cannot always be matched back to their pool key.
    if key and bot.proxy == url and getattr(bot, "proxy_node", "") != key:
        bot.proxy_node = key
        manager.save_accounts(force=True)


def _add(manager, args):
    settings = getattr(manager, "settings", None)
    if args["size"] > getattr(settings, "batch_limit", 50):
        raise ApiError(400, "batch_limit", "Превышен лимит партии в настройках.")
    task = check_task(args.get("task", getattr(settings, "default_task", "lvl")))
    nick = args["nickname"]
    if nick and any(nick.casefold() == str(b.nickname).casefold()
                    for b in list(manager.bots.values())):
        raise ApiError(409, "duplicate_nickname", "Аккаунт с таким ником уже существует.")
    url, key = _resolve(manager, args.get("connection", "direct"))
    options = {"proxy": url} if key else {}
    bot = manager.add_bot(args["server"], nick, args.get("password", ""),
                          default_task=task, **options)
    if bot is None:
        raise ApiError(422, "creation_failed", "Проверьте сервер и пароль аккаунта.")
    _remember_node(manager, bot, url, key)
    return {"bot": _public_bot(bot)}


def execute(bridge, args):
    manager = bridge.manager
    project = getattr(getattr(manager, "project", None), "key", "")
    if args["project"] != project:
        raise ApiError(409, "project_changed", "Активный проект изменился. Обновите список ботов.")
    action = args["action"]
    if action == "connections":
        return _connections(manager)
    if action == "bots":
        bots = sorted(list(manager.bots.values()), key=lambda b: b.bot_id)
        return {"bots": [_public_bot(b) for b in bots]}
    if action == "add":
        return _add(manager, args)

    bot = manager.bots.get(args["id"])
    if bot is None:
        raise ApiError(404, "bot_not_found", "Бот не найден в активном проекте.")
    if action == "logs":
        result = bridge._cmd_account_logs({
            "project": project, "nickname": bot.nickname, "id": bot.bot_id, "limit": args["limit"],
        })
        return {"id": bot.bot_id, "nickname": bot.nickname,
                "lines": [_clean(line, bot) for line in result["lines"]]}
    if action == "connection":
        url, key = _resolve(manager, args["connection"])
        try:
            changed = manager.set_bot_proxy(bot.bot_id, url or "direct", reconnect=True)
        except ValueError:
            changed = False
        if not changed:
            raise ApiError(409, "connection_failed", "Не удалось применить подключение.")
        _remember_node(manager, bot, url, key)
    elif action == "task":
        task = check_task(args["task"])
        locked = getattr(bot, "task_locked", "")
        if locked and locked != task:
            raise ApiError(409, "task_locked", "За аккаунтом закреплена другая задача.")
        bridge._cmd_task({"id": bot.bot_id, "task": task})
    elif action == "start":
        if bot.is_banned:
            raise ApiError(409, "banned", "Запуск заблокированного аккаунта запрещён.")
        bridge._cmd_start({"id": bot.bot_id})
    elif action == "stop":
        bridge._cmd_stop({"id": bot.bot_id})
    else:
        raise ApiError(404, "not_found", "Метод не найден.")
    return {"bot": _public_bot(bot)}
