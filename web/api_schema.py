"""Public OpenAPI contract. The embedded reference renders the very same examples."""

from logic.account_log import MAX_LINES
from logic.settings import KNOWN_TASKS

BATCH_MAX = 10
STRING = {"type": "string"}
INT = {"type": "integer"}
BOOL = {"type": "boolean"}
TASK = {"type": "string", "enum": list(KNOWN_TASKS)}
BOT = {"$ref": "#/components/schemas/Bot"}
ERROR = {"$ref": "#/components/schemas/Error"}


def _array(items):
    return {"type": "array", "items": items}


def _object(**fields):
    return {"type": "object", "required": list(fields), "properties": fields}


def _response(schema, description):
    return {"description": description, "content": {"application/json": {"schema": schema}}}


def _param(name, kind, schema, example, text):
    return {"name": name, "in": kind, "required": kind == "path",
            "schema": schema, "example": example, "description": text}


def _operation(name, title, about, result, *, params=(), body=None, examples=None, status=200):
    op = {
        "operationId": name, "summary": title, "description": about,
        "parameters": [{"$ref": "#/components/parameters/Project"}, *params],
        "responses": {
            str(status): _response(_object(ok=BOOL, project=STRING, **result), title),
            "default": _response(ERROR, "Ошибка запроса"),
        },
    }
    if body:
        op["requestBody"] = {"required": True, "content": {"application/json": {
            "schema": body, "examples": examples,
        }}}
    return op


def api_schema():
    connection = {**STRING, "pattern": "^(direct|[a-f0-9]{32})$",
                  "description": "ID из GET /connections или direct для прямого подключения."}
    sample_id = "0123456789abcdef0123456789abcdef"
    bot_id = _param("id", "path", {**INT, "minimum": 1}, 7, "ID из списка ботов.")
    limit = _param("limit", "query", {**INT, "minimum": 1, "maximum": MAX_LINES,
                                      "default": MAX_LINES}, 50, "Сколько последних строк вернуть.")
    sid = _param("id", "query", {**INT, "minimum": 0}, 1, "Без фильтра вернутся все серверы.")
    nick = {**STRING, "pattern": "^[A-Za-z0-9_]+$"}
    create = {
        "type": "object", "additionalProperties": False, "required": ["server"],
        "properties": {
            "server": {"oneOf": [INT, STRING], "description": "Номер или точное название сервера."},
            "connection": connection,
            "nickname": {**nick, "description": "Один ник. Длина зависит от проекта."},
            "nicknames": {**_array(nick), "minItems": 1, "maxItems": BATCH_MAX, "uniqueItems": True,
                          "description": "Уникальные ники без учёта регистра."},
            "count": {**INT, "minimum": 1, "maximum": BATCH_MAX,
                      "description": "Сколько случайных ников сгенерировать."},
            "password": {**STRING, "minLength": 1, "maxLength": 128, "writeOnly": True,
                         "description": "Пароль игры. Если пропустить, используется базовый пароль."},
            "task": {**TASK, "description": "Если пропустить, используется задача из настроек."},
        },
        "not": {"anyOf": [{"required": pair} for pair in (
            ["nickname", "count"], ["nickname", "nicknames"], ["nicknames", "count"])]},
    }
    examples = {
        "single": {"summary": "Свой ник", "value": {"server": 1, "nickname": "Ivan_Test", "task": "lvl"}},
        "named": {"summary": "Список ников", "value": {"server": 1, "nicknames": ["Max_Test", "Lev_Test"]}},
        "random": {"summary": "Случайные ники", "value": {"server": 1, "count": 2}},
        "network": {"summary": "С прокси или VPN", "value": {"server": 1, "connection": sample_id}},
    }
    bots = {"bots": _array(BOT)}
    add = _operation(
        "createBots", "Добавить аккаунты",
        f"Менеджер сразу пытается запустить созданных ботов. Передайте nickname, nicknames или count. "
        f"Без этих полей создаётся один аккаунт со случайным ником. До {BATCH_MAX} за запрос в пределах "
        "лимита панели. Замените пример connection на ID рабочего подключения. Оно применяется ко всей "
        "партии, по умолчанию используется direct. Между добавлениями проходит 2 секунды. "
        "При ошибке после частичного успеха код 207, ok=false. В bots уже созданные аккаунты, "
        "failed_index — индекс первой ошибки с нуля. Остаток списка не выполняется.",
        bots, body=create, examples=examples, status=201)
    add["responses"]["207"] = _response(_object(ok=BOOL, project=STRING, error=STRING, code=STRING,
                                               failed_index=INT, **bots), "Создана часть партии")
    paths = {
        "/bots": {
            "get": _operation("listBots", "Список ботов",
                              "Текущее состояние активного проекта. Для управления возьмите id нужной записи. "
                              "Идентификаторы могут совпадать у разных проектов.", bots),
            "post": add,
        },
        "/connections": {"get": _operation(
            "connections", "Рабочие прокси и VPN",
            "Сохранённые узлы, прошедшие последнюю проверку пула. Новая проверка не запускается. "
            "В connections ищите id, name, type (proxy или vpn), protocol, задержку latency_ms "
            "и время проверки checked_at в секундах Unix. Добавляйте и проверяйте узлы в разделе «Прокси».",
            {"connections": _array({"$ref": "#/components/schemas/Connection"})})},
        "/bots/{id}/connection": {"post": _operation(
            "setConnection", "Сменить прокси или VPN",
            "Замените пример connection на id из GET /connections. Активный бот может переподключиться. "
            "При 409 обновите список. В ответе custom означает подключение без привязки к узлу пула.",
            {"bot": BOT}, params=[bot_id], body={**_object(connection=connection), "additionalProperties": False},
            examples={"node": {"summary": "Прокси или VPN", "value": {"connection": sample_id}},
                      "direct": {"summary": "Напрямую", "value": {"connection": "direct"}}})},
        "/servers": {"get": _operation(
            "servers", "Онлайн серверов",
            "Поле online показывает число игроков, maxonline — вместимость. Список отсортирован по онлайну. "
            "При stale=true панель использовала резервные данные. ts — время ответа в секундах Unix.",
            {"servers": _array({"$ref": "#/components/schemas/Server"}), "stale": BOOL, "ts": {"type": "number"}},
            params=[sid])},
        "/bots/{id}/start": {"post": _operation(
            "startBot", "Запустить бота", "Тело не требуется. Код 202 означает приём команды. "
            "Проверьте фактический вход в игру по status и журналу.", {"bot": BOT}, params=[bot_id], status=202)},
        "/bots/{id}/stop": {"post": _operation(
            "stopBot", "Остановить бота", "Тело не требуется. Аккаунт остаётся в списке.",
            {"bot": BOT}, params=[bot_id])},
        "/tasks": {"get": _operation(
            "tasks", "Доступные задачи",
            "Используйте код из tasks. Поле locked перечисляет режимы, которые закрепляются при создании. "
            "Код stop отключает задачу. Для отключения бота от сервера используйте отдельную команду остановки.",
            {"tasks": _array(STRING), "locked": _array(STRING)})},
        "/bots/{id}/task": {"post": _operation(
            "setTask", "Сменить задачу", "Задача сохраняется в аккаунте. Если task_locked заполнен, "
            "смена на другой режим вернёт 409.", {"bot": BOT}, params=[bot_id],
            body={**_object(task=TASK), "additionalProperties": False},
            examples={"task": {"summary": "Новая задача", "value": {"task": "mine"}}})},
        "/bots/{id}/logs": {"get": _operation(
            "botLogs", "Логи бота", f"До {MAX_LINES} последних строк одного аккаунта в порядке от старых "
            "к новым. Пустой массив lines означает, что записей пока нет.",
            {"id": INT, "nickname": STRING, "lines": _array(STRING)}, params=[bot_id, limit])},
    }
    return {
        "openapi": "3.0.3", "info": {"title": "RakCRMP API", "version": "1.0.0",
            "description": "Операции активного проекта. До 120 запросов в минуту на панель."},
        "servers": [{"url": "/api/v1"}], "security": [{"bearerAuth": []}],
        "paths": paths,
        "components": {
            "securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}},
            "parameters": {"Project": {"name": "X-Rak-Project", "in": "header", "schema": STRING,
                "description": "Необязательная проверка активного проекта. При несовпадении вернётся 409."}},
            "schemas": {
                "Error": _object(ok=BOOL, code=STRING, error=STRING),
                "Server": _object(id=INT, name=STRING, firstname=STRING, online=INT, maxonline=INT, x2=BOOL),
                "Connection": _object(id=STRING, name=STRING, type={**STRING, "enum": ["proxy", "vpn"]},
                                      protocol=STRING, checked_at={"type": "number"},
                                      latency_ms={"type": "number", "nullable": True}),
                "Bot": _object(id=INT, nickname=STRING, server=STRING, status=STRING, banned=BOOL,
                               task=STRING, task_locked=STRING, connection=STRING),
            },
        },
    }
