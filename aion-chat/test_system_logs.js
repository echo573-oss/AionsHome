const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');
const source = fs.readFileSync(`${__dirname}/static/chat.js`, 'utf8');

function page(api = async () => [], storage = new Map()) {
  const context = { systemLogs: [], Date, Math, console, api,
    localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) },
    $: () => null, document: { getElementById: () => null } };
  vm.createContext(context);
  vm.runInContext(source.slice(source.indexOf('// ── 系统日志 ──'),
    source.indexOf('// ── 星标消息 ──')), context);
  return context;
}

test('keeps the latest 100 entries and merges the same call from two channels', () => {
  const p = page();
  for (let i = 0; i < 105; i++) p.addSystemLog({ log_id: `call${i}`, model: 'test', started_at: i + 1 });
  assert.equal(p.systemLogs.length, 100);
  assert.equal(p.systemLogs[0].log_id, 'call104');
  p.addSystemLog({ log_id: 'call104', msg_id: 'message1', recall_topic: 'test' });
  assert.equal(p.systemLogs.length, 100);
  assert.equal(p.systemLogs[0].recall_topic, 'test');
});

test('fresh page restores saved logs and keeps a call completed during loading', async () => {
  let respond;
  const p = page(() => new Promise(resolve => { respond = resolve; }));
  const loading = p.loadSystemLogs();
  p.addSystemLog({ log_id: 'wake', started_at: 2, status: 'success' });
  respond([{ log_id: 'wake', started_at: 2, status: 'running' },
    { log_id: 'supervision', started_at: 1, status: 'success' }]);
  await loading;
  assert.equal(p.systemLogs.length, 2);
  assert.equal(p.systemLogs[0].status, 'success');
  assert.equal(p.systemLogs[1].log_id, 'supervision');
});

test('clearing persists on the server and invalidates an older snapshot', async () => {
  let respond;
  const calls = [];
  const p = page((method, url) => {
    calls.push([method, url]);
    if (method === 'GET') return new Promise(resolve => { respond = resolve; });
    return Promise.resolve({ ok: true });
  });
  const loading = p.loadSystemLogs();
  await p.clearSystemLog();
  respond([{ log_id: 'old', started_at: 1 }]);
  await loading;
  assert.equal(p.systemLogs.length, 0);
  assert.deepEqual(calls[0], ['GET', '/api/system-logs?scope=private']);
  assert.deepEqual(calls[1], ['DELETE', '/api/system-logs?scope=private']);
});

test('private chat ignores chatroom logs from websocket, debug events, or storage', async () => {
  const classes = new Set();
  const sysLogBtn = { classList: { contains: c => classes.has(c), add: c => classes.add(c), remove: c => classes.delete(c) } };
  const sysLogList = { innerHTML: '' };
  const sysLogCount = { textContent: '' };
  const storage = new Map([
    ['aion_system_log_errors_v1', JSON.stringify([{ model: 'cr', room_id: 'room-1', has_error: true, error_text: 'stale room err' }])],
  ]);
  const context = {
    systemLogs: [],
    sysLogHasUnreadError: false,
    Date,
    Math,
    console,
    escHtml: String,
    api: async () => [{ log_id: 'priv_api', model: 'test', status: 'success', started_at: 2 }],
    localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) },
    $: id => ({ sysLogBtn, sysLogList, sysLogCount }[id] || null),
    document: { getElementById: () => null },
  };
  vm.createContext(context);
  vm.runInContext(source.slice(source.indexOf('// ── 系统日志 ──'), source.indexOf('// ── 星标消息 ──')), context);

  await context.loadSystemLogs();
  context.addSystemLog({ log_id: 'cr_err', room_id: 'room-1', model: 'test', has_error: true, error_text: 'chatroom err' });
  assert.equal(context.systemLogs.length, 1);
  assert.equal(context.systemLogs[0].log_id, 'priv_api');
  assert.equal(context.sysLogHasUnreadError, false);
  assert.equal(classes.has('syslog-btn-flash'), false);

  const debugSliceStart = source.indexOf('} else if (type === "debug") {');
  const debugSliceEnd = source.indexOf('} else if (type === "music") {', debugSliceStart);
  assert.notEqual(debugSliceStart, -1);
  assert.notEqual(debugSliceEnd, -1);
  assert.match(source.slice(debugSliceStart, debugSliceEnd), /if\s*\(\s*data\?\.room_id\s*\)\s*return\s*;/);

  context.addSystemLog({ log_id: 'priv_ok', model: 'test', status: 'success', started_at: 3 });
  context.renderSystemLogList();
  assert.equal(context.systemLogs.length, 2);
  assert.match(sysLogCount.textContent, /主私聊/);
});

test('network errors survive a page refresh even though they cannot reach the server', async () => {
  const storage = new Map();
  const first = page(async () => [], storage);
  first.addErrorToSystemLog('connection lost', 'test');
  const refreshed = page(async () => [], storage);
  await refreshed.loadSystemLogs();
  assert.equal(refreshed.systemLogs.length, 1);
  assert.equal(refreshed.systemLogs[0].error_text, 'connection lost');
  await refreshed.clearSystemLog();
  const cleared = page(async () => [], storage);
  await cleared.loadSystemLogs();
  assert.equal(cleared.systemLogs.length, 0);
});

test('group log copies separate calls for one reply and ignores unrelated rooms', async () => {
  const roomSource = fs.readFileSync(`${__dirname}/static/chatroom.js`, 'utf8');
  const list = {innerHTML:'',querySelectorAll:()=>[]}, count = {}, modal = {classList:{add(){},contains:()=>true}};
  const calls = [
    {log_id:'one',msg_id:'reply',room_id:'group',actor:'aion',call_number:1,started_at:1,model:'test',
      prompt_messages:[{role:'system',content:'厨房工具 [KITCHEN:查看]'}]},
    {log_id:'two',msg_id:'reply',room_id:'group',actor:'aion',call_number:2,started_at:2,model:'test',
      prompt_messages:[{role:'system',content:'[小厨房本次查询] 样例库存'}]},
  ];
  const p = {crSystemLogs:[],crMsgDebugData:{},crLogLoadVersion:0,crSysLogHasUnreadError:false,
    currentRoom:{id:'group'},crName:()=> '当餐厨师',esc:String,Date,Math,console,
    document:{getElementById:id=>({crSysLogList:list,crSysLogCount:count,crSysLogModal:modal})[id]},
    fetch:async url=>{assert.equal(url,'/api/system-logs?room_id=group');return {ok:true,json:async()=>calls}},
    navigator:{clipboard:{writeText:async text=>{p.copied=text}}},toast() {}};
  vm.createContext(p);
  vm.runInContext(roomSource.slice(roomSource.indexOf('function crHandleDebug('),roomSource.indexOf('async function fetchChatroomModels()')),p);
  await p.crOpenSystemLog();
  p.crHandleDebug({...calls[1],type:'debug',recall_topic:'测试'});
  p.crAddSystemLog({...calls[0],room_id:'another',log_id:'hidden'});
  assert.equal(p.crSystemLogs.length,2);
  assert.match(list.innerHTML,/当餐厨师 · test/);
  assert.doesNotMatch(list.innerHTML,/第\s*\d+\s*次调用/);
  assert.match(list.innerHTML,/\[小厨房本次查询\]/);
  await p.crCopyAllSystemLogs();
  assert.doesNotMatch(p.copied,/第\s*\d+\s*次调用/);
  assert.match(p.copied,/厨房工具 \[KITCHEN:查看\]/);
  assert.match(p.copied,/\[小厨房本次查询\] 样例库存/);
});

test('chatroom log renders and copies source, status, and duration without private logs', async () => {
  const roomSource = fs.readFileSync(`${__dirname}/static/chatroom.js`, 'utf8');
  const list = { innerHTML: '', querySelectorAll: () => [] }, count = {}, modal = { classList: { add() {}, contains: () => true } };
  const calls = [
    { log_id: 'c1', room_id: 'group', actor: 'connor', model: 'gemini', source: 'routes.chatroom._reply_connor', status: 'success', duration_seconds: 1.25, started_at: 10 },
    { log_id: 'priv', model: 'codex', source: 'routes.chat.stream', status: 'success', started_at: 11 },
  ];
  const p = {
    crSystemLogs: [], crMsgDebugData: {}, crLogLoadVersion: 0, crSysLogHasUnreadError: false,
    currentRoom: { id: 'group' }, crName: a => a === 'connor' ? '第二AI' : 'Aion', esc: String, Date, Math, console,
    document: { getElementById: id => ({ crSysLogList: list, crSysLogCount: count, crSysLogModal: modal })[id] },
    fetch: async () => ({ ok: true, json: async () => calls }),
    navigator: { clipboard: { writeText: async text => { p.copied = text; } } },
    toast() {},
  };
  vm.createContext(p);
  vm.runInContext(roomSource.slice(roomSource.indexOf('function crHandleDebug('), roomSource.indexOf('async function fetchChatroomModels()')), p);
  await p.crOpenSystemLog();
  assert.equal(p.crSystemLogs.length, 1);
  assert.match(list.innerHTML, /routes\.chatroom\._reply_connor/);
  assert.match(list.innerHTML, /成功 · 1\.25 秒/);
  await p.crCopyAllSystemLogs();
  assert.match(p.copied, /来源: routes\.chatroom\._reply_connor/);
  assert.match(p.copied, /状态: 成功/);
  assert.match(p.copied, /耗时: 1\.25 秒/);
});

test('opening private system logs keeps past errors read across reload, tab switch, and refresh', async () => {
  const storage = new Map();
  const serverLogs = [
    { log_id: 'err_old', model: 'gpt-5.6-luna', source: 'life_diary._call_model', status: 'error', has_error: true, error_text: 'timeout', started_at: 10 },
    { log_id: 'running_1', model: 'codex', source: 'routes.chat.stream', status: 'running', has_error: false, started_at: 11 },
  ];

  function createPrivatePage() {
    const btnClasses = new Set();
    const modalClasses = new Set();
    const sysLogBtn = {
      classList: {
        contains: c => btnClasses.has(c),
        add: c => btnClasses.add(c),
        remove: c => btnClasses.delete(c),
      },
    };
    const sysLogModal = {
      classList: {
        contains: c => modalClasses.has(c),
        add: c => modalClasses.add(c),
        remove: c => modalClasses.delete(c),
      },
    };
    const sysLogList = { innerHTML: '' };
    const sysLogCount = { textContent: '' };
    const context = {
      systemLogs: [],
      sysLogHasUnreadError: false,
      Date,
      Math,
      console,
      escHtml: String,
      api: async () => serverLogs.map(entry => ({ ...entry })),
      localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) },
      $: id => ({ sysLogBtn, sysLogModal, sysLogList, sysLogCount }[id] || null),
      document: { getElementById: () => null },
    };
    vm.createContext(context);
    vm.runInContext(source.slice(source.indexOf('// ── 系统日志 ──'), source.indexOf('// ── 星标消息 ──')), context);
    return { context, btnClasses, modalClasses };
  }

  const first = createPrivatePage();
  await first.context.loadSystemLogs();
  assert.equal(first.context.sysLogHasUnreadError, true);
  assert.equal(first.btnClasses.has('syslog-btn-flash'), true);

  // Clicking to open clears unread state and keeps it clear after loadSystemLogs() completes.
  await first.context.openSystemLog();
  assert.equal(first.context.sysLogHasUnreadError, false);
  assert.equal(first.btnClasses.has('syslog-btn-flash'), false);

  // Live error arriving while modal is open does not trigger unread flash.
  first.context.addSystemLog({ log_id: 'err_while_open', model: 'test', status: 'error', has_error: true, error_text: 'in modal', started_at: 12 });
  serverLogs.unshift({ log_id: 'err_while_open', model: 'test', status: 'error', has_error: true, error_text: 'in modal', started_at: 12 });
  assert.equal(first.context.sysLogHasUnreadError, false);
  assert.equal(first.btnClasses.has('syslog-btn-flash'), false);

  // Closing modal and returning to tab (visibilitychange -> loadSystemLogs) stays read.
  first.context.closeSystemLog();
  await first.context.loadSystemLogs();
  assert.equal(first.context.sysLogHasUnreadError, false);
  assert.equal(first.btnClasses.has('syslog-btn-flash'), false);

  // Refreshing the page preserves read state for already-viewed errors.
  const refreshed = createPrivatePage();
  await refreshed.context.loadSystemLogs();
  assert.equal(refreshed.context.sysLogHasUnreadError, false);
  assert.equal(refreshed.btnClasses.has('syslog-btn-flash'), false);

  // A previously running call that fails after closing the modal still triggers unread flash.
  refreshed.context.addSystemLog({ log_id: 'running_1', model: 'codex', status: 'error', has_error: true, error_text: 'failed later', started_at: 11 });
  assert.equal(refreshed.context.sysLogHasUnreadError, true);
  assert.equal(refreshed.btnClasses.has('syslog-btn-flash'), true);
});

test('chatroom system log stays read for open modal and late debug events', async () => {
  const roomSource = fs.readFileSync(`${__dirname}/static/chatroom.js`, 'utf8');
  const btnClasses = new Set();
  const modalClasses = new Set();
  const btn = { classList: { contains: c => btnClasses.has(c), add: c => btnClasses.add(c), remove: c => btnClasses.delete(c) } };
  const modal = { classList: { contains: c => modalClasses.has(c), add: c => modalClasses.add(c), remove: c => modalClasses.delete(c) } };
  const list = { innerHTML: '', querySelectorAll: () => [] };
  const count = {};
  const calls = [
    { log_id: 'cr_err_1', room_id: 'group', actor: 'connor', model: 'gemini', status: 'cancelled', has_error: true, error_text: '调用已中断', started_at: 10 },
  ];
  const p = {
    crSystemLogs: [], crMsgDebugData: {}, crLogLoadVersion: 0, crSysLogHasUnreadError: false,
    currentRoom: { id: 'group' }, crName: () => 'Connor', esc: String, Date, Math, console,
    document: { getElementById: id => ({ crSysLogBtn: btn, crSysLogModal: modal, crSysLogList: list, crSysLogCount: count })[id] },
    fetch: async () => ({ ok: true, json: async () => calls }),
    toast() {},
  };
  vm.createContext(p);
  vm.runInContext(roomSource.slice(roomSource.indexOf('function crHandleDebug('), roomSource.indexOf('async function fetchChatroomModels()')), p);

  p.crAddSystemLog(calls[0]);
  assert.equal(p.crSysLogHasUnreadError, true);
  assert.equal(btnClasses.has('cr-syslog-btn-flash'), true);

  await p.crOpenSystemLog();
  assert.equal(p.crSysLogHasUnreadError, false);
  assert.equal(btnClasses.has('cr-syslog-btn-flash'), false);

  // Error arriving while modal is open stays read.
  p.crAddSystemLog({ log_id: 'cr_err_open', room_id: 'group', model: 'gemini', status: 'error', has_error: true, started_at: 11 });
  assert.equal(p.crSysLogHasUnreadError, false);
  assert.equal(btnClasses.has('cr-syslog-btn-flash'), false);

  // Late debug packet for an already-read error after closing modal does not re-flash.
  p.crCloseSystemLog();
  p.crHandleDebug({ ...calls[0], type: 'debug', recall_topic: '测试' });
  assert.equal(p.crSysLogHasUnreadError, false);
  assert.equal(btnClasses.has('cr-syslog-btn-flash'), false);

  // New error while modal is closed still flashes.
  p.crAddSystemLog({ log_id: 'cr_err_new', room_id: 'group', model: 'gemini', status: 'error', has_error: true, started_at: 12 });
  assert.equal(p.crSysLogHasUnreadError, true);
  assert.equal(btnClasses.has('cr-syslog-btn-flash'), true);
});

test('private & chatroom logs merge, collapse, render, and copy runtime diagnostics', () => {
  const sysLogList = { innerHTML: '' };
  const sysLogCount = { textContent: '' };
  const priv = {
    systemLogs: [],
    sysLogHasUnreadError: false,
    Date, Math, console,
    escHtml: s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
    api: async () => [],
    localStorage: { getItem: () => null, setItem: () => {} },
    $: id => ({ sysLogList, sysLogCount }[id] || null),
    document: { getElementById: () => null },
  };
  vm.createContext(priv);
  vm.runInContext(source.slice(source.indexOf('// ── 系统日志 ──'), source.indexOf('// ── 星标消息 ──')), priv);

  const sampleLog = {
    log_id: 'diag_1',
    model: 'deepseek-ai/DeepSeek-V3',
    model_key: '硅基DS',
    status: 'success',
    started_at: 100,
    duration_ms: 820,
    runtime_info: {
      provider: 'siliconflow',
      model_key: '硅基DS',
      model_id: 'deepseek-ai/DeepSeek-V3',
      model_version: 'unknown',
      model_version_status: 'unknown',
      response_model: 'deepseek-ai/DeepSeek-V3',
      system_fingerprint: 'fp_123',
      response_id: 'chatcmpl-1',
      endpoint: 'https://api.siliconflow.cn/v1/chat/completions?key=***',
      api_interface: 'openai_chat_completions',
      environment: { transport: 'httpx' },
    },
    generation_params: {
      fields: {
        temperature: { status: 'sent', value: 0.45 },
        top_p: { status: 'not_sent', value: null },
        reasoning_effort: { status: 'unsupported', value: null },
      },
      actual_sent: { temperature: 0.45, stream: true },
    },
    tool_executions: [
      {
        call_id: 'txt_1',
        mechanism: 'text_command',
        tool_name: 'memory_write',
        raw_command: '[MEMORY:喜欢黑咖啡]',
        parsed_action: 'memory_write',
        arguments: { content: '喜欢黑咖啡' },
        result: 'saved_ok',
        result_truncated: true,
        result_original_chars: 18000,
        status: 'success',
        duration_ms: 12,
        sequence: 1,
      },
      {
        call_id: 'mcp_2',
        mechanism: 'mcp',
        tool_name: 'notes.search',
        raw_command: '@notes search',
        parsed_action: 'notes.search',
        arguments: { q: 'plan' },
        error: 'connection refused',
        status: 'error',
        duration_ms: 55,
        sequence: 2,
      },
    ],
  };

  priv.addSystemLog({ log_id: 'diag_1', model: 'deepseek-ai/DeepSeek-V3', status: 'running', started_at: 100 });
  priv.addSystemLog(sampleLog);
  assert.equal(priv.systemLogs.length, 1);
  assert.equal(priv.systemLogs[0].runtime_info.provider, 'siliconflow');
  assert.equal(priv.systemLogs[0].generation_params.actual_sent.temperature, 0.45);
  assert.equal(priv.systemLogs[0].tool_executions.length, 2);

  priv.renderSystemLogList();
  assert.match(sysLogList.innerHTML, /<details class="syslog-section">/);
  assert.doesNotMatch(sysLogList.innerHTML, /<details class="syslog-section" open/);
  assert.match(sysLogList.innerHTML, /模型运行信息/);
  assert.match(sysLogList.innerHTML, /生成参数/);
  assert.match(sysLogList.innerHTML, /工具执行记录/);
  assert.match(sysLogList.innerHTML, /\[MEMORY:喜欢黑咖啡\]/);
  assert.match(sysLogList.innerHTML, /已截断/);
  assert.match(sysLogList.innerHTML, /connection refused/);

  const privCopy = priv._formatSystemLogForCopy(priv.systemLogs[0]);
  assert.match(privCopy, /模型运行信息:/);
  assert.match(privCopy, /model_version: unknown/);
  assert.match(privCopy, /模型生成参数:/);
  assert.match(privCopy, /temperature: \[sent\] 0\.45/);
  assert.match(privCopy, /工具执行记录:/);
  assert.match(privCopy, /raw_command: \[MEMORY:喜欢黑咖啡\]/);
  assert.match(privCopy, /原长 18000 字符/);

  const roomSource = fs.readFileSync(`${__dirname}/static/chatroom.js`, 'utf8');
  const crList = { innerHTML: '', querySelectorAll: () => [] };
  const crCount = {};
  const room = {
    crSystemLogs: [], crMsgDebugData: {}, crLogLoadVersion: 0, crSysLogHasUnreadError: false,
    currentRoom: { id: 'group' }, crName: () => 'Connor',
    esc: s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
    Date, Math, console,
    document: { getElementById: id => ({ crSysLogList: crList, crSysLogCount: crCount })[id] },
    fetch: async () => ({ ok: true, json: async () => [] }),
    toast() {},
  };
  vm.createContext(room);
  vm.runInContext(roomSource.slice(roomSource.indexOf('function crHandleDebug('), roomSource.indexOf('async function fetchChatroomModels()')), room);

  room.crAddSystemLog({ ...sampleLog, log_id: 'cr_diag_1', room_id: 'group' });
  room.crRenderSystemLogList();
  assert.match(crList.innerHTML, /<details class="syslog-section">/);
  assert.doesNotMatch(crList.innerHTML, /<details class="syslog-section" open/);
  assert.match(crList.innerHTML, /工具执行记录/);
  assert.match(crList.innerHTML, /notes\.search/);
  const crCopy = room.crFormatSystemLogForCopy(room.crSystemLogs[0]);
  assert.match(crCopy, /模型运行信息:/);
  assert.match(crCopy, /模型生成参数:/);
  assert.match(crCopy, /工具执行记录:/);
  assert.match(crCopy, /notes\.search/);
});

test('system log type filters in private chat and chatroom modals', async () => {
  const filterSource = fs.readFileSync(`${__dirname}/static/syslog-filter.js`, 'utf8');
  const chatSource = fs.readFileSync(`${__dirname}/static/chat.js`, 'utf8');
  const roomSource = fs.readFileSync(`${__dirname}/static/chatroom.js`, 'utf8');

  const privFilters = { innerHTML: '' };
  const privCount = { textContent: '' };
  const privList = { innerHTML: '' };
  const privCopyAllBtn = { textContent: '复制全部' };
  const privBtn = { classList: { add() {}, remove() {}, contains: () => false } };
  const privModal = { classList: { contains: () => true, add() {}, remove() {} } };
  let privCopiedText = '';
  const privAlerts = [];
  const priv = {
    systemLogs: [],
    msgDebugData: {},
    sysLogHasUnreadError: false,
    sysLogBtn: privBtn,
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    document: { getElementById: id => ({ sysLogBtn: privBtn, sysLogModal: privModal }[id] || null) },
    navigator: { clipboard: { writeText: async t => { privCopiedText = t; } } },
    alert: msg => privAlerts.push(msg),
    api: async () => [],
    fetch: async () => ({ ok: true, json: async () => [] }),
    escHtml: s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
    escapeAttr: s => String(s ?? ''),
    renderToolTags: () => '',
    Date,
    Math,
    console,
    $: id => ({
      sysLogFilters: privFilters,
      sysLogCount: privCount,
      sysLogList: privList,
      sysLogCopyAllBtn: privCopyAllBtn,
      sysLogBtn: privBtn,
      sysLogModal: privModal,
    }[id] || null),
  };
  vm.createContext(priv);
  vm.runInContext(filterSource, priv);
  vm.runInContext(
    chatSource.slice(chatSource.indexOf('// ── 系统日志 ──'), chatSource.indexOf('// ── 星标消息 ──')),
    priv,
  );

  // Classify checks across legacy + explicit entries
  assert.equal(priv.SysLogFilter.classify({ source: 'kitchen_chat.stream_with_kitchen', type: 'debug', msg_id: 'msg_1' }), 'chat');
  assert.equal(priv.SysLogFilter.classify({ source: 'kitchen_chat.stream_with_kitchen' }), 'other');
  assert.equal(priv.SysLogFilter.classify({ source: 'post_sentinel._call_model', provider: 'codex_sentinel' }), 'sentinel');
  assert.equal(priv.SysLogFilter.classify({ source: 'memory._do_digest' }), 'memory');
  assert.equal(priv.SysLogFilter.classify({ source: 'location.content_stream' }), 'proactive');
  assert.equal(priv.SysLogFilter.classify({ source: 'routes.moments._ai_reply_to_moment' }), 'other');

  priv.addSystemLog({ log_id: 'p_chat', model: 'chat-m', source: 'routes.chat.chat_stream', status: 'success', started_at: 10, prompt_messages: [] });
  priv.addSystemLog({ log_id: 'p_search', model: 'search-m', source: 'routes.chat.perform_web_search_check', category: 'chat', status: 'success', started_at: 20, prompt_messages: [] });
  priv.addSystemLog({ log_id: 'p_sentinel', model: 'sentinel-m', source: 'post_sentinel._call_model', provider: 'codex_sentinel', status: 'success', started_at: 30, prompt_messages: [] });
  priv.addSystemLog({ log_id: 'p_mem', model: 'mem-m', source: 'memory._do_digest', status: 'success', started_at: 40, prompt_messages: [] });
  priv.addSystemLog({ log_id: 'p_loc', model: 'loc-m', source: 'location.content_stream', category: 'proactive', status: 'error', has_error: true, error_text: 'timeout', started_at: 50, prompt_messages: [] });
  priv.addSystemLog({ log_id: 'p_moment', model: 'moment-m', source: 'routes.moments._ai_reply_to_moment', status: 'success', started_at: 60, prompt_messages: [] });

  assert.match(privFilters.innerHTML, /data-filter="all"[^>]*>全部<span[^>]*>6<\/span>/);
  assert.match(privFilters.innerHTML, /data-filter="chat"[^>]*>💬 聊天<span[^>]*>2<\/span>/);
  assert.match(privFilters.innerHTML, /data-filter="sentinel"[^>]*>🛡️ 哨兵<span[^>]*>1<\/span>/);
  assert.match(privFilters.innerHTML, /data-filter="memory"[^>]*>🧠 记忆\/日记<span[^>]*>1<\/span>/);
  assert.match(privFilters.innerHTML, /data-filter="proactive"[^>]*>⏰ 主动\/感知<span[^>]*>1<\/span>/);
  assert.match(privFilters.innerHTML, /data-filter="other"[^>]*>🧩 其他<span[^>]*>1<\/span>/);
  assert.match(privFilters.innerHTML, /data-filter="error"[^>]*>❌ 仅错误<span[^>]*>1<\/span>/);
  assert.equal(privCopyAllBtn.textContent, '复制全部');

  // Filter to chat only
  priv.setSystemLogFilter('chat');
  assert.match(privCount.textContent, /主私聊 · 💬 聊天 2 条 \/ 共 6 条/);
  assert.match(privList.innerHTML, /chat-m/);
  assert.match(privList.innerHTML, /search-m/);
  assert.doesNotMatch(privList.innerHTML, /sentinel-m/);
  assert.doesNotMatch(privList.innerHTML, /mem-m/);
  assert.equal(privCopyAllBtn.textContent, '复制当前 (2)');

  await priv.copyAllSystemLogs();
  assert.match(privCopiedText, /chat-m/);
  assert.doesNotMatch(privCopiedText, /sentinel-m/);
  assert.equal(privAlerts.at(-1), '已复制当前筛选的系统日志');

  // Incoming background sentinel entry updates pill count while staying filtered to chat
  priv.addSystemLog({ log_id: 'p_sentinel_2', model: 'sentinel-m2', source: 'memory._call_sentinel_text', provider: 'codex_sentinel', status: 'success', started_at: 70, prompt_messages: [] });
  assert.match(privFilters.innerHTML, /data-filter="sentinel"[^>]*>🛡️ 哨兵<span[^>]*>2<\/span>/);
  assert.doesNotMatch(privList.innerHTML, /sentinel-m2/);

  // Filter to error only
  priv.setSystemLogFilter('error');
  assert.match(privList.innerHTML, /loc-m/);
  assert.doesNotMatch(privList.innerHTML, /chat-m/);

  // Filter to empty bucket shows informative empty state while keeping filter pills
  priv.systemLogs = priv.systemLogs.filter(x => x.log_id !== 'p_moment');
  priv.setSystemLogFilter('other');
  assert.match(privList.innerHTML, /当前筛选「🧩 其他」下暂无日志/);
  assert.match(privFilters.innerHTML, /data-filter="all"/);

  // Chatroom modal filter integration
  const crFilters = { innerHTML: '' };
  const crCount = { textContent: '' };
  const crList = { innerHTML: '', querySelectorAll: () => [] };
  const crCopyAllBtn = { textContent: '复制全部' };
  const crBtn = { classList: { add() {}, remove() {}, contains: () => false } };
  const crModal = { classList: { contains: () => true, add() {}, remove() {} } };
  let crCopiedText = '';
  const crToasts = [];
  const room = {
    crSystemLogs: [], crMsgDebugData: {}, crLogLoadVersion: 0, crSysLogHasUnreadError: false,
    currentRoom: { id: 'group' }, crName: a => ({ aion: 'Aion', connor: 'Connor' }[a] || a),
    esc: s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
    navigator: { clipboard: { writeText: async t => { crCopiedText = t; } } },
    Date, Math, console,
    document: {
      getElementById: id => ({
        crSysLogFilters: crFilters,
        crSysLogCount: crCount,
        crSysLogList: crList,
        crSysLogCopyAllBtn: crCopyAllBtn,
        crSysLogBtn: crBtn,
        crSysLogModal: crModal,
      }[id] || null),
    },
    fetch: async () => ({ ok: true, json: async () => [] }),
    toast: msg => crToasts.push(msg),
  };
  vm.createContext(room);
  vm.runInContext(filterSource, room);
  vm.runInContext(
    roomSource.slice(roomSource.indexOf('function crHandleDebug('), roomSource.indexOf('async function fetchChatroomModels()')),
    room,
  );

  room.crAddSystemLog({ log_id: 'c_connor', room_id: 'group', actor: 'connor', model: 'argon', source: 'routes.chatroom._stream_connor_model', status: 'success', started_at: 10, prompt_messages: [] });
  room.crAddSystemLog({ log_id: 'c_ambient', room_id: 'group', log_kind: 'ambient_voice', category: 'sentinel', model: 'ambient-sentinel', status: 'success', started_at: 20, prompt_messages: [] });
  room.crAddSystemLog({ log_id: 'c_err', room_id: 'group', actor: 'aion', model: 'aion-m', source: 'kitchen_chat.stream_with_kitchen', category: 'chat', status: 'error', has_error: true, error_text: 'failed', started_at: 30, prompt_messages: [] });

  assert.match(crFilters.innerHTML, /data-filter="chat"[^>]*>💬 聊天<span[^>]*>2<\/span>/);
  assert.match(crFilters.innerHTML, /data-filter="sentinel"[^>]*>🛡️ 哨兵<span[^>]*>1<\/span>/);
  assert.match(crFilters.innerHTML, /data-filter="error"[^>]*>❌ 仅错误<span[^>]*>1<\/span>/);

  room.crSetSystemLogFilter('sentinel');
  assert.match(crCount.textContent, /当前聊天室 · 🛡️ 哨兵 1 条 \/ 共 3 条/);
  assert.match(crList.innerHTML, /环境语音哨兵/);
  assert.doesNotMatch(crList.innerHTML, /argon/);
  assert.equal(crCopyAllBtn.textContent, '复制当前 (1)');

  await room.crCopyAllSystemLogs();
  assert.match(crCopiedText, /ambient-sentinel/);
  assert.doesNotMatch(crCopiedText, /argon/);
  assert.equal(crToasts.at(-1), '已复制当前筛选的系统日志');
});

test('private & chatroom render and copy output_text, reasoning_content, and redaction markers', () => {
  const sysLogList = { innerHTML: '' };
  const sysLogCount = { textContent: '' };
  const priv = {
    systemLogs: [],
    sysLogHasUnreadError: false,
    Date, Math, console,
    escHtml: s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
    api: async () => [],
    localStorage: { getItem: () => null, setItem: () => {} },
    $: id => ({ sysLogList, sysLogCount }[id] || null),
    document: { getElementById: () => null },
  };
  vm.createContext(priv);
  vm.runInContext(source.slice(source.indexOf('// ── 系统日志 ──'), source.indexOf('// ── 星标消息 ──')), priv);

  const sample = {
    log_id: 'phase2_out_1',
    conv_id: 'conv_main',
    model: 'gpt-out',
    status: 'success',
    started_at: 200,
    redacted: true,
    redaction_info: { count: 2, rules: ['bearer', 'url_query_key'], fields: ['prompt_messages[0].content', 'runtime_info.endpoint'] },
    reasoning_content: '内部推理步骤',
    output_text: '原始输出正文',
    final_output: '最终呈现正文',
    prompt_messages: [{ role: 'user', content: 'hi' }],
  };
  priv.addSystemLog(sample);
  priv.renderSystemLogList();
  assert.match(sysLogList.innerHTML, /已脱敏/);
  assert.match(sysLogList.innerHTML, /敏感信息已脱敏（2 处）/);
  assert.match(sysLogList.innerHTML, /思考 \/ 推理过程/);
  assert.match(sysLogList.innerHTML, /模型最终输出/);
  assert.match(sysLogList.innerHTML, /最终呈现正文/);
  const copied = priv._formatSystemLogForCopy(priv.systemLogs[0]);
  assert.match(copied, /对话 ID: conv_main/);
  assert.match(copied, /脱敏标记: 已脱敏 2 处/);
  assert.match(copied, /内部推理步骤/);
  assert.match(copied, /最终呈现正文/);

  const roomSource = fs.readFileSync(`${__dirname}/static/chatroom.js`, 'utf8');
  const crList = { innerHTML: '', querySelectorAll: () => [] };
  const crCount = {};
  const room = {
    crSystemLogs: [], crMsgDebugData: {}, crLogLoadVersion: 0, crSysLogHasUnreadError: false,
    currentRoom: { id: 'group' }, crName: () => 'Connor',
    esc: s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
    Date, Math, console,
    document: { getElementById: id => ({ crSysLogList: crList, crSysLogCount: crCount })[id] },
    fetch: async () => ({ ok: true, json: async () => [] }),
    toast() {},
  };
  vm.createContext(room);
  vm.runInContext(roomSource.slice(roomSource.indexOf('function crHandleDebug('), roomSource.indexOf('async function fetchChatroomModels()')), room);
  room.crAddSystemLog({ ...sample, log_id: 'cr_out_1', room_id: 'group' });
  room.crRenderSystemLogList();
  assert.match(crList.innerHTML, /敏感信息已脱敏（2 处）/);
  assert.match(crList.innerHTML, /模型最终输出/);
  const crCopy = room.crFormatSystemLogForCopy(room.crSystemLogs[0]);
  assert.match(crCopy, /脱敏标记: 已脱敏 2 处/);
  assert.match(crCopy, /最终呈现正文/);
});

test('SysLogArchive builds filter queries, exports, renders legacy unknown fields, and uses DOM confirmation without window.prompt', async () => {
  const archiveSource = fs.readFileSync(`${__dirname}/static/syslog-archive.js`, 'utf8');
  const makeClassList = () => {
    const set = new Set();
    return {
      add: c => set.add(c),
      remove: c => set.delete(c),
      toggle: (c, force) => (force === undefined ? (set.has(c) ? (set.delete(c), false) : (set.add(c), true)) : (force ? (set.add(c), true) : (set.delete(c), false))),
      contains: c => set.has(c),
    };
  };
  const elements = {
    sysLogModeTabs: { querySelectorAll: () => [] },
    sysLogCachePane: { classList: makeClassList(), style: {} },
    sysLogArchivePane: { classList: makeClassList(), style: {}, innerHTML: '', addEventListener() {} },
    sysLogCacheActions: { classList: makeClassList(), style: {} },
    sysLogArchiveActions: { classList: makeClassList(), style: {} },
  };
  const fetchCalls = [];
  const ctx = {
    console, Date, Math, URLSearchParams, Set, WeakSet,
    document: { getElementById: id => elements[id] || null },
    fetch: async (url) => {
      fetchCalls.push(url);
      if (url === '/api/system-logs/automatic-tasks') {
        return { ok: true, json: async () => ({ items: [{
          label: '空闲压缩 <窗口>', status: 'skipped', reason: '窗口尚未空闲',
          retry: '稍后再检查', last_success_at: 1794310406.5,
        }] }) };
      }
      if (url.startsWith('/api/system-logs/archive/filters')) {
        return {
          ok: true,
          json: async () => ({
            conversations: [{ id: 'c1', title: '日常' }],
            rooms: [{ id: 'r1', title: '小家客厅' }],
            providers: ['openai'],
            models: ['gpt-x'],
            statuses: ['success', 'error'],
            categories: ['chat'],
            tools: ['notes.search'],
            tool_statuses: ['success', 'error'],
            meta: { total_archived: 273, coverage_start_ts: 1794310406.5, pending_outbox: 0 },
          }),
        };
      }
      return {
        ok: true,
        json: async () => ({
          items: [
            {
              log_id: 'old_273',
              started_at: 1794310406.5,
              scope: 'private',
              provider: 'unknown',
              model: 'legacy-model',
              status: 'success',
              has_error: false,
              tool_count: 0,
              tool_names: [],
              has_runtime_info: false,
              has_generation_params: false,
            },
          ],
          total: 273,
          page: 1,
          page_size: 20,
          total_pages: 14,
          meta: { total_archived: 273, coverage_start_ts: 1794310406.5, pending_outbox: 0 },
        }),
      };
    },
  };
  vm.createContext(ctx);
  vm.runInContext(archiveSource, ctx);
  const Arc = ctx.SysLogArchive;

  const qs = Arc.buildQueryParams({ scope: 'private', conv_id: 'c1', tool_name: 'notes.search', tool_status: 'error', q: '超时' }, { page: 2, page_size: 50 }).toString();
  assert.match(qs, /page=2/);
  assert.match(qs, /page_size=50/);
  assert.match(qs, /conv_id=c1/);
  assert.match(qs, /tool_name=notes\.search/);
  assert.match(qs, /tool_status=error/);

  const expUrl = Arc.buildExportUrl('jsonl', { provider: 'openai', model: 'gpt-x' });
  assert.match(expUrl, /^\/api\/system-logs\/archive\/export\?/);
  assert.match(expUrl, /format=jsonl/);
  assert.doesNotMatch(expUrl, /page=/);

  const detailHtml = Arc.renderDetailHtml({ log_id: 'old_273', model: 'legacy-model', started_at: 1794310406.5 }, { scope: 'private' }, null);
  assert.match(detailHtml, /历史记录缺失字段/);
  assert.match(detailHtml, /model_version.*unknown/);
  assert.match(detailHtml, /原始完整 JSON/);

  await Arc.switchMode('private', 'archive');
  assert.equal(elements.sysLogCachePane.classList.contains('is-hidden'), true);
  assert.equal(elements.sysLogArchivePane.classList.contains('is-hidden'), false);
  assert.match(elements.sysLogArchivePane.innerHTML, /累计归档 <strong>273<\/strong> 条/);
  assert.match(elements.sysLogArchivePane.innerHTML, /历史格式\(含 unknown\)/);
  assert.match(elements.sysLogArchivePane.innerHTML, /导出 JSONL/);
  assert.doesNotMatch(archiveSource, /window\.prompt|\bprompt\s*\(/);

  // Confirm inline clear confirmation panel renders CLEAR_ARCHIVE requirement
  const state = Arc.getState('private');
  state.confirmClearOpen = true;
  const clearHtml = Arc.renderArchivePaneHtml('private', state);
  assert.match(clearHtml, /CLEAR_ARCHIVE/);
  assert.ok(fetchCalls.some(u => u.includes('/api/system-logs/archive/filters')));
  assert.ok(fetchCalls.some(u => u.includes('/api/system-logs/archive?page=1&page_size=20')));

  await Arc.switchMode('private', 'tasks');
  assert.equal(elements.sysLogCacheActions.classList.contains('is-hidden'), true);
  assert.equal(elements.sysLogArchiveActions.classList.contains('is-hidden'), false);
  assert.match(elements.sysLogArchivePane.innerHTML, /空闲压缩 &lt;窗口&gt;.*跳过/s);
  assert.match(elements.sysLogArchivePane.innerHTML, /最近成功：.*窗口尚未空闲.*重试方式：稍后再检查/s);
  await Arc.loadArchivePage('private', 1); // 档案请求晚返回时，不能把任务页盖掉。
  assert.match(elements.sysLogArchivePane.innerHTML, /空闲压缩/);
  assert.doesNotMatch(elements.sysLogArchivePane.innerHTML, /导出 JSONL/);
  await Arc.switchMode('private', 'cache');
  assert.equal(elements.sysLogCachePane.classList.contains('is-hidden'), false);
  assert.equal(elements.sysLogArchiveActions.classList.contains('is-hidden'), true);

  // Confirm 403 renders explicit localhost-only explanation in archive pane
  const remoteCtx = {
    console, Date, Math, URLSearchParams, Set, WeakSet,
    document: { getElementById: id => elements[id] || null },
    fetch: async () => ({
      ok: false,
      status: 403,
      json: async () => ({ detail: '此接口只能在运行新家的 Windows 电脑上使用' }),
    }),
  };
  vm.createContext(remoteCtx);
  vm.runInContext(archiveSource, remoteCtx);
  await remoteCtx.SysLogArchive.loadArchivePage('private', 1);
  assert.match(elements.sysLogArchivePane.innerHTML, /localhost:8080/);
  assert.match(elements.sysLogArchivePane.innerHTML, /手机与局域网/);
  await remoteCtx.SysLogArchive.switchMode('private', 'tasks');
  assert.match(elements.sysLogArchivePane.innerHTML, /localhost:8080 查看自动任务状态/);
  assert.doesNotMatch(elements.sysLogArchivePane.innerHTML, /长期档案包含/);

  // Confirm clicking export triggers fetch and renders localhost-only hint on 403
  let exportFetchCalled = false;
  let clickListener = null;
  const exportPane = {
    classList: makeClassList(),
    style: {},
    innerHTML: '',
    addEventListener: (ev, fn) => { if (ev === 'click') clickListener = fn; },
  };
  const exportElements = { ...elements, sysLogArchivePane: exportPane };
  const exportCtx = {
    console, Date, Math, URLSearchParams, Set, WeakSet,
    document: { getElementById: id => exportElements[id] || null, createElement: () => ({ style: {} }) },
    fetch: async () => {
      exportFetchCalled = true;
      return { ok: false, status: 403, json: async () => ({ detail: 'forbidden' }) };
    },
  };
  vm.createContext(exportCtx);
  vm.runInContext(archiveSource, exportCtx);
  await exportCtx.SysLogArchive.switchMode('private', 'archive');
  exportPane.innerHTML = '';
  exportFetchCalled = false;
  assert.ok(clickListener);
  await clickListener({ target: { closest: () => ({ getAttribute: k => (k === 'data-archive-action' ? 'export-jsonl' : '') }) } });
  await new Promise(r => setTimeout(r, 10));
  assert.equal(exportFetchCalled, true);
  assert.match(exportPane.innerHTML, /localhost:8080/);
});

test('private & chatroom render cache reuse badges, AGY/Codex cache hit percentages, and summary banner', () => {
  const sysLogList = { innerHTML: '' };
  const sysLogCount = { textContent: '' };
  const priv = {
    systemLogs: [],
    sysLogHasUnreadError: false,
    Date, Math, console,
    escHtml: s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
    api: async () => [],
    localStorage: { getItem: () => null, setItem: () => {} },
    $: id => ({ sysLogList, sysLogCount }[id] || null),
    document: { getElementById: () => null },
  };
  vm.createContext(priv);
  vm.runInContext(source.slice(source.indexOf('// ── 系统日志 ──'), source.indexOf('// ── 星标消息 ──')), priv);

  priv.addSystemLog({
    log_id: 'priv_codex_miss',
    model: 'gpt-5.6-sol',
    status: 'success',
    started_at: 100,
    usage: { prompt_tokens: 10000, completion_tokens: 100, total_tokens: 10100, raw: { input_tokens: 10000, cached_input_tokens: 0 } },
    runtime_info: { provider: 'codex_cli', environment: { session_reuse: false, thread_turn: 1, cache_miss_reason: 'ttl_expired' } },
  });
  priv.addSystemLog({
    log_id: 'priv_codex_hit',
    model: 'gpt-5.6-sol',
    status: 'success',
    started_at: 200,
    usage: { prompt_tokens: 20000, completion_tokens: 150, total_tokens: 20150, raw: { input_tokens: 20000, cached_input_tokens: 18000, reasoning_output_tokens: 40 } },
    runtime_info: { provider: 'codex_cli', environment: { session_reuse: true, thread_turn: 2, deduped_slots: ['schedule', 'location'], prompt_saved_chars: 12100 } },
    prompt_messages: [{ role: 'user', content: 'hi' }],
  });
  priv.renderSystemLogList();

  assert.match(sysLogCount.textContent, /^主私聊 · 共 2 条/);
  assert.match(sysLogList.innerHTML, /class="syslog-cache-summary"[^>]*>⚡ 上下文复用 1\/2 \(50%\) · 缓存命中率 60% · 累计省 12\.1k 字/);
  assert.match(sysLogList.innerHTML, /⚡ 复用 #2 · 省 12\.1k 字/);
  assert.match(sysLogList.innerHTML, /已去重慢变块: 日程、位置信息/);
  assert.match(sysLogList.innerHTML, /🔄 新建会话 \(空闲过期\)/);
  assert.match(sysLogList.innerHTML, /18000 \(90%\)/);
  assert.match(sysLogList.innerHTML, /推理:<\/span><span class="tok-value tok-thinking">40/);
  assert.match(sysLogList.innerHTML, /class="syslog-detail-toggle"/);
  assert.match(sysLogList.innerHTML, /class="syslog-copy-btn"/);

  const roomSource = fs.readFileSync(`${__dirname}/static/chatroom.js`, 'utf8');
  const crList = { innerHTML: '', querySelectorAll: () => [] };
  const crCount = {};
  const room = {
    crSystemLogs: [], crMsgDebugData: {}, crLogLoadVersion: 0, crSysLogHasUnreadError: false,
    currentRoom: { id: 'group' }, crName: () => 'Lumi',
    esc: s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
    Date, Math, console,
    document: { getElementById: id => ({ crSysLogList: crList, crSysLogCount: crCount })[id] },
    fetch: async () => ({ ok: true, json: async () => [] }),
    toast() {},
  };
  vm.createContext(room);
  vm.runInContext(roomSource.slice(roomSource.indexOf('function crHandleDebug('), roomSource.indexOf('async function fetchChatroomModels()')), room);

  // 既有 AGY 日志仅含 prompt_tokens_details，也能正确展示缓存命中率与汇总
  room.crAddSystemLog({
    log_id: 'cr_agy_legacy_raw',
    room_id: 'group',
    model: 'gemini-4-argon',
    status: 'success',
    started_at: 300,
    usage: { prompt_tokens: 10000, completion_tokens: 80, total_tokens: 10080, raw: { prompt_tokens_details: { cached_tokens: 8000 } } },
    runtime_info: { provider: 'antigravity_cli', environment: { session_reuse: true, thread_turn: 3, deduped_slots: ['health_summary'], prompt_saved_chars: 950 } },
    prompt_messages: [{ role: 'user', content: 'hi' }],
  });
  room.crAddSystemLog({
    log_id: 'cr_agy_new_raw',
    room_id: 'group',
    model: 'gemini-4-argon',
    status: 'success',
    started_at: 400,
    usage: { prompt_tokens: 1000, completion_tokens: 20, total_tokens: 1020, raw: { prompt_tokens: 1000, completion_tokens: 20, total_tokens: 1020, prompt_tokens_details: { cached_tokens: 0 }, completion_tokens_details: { reasoning_tokens: 12 } } },
    runtime_info: { provider: 'antigravity_cli', environment: { session_reuse: false, thread_turn: 1, cache_miss_reason: 'no_active_session' } },
  });
  room.crRenderSystemLogList();

  assert.match(crCount.textContent, /^当前聊天室 · 2 条/);
  assert.match(crList.innerHTML, /cr-syslog-cache-summary[^>]*>⚡ 上下文复用 1\/2 \(50%\) · 缓存命中率 73% · 累计省 950 字/);
  assert.match(crList.innerHTML, /⚡ 复用 #3 · 省 950 字/);
  assert.match(crList.innerHTML, /健康数据/);
  assert.match(crList.innerHTML, /🔄 新建会话 \(首次\)/);
  assert.match(crList.innerHTML, /8000 \(80%\)/);
  assert.match(crList.innerHTML, /推理:<\/span><span class="tok-value tok-thinking">12/);
  assert.match(crList.innerHTML, /class="cr-syslog-detail-toggle"/);
  assert.match(crList.innerHTML, /class="cr-syslog-copy-btn"/);
});

test('private system log modal skips DOM rebuild while hidden, batches rAF renders when open, and shows state_revoked label', async () => {
  const storage = new Map();
  const btnClasses = new Set();
  const modalClasses = new Set();
  const sysLogBtn = {
    classList: {
      contains: c => btnClasses.has(c),
      add: c => btnClasses.add(c),
      remove: c => btnClasses.delete(c),
    },
  };
  const sysLogModal = {
    classList: {
      contains: c => modalClasses.has(c),
      add: c => modalClasses.add(c),
      remove: c => modalClasses.delete(c),
    },
  };
  let htmlValue = '';
  let htmlWrites = 0;
  const sysLogList = {
    get innerHTML() {
      return htmlValue;
    },
    set innerHTML(v) {
      htmlWrites += 1;
      htmlValue = String(v);
    },
  };
  const sysLogCount = { textContent: '' };
  let serverLogs = [
    { log_id: 'srv_revoked', model: 'codex', status: 'success', has_error: false, started_at: 200, runtime_info: { provider: 'codex_cli', environment: { session_reuse: false, thread_turn: 1, cache_miss_reason: 'state_revoked' } } },
  ];
  let nextRafId = 1;
  const rafQueue = new Map();
  const cancelledRafIds = [];

  const context = {
    systemLogs: [],
    sysLogHasUnreadError: false,
    Date,
    Math,
    console,
    escHtml: String,
    api: async () => serverLogs.map(entry => ({ ...entry })),
    localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) },
    $: id => ({ sysLogBtn, sysLogModal, sysLogList, sysLogCount }[id] || null),
    document: { getElementById: () => null },
    requestAnimationFrame: cb => {
      const id = nextRafId++;
      rafQueue.set(id, cb);
      return id;
    },
    cancelAnimationFrame: id => {
      cancelledRafIds.push(id);
      rafQueue.delete(id);
    },
  };
  vm.createContext(context);
  vm.runInContext(source.slice(source.indexOf('// ── 系统日志 ──'), source.indexOf('// ── 星标消息 ──')), context);

  // Hidden modal: loadSystemLogs and addSystemLog update data and unread state without touching innerHTML.
  await context.loadSystemLogs();
  context.addSystemLog({ log_id: 'hidden_err', model: 'codex', status: 'error', has_error: true, error_text: 'hidden fail', started_at: 201 });
  assert.equal(htmlWrites, 0);
  assert.equal(context.systemLogs.length, 2);
  assert.equal(context.sysLogHasUnreadError, true);
  assert.equal(btnClasses.has('syslog-btn-flash'), true);
  assert.equal(rafQueue.size, 0);

  // Opening the modal immediately renders accumulated logs including the state_revoked badge.
  const loadPromise = context.openSystemLog();
  assert.equal(modalClasses.has('show'), true);
  assert.equal(htmlWrites, 1);
  assert.match(htmlValue, /hidden fail/);
  assert.match(htmlValue, /状态已撤回/);
  assert.equal(context.sysLogHasUnreadError, false);
  assert.equal(btnClasses.has('syslog-btn-flash'), false);

  await loadPromise;
  // Async load resolves while modal is still open -> schedules one rAF, not synchronous innerHTML yet.
  assert.equal(htmlWrites, 1);
  assert.equal(rafQueue.size, 1);
  const firstFrameCb = [...rafQueue.values()][0];
  rafQueue.clear();
  firstFrameCb();
  assert.equal(htmlWrites, 2);

  // Rapid updates while open coalesce into a single rAF render with all 5 items.
  for (let i = 1; i <= 5; i += 1) {
    context.addSystemLog({ log_id: `burst_${i}`, model: `burst_model_${i}`, status: 'success', has_error: false, started_at: 300 + i });
  }
  assert.equal(htmlWrites, 2);
  assert.equal(rafQueue.size, 1);
  const burstCb = [...rafQueue.values()][0];
  rafQueue.clear();
  burstCb();
  assert.equal(htmlWrites, 3);
  assert.match(sysLogCount.textContent, /^主私聊 · 共 6 条/);
  for (let i = 1; i <= 5; i += 1) {
    assert.match(htmlValue, new RegExp(`burst_model_${i}`));
  }

  // Closing cancels any pending rAF so nothing renders after close.
  context.addSystemLog({ log_id: 'pending_then_close', model: 'codex', status: 'success', has_error: false, started_at: 400 });
  assert.equal(rafQueue.size, 1);
  context.closeSystemLog();
  assert.equal(modalClasses.has('show'), false);
  assert.equal(rafQueue.size, 0);
  assert.equal(cancelledRafIds.length >= 1, true);
  assert.equal(htmlWrites, 3);
});

test('private & chatroom render carried hot-session memories, dedup stats, and new slot/miss labels', async () => {
  const sysLogList = { innerHTML: '' };
  const sysLogCount = { textContent: '' };
  let privCopied = '';
  const priv = {
    systemLogs: [],
    sysLogHasUnreadError: false,
    Date, Math, console,
    escHtml: s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
    api: async () => [],
    localStorage: { getItem: () => null, setItem: () => {} },
    $: id => ({ sysLogList, sysLogCount }[id] || null),
    document: { getElementById: () => null },
    navigator: { clipboard: { writeText: async txt => { privCopied = txt; } } },
    alert() {},
  };
  vm.createContext(priv);
  vm.runInContext(source.slice(source.indexOf('// ── 系统日志 ──'), source.indexOf('// ── 星标消息 ──')), priv);

  priv.addSystemLog({
    log_id: 'priv_carried_only',
    model: 'gemini-4-argon',
    status: 'success',
    started_at: 500,
    runtime_info: {
      provider: 'antigravity_cli',
      environment: {
        session_reuse: true,
        thread_turn: 3,
        deduped_slots: ['device_context', 'recalled_memories'],
        deduped_recalled_count: 2,
        backfilled_recalled_count: 1,
        prompt_saved_chars: 2100,
        carried_memories: [{ turn: 1, content: '人脑聊着天突然走神想到一碗馄饨' }],
      },
    },
  });
  priv.addSystemLog({
    log_id: 'priv_reconnect',
    model: 'codex',
    status: 'success',
    started_at: 600,
    runtime_info: { provider: 'codex_cli', environment: { session_reuse: false, thread_turn: 1, cache_miss_reason: 'session_reconnect' } },
  });
  priv.renderSystemLogList();

  assert.match(sysLogList.innerHTML, /🧠 沿用 1 条记忆/);
  assert.match(sysLogList.innerHTML, /♻️ 热会话沿用记忆（1 条，来自前序轮次）/);
  assert.match(sysLogList.innerHTML, /本轮跳过 2 条重复记忆，补位 1 条新记忆/);
  assert.match(sysLogList.innerHTML, /一碗馄饨/);
  assert.match(sysLogList.innerHTML, /已去重慢变块: 设备状态、重复记忆/);
  assert.match(sysLogList.innerHTML, /🔄 新建会话 \(断连重建\)/);

  const privTarget = priv.systemLogs.find(item => item.log_id === 'priv_carried_only');
  await priv.copySystemLogEntry(privTarget._id);
  assert.match(privCopied, /热会话沿用记忆:/);
  assert.match(privCopied, /\[第 #1 轮\] 人脑聊着天突然走神想到一碗馄饨/);

  const roomSource = fs.readFileSync(`${__dirname}/static/chatroom.js`, 'utf8');
  const crList = { innerHTML: '', querySelectorAll: () => [] };
  const crCount = {};
  let crCopied = '';
  const room = {
    crSystemLogs: [], crMsgDebugData: {}, crLogLoadVersion: 0, crSysLogHasUnreadError: false,
    currentRoom: { id: 'group' }, crName: () => 'Lumi',
    esc: s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
    Date, Math, console,
    document: { getElementById: id => ({ crSysLogList: crList, crSysLogCount: crCount })[id] },
    fetch: async () => ({ ok: true, json: async () => [] }),
    navigator: { clipboard: { writeText: async txt => { crCopied = txt; } } },
    toast() {},
  };
  vm.createContext(room);
  vm.runInContext(roomSource.slice(roomSource.indexOf('function crHandleDebug('), roomSource.indexOf('async function fetchChatroomModels()')), room);

  room.crAddSystemLog({
    log_id: 'cr_both',
    room_id: 'group',
    model: 'gemini-4-argon',
    status: 'success',
    started_at: 700,
    recalled_memories: [{ score: 0.72, type: 'connor', content: '主题卡雏形讨论' }],
    runtime_info: {
      provider: 'antigravity_cli',
      environment: {
        session_reuse: true,
        thread_turn: 4,
        deduped_slots: ['device_context', 'recalled_memories'],
        deduped_recalled_count: 1,
        carried_memories: [{ turn: 1, content: '抢五分钟赖床权' }, { turn: 2, content: '一碗馄饨' }],
      },
    },
  });
  room.crAddSystemLog({
    log_id: 'cr_state_revoked',
    room_id: 'group',
    model: 'codex',
    status: 'success',
    started_at: 800,
    runtime_info: { provider: 'codex_cli', environment: { session_reuse: false, thread_turn: 1, cache_miss_reason: 'state_revoked' } },
  });
  room.crRenderSystemLogList();

  assert.match(crList.innerHTML, /🧠 召回 1 条 · 沿用 2 条/);
  assert.match(crList.innerHTML, /♻️ 热会话沿用记忆（2 条，来自前序轮次）/);
  assert.match(crList.innerHTML, /本轮跳过 1 条重复记忆/);
  assert.match(crList.innerHTML, /已去重慢变块: 设备状态、重复记忆/);
  assert.match(crList.innerHTML, /🔄 新建会话 \(状态已撤回\)/);

  const crTarget = room.crSystemLogs.find(item => item.log_id === 'cr_both');
  await room.crCopySystemLogEntry(crTarget._id);
  assert.match(crCopied, /热会话沿用记忆:/);
  assert.match(crCopied, /\[第 #2 轮\] 一碗馄饨/);

  // 验证过滤/补位时清晰区分「召回候选 / 本次实际发送(含补位) / 前序轮次沿用」
  priv.addSystemLog({
    log_id: 'priv_sent_vs_cand',
    model: 'gemini-4-argon',
    status: 'success',
    started_at: 900,
    recalled_memories: [
      { score: 0.72, type: 'aion', content: '一碗馄饨' },
      { score: 0.65, type: 'aion', content: '心树笔记' },
    ],
    runtime_info: {
      provider: 'antigravity_cli',
      environment: {
        session_reuse: true,
        thread_turn: 2,
        deduped_recalled_count: 1,
        backfilled_recalled_count: 1,
        sent_recalled_memories: [
          { content: '心树笔记', backfilled: false },
          { content: '主题卡雏形', backfilled: true },
        ],
        carried_memories: [{ turn: 1, content: '一碗馄饨' }],
      },
    },
  });
  priv.renderSystemLogList();
  assert.match(sysLogList.innerHTML, /🧠 召回候选 \(2 条\)/);
  assert.match(sysLogList.innerHTML, /本次实际发送（含补位）/);
  assert.match(sysLogList.innerHTML, /主题卡雏形/);
  assert.match(sysLogList.innerHTML, /前序轮次沿用/);
  const privSentTarget = priv.systemLogs.find(item => item.log_id === 'priv_sent_vs_cand');
  await priv.copySystemLogEntry(privSentTarget._id);
  assert.match(privCopied, /召回候选记忆:/);
  assert.match(privCopied, /本次实际发送记忆\(含补位\):/);
  assert.match(privCopied, /\[补位\] 主题卡雏形/);

  // 若同一 log_id 冷重连后覆盖清零 carried_memories 等字段，不应再残留沿用记忆徽章
  priv.addSystemLog({
    log_id: 'priv_sent_vs_cand',
    model: 'gemini-4-argon',
    status: 'success',
    started_at: 900,
    recalled_memories: [{ score: 0.72, type: 'aion', content: '一碗馄饨' }],
    runtime_info: {
      provider: 'antigravity_cli',
      environment: {
        session_reuse: false,
        thread_turn: 1,
        cache_miss_reason: 'session_reconnect',
        deduped_slots: [],
        deduped_saved_chars: 0,
        deduped_recalled_count: 0,
        backfilled_recalled_count: 0,
        carried_memories: [],
        sent_recalled_memories: [{ content: '一碗馄饨', backfilled: false }],
      },
    },
  });
  priv.renderSystemLogList();
  const entryHtmlAfterCold = sysLogList.innerHTML.split('priv_sent_vs_cand')[0] || sysLogList.innerHTML;
  assert.match(entryHtmlAfterCold, /🔄 新建会话 \(断连重建\)/);
  assert.doesNotMatch(entryHtmlAfterCold, /本次实际发送（含补位）/);
});

test('private and room logs render and copy the final recall verdict', () => {
  const shared = fs.readFileSync(require('node:path').join(__dirname, 'static/recall-verdict.js'), 'utf8');
  const roomSource = fs.readFileSync(require('node:path').join(__dirname, 'static/chatroom.js'), 'utf8');
  const privatePage = page();
  const room = vm.createContext({console, esc: String});
  vm.runInContext(roomSource.slice(roomSource.indexOf('function crHandleDebug('), roomSource.indexOf('async function fetchChatroomModels()')), room);
  const verdict = {counts:{injected:1, session_deduped:1, rewoken:1, cap_cut:2}, backfilled_count:1,
    entries:[{id:'one',final_state:'rewoken',score:.71234,reason:'隔了多轮，再次送入',preview:'<b>记忆卡</b>'}]};
  for (const [ctx, render, copy] of [
    [privatePage, '_buildSystemLogDetailHtml', '_formatSystemLogForCopy'],
    [room, 'crBuildSystemLogDetailHtml', 'crFormatSystemLogForCopy'],
  ]) {
    vm.runInContext(shared, ctx);
    const html = ctx[render]({recall_verdict:verdict});
    const text = ctx[copy]({recall_verdict:verdict});
    for (const output of [html,text]) {
      assert.match(output, /本轮召回详情.*送入 2 条 · 跳过重复 1 条 · 补位 1 条 · 再次提醒 1 条 · 落选 2 条/);
      assert.match(output, /0\.7123.*隔了多轮，再次送入/);
    }
    assert.match(html, /&lt;b&gt;记忆卡&lt;\/b&gt;/);
    assert.match(text, /<b>记忆卡<\/b>/);
    assert.doesNotMatch(ctx[copy]({}), /本轮召回详情/);
  }
});

test('private, room, and archive logs display kiro_credits when tokens are absent or present', async () => {
  const roomSource = fs.readFileSync(require('node:path').join(__dirname, 'static/chatroom.js'), 'utf8');
  const archiveSource = fs.readFileSync(require('node:path').join(__dirname, 'static/syslog-archive.js'), 'utf8');
  const privatePage = page();
  const room = vm.createContext({ console, esc: String });
  vm.runInContext(roomSource.slice(roomSource.indexOf('function crHandleDebug('), roomSource.indexOf('async function fetchChatroomModels()')), room);

  const creditsOnly = { runtime_info: { environment: { kiro_credits: 0.196626885 } } };
  const withTokens = {
    usage: { prompt_tokens: 80, completion_tokens: 20, total_tokens: 100, raw: { input_tokens: 80, output_tokens: 20, total_tokens: 100 } },
    runtime_info: { environment: { kiro_credits: 0.25 } },
  };
  for (const [ctx, renderTok, copy] of [
    [privatePage, '_buildTokenHtml', '_formatSystemLogForCopy'],
    [room, 'crBuildTokenHtml', 'crFormatSystemLogForCopy'],
  ]) {
    const onlyHtml = ctx[renderTok](null, creditsOnly);
    assert.match(onlyHtml, /💳.*积分.*0\.197/);
    assert.doesNotMatch(onlyHtml, /token 无数据/);
    assert.match(ctx[copy](creditsOnly), /Kiro 积分: 0\.197/);

    const bothHtml = ctx[renderTok](withTokens.usage, withTokens);
    assert.match(bothHtml, /输入.*80.*💳.*积分.*0\.25/);
    assert.doesNotMatch(ctx[renderTok](null, {}), /积分/);
  }

  const makeClassList = () => {
    const set = new Set();
    return { add: c => set.add(c), remove: c => set.delete(c), toggle: () => false, contains: c => set.has(c) };
  };
  const elements = {
    sysLogModeTabs: { querySelectorAll: () => [] },
    sysLogCachePane: { classList: makeClassList(), style: {} },
    sysLogArchivePane: { classList: makeClassList(), style: {}, innerHTML: '', addEventListener() {} },
    sysLogCacheActions: { classList: makeClassList(), style: {} },
    sysLogArchiveActions: { classList: makeClassList(), style: {} },
  };
  const arcCtx = {
    console, Date, Math, URLSearchParams, Set, WeakSet,
    document: { getElementById: id => elements[id] || null },
    fetch: async (url) => {
      if (url.startsWith('/api/system-logs/archive/filters')) {
        return { ok: true, json: async () => ({ meta: {} }) };
      }
      return {
        ok: true,
        json: async () => ({
          items: [
            { log_id: 'kiro_only', started_at: 1794310406.5, scope: 'private', model: 'claude-opus-5.5', status: 'success', kiro_credits: 0.1966 },
            { log_id: 'kiro_both', started_at: 1794310407.5, scope: 'private', model: 'claude-opus-5.5', status: 'success', usage: { total_tokens: 100 }, kiro_credits: 0.25 },
          ],
          total: 2, page: 1, page_size: 20,
        }),
      };
    },
  };
  vm.createContext(arcCtx);
  vm.runInContext(archiveSource, arcCtx);
  await arcCtx.SysLogArchive.loadArchivePage('private', 1);
  assert.match(elements.sysLogArchivePane.innerHTML, /💳 0\.197 积分/);
  assert.match(elements.sysLogArchivePane.innerHTML, /🔤 100 tok · 💳 0\.25 积分/);
});

test('302.AI 分开显示预估费用、读写和未知值', () => {
  const { anthropicUsage } = require('./static/syslog-filter.js');
  assert.match(anthropicUsage({}), /预估 未知/);
  const detail = anthropicUsage({estimated_usd: 0.0003791, cache_creation_input_tokens: 20, cache_write_5m: 10, cache_write_1h: 10, cache_hit_pct: 50,
    cache_read_input_tokens: 30}, true);
  assert.match(detail, /0[.]0003791/);
  assert.match(detail, /写入 20 · 读取 30/);
  assert.match(detail, /5 分钟写入 10 · 1 小时写入 10 · 命中率 50%/);
  assert.match(detail, /推理 未知/);
});
