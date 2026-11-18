/* ── 娱乐室前端逻辑 ── */

// 主题
(function() {
  const saved = localStorage.getItem('aion_chat_theme') || 'dark';
  document.body.dataset.theme = saved;
})();

// 状态
let currentServer = '';
let isConnected = false;
let isRunning = false;
let currentEventSource = null;

// DOM
const serverSelect = document.getElementById('serverSelect');
const statusIcon = document.getElementById('statusIcon');
const statusName = document.getElementById('statusName');
const statusDetail = document.getElementById('statusDetail');
const connectBtn = document.getElementById('connectBtn');
const toolsPanel = document.getElementById('toolsPanel');
const toolsList = document.getElementById('toolsList');
const toolCount = document.getElementById('toolCount');
const toolsArrow = document.getElementById('toolsArrow');
const logArea = document.getElementById('logArea');
const logPlaceholder = document.getElementById('logPlaceholder');
const instructionInput = document.getElementById('instructionInput');
const sendBtn = document.getElementById('sendBtn');

// ── 初始化：加载服务器列表 ──
async function loadServers() {
  try {
    const resp = await fetch('/api/playground/servers');
    const data = await resp.json();
    const servers = data.servers || [];

    serverSelect.innerHTML = '<option value="">选择服务器...</option>';
    servers.forEach(s => {
      const opt = document.createElement('option');
      opt.value = s.name;
      opt.textContent = s.name + (s.connected ? ' ✅' : '');
      serverSelect.appendChild(opt);

      // 如果已连接，自动选中
      if (s.connected) {
        serverSelect.value = s.name;
        currentServer = s.name;
        isConnected = true;
        updateStatusCard(true, s.name, s.tool_count);
      }
    });
  } catch (e) {
    console.error('加载服务器列表失败:', e);
  }
}

// 选择服务器
serverSelect.addEventListener('change', () => {
  const name = serverSelect.value;
  if (!name) return;
  currentServer = name;
  // 如果选了新的服务器，重置连接状态
  if (isConnected) {
    updateStatusCard(false, name, 0);
    isConnected = false;
    toolsPanel.style.display = 'none';
  }
  updateStatusCard(false, name, 0);
});

// ── 连接/断开 ──
async function toggleConnect() {
  if (!currentServer) {
    currentServer = serverSelect.value;
    if (!currentServer) return;
  }

  if (isConnected) {
    // 断开
    try {
      await fetch('/api/playground/disconnect', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ server: currentServer }),
      });
    } catch (e) { /* ignore */ }
    isConnected = false;
    updateStatusCard(false, currentServer, 0);
    toolsPanel.style.display = 'none';
    return;
  }

  // 连接
  connectBtn.textContent = '连接中...';
  connectBtn.disabled = true;

  try {
    const resp = await fetch('/api/playground/connect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server: currentServer }),
    });
    const data = await resp.json();

    if (data.ok) {
      isConnected = true;
      updateStatusCard(true, currentServer, data.count);
      renderTools(data.tools || []);
    } else {
      updateStatusCard(false, currentServer, 0);
      addLog('error', '连接失败: ' + (data.error || '未知错误'));
    }
  } catch (e) {
    updateStatusCard(false, currentServer, 0);
    addLog('error', '连接失败: ' + e.message);
  }

  connectBtn.disabled = false;
}

function updateStatusCard(connected, name, tools) {
  if (connected) {
    statusIcon.textContent = '🟢';
    statusName.textContent = name + ' 已连接';
    statusDetail.textContent = `可用工具: ${tools} 个`;
    connectBtn.textContent = '断开';
    connectBtn.classList.add('connected');
  } else {
    statusIcon.textContent = '⚪';
    statusName.textContent = name || '未连接';
    statusDetail.textContent = name ? '点击连接按钮' : '请选择一个服务器';
    connectBtn.textContent = '连接';
    connectBtn.classList.remove('connected');
  }
}

// ── 工具面板 ──
// 与 mcp_client.py 的名称筛选规则保持一致（仅用于展示）
const PG_READ_VERBS = new Set(["read","list","search","find","query","fetch","lookup","view","get","status"]);
const PG_WRITE_VERBS = new Set(["write","edit","delete","remove","append","update","create","move","execute","exec","post","put","send","transfer","pay","order","modify","patch","run","invoke","submit","password","secret","credential","token","key"]);
const PG_WRITE_ALLOWED = new Set(["write","create","append","add","update"]);
const PG_WRITE_FORBIDDEN = new Set(["delete","remove","drop","clear","erase","overwrite","execute","exec","eval","run","shell","command","script","payment","pay","purchase","order","transfer","send","login","auth","password","secret","credential","token","key","publish","post","email","message","share","invite","upload","admin","permission","grant","config","settings"]);
function classifyTool(name) {
  const parts = String(name || '').toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
  const has = set => parts.some(p => set.has(p));
  if (has(PG_READ_VERBS) && !has(PG_WRITE_VERBS)) return 'read';
  if (has(PG_WRITE_ALLOWED) && !has(PG_WRITE_FORBIDDEN)) return 'write';
  return 'none';
}

function renderTools(tools) {
  toolsList.innerHTML = '';
  toolCount.textContent = tools.length;
  const groups = [
    ['read', '读取', '可授权岚和 Lumi 在聊天里使用'],
    ['write', '写入', '可授权，每次使用都要你确认'],
    ['none', '不开放', '聊天里不能用，只在「出发」探索时使用'],
  ];
  for (const [kind, label, hint] of groups) {
    const items = tools.filter(t => classifyTool(t.name) === kind);
    if (!items.length) continue;
    const group = document.createElement('div');
    group.className = 'pg-tool-group';
    const head = document.createElement('div');
    head.className = 'pg-tool-group-head';
    const badge = document.createElement('span');
    badge.className = 'pg-tool-badge pg-tool-badge-' + kind;
    badge.textContent = label + ' ' + items.length;
    const note = document.createElement('span');
    note.className = 'pg-tool-group-hint';
    note.textContent = hint;
    head.append(badge, note);
    const tags = document.createElement('div');
    tags.className = 'pg-tool-group-tags';
    items.forEach(t => {
      const tag = document.createElement('span');
      tag.className = 'pg-tool-tag pg-tool-tag-' + kind;
      tag.textContent = t.name;
      tag.title = t.description || t.name;
      tags.appendChild(tag);
    });
    group.append(head, tags);
    toolsList.appendChild(group);
  }

  toolsPanel.style.display = '';
  toolsList.classList.remove('collapsed');
  toolsArrow.classList.remove('collapsed');
}

function toggleToolsPanel() {
  toolsList.classList.toggle('collapsed');
  toolsArrow.classList.toggle('collapsed');
}

// ── 获取当前对话 ID ──
function getCurrentConvId() {
  try {
    return localStorage.getItem('aion_last_conv') || '';
  } catch {
    return '';
  }
}

// ── 发送指令 ──
async function sendInstruction() {
  if (isRunning) {
    stopTask();
    return;
  }

  const instruction = instructionInput.value.trim();
  if (!instruction) return;
  if (!isConnected || !currentServer) {
    addLog('error', '请先连接一个服务器');
    return;
  }

  isRunning = true;
  instructionInput.disabled = true;
  sendBtn.textContent = '停止';
  sendBtn.classList.add('stop-btn');

  // 切换到实时日志视图
  showLiveLog();
  addLog('status', `📤 指令: ${instruction}`);

  const convId = getCurrentConvId();

  try {
    const resp = await fetch('/api/playground/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        server: currentServer,
        instruction: instruction,
        conv_id: convId,
      }),
    });

    if (!resp.ok) {
      addLog('error', `请求失败: ${resp.status}`);
      finishRun();
      return;
    }

    // 读取 SSE 流
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop() || '';

      let currentEvent = '';
      for (const line of lines) {
        if (line.startsWith('event: ')) {
          currentEvent = line.slice(7).trim();
        } else if (line.startsWith('data: ')) {
          const dataStr = line.slice(6);
          try {
            const data = JSON.parse(dataStr);
            handleSSE(currentEvent, data);
          } catch { /* ignore parse errors */ }
        }
      }
    }
  } catch (e) {
    if (e.name !== 'AbortError') {
      addLog('error', '请求异常: ' + e.message);
    }
  }

  finishRun();
}

function finishRun() {
  isRunning = false;
  instructionInput.disabled = false;
  instructionInput.value = '';
  instructionInput.focus();
  sendBtn.textContent = '出发';
  sendBtn.classList.remove('stop-btn');
  // 运行结束后重新加载历史（新记录会出现）
  loadHistory();
}

async function stopTask() {
  try {
    await fetch('/api/playground/stop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server: currentServer }),
    });
  } catch { /* ignore */ }
  addLog('status', '⏹ 正在停止...');
}

// ── SSE 事件处理 ──
function handleSSE(event, data) {
  switch (event) {
    case 'status':
      addLog('status', '📋 ' + data);
      break;
    case 'thinking':
      addLog('thinking', '🤔 ' + data);
      break;
    case 'tool_call':
      addToolCallLog(data);
      break;
    case 'tool_result':
      addToolResultLog(data);
      break;
    case 'text':
      addLog('text', '💬 ' + data);
      break;
    case 'error':
      addLog('error', '❌ ' + data);
      break;
    case 'done':
      addLog('done', '✨ ' + data);
      break;
  }
}

// ── 日志渲染 ──
const historyPanel = document.getElementById('historyPanel');
const historyList = document.getElementById('historyList');
const liveLog = document.getElementById('liveLog');

function showLiveLog() {
  historyPanel.style.display = 'none';
  liveLog.style.display = 'flex';
  liveLog.innerHTML = '';
}

function showHistory() {
  liveLog.style.display = 'none';
  historyPanel.style.display = 'flex';
}

function addLog(type, content) {
  const el = document.createElement('div');
  el.className = `pg-log-item ${type}`;
  el.textContent = content;
  liveLog.appendChild(el);
  logArea.scrollTop = logArea.scrollHeight;
}

function addToolCallLog(data) {
  const el = document.createElement('div');
  el.className = 'pg-log-item tool-call';

  let html = `<span class="pg-log-label">🔧 调用工具:</span> ${escapeHtml(data.name)}`;
  if (data.args && Object.keys(data.args).length > 0) {
    html += `<div class="pg-tool-args">${escapeHtml(JSON.stringify(data.args, null, 2))}</div>`;
  }
  el.innerHTML = html;

  liveLog.appendChild(el);
  logArea.scrollTop = logArea.scrollHeight;
}

function addToolResultLog(data) {
  const el = document.createElement('div');
  el.className = 'pg-log-item tool-result';

  let result = data.result || '';
  if (result.length > 1000) {
    result = result.substring(0, 1000) + '...';
  }

  el.innerHTML = `<span class="pg-log-label">📋 ${escapeHtml(data.name)} 结果:</span><br>${escapeHtml(result)}`;
  liveLog.appendChild(el);
  logArea.scrollTop = logArea.scrollHeight;
}

function escapeHtml(str) {
  const div = document.createElement('div');
  div.textContent = str;
  return div.innerHTML;
}

// ── 历史记录 ──
async function loadHistory() {
  try {
    const resp = await fetch('/api/playground/logs?limit=50');
    const data = await resp.json();
    const logs = data.logs || [];

    const placeholder = document.getElementById('logPlaceholder');
    if (logs.length === 0) {
      if (placeholder) placeholder.style.display = '';
      historyList.innerHTML = '';
      return;
    }

    if (placeholder) placeholder.style.display = 'none';
    historyList.innerHTML = '';

    logs.forEach(log => {
      const card = document.createElement('div');
      card.className = 'pg-history-card';
      card.dataset.id = log.id;

      const time = new Date(log.created_at * 1000);
      const timeStr = `${time.getMonth()+1}/${time.getDate()} ${time.getHours().toString().padStart(2,'0')}:${time.getMinutes().toString().padStart(2,'0')}`;

      const summaryHtml = log.summary ? `<div class="pg-history-summary">${escapeHtml(log.summary)}</div>` : '';

      card.innerHTML = `
        <div class="pg-history-head">
          <span class="pg-history-icon">🗺️</span>
          <div class="pg-history-info">
            <div class="pg-history-instruction">${escapeHtml(log.instruction)}</div>
            <div class="pg-history-meta">${escapeHtml(log.server)} · ${timeStr}</div>
          </div>
          <button class="pg-history-del" title="删除" onclick="event.stopPropagation();deleteLog('${log.id}')">✕</button>
        </div>
        ${summaryHtml}
        <div class="pg-history-events"></div>
      `;

      const eventsContainer = card.querySelector('.pg-history-events');
      renderEventsToContainer(log.events, eventsContainer);

      card.addEventListener('click', () => {
        card.classList.toggle('expanded');
      });

      historyList.appendChild(card);
    });
  } catch (e) {
    console.error('加载历史失败:', e);
  }
}

function renderEventsToContainer(events, container) {
  events.forEach(ev => {
    const el = document.createElement('div');
    const event = ev.event;
    const data = ev.data;

    if (event === 'tool_call') {
      el.className = 'pg-log-item tool-call';
      let html = `<span class="pg-log-label">🔧 调用工具:</span> ${escapeHtml(data.name)}`;
      if (data.args && Object.keys(data.args).length > 0) {
        html += `<div class="pg-tool-args">${escapeHtml(JSON.stringify(data.args, null, 2))}</div>`;
      }
      el.innerHTML = html;
    } else if (event === 'tool_result') {
      el.className = 'pg-log-item tool-result';
      let result = data.result || '';
      if (result.length > 1000) result = result.substring(0, 1000) + '...';
      el.innerHTML = `<span class="pg-log-label">📋 ${escapeHtml(data.name)} 结果:</span><br>${escapeHtml(result)}`;
    } else if (event === 'text') {
      el.className = 'pg-log-item text';
      el.textContent = '💬 ' + data;
    } else if (event === 'thinking') {
      el.className = 'pg-log-item thinking';
      el.textContent = '🤔 ' + data;
    } else if (event === 'status') {
      el.className = 'pg-log-item status';
      el.textContent = '📋 ' + data;
    } else if (event === 'error') {
      el.className = 'pg-log-item error';
      el.textContent = '❌ ' + data;
    } else if (event === 'done') {
      el.className = 'pg-log-item done';
      el.textContent = '✨ ' + data;
    } else {
      return; // 跳过未知事件
    }

    container.appendChild(el);
  });
}

async function deleteLog(logId) {
  try {
    await fetch(`/api/playground/logs/${logId}`, { method: 'DELETE' });
    const card = document.querySelector(`.pg-history-card[data-id="${logId}"]`);
    if (card) {
      card.style.transition = 'opacity 0.3s';
      card.style.opacity = '0';
      setTimeout(() => card.remove(), 300);
    }
  } catch (e) {
    console.error('删除失败:', e);
  }
}

// ── 启动 ──
loadServers();
loadHistory();

// ── 服务器管理 ──
function toggleManagePanel() {
  const overlay = document.getElementById('manageOverlay');
  if (overlay.style.display === 'none') {
    overlay.style.display = 'flex';
    renderManageList();
  } else {
    overlay.style.display = 'none';
  }
}

function renderManageList() {
  const list = document.getElementById('manageList');
  list.innerHTML = '<div style="opacity:0.5;font-size:12px;padding:8px;">加载中...</div>';
  fetch('/api/playground/servers').then(r => r.json()).then(data => {
    const servers = data.servers || [];
    if (servers.length === 0) {
      list.innerHTML = '<div style="opacity:0.5;font-size:13px;padding:8px;">暂无服务器，在下方添加</div>';
      return;
    }
    list.innerHTML = '';
    servers.forEach(s => {
      const row = document.createElement('div');
      row.className = 'pg-manage-row';
      row.innerHTML = `
        <span class="pg-manage-row-icon">${s.connected ? '🟢' : '⚪'}</span>
        <div class="pg-manage-row-info">
          <div class="pg-manage-row-name">${escapeHtml(s.name)}</div>
          <div class="pg-manage-row-detail">${escapeHtml(s.type)} · ${s.connected ? '已连接' : '未连接'}${s.auth_configured ? ' · 已配置认证' : ''}</div>
        </div>
        <button class="pg-manage-row-del" onclick="removeServer('${escapeHtml(s.name)}')" title="删除">✕</button>
      `;
      if (s.connected) {
        const chatButton = document.createElement('button');
        chatButton.className = 'pg-manage-chat-btn';
        chatButton.type = 'button';
        chatButton.textContent = '聊天读取';
        chatButton.title = '选择允许在日常私聊里读取的工具';
        chatButton.addEventListener('click', () => editChatReadTools(s.name));
        row.insertBefore(chatButton, row.lastElementChild);
        const writeButton = document.createElement('button');
        writeButton.className = 'pg-manage-chat-btn';
        writeButton.type = 'button';
        writeButton.textContent = '写入审批';
        writeButton.title = '授权非破坏性写入工具；每次实际写入仍需用户确认';
        writeButton.addEventListener('click', () => editChatReadTools(s.name, 'aion', 'write'));
        row.insertBefore(writeButton, row.lastElementChild);
      }
      list.appendChild(row);
    });
  });
}

function updateMcpAuthFields() {
  const mode = document.getElementById('addAuthMode').value;
  const nameField = document.getElementById('addHeaderName');
  const valueField = document.getElementById('addHeaderValue');
  nameField.style.display = mode === 'header' ? '' : 'none';
  valueField.style.display = mode === 'none' ? 'none' : '';
  valueField.placeholder = mode === 'bearer' ? 'Bearer Token（不用填写 Bearer 前缀）' : '请求头的值';
}

async function editChatReadTools(serverName, actor = "aion", mode = "read") {
  const editor = document.getElementById('chatToolsEditor');
  editor.style.display = 'flex';
  editor.replaceChildren();
  const heading = document.createElement('strong');
  heading.textContent = serverName + (mode === 'write' ? ' · 写入审批授权' : ' · 日常聊天读取工具');
  editor.appendChild(heading);
  const closeEditor = document.createElement('button');
  closeEditor.type = 'button';
  closeEditor.className = 'pg-editor-close';
  closeEditor.textContent = '收起';
  closeEditor.addEventListener('click', () => { editor.style.display = 'none'; editor.replaceChildren(); });
  editor.appendChild(closeEditor);
  setTimeout(() => editor.scrollIntoView({ behavior: 'smooth', block: 'start' }), 0);
  const roleLabel = document.createElement('label');
  roleLabel.className = 'pg-manage-row-detail';
  roleLabel.textContent = '授权角色：';
  const roleSelect = document.createElement('select');
  roleSelect.className = 'pg-manage-input';
  for (const [value, label] of [['aion', '岚'], ['connor', 'Lumi']]) {
    const option = document.createElement('option');
    option.value = value;
    option.textContent = label;
    roleSelect.appendChild(option);
  }
  roleSelect.value = actor;
  roleSelect.addEventListener('change', () => editChatReadTools(serverName, roleSelect.value, mode));
  roleLabel.appendChild(roleSelect);
  editor.appendChild(roleLabel);
  const info = document.createElement('div');
  info.className = 'pg-manage-row-detail';
  info.textContent = mode === 'write' ? '仅授权你了解的写入工具；模型只能起草提案，每次都需要点击确认。' : '仅选择确认为读取操作的工具。';
  editor.appendChild(info);
  try {
    const endpoint = mode === 'write' ? 'write-tools' : 'chat-tools';
    const response = await fetch('/api/playground/servers/' + endpoint + '?server=' + encodeURIComponent(serverName) + '&actor=' + encodeURIComponent(actor));
    const data = await response.json();
    if (!data.ok) throw new Error(data.error || '无法加载工具');
    const selected = new Set(data.selected || []);
    for (const tool of data.tools || []) {
      const row = document.createElement('label');
      row.className = 'pg-chat-tool-row';
      const check = document.createElement('input');
      check.type = 'checkbox';
      check.value = tool.name;
      check.checked = selected.has(tool.name);
      const title = document.createElement('span');
      title.textContent = tool.name;
      title.title = tool.description || '';
      row.append(check, title);
      editor.appendChild(row);
    }
    if (!data.tools?.length) {
      const empty = document.createElement('span');
      empty.textContent = '没有可授权的只读候选工具';
      editor.appendChild(empty);
    }
    if (data.tools?.length) {
      const toggleAll = document.createElement('button');
      toggleAll.type = 'button';
      toggleAll.className = 'pg-manage-add-btn pg-select-all-btn';
      toggleAll.textContent = '全选 / 全不选';
      toggleAll.addEventListener('click', () => {
        const boxes = Array.from(editor.querySelectorAll('input[type="checkbox"]'));
        const allOn = boxes.every(b => b.checked);
        boxes.forEach(b => { b.checked = !allOn; });
      });
      editor.appendChild(toggleAll);
    }
    const button = document.createElement('button');
    button.className = 'pg-manage-add-btn';
    button.textContent = mode === 'write' ? '保存写入审批授权' : '保存聊天读取权限';
    button.addEventListener('click', async () => {
      const tools = Array.from(editor.querySelectorAll('input[type="checkbox"]:checked'))
        .map(input => input.value);
      const maxTools = mode === 'write' ? 5 : 16;
      if (tools.length > maxTools) {
        alert('最多选择 ' + maxTools + ' 个工具');
        return;
      }
      try {
        const response = await fetch('/api/playground/servers/' + endpoint, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ server: serverName, actor, tools }),
        });
        const result = await response.json();
        if (!result.ok) throw new Error(result.error || '保存失败');
        editor.style.display = 'none';
        renderManageList();
      } catch (error) {
        alert('保存失败：' + error.message);
      }
    });
    editor.appendChild(button);
  } catch (error) {
    info.textContent = '读取工具失败：' + error.message;
  }
}

async function addServer() {
  const name = document.getElementById('addName').value.trim();
  const url = document.getElementById('addUrl').value.trim();
  const type = document.getElementById('addType').value;
  const authMode = document.getElementById('addAuthMode').value;
  if (!name || !url) return;
  const headers = {};
  if (authMode !== 'none') {
    const value = document.getElementById('addHeaderValue').value.trim();
    if (!value) {
      alert('请填写认证信息');
      return;
    }
    if (authMode === 'bearer') {
      headers.Authorization = value.toLowerCase().startsWith('bearer ') ? value : 'Bearer ' + value;
    } else {
      const headerName = document.getElementById('addHeaderName').value.trim();
      if (!/^[A-Za-z0-9-]+$/.test(headerName)) {
        alert('请填写有效的请求头名称');
        return;
      }
      headers[headerName] = value;
    }
  }

  try {
    const resp = await fetch('/api/playground/servers/add', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, type, url, headers }),
    });
    const data = await resp.json();
    if (data.ok) {
      document.getElementById('addName').value = '';
      document.getElementById('addUrl').value = '';
      document.getElementById('addHeaderName').value = '';
      document.getElementById('addHeaderValue').value = '';
      document.getElementById('addAuthMode').value = 'none';
      updateMcpAuthFields();
      renderManageList();
      loadServers();
    } else {
      alert('添加失败: ' + (data.error || '未知错误'));
    }
  } catch (e) {
    alert('添加失败: ' + e.message);
  }
}

async function removeServer(name) {
  if (!confirm(`确认删除「${name}」？`)) return;
  try {
    const resp = await fetch('/api/playground/servers/remove', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server: name }),
    });
    const data = await resp.json();
    if (data.ok) {
      renderManageList();
      loadServers();
      if (currentServer === name) {
        currentServer = '';
        isConnected = false;
        updateStatusCard(false, '', 0);
        toolsPanel.style.display = 'none';
      }
    } else {
      alert('删除失败: ' + (data.error || '未知错误'));
    }
  } catch (e) {
    alert('删除失败: ' + e.message);
  }
}

// ── 2026-11 优化：服务器卡片列表（替代下拉框，保留原有连接逻辑） ──
const serverCardsEl = document.getElementById('serverCards');
let serverCardsBusy = '';

async function renderServerCards() {
  if (!serverCardsEl) return;
  let servers = [];
  try {
    const resp = await fetch('/api/playground/servers');
    servers = (await resp.json()).servers || [];
  } catch (e) {
    serverCardsEl.innerHTML = '<div class="pg-server-empty">服务器列表加载失败，刷新试试</div>';
    return;
  }
  serverCardsEl.innerHTML = '';
  if (!servers.length) {
    serverCardsEl.innerHTML = '<div class="pg-server-empty">还没有服务器，点右上角 ⚙ 添加</div>';
    return;
  }
  servers.forEach(s => {
    const card = document.createElement('div');
    card.className = 'pg-server-card'
      + (s.connected ? ' connected' : '')
      + (s.name === currentServer ? ' selected' : '')
      + (s.enabled === false ? ' disabled' : '');

    const dot = document.createElement('div');
    dot.className = 'pg-server-dot';

    const info = document.createElement('div');
    info.className = 'pg-server-info';
    const name = document.createElement('div');
    name.className = 'pg-server-name';
    name.textContent = s.name;
    const meta = document.createElement('div');
    meta.className = 'pg-server-meta';
    const typeLabel = s.type === 'http' ? 'HTTP' : 'SSE';
    meta.textContent = typeLabel + ' · ' + (s.connected ? `已连接 · ${s.tool_count || 0} 个工具` : '未连接');
    info.append(name, meta);

    const btn = document.createElement('button');
    btn.className = 'pg-connect-btn' + (s.connected ? ' connected' : '');
    btn.textContent = serverCardsBusy === s.name ? '连接中…' : (s.connected ? '断开' : '连接');
    btn.disabled = !!serverCardsBusy;
    btn.onclick = (e) => { e.stopPropagation(); connectServerCard(s.name, s.connected); };

    card.onclick = () => selectServerCard(s.name, s.connected);
    card.append(dot, info, btn);
    serverCardsEl.appendChild(card);
  });
}

function selectServerCard(name, connectedOnServer) {
  if (name !== currentServer) {
    serverSelect.value = name;
    serverSelect.dispatchEvent(new Event('change'));
  }
  currentServer = name;
  isConnected = !!connectedOnServer;
  renderServerCards();
}

async function connectServerCard(name, connectedOnServer) {
  if (serverCardsBusy) return;
  selectServerCard(name, connectedOnServer);
  serverCardsBusy = connectedOnServer ? '' : name;
  await renderServerCards();
  try {
    await toggleConnect();
  } finally {
    serverCardsBusy = '';
    await renderServerCards();
  }
}

// 列表增删后同步刷新卡片
const _pgOrigLoadServers = loadServers;
loadServers = async function () {
  await _pgOrigLoadServers();
  await renderServerCards();
};

// 整页滚动后，运行日志更新时自动滚到底部（用户在底部附近时）
(function () {
  const target = document.getElementById('liveLog');
  if (!target || !window.MutationObserver) return;
  new MutationObserver(() => {
    const nearBottom = window.innerHeight + window.scrollY >= document.body.scrollHeight - 400;
    if (nearBottom) window.scrollTo({ top: document.body.scrollHeight });
  }).observe(target, { childList: true, subtree: true });
})();

renderServerCards();
