'use strict';

function makeLuaStudio({ get, post }) {
  const ui = Object.fromEntries([
    'model', 'project', 'new', 'create', 'name', 'cancel', 'status', 'reload', 'empty', 'first',
    'workspace', 'messages', 'files', 'attachments', 'chat', 'message', 'send',
    'code', 'code-status', 'saved', 'save', 'check', 'download', 'versions', 'restore',
  ].map(id => [id, document.getElementById('studio-' + id)]));
  const sizeFormat = new Intl.NumberFormat('ru', { maximumFractionDigits: 1 });
  const packetLabels = { one: 'пакет', few: 'пакета', many: 'пакетов', other: 'пакетов' };
  const packetPlural = new Intl.PluralRules('ru');
  let project = null;
  let projects = [];
  let provider = null;
  let loaded = false;
  let busy = false;
  let session = 0;
  let stopping = null;

  function status(message = '', error = false) {
    ui.reload.hidden = true;
    ui.status.hidden = !message;
    ui.status.textContent = message;
    ui.status.classList.toggle('is-error', error);
  }

  function codeStatus(message = '', error = false) {
    const target = ui['code-status'];
    target.hidden = !message;
    target.textContent = message;
    target.classList.toggle('is-error', error);
  }

  function dirty() {
    return project !== null && ui.code.value !== project.code;
  }

  function controls() {
    ui.project.disabled = busy || !projects.length;
    ui.new.disabled = busy;
    ui.first.disabled = busy;
    ui.create.querySelector('button[type=submit]').disabled = busy;
    ui.message.readOnly = busy;
    ui.code.readOnly = busy;
    ui.files.disabled = busy || !project || project.files.length >= 12;
    ui.send.disabled = busy || !provider || !project;
    ui.save.disabled = busy || !dirty();
    ui.check.disabled = busy || !ui.code.value.trim();
    ui.download.disabled = !ui.code.value.trim();
    ui.versions.disabled = busy || !project?.versions.length;
    ui.restore.disabled = busy || dirty() || !ui.versions.value;
    for (const button of ui.attachments.querySelectorAll('button')) button.disabled = busy;
    ui.saved.textContent = dirty() ? 'Есть несохранённые правки' : 'Сохранён';
  }

  function renderIndex() {
    ui.project.replaceChildren(...projects.map(item => new Option(item.name, item.id)));
    if (!projects.length) ui.project.add(new Option('Нет проектов', ''));
    ui.project.value = project?.id || '';
    ui.empty.hidden = !loaded || projects.length > 0;
    ui.workspace.hidden = !project;
    ui.model.textContent = provider
      ? 'Модель · ' + provider
      : 'Подключи модель в настройках «ИИ Командира» в Telegram.';
    controls();
  }

  function renderMessages(items) {
    const bubbles = items.map(message => {
      const row = document.createElement('article');
      row.className = 'studio-bubble' + (message.role === 'user' ? ' is-user' : '');
      const author = document.createElement('strong');
      author.textContent = message.role === 'user' ? 'Вы' : 'Агент';
      const text = document.createElement('p');
      text.textContent = message.content;
      row.append(author, text);
      return row;
    });
    if (!items.length) {
      const empty = document.createElement('p');
      empty.className = 'studio-file-help';
      empty.textContent = 'Опиши задачу, приложи скрипт, лог или скриншот. Агент внесёт правки в черновик Lua.';
      bubbles.push(empty);
    }
    ui.messages.replaceChildren(...bubbles);
    ui.messages.scrollTop = ui.messages.scrollHeight;
  }

  function captureDetails(summary) {
    const duration = summary.duration_seconds === null ? '' : ' · ' + sizeFormat.format(summary.duration_seconds) + ' с';
    return sizeFormat.format(summary.packets) + ' ' + packetLabels[packetPlural.select(summary.packets)] + duration;
  }

  function renderAttachments(files) {
    ui.attachments.replaceChildren(...files.map(file => {
      const row = document.createElement('li');
      const text = document.createElement('span');
      text.textContent = file.name;
      const details = document.createElement('small');
      details.textContent = file.summary ? captureDetails(file.summary) : sizeFormat.format(file.size / 1024) + ' КБ';
      text.append(details);
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'btn btn-sm';
      remove.textContent = 'Убрать';
      remove.setAttribute('aria-label', 'Убрать вложение ' + file.name);
      remove.onclick = () => run(async signal => {
        await saveDraft(signal);
        accept(await update('remove-file', { file_id: file.id }, signal), signal);
      });
      row.append(text, remove);
      return row;
    }));
  }

  function accept(next, signal) {
    if (signal.aborted) return;
    if (project?.id !== next.id) ui.message.value = '';
    project = next;
    ui.code.value = next.code;
    codeStatus();
    renderMessages(next.messages);
    renderAttachments(next.files);
    ui.versions.replaceChildren(new Option('История версий', ''));
    for (const version of [...next.versions].reverse()) {
      const date = new Date(version.at * 1000).toLocaleString('ru');
      ui.versions.add(new Option('Версия ' + version.revision + ' · ' + date, version.revision));
    }
    ui.project.value = next.id;
    ui.workspace.hidden = false;
    controls();
  }

  async function run(action, pending = '') {
    if (busy) return;
    const generation = session;
    const controller = new AbortController();
    stopping = controller;
    busy = true;
    status(pending);
    controls();
    try {
      await action(controller.signal);
    } catch (error) {
      if (session === generation) {
        status(error.message, true);
        ui.reload.hidden = error.status !== 409;
      }
    } finally {
      if (session === generation) {
        stopping = null;
        busy = false;
        controls();
      }
    }
  }

  function update(action, fields, signal) {
    return post('lua-studio/' + action, { id: project.id, revision: project.revision, ...fields }, signal);
  }

  async function saveDraft(signal) {
    if (dirty()) accept(await update('save', { code: ui.code.value }, signal), signal);
  }

  async function open() {
    await run(async signal => {
      const info = await get('/api/lua-studio', signal);
      if (signal.aborted) return;
      provider = info.model;
      projects = info.projects;
      loaded = true;
      renderIndex();
      if (!project && projects.length) {
        accept(await get('/api/lua-studio/' + projects[0].id, signal), signal);
      }
    }, 'Загружаем проекты…');
    if (!busy && ui.status.textContent === 'Загружаем проекты…') status();
  }

  function createForm(visible) {
    ui.create.hidden = !visible;
    ui.new.setAttribute('aria-expanded', String(visible));
    if (visible) ui.name.focus();
  }

  ui.new.onclick = () => createForm(ui.create.hidden);
  ui.first.onclick = () => createForm(true);
  ui.cancel.onclick = () => createForm(false);
  ui.create.onsubmit = event => {
    event.preventDefault();
    run(async signal => {
      await saveDraft(signal);
      const next = await post('lua-studio/create', { name: ui.name.value }, signal);
      if (signal.aborted) return;
      projects = [{ id: next.id, name: next.name }, ...projects];
      renderIndex();
      accept(next, signal);
      ui.create.reset();
      createForm(false);
    });
  };
  ui.project.onchange = () => {
    const id = ui.project.value;
    ui.project.value = project?.id || '';
    run(async signal => {
      await saveDraft(signal);
      accept(await get('/api/lua-studio/' + id, signal), signal);
    });
  };
  ui.reload.onclick = () => run(async signal => {
    const local = dirty() ? ui.code.value : null;
    const next = await get('/api/lua-studio/' + project.id, signal);
    accept(next, signal);
    if (!signal.aborted) {
      if (local !== null) ui.code.value = local;
      status(local === null ? 'Загружена актуальная версия.' : 'Серверная версия обновлена. Твои правки оставлены в редакторе.');
    }
  });
  ui.code.oninput = () => {
    codeStatus();
    controls();
  };
  ui.save.onclick = () => run(async signal => {
    await saveDraft(signal);
    if (!signal.aborted) codeStatus('Черновик сохранён.');
  });
  ui.check.onclick = () => run(async signal => {
    codeStatus('Проверяем синтаксис…');
    try {
      const check = await update('check', { code: ui.code.value }, signal);
      if (!signal.aborted) codeStatus(check.message, !check.ok);
    } catch (error) {
      if (!signal.aborted) codeStatus(error.message, true);
    }
  });
  ui.versions.onchange = controls;
  ui.restore.onclick = () => {
    const version = Number(ui.versions.value);
    run(async signal => {
      accept(await update('restore', { version }, signal), signal);
      if (!signal.aborted) codeStatus('Версия восстановлена.');
    });
  };
  ui.download.onclick = () => {
    const url = URL.createObjectURL(new Blob([ui.code.value], { type: 'text/plain;charset=utf-8' }));
    const anchor = document.createElement('a');
    anchor.download = (project.name.replace(/[<>:"/\\|?*\x00-\x1f]/g, '_').trim() || 'script') + '.lua';
    anchor.href = url;
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  function encodeFile(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.split(',', 2)[1]);
      reader.onerror = () => reject(new Error('Не удалось прочитать ' + file.name));
      reader.readAsDataURL(file);
    });
  }

  ui.files.onchange = () => {
    const files = [...ui.files.files];
    ui.files.value = '';
    if (!files.length) return;
    run(async signal => {
      await saveDraft(signal);
      const errors = [];
      for (const file of files) {
        if (signal.aborted) return;
        const max = /\.pcap(?:ng)?$/i.test(file.name) ? 12 * 1024 ** 2 :
          /\.(png|jpe?g|webp)$/i.test(file.name) ? 2 * 1024 ** 2 : 128 * 1024;
        if (project.files.length >= 12) {
          errors.push('В проекте уже 12 вложений.');
          break;
        }
        try {
          if (file.size > max) throw new Error('Файл превышает лимит размера.');
          const data = await encodeFile(file);
          if (signal.aborted) return;
          accept(await update('upload', { name: file.name, data }, signal), signal);
        } catch (error) {
          errors.push(file.name + ' · ' + error.message);
          if (error.status === 409) throw error;
        }
      }
      if (!signal.aborted) status(errors.join('\n'), errors.length > 0);
    }, 'Загружаем вложения…');
  };

  ui.chat.onsubmit = event => {
    event.preventDefault();
    const question = ui.message.value.trim();
    if (!question || !provider) return;
    run(async signal => {
      await saveDraft(signal);
      if (signal.aborted) return;
      renderMessages([...project.messages, { role: 'user', content: question },
        { role: 'assistant', content: 'Читаю проект и готовлю ответ…' }]);
      ui.message.value = '';
      try {
        const next = await update('chat', { message: question }, signal);
        if (!signal.aborted) {
          accept(next, signal);
          status('');
        }
      } catch (error) {
        if (!signal.aborted) {
          renderMessages(project.messages);
          ui.message.value = question;
        }
        throw error;
      }
    }, 'Агент читает проект и готовит ответ…');
  };

  return {
    open,
    reset() {
      session++;
      stopping?.abort();
      stopping = null;
      busy = false;
      project = null;
      projects = [];
      provider = null;
      loaded = false;
      ui.code.value = '';
      codeStatus();
      ui.message.value = '';
      ui.messages.replaceChildren();
      ui.attachments.replaceChildren();
      ui.versions.replaceChildren();
      ui.create.reset();
      createForm(false);
      status('');
      renderIndex();
    },
  };
}
