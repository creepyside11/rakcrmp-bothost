"""ИИ-куратор рекламной фермы.

Куратор заменяет ручную раскладку рекламных аккаунтов по серверам: раз в
интервал он спрашивает модель, на каких серверах есть места, и добивает на
каждом выбранном сервере 2-3 рекламных аккаунта.

Правила жёсткие:
    * только прокси из ProxyPool — IP хоста, где стоит программа, не берём;
    * на одном прокси не больше 3 аккаунтов на одном сервере;
    * на одном прокси не больше 30 аккаунтов суммарно по всем серверам;
    * на сервере держим 2-3 рекламных аккаунта (забаненные заменяются);
    * серверы обходятся в случайном порядке.

Счётчики прокси считают все аккаунты в реестре, а не только живые: адрес,
с которого уже ушло 30 аккаунтов, не должен получить ещё один. Живыми для
правила «2-3 на сервер» считаются незабаненные рекламные аккаунты.
"""

from __future__ import annotations

import json
import random
import re
import threading
import time
from collections import Counter
from urllib.parse import urlsplit

import requests

import br_servers

AI_TIMEOUT = 45.0
CREATE_PAUSE = 2.0
MIN_PER_SERVER = 2
MAX_PER_SERVER = 3
PROXY_PER_SERVER = 3
PROXY_TOTAL = 30
HISTORY_MAX = 10

AI_PROMPT = (
    "Ты — ИИ-куратор рекламной фермы Black Russia. "
    "Тебе приходит JSON со списком серверов: name, firstname, id, online, "
    "maxonline, free. Выбери ВСЕ серверы, где есть свободные места "
    "(free > 0). Не выбирай серверы с free <= 0 и не придумывай новых. "
    "Верни строго JSON без markdown-разметки: "
    '{"servers": ["<firstname или name>", ...]}.'
)


class CuratorError(RuntimeError):
    """Куратор не может начать волну или выполнить команду."""


def _as_int(value, default: int = 0) -> int:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError, AttributeError):
        return default


def _free_places(server: dict):
    """Сколько мест на сервере. None — API не сообщил максимум."""
    maxonline = _as_int(server.get("maxonline"))
    if maxonline <= 0:
        return None
    return maxonline - _as_int(server.get("online"))


def _server_label(server: dict) -> str:
    """То же имя, которое BotInstance.server_name показывает в реестре."""
    label = server.get("firstname")
    if not label:
        label = str(server.get("name") or "").replace("BLACK RUSSIA | ", "").strip()
    return str(label or "").strip().upper()


def _aliases(server: dict) -> set:
    keys = ("name", "firstname", "id", "number", "key")
    return {
        str(server.get(key)).strip().casefold()
        for key in keys
        if server.get(key) not in (None, "")
    }


def _is_local_base(url: str) -> bool:
    """Локальный провайдер (Ollama/vLLM) может работать без ключа."""
    host = (urlsplit(url).hostname or "").strip().lower()
    return host in ("localhost", "::1") or host.startswith("127.")


def _match_server(identifier, servers: list):
    """Найти сервер по имени/короткому имени/номеру из ответа модели."""
    needle = str(identifier or "").strip().casefold()
    if not needle:
        return None
    for server in servers:
        if needle in _aliases(server):
            return server
    # Модель иногда отвечает «сервер 12» или частью названия.
    for server in servers:
        for key in ("name", "firstname"):
            value = str(server.get(key) or "").strip().casefold()
            if value and (needle in value or value in needle):
                return server
    return None


class Curator:
    """Фоновая волна рекламных аккаунтов под управлением LLM."""

    def __init__(self, manager):
        self.manager = manager
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._generation = 0
        self._thread = None
        self.running = False
        self.phase = "остановлен"
        self.started_at = 0.0
        self.last_wave_at = 0.0
        self.next_wave_at = 0.0
        self.wave_count = 0
        self.created_total = 0
        self.last_error = ""
        self.last_wave = []
        self.last_ai = {}
        self.history = []

    # --- настройки и состояние ---------------------------------------

    @property
    def settings(self):
        return getattr(self.manager, "settings", None)

    def _log(self, text: str) -> None:
        print(f"[КУРАТОР] {text}", flush=True)

    def configure(self, args: dict) -> dict:
        settings = self.settings
        if settings is None:
            raise CuratorError("настройки бота недоступны")
        if "curator_ai_base_url" in args:
            settings.curator_ai_base_url = args.get("curator_ai_base_url")
        if args.get("curator_ai_clear_key"):
            settings.curator_ai_api_key = ""
        key = str(args.get("curator_ai_api_key") or "").strip()
        if key:
            settings.curator_ai_api_key = key
        if "curator_ai_model" in args:
            settings.curator_ai_model = args.get("curator_ai_model")
        if "curator_wave_interval" in args:
            settings.curator_wave_interval = args.get("curator_wave_interval")
        return self.status()

    def _require_config(self):
        settings = self.settings
        if settings is None:
            raise CuratorError("настройки бота недоступны")
        if not settings.curator_ai_base_url:
            raise CuratorError("не указан Base URL ИИ")
        if not settings.curator_ai_model:
            raise CuratorError("не указана модель ИИ")
        if not settings.curator_ai_api_key and not _is_local_base(
                settings.curator_ai_base_url):
            raise CuratorError("не указан API-ключ ИИ")
        return settings

    def _proxy_summary(self) -> dict:
        pool = getattr(self.manager, "proxy_pool", None)
        if pool is None:
            return {"total": 0, "usable": 0}
        try:
            summary = pool.summary()
        except Exception:
            summary = {}
        return {
            "total": int(summary.get("total") or 0),
            "usable": int(summary.get("usable") or 0),
        }

    def _status_locked(self) -> dict:
        settings = self.settings
        return {
            "running": self.running,
            "phase": self.phase,
            "started_at": self.started_at,
            "last_wave_at": self.last_wave_at,
            "next_wave_at": self.next_wave_at,
            "wave_count": self.wave_count,
            "created_total": self.created_total,
            "last_error": self.last_error,
            "last_wave": list(self.last_wave),
            "last_ai": dict(self.last_ai),
            "history": list(self.history[-HISTORY_MAX:]),
            "config": settings.curator_public() if settings is not None else {},
            "proxy_summary": self._proxy_summary(),
            "rules": {
                "min_per_server": MIN_PER_SERVER,
                "max_per_server": MAX_PER_SERVER,
                "max_per_proxy_per_server": PROXY_PER_SERVER,
                "max_per_proxy_total": PROXY_TOTAL,
            },
        }

    def status(self) -> dict:
        with self._lock:
            return self._status_locked()

    # --- запуск и остановка ------------------------------------------

    def start(self) -> dict:
        with self._lock:
            if self.running:
                return self._status_locked()
            self._require_config()
            if self._thread is not None and self._thread.is_alive():
                raise CuratorError(
                    "куратор ещё завершает прошлую волну — попробуй через пару секунд")
            self._generation += 1
            generation = self._generation
            self._stop.clear()
            self.running = True
            self.phase = "запуск"
            self.last_error = ""
            self.started_at = time.time()
            self.next_wave_at = time.time()
            self._thread = threading.Thread(
                target=self._loop, args=(generation,),
                name="ad-curator", daemon=True)
            self._thread.start()
        self._log("запущен")
        return self.status()

    def stop(self) -> dict:
        with self._lock:
            was_running = self.running
            self.running = False
            self._generation += 1
            self._stop.set()
            self.phase = "остановлен"
            self.next_wave_at = 0.0
            thread = self._thread
        if (was_running and thread is not None and thread.is_alive()
                and thread is not threading.current_thread()):
            thread.join(timeout=1.5)
        if was_running:
            self._log("остановлен")
        return self.status()

    # --- фоновая волна ------------------------------------------------

    def _alive(self, generation: int) -> bool:
        return (self.running and generation == self._generation
                and not self._stop.is_set())

    def _loop(self, generation: int) -> None:
        while self._alive(generation):
            try:
                with self._lock:
                    self.phase = "волна"
                self._run_wave(generation)
            except Exception as exc:
                if not self._alive(generation):
                    break
                with self._lock:
                    self.last_error = str(exc)
                    self.phase = "ошибка"
                self._log(f"волна не прошла: {exc}")
            if not self._alive(generation):
                break
            interval = self.settings.curator_wave_interval
            with self._lock:
                self.phase = "ожидание"
                self.next_wave_at = time.time() + interval
            self._stop.wait(interval)

    def _fetch_servers(self) -> list:
        try:
            servers = br_servers.get_servers(getattr(self.manager, "project", None))
        except Exception as exc:
            raise CuratorError(f"не получил список серверов: {exc}") from exc
        return [item for item in (servers or []) if isinstance(item, dict)]

    def _ask_model(self, settings, servers: list) -> str:
        base = settings.curator_ai_base_url.rstrip("/")
        endpoint = (base if base.endswith("/chat/completions")
                    else base + "/chat/completions")
        headers = {"Content-Type": "application/json"}
        key = settings.curator_ai_api_key
        if key:
            headers["Authorization"] = f"Bearer {key}"
        payload = {
            "model": settings.curator_ai_model,
            "messages": [
                {"role": "system", "content": AI_PROMPT},
                {"role": "user", "content": json.dumps(
                    {"servers": servers}, ensure_ascii=False)},
            ],
            "temperature": 0.1,
        }
        try:
            response = requests.post(
                endpoint, headers=headers, json=payload, timeout=AI_TIMEOUT)
        except Exception as exc:
            raise CuratorError(f"ИИ недоступен: {exc}") from exc
        if response.status_code != 200:
            raise CuratorError(
                f"ИИ ответил {response.status_code}: {response.text[:200]}")
        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except Exception as exc:
            raise CuratorError("ИИ вернул неожиданный ответ") from exc
        return content

    @staticmethod
    def _parse_servers(content) -> list:
        if isinstance(content, list):
            raw = content
        else:
            text = str(content or "").strip()
            text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text,
                          flags=re.IGNORECASE | re.DOTALL).strip()
            obj = None
            try:
                obj = json.loads(text)
            except Exception:
                match = re.search(r"\{.*\}|\[.*\]", text, re.DOTALL)
                if match:
                    try:
                        obj = json.loads(match.group(0))
                    except Exception as exc:
                        raise CuratorError("ИИ вернул не JSON") from exc
            if obj is None:
                raise CuratorError("ИИ вернул не JSON")
            if isinstance(obj, dict):
                raw = obj.get("servers", obj.get("server", obj.get("items", [])))
            elif isinstance(obj, list):
                raw = obj
            else:
                raise CuratorError("ИИ вернул не список серверов")
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list):
            raise CuratorError("ИИ вернул не список серверов")
        result = []
        for item in raw:
            if isinstance(item, str):
                result.append(item)
            elif isinstance(item, dict):
                for key in ("name", "firstname", "server", "id", "number"):
                    if item.get(key) not in (None, ""):
                        result.append(str(item[key]))
                        break
        return result

    def _has_places(self, server: dict) -> bool:
        free = _free_places(server)
        return free is not None and free > 0

    def _select_servers(self, servers: list):
        available = [s for s in servers if self._has_places(s)]
        if not available:
            return [], "ai", {"selected": 0, "reason": "нет серверов со свободными местами"}
        settings = self._require_config()
        model = settings.curator_ai_model
        payload = []
        for server in servers:
            payload.append({
                "id": server.get("id"),
                "name": server.get("name"),
                "firstname": server.get("firstname"),
                "online": _as_int(server.get("online")),
                "maxonline": _as_int(server.get("maxonline")),
                "free": _free_places(server),
            })
        try:
            content = self._ask_model(settings, payload)
            identifiers = self._parse_servers(content)
        except Exception as exc:
            self._log(f"ИИ не дал список ({exc}) — беру серверы с местами")
            return list(available), "fallback", {
                "model": model, "error": str(exc),
                "reason": "ИИ не ответил, взяты все серверы с местами",
            }
        selected = []
        for identifier in identifiers:
            server = _match_server(identifier, servers)
            if server is None or not self._has_places(server):
                continue
            if server not in selected:
                selected.append(server)
        if identifiers and not selected:
            self._log("ИИ назвал неизвестные/полные серверы — беру все с местами")
            return list(available), "fallback", {
                "model": model,
                "error": "ИИ не узнал серверы",
                "reason": "взяты все серверы с местами",
            }
        return selected, "ai", {"model": model, "selected": len(selected)}

    # --- выбор прокси -------------------------------------------------

    def _node_for_proxy(self, proxy: str):
        pool = getattr(self.manager, "proxy_pool", None)
        finder = getattr(pool, "node_for_proxy", None)
        if finder is None or not proxy:
            return None
        try:
            return finder(proxy)
        except Exception:
            return None

    def _usable_candidates(self) -> list:
        pool = getattr(self.manager, "proxy_pool", None)
        if pool is None:
            return []
        candidates = []

        def add(url: str, node_key: str = "", name: str = ""):
            url = str(url or "").strip()
            if not url:
                return
            key = f"node:{node_key}" if node_key else f"url:{url}"
            candidates.append({"url": url, "key": key, "name": name or url})

        usable = getattr(pool, "usable", None)
        results = []
        if usable is not None:
            try:
                results = list(usable() or [])
            except Exception:
                results = []
        if results:
            for result in results:
                url = getattr(result, "proxy_url", "")
                node = getattr(result, "node", None)
                add(url, getattr(node, "key", "") or "",
                    getattr(node, "name", "") or "")
        else:
            lister = getattr(pool, "usable_proxies", None)
            if lister is not None:
                try:
                    for url in lister() or []:
                        add(url)
                except Exception:
                    pass

        # Один узел — один ключ. Если порт моста поменялся, ключ всё равно
        # должен быть тем же, иначе лимит 30 аккаунтов обойдётся.
        seen = set()
        unique = []
        for candidate in candidates:
            if candidate["key"].startswith("url:"):
                node = self._node_for_proxy(candidate["url"])
                if node is not None:
                    candidate["key"] = f"node:{node.key}"
                    candidate["name"] = getattr(node, "name", "") or candidate["name"]
            if candidate["key"] in seen:
                continue
            seen.add(candidate["key"])
            unique.append(candidate)
        random.shuffle(unique)
        return unique

    def _bot_proxy_key(self, bot) -> str:
        node_key = str(getattr(bot, "proxy_node", "") or "")
        if node_key:
            return f"node:{node_key}"
        proxy = str(getattr(bot, "proxy", "") or "")
        if not proxy:
            return ""
        node = self._node_for_proxy(proxy)
        if node is not None:
            return f"node:{node.key}"
        return f"url:{proxy}"

    @staticmethod
    def _is_banned(bot) -> bool:
        return (bool(getattr(bot, "is_banned", False))
                or "ЗАБАНЕН" in str(getattr(bot, "status", "")).upper())

    @staticmethod
    def _is_ad_bot(bot) -> bool:
        return (str(getattr(bot, "default_task_name", "")).lower() == "ad"
                or str(getattr(bot, "task_locked", "")).lower() == "ad")

    def _bots_snapshot(self) -> list:
        """Список ботов под замком менеджера: веб-панель может удалять их."""
        manager = self.manager
        bots = getattr(manager, "bots", {})
        lock = getattr(manager, "_lock", None)
        if lock is None:
            return list(bots.values())
        try:
            with lock:
                return list(bots.values())
        except Exception:
            return list(bots.values())

    def _existing_counts(self):
        bots = self._bots_snapshot()
        proxy_total = Counter()
        proxy_server = Counter()
        live_ad = Counter()
        for bot in bots:
            label = str(getattr(bot, "server_name", "") or "").upper()
            proxy_key = self._bot_proxy_key(bot)
            if proxy_key:
                proxy_total[proxy_key] += 1
                if label:
                    proxy_server[(proxy_key, label)] += 1
            if self._is_ad_bot(bot) and label and not self._is_banned(bot):
                live_ad[label] += 1
        return proxy_total, proxy_server, live_ad

    def _pick_proxy(self, server_label: str, candidates: list,
                    proxy_total: Counter, proxy_server: Counter):
        """Лучший прокси для следующего аккаунта на этом сервере.

        Сначала те, что ещё не заняты на этом сервере (так аккаунты получают
        разные прокси), затем — с наименьшей суммарной занятостью.
        """
        eligible = []
        for candidate in candidates:
            key = candidate["key"]
            if proxy_total[key] >= PROXY_TOTAL:
                continue
            if proxy_server[(key, server_label)] >= PROXY_PER_SERVER:
                continue
            eligible.append(candidate)
        if not eligible:
            return None
        random.shuffle(eligible)
        eligible.sort(key=lambda c: (
            proxy_server[(c["key"], server_label)],
            proxy_total[c["key"]],
        ))
        return eligible[0]

    def _create_account(self, server_label: str, candidate: dict,
                        generation: int):
        if not self._alive(generation):
            return None
        manager = self.manager
        nick = ""
        generator = getattr(manager, "generate_random_nickname", None)
        if generator is not None:
            try:
                nick = generator()
            except Exception:
                nick = ""
        settings = self.settings
        password = settings.password_or() if settings is not None else ""
        before = {bot.bot_id for bot in self._bots_snapshot()}
        try:
            bot = manager.add_bot(
                server_label,
                nick,
                password=password,
                auto_regen_nick=True,
                default_task="ad",
                proxy=candidate["url"],
            )
        except Exception as exc:
            self._log(f"{server_label}: не создать аккаунт ({exc})")
            return None
        if bot is None or getattr(bot, "bot_id", None) in before:
            return None
        node_key = candidate["key"][5:] if candidate["key"].startswith("node:") else ""
        if node_key and not getattr(bot, "proxy_node", ""):
            try:
                bot.proxy_node = node_key
            except Exception:
                pass
        return bot

    # --- одна волна ---------------------------------------------------

    def _run_wave(self, generation: int) -> None:
        servers = self._fetch_servers()
        selected, source, ai_info = self._select_servers(servers)
        random.shuffle(selected)

        proxy_total, proxy_server, live_ad = self._existing_counts()
        candidates = self._usable_candidates()
        entries = []
        created = 0

        for server in selected:
            if not self._alive(generation):
                break
            label = _server_label(server)
            if not label:
                continue
            target = random.randint(MIN_PER_SERVER, MAX_PER_SERVER)
            live = live_ad.get(label, 0)
            entry = {
                "server": label,
                "target": target,
                "live": live,
                "added": 0,
                "reason": "",
            }
            if live >= target:
                entry["reason"] = f"уже {live} (цель {target})"
                entries.append(entry)
                continue
            need = target - live
            for _ in range(need):
                if not self._alive(generation):
                    break
                candidate = self._pick_proxy(
                    label, candidates, proxy_total, proxy_server)
                if candidate is None:
                    entry["reason"] = "нет свободных прокси"
                    break
                bot = self._create_account(label, candidate, generation)
                if bot is None:
                    # Не тратим попытку на тот же узел в этой волне.
                    try:
                        candidates.remove(candidate)
                    except ValueError:
                        pass
                    entry["reason"] = "аккаунт не создан"
                    continue
                key = candidate["key"]
                proxy_total[key] += 1
                proxy_server[(key, label)] += 1
                live_ad[label] = live_ad.get(label, 0) + 1
                entry["added"] += 1
                created += 1
                if not self._alive(generation):
                    break
                self._stop.wait(CREATE_PAUSE)
            entries.append(entry)

        if created:
            try:
                self.manager.save_accounts(force=True)
            except Exception:
                pass

        if not self._alive(generation):
            return
        with self._lock:
            self.last_wave = entries
            self.last_ai = {"source": source, **ai_info}
            self.wave_count += 1
            self.created_total += created
            self.last_wave_at = time.time()
            self.last_error = ""
            self.phase = "волна завершена"
            self.history.append({
                "at": self.last_wave_at,
                "created": created,
                "servers": len(entries),
                "source": source,
            })
            self.history = self.history[-HISTORY_MAX:]
        self._log(
            f"волна {self.wave_count}: создано {created} на "
            f"{len(entries)} серверах ({source})")
