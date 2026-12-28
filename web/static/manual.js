'use strict';
const $=id=>document.getElementById(id);
let active = '', timer = null, windowToken = null, chatSignature = '';
let selection = 0, pendingPoll = null, connectionPending = false, inManualMode = false, sending = false;
let accountLink = new URLSearchParams(location.search);
let sessionToken = null;
const strip=s=>String(s??'').replace(/\{[0-9a-fA-F]{6}\}/g,'');
function toast(msg){$('toast').textContent=msg;$('toast').classList.add('show');clearTimeout(toast.t);toast.t=setTimeout(()=>$('toast').classList.remove('show'),3500)}
async function api(path,data,signal){const opt={signal,credentials:'same-origin',headers:{}};if(sessionToken)opt.headers['X-Rak-Token']=sessionToken;if(data!==undefined){opt.method='POST';opt.headers['Content-Type']='application/json';opt.body=JSON.stringify(data)}const r=await fetch('/api/'+path,opt);let body;try{body=await r.json()}catch{throw Error('Неверный ответ панели')}if(!r.ok)throw Error(body.error||'Ошибка панели');return body.result??body}
const picker = makePanelPicker(signal => api('online', undefined, signal));
const setManualServers = picker.bind($('server'), {manual: true});
let serverProject;
document.querySelector('.manual-add').addEventListener('toggle', event => {
  if (!event.currentTarget.open) return;
  picker.load();
  const project = serverProject;
  api('config').then(config => {
    if (project === serverProject && !$('server').value) setManualServers(config.servers || []);
  }).catch(() => { /* Online results and manual entry still work. */ });
});

async function loadAccounts() {
  const state = await api('state');
  if (state.project?.key !== serverProject) {
    serverProject = state.project?.key;
    picker.reset();
  }
  $('bridge').textContent = state.live ? 'Мост подключён' : 'Мост не отвечает';
  $('bridge').closest('.live').classList.toggle('dead', !state.live);
  const account = $('account');
  const accounts = (state.bots || []).map(bot => ({
    label: `${bot.nickname || 'Аккаунт'} · ${shortServerName(bot.server) || '—'} · #${bot.id}`,
    value: String(bot.id),
  }));
  let wanted = account.value;
  if (accountLink && state.project?.key) {
    if (accountLink.get('project') === state.project.key) wanted = accountLink.get('account') || wanted;
    accountLink = null;
  }
  if (accounts.length) accounts.unshift({label: 'Выберите аккаунт', value: ''});
  picker.setChoices(account, accounts, wanted);
  if (account.value !== active) account.dispatchEvent(new Event('change'));
}

function updateControls() {
  $('start').disabled = !active || connectionPending || inManualMode;
  $('stop').disabled = !active || connectionPending || !inManualMode;
  $('message').disabled = !active || !inManualMode;
  $('send').querySelector('button').disabled = $('message').disabled || sending;
  $('state').classList.toggle('connected', inManualMode);
}
function node(tag,text,cls){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e}
async function answer(data) {
  if (!active || !windowToken) return;
  const selected = selection;
  const token = windowToken;
  const buttons = [...$('window').querySelectorAll('button')];
  for (const button of buttons) button.disabled = true;
  try {
    await api('manual_answer', { id: Number(active), token, ...data });
    if (selected === selection && token === windowToken) renderWindow(null);
  } catch (error) {
    if (selected === selection) toast(error.message);
  } finally {
    for (const button of buttons) button.disabled = false;
    if (selected === selection) poll();
  }
}
function windowPicker(title) {
  const button = node('button', title, 'server-trigger choice-trigger');
  button.type = 'button';
  button.dataset.choice = title;
  button.setAttribute('aria-controls', 'server-menu');
  button.setAttribute('aria-expanded', 'false');
  button.setAttribute('aria-haspopup', 'dialog');
  return button;
}

function renderWindow(w) {
  if ((w?.token || '') === windowToken) return;
  windowToken = w?.token || '';
  $('open-window').hidden = !w;
  const host = $('window');
  picker.dismissWithin(host);
  host.replaceChildren();
  if (!w) {
    const empty = node('div', undefined, 'window-empty');
    empty.append(node('b', 'Ожидание события'), node('p', 'Когда сервер откроет поддерживаемое окно, оно появится здесь.'));
    host.append(empty);
    return;
  }
  const card = node('div', undefined, 'window-card');
  const title = strip(w.title || (w.type === 'spawn' ? 'Выбор спавна' : 'Диалог'));
  card.append(node('h3', title));
  if (w.text) card.append(node('div', strip(w.text), 'window-text'));
  if (w.type === 'spawn' || w.type === 'npc') {
    const items = w.type === 'spawn'
      ? (w.options || []).map(value => ({value, label: 'Спавн ' + value}))
      : (w.buttons || []).map(item => ({value: item.key, label: strip(item.text) || 'Вариант ' + item.key}));
    const button = windowPicker(items.length ? 'Выберите вариант' : 'Нет вариантов');
    button.disabled = !items.length;
    button.onclick = async () => {
      const current = selection;
      const choice = await picker.pick(title, items, {source: button});
      if (choice !== null && current === selection && windowToken === w.token) answer({choice});
    };
    card.append(button);
  } else if (w.type === 'dialog') {
    // List dialogs use zero-based row IDs. In tab lists with headers, the first row is a heading.
    const rows = [2, 4, 5].includes(w.style) ? strip(w.text).split(/\r?\n/).slice(w.style === 5 ? 1 : 0) : [];
    let item;
    if (rows.some(row => row.trim())) {
      item = windowPicker('Выберите пункт');
      const options = rows.map((row, value) => ({value, label: value + ' · ' + row.replace(/\t/g, ' · ')}));
      if (!rows.at(-1).trim()) options.pop();
      picker.setChoices(item, options);
      card.append(item);
    } else {
      const label = node('label', 'Номер пункта (с нуля)');
      item = node('input');
      item.type = 'number';
      item.min = '0';
      item.value = '0';
      label.append(item);
      card.append(label);
    }
    const textLabel = node('label', 'Текст ответа, если нужен');
    const input = node('input');
    input.autocomplete = 'off';
    textLabel.append(input);
    card.append(textLabel);
    const actions = node('div', undefined, 'window-actions');
    for (const [label, response] of [[w.button1 || 'Ответить', 1], [w.button2 || 'Закрыть', 0]]) {
      const button = node('button', strip(label));
      button.onclick = () => answer({response, item: Number(item.value), text: input.value});
      actions.append(button);
    }
    card.append(actions);
  }
  host.append(card);
}

function renderChat(lines) {
  const signature = JSON.stringify(lines);
  if (signature === chatSignature) return;
  chatSignature = signature;
  const chat = $('chat');
  const top = chat.scrollTop;
  const followLatest = chat.scrollHeight - chat.clientHeight - top < 32;
  if (!lines.length) {
    const empty = node('div', undefined, 'placeholder');
    empty.append(node('b', 'Сообщений пока нет'), node('p', 'Чат появится после подключения.'));
    chat.replaceChildren(empty);
    return;
  }
  const rows = lines.map(entry => {
    const row = node('div', undefined, 'chat-line ' + (entry.type || ''));
    row.append(node('small', entry.type === 'out' ? 'Вы' : entry.type === 'system' ? 'Система' : 'Сервер'),
      document.createTextNode(strip(entry.text)));
    return row;
  });
  chat.replaceChildren(...rows);
  chat.scrollTop = followLatest ? chat.scrollHeight : top;
}
async function poll() {
  const selected = selection;
  if (!active || pendingPoll === selected) return;
  pendingPoll = selected;
  try {
    const state = await api('manual_state', { id: Number(active) });
    if (selected !== selection) return;
    inManualMode = state.manual;
    $('state').textContent = state.manual ? (state.status || 'Ручной режим') : 'Не подключено';
    renderChat(state.chat || []);
    renderWindow(state.window);
    updateControls();
  } catch {
    if (selected === selection) $('state').textContent = 'Нет связи';
  } finally {
    if (pendingPoll === selected) pendingPoll = null;
  }
}
$('login').onsubmit=async e=>{e.preventDefault();$('login-error').textContent='';try{await api('login',{login:$('login-name').value,password:$('login-pass').value});$('login-pass').value='';await enter()}catch(err){$('login-error').textContent=err.message}};
async function enter(){$('gate').hidden=true;$('app').hidden=false;await loadAccounts();if(!timer)timer=setInterval(poll,1800)}
$('refresh').onclick=()=>loadAccounts().catch(e=>toast(e.message));
$('logout').onclick=async()=>{await api('logout',{});location.reload()};
$('account').onchange = event => {
  selection++;
  active = event.target.value;
  inManualMode = false;
  $('message').value = '';
  renderWindow(null);
  renderChat([]);
  $('state').textContent = 'Не подключено';
  updateControls();
  poll();
};

async function setConnection(start) {
  if (!active || connectionPending) return;
  const selected = selection;
  connectionPending = true;
  updateControls();
  try {
    await api(start ? 'manual_start' : 'manual_stop', { id: Number(active) });
    if (selected === selection) {
      selection++;
      inManualMode = start;
      $('state').textContent = start ? 'Подключение' : 'Не подключено';
      if (!start) renderWindow(null);
    }
    toast(start ? 'Ручное подключение запущено' : 'Аккаунт остановлен');
  } catch (error) {
    toast(error.message);
  } finally {
    connectionPending = false;
    updateControls();
    poll();
  }
}

$('start').onclick = () => setConnection(true);
$('stop').onclick = () => setConnection(false);
$('send').onsubmit = async event => {
  event.preventDefault();
  const field = $('message');
  const selected = selection;
  const text = field.value.trim();
  if (field.disabled || sending || !text) return;
  if (new TextEncoder().encode(text).length > 255) return toast('Сообщение длиннее 255 байт');
  sending = true;
  updateControls();
  try {
    await api('manual_chat', { id: Number(active), text });
    if (selected === selection && field.value.trim() === text) field.value = '';
  } catch (error) {
    if (selected === selection) toast(error.message);
  } finally {
    sending = false;
    updateControls();
    poll();
  }
};
$('add').onsubmit = async event => {
  event.preventDefault();
  const server = $('server').value;
  if (!server) return $('server').click();
  try {
    const bot = await api('add', {
      server, nickname: $('nickname').value, password: $('game-password').value, task: 'stop',
    });
    $('game-password').value = '';
    toast('Аккаунт добавлен');
    await loadAccounts();
    picker.setValue($('account'), bot.id);
    $('account').dispatchEvent(new Event('change'));
  } catch (error) { toast(error.message); }
};

async function restoreSession() {
  const telegram = window.Telegram?.WebApp;
  if (telegram?.initData) {
    try { telegram.setHeaderColor?.('#ffffff'); } catch {}
    try { telegram.setBackgroundColor?.('#f6f7f9'); } catch {}
    try { telegram.setBottomBarColor?.('#ffffff'); } catch {}
  }
  try {
    const session = await api('session');
    if (session.authed) return enter();
    if (telegram?.initData) {
      telegram.ready();
      const result = await api('tg', { initData: telegram.initData });
      sessionToken = result.token;
      return enter();
    }
    $('login').hidden = !session.password_login;
    $('manual-gate-hint').textContent = session.password_login
      ? 'Введите данные для входа.'
      : 'Откройте Telegram-бота и нажмите «Открыть панель».';
  } catch (error) {
    $('manual-gate-hint').textContent = 'Для входа открой RakCRMP из Telegram.';
    $('login-error').textContent = error.message;
  }
}
restoreSession();
