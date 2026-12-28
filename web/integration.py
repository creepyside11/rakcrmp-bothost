"""HTTP boundary for the integration API and session-only key management."""

from __future__ import annotations

import json
import re
import time

import projects
from logic import account_log, web_bridge
from logic.integration_api import ApiError, check_task
from logic.settings import KNOWN_TASKS, LOCKED_TASKS
from web.api_schema import BATCH_MAX, api_schema

BOT_ROUTE = re.compile(r"/api/v1/bots/([1-9][0-9]{0,9})/(start|stop|task|logs|connection)")
MAX_BODY = 16_384


def _invalid(message="Проверьте параметры запроса."):
    raise ApiError(400, "invalid_request", message)


def _method(h, method):
    if h.command != method:
        raise ApiError(405, "method_not_allowed", "Используйте " + method + ".")


def _body(h, fields, *, optional=False):
    lengths = h.headers.get_all("Content-Length", [])
    if h.headers.get("Transfer-Encoding") or len(lengths) > 1:
        _invalid()
    raw = lengths[0] if lengths else "0"
    if not re.fullmatch(r"[0-9]{1,10}", raw):
        _invalid()
    size = int(raw)
    if size > MAX_BODY:
        raise ApiError(413, "body_too_large", "Максимальный размер запроса — 16 КиБ.")
    if not size and optional:
        return {}
    if h.headers.get_content_type() != "application/json":
        raise ApiError(415, "json_required", "Укажите Content-Type application/json.")
    try:
        data = json.loads(h.rfile.read(size).decode("utf-8"))
    except (ValueError, RecursionError):
        _invalid("Ожидается объект JSON.")
    if not isinstance(data, dict) or set(data).difference(fields):
        _invalid("Проверьте поля объекта JSON.")
    return data


def _query(h, allowed=()):
    query = h._query()
    if set(query).difference(allowed) or any(len(v) != 1 for v in query.values()):
        _invalid("Неизвестный или повторяющийся параметр URL.")
    return {k: v[0] for k, v in query.items()}


def _key(h, path):
    if not h._authed():
        raise ApiError(401, "session_required", "Войдите в панель.")
    _query(h)
    auth = h.app.auth
    if path == "/api/access-key":
        _method(h, "GET")
        return 200, {"key": auth.api_key_info()}
    action = path.removeprefix("/api/access-key/")
    if action not in ("create", "rotate", "revoke"):
        raise ApiError(404, "not_found", "Метод не найден.")
    _method(h, "POST")
    # JSON-only writes prevent cross-origin form submissions with a session cookie.
    data = _body(h, () if action == "create" else ("id",))
    if action != "create" and not isinstance(data.get("id"), str):
        _invalid("Нужен идентификатор действующего ключа.")
    try:
        result = auth.change_api_key(data.get("id"), revoke=action == "revoke")
    except ValueError as exc:
        raise ApiError(409, "key_changed", str(exc)) from exc
    return (200 if action == "revoke" else 201), result


def _bearer(h):
    values = h.headers.get_all("Authorization", [])
    scheme, _, secret = (values[0] if len(values) == 1 else "").partition(" ")
    if scheme.lower() != "bearer" or not h.app.auth.check_api_key(secret):
        raise ApiError(401, "unauthorized", "Нужен действующий API-ключ в заголовке Authorization.")


def _command(project, action, **args):
    reply = web_bridge.submit("api_v1", {"project": project, "action": action, **args},
                              timeout=25 if action in ("add", "start", "connection") else 8)
    if not reply.get("ok") or not isinstance(reply.get("result"), dict):
        # A timeout may happen after the worker picked up the command.
        raise ApiError(503, "worker_unavailable", "Нет ответа от бота. Перед повтором проверьте список.")
    data = reply["result"]
    if "error" in data:
        raise ApiError(data["status"], data["code"], data["error"])
    return data


def _servers(h):
    data = h._online()
    if not data.get("servers"):
        raise ApiError(503, "servers_unavailable", "Список серверов недоступен.")
    fields = ("id", "name", "firstname", "online", "maxonline", "x2")
    return {"servers": [{k: row[k] for k in fields} for row in data["servers"]],
            "stale": data["stale"], "ts": data["ts"]}


def _server_name(h, value, project):
    if type(value) not in (str, int) or not str(value).strip():
        _invalid("Укажите номер или название сервера.")
    key = str(value).strip().casefold()
    rows = _servers(h)["servers"]
    if key.isascii() and key.isdigit() and len(key) <= 10:
        matches = [row for row in rows if row["id"] == int(key)]
    else:
        matches = [row for row in rows if key in (
            row["name"].casefold(), row["firstname"].casefold(),
            project.clean_server_name(row["name"]).casefold())]
    if len(matches) != 1:
        raise ApiError(422, "invalid_server", "Уточните сервер по списку GET /api/v1/servers.")
    row = matches[0]
    return str(row["id"]) if row["id"] > 0 else row["name"]


def _connection(data):
    value = data.get("connection")
    if not isinstance(value, str) or not re.fullmatch(r"direct|[a-f0-9]{32}", value):
        _invalid("Передайте connection из GET /api/v1/connections или direct.")
    return value


def _creation(h, project):
    data = _body(h, ("server", "nickname", "nicknames", "count", "task", "password", "connection"))
    if "connection" in data:
        _connection(data)
    if len({"nickname", "nicknames", "count"}.intersection(data)) > 1:
        _invalid("Передайте только одно поле из nickname, nicknames и count.")
    if "task" in data:
        check_task(data["task"])
    password = data.get("password", "")
    if "password" in data and (not isinstance(password, str) or not password.strip()
                               or len(password) > 128 or not password.isprintable()):
        _invalid("Проверьте пароль или пропустите поле для базового пароля.")
    if "nicknames" in data or "nickname" in data:
        names = data.get("nicknames", [data.get("nickname")])
        if not isinstance(names, list) or not 1 <= len(names) <= BATCH_MAX:
            _invalid(f"Ожидается список из 1–{BATCH_MAX} ников.")
        limit = project.nickname_max if project.nickname_max > 0 else 20
        if any(not isinstance(n, str) or len(n) > limit or
               not re.fullmatch(r"[A-Za-z0-9_]+", n) for n in names):
            _invalid(f"Ник до {limit} символов, латиница, цифры и подчёркивание.")
        if len(set(n.casefold() for n in names)) != len(names):
            _invalid("В списке есть одинаковые ники.")
    else:
        count = data.get("count", 1)
        if type(count) is not int or not 1 <= count <= BATCH_MAX:
            _invalid(f"Поле count должно быть целым числом от 1 до {BATCH_MAX}.")
        names = [""] * count
    params = {"server": _server_name(h, data.get("server"), project), "size": len(names)}
    if "connection" in data:
        params["connection"] = data["connection"]
    if "password" in data:
        params["password"] = password
    if "task" in data:
        params["task"] = data["task"]
    return names, params


def _create(h, project):
    # Keep the manager responsive. Pace the batch outside its command thread.
    if not h.app.api_creation.acquire(blocking=False):
        raise ApiError(409, "creation_busy", "Дождитесь завершения предыдущей партии.")
    try:
        names, params = _creation(h, project)
        created = []
        for index, name in enumerate(names):
            if index:
                time.sleep(2)
            try:
                _bearer(h)
                result = _command(project.key, "add", nickname=name, **params)
            except ApiError as exc:
                if not created:
                    raise
                return 207, {"ok": False, "bots": created, "failed_index": index,
                             "error": str(exc), "code": exc.code}
            created.append(result["bot"])
        return 201, {"bots": created}
    finally:
        h.app.api_creation.release()


def _route(h, path, project):
    if path == "/api/v1/connections":
        _method(h, "GET")
        _query(h)
        return 200, _command(project.key, "connections")
    if path == "/api/v1/tasks":
        _method(h, "GET")
        _query(h)
        return 200, {"tasks": list(KNOWN_TASKS), "locked": list(LOCKED_TASKS)}
    if path == "/api/v1/servers":
        _method(h, "GET")
        sid = _query(h, ("id",)).get("id")
        if sid is not None and not re.fullmatch(r"[0-9]{1,10}", sid):
            _invalid("Укажите числовой id сервера.")
        data = _servers(h)
        if sid is not None:
            data["servers"] = [s for s in data["servers"] if s["id"] == int(sid)]
            if not data["servers"]:
                raise ApiError(404, "server_not_found", "Сервер не найден.")
        return 200, data
    if path == "/api/v1/bots":
        _query(h)
        if h.command == "POST":
            return _create(h, project)
        _method(h, "GET")
        return 200, _command(project.key, "bots")
    match = BOT_ROUTE.fullmatch(path)
    if not match:
        raise ApiError(404, "not_found", "Метод не найден.")
    bot_id, action = match.groups()
    args = {"id": int(bot_id)}
    if action == "logs":
        _method(h, "GET")
        limit = _query(h, ("limit",)).get("limit", str(account_log.MAX_LINES))
        if not re.fullmatch(r"[0-9]{1,3}", limit) or not 1 <= int(limit) <= account_log.MAX_LINES:
            _invalid(f"Допустимый limit от 1 до {account_log.MAX_LINES}.")
        args["limit"] = int(limit)
    else:
        _method(h, "POST")
        _query(h)
        if action == "connection":
            args["connection"] = _connection(_body(h, ("connection",)))
        elif action == "task":
            args["task"] = check_task(_body(h, ("task",)).get("task"))
        else:
            _body(h, (), optional=True)
    return (202 if action == "start" else 200), _command(project.key, action, **args)


def handle(h, path):
    try:
        if path == "/api/v1/openapi.json":
            _method(h, "GET")
            return h._json(api_schema())
        if path.startswith("/api/access-key"):
            status, data = _key(h, path)
        else:
            _bearer(h)
            if not h.app.allow_attempt("integration", limit=120, window=60):
                raise ApiError(429, "rate_limit", "Лимит 120 запросов в минуту. Повторите позже.")
            project = projects.active_project()
            if h.headers.get("X-Rak-Project", project.key) != project.key:
                raise ApiError(409, "project_changed", "Указанный проект сейчас не активен.")
            status, data = _route(h, path, project)
            data["project"] = project.key
    except ApiError as exc:
        status, data = exc.status, {"ok": False, "code": exc.code, "error": str(exc)}
    except Exception:
        # Never reflect filesystem paths, request bodies or internal exception text.
        status, data = 500, {"ok": False, "code": "internal_error", "error": "Ошибка сервера."}
    h._json({"ok": True, **data}, status)
