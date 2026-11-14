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
