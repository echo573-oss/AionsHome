const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
const source=fs.readFileSync(require('node:path').join(__dirname,'static/theater-export.js'),'utf8');

test('native exports use distinct filenames and the authenticated same-origin download bridge',async()=>{
  const saved=[];let now=1000;
  const frame={AionImageSaver:{},AionRepairFiles:{supportsTheaterExport:()=>true,save:(...args)=>saved.push(args)}};
  const window={parent:frame,top:frame};
  const context=vm.createContext({window,URL,location:{href:'https://home.test/theater'},showToast(){},Date:{now:()=>now++}});
  vm.runInContext(source+';globalThis.exporter=TheaterExport',context);
  await context.exporter.download('tc_123','月下故事','docx',false);
  await context.exporter.download('tc_123','月下故事','docx',true);
  assert.notEqual(saved[0][1],saved[1][1],'Android must not reuse an existing download destination');
  assert.match(saved[0][1],/^月下故事.*\.docx$/);
  assert.equal(new URL(saved[0][0]).origin,'https://home.test');
  assert.equal(new URL(saved[1][0]).searchParams.get('include_drafts'),'true');
});

test('chat export downloads via browser fetch with SillyTavern params and supports native bridge',async()=>{
  const fetched=[], clicked=[], toasts=[];
  const fakeLink={href:'',download:'',click(){clicked.push(this.download);},remove(){}};
  const context=vm.createContext({
    window:{parent:null,top:null},
    document:{
      querySelector:()=>null,
      addEventListener(){},
      createElement:()=>fakeLink,
      body:{append(){}},
    },
    URL:Object.assign(URL,{
      createObjectURL:()=> 'blob:chat-export',
      revokeObjectURL(){},
    }),
    location:{href:'https://home.test/theater'},
    showToast:msg=>toasts.push(msg),
    fetch:async url=>{
      fetched.push(url);
      return {
        ok:true,
        headers:{get:name=>name.toLowerCase()==='content-disposition' ? "attachment; filename*=UTF-8''Raymond%20-%20%E6%99%9A%E5%AE%B4.jsonl" : ''},
        blob:async()=>({size:42}),
      };
    },
    Date,
    setTimeout(){},
  });
  context.window.parent=context.window;
  context.window.top=context.window;
  vm.runInContext(source+';globalThis.exporter=TheaterExport',context);

  await context.exporter.downloadChat('tc_99','晚宴',{
    format:'jsonl',
    characterName:'Raymond',
    userName:'小知',
    includeSwipes:true,
    includeReasoning:false,
  });

  const reqUrl=new URL(fetched[0]);
  assert.equal(reqUrl.pathname,'/api/theater/conversations/tc_99/export');
  assert.equal(reqUrl.searchParams.get('format'),'jsonl');
  assert.equal(reqUrl.searchParams.get('character_name'),'Raymond');
  assert.equal(reqUrl.searchParams.get('user_name'),'小知');
  assert.equal(reqUrl.searchParams.get('include_swipes'),'true');
  assert.equal(reqUrl.searchParams.get('include_reasoning'),'false');
  assert.equal(clicked[0],'Raymond - 晚宴.jsonl');
  assert.match(toasts[0],/对话已导出/);

  const saved=[];
  const nativeWin={
    parent:null,top:null,
    AionImageSaver:{},
    AionRepairFiles:{supportsTheaterChatExport:()=>true,save:(...args)=>saved.push(args)},
  };
  nativeWin.parent=nativeWin;nativeWin.top=nativeWin;
  const nativeCtx=vm.createContext({window:nativeWin,URL,location:{href:'https://home.test/theater'},showToast(){},Date:{now:()=>1234}});
  vm.runInContext(source+';globalThis.exporter=TheaterExport',nativeCtx);
  await nativeCtx.exporter.downloadChat('tc_99','晚宴',{format:'jsonl',characterName:'Raymond'});
  assert.equal(new URL(saved[0][0]).pathname,'/api/theater/conversations/tc_99/export');
  assert.match(saved[0][1],/^晚宴-1234\.jsonl$/);

  const oldAppWin={parent:null,top:null,AionImageSaver:{},AionRepairFiles:{supportsTheaterExport:()=>true}};
  oldAppWin.parent=oldAppWin;oldAppWin.top=oldAppWin;
  const oldAppCtx=vm.createContext({window:oldAppWin,URL,location:{href:'https://home.test/theater'},showToast(){},Date});
  vm.runInContext(source+';globalThis.exporter=TheaterExport',oldAppCtx);
  await assert.rejects(
    ()=>oldAppCtx.exporter.downloadChat('tc_99','晚宴',{format:'jsonl'}),
    /暂不支持导出对话文件/,
  );
});
