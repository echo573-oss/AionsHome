(() => {
  'use strict';

  const triggers = document.querySelectorAll('[data-chat-quota]');
  if (!triggers.length) return;

  const icon = '<svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4.9 17a8.5 8.5 0 1 1 14.2 0M7 17h10M12 13l3.4-3.4"/><circle cx="12" cy="13" r="1"/><path d="M6.5 12h.5M12 6.5v.5M17 12h.5"/></svg>';
  const panel = document.createElement('dialog');
  panel.className = 'chat-quota-dialog';
  panel.setAttribute('aria-labelledby', 'chatQuotaTitle');
  panel.innerHTML = `
    <div class="chat-quota-content">
      <header><h2 id="chatQuotaTitle">账号额度</h2>
        <form method="dialog"><button class="chat-quota-close" aria-label="关闭额度面板" autofocus>×</button></form>
      </header>
      <div class="chat-quota-sources" role="group" aria-label="选择额度来源">
        <button type="button" data-source="codex">Codex</button>
        <button type="button" data-source="agy">AGY</button>
      </div>
      <div class="chat-quota-groups"></div>
      <p class="chat-quota-status" role="status"></p>
      <footer><span class="chat-quota-updated"></span><button type="button" class="chat-quota-refresh">刷新</button></footer>
    </div>`;
  document.body.append(panel);

  const tabs = panel.querySelectorAll('[data-source]');
  const groupsNode = panel.querySelector('.chat-quota-groups');
  const status = panel.querySelector('.chat-quota-status');
  const updated = panel.querySelector('.chat-quota-updated');
  const refresh = panel.querySelector('.chat-quota-refresh');
  const dateFormat = new Intl.DateTimeFormat('zh-CN', {
    month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
  });
  const pending = new Set();
  let source = 'codex';
  let snapshots = {};
  let reading = false;
  let readError = '';
  let localOnly = false;

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function formatDate(value) {
    if (!value) return '';
    const time = Date.parse(value);
    return Number.isFinite(time) ? dateFormat.format(time) : '';
  }

  function render() {
    const snapshot = snapshots[source];
    const isRefreshing = pending.has(source);
    for (const tab of tabs) tab.setAttribute('aria-pressed', String(tab.dataset.source === source));
    const groups = (snapshot?.groups || []).map(group => {
      const section = element('section');
      if (source === 'agy') section.append(element('h3', group.name));
      for (const bucket of group.buckets) {
        const row = element('div', null, 'chat-quota-row');
        const label = element('div', null, 'chat-quota-row-label');
        label.append(element('span', bucket.window), element('strong', `${bucket.remaining}%`));
        const meter = element('meter');
        meter.min = 0;
        meter.max = 100;
        meter.value = bucket.remaining;
        meter.setAttribute('aria-label', `${bucket.window}剩余额度百分比`);
        const reset = formatDate(bucket.reset_at);
        row.append(label, meter);
        if (reset) row.append(element('small', `${reset} 恢复`));
        section.append(row);
      }
      return section;
    });
    groupsNode.replaceChildren(...groups);
    const time = formatDate(snapshot?.updated_at);
    updated.textContent = time ? `上次查询 ${time}` : '';
    status.textContent = readError || (reading ? '正在读取上次结果…' : isRefreshing ? '正在查询…' :
      snapshot?.error ? snapshot.error + (time ? '，仍显示上次结果。' : '。') :
      !time ? '尚未查询' : '');
    refresh.disabled = localOnly || reading || isRefreshing;
    refresh.textContent = isRefreshing ? '查询中…' : '刷新';
  }

  async function request(path, method = 'GET') {
    const response = await fetch('/api/chat-quota' + path, {
      method, cache: 'no-store', signal: AbortSignal.timeout(60000),
    });
    if (response.status === 403) {
      localOnly = true;
      throw new Error('仅可在运行小家的电脑上通过 localhost:8080 查看。');
    }
    if (!response.ok) throw new Error('暂时无法读取额度，请稍后再试。');
    return response.json();
  }

  async function readSnapshot() {
    if (reading || pending.size) return;
    reading = true;
    readError = '';
    localOnly = false;
    render();
    try {
      snapshots = await request('');
    } catch (error) {
      readError = localOnly ? error.message : '暂时无法读取额度，请稍后再试。';
      if (localOnly) snapshots = {};
    } finally {
      reading = false;
      render();
    }
  }

  refresh.addEventListener('click', async () => {
    const target = source;
    if (localOnly || reading || pending.has(target)) return;
    pending.add(target);
    readError = '';
    render();
    try {
      snapshots[target] = await request(`/${target}/refresh`, 'POST');
    } catch (error) {
      if (localOnly) {
        snapshots = {};
        readError = error.message;
      } else {
        snapshots[target] = { ...snapshots[target], error: '查询未完成，请稍后再试' };
      }
    } finally {
      pending.delete(target);
      render();
    }
  });

  for (const tab of tabs) tab.addEventListener('click', () => {
    source = tab.dataset.source;
    render();
  });

  for (const trigger of triggers) {
    trigger.innerHTML = icon;
    trigger.addEventListener('click', () => {
      panel.showModal();
      void readSnapshot();
    });
  }
})();
