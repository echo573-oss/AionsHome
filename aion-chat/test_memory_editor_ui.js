// Behavioral checks without launching a browser. Mobile/theme geometry is checked in the real page.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname,'static/memory-library.js'),'utf8');
function load(context, start, end) {
  vm.runInContext(source.slice(source.indexOf(start),source.indexOf(end,source.indexOf(start))),context);
}
test('page jump requests only the chosen page and rejects invalid input', () => {
  const input={value:'107',blur(){}}, list={scrollTop:300};
  const state={page:1,total:2140,limit:20};
  const requests=[], messages=[];
  const ctx=vm.createContext({state,el:id=>id==='pageInput'?input:list,
    loadList:()=>requests.push({page:state.page,limit:state.limit}),notify:text=>messages.push(text)});
  load(ctx,'  function jumpToPage()', '  async function loadList(');
  ctx.jumpToPage();
  assert.deepEqual(requests,[{page:107,limit:20}]);
  assert.equal(list.scrollTop,0);
  ctx.jumpToPage(); // Already on the requested page.
  for(const value of ['', '0', '108', '1.5', 'oops']) { input.value=value; ctx.jumpToPage(); }
  assert.equal(requests.length,1);
  assert.equal(messages.length,5);
});
test('changing stores ignores a late previous response', async () => {
  const pending = [], nodes = new Map();
  const state = {store:'main',view:'memories',filter:'all',page:1,limit:20};
  const ctx = vm.createContext({state,listRequest:0,searchTimer:null,innerWidth:390,URLSearchParams,
    el:id=>{ if(!nodes.has(id)) nodes.set(id,{value:'',innerHTML:'',setAttribute(){}}); return nodes.get(id); },
    base:()=>'/api/memory-library/'+state.store,request:(method,url)=>new Promise(resolve=>pending.push({url,resolve})),
    clearTimeout(){},renderControls(){},restoreSnapshot:()=>false,saveSnapshot(){},renderList(){},closeDetail(){},status(){}});
  load(ctx,'  async function loadList(', '  function closeDetail()');
  const old = ctx.loadList(); state.store='chatroom'; const next = ctx.loadList();
  pending[1].resolve({items:[{id:'companion'}],total:1,page:1}); await next;
  pending[0].resolve({items:[{id:'main'}],total:50,page:1}); await old;
  assert.equal(state.items[0].id,'companion');
  assert.equal(state.total,1);
  assert.ok(pending[1].url.startsWith('/api/memory-library/chatroom'));
});
test('a pending save cannot be submitted twice and a failure keeps the draft', async () => {
  const save={textContent:'保存'}, close={}, error={textContent:''}, draft={value:'还没保存的记忆'};
  const nodes={closeDialog:close,dialogError:error,dialog:{querySelectorAll:()=>[save,close]},editText:draft};
  const ctx=vm.createContext({dialogBusy:false,el:id=>nodes[id]});
  load(ctx,'  async function submitDialog(', '  const cancelSave');
  let reject, writes=0;
  const pending=ctx.submitDialog(save,()=>{writes++;return new Promise((_,r)=>reject=r);});
  await ctx.submitDialog(save,()=>{writes++;});
  assert.equal(writes,1); assert.equal(save.disabled,true);
  reject(new Error('连接中断')); await pending;
  assert.equal(error.textContent,'连接中断'); assert.equal(draft.value,'还没保存的记忆');
  assert.equal(ctx.dialogBusy,false); assert.equal(save.disabled,false);
});
test('cancelling a dirty editor respects the discard decision', () => {
  let closed=0, discard=false;
  const ctx=vm.createContext({dialogBusy:false,initialDraft:'before',dialogRequest:1,
    draftValues:()=> 'after',confirm:()=>discard,el:()=>({close(){closed++;}})});
  load(ctx,'  function dismissDialog()', '  async function submitDialog(');
  ctx.dismissDialog(); assert.equal(closed,0);
  discard=true; ctx.dismissDialog(); assert.equal(closed,1);
});
test('library supersede manual search renders matching results and ignores stale responses (AH-20261125-09)', async () => {
  const nodes = new Map();
  const el = id => {
    if (!nodes.has(id)) nodes.set(id, { innerHTML: '', value: '', textContent: '', open: false, close() { this.open = false; }, showModal() { this.open = true; } });
    return nodes.get(id);
  };
  const pending = [];
  const ctx = vm.createContext({
    state: { store: 'main' },
    el,
    esc: s => String(s ?? ''),
    day: () => '2026-11-25',
    kindLabel: () => '长期重要',
    base: () => '/api/memory-library/main',
    endpoint: id => `/api/memory-library/main/${id}`,
    dismissDialog() {},
    submitDialog(_, fn) { return fn(); },
    dialogRequest: 0,
    request: (method, url) => new Promise((resolve, reject) => pending.push({ method, url, resolve, reject })),
  });
  ctx.modal = () => { el('dialog').open = true; return ++ctx.dialogRequest; };
  load(ctx, '  async function openSupersede', '  function navigate');

  const openPromise = ctx.openSupersede('new-1');
  assert.equal(pending.length, 1);
  pending[0].resolve({ item: { id: 'new-1', content: '新记忆' }, candidates: [] });
  await openPromise;
  assert.equal(ctx.dialogRequest, 2);

  // Manual search should render server result instead of dropping on ticket !== dialogRequest.
  el('supersedeSearchInput').value = '旧护照';
  ctx.el('supersedeSearchBtn').onclick();
  assert.equal(pending.length, 2);
  assert.ok(pending[1].url.includes('q=%E6%97%A7%E6%8A%A4%E7%85%A7'));

  // Trigger a second search before first settles; also let first fail or resolve late.
  el('supersedeSearchInput').value = '新护照';
  ctx.el('supersedeSearchBtn').onclick();
  assert.equal(pending.length, 3);

  pending[2].resolve({ items: [{ id: 'latest-match', content: '最新匹配结果', archive_state: 'active' }] });
  await new Promise(r => setImmediate(r));
  assert.ok(el('supersedeList').innerHTML.includes('最新匹配结果'));

  pending[1].reject(new Error('旧查询超时'));
  await new Promise(r => setImmediate(r));
  assert.ok(el('supersedeList').innerHTML.includes('最新匹配结果'));
  assert.equal(el('dialogError').textContent, '');
});

test('library detail renders unresolved supersede warning when target deleted (AH-20261125-03)', () => {
  const nodes = new Map();
  const el = id => {
    if (!nodes.has(id)) nodes.set(id, { innerHTML: '', textContent: '' });
    return nodes.get(id);
  };
  const ctx = vm.createContext({
    state: {
      store: 'main',
      pane: 'source',
      detail: {
        item: { id: 'old-1', content: '旧喜好', archive_state: 'cold', superseded_by: '__deleted__', created_at: 1700000000 },
        related: [],
        originals: [],
        is_superseded: true,
        supersede_status: 'deleted',
        superseded_by_item: null,
        supersedes: [],
      },
    },
    names: { main: '主记忆库' },
    el,
    esc: s => String(s ?? ''),
    periodLabel: () => '原子记忆',
    stamp: () => '2026-11-25',
    kindLabel: () => '日常',
    keywords: () => '',
    day: () => '2026-11-25',
  });
  load(ctx, '  function renderDetail()', '  async function loadSources');
  ctx.renderDetail();
  const html = el('detailBody').innerHTML;
  assert.ok(html.includes('已过期 · 已被新记忆替代'));
  assert.ok(html.includes('未找到当前有效的最新替代记忆'));
  assert.ok(!html.includes('data-supersede='));

  // Defensive guard: even if superseded_by_item unexpectedly arrives as cold/superseded, do not render it as latest.
  ctx.state.detail.superseded_by_item = { id: 'cold-mid', content: '冷中间卡', archive_state: 'cold', superseded_by: 'real-new', created_at: 1700000001 };
  ctx.renderDetail();
  const coldGuardedHtml = el('detailBody').innerHTML;
  assert.ok(!coldGuardedHtml.includes('冷中间卡'));
  assert.ok(coldGuardedHtml.includes('未找到当前有效的最新替代记忆'));
});

test('chatroom entry opens the shared manager and retains the current room', () => {
  const chat = fs.readFileSync(path.join(__dirname,'static/chatroom.js'),'utf8');
  let destination;
  const parent = {openSubPage:url=>destination=url};
  const ctx=vm.createContext({URLSearchParams,encodeURIComponent,currentRoom:{id:'selected-room'},
    location:{pathname:'/chatroom',search:''},window:{parent},closeSidebar(){}});
  vm.runInContext(chat.slice(chat.indexOf('function openMemory()'),chat.indexOf('function closeMemory()')),ctx);
  ctx.openMemory();
  const url=new URL(destination,'http://local.test');
  assert.equal(url.pathname,'/memory');
  assert.equal(url.searchParams.get('store'),'chatroom');
  assert.equal(url.searchParams.get('return'),'/chatroom?room=selected-room');
});
