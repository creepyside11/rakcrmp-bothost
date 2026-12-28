'use strict';

// A single Telegram handler prevents a back tap from closing two stacked dialogs.
const panelDialogs = [];
function panelBack() {
  const top = [...panelDialogs].reverse().find(layer => layer.dialog.open);
  top?.backAction();
}

function showPanelDialog(dialog, backAction = () => dialog.close()) {
  dialog.showModal();
  const app = window.Telegram?.WebApp;
  const back = app?.BackButton;
  if (!back || !app.initData || app.isVersionAtLeast?.('6.1') === false) return;
  const layer = {dialog, backAction};
  panelDialogs.push(layer);
  dialog.addEventListener('close', () => {
    panelDialogs.splice(panelDialogs.indexOf(layer), 1);
    if (!panelDialogs.length) {
      back.offClick(panelBack);
      back.hide();
    }
  }, {once: true});
  if (panelDialogs.length === 1) {
    back.onClick(panelBack);
    back.show();
  }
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

function makePanelPicker(fetchOnline) {
  const menu = document.createElement('dialog');
  menu.id = 'server-menu';
  menu.setAttribute('aria-labelledby', 'server-menu-title');
  menu.innerHTML = `
    <div class="server-menu-head">
      <h2 id="server-menu-title">Выберите сервер</h2>
      <button type="button" class="icon" data-dismiss aria-label="Закрыть меню">×</button>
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
  const heading = menu.querySelector('h2');
  const controls = [];
  const fields = new WeakMap();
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

  function serverOptions() {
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
    if (!options.length) {
      options.push(part('p', 'muted', pending && !values.length ? 'Загрузка серверов…'
        : q ? 'Сервер не найден. Попробуйте другое название.'
        : 'Список недоступен. Попробуйте обновить.'));
    }
    status.textContent = pending ? 'Обновляем онлайн…' : stale && records.length ? 'Сохранённые данные'
      : !records.length ? 'Онлайн недоступен' : 'Серверов · ' + entries.filter(Boolean).length;
    refresh.disabled = !!pending;
    return options;
  }

  function choiceOptions() {
    const {items, selected, decorate} = current;
    const q = search.value.trim().toLowerCase();
    const options = [];
    items.forEach((item, index) => {
      if (q && ![item.label, item.note].some(text => String(text ?? '').toLowerCase().includes(q))) return;
      const option = part('button', 'server-option choice-option', '');
      option.type = 'button';
      // Keep arbitrary API values (including proxy URLs) out of the option DOM.
      option.value = String(index);
      if (selected !== undefined) option.setAttribute('aria-pressed', String(item.value === selected));
      const name = part('span', 'server-name', item.label);
      decorate?.(name, item);
      if (item.note) name.append(part('small', 'choice-note', item.note));
      option.append(name);
      options.push(option);
    });
    status.textContent = 'Вариантов · ' + options.length;
    return options.length ? options : [part('p', 'muted', q ? 'Ничего не найдено' : 'Нет доступных вариантов')];
  }

  function draw(scrollToSelection = false) {
    if (!current) return;
    const focused = list.contains(document.activeElement) ? document.activeElement.value : null;
    const oldScroll = list.scrollTop;
    const options = current.items ? choiceOptions() : serverOptions();
    list.replaceChildren(...options);
    list.scrollTop = oldScroll;
    const item = scrollToSelection ? list.querySelector('[aria-pressed=true]')
      : options.find(el => el.value === focused);
    if (scrollToSelection) item?.scrollIntoView({block:'nearest'});
    else item?.focus({preventScroll:true});
  }

  async function load(force = false) {
    if (pending || (!force && Date.now() - updated < 60000)) return;
    const ticket = pending = new AbortController();
    const timeout = setTimeout(() => ticket.abort(), 12000);
    if (!current?.items) draw();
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
        if (!current?.items) draw();
      }
    }
  }

  function close(result = null) {
    const previous = current;
    current = null;
    previous?.source?.setAttribute('aria-expanded', 'false');
    if (menu.open) menu.close();
    previous?.resolve?.(result);
  }

  function open(control) {
    if (current) close();
    current = control;
    control.source ??= control.button;
    const isChoice = Boolean(control.items);
    // Keep the search field still while filtering, even in a short list.
    if (isChoice) {
      const rows = Math.min(8, Math.max(2, control.items.length));
      menu.style.setProperty('--menu-height', (204 + 54 * rows) + 'px');
    }
    const title = control.title || 'Выберите сервер';
    heading.textContent = title;
    list.setAttribute('aria-label', title);
    menu.classList.toggle('choice-menu', isChoice);
    refresh.hidden = isChoice;
    search.value = '';
    search.placeholder = isChoice ? 'Поиск по списку' : control.manual ? 'Поиск или ручной ввод' : 'Название или номер';
    search.setAttribute('aria-label', isChoice ? 'Поиск по списку' : 'Поиск сервера');
    list.replaceChildren();
    control.source?.setAttribute('aria-expanded', 'true');
    showPanelDialog(menu, () => close());
    draw(true);
    if (!isChoice) load();
  }

  // Transient action lists return the original typed value, including the empty string.
  function pick(title, items, {selected, decorate, source} = {}) {
    return new Promise(resolve => open({title, items, selected, decorate, source, resolve}));
  }

  function setValue(button, value) {
    const field = fields.get(button);
    if (!field) return;
    const item = field.items.find(entry => entry.value === String(value)) || field.items[0];
    const label = item?.label ?? field.placeholder;
    button.value = item?.value ?? '';
    field.selected = button.value;
    button.replaceChildren(part('span', 'server-name', label));
    button.setAttribute('aria-label', field.title + ' · ' + label);
    if (current === field) draw();
  }

  function setChoices(button, items, selected = button.value) {
    let field = fields.get(button);
    if (!field) {
      field = {button, title: button.dataset.choice, placeholder: button.textContent.trim()};
      fields.set(button, field);
      button.onclick = () => open(field);
    }
    field.items = items.map(item => ({...item, value: String(item.value)}));
    button.disabled = !items.length;
    setValue(button, selected);
  }

  function bind(button, {filter = false, manual = false, change = () => {}} = {}) {
    const control = {button, filter, manual, names: [], change};
    controls.push(control);
    button.onclick = () => open(control);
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
    if (control.items) {
      const item = control.items[Number(option.value)];
      if (!item) return;
      close(item.value);
      if (control.button && control.button.value !== item.value) {
        setValue(control.button, item.value);
        control.button.dispatchEvent(new Event('change', {bubbles: true}));
      }
      return;
    }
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
  menu.querySelector('[data-dismiss]').onclick = () => close();
  menu.oncancel = event => { event.preventDefault(); close(); };
  menu.onclick = event => {
    if (event.target !== menu) return;
    const b = menu.getBoundingClientRect();
    if (event.clientX < b.left || event.clientX > b.right || event.clientY < b.top || event.clientY > b.bottom) close();
  };
  refresh.onclick = () => load(true);
  return {
    bind, load, setChoices, setValue, pick,
    dismissWithin(element) {
      if (current?.source && element.contains(current.source)) close();
    },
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
