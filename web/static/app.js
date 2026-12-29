const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const TG = window.Telegram?.WebApp;
const VIEW_NAMES = { accounts: 'Аккаунты', proxy: 'Прокси', create: 'Добавить', curator: 'ИИ Куратор', more: 'Настройки' };
const TASK_NAMES = {
  lvl: 'Прокачка', quest: 'Квесты', mine: 'Шахта', factory: 'Завод',
  bus: 'Автобус', farm: 'Ферма', level_check: 'Проверка уровня',
  ad: 'Реклама', gather: 'Сбор по точкам', gather2: 'Сбор по точкам #2',
  stop: 'Без задачи',
};
// Режимы, с которых аккаунт нельзя переключить. Должно совпадать с
// LOCKED_TASKS в logic/settings.py: панель только не даёт нажать, отказ
// всё равно приходит с сервера.
const LOCKED_TASKS = ['ad'];
const STATUS_LABELS = {
  game: 'В игре', connecting: 'Подключение', offline: 'Остановлен',
  banned: 'Бан', error: 'Ошибка',
};
const DIRECT_PROXY = { label: 'Напрямую, через IP Bothost', value: '' };
const S = {
  token: null, user: null, authMethod: '', config: null, project: null,
  view: 'accounts', bots: [], stateReady: false, stateAt: null, refreshRequest: null,
  vpn: { nodes: [], summary: {}, saved: [] },
  vpnList: { nodes: [], page: 1, pages: 1, total: 0 },
  vpnLoaded: false, vpnQuery: '', vpnUsable: false, vpnPage: 1, vpnRequest: 0, vpnLoading: false,
  createProxy: DIRECT_PROXY, proxyNames: new Map(),
  filter: 'all', serverFilter: '', sort: 'status', query: '',
  onlyFavorites: false, selectMode: false, picked: new Set(), pendingBots: new Set(),
  switchPending: false, bulkPending: false, timer: null,
};

async function request(path, body, signal) {
  const headers = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (S.token) headers['X-Rak-Token'] = S.token;
  let response;
  try {
    response = await fetch(path, {
      method: body === undefined ? 'GET' : 'POST',
      headers, credentials: 'same-origin',
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
  } catch {
    throw new Error('Сеть недоступна');
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || `Ошибка ${response.status}`);
    error.status = response.status;
    throw error;
  }
  return data;
}

const api = (path, body = {}, signal) => request('/api/' + path, body, signal);
const getJSON = (path) => request(path);
const settingPage = $('#setting-page');
let settingsRequest = null;
const picker = makePanelPicker(signal => request('/api/online', undefined, signal));
const setCreateServers = picker.bind($('#c-server'));
const setFilterServers = picker.bind($('#server-filter'), {
  filter: true,
  change(value) {
    S.serverFilter = value;
    renderBots();
    renderBulk();
  },
});

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (char) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]
  ));
}

function toast(text, kind = '') {
  const el = document.createElement('div');
  el.className = 'toast ' + kind;
  el.textContent = text;
  $(settingPage.open ? '#setting-notices' : '#toasts').appendChild(el);
  setTimeout(() => el.remove(), 4000);
}

const fail = (error) => toast(error?.message || 'Действие не выполнено', 'bad');
const good = (text) => toast(text, 'ok');
const curator = typeof makeCurator === 'function'
  ? makeCurator({ post: api, esc, toast, fail, good })
  : { open() {}, close() {}, reset() {} };

let settleSheet = null;
let cleanupSheet = null;

function closeSheet(value = null) {
  const dialog = $('#sheet-wrap');
  const resolve = settleSheet;
  const cleanup = cleanupSheet;
  settleSheet = null;
  cleanupSheet = null;
  cleanup?.();
  if (dialog.open) dialog.close();
  $('#sheet').replaceChildren();
  resolve?.(value);
}

function openSheet(title, html = '', resolve = null) {
  closeSheet();
  const sheet = $('#sheet');
  sheet.innerHTML = `<div class="sheet-head"><h3 id="sheet-title">${esc(title)}</h3>
    <button type="button" class="icon" aria-label="Закрыть окно" data-close>×</button></div>${html}`;
  $('[data-close]', sheet).onclick = () => closeSheet();
  settleSheet = resolve;
  showPanelDialog($('#sheet-wrap'), () => closeSheet());
  return sheet;
}

function choose(title, options, {selected, source, hint = ''} = {}) {
  const usage = countProxyAccounts(S.bots);
  // Only an explicit confirmation gets a separate cancel/confirm sheet.
  if (options.length !== 1 || options[0].value !== true) {
    closeSheet();
    return picker.pick(title, options, {
      selected, source,
      decorate(name, option) {
        if (option.proxyKey) name.insertAdjacentHTML('beforeend', proxyCountsMarkup(option.proxyKey, usage));
      },
    });
  }
  return new Promise(resolve => {
    const sheet = openSheet(title, hint ? `<p class="hint">${esc(hint)}</p>` : '', resolve);
    const option = options[0];
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'opt';
    button.innerHTML = `<span class="proxy-line"><span>${esc(option.label)}</span>${proxyCountsMarkup(option.proxyKey, usage)}</span>
      ${option.note ? `<small>${esc(option.note)}</small>` : ''}`;
    button.onclick = () => closeSheet(true);
    sheet.appendChild(button);
    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.className = 'btn';
    cancel.textContent = 'Отмена';
    cancel.onclick = () => closeSheet();
    sheet.appendChild(cancel);
  });
}

function askForm(title, fields) {
  return new Promise((resolve) => {
    const sheet = openSheet(title, '<form class="form" id="ask-form"></form>', resolve);
    const form = $('#ask-form', sheet);
    for (const field of fields) {
      const label = document.createElement('label');
      label.className = 'fld';
      const text = document.createElement('span');
      text.textContent = field.label;
      const input = document.createElement('input');
      input.name = field.name;
      input.type = field.type || 'text';
      input.value = field.value ?? '';
      input.placeholder = field.placeholder || '';
      input.required = !field.optional;
      if (field.min != null) input.min = field.min;
      if (field.max != null) input.max = field.max;
      if (field.step != null) input.step = field.step;
      label.append(text, input);
      form.appendChild(label);
    }
    const ok = document.createElement('button');
    ok.className = 'btn btn-solid btn-block';
    ok.textContent = 'Готово';
    ok.type = 'submit';
    form.appendChild(ok);
    form.onsubmit = (event) => {
      event.preventDefault();
      closeSheet(Object.fromEntries([...new FormData(form)].map(([key, value]) => [key, value.trim()])));
    };
  });
}

function showGateError(message = '') {
  const error = $('#gate-err');
  error.textContent = message;
  error.hidden = !message;
}

async function showGate({ resume = false, message = '' } = {}) {
  curator.reset();
  clearInterval(S.timer);
  S.timer = null;
  S.token = null;
  S.user = null;
  S.authMethod = '';
  S.stateReady = false;
  S.stateAt = null;
  S.bots = [];
  S.project = null;
  S.config = null;
  S.picked.clear();
  S.pendingBots.clear();
  S.vpn = { nodes: [], summary: {}, saved: [] };
  S.vpnList = { nodes: [], page: 1, pages: 1, total: 0 };
  S.vpnLoaded = false;
  S.vpnLoading = false;
  S.createProxy = DIRECT_PROXY;
  S.proxyNames.clear();
  renderCreateProxy();
  S.vpnRequest++;
  closeSheet();
  if (settingPage.open) settingPage.close();
  showApi(false);
  settingsRequest?.abort();
  settingsRequest = null;
  $('#ai-key').value = '';
  picker.reset();
  $('#app').hidden = true;
  $('#gate').hidden = false;
  setSelectMode(false);
  resetFilters();
  setLive('offline');
  $('#gate-sub').textContent = 'Откройте Telegram-бота и нажмите «Открыть панель».';
  $('#gate-telegram').hidden = !TG?.initData;
  $('#login-form').hidden = true;
  $('#key-form').hidden = true;
  showGateError(message);

  try {
    const session = await getJSON('/api/session');
    if (resume && session.authed) {
      S.authMethod = session.login ? 'Пароль панели' : 'Сохранённый сеанс';
      return enter();
    }
    $('#login-form').hidden = !session.password_login;
    $('#key-form').hidden = !session.key_login;
    if (session.password_login || session.key_login) {
      $('#gate-sub').textContent = 'Введите данные для входа.';
    }
  } catch (error) {
    if (!message) showGateError(error.message);
  }
}

async function doTelegram() {
  const button = $('#gate-telegram');
  button.disabled = true;
  showGateError();
  try {
    const result = await api('tg', { initData: TG.initData });
    S.token = result.token;
    S.user = result.user;
    S.authMethod = 'Telegram';
    await enter();
  } catch (error) {
    await showGate({ message: 'Telegram не подтвердил вход. ' + error.message });
  } finally {
    button.disabled = false;
  }
}

async function doLogin(event, method) {
  event.preventDefault();
  const form = event.currentTarget;
  const button = $('button[type=submit]', form);
  button.disabled = true;
  showGateError();
  try {
    const payload = method === 'key'
      ? { token: $('#in-key').value.trim() }
      : { login: $('#in-login').value.trim(), password: $('#in-pass').value };
    await api(method, payload);
    form.reset();
    S.authMethod = method === 'key' ? 'Ключ доступа' : 'Пароль панели';
    await enter();
  } catch (error) {
    showGateError(error.message);
  } finally {
    button.disabled = false;
  }
}

async function boot() {
  if (TG?.initData) {
    TG.ready();
    TG.expand();
    try { TG.setHeaderColor(document.querySelector('meta[name=theme-color]').content); } catch {}
    try { TG.setBackgroundColor?.('#f6f7f9'); } catch {}
    try { TG.setBottomBarColor?.('#ffffff'); } catch {}
    return doTelegram();
  }
  return showGate({ resume: true });
}

async function enter() {
  $('#gate').hidden = true;
  $('#app').hidden = false;
  showView('accounts');

  try {
    S.config = await getJSON('/api/config');
  } catch (error) {
    if (error.status === 401) return showGate({ message: 'Сеанс завершён. Войди снова.' });
    S.config = { servers: [], tasks: [] };
    fail(error);
  }
  fillForms();
  renderWho();
  renderBots();
  await refresh();
  if (!$('#app').hidden) startPolling();
}

function renderWho() {
  const user = S.user;
  $('#who').textContent = user ? (user.first_name || user.username || '') : '';
  $('#m-tg').textContent = user?.username ? '@' + user.username : (S.authMethod || '—');
  const project = projectTitle();
  $('#m-project').textContent = project;
  $('#account-project').textContent = project === '—' ? 'Панель управления' : project;
  $('#m-servers').textContent = String((S.config?.servers || []).length);
}

/* ---------- проект ---------- */

function projectList() {
  return (S.config && S.config.projects) || [];
}

function projectTitle() {
  if (S.project?.title) return S.project.title;
  const list = projectList();
  const active = (S.config && S.config.active_project) || '';
  const hit = list.find((p) => p.key === active);
  if (hit) return hit.title;
  return active || '—';
}

function fillProjects() {
  const active = currentProject();
  picker.setChoices($('#p-project'), projectList().map(project => ({
    value: project.key,
    label: project.title + (project.key === active ? ' • активный' : ''),
  })), active);
}

async function onSwitchProject() {
  const key = $('#p-project').value;
  if (!key || S.switchPending) return;
  const hit = projectList().find(p => p.key === key);
  const active = currentProject();
  if (key === active) {
    good('Этот проект уже активен');
    return;
  }
  const running = S.bots.filter(isRunning).length;
  const confirmed = await choose(`Перейти в проект «${hit?.title || key}»?`, [{
    label: 'Переключить проект', value: true,
    note: `Текущий реестр сохранится. Активных аккаунтов к остановке: ${running}.`,
  }]);
  if (!confirmed || S.switchPending || currentProject() !== active) return;
  const btn = $('#p-go');
  btn.disabled = true;
  S.switchPending = true;
  try {
    const r = await api('switch_project', { project: key });
    const res = r.result || {};
    good(`Проект: ${(res.project || {}).title || key}. ` +
         `Остановлено ${res.stopped || 0}, загружено ${res.loaded || 0}`);
    S.project = res.project?.key ? res.project : { key, title: hit?.title };
    S.bots = [];
    S.stateReady = false;
    setSelectMode(false);
    resetFilters();
    resetProjectServers(key);
    S.config = await getJSON('/api/config');
    fillForms();
    renderWho();
  } catch (e) {
    fail(e);
  } finally {
    S.switchPending = false;
    btn.disabled = false;
    await refresh(true);
  }
}

/* ---------- формы ---------- */

function resetProjectServers(key) {
  picker.reset();
  if (S.config) {
    S.config.active_project = key;
    S.config.servers = [];
  }
}

function fillForms() {
  const servers = (S.config && S.config.servers) || [];
  const tasks = S.config?.tasks || Object.keys(TASK_NAMES);
  setCreateServers(servers);
  if (S.view === 'create') picker.load();
  const taskChoices = tasks.map(value => ({value, label: TASK_NAMES[value] || value}));
  picker.setChoices($('#c-task'), taskChoices);
  picker.setChoices($('#s-task'), taskChoices);
  fillProjects();
}

function renderCreateProxy() {
  const { label, proxyKey } = S.createProxy;
  $('#c-proxy-selection').innerHTML = `<span>${esc(label)}</span>${proxyCountsMarkup(proxyKey, countProxyAccounts(S.bots))}`;
}

/* Состояние и список аккаунтов */

async function refresh(afterCurrent = false) {
  if ($('#app').hidden || (S.switchPending && !afterCurrent)) return false;
  if (S.refreshRequest) {
    if (!afterCurrent) return S.refreshRequest;
    await S.refreshRequest;
    return refresh();
  }
  S.refreshRequest = readState().finally(() => { S.refreshRequest = null; });
  return S.refreshRequest;
}

async function readState() {
  try {
    const state = await getJSON('/api/state');
    if ($('#app').hidden || S.switchPending) return false;
    if (state.error || !Array.isArray(state.bots)) {
      setLive('offline');
      renderBots();
      return false;
    }
    const project = state.project;
    if (project?.key) {
      const current = S.project?.key || S.config?.active_project;
      S.project = project;
      if (current && current !== project.key) {
        S.picked.clear();
        S.serverFilter = '';
        S.pendingBots.clear();
        closeSheet();
        resetProjectServers(project.key);
        try { S.config = await getJSON('/api/config'); } catch {}
        fillForms();
      }
    }
    S.bots = state.bots;
    const valid = new Set(S.bots.map(bot => bot.id));
    for (const id of S.picked) if (!valid.has(id)) S.picked.delete(id);
    S.stateReady = true;
    S.stateAt = new Date(Number(state.ts) > 0 ? state.ts * 1000 : Date.now());
    if (state.vpn?.nodes) {
      S.vpn = state.vpn;
      rememberProxyNames(state.vpn);
      if (!S.vpnLoaded && !S.vpnLoading) {
        S.vpnList = state.vpn;
        S.vpnLoaded = true;
      }
    }
    setLive(state.live ? 'live' : 'stale');
    renderWho();
    fillServerFilter();
    if (S.view === 'accounts') renderBots();
    renderBulk();
    if (S.view === 'proxy' && !S.vpnLoading) renderVpn();
    updateProxyCounts();
    return true;
  } catch (error) {
    if ($('#app').hidden) return false;
    if (error.status === 401) {
      await showGate({ message: 'Сеанс завершён. Войди снова.' });
      return false;
    }
    setLive('offline');
    renderBots();
    return false;
  }
}

function setLive(mode) {
  const badge = $('#live');
  badge.classList.toggle('dead', mode === 'offline');
  badge.classList.toggle('stale', mode === 'stale');
  $('em', badge).textContent = { live: 'На связи', stale: 'Снимок', offline: 'Нет связи' }[mode];
  $('#vpn-account-snapshot').hidden = !S.stateReady || mode === 'live';
  const updated = $('#last-update');
  if (S.stateAt) {
    updated.dateTime = S.stateAt.toISOString();
    updated.textContent = S.stateAt.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  } else {
    updated.removeAttribute('datetime');
    updated.textContent = '—';
  }
}

function startPolling() {
  clearInterval(S.timer);
  S.timer = setInterval(() => {
    if (!document.hidden) refresh();
  }, 4000);
}

function statusKind(bot) {
  const status = String(bot.status || '').toLowerCase();
  if (bot.banned || status.includes('забанен')) return 'banned';
  if (/ошибк|кикнут|прокси не|парковк/.test(status)) return 'error';
  if (status.includes('в игре')) return 'game';
  if (/очеред|подключени|ожидани|авторизаци/.test(status)) return 'connecting';
  return 'offline';
}

function isRunning(bot) {
  return ['game', 'connecting'].includes(statusKind(bot));
}

const statusFilter = {
  online: ['game'], connecting: ['connecting'], offline: ['offline'],
  issues: ['banned', 'error'],
};
const statusRank = {game: 0, connecting: 1, offline: 2, error: 3, banned: 4};
const russianOrder = new Intl.Collator('ru', { numeric: true, sensitivity: 'base' });
const shortMoney = new Intl.NumberFormat('ru-RU', { notation: 'compact', maximumFractionDigits: 1 });
const money = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 0 });

let favorites = new Set();
try {
  const saved = JSON.parse(localStorage.getItem('rakcrmp:favorites') || '[]');
  if (Array.isArray(saved)) favorites = new Set(saved);
} catch {}

function favoriteKey(bot) {
  return JSON.stringify([S.project?.key || S.config?.active_project || '', bot.id, bot.nickname]);
}

function toggleFavorite(bot) {
  const key = favoriteKey(bot);
  if (!favorites.delete(key)) favorites.add(key);
  try { localStorage.setItem('rakcrmp:favorites', JSON.stringify([...favorites])); } catch {}
  renderBots();
}

function visibleBots() {
  const query = S.query.toLowerCase();
  const result = S.bots.filter(bot => {
    if (statusFilter[S.filter] && !statusFilter[S.filter].includes(statusKind(bot))) return false;
    if (S.serverFilter && bot.server !== S.serverFilter) return false;
    if (S.onlyFavorites && !favorites.has(favoriteKey(bot))) return false;
    return [bot.nickname, bot.server, TASK_NAMES[bot.task] || bot.task, '#' + bot.id]
      .some(value => String(value || '').toLowerCase().includes(query));
  });
  const compare = {
    status: (a, b) => statusRank[statusKind(a)] - statusRank[statusKind(b)],
    name: (a, b) => russianOrder.compare(a.nickname || '', b.nickname || ''),
    level: (a, b) => Number(b.level_num ?? -1) - Number(a.level_num ?? -1),
    balance: (a, b) => Number(b.money || 0) - Number(a.money || 0),
    id: (a, b) => a.id - b.id,
  }[S.sort];
  return result.sort((a, b) => compare(a, b) || a.id - b.id);
}

function fillServerFilter() {
  const servers = [...new Set(S.bots.map(bot => bot.server).filter(Boolean))].sort(russianOrder.compare);
  if (!servers.includes(S.serverFilter)) S.serverFilter = '';
  setFilterServers(servers, S.serverFilter);
}

function renderFilterControls() {
  const count = Number(S.filter !== 'all') + Number(Boolean(S.serverFilter)) + Number(S.sort !== 'status');
  const badge = $('#filter-count');
  badge.textContent = String(count);
  badge.hidden = !count;
  $('#filter-toggle').classList.toggle('on', Boolean(count));
  if ($('#status-filter').value !== S.filter) picker.setValue($('#status-filter'), S.filter);
  $('#only-favorites').textContent = S.onlyFavorites ? '★' : '☆';
  $('#only-favorites').setAttribute('aria-pressed', String(S.onlyFavorites));
}

function applyFilter(value) {
  S.filter = value;
  renderBots();
  renderBulk();
}

function renderStats() {
  const counts = { all: S.bots.length, online: 0, connecting: 0, issues: 0 };
  for (const bot of S.bots) {
    const kind = statusKind(bot);
    if (kind === 'game') counts.online++;
    if (kind === 'connecting') counts.connecting++;
    if (kind === 'error' || kind === 'banned') counts.issues++;
  }
  for (const card of $$('#stat-row [data-stat]')) {
    const key = card.dataset.stat;
    const selected = S.filter === key;
    $('strong', card).textContent = S.stateReady ? counts[key] : '—';
    card.style.setProperty('--share', S.stateReady && counts.all ? (100 * counts[key] / counts.all) + '%' : '0%');
    card.classList.toggle('on', selected);
    card.setAttribute('aria-pressed', String(selected));
  }
}

function resetFilters() {
  S.query = '';
  S.serverFilter = '';
  S.onlyFavorites = false;
  S.sort = 'status';
  $('#q').value = '';
  fillServerFilter();
  picker.setValue($('#sort-bots'), S.sort);
  applyFilter('all');
}

function renderEmpty(bots) {
  const empty = $('#bots-empty');
  empty.hidden = bots.length > 0;
  empty.classList.toggle('has-device', S.stateReady && !S.bots.length);
  if (bots.length) return;
  const title = $('#bots-empty-title');
  const text = $('#bots-empty-text');
  const action = $('#bots-empty-action');
  if (!S.stateReady) {
    title.textContent = 'Ожидаем данные от RakCRMP';
    text.textContent = 'Список появится, когда панель получит состояние сервиса.';
    action.textContent = 'Обновить';
    action.onclick = () => refresh();
  } else if (S.bots.length) {
    title.textContent = 'По этим условиям ничего нет';
    text.textContent = 'Попробуй изменить поиск или сбросить фильтры.';
    action.textContent = 'Сбросить фильтры';
    action.onclick = resetFilters;
  } else {
    title.textContent = 'В этом проекте пока нет аккаунтов';
    text.textContent = 'Создай первый аккаунт, чтобы подключить его к серверу.';
    action.textContent = 'Добавить аккаунт';
    action.onclick = () => showView('create');
  }
}

function renderBots() {
  const list = $('#bots');
  const bots = visibleBots();
  const usage = countProxyAccounts(S.bots);
  const focused = document.activeElement;
  const focusCard = list.contains(focused) ? focused.closest('[data-bot-id]')?.dataset.botId : null;
  const focusAction = focusCard ? focused.dataset.act || (focused.type === 'checkbox' ? 'pick' : '') : '';
  renderStats();
  renderFilterControls();
  renderEmpty(bots);
  $('#bots-count').textContent = S.stateReady ? `Показано ${bots.length} из ${S.bots.length}` : '';

  const previous = new Map([...list.children].map(card => [card.dataset.botId, card]));
  let next = list.firstElementChild;
  for (const bot of bots) {
    const kind = statusKind(bot);
    const picked = S.picked.has(bot.id);
    const favorite = favorites.has(favoriteKey(bot));
    const busy = S.pendingBots.has(bot.id);
    const nick = bot.nickname || `Аккаунт #${bot.id}`;
    const initials = nick.split(/[\s_-]+/).filter(Boolean).slice(0, 2).map(part => [...part][0]).join('');
    const task = TASK_NAMES[bot.task] || bot.task || '—';
    const note = kind === 'error' ? bot.status : bot.lvl?.phase;
    const running = isRunning(bot);
    const id = String(bot.id);
    const card = previous.get(id) || document.createElement('article');
    previous.delete(id);
    card.className = 'bot' + (picked ? ' picked' : '');
    card.dataset.botId = id;
    card.dataset.kind = kind;
    const coords = bot.position?.length === 3
      ? bot.position.map(value => Number(value).toFixed(1)).join(' / ')
      : '';
    const levelProgress = Number(bot.exp_percent);
    const hasProgress = bot.exp_percent != null && Number.isFinite(levelProgress);
    if (hasProgress) card.style.setProperty('--level-progress', Math.min(100, Math.max(0, levelProgress)) + '%');
    else card.style.removeProperty('--level-progress');
    const gather = bot.gather && typeof bot.gather === 'object' ? bot.gather : null;
    let gatherLine = '';
    if (gather) {
      // «чего и сколько»: собираем строку вида «Реагенты 4 · Древесина 7».
      const items = gather.items && typeof gather.items === 'object' ? gather.items : {};
      const parts = Object.entries(items)
        .filter(([, count]) => Number(count) > 0)
        .sort((a, b) => Number(b[1]) - Number(a[1]))
        .slice(0, 4)
        .map(([name, count]) => `${esc(name)} ${Number(count)}`);
      const total = Number(gather.total || 0);
      const where = gather.points ? `точка ${esc(gather.point)}/${esc(gather.points)}` : '';
      const phase = gather.phase ? esc(gather.phase) : '';
      // Номер маршрута подписан прямо в строке: у сборщиков он разный,
      // и по карточке должно быть видно, какой именно бегает.
      const routeTag = gather.route === 'gather2' ? ' #2' : '';
      const tail = [where, phase].filter(Boolean).join(' · ');
      const body = parts.length ? parts.join(' · ') : 'пока ничего';
      gatherLine = `<div class="bot-gather" title="Собрано за прогон"><svg class="nav-glyph" aria-hidden="true"><use href="#box"/></svg>${routeTag} ${body}${total ? ` · всего ${total}` : ''}${tail ? ` · ${tail}` : ''}</div>`;
    }
    const title = `<span class="bot-name">${esc(nick)}</span>
      <span class="bot-srv">${esc(bot.server || 'Сервер не задан')} <span class="bot-id">· #${esc(id)}</span></span>`;
    const html = `
      <div class="bot-top">
        ${S.selectMode
          ? `<label class="bot-pick"><input type="checkbox" aria-label="Выбрать ${esc(nick)}" ${picked ? 'checked' : ''}></label>`
          : `<span class="bot-avatar" aria-hidden="true">${esc(initials)}</span>`}
        <div class="bot-top-main">
          <h3>${S.selectMode ? title : `<button type="button" class="bot-profile" data-act="details" aria-label="Карточка ${esc(nick)}">${title}</button>`}</h3>
          ${botProxyKey(bot) ? `<div class="proxy-line account-proxy"><span>${esc(botProxyLabel(bot))}</span>${proxyCountsMarkup(botProxyKey(bot), usage)}</div>` : ''}
        </div>
        ${S.selectMode ? '' : `<button type="button" class="icon pin" data-act="favorite" aria-label="${favorite ? 'Убрать из избранного' : 'В избранное'}" aria-pressed="${favorite}">${favorite ? '★' : '☆'}</button>`}
      </div>
      <div class="bot-state">
        <span class="status ${kind}" title="${esc(bot.status)}"><i class="dot ${kind}"></i>${STATUS_LABELS[kind]}</span>
        ${note ? `<span class="bot-line" title="${esc(note)}">${esc(note)}</span>` : ''}
      </div>
      ${coords ? `<div class="bot-coords" title="Текущие координаты"><svg class="nav-glyph" aria-hidden="true"><use href="#position"/></svg> ${esc(coords)}</div>` : ''}
      ${gatherLine}
      <div class="bot-meta">
        <span class="level-cell">Уровень<b class="num">${esc(bot.level_num ?? '—')}${bot.exp_percent != null ? ' · ' + esc(bot.exp_percent) + '%' : ''}</b>${hasProgress ? '<i class="level-track" aria-hidden="true"></i>' : ''}</span>
        <span>Баланс<b class="num">${shortMoney.format(bot.money || 0)}</b></span>
        <span>Задача<b title="${esc(task)}">${esc(task)}</b></span>
      </div>
      ${S.selectMode ? '' : `<div class="bot-acts">
        <button type="button" class="btn ${running ? 'btn-stop' : 'btn-solid'}" data-act="toggle" ${busy || kind === 'banned' ? 'disabled' : ''}>${busy ? 'Ждём…' : (running ? 'Стоп' : 'Старт')}</button>
        <button type="button" class="btn" data-act="task" title="${bot.task_locked ? 'Режим закреплён: сменить нельзя' : 'Сменить задачу'}" ${busy || bot.task_locked ? 'disabled' : ''}>${bot.task_locked ? 'Режим 🔒' : 'Задача'}</button>
        <button type="button" class="btn ${bot.proxy ? 'on' : ''}" data-act="proxy" title="${esc(botProxyLabel(bot))}" ${busy ? 'disabled' : ''}>Прокси</button>
        <button type="button" class="btn" data-act="logs">Логи</button>
      </div>`}`;
    if (card.renderedMarkup !== html) {
      card.innerHTML = html;
      card.renderedMarkup = html;
    }
    if (card === next) next = next.nextElementSibling;
    else list.insertBefore(card, next);
  }
  for (const card of previous.values()) card.remove();
  if (focusCard && focusAction && document.activeElement !== focused) {
    const card = [...list.children].find(el => el.dataset.botId === focusCard);
    if (card) {
      const control = focusAction === 'pick' ? $('input', card) : $$('button', card).find(btn => btn.dataset.act === focusAction);
      control?.focus({ preventScroll: true });
    }
  }
}

function showBotDetails(bot) {
  const kind = statusKind(bot);
  const label = bot.nickname || `Аккаунт #${bot.id}`;
  const position = bot.position?.length === 3 ? bot.position.map(value => Number(value).toFixed(1)).join(' / ') : '—';
  const lines = (bot.logs || []).filter(Boolean);
  const progress = Number(bot.exp_percent);
  const showProgress = bot.exp_percent != null && Number.isFinite(progress);
  const manual = new URLSearchParams({ account: bot.id, project: currentProject() });
  const sheet = openSheet(label, `
    <div class="detail-cluster">
      <span class="status ${kind}"><i class="dot ${kind}"></i>${esc(bot.status || STATUS_LABELS[kind])}</span>
      <div class="kv"><span>Сервер</span><b>${esc(bot.server || '—')} · #${esc(bot.id)}</b></div>
      <div class="kv"><span>Задача</span><b>${esc(TASK_NAMES[bot.task] || bot.task || '—')}</b></div>
      <div class="kv"><span>Баланс</span><b>${money.format(bot.money || 0)}</b></div>
      <div class="kv"><span>Координаты</span><b>${esc(position)}</b></div>
      <div class="kv"><span>Подключение</span><b class="proxy-line">${esc(botProxyLabel(bot))}${proxyCountsMarkup(botProxyKey(bot), countProxyAccounts(S.bots))}</b></div>
      <div class="kv"><span>Уровень</span><b>${esc(bot.level_num ?? '—')}${showProgress ? ' · ' + esc(progress) + '%' : ''}</b></div>
      ${showProgress ? `<progress value="${Math.max(0, Math.min(100, progress))}" max="100" aria-label="Опыт до следующего уровня"></progress>` : ''}
    </div>
    <div class="btn-row">
      <button type="button" class="btn btn-solid" data-detail="toggle" ${kind === 'banned' ? 'disabled' : ''}>${isRunning(bot) ? 'Остановить' : 'Запустить'}</button>
      <button type="button" class="btn" data-detail="stats">Обновить статистику</button>
      <button type="button" class="btn" data-detail="task" ${bot.task_locked ? 'disabled title="Режим закреплён: сменить нельзя"' : ''}>${bot.task_locked ? 'Режим закреплён 🔒' : 'Сменить задачу'}</button>
      <button type="button" class="btn" data-detail="proxy">Сменить прокси</button>
      <button type="button" class="btn" data-detail="world">В мир</button>
      <button type="button" class="btn" data-detail="logs">Все логи</button>
      <button type="button" class="btn" data-detail="packets">Трафик BR</button>
      <button type="button" class="btn" data-detail="more">Ещё</button>
      <a class="btn" href="/manual.html?${esc(manual.toString())}">Управлять вручную <span aria-hidden="true">›</span></a>
    </div>
    <h3>Последние события</h3>
    ${lines.length ? `<ul class="detail-log">${lines.map(line => `<li>${esc(line)}</li>`).join('')}</ul>` : '<p class="muted">У этого аккаунта ещё нет записей.</p>'}
  `);
  for (const button of $$('[data-detail]', sheet)) {
    button.onclick = () => {
      closeSheet();
      const current = S.bots.find(item => item.id === bot.id);
      if (!current) return;
      if (button.dataset.detail === 'logs') showAccountLogs(current);
      else if (button.dataset.detail === 'packets') showPacketTrace(current);
      else onBotAction(current, button.dataset.detail);
    };
  }
}

function showPacketTrace(bot) {
  let direction = 'all';
  const sheet = openSheet('Трафик BR · ' + (bot.nickname || '#' + bot.id), `
    <p class="muted">${esc(bot.server || 'Сервер не задан')} · #${esc(bot.id)} — расшифрованные пакеты, новые сверху</p>
    <div class="journal-tools">
      <div class="seg" role="group" aria-label="Направление пакетов">
        <button type="button" class="btn" data-dir="all" aria-pressed="true">Все</button>
        <button type="button" class="btn" data-dir="in" aria-pressed="false">Входящие</button>
        <button type="button" class="btn" data-dir="out" aria-pressed="false">Исходящие</button>
      </div>
      <button type="button" class="btn" data-pkt-refresh>Обновить</button>
    </div>
    <label class="journal-auto"><input type="checkbox" data-pkt-auto checked> Обновлять автоматически</label>
    <p class="muted journal-status" data-pkt-status role="status">Загружаю пакеты…</p>
    <ol class="detail-log account-journal packet-journal" data-pkt-list tabindex="0" aria-label="Пакеты BR" hidden></ol>
    <p class="muted" data-pkt-empty hidden></p>
    <div class="btn-row"><button type="button" class="btn" data-pkt-clear>Очистить</button></div>
  `);
  const list = $('[data-pkt-list]', sheet);
  const status = $('[data-pkt-status]', sheet);
  const empty = $('[data-pkt-empty]', sheet);
  const auto = $('[data-pkt-auto]', sheet);
  const refresh = $('[data-pkt-refresh]', sheet);
  const controller = new AbortController();
  let pending = false; let updatedAt = '';

  const paintPressed = () => {
    for (const button of $$('[data-dir]', sheet)) {
      button.setAttribute('aria-pressed', String(button.dataset.dir === direction));
    }
  };

  async function load() {
    if (pending || controller.signal.aborted) return;
    pending = true; refresh.disabled = true;
    try {
      const response = await api('packet_trace', { id: bot.id, direction, limit: 80 }, controller.signal);
      if (controller.signal.aborted) return;
      const result = response.result || {};
      const entries = (result.entries || []).filter(Boolean);
      const counts = result.counts || {};
      list.innerHTML = entries.map(entry => {
        const arrow = entry.dir === 'in' ? '📥' : '📤';
        return `<li><span class="pkt-time">${esc(entry.at)}</span> ${arrow} <b>${esc(entry.label)}</b> <span class="pkt-body">${esc(entry.text)}</span></li>`;
      }).join('');
      list.hidden = entries.length === 0;
      empty.hidden = entries.length > 0;
      empty.textContent = 'Пакетов пока нет: бот не подключён к серверу.';
      updatedAt = new Date().toLocaleTimeString('ru-RU');
      status.textContent = `${entries.length} пакетов · входящих ${counts.in ?? 0} · исходящих ${counts.out ?? 0} · ${updatedAt}`;
      status.classList.remove('gate-err');
    } catch (error) {
      if (controller.signal.aborted) return;
      status.textContent = error.message;
      status.classList.add('gate-err');
    } finally {
      pending = false;
      if (!controller.signal.aborted) { refresh.disabled = false; }
    }
  }

  for (const button of $$('[data-dir]', sheet)) {
    button.onclick = () => { direction = button.dataset.dir; paintPressed(); load(); };
  }
  $('[data-pkt-refresh]', sheet).onclick = load;
  $('[data-pkt-clear]', sheet).onclick = async () => {
    try { await api('packet_clear', { id: bot.id }); } catch (error) { status.textContent = error.message; }
    load();
  };
  auto.onchange = () => { if (auto.checked) load(); };
  paintPressed();
  const timer = setInterval(() => { if (auto.checked && !document.hidden) load(); }, 4000);
  cleanupSheet = () => { clearInterval(timer); controller.abort(); };
  load();
}

function showAccountLogs(bot) {
  const sheet = openSheet('Логи · ' + (bot.nickname || '#' + bot.id), `
    <p class="muted">${esc(bot.server || 'Сервер не задан')} · #${esc(bot.id)}</p>
    <div class="journal-tools">
      <label class="search-wrap"><span class="search-mark" aria-hidden="true"></span><input type="search" data-log-query aria-label="Поиск по логам" placeholder="Поиск по логам" autocomplete="off"></label>
      <button type="button" class="btn" data-log-refresh>Обновить</button>
    </div>
    <label class="journal-auto"><input type="checkbox" data-log-auto checked> Обновлять автоматически</label>
    <p class="muted journal-status" data-log-status role="status">Загружаю журнал…</p>
    <ol class="detail-log account-journal" data-log-list tabindex="0" aria-label="Журнал аккаунта" hidden></ol>
    <p class="muted" data-log-empty hidden></p>
  `);
  const search = $('[data-log-query]', sheet);
  const refreshButton = $('[data-log-refresh]', sheet);
  const auto = $('[data-log-auto]', sheet);
  const info = $('[data-log-status]', sheet);
  const list = $('[data-log-list]', sheet);
  const empty = $('[data-log-empty]', sheet);
  const controller = new AbortController();
  const project = currentProject();
  let entries = [];
  let updatedAt = '';
  let pending = false;
  let errorMessage = '';
  let rendered = '';

  function render() {
    const query = search.value.trim().toLocaleLowerCase('ru');
    const matches = entries.filter(line => line.toLocaleLowerCase('ru').includes(query));
    const signature = JSON.stringify(matches);
    if (rendered !== signature) {
      const follow = list.hidden || list.scrollHeight - list.scrollTop - list.clientHeight < 28;
      const rows = matches.map(line => {
        const row = document.createElement('li');
        row.textContent = line;
        return row;
      });
      list.replaceChildren(...rows);
      list.hidden = !matches.length;
      if (follow) list.scrollTop = list.scrollHeight;
      rendered = signature;
    }
    empty.hidden = matches.length > 0 || !updatedAt;
    empty.textContent = query ? 'По этому запросу ничего нет.' : 'Записи появятся после работы аккаунта.';
    info.classList.toggle('gate-err', !!errorMessage);
    info.textContent = errorMessage || (updatedAt ? `${matches.length} из ${entries.length} строк · ${updatedAt}` : 'Загружаю журнал…');
  }

  async function load() {
    if (pending || controller.signal.aborted) return;
    pending = true;
    refreshButton.disabled = true;
    try {
      const response = await api('account_logs', {
        id: bot.id, project, nickname: bot.nickname, limit: 200,
      }, controller.signal);
      if (controller.signal.aborted) return;
      entries = (response.result?.lines || []).map(String);
      updatedAt = new Date().toLocaleTimeString('ru-RU');
      errorMessage = '';
    } catch (error) {
      if (controller.signal.aborted) return;
      errorMessage = error.message;
    } finally {
      pending = false;
      if (!controller.signal.aborted) {
        refreshButton.disabled = false;
        render();
      }
    }
  }

  search.addEventListener('input', render);
  refreshButton.addEventListener('click', load);
  auto.addEventListener('change', () => { if (auto.checked) load(); });
  const timer = setInterval(() => { if (auto.checked && !document.hidden) load(); }, 5000);
  cleanupSheet = () => {
    clearInterval(timer);
    controller.abort();
  };
  load();
}

/* Действия над аккаунтами */

function currentProject() {
  return S.project?.key || S.config?.active_project || '';
}

function checkProject(project) {
  if (S.switchPending || currentProject() !== project) {
    throw new Error('Проект изменился. Открой действие заново.');
  }
}

function rememberProxyNames(pool) {
  for (const proxy of pool.saved || []) {
    if (proxy.key && proxy.name) S.proxyNames.set(proxy.key, proxy.name);
  }
  for (const node of pool.nodes || []) S.proxyNames.set(node.key, node.name);
}

function proxyOptions(pool) {
  const nodes = (pool.nodes || []).filter(node => node.usable);
  const known = new Set(nodes.map(node => node.key));
  return [
    DIRECT_PROXY,
    ...(pool.saved || []).filter(proxy => proxy.proxy && !known.has(proxy.key)).map(proxy => ({
      label: proxy.name || proxyLabel(proxy.proxy), value: proxy.proxy, proxyKey: proxy.key,
    })),
    ...nodes.map(node => ({
      label: node.name, note: node.address, value: 'node:' + node.key, proxyKey: node.key,
    })),
  ];
}

function selectedProxy(bot) {
  return bot.proxy_node ? 'node:' + bot.proxy_node : bot.proxy || '';
}

function botProxyLabel(bot) {
  if (!selectedProxy(bot)) return 'Напрямую';
  return S.proxyNames.get(botProxyKey(bot)) ||
    (bot.proxy_node ? 'VPN из пула' : proxyLabel(bot.proxy));
}

function botProxyKey(bot) {
  return bot.proxy_node || bot.proxy_key || '';
}

async function loadProxyOptions(project) {
  const { result } = await api('vpn_status', { catalog: true });
  checkProject(project);
  if (!Array.isArray(result?.nodes)) throw new Error('Список прокси недоступен');
  rememberProxyNames(result);
  return proxyOptions(result);
}

async function selectCreateProxy() {
  const button = $('#c-proxy');
  const project = currentProject();
  button.disabled = true;
  try {
    const options = await loadProxyOptions(project);
    if (S.view !== 'create') return;
    button.disabled = false;
    const value = await choose('Подключение для новых аккаунтов', options.map(option => ({
      ...option,
      note: option.value === S.createProxy.value ? ['Выбрано', option.note].filter(Boolean).join(' · ') : option.note,
    })), { selected: S.createProxy.value, source: button });
    if (value === null) return;
    checkProject(project);
    S.createProxy = options.find(option => option.value === value) || DIRECT_PROXY;
    renderCreateProxy();
  } catch (error) {
    fail(error);
  } finally {
    button.disabled = false;
  }
}

function proxyLabel(value) {
  try {
    const url = new URL(value);
    return url.host || 'Сохранённый прокси';
  } catch {
    return 'Сохранённый прокси';
  }
}

async function runBotCommand(bot, endpoint, payload, message, project) {
  checkProject(project);
  if (S.pendingBots.has(bot.id)) return;
  if (!S.bots.some(item => item.id === bot.id && item.nickname === bot.nickname)) {
    throw new Error('Этот аккаунт уже исчез из списка.');
  }
  S.pendingBots.add(bot.id);
  renderBots();
  try {
    const { result } = await api(endpoint, payload);
    good(typeof message === 'function' ? message(result || {}) : message);
    await refresh(true);
  } finally {
    S.pendingBots.delete(bot.id);
    renderBots();
  }
}

async function onBotAction(bot, action) {
  const project = currentProject();
  const id = bot.id;
  const nick = bot.nickname || '#' + id;
  const execute = (path, body, text) => runBotCommand(bot, path, body, text, project);
  try {
    if (action === 'more') {
      const options = [
        { label: 'Перезапустить', value: 'restart' },
        { label: 'Цель по уровню', value: 'goal' },
        { label: 'Переместить к координатам', value: 'goto' },
        { label: 'Удалить аккаунт', value: 'delete' },
      ];
      if (bot.banned) options.unshift({ label: 'Снять локальную отметку о бане', value: 'unban' });
      const next = await choose(nick, options);
      checkProject(project);
      if (next) await onBotAction(bot, next);
      return;
    }
    if (action === 'toggle') {
      const running = isRunning(bot);
      return await execute(running ? 'stop' : 'start', { id }, running ? 'Команда остановки отправлена' : 'Команда запуска отправлена');
    }
    if (action === 'task') {
      if (bot.task_locked) {
        toast(`${nick}: режим «${TASK_NAMES[bot.task_locked] || bot.task_locked}» закреплён — сменить нельзя`);
        return;
      }
      const tasks = S.config?.tasks || Object.keys(TASK_NAMES);
      const task = await choose('Задача для ' + nick, tasks.map(value => ({
        label: TASK_NAMES[value] || value, value, note: value === bot.task ? 'Текущая задача' : '',
      })), {selected: bot.task});
      if (task !== null) await execute('task', { id, task }, 'Задача изменена');
      return;
    }
    if (action === 'proxy') {
      const available = await loadProxyOptions(project);
      const current = S.bots.find(item => item.id === id && item.nickname === bot.nickname);
      if (!current) throw new Error('Этот аккаунт уже исчез из списка.');
      const value = selectedProxy(current);
      const key = botProxyKey(current);
      const matches = option => option.value === value || Boolean(key && option.proxyKey === key);
      if (value && !available.some(matches)) {
        available.push({ label: botProxyLabel(current), value, proxyKey: key });
      }
      const options = available.map(option => ({
        ...option,
        note: matches(option) ? ['Текущее подключение', option.note].filter(Boolean).join(' · ') : option.note,
      }));
      const proxy = await choose('Прокси для ' + nick, options, {
        selected: options.find(matches)?.value,
      });
      if (proxy === null || options.some(option => option.value === proxy && matches(option))) return;
      const selection = proxy.startsWith('node:') ? { node: proxy.slice(5) } : { proxy: proxy || 'none' };
      await execute('proxy_bot', { id, nickname: current.nickname, project, reconnect: true, ...selection }, 'Подключение сохранено');
      return;
    }
    if (action === 'goal') {
      const level = await askLevel();
      if (level !== null) await execute('goal_many', { ids: [id], level }, 'Цель обновлена');
      return;
    }
    if (action === 'goto') {
      const axes = ['x', 'y', 'z'].map(name => ({ name, label: name.toUpperCase(), type: 'number', step: 'any' }));
      const value = await askForm('Координаты', axes);
      if (value) await execute('goto', { id, x: Number(value.x), y: Number(value.y), z: Number(value.z) }, 'Команда перемещения отправлена');
      return;
    }
    if (action === 'delete') {
      if (!await choose('Удалить ' + nick + '?', [{ label: 'Удалить аккаунт из реестра', value: true }])) return;
      const savedFavorite = favoriteKey(bot);
      await execute('delete', { id }, 'Аккаунт удалён');
      if (favorites.delete(savedFavorite)) {
        try { localStorage.setItem('rakcrmp:favorites', JSON.stringify([...favorites])); } catch {}
      }
      return;
    }
    const commands = {
      restart: ['restart', 'Команда перезапуска отправлена'],
      world: ['real_world', result => result.count ? 'Выход в мир поставлен в очередь' : 'Аккаунт ещё не подключён'],
      stats: ['stats', result => result.count ? 'Обновление статистики поставлено в очередь' : 'Аккаунт ещё не подключён'],
      unban: ['unban', 'Локальная отметка снята'],
    };
    if (commands[action]) await execute(commands[action][0], { id }, commands[action][1]);
  } catch (error) {
    fail(error);
  }
}

async function askLevel() {
  const form = await askForm('Цель по уровню', [
    { name: 'level', label: 'Уровень (0 — снять цель)', type: 'number', value: 0, min: 0, max: 200, step: 1 },
  ]);
  return form ? Number(form.level) : null;
}

function togglePick(id) {
  if (!S.picked.delete(id)) S.picked.add(id);
  renderBots();
  renderBulk();
}

function setSelectMode(active) {
  S.selectMode = active;
  if (!active) S.picked.clear();
  const button = $('#btn-select');
  button.classList.toggle('on', active);
  button.setAttribute('aria-pressed', String(active));
  $('span', button).textContent = active ? 'Готово' : 'Выбрать';
  renderBots();
  renderBulk();
}

function renderBulk() {
  const count = S.picked.size;
  $('#selection-tools').hidden = !S.selectMode;
  $('#bulkbar').hidden = S.view !== 'accounts' || !S.selectMode || !count;
  $('#bulk-count').textContent = 'Выбрано: ' + count;
  const visible = visibleBots();
  const hidden = count - visible.filter(bot => S.picked.has(bot.id)).length;
  $('#bulk-hidden').textContent = hidden ? `Из них вне фильтра: ${hidden}` : '';
  $('#pick-visible').disabled = !visible.some(bot => !S.picked.has(bot.id));
  $('#pick-clear').disabled = !count;
  for (const button of $$('#bulkbar .bulk-actions button')) button.disabled = S.bulkPending;
}

async function bulk(action) {
  const ids = [...S.picked];
  if (!ids.length || S.bulkPending) return;
  const project = currentProject();
  let payload = { ids };
  try {
    if (action === 'goal_many') {
      const level = await askLevel();
      if (level === null) return;
      payload.level = level;
    } else if (action === 'delete_many') {
      const confirmed = await choose(`Удалить аккаунты (${ids.length})?`, [
        { label: 'Удалить выбранные аккаунты из реестра', value: true },
      ]);
      if (!confirmed) return;
    }
    checkProject(project);
    S.bulkPending = true;
    renderBulk();
    const { result } = await api(action, payload);
    const count = result?.count ?? ids.length;
    good(count ? `Аккаунтов в операции: ${count} из ${ids.length}` : 'Нет подходящих аккаунтов для этой операции');
    if (action === 'delete_many') S.picked.clear();
    await refresh(true);
  } catch (error) {
    fail(error);
  } finally {
    S.bulkPending = false;
    renderBulk();
  }
}

/* ---------- прокси ---------- */

function pingText(n) {
  // Пинг показываем только там, где он что-то значит. У мёртвого и у
  // забаненного узла любое число — это время локального сокета либо
  // остаток от прошлой проверки. Врать «1 мс» хуже, чем прочерк.
  const st = String(n.status || '');
  if (st === 'banned' || st === 'dead') return '';
  if (!n.alive && !n.usable) return '';
  if (n.latency == null || n.latency <= 0) return '';
  return n.latency + ' мс';
}

/* Что значит каждый статус — прямо в интерфейсе, без догадок:
     рабочий       бот может через него ходить прямо сейчас
     нужен клиент  протокол (vless/vmess/trojan) бот сам не умеет, нужен мост
     не пускает    узел отвечает, но трафик через него не проходит
     мёртвый       не отвечает вообще
     забанен       помечен вручную, бот его не берёт */
function nodeStatus(n) {
  const st = String(n.status || '');
  if (n.usable || st === 'ok') return { dot: 'online', text: 'рабочий' };
  if (st === 'unknown') return { dot: '', text: 'не проверен' };
  if (st === 'banned') return { dot: 'bad', text: 'забанен' };
  if (st === 'needs_client') return { dot: 'work', text: 'нужен клиент' };
  if (st === 'no_udp') return { dot: 'work', text: 'не пускает' };
  if (st === 'no_game') return { dot: 'work', text: 'игра не отвечает' };
  if (n.alive) return { dot: 'work', text: 'не пускает' };
  return { dot: 'bad', text: 'мёртвый' };
}

function countProxyAccounts(bots) {
  const counts = new Map();
  for (const bot of bots) {
    const key = botProxyKey(bot);
    if (!key) continue;
    const usage = counts.get(key) || { online: 0, offline: 0 };
    if (statusKind(bot) === 'game') usage.online++;
    else usage.offline++;
    counts.set(key, usage);
  }
  return counts;
}

function proxyCount(usage, state) {
  return S.stateReady ? usage?.[state] ?? 0 : '—';
}

function proxyCountsMarkup(key, counts) {
  if (!key) return '';
  const usage = counts.get(key);
  return `<span class="node-accounts" data-proxy-key="${esc(key)}"><span aria-hidden="true">|</span>
    <span class="node-online">${proxyCount(usage, 'online')} онлайн</span><span aria-hidden="true">|</span>
    <span class="node-offline">${proxyCount(usage, 'offline')} офлайн</span></span>`;
}

function updateProxyCounts() {
  const counts = countProxyAccounts(S.bots);
  for (const element of $$('#sheet [data-proxy-key], #server-menu [data-proxy-key], #c-proxy-selection [data-proxy-key]')) {
    const usage = counts.get(element.dataset.proxyKey);
    $('.node-online', element).textContent = proxyCount(usage, 'online') + ' онлайн';
    $('.node-offline', element).textContent = proxyCount(usage, 'offline') + ' офлайн';
  }
}

function renderVpn() {
  const summary = S.vpn.summary || {};
  const view = S.vpnList;
  const saved = S.vpn.saved || [];
  $('#vpn-stats').innerHTML = `
    <div class="stat"><strong>${summary.total ?? (view.total || 0)}</strong><span>Все узлы</span></div>
    <div class="stat stat-good"><strong>${summary.usable ?? 0}</strong><span>Рабочие</span></div>
    <div class="stat"><strong>${saved.length}</strong><span>Сохранённые</span></div>`;
  const resultCount = $('#vpn-results');
  resultCount.textContent = S.vpnLoading ? 'Загрузка…' : `Найдено: ${view.total || 0}`;
  if (S.vpnLoading) return;

  renderSubscriptions(view.subscriptions || S.vpn.subscriptions || []);

  const box = $('#nodes');
  box.replaceChildren();
  const nodes = view.nodes || [];
  const accountsByNode = countProxyAccounts(S.bots);
  if (!nodes.length) {
    const empty = document.createElement('p');
    empty.className = 'empty muted';
    empty.textContent = S.vpnQuery || S.vpnUsable
      ? 'Подходящих узлов нет. Попробуй изменить фильтры.'
      : 'Добавь подписку, чтобы получить список узлов.';
    box.appendChild(empty);
  }
  for (const node of nodes) {
    const state = nodeStatus(node);
    const card = document.createElement('article');
    card.className = 'node';
    card.innerHTML = `
      <span class="dot ${state.dot}" aria-hidden="true"></span>
      <div class="node-main">
        <div class="node-heading">
          <h3 class="node-name">${esc(node.name)}</h3>
          ${proxyCountsMarkup(node.key, accountsByNode)}
        </div>
        <div class="node-sub">${esc([node.protocol, node.address, state.text].filter(Boolean).join(' · '))}</div>
      </div>
      <span class="node-lat">${esc(pingText(node))}</span>
      ${node.usable ? '<button type="button" class="btn btn-sm" data-apply>Назначить</button>' : ''}`;
    $('[data-apply]', card)?.addEventListener('click', () => applyNode(node));
    box.appendChild(card);
  }

  const pages = view.pages || 1;
  const page = view.page || 1;
  const pager = $('#vpn-pager');
  pager.replaceChildren();
  if (pages > 1) {
    const counter = document.createElement('span');
    counter.textContent = page + ' из ' + pages;
    const previous = pagerButton('←', 'Предыдущая страница', page - 1, page === 1);
    const next = pagerButton('→', 'Следующая страница', page + 1, page === pages);
    pager.append(previous, counter, next);
  }
}

function subUrlLabel(url) {
  try {
    const parsed = new URL(url);
    const tail = parsed.pathname.length > 18 ? parsed.pathname.slice(0, 18) + '…' : parsed.pathname;
    return parsed.host + tail;
  } catch {
    return url;
  }
}

function renderSubscriptions(subs) {
  const block = $('#vpn-subs-block');
  if (!block) return;
  block.hidden = !subs.length;
  $('#vpn-subs-info').textContent = subs.length ? `${subs.length} шт.` : '';
  if (!subs.length) return;
  const list = $('#vpn-subs');
  list.replaceChildren();
  for (const sub of subs) {
    const card = document.createElement('article');
    card.className = 'node';
    card.innerHTML = `
      <span class="dot online" aria-hidden="true"></span>
      <div class="node-main">
        <div class="node-heading"><h3 class="node-name">${esc(sub.name)}</h3></div>
        <div class="node-sub" title="${esc(sub.url)}">${sub.nodes ? esc(sub.nodes + ' узлов') + ' · ' : ''}${esc(subUrlLabel(sub.url))}</div>
      </div>
      <button type="button" class="btn btn-sm btn-danger" data-del>Удалить</button>`;
    $('[data-del]', card).addEventListener('click', () => removeSubscription(sub));
    list.appendChild(card);
  }
}

async function removeSubscription(sub) {
  const sure = await choose(`Удалить подписку «${sub.name}»?`, [
    { label: 'Да, удалить', value: true },
  ], { hint: 'Узлы пропадут из пула. Аккаунты, которые уже на них сидят, останутся на текущем прокси до смены.' });
  if (!sure) return;
  try {
    await api('vpn_sub_del', { url: sub.url });
    S.vpn.subscriptions = (S.vpn.subscriptions || []).filter(item => item.url !== sub.url);
    await loadVpn();
    good('Подписка удалена');
  } catch (error) {
    fail(error);
  }
}

function pagerButton(symbol, title, page, disabled) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'icon';
  button.textContent = symbol;
  button.setAttribute('aria-label', title);
  button.disabled = disabled;
  button.onclick = async () => {
    S.vpnPage = page;
    if (await loadVpn()) $('#nodes').scrollIntoView({ block: 'nearest' });
  };
  return button;
}

async function applyNode(node) {
  const project = currentProject();
  const ids = [...S.picked];
  if (!ids.length) {
    showView('accounts');
    setSelectMode(true);
    toast('Выбери аккаунты, затем вернись к списку прокси.');
    return;
  }
  const confirmed = await choose('Назначить ' + node.name + '?', [{
    label: `Применить к выбранным аккаунтам (${ids.length})`, value: true, proxyKey: node.key,
  }]);
  if (!confirmed) return;
  try {
    checkProject(project);
    const { result } = await api('proxy_many', { ids, node: node.key });
    good(`Поставлено в очередь: ${result?.count ?? 0}`);
    refresh(true);
  } catch (error) {
    fail(error);
  }
}

async function loadVpn() {
  if ($('#app').hidden) return false;
  const version = ++S.vpnRequest;
  S.vpnLoading = true;
  renderVpn();
  try {
    const response = await api('vpn_status', {
      page: S.vpnPage, per_page: 24,
      search: S.vpnQuery, only_usable: S.vpnUsable,
    });
    if (version !== S.vpnRequest) return false;
    const result = response.result || {};
    rememberProxyNames(result);
    S.vpnList = result;
    S.vpn.summary = result.summary || {};
    S.vpn.saved = result.saved || [];
    S.vpn.subscriptions = result.subscriptions || [];
    S.vpnLoaded = true;
    S.vpnPage = result.page || 1;
    return true;
  } catch (error) {
    if (version === S.vpnRequest) fail(error);
    return false;
  } finally {
    if (version === S.vpnRequest) {
      S.vpnLoading = false;
      renderVpn();
    }
  }
}

function updateCreateMode() {
  const multiple = Number($('#c-count').value) > 1;
  $('#c-nick').disabled = multiple;
  $('#create-hint').textContent = multiple
    ? 'Для группы ники будут сгенерированы автоматически.'
    : 'Для одного аккаунта можно указать собственный ник.';
  $('#c-go').textContent = multiple ? 'Создать аккаунты' : 'Создать аккаунт';
}

async function onCreate(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const server = $('#c-server').value;
  if (!server) return $('#c-server').click();
  const count = Number($('#c-count').value);
  if (!Number.isInteger(count) || count < 1 || count > 50) return toast('Укажи от 1 до 50 аккаунтов', 'bad');
  const proxy = S.createProxy.value;
  const project = currentProject();
  const body = { server, password: $('#c-pass').value.trim(), task: $('#c-task').value };
  if (proxy.startsWith('node:')) body.node = proxy.slice(5);
  else if (proxy) body.proxy = proxy;
  const button = $('#c-go');
  button.disabled = true;
  button.textContent = 'Создаю…';

  try {
    checkProject(project);
    const { result } = count > 1
      ? await api('add_many', { ...body, count })
      : await api('add', { ...body, nickname: $('#c-nick').value.trim() });
    const created = count > 1 ? result?.count ?? 0 : (result?.id ? 1 : 0);
    if (!created) throw new Error('Создать аккаунты не удалось');
    good(count > 1 ? `Создано аккаунтов: ${created} из ${count}` : 'Аккаунт добавлен');
    form.reset();
    picker.setValue($('#c-task'), '');
    $('#c-task').dispatchEvent(new Event('change'));
    S.createProxy = DIRECT_PROXY;
    renderCreateProxy();
    resetFilters();
    setSelectMode(false);
    showView('accounts');
    await refresh(true);
  } catch (error) {
    fail(error);
  } finally {
    button.disabled = false;
    updateCreateMode();
  }
}

async function onSettings(event) {
  event.preventDefault();
  const button = $('button[type=submit]', event.currentTarget);
  button.disabled = true;
  try {
    const response = await api('settings', {
      base_password: $('#s-pass').value.trim(), default_task: $('#s-task').value,
    });
    if (response.result?.base_password) $('#s-pass').value = response.result.base_password;
    good('Настройки сохранены');
  } catch (error) {
    fail(error);
  } finally {
    button.disabled = false;
  }
}

function makeResourceMonitor() {
  const panel = $('#resource-panel');
  const status = $('#resource-status');
  const time = $('#resource-time');
  const meters = $('#resource-meters');
  const refresh = $('#resource-refresh');
  const percent = new Intl.NumberFormat('ru', {maximumFractionDigits: 1});
  const amount = new Intl.NumberFormat('ru', {maximumFractionDigits: 2});
  const gib = bytes => amount.format(bytes / 1024 ** 3) + ' ГиБ';
  let requestInFlight = null;
  let timer;

  function meter(title, value, note) {
    const row = document.createElement('div');
    row.className = 'resource-meter';
    const available = Number.isFinite(value) && value >= 0 && value <= 100;
    row.innerHTML = '<div><b></b><strong></strong></div><div class="resource-track" aria-hidden="true"><i></i></div><p class="hint"></p>';
    $('b', row).textContent = title;
    $('strong', row).textContent = available ? percent.format(value) + ' %' : '—';
    $('p', row).textContent = available ? note : 'Данные недоступны';
    row.dataset.level = !available ? 'unknown' : value >= 90 ? 'high' : value >= 75 ? 'medium' : 'normal';
    $('i', row).style.width = (available ? value : 0) + '%';
    return row;
  }

  function storage(title, total, free, label) {
    if (!Number.isFinite(total) || total <= 0 || !Number.isFinite(free) || free < 0 || free > total) {
      return meter(title, null);
    }
    const used = total - free;
    return meter(title, used / total * 100, `${gib(used)} из ${gib(total)} · ${label} ${gib(free)}`);
  }

  function visible() {
    return settingPage.open && !panel.hidden && !document.hidden;
  }

  function stop() {
    clearInterval(timer);
    requestInFlight?.abort();
    requestInFlight = null;
    refresh.disabled = false;
  }

  async function sample() {
    if (!visible() || requestInFlight) return;
    const controller = requestInFlight = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    refresh.disabled = true;
    if (meters.hidden) status.textContent = 'Проверяем ресурсы…';
    try {
      const data = await request('/api/resources', undefined, controller.signal);
      if (requestInFlight !== controller || !visible()) return;
      if (!data.ok || !Number.isFinite(data.ts)) throw new Error('Нет данных');
      meters.replaceChildren(
        meter('Процессор · CPU', data.cpu, data.logical_cpus ? 'Логических ядер · ' + data.logical_cpus : 'Загрузка процессора'),
        storage('Оперативная память', data.ram_total, data.ram_available, 'доступно'),
        storage('Диск /', data.disk_total, data.disk_free, 'свободно'),
      );
      meters.hidden = false;
      time.textContent = 'Обновлено в ' + new Date(data.ts * 1000).toLocaleTimeString('ru');
      status.textContent = '';
    } catch (error) {
      if (requestInFlight !== controller || !visible()) return;
      if (error.status === 401) {
        stop();
        return showGate({message: 'Сеанс завершён. Войди снова.'});
      }
      status.textContent = meters.hidden ? 'Не удалось получить данные. Повторите проверку.'
        : 'Не удалось обновить показатели. Показаны последние данные.';
    } finally {
      clearTimeout(timeout);
      if (requestInFlight === controller) {
        requestInFlight = null;
        refresh.disabled = false;
      }
    }
  }

  function resume() {
    stop();
    if (!visible()) return;
    sample();
    timer = setInterval(sample, 10000);
  }

  refresh.onclick = sample;
  settingPage.addEventListener('close', () => { if (!settingPage.open) stop(); });
  document.addEventListener('visibilitychange', resume);
  return show => {
    panel.hidden = !show;
    meters.hidden = true;
    time.textContent = status.textContent = '';
    resume();
  };
}

function makeApiPanel() {
  const panel = $('#api-panel');
  const state = $('#api-state');
  const badge = $('#api-badge');
  const secret = $('#api-secret');
  const docs = $('#docs-dialog');
  const frame = $('#docs-frame');
  const actions = ['create', 'rotate', 'revoke', 'retry'];
  let key = null;
  let pending = null;

  function forget() {
    secret.value = '';
    $('#api-once').hidden = true;
  }

  function clear() {
    pending?.abort();
    pending = null;
    key = null;
    forget();
    if (docs.open) docs.close();
    badge.hidden = true;
    for (const action of actions) $('#api-' + action).hidden = true;
  }

  async function update(action = '') {
    if (pending || panel.hidden || !settingPage.open) return;
    const controller = pending = new AbortController();
    const id = key?.id;
    const body = !action ? undefined : action === 'create' ? {} : {id};
    state.classList.remove('error');
    state.textContent = action ? 'Обновляем ключ…' : 'Проверяем доступ…';
    for (const name of actions) $('#api-' + name).hidden = true;
    badge.hidden = true;
    forget();
    try {
      const result = await request('/api/access-key' + (action ? '/' + action : ''), body, controller.signal);
      if (pending !== controller || !settingPage.open || panel.hidden) return;
      if (!result.ok || !('key' in result)) throw new Error('Не удалось проверить ключ.');
      key = result.key;
      badge.hidden = false;
      badge.classList.toggle('active', !!key);
      badge.textContent = key ? 'Активен' : 'Нет ключа';
      state.textContent = key
        ? 'rak_••••' + key.suffix + ' · Создан ' + new Date(key.created_at * 1000).toLocaleString('ru')
        : action === 'revoke' ? 'Ключ отозван. Доступ по нему закрыт.' : 'Создайте ключ для своего приложения.';
      $('#api-create').hidden = !!key;
      $('#api-rotate').hidden = $('#api-revoke').hidden = !key;
      if (result.secret) {
        secret.value = result.secret;
        $('#api-once').hidden = false;
        $('#api-copy').focus();
      }
    } catch (error) {
      if (pending !== controller) return;
      if (error.status === 401) return showGate({message: 'Сеанс завершён. Войди снова.'});
      state.classList.add('error');
      state.textContent = error.message + (action ? ' Проверьте статус перед повтором.' : '');
      $('#api-retry').hidden = false;
    } finally {
      if (pending === controller) pending = null;
    }
  }

  async function confirmChange(action) {
    const current = key;
    const label = action === 'rotate' ? 'Перевыпустить ключ' : 'Отозвать ключ';
    const confirmed = await choose(label + '?', [{value: true, label}], {
      hint: 'Текущий ключ сразу перестанет работать во всех подключённых приложениях.',
    });
    if (confirmed && current && key === current) await update(action);
  }

  $('#api-create').onclick = () => update('create');
  $('#api-retry').onclick = () => update();
  $('#api-rotate').onclick = () => confirmChange('rotate');
  $('#api-revoke').onclick = () => confirmChange('revoke');
  $('#api-hide').onclick = () => { forget(); $('#api-rotate').focus(); };
  $('#api-copy').onclick = async () => {
    try {
      await navigator.clipboard.writeText(secret.value);
      good('Ключ скопирован');
    } catch {
      secret.focus();
      secret.select();
      toast('Ключ выделен. Скопируйте его вручную.');
    }
  };
  $('#api-docs').onclick = () => {
    frame.src = '/api-docs.html';
    showPanelDialog(docs);
  };
  $('#docs-back').onclick = () => docs.close();
  docs.addEventListener('close', () => { if (!docs.open) frame.removeAttribute('src'); });
  settingPage.addEventListener('close', () => { if (!settingPage.open) clear(); });
  window.addEventListener('pagehide', forget);
  return show => {
    clear();
    panel.hidden = !show;
    if (show) {
      $('#api-base').textContent = location.origin + '/api/v1';
      update();
    }
  };
}

const showApi = makeApiPanel();

const showResources = makeResourceMonitor();

const luaPanel = makeLuaPanel({api, picker, choose, good, fail, settingPage});

async function backFromSetting() {
  if (!settingPage.open || !await luaPanel.canLeave()) return;
  if (!settingPage.open) return;
  settingPage.close();
}

function showSetting(button) {
  settingPage.dataset.section = button.dataset.setting;
  $('#setting-title').textContent = $('strong', button).textContent;
  for (const form of $$('form', settingPage)) {
    form.hidden = form.id !== button.dataset.setting + '-form';
  }
  $('#setting-notices').replaceChildren();
  showPanelDialog(settingPage, backFromSetting);
  luaPanel.show(button.dataset.setting === 'lua');
  showResources(button.dataset.setting === 'resources');
  showApi(button.dataset.setting === 'api');
  settingPage.scrollTop = 0;
}

async function loadSettings() {
  settingsRequest?.abort();
  const controller = settingsRequest = new AbortController();
  const status = $('#setting-status');
  const retry = $('#setting-retry');
  status.hidden = false;
  status.textContent = 'Загружаем настройки…';
  retry.hidden = true;
  try {
    const response = await api('settings', {}, controller.signal);
    const result = response.result || {};
    if (controller.signal.aborted || S.view !== 'more') return;
    if (result.base_password && document.activeElement !== $('#s-pass')) $('#s-pass').value = result.base_password;
    if (result.default_task && document.activeElement !== $('#s-task')) picker.setValue($('#s-task'), result.default_task);
    renderCaptchaSettings(result.captcha_ai || {});
    renderAdSettings(result.ad || {});
    renderIceSettings(result.ice || {});
    status.hidden = true;
  } catch (error) {
    if (controller.signal.aborted || S.view !== 'more') return;
    status.textContent = 'Не удалось загрузить настройки. ' + error.message;
    retry.hidden = false;
    if (!settingPage.open) fail(error);
  } finally {
    if (controller === settingsRequest) settingsRequest = null;
  }
}

// Ледяные мосты: две задержки перед телепортом. Рядом считается, что из
// них выходит: расстояние по координатам и время самого перемещения, чтобы
// задержку выбирали по арифметике, а не наугад.
// Последняя геометрия от бота: нужна, чтобы пересчитывать план прямо во
// время ввода задержки, не дёргая сервер на каждое нажатие клавиши.
let iceCache = {};

function renderIceSettings(ice) {
  if (ice && ice.legs && ice.legs.length) iceCache = ice;
  const legs = iceCache.legs || [];
  const checkpoint = legs.find(leg => leg.key === 'checkpoint');
  const finish = legs.find(leg => leg.key === 'finish');

  const fieldCheckpoint = $('#ice-delay-checkpoint');
  const fieldFinish = $('#ice-delay-finish');
  if (!fieldCheckpoint || !fieldFinish) return;
  if (document.activeElement !== fieldCheckpoint && ice.delay_checkpoint != null) {
    fieldCheckpoint.value = String(ice.delay_checkpoint);
  }
  if (document.activeElement !== fieldFinish && ice.delay_finish != null) {
    fieldFinish.value = String(ice.delay_finish);
  }

  const geometry = $('#ice-geometry');
  if (geometry) {
    geometry.textContent = checkpoint && finish
      ? `До чекпоинта ${checkpoint.distance} м — перемещение ${checkpoint.travel} с. От чекпоинта до финиша ${finish.distance} м — ${finish.travel} с.`
      : 'Расстояния недоступны: задача не загрузилась.';
  }

  const plan = $('#ice-plan');
  if (!plan) return;
  if (!checkpoint || !finish) {
    plan.textContent = '—';
    return;
  }
  const left = Math.max(0, Number(fieldCheckpoint.value) || 0);
  const right = Math.max(0, Number(fieldFinish.value) || 0);
  const onCheckpoint = left + Number(checkpoint.travel);
  const onFinish = onCheckpoint + right + Number(finish.travel);
  plan.textContent = `Приедет на чекпоинт примерно через ${onCheckpoint.toFixed(1)} с от начала забега, на финиш — через ${onFinish.toFixed(1)} с.`;
}

async function onIceSettings(event) {
  event.preventDefault();
  const button = $('button[type=submit]', event.currentTarget);
  button.disabled = true;
  try {
    const response = await api('settings', {
      ice_delay_checkpoint: Number($('#ice-delay-checkpoint').value) || 0,
      ice_delay_finish: Number($('#ice-delay-finish').value) || 0,
    });
    renderIceSettings((response.result || {}).ice || {});
    good('Мосты сохранены');
  } catch (error) {
    fail(error);
  } finally {
    button.disabled = false;
  }
}

// Реклама в общем чате: пул сообщений и тайминги. Живёт в «Настройках»,
// потому что настройка одна на всех — рекламные аккаунты читают её из
// bot_settings.json и правки подхватывают на лету.
function renderAdSettings(ad) {
  const box = $('#ad-messages');
  if (!box) return;
  if (document.activeElement !== box) box.value = (ad.messages || []).join('\n');
  if (document.activeElement !== $('#ad-delay')) $('#ad-delay').value = String(Math.round(ad.delay ?? 20));
  if (document.activeElement !== $('#ad-interval')) $('#ad-interval').value = String(Math.round(ad.interval ?? 20));
  renderAdCount();
}

function renderAdCount() {
  const box = $('#ad-messages');
  const label = $('#ad-count');
  if (!box || !label) return;
  const lines = box.value.split('\n').map(line => line.trim()).filter(Boolean);
  label.textContent = lines.length
    ? `В пуле ${lines.length} ${lines.length === 1 ? 'сообщение' : 'сообщений'} — каждый раз берётся одно случайное.`
    : 'Пул пуст — реклама не пойдёт.';
}

async function onAdSettings(event) {
  event.preventDefault();
  const button = $('button[type=submit]', event.currentTarget);
  button.disabled = true;
  try {
    const messages = $('#ad-messages').value.split('\n').map(line => line.trim()).filter(Boolean);
    const response = await api('settings', {
      ad_messages: messages,
      ad_delay: Number($('#ad-delay').value) || 0,
      ad_interval: Number($('#ad-interval').value) || 20,
    });
    const ad = (response.result || {}).ad;
    if (ad) renderAdSettings(ad);
    good('Реклама сохранена');
  } catch (error) {
    fail(error);
  } finally {
    button.disabled = false;
  }
}

// Капча через ИИ: общие настройки бота. Токен панель не показывает —
// поле остаётся пустым, пока не введёшь новый.
function renderCaptchaSettings(ai) {
  if (document.activeElement !== $('#ai-url')) $('#ai-url').value = ai.base_url || '';
  if (document.activeElement !== $('#ai-model')) $('#ai-model').value = ai.model || '';
  $('#ai-enabled').checked = ai.enabled !== false;
  $('#ai-media').checked = ai.media !== false;
  picker.setValue($('#ai-manual'), ai.manual);
  $('#ai-key-state').textContent = ai.has_key
    ? `Токен сохранён: ${ai.key_hint || '••••'}. Новый ввод заменит его.`
    : 'Токен не задан.';
  $('#ai-clear-key').hidden = !ai.has_key;
}

async function onCaptchaSettings(event) {
  event.preventDefault();
  const button = $('button[type=submit]', event.currentTarget);
  button.disabled = true;
  const body = {
    captcha_ai_enabled: $('#ai-enabled').checked,
    captcha_ai_media: $('#ai-media').checked,
    captcha_ai_base_url: $('#ai-url').value.trim(),
    captcha_ai_model: $('#ai-model').value.trim(),
    captcha_manual: $('#ai-manual').value,
  };
  const key = $('#ai-key').value.trim();
  if (key) body.captcha_ai_api_key = key;
  try {
    const response = await api('settings', body);
    $('#ai-key').value = '';
    renderCaptchaSettings(response.result?.captcha_ai || {});
    good('Настройки ИИ сохранены');
  } catch (error) {
    fail(error);
  } finally {
    button.disabled = false;
  }
}

async function clearCaptchaKey() {
  const sure = await choose('Стереть API-токен?', [
    { label: 'Да, стереть', value: true },
  ], { hint: 'Пока не задашь новый, капча через ИИ решаться не будет. Текст из пакета и оператор остаются.' });
  if (!sure) return;
  try {
    const response = await api('settings', { captcha_ai_clear_key: true });
    renderCaptchaSettings(response.result?.captcha_ai || {});
    good('Токен стёрт');
  } catch (error) {
    fail(error);
  }
}

function showView(name) {
  if (!Object.hasOwn(VIEW_NAMES, name)) return;
  const changed = S.view !== name;
  if (changed) {
    const order = Object.keys(VIEW_NAMES);
    $('#app').dataset.direction = order.indexOf(name) > order.indexOf(S.view) ? 'next' : 'prev';
  }
  S.view = name;
  for (const view of $$('.view')) view.hidden = view.dataset.view !== name;
  for (const button of $$('.dock-btn')) {
    const selected = button.dataset.view === name;
    button.classList.toggle('on', selected);
    if (selected) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }
  $('#bar-section').textContent = VIEW_NAMES[name];
  renderBulk();
  if (changed) {
    window.scrollTo({ top: 0 });
    if (name === 'accounts') renderBots();
    if (name === 'proxy') loadVpn();
    if (name === 'create') picker.load();
    if (name === 'more') loadSettings();
    if (name === 'curator') curator.open();
    else curator.close();
  }
}

function wire() {
  picker.setChoices($('#status-filter'), [
    {value: 'all', label: 'Все статусы'}, {value: 'online', label: 'В игре'},
    {value: 'connecting', label: 'Подключаются'}, {value: 'offline', label: 'Остановлены'},
    {value: 'issues', label: 'Ошибки и баны'},
  ]);
  picker.setChoices($('#sort-bots'), [
    {value: 'status', label: 'По статусу'}, {value: 'name', label: 'По нику'},
    {value: 'level', label: 'По уровню'}, {value: 'balance', label: 'По балансу'},
    {value: 'id', label: 'По ID'},
  ]);
  picker.setChoices($('#ai-manual'), [
    {value: 'off', label: 'Выключен — только ИИ'},
    {value: 'fallback', label: 'При ошибке ИИ — спросить меня'},
    {value: 'always', label: 'Всегда спрашивать меня'},
  ]);
  for (const button of $$('[data-setting]')) button.onclick = () => showSetting(button);
  $('#setting-back').onclick = backFromSetting;
  settingPage.addEventListener('cancel', event => {
    event.preventDefault();
    backFromSetting();
  });
  $('#setting-retry').onclick = loadSettings;
  $('#ad-form').onsubmit = onAdSettings;
  $('#ad-messages').oninput = renderAdCount;
  $('#ice-form').onsubmit = onIceSettings;
  // План пересчитывается прямо во время ввода: человек видит, во сколько
  // выльется задержка, ещё до сохранения.
  $('#ice-delay-checkpoint').oninput = () => renderIceSettings({});
  $('#ice-delay-finish').oninput = () => renderIceSettings({});
  $('#c-task').onchange = () => {
    const hint = $('#create-hint');
    if (!hint) return;
    hint.textContent = LOCKED_TASKS.includes($('#c-task').value)
      ? 'Реклама: режим закрепляется за аккаунтом и меняться не будет.'
      : 'Для одного аккаунта можно указать собственный ник.';
  };
  $('#gate-telegram').onclick = doTelegram;
  $('#login-form').onsubmit = event => doLogin(event, 'login');
  $('#key-form').onsubmit = event => doLogin(event, 'key');

  for (const button of $$('.dock-btn')) button.onclick = () => showView(button.dataset.view);
  for (const button of $$('[data-open-view]')) button.onclick = () => showView(button.dataset.openView);
  $('#show-updates').onclick = () => {
    const sheet = openSheet('История обновлений');
    sheet.append($('#update-history').content.cloneNode(true));
    $('#sheet-wrap').scrollTop = 0;
  };
  $('#btn-refresh').onclick = async event => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      if (await refresh()) {
        if (S.view === 'proxy') await loadVpn();
        good('Данные обновлены');
      } else {
        toast('Сейчас нет свежих данных', 'bad');
      }
    } finally { button.disabled = false; }
  };

  const stats = [
    ['all', 'Всего', ''], ['online', 'В игре', 'stat-good'],
    ['connecting', 'На входе', 'stat-warn'], ['issues', 'Сбои', 'stat-bad'],
  ];
  for (const [filter, label, style] of stats) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'stat ' + style;
    button.dataset.stat = filter;
    button.innerHTML = `<svg class="nav-glyph" aria-hidden="true"><use href="#stat-${filter}"/></svg>
      <strong>—</strong><span>${label}</span>`;
    button.onclick = () => applyFilter(filter);
    $('#stat-row').appendChild(button);
  }

  $('#q').oninput = event => { S.query = event.target.value.trim(); renderBots(); renderBulk(); };
  $('#sort-bots').onchange = event => { S.sort = event.target.value; renderBots(); };
  $('#status-filter').onchange = event => applyFilter(event.target.value);
  $('#filter-toggle').onclick = event => {
    const group = $('#account-filters');
    group.hidden = !group.hidden;
    event.currentTarget.setAttribute('aria-expanded', String(!group.hidden));
  };
  $('#reset-filters').onclick = resetFilters;
  $('#only-favorites').onclick = () => {
    S.onlyFavorites = !S.onlyFavorites;
    renderBots();
    renderBulk();
  };
  $('#bots').addEventListener('click', event => {
    const card = event.target.closest('[data-bot-id]');
    const bot = card && S.bots.find(item => String(item.id) === card.dataset.botId);
    if (!bot) return;
    const action = event.target.closest('[data-act]')?.dataset.act;
    if (action === 'favorite') toggleFavorite(bot);
    else if (action === 'logs') showAccountLogs(bot);
    else if (action === 'details') showBotDetails(bot);
    else if (action) onBotAction(bot, action);
    else if (S.selectMode && !event.target.closest('.bot-pick')) togglePick(bot.id);
  });
  $('#bots').addEventListener('change', event => {
    if (event.target.type !== 'checkbox') return;
    const card = event.target.closest('[data-bot-id]');
    const bot = card && S.bots.find(item => String(item.id) === card.dataset.botId);
    if (bot) togglePick(bot.id);
  });
  const compact = $('#compact-mode');
  const setCompact = enabled => {
    $('#bots').classList.toggle('compact', enabled);
    compact.setAttribute('aria-pressed', String(enabled));
    $('span', compact).textContent = enabled ? 'Плиткой' : 'Списком';
    $('use', compact).setAttribute('href', enabled ? '#nav-fleet' : '#nav-list');
    compact.title = enabled ? 'Показать карточки' : 'Компактный список';
  };
  try { setCompact(localStorage.getItem('rakcrmp:compact') === '1'); } catch {}
  compact.onclick = () => {
    const enabled = compact.getAttribute('aria-pressed') !== 'true';
    setCompact(enabled);
    try { localStorage.setItem('rakcrmp:compact', enabled ? '1' : '0'); } catch {}
  };
  $('#btn-select').onclick = () => setSelectMode(!S.selectMode);
  $('#bulk-x').onclick = () => setSelectMode(false);
  $('#pick-visible').onclick = () => {
    for (const bot of visibleBots()) S.picked.add(bot.id);
    renderBots();
    renderBulk();
  };
  $('#pick-clear').onclick = () => {
    S.picked.clear();
    renderBots();
    renderBulk();
  };
  for (const button of $$('[data-bulk]')) button.onclick = () => bulk(button.dataset.bulk);
  $('#bulk-menu').onclick = async () => {
    const action = await choose('Действия для выбранных', [
      { label: 'Обновить статистику', value: 'stats' },
      { label: 'Отправить в мир', value: 'real_world' },
      { label: 'Установить цель по уровню', value: 'goal_many' },
      { label: 'Удалить аккаунты', value: 'delete_many' },
    ]);
    if (action) bulk(action);
  };

  let searchTimer;
  $('#vpn-q').oninput = event => {
    S.vpnQuery = event.target.value.trim();
    S.vpnPage = 1;
    S.vpnRequest++;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadVpn, 260);
  };
  $('#vpn-usable').onclick = event => {
    S.vpnUsable = !S.vpnUsable;
    event.currentTarget.classList.toggle('on', S.vpnUsable);
    event.currentTarget.setAttribute('aria-pressed', String(S.vpnUsable));
    S.vpnPage = 1;
    clearTimeout(searchTimer);
    loadVpn();
  };
  $('#vpn-refresh').onclick = async event => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      await api('vpn_refresh');
      good('Узлы поставлены на проверку');
      await loadVpn();
      setTimeout(() => { if (S.view === 'proxy') loadVpn(); }, 12000);
      setTimeout(() => {
        if (S.view === 'proxy') loadVpn();
        button.disabled = false;
      }, 35000);
    } catch (error) {
      button.disabled = false;
      fail(error);
    }
  };
  $('#vpn-sub').onclick = async () => {
    const form = await askForm('Новая подписка', [
      { name: 'name', label: 'Название', value: 'Подписка' },
      { name: 'url', label: 'Ссылка на подписку', placeholder: 'https://…', type: 'url' },
    ]);
    if (!form) return;
    try {
      const { result } = await api('vpn_sub_add', { name: form.name, url: form.url });
      good(`Подписка добавлена. Узлов: ${result?.nodes ?? 0}`);
      S.vpnPage = 1;
      await loadVpn();
    } catch (error) {
      fail(error);
    }
  };

  $('#c-proxy').onclick = selectCreateProxy;
  $('#c-count').oninput = updateCreateMode;
  $('#create-form').onsubmit = onCreate;
  $('#settings-form').onsubmit = onSettings;
  $('#captcha-form').onsubmit = onCaptchaSettings;
  $('#ai-clear-key').onclick = clearCaptchaKey;
  $('#p-go').onclick = onSwitchProject;
  $('#btn-logout').onclick = async () => {
    try {
      await api('logout');
      await showGate();
    } catch (error) { fail(error); }
  };

  const dialog = $('#sheet-wrap');
  dialog.addEventListener('cancel', event => { event.preventDefault(); closeSheet(); });
  dialog.addEventListener('click', event => { if (event.target === dialog) closeSheet(); });

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !$('#app').hidden) refresh();
  });
}

wire();
boot();
