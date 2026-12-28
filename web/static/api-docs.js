'use strict';

const $ = selector => document.querySelector(selector);
const node = (tag, text, cls) => {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  if (cls) element.className = cls;
  return element;
};

function example(title, content) {
  const block = node('div', '', 'example');
  const top = node('div', '', 'sample');
  const button = node('button', 'Копировать');
  const pre = node('pre', content);
  button.onclick = async () => {
    try {
      await navigator.clipboard.writeText(content);
      button.textContent = 'Скопировано';
    } catch {
      const selection = window.getSelection();
      selection.selectAllChildren(pre);
      button.textContent = 'Выделено';
    }
    setTimeout(() => { button.textContent = 'Копировать'; }, 1800);
  };
  top.append(node('span', title), button);
  block.append(top, pre);
  return block;
}

function curl(method, path, body) {
  const parts = ['curl -sS' + (method === 'post' ? ' -X POST' : '') + ' "$RAK_URL' + path + '"',
    '-H "Authorization: Bearer $RAK_KEY"'];
  if (body) parts.push("-H 'Content-Type: application/json'", "-d '" + JSON.stringify(body) + "'");
  return parts.join(' \\\n  ');
}

function renderMethod(path, method, op) {
  const heading = node('div', '', 'endpoint');
  const verb = node('span', method.toUpperCase(), 'verb ' + method);
  const link = node('a');
  link.href = '#' + op.operationId;
  link.append(verb.cloneNode(true), node('span', op.summary));
  link.dataset.search = [op.summary, path, method, op.description].join(' ').toLowerCase();
  $('#method-links').append(link);

  const section = node('section');
  section.id = op.operationId;
  const status = Object.keys(op.responses).filter(code => code.startsWith('2')).join(' / ');
  heading.append(verb, node('code', path), node('small', 'HTTP ' + status));
  section.append(heading, node('h2', op.summary), node('p', op.description));

  let target = path;
  const fields = node('dl');
  for (const param of op.parameters) {
    if (param.$ref) continue;
    fields.append(node('dt', param.name), node('dd', param.description));
    if (param.in === 'path') target = target.replace('{' + param.name + '}', param.example);
    if (param.in === 'query') target += '?' + param.name + '=' + param.example;
  }
  const body = op.requestBody?.content['application/json'];
  for (const [name, field] of Object.entries(body?.schema.properties || {})) {
    const required = body.schema.required.includes(name);
    fields.append(node('dt', name + (required ? ' *' : '')),
      node('dd', field.description || 'Код из списка задач.'));
  }
  if (fields.children.length) section.append(fields);
  if (body) section.append(node('p', '* Обязательное поле', 'hint'));
  if (op.operationId === 'tasks') {
    section.append(node('code', bodyTasks.join(', ')));
  }
  const samples = body ? Object.values(body.examples) : [{}];
  for (const sample of samples) {
    section.append(example(sample.summary || 'Bash · cURL', curl(method, target, sample.value)));
  }
  const response = op.responses[Object.keys(op.responses)[0]].content['application/json'].schema;
  const details = node('details');
  const props = Object.entries(response.properties).map(([field, item]) =>
    field + '  ·  ' + (item.type === 'array' ? (item.items.$ref?.split('/').pop() || item.items.type) + '[]'
      : item.$ref?.split('/').pop() || item.type));
  details.append(node('summary', 'Поля ответа'), node('pre', props.join('\n')));
  section.append(details);
  $('#methods').append(section);
}

function toggleMenu(show) {
  $('#navigation').classList.toggle('open', show);
  $('#menu').setAttribute('aria-expanded', String(show));
}
function filter() {
  const query = $('#find').value.trim().toLowerCase();
  const links = [...$('#method-links').children];
  for (const link of links) link.hidden = !link.dataset.search.includes(query);
  $('#empty').hidden = !query || links.some(link => !link.hidden);
}

$('#menu').onclick = () => toggleMenu(!$('#navigation').classList.contains('open'));
$('#navigation').addEventListener('click', event => {
  const link = event.target.closest('a');
  if (!link) return;
  event.preventDefault();
  toggleMenu(false);
  document.getElementById(link.hash.slice(1))?.scrollIntoView();
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape') toggleMenu(false);
});
$('#find').oninput = filter;
$('#quick').append(example('Bash · cURL',
  "RAK_URL='" + location.origin + "/api/v1'\n" +
  "read -rsp 'API-ключ: ' RAK_KEY; echo\n" + curl('get', '/bots')));

let bodyTasks = [];
async function load() {
  $('#retry').hidden = $('#empty').hidden = true;
  $('#loading').hidden = false;
  $('#loading').textContent = 'Загружаем методы…';
  $('#methods').replaceChildren();
  $('#method-links').replaceChildren();
  try {
    const res = await fetch('/api/v1/openapi.json', {credentials: 'omit'});
    if (!res.ok) throw new Error();
    const schema = await res.json();
    bodyTasks = schema.paths['/bots/{id}/task'].post.requestBody.content['application/json'].schema.properties.task.enum;
    for (const [path, methods] of Object.entries(schema.paths)) {
      for (const [method, op] of Object.entries(methods)) renderMethod(path, method, op);
    }
    filter();
    $('#loading').hidden = true;
    if (location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView();
  } catch {
    $('#loading').textContent = 'Не удалось получить справочник методов.';
    $('#retry').hidden = false;
  }
}
$('#retry').onclick = load;
load();
