/* 针脚信笺仅改变私聊外观，选项只保存在当前设备。 */
(() => {
  const doc=document, body=doc.body, $=s=>doc.querySelector(s);
  const key='aion.private.letter.v1';
  const fields=[
    ['size','正文字号',17,13,25,1,'px'],['tracking','字间距',0.3,0,2,.1,'px'],
    ['leading','行距',1.65,1.25,2.2,.05,''],['para','段落间距',7,0,20,1,'px'],
    ['turn','消息间距',17,5,36,1,'px'],['ai','岚的消息宽度',98,65,100,1,'%'],
    ['user','我的消息宽度',90,55,100,1,'%'],['aside','心里话字号',15,12,21,1,'px'],
    ['whisper','心里话间距',2,0,12,1,'px'],['red','朱红线头高度',20,10,32,1,'px'],
    ['green','墨绿线头高度',20,10,32,1,'px'],['rx','红线水平偏移',0,-6,6,1,'px'],
    ['gx','绿线水平偏移',0,-6,6,1,'px'],['ry','红线垂直偏移',0,-6,6,1,'px'],
    ['gy','绿线垂直偏移',0,-6,6,1,'px'],['cloud','浮云宽度',21,13,34,1,'px'],
    ['brightness','纸面亮度',100,82,116,1,'%'],['warm','纸面暖度',4,0,25,1,'%'],['light','斜光强度',.4,0,1,.05,'']
  ];
  let saved={}; try {saved=JSON.parse(localStorage.getItem(key))||{};} catch {}
  const select=$('#letterStyle'), tune=$('#letterTune'), more=$('.letter-more');
  select.value=saved.theme==='paper'?'paper':'classic';
  const menu=doc.createElement('div'); menu.id='letterMenu';menu.hidden=true;more.after(menu);
  const panel=doc.createElement('section');panel.id='letterPanel';panel.hidden=true;panel.setAttribute('aria-label','信笺排版');body.append(panel);
  const button=(parent,label,fn)=>{const b=doc.createElement('button');b.type='button';b.textContent=label;b.onclick=fn;parent.append(b);return b;};
  function close(){menu.hidden=true;more.setAttribute('aria-expanded','false');}
  function save(){try{localStorage.setItem(key,JSON.stringify(saved));}catch{window.showToast?.('当前浏览器无法保存主题');}}
  function mode(){body.classList.toggle('letter',select.value==='paper');tune.hidden=!body.classList.contains('letter');close();panel.hidden=true;doc.querySelectorAll('.letter-reason').forEach(n=>n.remove());doc.querySelectorAll('.msg-reasoning-btn[aria-expanded]').forEach(n=>n.setAttribute('aria-expanded','false'));}
  select.onchange=()=>{saved.theme=select.value;save();mode();};
  function apply(values){for(const [id,,def,min,max,,unit] of fields){const v=values?.[id];const num=Number.isFinite(v)?Math.max(min,Math.min(max,v)):def;body.style.setProperty('--lt-'+id,num+unit);const input=panel.querySelector('#lt-'+id);input.value=num;input.parentElement.lastChild.textContent=num+unit;}}
  const heading=doc.createElement('header');heading.textContent='信笺排版';panel.append(heading);
  button(heading,'关闭',()=>{apply(saved.values);panel.hidden=true;});
  const list=doc.createElement('div');list.className='letter-fields';panel.append(list);
  for(const [id,name,,min,max,step,unit] of fields){const label=doc.createElement('label'),input=doc.createElement('input'),out=doc.createElement('output');input.id='lt-'+id;input.type='range';Object.assign(input,{min,max,step});label.append(name,input,out);list.append(label);input.oninput=()=>{body.style.setProperty('--lt-'+id,input.value+unit);out.textContent=input.value+unit;};}
  const foot=doc.createElement('footer');panel.append(foot);
  button(foot,'恢复默认',()=>apply({}));button(foot,'保存',()=>{saved.values=Object.fromEntries(fields.map(([id])=>[id,Number($('#lt-'+id).value)]));save();panel.hidden=true;});
  tune.onclick=()=>{$('#configPopup').classList.remove('show');panel.hidden=false;};
  for(const [label,sel] of [['会话列表','#sidebarToggle'],['会话改名','#chatTitle'],['自动朗读','#ttsToggle'],['账号额度','[data-chat-quota]'],['聊天设置','.config-btn'],['信笺排版','#letterTune']]){
    const b=button(menu,label,e=>{e.stopPropagation();close();$(sel).click();});if(sel==='#ttsToggle')b.id='letterRead';
  }
  more.onclick=e=>{e.stopPropagation();menu.hidden=!menu.hidden;more.setAttribute('aria-expanded',String(!menu.hidden));$('#letterRead').textContent='自动朗读　'+($('#ttsToggle').checked?'开':'关');};
  doc.addEventListener('click',e=>{if(!menu.contains(e.target)&&e.target!==more)close();
    if(!body.classList.contains('letter'))return;
    const avatar=e.target.closest('.private-message-header .msg-avatar');if(avatar)avatar.closest('.private-message-unit').classList.toggle('letter-info');
  });
  doc.addEventListener('keydown',e=>{if(e.key==='Escape'){close();if(!panel.hidden){apply(saved.values);panel.hidden=true;}}});
  window.LetterTheme={
    reasoning(trigger,text){if(!body.classList.contains('letter')||!trigger)return false;
      const header=trigger.closest('.private-message-header'),old=header.nextElementSibling;
      if(old?.classList.contains('letter-reason')){old.remove();trigger.setAttribute('aria-expanded','false');}
      else{const note=doc.createElement('aside');note.className='letter-reason';note.textContent=text;header.after(note);trigger.setAttribute('aria-expanded','true');}return true;},
    bindAudio(el,audio){if(!body.classList.contains('letter'))return;
      const wave=el.querySelector('.vb-waves');if(!wave)return;
      const pos=Number(el.dataset.letterPosition)||0;
      audio.onloadedmetadata=()=>{if(pos && pos<audio.duration)audio.currentTime=pos;};
      audio.ontimeupdate=()=>{if(audio.duration>0){el.dataset.letterPosition=String(audio.currentTime);wave.style.setProperty('--played',(audio.currentTime/audio.duration*100)+'%');}};
      wave.onpointerdown=e=>{if(!el.classList.contains('playing'))return;const start=e.clientX;
        wave.setPointerCapture(e.pointerId);wave.onpointermove=evt=>{if(Math.abs(evt.clientX-start)>3 && audio.duration>0){const r=wave.getBoundingClientRect();audio.currentTime=audio.duration*Math.max(0,Math.min(1,(evt.clientX-r.left)/r.width));wave.onclick=click=>{click.stopPropagation();wave.onclick=null;};}};
        wave.onpointerup=wave.onpointercancel=()=>{wave.onpointermove=null;};};}
  };
  apply(saved.values);mode();
})();
