'use strict';

function makeLuaPanel({api, picker, choose, good, fail, settingPage}) {
  const el = key => document.getElementById('lua-' + key);
  const panel = el('panel'), form = el('form'), rows = el('rows');
  const limits = ['tick_ms', 'timeout_ms', 'events', 'timers', 'actions'];
  const types = {string: 'Текст', number: 'Число', boolean: 'Да / нет', object: 'JSON'};
  let runtime, saved, script = '', request, dirty = false, saving = false;
  const modeButtons = [...panel.querySelectorAll('[data-ms]')];

  function timing() {
    const ms = Number(el('tick_ms').value);
    el('ms').textContent = ms + ' мс';
    el('hz').textContent = (1000 / ms).toLocaleString('ru', {maximumFractionDigits: 1}) + ' Гц';
    el('tick_ms').setAttribute('aria-valuetext', ms + ' миллисекунд');
    for (const button of modeButtons) button.setAttribute('aria-pressed', Number(button.dataset.ms) === ms);
    el('cost').textContent = ms < 250
      ? 'Частые вызовы повышают нагрузку на процессор, особенно при большом числе ботов.'
      : 'Чем больше интервал, тем реже обновляются скрипт и маршрут. События поступают отдельно.';
  }

  function showLimits(data) {
    for (const key of limits) el(key).value = data[key];
    timing();
  }

  function setDirty(value) {
    dirty = value;
    el('save').disabled = el('undo').disabled = !value || saving;
    el('save').textContent = saving ? 'Сохраняем…' : value ? 'Сохранить' : 'Сохранено';
    el('count').textContent = rows.children.length + ' / 64';
    el('add').disabled = rows.children.length >= 64;
    el('effect').textContent = el('enabled').checked
      ? 'Скрипт получит значения при следующем событии. Если он читает их только при запуске, перезапустите его.'
      : 'Значения останутся в панели. Скрипт получит пустой набор параметров.';
  }

  async function canLeave() {
    if (panel.hidden) return true;
    if (saving) return false;
    return !dirty || Boolean(await choose('Отменить несохранённые изменения?', [
      {label: 'Выйти без сохранения', value: true},
    ]));
  }

  function addRow(name = '', value = '') {
    const row = document.createElement('div');
    row.className = 'lua-row';
    row.innerHTML = '<input class="lua-key" aria-label="Ключ" required maxlength="100" placeholder="Ключ" spellcheck="false">' +
      '<button class="lua-kind" type="button" aria-haspopup="dialog"></button>' +
      '<button class="icon" type="button" aria-label="Удалить параметр">×</button><div class="lua-value"></div>';
    const key = row.querySelector('.lua-key'), kind = row.querySelector('.lua-kind');
    const target = row.querySelector('.lua-value');
    key.value = name;
    function control(type, initial) {
      kind.textContent = types[type];
      kind.dataset.type = type;
      kind.setAttribute('aria-label', 'Тип значения · ' + types[type]);
      const field = document.createElement(['object','string'].includes(type) ? 'textarea' : 'input');
      field.setAttribute('aria-label', 'Значение');
      if (type === 'boolean') {
        field.type = 'checkbox';
        field.checked = initial === true;
        const label = document.createElement('label');
        label.className = 'fld-check';
        const text = document.createElement('span');
        field.onchange = () => { text.textContent = field.checked ? 'Да' : 'Нет'; };
        field.onchange();
        label.append(field, text);
        target.replaceChildren(label);
      } else {
        if (type === 'number') {
          field.type = 'number';
          field.step = 'any';
          field.required = true;
        } else {
          field.rows = type === 'object' ? 3 : 1;
          field.spellcheck = false;
        }
        field.placeholder = 'Значение';
        field.value = type === 'object' ? JSON.stringify(initial) : String(initial);
        target.replaceChildren(field);
      }
    }
    control(typeof value, value);
    kind.onclick = async () => {
      const type = await picker.pick('Тип значения', Object.entries(types).map(([value,label]) => ({value,label})),
        {selected: kind.dataset.type, source: kind});
      if (!type || type === kind.dataset.type || !row.isConnected) return;
      const field = target.querySelector('input,textarea');
      const raw = field.type === 'checkbox' ? String(field.checked) : field.value;
      control(type, type === 'boolean' ? raw === 'true' : type === 'object' ? {} : raw);
      setDirty(true);
      target.querySelector('input,textarea').focus();
    };
    row.querySelector('.icon').onclick = () => {
      row.remove();
      setDirty(true);
      el('add').focus();
    };
    rows.append(row);
    return key;
  }

  function readValues() {
    const values = Object.create(null);
    function invalid(field, message) {
      field.focus();
      throw new Error(message);
    }
    for (const row of rows.children) {
      const key = row.querySelector('.lua-key'), name = key.value;
      const type = row.querySelector('.lua-kind').dataset.type;
      const field = row.querySelector('.lua-value input, .lua-value textarea');
      if (!name.trim()) invalid(key, 'Введите имя параметра.');
      if (Object.hasOwn(values, name)) invalid(key, 'Ключ «' + name + '» повторяется.');
      let value = field.value;
      if (type === 'boolean') value = field.checked;
      if (type === 'number') {
        value = field.valueAsNumber;
        if (!Number.isFinite(value)) invalid(field, 'Введите число.');
        if (Number.isInteger(value) && !Number.isSafeInteger(value)) invalid(field, 'Передайте большое целое число как текст.');
      }
      if (type === 'object') {
        try {
          value = JSON.parse(value, (_, item) => {
            if (typeof item === 'number' && (!Number.isFinite(item) ||
                (Number.isInteger(item) && !Number.isSafeInteger(item)))) throw new Error();
            return item;
          });
        }
        catch { invalid(field, 'Проверьте JSON в поле «' + name + '».'); }
      }
      values[name] = value;
    }
    return {enabled: el('enabled').checked, values};
  }

  function render() {
    const single = Boolean(script);
    const empty = single && !runtime.scripts.length;
    el('runtime').hidden = single;
    el('script').hidden = !single;
    for (const key of limits) el(key).disabled = single;
    el('empty').hidden = !empty;
    el('editor').hidden = !single || empty;
    el('file').hidden = empty;
    el('actions-bar').hidden = empty;
    rows.replaceChildren();
    if (!single) showLimits(saved.limits);
    else if (!empty) {
      el('file').textContent = script;
      el('enabled').checked = saved.enabled;
      for (const [name,value] of Object.entries(saved.values)) addRow(name, value);
    }
    form.hidden = false;
    setDirty(false);
  }

  async function load(name = '') {
    request?.abort();
    const pending = request = new AbortController();
    script = name;
    dirty = false;
    form.hidden = true;
    el('retry').hidden = true;
    el('other').hidden = true;
    el('status').hidden = false;
    el('status').textContent = 'Загружаем настройки Lua…';
    el('one').disabled = !name;
    el('one').setAttribute('aria-pressed', Boolean(name));
    el('all').setAttribute('aria-pressed', !name);
    try {
      const data = name === ':empty' ? {} :
        (await api('settings', {lua: name ? {script: name} : {}}, pending.signal)).result?.lua;
      if (request !== pending) return;
      if (!data) throw new Error('Обновите сервер панели для поддержки настроек Lua.');
      saved = data;
      if (!name) runtime = data;
      el('one').disabled = false;
      el('status').hidden = true;
      render();
    } catch (error) {
      if (request !== pending) return;
      el('status').hidden = false;
      el('status').textContent = error.message;
      el('retry').hidden = false;
      el('other').hidden = !name || !runtime || runtime.scripts.length < 2;
    } finally {
      if (request === pending) request = null;
    }
  }

  function show(visible) {
    request?.abort();
    request = runtime = saved = null;
    dirty = saving = false;
    el('fields').disabled = false;
    panel.hidden = !visible;
    rows.replaceChildren();
    if (visible) load();
  }

  settingPage.addEventListener('close', () => { if (!settingPage.open) show(false); });
  el('retry').onclick = () => load(script);
  el('refresh').onclick = async () => {
    await load();
    if (runtime && !request && !panel.hidden && el('status').hidden) load(runtime.scripts[0] || ':empty');
  };
  el('all').onclick = async () => { if (script && await canLeave()) load(); };
  el('one').onclick = async () => {
    if (!request && !script && await canLeave() && runtime) load(runtime.scripts[0] || ':empty');
  };
  el('file').onclick = el('other').onclick = async event => {
    const name = await picker.pick('Скрипт Lua', runtime.scripts.map(value => ({value, label: value})),
      {source: event.currentTarget, selected: script});
    if (name && name !== script && await canLeave() && !panel.hidden) load(name);
  };
  el('undo').onclick = render;
  el('defaults').onclick = () => { showLimits(runtime.defaults); setDirty(true); };
  el('add').onclick = () => { const key = addRow(); setDirty(true); key.focus(); };
  for (const button of modeButtons) button.onclick = () => {
    el('tick_ms').value = button.dataset.ms;
    timing();
    setDirty(true);
  };
  form.oninput = () => { if (!script) timing(); setDirty(true); };
  form.onsubmit = async event => {
    event.preventDefault();
    if (!dirty || saving || request) return;
    const pending = request = new AbortController();
    try {
      const save = script ? readValues() : Object.fromEntries(limits.map(key => [key, el(key).valueAsNumber]));
      const lua = {save, revision: saved.revision};
      if (script) lua.script = script;
      el('fields').disabled = saving = true;
      setDirty(true);
      const data = (await api('settings', {lua}, pending.signal)).result?.lua;
      if (request !== pending) return;
      if (!data) throw new Error('Сервер не подтвердил сохранение.');
      saved = data;
      if (!script) runtime = data;
      render();
      good(script ? 'Параметры сохранены' : 'Лимиты и интервал сохранены');
    } catch (error) {
      if (request === pending) fail(error);
    } finally {
      if (request === pending) {
        request = null;
        el('fields').disabled = saving = false;
        setDirty(dirty);
      }
    }
  };
  return {show, canLeave};
}
