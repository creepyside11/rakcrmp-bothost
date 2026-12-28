'use strict';

// The native Telegram back action must close only the topmost open layer.
function showPanelDialog(dialog, backAction = () => dialog.close()) {
  dialog.showModal();
  const back = window.Telegram?.WebApp?.BackButton;
  if (!back || !window.Telegram.WebApp.initData) return;
  const onBack = () => { if (dialog.open) backAction(); };
  try {
    back.onClick(onBack);
    back.show();
    dialog.addEventListener('close', () => {
      back.offClick(onBack);
      if (!document.querySelector('#setting-page[open], #server-menu[open]')) back.hide();
    }, { once: true });
  } catch { /* Older WebViews still have the in-page controls. */ }
}

function shortServerName(value) {
  const name = String(value || '').trim();
  return name.replace(/^black\s*russia(?:\s*[|:–—-]\s*|\s+)/i, '').trim() || name;
}

// Match abbreviated account names without ever changing the original API value.
function serverIndex(rows) {
  const byName = new Map(), aliases = new Map();
  for (const row of rows) {
    if (!row?.name) continue;
    byName.set(row.name.trim().toLowerCase(), row);
    for (const raw of [shortServerName(row.name), row.firstname, row.id || '']) {
      const key = String(raw || '').trim().toLowerCase();
      if (key) aliases.set(key, aliases.has(key) && aliases.get(key) !== row ? null : row);
    }
  }
  return value => byName.get(value.trim().toLowerCase()) || aliases.get(shortServerName(value).toLowerCase());
}

function makeServerPicker(fetchOnline) {
  const menu = document.createElement('dialog');
  menu.id = 'server-menu';
  menu.setAttribute('aria-labelledby', 'server-menu-title');
  menu.innerHTML = `
    <div class="server-menu-head">
      <h2 id="server-menu-title">Выберите сервер</h2>
      <button type="button" class="icon" data-dismiss aria-label="Закрыть выбор сервера">×</button>
    </div>
    <label class="search-wrap"><span class="search-mark" aria-hidden="true"></span>
      <input type="search" autocomplete="off" placeholder="Название или номер" aria-label="Поиск сервера">
    </label>
    <div class="server-menu-tools">
      <span class="muted" role="status"></span>
      <button type="button" data-refresh>Обновить</button>
    </div>
    <div class="server-options" role="group" aria-label="Серверы"></div>`;
  document.body.append(menu);
  const search = menu.querySelector('input');
  const list = menu.querySelector('.server-options');
  const status = menu.querySelector('[role=status]');
  const refresh = menu.querySelector('[data-refresh]');
  const controls = [];
  let current, records = [], lookup = serverIndex([]), stale = false, updated = 0, pending = null;

  function part(tag, cls, text) {
    const node = document.createElement(tag);
    node.className = cls;
    node.textContent = text;
    return node;
  }

  function describe(target, value, compact = false) {
    const row = lookup(value);
    const name = value ? shortServerName(value) : 'Все серверы';
    target.replaceChildren(part('span', 'server-name', name));
    if (value) {
      const known = row && (row.maxonline > 0 || row.online > 0);
      const total = known ? row.online + (row.maxonline > 0 ? ' / ' + row.maxonline : '') : '—';
      const text = (stale && known ? '≈ ' : '') + total;
      const count = part('span', 'server-population', compact ? text : 'Онлайн ' + text);
      count.classList.toggle('unknown', !known);
      if (known && !stale) count.classList.add('fresh');
      if (stale && known) count.title = 'Последние доступные данные';
      target.append(count);
      if (!compact && row?.id) target.prepend(part('span', 'server-number', '#' + row.id));
      target.setAttribute('aria-label', name + ', онлайн ' + (known ? text : 'неизвестен'));
    } else {
      target.setAttribute('aria-label', name);
    }
  }

  function paint(control) {
    const {button, filter} = control;
    if (button.value || filter) describe(button, button.value, true);
    else {
      button.textContent = 'Выбрать сервер';
      button.setAttribute('aria-label', 'Выбрать сервер');
    }
  }

  function draw(scrollToSelection = false) {
    if (!current) return;
    const {button, filter, manual, names} = current;
    const q = search.value.trim().toLowerCase();
    const values = filter ? ['', ...names] : names.length ? names : records.map(row => row.name);
    const entries = values.filter(value => {
      if (!q) return true;
      if (!value) return 'все серверы'.includes(q);
      const row = lookup(value);
      return shortServerName(value).toLowerCase().includes(q) || row?.firstname?.toLowerCase().includes(q)
        || Boolean(row?.id && String(row.id).startsWith(q.replace(/^#/, '')));
    });
    const focused = list.contains(document.activeElement) ? document.activeElement.value : null;
    const oldScroll = list.scrollTop;
    const options = entries.map(value => {
      const option = part('button', 'server-option', '');
      option.type = 'button';
      option.value = value;
      option.setAttribute('aria-pressed', String(value === button.value));
      describe(option, value);
      return option;
    });
    if (manual && q && !entries.some(value => shortServerName(value).toLowerCase() === q || value.toLowerCase() === q)) {
      const option = part('button', 'server-option manual-option', 'Указать вручную · ' + search.value.trim());
      option.type = 'button';
      option.value = search.value.trim();
      options.push(option);
    }
    list.replaceChildren(...options);
    if (!options.length) {
      list.append(part('p', 'muted', pending && !values.length ? 'Загрузка серверов…'
        : q ? 'Сервер не найден. Попробуйте другое название.'
        : 'Список недоступен. Попробуйте обновить.'));
    }
    status.textContent = pending ? 'Обновляем онлайн…' : stale && records.length ? 'Сохранённые данные'
      : !records.length ? 'Онлайн недоступен' : 'Серверов · ' + entries.filter(Boolean).length;
    refresh.disabled = !!pending;
    list.scrollTop = oldScroll;
    const item = options.find(el => el.value === (scrollToSelection ? button.value : focused));
    if (scrollToSelection) item?.scrollIntoView({block:'nearest'});
    else item?.focus({preventScroll:true});
  }

  async function load(force = false) {
    if (pending || (!force && Date.now() - updated < 60000)) return;
    const ticket = pending = new AbortController();
    const timeout = setTimeout(() => ticket.abort(), 12000);
    draw();
    try {
      const data = await fetchOnline(ticket.signal);
      if (ticket !== pending) return;
      const rows = (data.servers || []).filter(row => typeof row?.name === 'string' && row.name.trim());
      if (!rows.length) throw Error('Нет данных');
      records = rows;
      lookup = serverIndex(rows);
      stale = !!data.stale;
      updated = Date.now();
    } catch {
      if (ticket === pending) stale = true;
    } finally {
      clearTimeout(timeout);
      if (ticket === pending) {
        pending = null;
        controls.forEach(paint);
        draw();
      }
    }
  }

  function close() {
    if (current) current.button.setAttribute('aria-expanded', 'false');
    current = null;
    if (menu.open) menu.close();
  }
  function bind(button, {filter = false, manual = false, change = () => {}} = {}) {
    const control = {button, filter, manual, names: [], change};
    controls.push(control);
    button.onclick = () => {
      current = control;
      search.value = '';
      search.placeholder = manual ? 'Поиск или ручной ввод' : 'Название или номер';
      list.replaceChildren();
      button.setAttribute('aria-expanded', 'true');
      showPanelDialog(menu, close);
      draw(true);
      load();
    };
    return (values, selected = button.value) => {
      const names = [...new Set(values.filter(Boolean))];
      const value = names.includes(selected) ? selected : filter || manual ? '' : names[0] || '';
      if (button.value === value && names.length === control.names.length && names.every((n,i) => n === control.names[i])) return;
      control.names = names;
      button.value = value;
      paint(control);
      if (current === control) draw();
    };
  }
  list.onclick = event => {
    const option = event.target.closest('button');
    if (!option || !current) return;
    const control = current;
    control.button.value = option.value;
    paint(control);
    close();
    control.change(option.value);
  };
  search.oninput = () => { list.scrollTop = 0; draw(); };
  menu.onkeydown = event => {
    if (event.isComposing) return;
    if (event.target === search && event.key === 'Enter') {
      event.preventDefault();
      list.querySelector('button')?.click();
      return;
    }
    if (!['ArrowDown','ArrowUp'].includes(event.key)) return;
    event.preventDefault();
    const options = [...list.querySelectorAll('button')];
    const index = options.indexOf(document.activeElement);
    const next = event.key === 'ArrowDown' ? index + 1 : index < 0 ? options.length - 1 : index - 1;
    options[next]?.focus();
    if (next < 0) search.focus();
  };
  menu.querySelector('[data-dismiss]').onclick = close;
  menu.oncancel = event => { event.preventDefault(); close(); };
  menu.onclick = event => {
    if (event.target !== menu) return;
    const b = menu.getBoundingClientRect();
    if (event.clientX < b.left || event.clientX > b.right || event.clientY < b.top || event.clientY > b.bottom) close();
  };
  refresh.onclick = () => load(true);
  return {
    bind, load,
    reset() {
      close();
      pending?.abort();
      pending = null;
      records = [];
      lookup = serverIndex([]);
      updated = 0;
      stale = false;
      for (const control of controls) {
        control.names = [];
        control.button.value = '';
        paint(control);
      }
    }
  };
}
