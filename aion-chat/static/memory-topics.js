/* 按主题记忆整理视图：共享底座，独立分栏与弹窗，不污染原记忆详情逻辑。 */
(() => {
  const TOPIC_BASE = '/api/memory-topics';

  function createTopicsView(host) {
    const {
      el, esc, request, notify, modal, dismissDialog, submitDialog,
      day, getStore, getFilter, isDialogTicketActive, isMobile, openDrawer, openMemoryDetail,
      onTopicsReloaded,
    } = host;

    const local = {
      topicsReq: 0,
      detailReq: 0,
      scanReq: 0,
      previewReq: 0,
      modalSeq: 0,
      lastHostTicket: null,
      topics: [],
      selectedId: null,
      detail: null,
      inboxPicked: new Set(),
      scanPicked: new Set(),
      lastScan: null,
    };

    function openTopicModal(title, body, actions) {
      ++local.scanReq;
      ++local.previewReq;
      ++local.modalSeq;
      const ticket = modal(title, body, actions);
      local.lastHostTicket = ticket;
      return { hostTicket: ticket, modalSeq: local.modalSeq };
    }

    function isModalCurrent(handle) {
      if (!handle) return false;
      const dlg = el('dialog');
      if (!dlg || !dlg.open) return false;
      if (handle.modalSeq !== local.modalSeq) return false;
      if (typeof isDialogTicketActive === 'function') {
        return Boolean(isDialogTicketActive(handle.hostTicket));
      }
      return handle.hostTicket === local.lastHostTicket;
    }

    function cancelPending() {
      ++local.topicsReq;
      ++local.detailReq;
    }

    const modeLabel = mode => (mode === 'thought' ? '思想话题' : '收集活卡');
    const scopeLabel = s => ({
      shared_per_store: '双库共用（各记各的）',
      main: '仅主记忆库',
      chatroom: '仅第二记忆库',
      personal: '个人跨库专题',
    }[s] || s);

    async function loadList(preferredTopicId = null) {
      const store = getStore();
      const modeFilter = getFilter();
      const serial = ++local.topicsReq;
      el('list').setAttribute('aria-busy', 'true');
      el('list').innerHTML = '<div class="empty">正在读取主题…</div>';
      try {
        const q = new URLSearchParams({ store });
        if (modeFilter === 'collection' || modeFilter === 'thought') q.set('mode', modeFilter);
        const res = await request('GET', `${TOPIC_BASE}?${q}`);
        if (serial !== local.topicsReq || getStore() !== store) return;
        local.topics = (res.items || []).filter(t => t.enabled);
        renderTopicList();
        const preferredMatch = preferredTopicId && local.topics.some(t => t.id === preferredTopicId) ? preferredTopicId : null;
        const targetId = preferredMatch
          || (local.selectedId && local.topics.some(t => t.id === local.selectedId) ? local.selectedId : null)
          || (!isMobile() && local.topics.length ? local.topics[0].id : null);
        if (targetId) {
          await openTopicDetail(targetId, { passive: !preferredMatch });
        } else {
          local.selectedId = null;
          local.detail = null;
          el('detailBody').innerHTML = '<p class="note">选择一个主题查看已合并活卡、待整理碎片，或点右上「新建主题」。</p>';
        }
        onTopicsReloaded?.(local.topics);
      } catch (e) {
        if (serial !== local.topicsReq) return;
        el('count').textContent = '读取失败';
        el('list').innerHTML = `<div class="empty">${esc(e.message)}<br><button class="secondary" data-topic-retry>重新加载</button></div>`;
      } finally {
        if (serial === local.topicsReq) el('list').setAttribute('aria-busy', 'false');
      }
    }

    function renderTopicList() {
      el('count').textContent = `${local.topics.length} 个主题`;
      const toolbar = `<div class="topic-toolbar"><p class="note">按主题折叠归纳，保留原记忆时间线</p><button class="primary" id="newTopicBtn">+ 新建主题</button></div>`;
      if (!local.topics.length) {
        el('list').innerHTML = toolbar + '<div class="empty">还没有启用中的主题<br><small>点右上「+ 新建主题」，比如「一起读过的书」「吵架怎么哄」</small></div>';
        bindListActions();
        return;
      }
      el('list').innerHTML = toolbar + local.topics.map(t => `
        <button class="topic-item ${t.id === local.selectedId ? 'selected' : ''}" data-topic-id="${esc(t.id)}">
          <div class="topic-head">
            <strong>${esc(t.name)}</strong>
            <span class="pill ${t.mode === 'thought' ? '' : 'green'}">${modeLabel(t.mode)}</span>
            <span class="pill gray">${esc(scopeLabel(t.scope_mode))}</span>
          </div>
          ${t.description ? `<p class="bodytext">${esc(t.description)}</p>` : ''}
          <div class="topic-stats">
            <span>活卡 ${t.card_count || 0} 卷</span>
            <span>已折叠 ${t.member_count || 0} 条</span>
            ${(t.inbox_count || 0) ? `<span class="topic-badge-warn">待整理 ${t.inbox_count} 条</span>` : ''}
          </div>
        </button>`).join('');
      bindListActions();
    }

    function bindListActions() {
      const btn = el('newTopicBtn');
      if (btn) btn.onclick = () => openTopicEditor(null);
      el('list').querySelectorAll('[data-topic-id]').forEach(node => {
        node.onclick = () => openTopicDetail(node.dataset.topicId, { passive: false });
      });
      const retry = el('list').querySelector('[data-topic-retry]');
      if (retry) retry.onclick = () => loadList();
    }

    async function openTopicDetail(topicId, { passive = false } = {}) {
      const store = getStore();
      const serial = ++local.detailReq;
      local.selectedId = topicId;
      local.inboxPicked = new Set();
      renderTopicList();
      if (!passive || !isMobile()) openDrawer(!passive);
      el('detailTitle').textContent = '主题整理详情';
      el('detailBody').innerHTML = '<p class="note">正在读取主题详情…</p>';
      el('edit').disabled = el('delete').disabled = true;
      try {
        const detail = await request('GET', `${TOPIC_BASE}/${encodeURIComponent(topicId)}/detail?store=${encodeURIComponent(store)}`);
        if (serial !== local.detailReq || getStore() !== store) return;
        local.detail = detail;
        renderTopicDetail();
      } catch (e) {
        if (serial === local.detailReq) el('detailBody').innerHTML = `<p class="dialog-error">${esc(e.message)}</p>`;
      }
    }

    function renderTopicDetail() {
      const detail = local.detail;
      if (!detail) return;
      const { topic, cards = [], inbox = [] } = detail;
      const inboxHtml = inbox.length
        ? inbox.map(it => `
            <label class="topic-inbox-item">
              <input type="checkbox" data-inbox-id="${esc(it.link_id)}" ${local.inboxPicked.has(it.link_id) ? 'checked' : ''}>
              <div>
                <div>${esc(it.content)}</div>
                <small class="note">${(it.keywords || []).map(esc).join(' · ') || '日历压缩顺手分流'}</small>
              </div>
            </label>`).join('')
        : '<p class="note">当前没有待整理的日历分流碎片。</p>';

      const cardsHtml = cards.length
        ? cards.map(c => {
            const members = c.members || [];
            const membersHtml = members.length
              ? `<details class="topic-members-details"><summary>查看已折叠的原记忆（${members.length} 条）</summary>
                  ${members.map(m => `
                    <button class="topic-member-row" data-jump-mem="${esc(m.memory_id)}">
                      <small>${esc(day(m.occurred_ts))} · ${m.is_calendar ? '日历摘录（只读保留原文）' : '单卡（已折叠）'}${m.source_status !== 'valid' ? ' · 原记录已变化' : ''}</small>
                      <span>${esc(m.content)}</span>
                    </button>`).join('')}
                </details>`
              : '';
            return `
              <div class="topic-card-box">
                <header>
                  <div><strong>${esc(c.title)}</strong> <span class="pill gray">第 ${c.volume_index} 卷</span></div>
                  <button class="secondary" data-undo-card="${esc(c.id)}">↩ 撤销归拢</button>
                </header>
                <div class="topic-card-summary">${esc(c.summary)}</div>
                ${(c.keywords || []).length ? `<div class="note">关键词：${(c.keywords || []).map(esc).join(' · ')}</div>` : ''}
                ${membersHtml}
              </div>`;
          }).join('')
        : '<p class="note">还没有生成主题活卡，可以从下方「待整理碎片」或点「回溯历史旧卡」挑选记忆预览合并。</p>';

      el('detailBody').innerHTML = `
        <div class="eyebrow">${modeLabel(topic.mode)} · ${esc(scopeLabel(topic.scope_mode))}</div>
        <h2 style="margin:0 0 6px;font-size:17px">${esc(topic.name)}</h2>
        ${topic.description ? `<p class="note">${esc(topic.description)}</p>` : ''}
        <div class="topic-actions-row">
          <button class="primary" id="topicScanBtn">🔍 回溯历史旧卡</button>
          <button class="secondary" id="topicEditBtn">编辑主题</button>
          <button class="secondary danger" id="topicDisableBtn">停用</button>
        </div>
        <section class="topic-section">
          <div class="topic-section-head">
            <h3>日历分流待整理（${inbox.length}）</h3>
            ${inbox.length ? `<div><button class="secondary" id="topicDismissInbox">忽略选中</button> <button class="primary" id="topicMergeInbox">预览合并进活卡</button></div>` : ''}
          </div>
          ${inboxHtml}
        </section>
        <section class="topic-section">
          <div class="topic-section-head"><h3>主题活卡（${cards.length} 卷）</h3></div>
          ${cardsHtml}
        </section>`;

      bindDetailActions(topic, inbox);
    }

    function bindDetailActions(topic, inbox) {
      el('topicScanBtn').onclick = () => openScanHistoryModal(topic);
      el('topicEditBtn').onclick = () => openTopicEditor(topic);
      el('topicDisableBtn').onclick = async () => {
        if (!confirm(`确定停用主题「${topic.name}」吗？已有原记忆不会被删除。`)) return;
        try {
          await request('DELETE', `${TOPIC_BASE}/${encodeURIComponent(topic.id)}`);
          notify('主题已停用');
          local.selectedId = null;
          await loadList();
        } catch (e) { notify(e.message); }
      };
      el('detailBody').querySelectorAll('[data-inbox-id]').forEach(cb => {
        cb.onchange = () => {
          if (cb.checked) local.inboxPicked.add(cb.dataset.inboxId);
          else local.inboxPicked.delete(cb.dataset.inboxId);
        };
      });
      if (el('topicMergeInbox')) {
        el('topicMergeInbox').onclick = () => {
          const picked = local.inboxPicked.size ? [...local.inboxPicked] : inbox.map(x => x.link_id);
          openPreviewModal(topic, { memoryIds: [], inboxLinkIds: picked });
        };
      }
      if (el('topicDismissInbox')) {
        el('topicDismissInbox').onclick = async () => {
          const picked = [...local.inboxPicked];
          if (!picked.length) { notify('请先勾选要忽略的碎片'); return; }
          try {
            await request('POST', `${TOPIC_BASE}/${encodeURIComponent(topic.id)}/inbox/dismiss`, {
              store: getStore(), link_ids: picked,
            });
            notify('已忽略所选碎片');
            openTopicDetail(topic.id, { passive: true });
            loadList(topic.id);
          } catch (e) { notify(e.message); }
        };
      }
      el('detailBody').querySelectorAll('[data-undo-card]').forEach(btn => {
        btn.onclick = () => handleUndoCard(btn.dataset.undoCard, topic.id);
      });
      el('detailBody').querySelectorAll('[data-jump-mem]').forEach(btn => {
        btn.onclick = () => openMemoryDetail?.(btn.dataset.jumpMem);
      });
    }

    async function handleUndoCard(cardId, topicId) {
      if (!confirm('确定撤销这张主题活卡吗？原有长期单卡与日历卡均不会被删改，已合入的碎片会退回待整理。')) return;
      const store = getStore();
      try {
        await request('POST', `${TOPIC_BASE}/cards/${encodeURIComponent(cardId)}/undo`, { store });
        notify('已撤销主题卡归拢');
        await loadList(topicId);
      } catch (e) { notify(e.message); }
    }

    function openTopicEditor(topic) {
      const isEdit = Boolean(topic);
      const t = topic || { name: '', mode: 'collection', scope_mode: 'shared_per_store', description: '', compression_enabled: true };
      const editHandle = openTopicModal(
        isEdit ? '编辑主题' : '新建主题',
        `<label class="field">主题名称<input id="topName" maxlength="80" value="${esc(t.name)}" placeholder="例如：一起读过的书"></label>
         ${isEdit ? '' : `<label class="field">整理模式<select id="topMode"><option value="collection" ${t.mode === 'collection' ? 'selected' : ''}>收集活卡（合并清单／经验）</option><option value="thought" ${t.mode === 'thought' ? 'selected' : ''}>思想话题（保留演进脉络）</option></select></label>`}
         <label class="field">适用范围<select id="topScope"><option value="shared_per_store" ${t.scope_mode === 'shared_per_store' ? 'selected' : ''}>双库共用主题定义（各记各的卡）</option><option value="main" ${t.scope_mode === 'main' ? 'selected' : ''}>仅主记忆库</option><option value="chatroom" ${t.scope_mode === 'chatroom' ? 'selected' : ''}>仅第二记忆库</option></select></label>
         <label class="field">主题说明（用于自动筛选与日历分流）<textarea id="topDesc" maxlength="400" placeholder="说明这类主题收什么内容，例如：聊过的书名、书评和想读书单">${esc(t.description)}</textarea></label>
         <label style="display:flex;gap:8px;align-items:center;font-size:12px"><input type="checkbox" id="topComp" ${t.compression_enabled ? 'checked' : ''}> 每天日历压缩时顺手把对应细节分流到这里</label>`,
        '<button class="secondary" id="cancelTopicEdit">取消</button><button class="primary" id="saveTopicEdit">保存</button>',
      );
      el('cancelTopicEdit').onclick = dismissDialog;
      el('saveTopicEdit').onclick = () => submitDialog(el('saveTopicEdit'), async () => {
        const payload = {
          name: el('topName').value.trim(),
          scope_mode: el('topScope').value,
          description: el('topDesc').value.trim(),
          compression_enabled: Boolean(el('topComp').checked),
        };
        if (!payload.name) throw new Error('请填写主题名称');
        if (isEdit) {
          await request('PUT', `${TOPIC_BASE}/${encodeURIComponent(t.id)}`, payload);
          if (isModalCurrent(editHandle)) el('dialog').close();
          notify('主题已更新');
          await loadList(t.id);
        } else {
          payload.mode = el('topMode').value;
          const res = await request('POST', TOPIC_BASE, payload);
          if (isModalCurrent(editHandle)) el('dialog').close();
          notify('已新建主题');
          await loadList(res.topic?.id);
        }
      });
    }

    async function openScanHistoryModal(topic) {
      const store = getStore();
      local.scanPicked = new Set();
      local.lastScan = null;
      const modalHandle = openTopicModal(
        `回溯历史旧卡 · ${topic.name}`,
        `<div class="searchrow" style="margin-bottom:8px">
           <label class="search"><input id="scanQueryInput" value="" placeholder="可选关键词过滤（默认按主题自动匹配）"></label>
           <button class="secondary" id="scanRunBtn">查找</button>
         </div>
         <p class="note">日历周/月卡仅做只读摘录，绝不修改或冷藏旧日历。</p>
         <div id="scanResultsWrap"><p class="note">正在查找历史候选…</p></div>`,
        '<button class="secondary" id="scanMarkDoneBtn" disabled>只标记已看</button><button class="primary" id="scanNextBtn" disabled>预览归拢</button>',
      );
      const runScan = async (beforeTs = null, beforeId = null, excludeIds = []) => {
        const scanTicket = ++local.scanReq;
        local.lastScan = null;
        local.scanPicked.clear();
        const wrap = el('scanResultsWrap');
        const nextBtn = el('scanNextBtn');
        const markBtn = el('scanMarkDoneBtn');
        if (wrap) wrap.innerHTML = '<p class="note">正在筛选历史记忆…</p>';
        if (nextBtn) nextBtn.disabled = true;
        if (markBtn) markBtn.disabled = true;
        try {
          const data = await request('POST', `${TOPIC_BASE}/${encodeURIComponent(topic.id)}/scan-history`, {
            store,
            query: el('scanQueryInput')?.value?.trim() || '',
            limit: 30,
            before_ts: beforeTs,
            before_id: beforeId,
            exclude_ids: Array.isArray(excludeIds) ? excludeIds : [],
          });
          if (scanTicket !== local.scanReq || !isModalCurrent(modalHandle)) return;
          local.lastScan = data;
          renderScanResults(data, runScan);
        } catch (e) {
          if (scanTicket !== local.scanReq || !isModalCurrent(modalHandle)) return;
          const errWrap = el('scanResultsWrap');
          if (errWrap) errWrap.innerHTML = `<p class="dialog-error">${esc(e.message)}</p>`;
        }
      };
      el('scanRunBtn').onclick = () => runScan(null, null, []);
      el('scanMarkDoneBtn').onclick = async () => {
        if (!isModalCurrent(modalHandle) || !local.lastScan) return;
        const allIds = [
          ...(local.lastScan?.standalone_candidates || []).map(c => c.id),
          ...(local.lastScan?.calendar_candidates || []).map(c => c.id),
        ];
        if (!allIds.length) return;
        const btn = el('scanMarkDoneBtn');
        if (btn) btn.disabled = true;
        try {
          await request('POST', `${TOPIC_BASE}/${encodeURIComponent(topic.id)}/mark-scanned`, {
            store, source_ids: allIds,
          });
          if (!isModalCurrent(modalHandle)) return;
          el('dialog').close();
          notify(`已标记 ${allIds.length} 条为已扫描，下次不再重复出现`);
        } catch (e) {
          if (!isModalCurrent(modalHandle)) return;
          if (btn) btn.disabled = false;
          if (el('dialogError')) el('dialogError').textContent = e.message;
        }
      };
      el('scanNextBtn').onclick = () => {
        const chosen = [...local.scanPicked];
        if (!chosen.length) return;
        openPreviewModal(topic, { memoryIds: chosen, inboxLinkIds: [] });
      };
      await runScan(null, null, []);
    }

    function renderScanResults(data, runScanFn) {
      const wrap = el('scanResultsWrap');
      if (!wrap) return;
      const sList = data.standalone_candidates || [];
      const cList = data.calendar_candidates || [];
      const hasCandidates = (sList.length + cList.length) > 0;
      if (el('scanMarkDoneBtn')) el('scanMarkDoneBtn').disabled = !hasCandidates;
      const moreHtml = (data.has_more_history && data.next_before_ts != null)
        ? `<div style="margin-top:8px"><button class="secondary" id="scanOlderBtn">继续查更早历史</button></div>`
        : '';
      if (!hasCandidates) {
        wrap.innerHTML = `<p class="note">当前范围没有找到尚未扫描过的新增相关历史卡。可换个关键词或继续翻更早历史。</p>${moreHtml}`;
        if (el('scanOlderBtn') && runScanFn) el('scanOlderBtn').onclick = () => runScanFn(data.next_before_ts, data.next_before_id || null, data.next_exclude_ids || []);
        return;
      }
      const groupHtml = (rows, heading) => rows.length
        ? `<p class="note" style="margin:6px 0 4px"><strong>${heading}（${rows.length}）</strong></p>` + rows.map(r => `
            <label class="topic-scan-item">
              <input type="checkbox" data-scan-id="${esc(r.id)}" ${local.scanPicked.has(r.id) ? 'checked' : ''}>
              <div>
                <small>${esc(day(r.occurred_ts))} · ${r.is_calendar ? '日历摘要 · 只读摘录' : '长期／日常单卡'} · 相关度 ${(r.score * 100).toFixed(0)}%</small>
                <span>${esc(r.content)}</span>
              </div>
            </label>`).join('')
        : '';
      wrap.innerHTML = `<div class="topic-scan-list">${groupHtml(sList, '散落单卡')}${groupHtml(cList, '已有日历卡（只读摘录）')}</div>${moreHtml}`;
      if (el('scanOlderBtn') && runScanFn) el('scanOlderBtn').onclick = () => runScanFn(data.next_before_ts, data.next_before_id || null, data.next_exclude_ids || []);
      wrap.querySelectorAll('[data-scan-id]').forEach(cb => {
        cb.onchange = () => {
          if (cb.checked) local.scanPicked.add(cb.dataset.scanId);
          else local.scanPicked.delete(cb.dataset.scanId);
          if (el('scanNextBtn')) el('scanNextBtn').disabled = local.scanPicked.size === 0;
        };
      });
    }

    async function openPreviewModal(topic, { memoryIds = [], inboxLinkIds = [] }) {
      const store = getStore();
      const modalHandle = openTopicModal(
        `预览并归拢 · ${topic.name}`,
        '<p class="note">正在生成预览…</p>',
        '<button class="secondary" id="cancelPreview">取消</button><button class="primary" id="commitPreview" disabled>确认写入</button>',
      );
      const pTicket = local.previewReq;
      el('cancelPreview').onclick = dismissDialog;
      try {
        const prev = await request('POST', `${TOPIC_BASE}/${encodeURIComponent(topic.id)}/preview`, {
          store, memory_ids: memoryIds, inbox_link_ids: inboxLinkIds,
        });
        if (pTicket !== local.previewReq || !isModalCurrent(modalHandle)) return;
        const body = `
          ${prev.will_roll_volume ? `<p class="note" style="color:var(--accent)">当前卷将超字数上限，自动开新卷（第 ${prev.volume_index} 卷）避免向量稀释。</p>` : ''}
          <label class="field">卡片标题<input id="prevTitle" maxlength="120" value="${esc(prev.title)}"></label>
          <label class="field">汇总摘要正文（可自由删改润色）<textarea id="prevSummary" rows="7" maxlength="12000">${esc(prev.summary)}</textarea></label>
          <label class="field">关键词（逗号分隔）<input id="prevKeywords" value="${esc((prev.keywords || []).join(', '))}"></label>
          <p class="note">将保留并关联 ${(prev.members || []).length} 条原记忆 / ${(prev.inbox_items || []).length} 条碎片（纯折叠，不修改原有日历或单卡状态）。</p>`;
        const commitHandle = openTopicModal(
          `预览并归拢 · ${topic.name}`,
          body,
          '<button class="secondary" id="cancelPreview">取消</button><button class="primary" id="commitPreview">确认归拢</button>',
        );
        el('cancelPreview').onclick = dismissDialog;
        el('commitPreview').onclick = () => submitDialog(el('commitPreview'), async () => {
          if (!isModalCurrent(commitHandle)) return;
          const title = el('prevTitle').value.trim();
          const summary = el('prevSummary').value.trim();
          const keywords = el('prevKeywords').value.split(/[,，、]+/).map(s => s.trim()).filter(Boolean);
          await request('POST', `${TOPIC_BASE}/${encodeURIComponent(topic.id)}/consolidate`, {
            store,
            title,
            summary,
            keywords,
            memory_ids: memoryIds,
            inbox_link_ids: inboxLinkIds,
            target_card_id: prev.target_card_id || null,
            expected_card_version: prev.expected_card_version ?? null,
            base_card_id: prev.base_card_id || null,
            base_card_version: prev.base_card_version ?? null,
          });
          if (isModalCurrent(commitHandle)) el('dialog').close();
          notify('已归拢进主题活卡');
          await loadList(topic.id);
        });
      } catch (e) {
        if (pTicket !== local.previewReq || !isModalCurrent(modalHandle)) return;
        if (el('dialogError')) el('dialogError').textContent = e.message;
      }
    }

    return {
      loadList,
      openTopicDetail,
      renderTopicList,
      cancelPending,
      local,
    };
  }

  window.MemoryTopicsView = { createTopicsView };
})();
