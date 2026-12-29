/* ИИ Куратор: настройки модели, запуск волн и живой статус. */
function makeCurator({ post, esc, toast, fail, good }) {
  const $ = (selector, root = document) => root.querySelector(selector);
  const ui = {
    view: $('[data-view="curator"]'),
    toggle: $('#curator-toggle'),
    settingsToggle: $('#curator-settings-toggle'),
    settingsPanel: $('#curator-settings-panel'),
    settingsClose: $('#curator-settings-close'),
    form: $('#curator-settings-form'),
    save: $('#curator-save'),
    keyClear: $('#curator-key-clear'),
    url: $('#curator-url'),
    model: $('#curator-model-input'),
    key: $('#curator-key'),
    keyState: $('#curator-key-state'),
    interval: $('#curator-interval'),
    modelLine: $('#curator-model'),
    waveCount: $('#curator-wave-count'),
    created: $('#curator-created'),
    proxies: $('#curator-proxies'),
    state: $('#curator-state'),
    next: $('#curator-next'),
    stateCard: $('#curator-state-card'),
    badge: $('#curator-badge'),
    error: $('#curator-error'),
    ai: $('#curator-ai'),
    servers: $('#curator-servers'),
    empty: $('#curator-empty'),
  };
  if (!ui.toggle || !ui.form) {
    return { open() {}, close() {}, reset() {} };
  }

  let timer = null;
  let active = false;
  let busy = false;
  let dirty = false;
  let state = null;
  let config = {};

  const pad = (value) => String(Math.max(0, value)).padStart(2, '0');
  const leftText = (seconds) => {
    const total = Math.max(0, Math.round(seconds));
    return `${Math.floor(total / 60)}:${pad(total % 60)}`;
  };

  async function call(path, body = {}) {
    const response = await post(path, body);
    return response && typeof response === 'object' && 'result' in response
      ? response.result
      : response;
  }

  function renderModel(value) {
    if (!value || !value.base_url || !value.model) {
      ui.modelLine.textContent = 'Модель не настроена — открой «Настройки».';
      return;
    }
    const key = value.has_key ? `ключ ${value.key_hint || 'сохранён'}` : 'без ключа';
    ui.modelLine.textContent = `${value.model} · ${value.base_url} · ${key}`;
  }

  function renderConfig(value, clearKey = true) {
    config = value || {};
    if (document.activeElement !== ui.url) ui.url.value = config.base_url || '';
    if (document.activeElement !== ui.model) ui.model.value = config.model || '';
    if (document.activeElement !== ui.interval) {
      ui.interval.value = Math.round(Number(config.wave_interval) || 120);
    }
    if (clearKey) ui.key.value = '';
    ui.keyState.textContent = config.has_key
      ? `Ключ сохранён: ${config.key_hint || 'скрыт'}`
      : 'Ключ не сохранён (для локальной модели можно без него)';
  }

  function renderServers(data) {
    const rows = Array.isArray(data.last_wave) ? data.last_wave : [];
    ui.servers.replaceChildren();
    ui.empty.hidden = rows.length > 0;
    if (!rows.length) {
      ui.empty.textContent = data.wave_count
        ? 'В этой волне не нашлось серверов со свободными местами.'
        : 'Нажми «Запустить» — куратор сразу начнёт первую волну.';
      return;
    }
    for (const row of rows) {
      const li = document.createElement('li');
      const name = document.createElement('b');
      name.textContent = String(row.server || '—');
      const result = document.createElement('span');
      result.textContent = `+${Number(row.added) || 0} · цель ${Number(row.target) || 0} · было ${Number(row.live) || 0}`;
      const reason = document.createElement('small');
      reason.textContent = String(row.reason || '');
      li.append(name, result, reason);
      ui.servers.append(li);
    }
  }

  function renderAi(data) {
    if (!data.wave_count) {
      ui.ai.textContent = 'Волн ещё не было.';
      return;
    }
    const info = data.last_ai || {};
    if (info.source === 'fallback') {
      const why = String(info.error || info.reason || 'ошибка модели').slice(0, 180);
      ui.ai.textContent = `ИИ не дал список (${why}) — взяты серверы со свободными местами.`;
      return;
    }
    const count = Number(info.selected);
    if (count === 0 && info.reason) {
      ui.ai.textContent = info.reason;
      return;
    }
    ui.ai.textContent = Number.isFinite(count)
      ? `Серверы выбраны ИИ${info.model ? ` (${info.model})` : ''}: ${count}.`
      : 'Серверы выбраны ИИ.';
  }

  function applyState(data) {
    state = data || {};
    config = state.config || config;
    const running = Boolean(state.running);
    ui.waveCount.textContent = String(Number(state.wave_count) || 0);
    ui.created.textContent = String(Number(state.created_total) || 0);
    const proxy = state.proxy_summary || {};
    ui.proxies.textContent = `${Number(proxy.usable) || 0} / ${Number(proxy.total) || 0}`;
    ui.state.textContent = running ? 'Работает' : (state.last_error ? 'Ошибка' : 'Стоп');
    if (!running) {
      ui.next.textContent = 'Запуск';
    } else if (state.next_wave_at && state.next_wave_at > Date.now() / 1000) {
      ui.next.textContent = `до волны ${leftText(state.next_wave_at - Date.now() / 1000)}`;
    } else {
      ui.next.textContent = state.phase || 'В работе';
    }
    ui.toggle.textContent = running ? 'Остановить' : 'Запустить';
    ui.toggle.classList.toggle('btn-solid', !running);
    ui.toggle.classList.toggle('btn-danger', running);
    ui.badge.hidden = !running;
    ui.badge.textContent = running ? (state.phase || 'В работе') : '';
    ui.error.hidden = !state.last_error;
    ui.error.textContent = state.last_error || '';
    if (!ui.settingsPanel.hidden && !dirty) renderConfig(config, false);
    renderModel(config);
    renderServers(state);
    renderAi(state);
  }

  async function load() {
    if (!active || busy) return;
    try {
      applyState(await call('curator_status', {}));
    } catch (error) {
      if (active) {
        ui.error.hidden = false;
        ui.error.textContent = error?.message || 'Куратор не отвечает';
      }
    }
  }

  function startPolling() {
    load();
    if (!timer) timer = setInterval(load, 4000);
  }

  function stopPolling() {
    if (timer) clearInterval(timer);
    timer = null;
  }

  function setSettings(open) {
    ui.settingsPanel.hidden = !open;
    ui.settingsToggle.setAttribute('aria-expanded', String(open));
    if (open && !dirty) renderConfig(config, true);
  }

  async function toggleRunning() {
    if (busy) return;
    busy = true;
    ui.toggle.disabled = true;
    const wasRunning = Boolean(state?.running);
    try {
      const data = await call(wasRunning ? 'curator_stop' : 'curator_start', {});
      applyState(data);
      good(wasRunning ? 'Куратор остановлен' : 'Куратор запущен');
    } catch (error) {
      fail(error);
      await load();
    } finally {
      busy = false;
      ui.toggle.disabled = false;
    }
  }

  async function saveSettings(event) {
    event.preventDefault();
    if (busy) return;
    busy = true;
    ui.save.disabled = true;
    try {
      const payload = {
        curator_ai_base_url: ui.url.value.trim(),
        curator_ai_model: ui.model.value.trim(),
        curator_wave_interval: Number(ui.interval.value || 120),
      };
      const key = ui.key.value.trim();
      if (key) payload.curator_ai_api_key = key;
      const data = await call('curator_config', payload);
      applyState(data);
      dirty = false;
      renderConfig(data.config || {}, true);
      good('Настройки куратора сохранены');
    } catch (error) {
      fail(error);
    } finally {
      busy = false;
      ui.save.disabled = false;
    }
  }

  async function clearKey() {
    if (busy) return;
    if (typeof window.confirm === 'function'
        && !window.confirm('Очистить сохранённый API-ключ куратора?')) {
      return;
    }
    busy = true;
    try {
      const data = await call('curator_config', { curator_ai_clear_key: true });
      applyState(data);
      dirty = false;
      renderConfig(data.config || {}, true);
      good('Ключ куратора очищен');
    } catch (error) {
      fail(error);
    } finally {
      busy = false;
    }
  }

  ui.toggle.addEventListener('click', toggleRunning);
  ui.settingsToggle.addEventListener('click', () => setSettings(ui.settingsPanel.hidden));
  ui.settingsClose.addEventListener('click', () => setSettings(false));
  ui.form.addEventListener('submit', saveSettings);
  ui.form.addEventListener('input', () => { dirty = true; });
  ui.keyClear.addEventListener('click', clearKey);

  return {
    open() {
      active = true;
      startPolling();
    },
    close() {
      active = false;
      stopPolling();
    },
    reset() {
      active = false;
      stopPolling();
      busy = false;
      dirty = false;
      state = null;
      config = {};
      ui.key.value = '';
      setSettings(false);
      ui.error.hidden = true;
      ui.error.textContent = '';
      ui.toggle.disabled = false;
    },
  };
}
