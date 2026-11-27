(() => {
  const get = suffix => document.getElementById(`theaterLogs${suffix}`);
  const dialog = get('Dialog');
  const menu = document.querySelector('#studioMenu .studio-menu-basics');
  if (!dialog || !menu) return;

  const button = document.createElement('button');
  button.className = 'studio-btn';
  button.type = 'button';
  button.textContent = '系统日志';
  button.setAttribute('aria-haspopup', 'dialog');
  menu.append(button);
  const list = get('List');
  const detail = get('Detail');
  const status = get('Status');
  const back = get('Back');
  const copy = get('Copy');
  let scope = '';
  let selected = '';
  let requestText = '';
  let serial = 0;
  let lastList = '';
  let timer;

  const operations = {
    reply: '生成正文', continue: '续写', regenerate: '重生成',
    studio: '小说工作室', compress: '分幕压缩', rollup: '阶段合并',
  };
  const states = { running: '调用中', success: '模型调用成功', error: '模型调用失败', cancelled: '已中断' };
  const asTime = value => value ? new Date(value * 1000).toLocaleString() : '时间不详';
  const titleOf = entry => operations[entry.theater?.operation] || '模型调用';
  const modelOf = entry => entry.runtime_info?.model_id || entry.model || entry.model_key || '模型未记录';

  async function read(suffix = '') {
    const response = await fetch(`/api/theater/conversations/${encodeURIComponent(scope)}/system-logs${suffix}`, { cache: 'no-store' });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || '读取日志失败');
    return data;
  }

  function setDetail(active) {
    list.hidden = active;
    detail.hidden = !active;
    back.hidden = !active;
    copy.hidden = !active;
    copy.disabled = true;
    requestText = '';
  }

  function showMessages(entry) {
    detail.replaceChildren();
    const model = document.createElement('h3');
    model.textContent = `${titleOf(entry)} · ${modelOf(entry)}`;
    const info = document.createElement('p');
    const theater = entry.theater || {};
    const interval = theater.source_count == null ? '' :
      ` · 来源 ${theater.source_count} ${theater.operation === 'rollup' ? '幕' : '条'}（${asTime(theater.first_at)} ～ ${asTime(theater.last_at)}）`;
    const usage = entry.usage || {};
    const raw = usage.raw || usage.usage_raw || {};
    const metrics = [['输入', usage.prompt_tokens], ['输出', usage.completion_tokens],
      ['缓存', raw.prompt_tokens_details?.cached_tokens ?? usage.cached_input_tokens ?? raw.cachedContentTokenCount]]
      .filter(([, count]) => typeof count === 'number').map(([key, count]) => `${key} ${count} tokens`).join(' · ');
    info.textContent = `${asTime(entry.started_at)} · ${states[entry.status] || '状态未记录'}${interval}${metrics ? ' · ' + metrics : ''}`;
    detail.append(model, info);

    if (entry.error_text) {
      const error = document.createElement('p');
      error.textContent = entry.error_text;
      detail.append(error);
    }
    const isDispatch = entry.prompt_source === 'dispatch' && entry.dispatched_request;
    const badge = document.createElement('p');
    badge.textContent = isDispatch ? '以下是出站时记录的请求；敏感字段已脱敏、媒体二进制未保存。'
      : '尚无出站快照。下方仅为调用前内容，不能确认已发给模型。';
    detail.append(badge);
    for (const message of entry.prompt_messages || []) {
      const card = document.createElement('article');
      const role = document.createElement('strong');
      role.textContent = message.role || '消息';
      const text = document.createElement('pre');
      text.textContent = message.content;
      card.append(role, text);
      detail.append(card);
    }
    if (isDispatch) {
      requestText = JSON.stringify(entry.dispatched_request, null, 2);
      const full = document.createElement('details');
      const label = document.createElement('summary');
      label.textContent = '展开完整出站请求（JSON）';
      const json = document.createElement('pre');
      json.textContent = requestText;
      full.append(label, json);
      detail.append(full);
      copy.disabled = false;
    }
  }

  async function openEntry(id) {
    if (!scope || !dialog.open) return;
    selected = id;
    const seq = ++serial;
    setDetail(true);
    detail.replaceChildren();
    status.textContent = '正在读取请求…';
    try {
      const entry = await read('/' + encodeURIComponent(id));
      if (seq !== serial || !dialog.open) return;
      showMessages(entry);
      status.textContent = '';
    } catch (err) {
      if (seq === serial) status.textContent = err.message;
    }
  }

  async function refresh() {
    if (selected) return openEntry(selected);
    const seq = ++serial;
    try {
      const data = await read();
      if (seq !== serial || !dialog.open) return;
      const rows = data.logs || [];
      const signature = JSON.stringify(rows);
      if (signature !== lastList) {
        lastList = signature;
        list.replaceChildren();
        for (const entry of rows) {
          const row = document.createElement('button');
          row.type = 'button';
          const title = document.createElement('strong');
          title.textContent = `${titleOf(entry)} · ${modelOf(entry)}`;
          const label = document.createElement('span');
          label.textContent = `${asTime(entry.started_at)} · ${states[entry.status] || '状态未记录'} · ${entry.prompt_source === 'dispatch' ? '有出站快照' : '未记录出站'}`;
          row.append(title, label);
          row.addEventListener('click', () => openEntry(entry.log_id));
          list.append(row);
        }
      }
      status.textContent = rows.length ? '' : '这个剧场还没有系统日志。下次模型调用后就会出现。';
    } catch (err) {
      if (seq === serial) status.textContent = err.message;
    }
  }

  function reset() {
    serial++;
    selected = '';
    lastList = '';
    setDetail(false);
    list.replaceChildren();
    detail.replaceChildren();
  }

  function clearScope() {
    clearInterval(timer);
    scope = '';
    reset();
    status.textContent = '';
  }

  function closeLogDialog() {
    clearScope();
    if (dialog.open) dialog.close();
  }

  button.addEventListener('click', () => {
    if (!currentConvId || dialog.open) return;
    scope = currentConvId;
    reset();
    status.textContent = '正在读取日志…';
    dialog.showModal();
    refresh();
    clearInterval(timer);
    timer = setInterval(() => { if (dialog.open && !selected && !document.hidden) refresh(); }, 5000);
  });
  back.addEventListener('click', () => {
    selected = '';
    setDetail(false);
    refresh();
  });
  get('Refresh').addEventListener('click', refresh);
  get('Close').addEventListener('click', closeLogDialog);
  dialog.addEventListener('cancel', event => {
    event.preventDefault();
    closeLogDialog();
  });
  dialog.addEventListener('close', () => {
    if (!dialog.open && scope) clearScope();
  });
  copy.addEventListener('click', async () => {
    if (!requestText) return;
    try {
      await navigator.clipboard.writeText(requestText);
      status.textContent = '已复制出站请求';
    } catch {
      status.textContent = '复制失败，可展开 JSON 手动选择';
    }
  });

  window.TheaterLogs = {
    sync() {
      button.disabled = !currentConvId;
      if (dialog.open && scope !== currentConvId) closeLogDialog();
    },
  };
  window.TheaterLogs.sync();
})();
