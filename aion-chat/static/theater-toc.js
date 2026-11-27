(() => {
  const byId = id => document.getElementById(`theaterToc${id}`);
  const dialog = byId('Dialog');
  if (!dialog || !window.WindowTocUI) return;
  const open = byId('Open');
  // 菜单始终是操作组最右一项，避免窄屏下弹层因额外按钮左移而被裁掉。
  document.getElementById('studioMenu')?.before(open);
  const directory = byId('Directory');
  const replay = byId('Replay');
  const rows = byId('ReplayRows');
  const status = byId('ReplayStatus');
  const back = byId('Back');
  const older = byId('Older');
  const newer = byId('Newer');
  let replaySeq = 0;
  let beforeId = null;
  let afterId = null;
  let sceneTitle = '';

  function showDirectory() {
    replaySeq++;
    directory.hidden = false;
    replay.hidden = true;
    back.hidden = true;
    rows.replaceChildren();
    byId('Heading').textContent = '摘要';
    byId('Hint').textContent = '';
  }

  async function showReplay(msgId, originId) {
    if (!dialog.open || !msgId || currentConvId !== originId) return;
    const seq = ++replaySeq;
    directory.hidden = true;
    replay.hidden = false;
    back.hidden = false;
    byId('Heading').textContent = sceneTitle || '剧情原话';
    rows.replaceChildren();
    older.disabled = newer.disabled = true;
    status.textContent = '读取原话…';
    try {
      const data = await api('GET', `/api/theater/conversations/${encodeURIComponent(originId)}/replay/${encodeURIComponent(msgId)}`);
      if (seq !== replaySeq || currentConvId !== originId || !dialog.open) return;
      beforeId = data.older_target;
      afterId = data.newer_target;
      older.disabled = !beforeId;
      newer.disabled = !afterId;
      let target;
      for (const message of data.messages) {
        const item = document.createElement('article');
        const who = document.createElement('strong');
        who.textContent = message.role === 'user' ? '玩家' : '角色';
        const body = document.createElement('p');
        body.textContent = message.content || '（这条消息没有文字）';
        item.append(who, body);
        rows.append(item);
        if (message.id === msgId) {
          target = item;
          item.tabIndex = -1;
          item.classList.add('is-target');
          item.setAttribute('aria-label', '定位到的原话');
        }
      }
      status.textContent = '已定位到原话 · 只读';
      target?.focus({ preventScroll: true });
      if (target) rows.scrollTop = target.offsetTop;
    } catch (_) {
      if (seq === replaySeq && dialog.open) status.textContent = '原话未能载入，可返回摘要再试。';
    }
  }

  const toc = window.WindowTocUI.mount({
    scopeType: 'theater',
    nativeModalHost: dialog,
    tocBodyEl: byId('Body'),
    getContextLimit: () => 12,
    notify: message => { byId('Hint').textContent = message; },
    onJump(msgId, chapter, originId) {
      sceneTitle = chapter?.title || '';
      return showReplay(msgId, originId);
    },
  });

  open.addEventListener('click', () => {
    if (!currentConvId) return;
    showDirectory();
    dialog.showModal();
    toc.setScope(currentConvId);
  });
  byId('Close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => {
    showDirectory();
    toc.setScope('');
  });
  back.addEventListener('click', () => {
    showDirectory();
    byId('Close').focus();
  });
  older.addEventListener('click', () => showReplay(beforeId, currentConvId));
  newer.addEventListener('click', () => showReplay(afterId, currentConvId));
  window.TheaterToc = {
    sync() {
      open.disabled = !currentConvId;
      if (dialog.open && toc.scopeId !== currentConvId) dialog.close();
    },
    onWsEvent(msg) {
      if (dialog.open) toc.onWsEvent(msg);
    },
  };
  window.TheaterToc.sync();
})();
