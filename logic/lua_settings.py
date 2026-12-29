"""Non-secret per-script values and launch limits for the Lua runner."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile

from runtime_paths import state_path

ROOT = Path(__file__).resolve().parent.parent
VALID = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}\.lua', re.I | re.ASCII)
MAX_BYTES = 16384
DEFAULTS = dict(tick_ms=250, timeout_ms=2000, events=1000, timers=256, actions=32)
# Keep the original caps for events, timers and actions.
BOUNDS = dict(tick_ms=(50, 1000), timeout_ms=(500, 5000), events=(50, 1000),
              timers=(8, 256), actions=(1, 32))


def _valid(name):
    return isinstance(name, str) and VALID.fullmatch(name) and '..' not in name


def _file(key):
    return Path(state_path('.lua-settings', key + '.json', default_root=ROOT))


def _read(key):
    path = _file(key)
    # Older VPS installs kept script settings next to the source tree.
    if path.parent.is_symlink():
        raise ValueError("Ссылки в каталоге настроек Lua запрещены.")
    legacy = ROOT / '.lua-settings' / path.name
    if key != 'runtime' and not os.path.lexists(path) and legacy != path:
        path = legacy
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError('Ссылки в каталоге настроек Lua запрещены.')
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError('Проверьте размер и тип файла настроек Lua.')
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError('Ожидался объект настроек Lua.')
    return data


def _write(key, data):
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
    if len(raw) > MAX_BYTES:
        raise ValueError('Размер настроек превышает 16 КБ.')
    path = _file(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError('Недопустимый путь настроек Lua.')
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(raw)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def _profile(data):
    if data is None:
        return {'enabled': True, 'values': {}}
    if not (isinstance(data.get('values'), dict) and isinstance(data.get('enabled'), bool)):
        data = {'enabled': True, 'values': data}
    if len(data['values']) > 64:
        raise ValueError('Допустимо до 64 параметров.')
    return data


def load_settings(script):
    name = Path(script).name
    if not _valid(name):
        return {}
    try:
        profile = _profile(_read(name))
        return profile['values'] if profile['enabled'] else {}
    except (OSError, ValueError, TypeError, RecursionError):
        return {}


def _limits(values):
    if not isinstance(values, dict) or values.keys() != BOUNDS.keys():
        raise ValueError('Нужны все параметры запуска Lua.')
    for key, (low, high) in BOUNDS.items():
        if type(values[key]) is not int or not low <= values[key] <= high:
            raise ValueError(f'{key} — целое число от {low} до {high}.')
    return values


def launch_limits():
    try:
        return _limits(_read('runtime'))
    except (OSError, ValueError, RecursionError):
        return DEFAULTS.copy()


def _validate_value(value, depth=0):
    if depth > 6:
        raise ValueError('Допустимо до шести уровней вложенности.')
    if isinstance(value, dict):
        for item in value.values():
            _validate_value(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _validate_value(item, depth + 1)
    elif type(value) is int and abs(value) > 2**53 - 1:
        raise ValueError('Слишком большое целое число. Передайте его строкой.')
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError('Нужно конечное число.')


def _revision(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def panel(args):
    """Called under the bridge lock. Only the selected profile is returned."""
    from logic.lua_runtime import SCRIPT_DIR

    if not isinstance(args, dict):
        raise ValueError('Некорректный запрос настроек Lua.')
    root = Path(SCRIPT_DIR)
    key = args.get('script', 'runtime')
    if key != 'runtime':
        if not _valid(key) or root.is_symlink() or (root / key).is_symlink() or not (root / key).is_file():
            raise ValueError('Скрипт недоступен. Обновите список.')
    current = _read(key)
    if 'save' in args:
        if args.get('revision') != _revision(current):
            raise ValueError('Настройки уже изменились. Загрузите их заново.')
        new = args['save']
        if key == 'runtime':
            _limits(new)
        else:
            if (not isinstance(new, dict) or set(new) != {'enabled', 'values'}
                    or type(new['enabled']) is not bool or not isinstance(new['values'], dict)):
                raise ValueError('Проверьте формат настроек скрипта.')
            _profile(new)
            for name, value in new['values'].items():
                if not name.strip() or len(name) > 100 or not name.isprintable():
                    raise ValueError('Ключ должен содержать от 1 до 100 печатных символов.')
                _validate_value(value)
            new = {**_profile(current), **new}
        _write(key, new)
        current = new
    result = {'revision': _revision(current)}
    if key == 'runtime':
        scripts = []
        if not root.is_symlink():
            scripts = sorted(p.name for p in root.glob('*.lua')
                             if _valid(p.name) and not p.is_symlink() and p.is_file())
        result.update(limits=_limits(current) if current is not None else DEFAULTS.copy(),
                      scripts=scripts, defaults=DEFAULTS.copy())
    else:
        profile = _profile(current)
        _validate_value(profile['values'], -1)
        result.update(enabled=profile['enabled'], values=profile['values'])
    return result
