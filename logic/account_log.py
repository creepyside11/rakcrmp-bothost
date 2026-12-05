"""Bounded per-account logs for the Bothost panel."""

import hashlib
import os
import re
import stat
import threading
import time
from pathlib import Path

from runtime_paths import state_path

MAX_LINES = 200
MAX_FILE_BYTES = 128 * 1024
_lock = threading.Lock()
_field = re.compile(r"((?:password|passwd|пароль|token|токен|api[_ -]?key|ключ)\s*[:=]\s*)\S+", re.I)
_link = re.compile(r"\b(?:https?|socks5h?|vless|vmess|trojan|ss|hysteria2|tuic)://\S+", re.I)
_bot_token = re.compile(r"\b[0-9]{7,15}:[A-Za-z0-9_-]{20,}\b")
_formatting = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\{[0-9a-f]{6}\}", re.I)


def redact(message, password="") -> str:
    text = " ".join(_formatting.sub("", str(message)).split())
    if password:
        text = re.sub(r"(?<!\w)" + re.escape(password) + r"(?!\w)", "[скрыто]", text)
    text = _bot_token.sub("[скрыто]", text)
    text = _link.sub("[ссылка скрыта]", text)
    return _field.sub(r"\1[скрыто]", text)[:1000]


def log_path(project: str, server: str, nickname: str) -> Path:
    identity = "\0".join(piece.casefold() for piece in (project, server, nickname))
    key = hashlib.sha256(identity.encode()).hexdigest()
    return Path(state_path("logs", "accounts", key + ".log"))


def append(path: Path, clean: str) -> None:
    line = f"{time.strftime('%Y-%m-%d')} {clean}\n".encode("utf-8", "replace")
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NONBLOCK | os.O_NOFOLLOW
    try:
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size + len(line) > MAX_FILE_BYTES:
                path.replace(path.with_suffix(".log.1"))
            with os.fdopen(os.open(path, flags, 0o600), "ab") as target:
                if stat.S_ISREG(os.fstat(target.fileno()).st_mode):
                    target.write(line)
    except OSError:
        # A full or temporarily unavailable volume must not stop an account.
        pass


def read(path: Path, limit: int) -> list[str]:
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    lines = []
    with _lock:
        for item in (path.with_suffix(".log.1"), path):
            try:
                with os.fdopen(os.open(item, flags), "rb") as source:
                    size = os.fstat(source.fileno())
                    if not stat.S_ISREG(size.st_mode):
                        continue
                    start = max(0, size.st_size - MAX_FILE_BYTES)
                    source.seek(start)
                    chunk = source.read(MAX_FILE_BYTES).decode("utf-8", "replace").splitlines()
                    lines.extend(chunk[1:] if start else chunk)
            except OSError:
                continue
    return lines[-limit:]
