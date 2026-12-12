"""Отпечаток устройства для интерфейса 38 с ключом t=9.

Живой клиент сразу после ввода пароля отправляет серверу карточку об
установке: firebase instance id, AppMetrica, Adjust, android_id, рекламный
id. Без неё аккаунт для сервера — клиент без устройства: двадцать ботов
выглядят как двадцать аккаунтов из ниоткуда.

Что видно в записях (PCAPdroid, сервер 80.66.82.124):

    42.03  >> iid=38 {"r":0,"s":"<пароль>","t":6}
    42.06  << iid=38 {"t":0}                       подтверждение входа
    42.88  >> iid=38 {"t":9,"id":"fP_09VyjRXCRngG1_HN5pj", ...}

Отпечаток привязан к УСТРОЙСТВУ, а не к нику: в двух записях от 12 декабря
разные аккаунты (Cendy_Brohers и Bratan_NaCapteek) прислали одинаковый
android_id fffd489be26459c3 — телефон один, аккаунты разные. Поэтому
генерируем свой на каждый аккаунт: сервер увидит двадцать разных
телефонов вместо одного на всех.

Копировать id из чужой записи нельзя: тогда все боты представляются одним
настоящим телефоном, который уже связан с живыми аккаунтами, и сервер
склеит ферму одним запросом.

Форматы проверены по записям, все соответствуют спецификации Android:
    id                        22 символа base64url без выравнивания (16 байт)
    firebase_app_instance_id  32 hex строчными
    appmetrica_device_id      число, 19-20 цифр
    adjust_id                 32 hex строчными
    android_id                16 hex строчными (8 байт)
    ad_id                     UUID версии 4 (RFC 4122)

Значения лежат в device_ids.json рядом с accounts.json. Файл отдельный
намеренно: отпечаток должен переживать выключение аккаунта, его удаление
из реестра и перезапуск бота. Телефон не становится другим после
перезагрузки — иначе смысл поля теряется.
"""

import base64
import json
import os
import secrets
import threading
import uuid
from pathlib import Path

from runtime_paths import state_path

DEVICE_FILE = "device_ids.json"

# Поля в том порядке, в котором их шлёт клиент. Порядок ключей в JSON для
# сервера не важен, но с ним наши пакеты побайтово похожи на клиентские —
# так проще сравнивать в дампе.
DEVICE_FIELDS = (
    "id",
    "firebase_app_instance_id",
    "appmetrica_device_id",
    "adjust_id",
    "android_id",
    "ad_id",
)

_lock = threading.RLock()


def device_ids_path() -> str:
    return state_path(DEVICE_FILE)


def _hex(nbytes: int) -> str:
    return secrets.token_hex(nbytes)


def new_device() -> dict:
    """Сгенерировать отпечаток с форматами как у настоящего клиента."""
    # id — base64url без "=" от 16 случайных байт: ровно 22 символа,
    # как fP_09VyjRXCRngG1_HN5pj из записи.
    raw = secrets.token_bytes(16)
    device_id = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    # AppMetrica отдаёт число из 19-20 цифр. Берём 19: верхняя граница
    # 10**19 исключительно, чтобы не вылезти в 20 цифр с ведущей единицей
    # чаще, чем это бывает у живого устройства.
    appmetrica = secrets.randbelow(9 * 10**18) + 10**18
    return {
        "id": device_id,
        "firebase_app_instance_id": _hex(16),
        "appmetrica_device_id": str(appmetrica),
        "adjust_id": _hex(16),
        "android_id": _hex(8),
        "ad_id": str(uuid.UUID(int=secrets.randbits(128), version=4)),
    }


def device_key(project: str = "", server: str = "", nickname: str = "") -> str:
    """Ключ отпечатка: аккаунт в рамках проекта и сервера.

    Ник приводим к нижнему регистру — сервер и мы сами считаем Cendy и
    cendy одним аккаунтом, и второй заход не должен получать новый телефон.
    """
    return "|".join(
        (
            str(project or "").strip().lower(),
            str(server or "").strip().upper(),
            str(nickname or "").strip().lower(),
        )
    )


def load_devices() -> dict:
    path = device_ids_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)}


def _write(devices: dict) -> None:
    path = device_ids_path()
    tmp = path + ".tmp"
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(devices, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _clean(value) -> dict:
    """Оставить только известные поля и привести их к строкам.

    Файл правится руками (посмотреть, что за устройство у аккаунта), и
    лишний ключ или число вместо строки не должны ломать отправку.
    """
    out = {}
    for field in DEVICE_FIELDS:
        raw = value.get(field)
        if raw is None:
            return {}
        text = str(raw).strip()
        if not text:
            return {}
        out[field] = text
    return out


def ensure_device(key: str) -> dict:
    """Отпечаток аккаунта: существующий или новый, но всегда сохранённый.

    Возвращает готовый словарь. Если файл не читается — не падаем: аккаунт
    должен уметь войти и без отпечатка, иначе битый JSON в состоянии
    остановит всю ферму.
    """
    key = str(key or "").strip()
    if not key:
        return new_device()

    with _lock:
        devices = load_devices()
        known = _clean(devices.get(key) or {})
        if known:
            return known

        device = new_device()
        devices[key] = device
        try:
            _write(devices)
        except OSError:
            # Диск занят или каталог только для чтения: отпечаток отдаём,
            # но в файл не пишем. Следующий заход сгенерирует другой —
            # это хуже, чем постоянный, но лучше, чем отказ входа.
            pass
        return device


def auth_payload(device: dict) -> dict:
    """Тело для iid=38: {"t": 9, ...отпечаток}. Пустой словарь, если нет данных."""
    clean = _clean(device or {})
    if not clean:
        return {}
    payload = {"t": 9}
    payload.update(clean)
    return payload
