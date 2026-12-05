"""Bothost container entry point for the Telegram worker and web panel."""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Event
from urllib.parse import urlsplit

from runtime_paths import ROOT

DEFAULT_URL = "https://neonav.bothost.tech/"


def configure(environ: dict[str, str]) -> dict[str, str]:
    settings = environ.copy()
    token = next((environ[key].strip()
                  for key in ("TG_BOT_TOKEN", "BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "API_TOKEN")
                  if environ.get(key, "").strip()), "")
    if not re.fullmatch(r"[1-9][0-9]*:[A-Za-z0-9_-]+", token):
        raise ValueError("Укажите токен Telegram-бота в настройках Bothost или TG_BOT_TOKEN.")

    ids = set()
    for key in ("TG_ADMIN_ID", "TG_ADMIN_IDS"):
        ids.update(re.split(r"[,;\s]+", environ.get(key, "").strip()))
    ids.discard("")
    if not ids or any(not re.fullmatch(r"[1-9][0-9]*", user_id) for user_id in ids):
        raise ValueError("Укажите Telegram ID администратора в TG_ADMIN_ID. Несколько ID можно перечислить через запятую.")
    admin_ids = ",".join(sorted(ids, key=int))

    port = environ.get("PORT", "").strip() or "3000"
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError("PORT должен быть числом от 1 до 65535.")
    url = environ.get("BR_MINIAPP_URL", "").strip() or DEFAULT_URL
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
        raise ValueError("BR_MINIAPP_URL должен быть HTTPS-адресом панели.")

    data = Path(environ.get("DATA_DIR", "").strip() or "/app/data").resolve()
    settings.update(TG_BOT_TOKEN=token, TG_ADMIN_ID=admin_ids, TG_ADMIN_IDS=admin_ids,
                    BR_MINIAPP_URL=url, BR_WEB_HOST="0.0.0.0", BR_WEB_PORT=port,
                    BR_LOG_DIR=str(data / "logs"), BR_WEB_BRIDGE="1",
                    RAKCRMP_BOTHOST="1", RAKCRMP_DATA_DIR=str(data))
    return settings


def prepare_data(data: Path) -> None:
    data.mkdir(parents=True, exist_ok=True)
    for name in ("logs", "scripts/lua", "scripts/routes"):
        (data / name).mkdir(parents=True, exist_ok=True)

    initialized = data / ".samples-initialized"
    if initialized.exists():
        return
    samples = [(ROOT / "logic" / "lvl_targets.json", data / "lvl_targets.json")]
    for folder in ("scripts/lua", "scripts/routes"):
        samples.extend((sample, data / folder / sample.name)
                       for sample in (ROOT / folder).iterdir() if sample.is_file())
    for sample, destination in samples:
        try:
            with sample.open("rb") as source, destination.open("xb") as output:
                shutil.copyfileobj(source, output)
        except FileExistsError:
            pass
    initialized.touch()


def send_signal(process: subprocess.Popen, sig: signal.Signals) -> None:
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        pass


def stop_services(services: list[tuple[str, subprocess.Popen]]) -> None:
    for name, process in services:
        if process.poll() is None:
            if name == "RakCRMP":
                process.send_signal(signal.SIGINT)
            else:
                send_signal(process, signal.SIGTERM)
    for _, process in services:
        try:
            process.wait(timeout=6)
        except subprocess.TimeoutExpired:
            pass
        send_signal(process, signal.SIGKILL)
        process.wait()


def supervise(settings: dict[str, str], stopping: Event) -> int:
    services = []
    try:
        for name, args in (("RakCRMP", ("bot.py",)), ("Веб-панель", ("-m", "web.server"))):
            process = subprocess.Popen([sys.executable, *args], cwd=ROOT, env=settings,
                                       stdin=subprocess.DEVNULL, start_new_session=True)
            services.append((name, process))
        while not stopping.wait(0.25):
            for name, process in services:
                code = process.poll()
                if code is not None:
                    print(f"[Bothost] {name} завершился с кодом {code}.", flush=True)
                    return 1
        return 0
    finally:
        stop_services(services)


def main() -> int:
    os.umask(0o077)
    stopping = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopping.set())
    try:
        settings = configure(dict(os.environ))
        prepare_data(Path(settings["RAKCRMP_DATA_DIR"]))
        with tempfile.TemporaryDirectory(prefix="rakcrmp-") as runtime_dir:
            settings["RAKCRMP_RUNTIME_DIR"] = runtime_dir
            print(f"[Bothost] Панель {settings['BR_MINIAPP_URL']} · порт {settings['BR_WEB_PORT']}", flush=True)
            return supervise(settings, stopping)
    except (OSError, ValueError) as exc:
        print(f"[Bothost] Ошибка запуска. {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
