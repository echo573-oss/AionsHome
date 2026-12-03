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
      <p class="chat-quota-status" role="status"></p>
      <div class="chat-quota-sources"></div>
    </div>`;
  document.body.append(panel);
  panel.addEventListener('click', event => {
    if (event.target === panel) panel.close();
  });

  const sources = {codex: 'Codex', agy: 'AGY', kiro: 'Kiro'};
  const sourcesNode = panel.querySelector('.chat-quota-sources');
  const status = panel.querySelector('.chat-quota-status');
  const dateFormat = new Intl.DateTimeFormat('zh-CN', {
    month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
  });
  const numberFormat = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });
  const pending = new Set();
  let snapshots = {};
  let busy = false;
  let panelError = '';

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function formatDate(value) {
    if (!value) return '';
    if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
    const time = Date.parse(value);
    return Number.isFinite(time) ? dateFormat.format(time) : '';
  }

  const cards = Object.fromEntries(Object.entries(sources).map(([source, name]) => {
    const card = element('section', null, 'chat-quota-source');
    card.setAttribute('aria-label', name);
    const heading = element('div', null, 'chat-quota-source-heading');
    const updated = element('small', null, 'chat-quota-updated');
    heading.append(element('h3', name), updated);
    const groups = element('div', null, 'chat-quota-groups');
    const state = element('p', null, 'chat-quota-status');
    state.setAttribute('role', 'status');
    card.append(heading, groups, state);
    sourcesNode.append(card);
    return [source, { groups, updated, state }];
  }));

  function renderSource(source) {
    const card = cards[source];
    const snapshot = snapshots[source];
    const groups = (snapshot?.groups || []).map(group => {
      const section = element('div', null, 'chat-quota-group');
      if (source !== 'codex') section.append(element('h4', group.name));
      for (const bucket of group.buckets) {
        const row = element('div', null, 'chat-quota-row');
        const label = element('div', null, 'chat-quota-row-label');
        const amount = Number.isFinite(bucket.credits_remaining)
          ? `剩 ${numberFormat.format(bucket.credits_remaining)} / ${numberFormat.format(bucket.credits_limit)} 积分`
          : `${bucket.remaining}%`;
        label.append(element('span', bucket.window), element('strong', amount));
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
    card.groups.replaceChildren(...groups);
    const time = formatDate(snapshot?.updated_at);
    card.updated.textContent = time ? `上次查询 ${time}` : '';
    card.state.textContent = pending.has(source) ? '正在查询…' :
      snapshot?.error ? snapshot.error + (time ? '，仍显示上次结果。' : '。') :
      !time ? '尚未查询' : '';
  }

  function render() {
    status.textContent = panelError;
    sourcesNode.hidden = Boolean(panelError);
    for (const source of Object.keys(sources)) renderSource(source);
  }

  async function request(path, method = 'GET') {
    const response = await fetch('/api/chat-quota' + path, {
      method, cache: 'no-store', signal: AbortSignal.timeout(60000),
    });
    if (response.status === 403) {
      snapshots = {};
      panelError = '请从已授权的小家入口打开聊天页后再试。';
      throw new Error(panelError);
    }
    if (!response.ok) throw new Error('暂时无法读取额度，请稍后再试。');
    return response.json();
  }

  async function refreshAll() {
    if (busy) return;
    busy = true;
    panelError = '';
    const keys = Object.keys(sources);
    for (const source of keys) pending.add(source);
    render();
    try {
      // 先取缓存并确认可访问，随后三路并行；慢的一路不阻塞已完成的卡片。
      snapshots = await request('');
      render();
      await Promise.all(keys.map(async source => {
        try {
          const snapshot = await request(`/${source}/refresh`, 'POST');
          if (!panelError) snapshots[source] = snapshot;
        } catch {
          if (!panelError) snapshots[source] = { ...snapshots[source], error: '查询未完成，请稍后再试' };
        } finally {
          pending.delete(source);
          render();
        }
      }));
    } catch {
      if (!panelError) panelError = '暂时无法读取额度，请稍后再试。';
    } finally {
      pending.clear();
      busy = false;
      render();
    }
  }

  for (const trigger of triggers) {
    trigger.innerHTML = icon;
    trigger.addEventListener('click', () => {
      panel.showModal();
      void refreshAll();
    });
  }
})();
