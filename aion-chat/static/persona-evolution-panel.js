(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.PersonaEvolutionPanel = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  const REVIEW_HOUR = 12;
  const REVIEW_MINUTE = 40;
  const MICRO_ANCHOR_MAX_CHARS = 180;
  const MAX_CONFIRMED_TRAITS = 10;
  const PROMOTE_THRESHOLD = 2;

  function escapeHtml(text) {
    return String(text == null ? '' : text)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function beijingDateInfo(date = new Date()) {
    const parts = new Intl.DateTimeFormat('en-US', {
      timeZone: 'Asia/Shanghai',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
    }).formatToParts(date).reduce((acc, part) => {
      acc[part.type] = part.value;
      return acc;
    }, {});
    return {
      date: `${parts.year}-${parts.month}-${parts.day}`,
      hour: Number(parts.hour || 0),
      minute: Number(parts.minute || 0),
    };
  }

  function addDaysToBeijingDate(dateText, days) {
    const base = new Date(`${dateText}T00:00:00+08:00`);
    base.setUTCDate(base.getUTCDate() + days);
    return beijingDateInfo(base).date;
  }

  function currentReviewDateString(date = new Date()) {
    const now = beijingDateInfo(date);
    const beforeBoundary = (now.hour < REVIEW_HOUR) || (now.hour === REVIEW_HOUR && now.minute < REVIEW_MINUTE);
    return beforeBoundary ? addDaysToBeijingDate(now.date, -1) : now.date;
  }

  function clampMicroAnchorText(text, maxChars = MICRO_ANCHOR_MAX_CHARS) {
    let raw = String(text == null ? '' : text).replace(/\r\n/g, '\n').trim();
    if (raw.startsWith('```')) {
      raw = raw.replace(/^```(?:text|markdown|md)?\s*/i, '').replace(/\s*```$/, '');
    }
    const lines = [];
    for (const line of raw.split('\n')) {
      let cleaned = line.replace(/[ \t]+/g, ' ').trim();
      if (!cleaned || cleaned === '[此刻自己的感觉]') continue;
      if (cleaned.startsWith('[此刻自己的感觉]')) {
        cleaned = cleaned.slice('[此刻自己的感觉]'.length).replace(/^[ ：:]+/, '').trim();
      }
      if (cleaned) lines.push(cleaned);
    }
    const joined = lines.join('\n').trim();
    return joined.length <= maxChars ? joined : joined.slice(0, maxChars).trim();
  }

  function evolutionStatusLabel(status) {
    return {
      applied: '已更新',
      reviewed: '已复盘',
      unchanged: '保持不变',
      conflict: '冲突未覆盖',
      retry_pending: '等待重试',
      retry_exhausted: '重试耗尽',
      skipped: '已跳过',
      failed: '失败',
      duplicate: '已执行',
      draft: '待确认',
    }[status] || status || '未知';
  }

  function traitActionLabel(action) {
    return {
      observed: '新入观察区',
      reinforced: '继续印证',
      promoted: '已转正',
      modified: '微调',
      merged: '合并精炼',
      retired: '已淡出',
      added: '新增',
      cleared: '删除',
    }[action] || action || '修改';
  }

  function traitCategoryLabel(category) {
    return {
      habit: '相处习惯',
      boundary: '沟通雷点',
      stance: '立场倾向',
    }[category] || '相处习惯';
  }

  function compactText(text, limit = 140) {
    const clean = String(text || '').replace(/\s+/g, ' ').trim();
    return clean.length > limit ? `${clean.slice(0, limit)}...` : clean;
  }

  function formatRunTime(ts) {
    if (!ts) return '';
    try {
      return new Date(Number(ts) * 1000).toLocaleString('zh-CN', { hour12: false });
    } catch {
      return '';
    }
  }

  async function requestJson(url, opts = {}) {
    const resp = await fetch(url, {
      cache: 'no-store',
      headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
      ...opts,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || data?.ok === false || data?.detail) {
      throw new Error(data.message || data.detail || '请求失败');
    }
    return data;
  }

  function mount(options) {
    const {
      rootEl,
      modalEl,
      actorSlug,
      getActorName = () => 'AI',
      notify = () => {},
      beforeReview = null,
      onAfterRollback = null,
    } = options;

    if (!rootEl || !modalEl) {
      throw new Error('PersonaEvolutionPanel.mount requires rootEl and modalEl');
    }

    const base = `/api/persona-evolution/${encodeURIComponent(actorSlug)}`;
    const state = {
      formalEnabled: false,
      microAnchorEnabled: false,
      microAnchorText: '',
      microAnchorDirty: false,
      traits: { confirmed: [], observing: [], max_confirmed: MAX_CONFIRMED_TRAITS, promote_threshold: PROMOTE_THRESHOLD },
      formalRuns: [],
      microRuns: [],
      activeTab: 'micro_anchor',
      selectedRunIndex: -1,
      editingTraitId: '',
      savingFormalToggle: false,
      savingMicroToggle: false,
      traitsOpen: false,
    };

    function actorName() {
      return String(getActorName() || '').trim() || 'AI';
    }

    function renderRootSkeleton() {
      const todayReview = currentReviewDateString();
      rootEl.innerHTML = `
        <div class="pep-root">
          <div class="pep-card" data-role="micro-card">
            <div class="pep-head">
              <div>
                <div class="pep-title" data-role="micro-title"></div>
                <div class="pep-sub">北京时间 12:40 轻回顾（晚开机自动补跑）；不写死套路，常驻生成前最末尾</div>
              </div>
              <label class="toggle-switch" title="启用每日微锚点自维护">
                <input type="checkbox" data-role="micro-toggle">
                <span class="toggle-slider"></span>
              </label>
            </div>
            <div class="pep-controls">
              <input class="pep-date" type="date" data-role="micro-date" max="${escapeHtml(todayReview)}" value="${escapeHtml(todayReview)}" title="手动回顾日期">
              <button class="pep-btn" type="button" data-role="micro-review-btn">立即回顾</button>
              <button class="pep-btn" type="button" data-role="micro-history-btn">查看记录</button>
            </div>
            <textarea class="pep-anchor-textarea" data-role="micro-textarea" maxlength="${MICRO_ANCHOR_MAX_CHARS}" rows="3" spellcheck="false" placeholder="留白或由角色自维护：用 ${MICRO_ANCHOR_MAX_CHARS} 字以内的第一人称写此刻熟度、站位与最近磨合点..."></textarea>
            <div class="pep-anchor-foot">
              <span class="pep-counter" data-role="micro-counter">0 / ${MICRO_ANCHOR_MAX_CHARS} 字</span>
              <button class="pep-btn pep-btn-primary" type="button" data-role="micro-save-btn">保存微锚点</button>
            </div>
            <div class="pep-latest" data-role="micro-latest">最近回顾：暂无记录</div>
          </div>

          <div class="pep-card" data-role="formal-card">
            <div class="pep-head">
              <div>
                <div class="pep-title" data-role="formal-title"></div>
                <div class="pep-sub">北京时间 12:40 复盘（晚开机自动补跑）；不改写底层人设，同信号累计确认 ${PROMOTE_THRESHOLD} 次才转正（上限 ${MAX_CONFIRMED_TRAITS} 条）</div>
              </div>
              <label class="toggle-switch" title="启用每日习惯进化">
                <input type="checkbox" data-role="formal-toggle">
                <span class="toggle-slider"></span>
              </label>
            </div>
            <div class="pep-controls">
              <input class="pep-date" type="date" data-role="formal-date" max="${escapeHtml(todayReview)}" value="${escapeHtml(todayReview)}" title="手动复盘日期">
              <button class="pep-btn" type="button" data-role="formal-review-btn">立即复盘</button>
              <button class="pep-btn" type="button" data-role="formal-history-btn">查看记录</button>
            </div>
            <div class="pep-latest" data-role="formal-latest">最近复盘：暂无记录</div>
            <details class="pep-traits-box" data-role="traits-details">
              <summary>
                <span data-role="traits-summary">相处习惯条目（已转正 0/${MAX_CONFIRMED_TRAITS} · 观察中 0）</span>
                <span class="pep-badge">展开/管理</span>
              </summary>
              <div class="pep-traits-body">
                <div class="pep-trait-add">
                  <input class="pep-input" type="text" maxlength="80" data-role="trait-add-text" placeholder="手动添加一条习惯或雷点（<=80字）">
                  <select class="pep-select" data-role="trait-add-cat">
                    <option value="habit">相处习惯</option>
                    <option value="boundary">沟通雷点</option>
                    <option value="stance">立场倾向</option>
                  </select>
                  <select class="pep-select" data-role="trait-add-status">
                    <option value="confirmed">直接转正</option>
                    <option value="observing">放观察区</option>
                  </select>
                  <button class="pep-btn pep-btn-primary" type="button" data-role="trait-add-btn">添加</button>
                </div>
                <div data-role="traits-list"></div>
              </div>
            </details>
          </div>
        </div>
      `;

      modalEl.innerHTML = `
        <div class="pep-modal" data-role="modal-backdrop" aria-hidden="true">
          <div class="pep-dialog" role="dialog" aria-modal="true">
            <div class="pep-dialog-head">
              <div>
                <div class="pep-title" data-role="modal-title"></div>
                <div class="pep-sub">保留最近 30 天记录，支持一键回退到修改前</div>
              </div>
              <button class="pep-close" type="button" data-role="modal-close" title="关闭">×</button>
            </div>
            <div class="pep-modal-tabs">
              <button class="pep-modal-tab active" type="button" data-tab="micro_anchor">随身微锚点记录</button>
              <button class="pep-modal-tab" type="button" data-tab="traits">习惯复盘记录</button>
            </div>
            <div class="pep-dialog-body" data-role="modal-body"></div>
          </div>
        </div>
      `;
    }

    renderRootSkeleton();

    const q = (role) => rootEl.querySelector(`[data-role="${role}"]`);
    const qm = (role) => modalEl.querySelector(`[data-role="${role}"]`);

    function syncTitles() {
      const name = actorName();
      q('micro-title').textContent = `${name} 随身微锚点`;
      q('formal-title').textContent = `${name} 习惯进化`;
      qm('modal-title').textContent = `${name} 复盘与回退记录`;
    }

    function syncMicroCounter() {
      const textarea = q('micro-textarea');
      const len = String(textarea.value || '').length;
      const counter = q('micro-counter');
      counter.textContent = `${len} / ${MICRO_ANCHOR_MAX_CHARS} 字`;
      counter.classList.toggle('near', len >= MICRO_ANCHOR_MAX_CHARS - 15);
    }

    function renderLatest() {
      const microLatest = q('micro-latest');
      const latestMicroRun = state.microRuns[0] || null;
      if (!latestMicroRun) {
        microLatest.textContent = '最近回顾：暂无记录';
      } else {
        const when = latestMicroRun.window_label || formatRunTime(latestMicroRun.created_at);
        const rb = latestMicroRun.rolled_back_at ? ' · 已回退' : '';
        microLatest.textContent = `最近回顾：${evolutionStatusLabel(latestMicroRun.status)}${rb} · 摘要 ${latestMicroRun.summary_count || 0} / 点评 ${latestMicroRun.feedback_count || 0}${when ? ` · ${when}` : ''}`;
      }

      const formalLatest = q('formal-latest');
      const latestFormalRun = state.formalRuns[0] || null;
      if (!latestFormalRun) {
        formalLatest.textContent = '最近复盘：暂无记录';
      } else {
        const diffs = Array.isArray(latestFormalRun.diffs) ? latestFormalRun.diffs : (Array.isArray(latestFormalRun.patches) ? latestFormalRun.patches : []);
        const changed = diffs.length ? ` · 变更 ${diffs.length} 项` : '';
        const rb = latestFormalRun.rolled_back_at ? ' · 已回退' : '';
        const when = latestFormalRun.window_label || formatRunTime(latestFormalRun.created_at);
        formalLatest.textContent = `最近复盘：${evolutionStatusLabel(latestFormalRun.status)}${rb} · 点评 ${latestFormalRun.feedback_count || 0} 条${changed}${when ? ` · ${when}` : ''}`;
      }
    }

    function renderTraitRow(trait, isObserving) {
      const isEditing = state.editingTraitId === trait.id;
      if (isEditing) {
        return `
          <div class="pep-trait-item" data-trait-id="${escapeHtml(trait.id)}">
            <div class="pep-trait-edit-row">
              <input class="pep-input" type="text" maxlength="80" data-edit-text="${escapeHtml(trait.id)}" value="${escapeHtml(trait.text)}">
              <select class="pep-select" data-edit-cat="${escapeHtml(trait.id)}">
                <option value="habit" ${trait.category === 'habit' ? 'selected' : ''}>相处习惯</option>
                <option value="boundary" ${trait.category === 'boundary' ? 'selected' : ''}>沟通雷点</option>
                <option value="stance" ${trait.category === 'stance' ? 'selected' : ''}>立场倾向</option>
              </select>
              <button class="pep-mini-btn" type="button" data-action="save-edit" data-id="${escapeHtml(trait.id)}">保存</button>
              <button class="pep-mini-btn" type="button" data-action="cancel-edit" data-id="${escapeHtml(trait.id)}">取消</button>
            </div>
          </div>
        `;
      }
      const evidenceBadge = isObserving
        ? `<span class="pep-badge accent">观察 ${trait.evidence_count || 1}/${PROMOTE_THRESHOLD}</span>`
        : `<span class="pep-badge">确认 ${trait.evidence_count || 1} 次</span>`;
      const promoteBtn = isObserving
        ? `<button class="pep-mini-btn" type="button" data-action="promote" data-id="${escapeHtml(trait.id)}">转正</button>`
        : '';
      return `
        <div class="pep-trait-item" data-trait-id="${escapeHtml(trait.id)}">
          <div class="pep-trait-main">
            <div class="pep-trait-text">${escapeHtml(trait.text)}</div>
            <div class="pep-trait-actions">
              ${promoteBtn}
              <button class="pep-mini-btn" type="button" data-action="edit" data-id="${escapeHtml(trait.id)}">改</button>
              <button class="pep-mini-btn danger" type="button" data-action="delete" data-id="${escapeHtml(trait.id)}">删</button>
            </div>
          </div>
          <div class="pep-trait-meta">
            <span class="pep-badge">${escapeHtml(trait.category_label || traitCategoryLabel(trait.category))}</span>
            ${evidenceBadge}
          </div>
        </div>
      `;
    }

    function renderTraits() {
      const confirmed = state.traits.confirmed || [];
      const observing = state.traits.observing || [];
      q('traits-summary').textContent = `相处习惯条目（已转正 ${confirmed.length}/${MAX_CONFIRMED_TRAITS} · 观察中 ${observing.length}）`;
      const listEl = q('traits-list');
      listEl.innerHTML = `
        <div>
          <div class="pep-trait-group-title">已转正（常驻指令通道，上限 ${MAX_CONFIRMED_TRAITS} 条）</div>
          <div class="pep-trait-list">
            ${confirmed.length ? confirmed.map(t => renderTraitRow(t, false)).join('') : '<div class="pep-trait-empty">暂无已转正条目</div>'}
          </div>
        </div>
        <div style="margin-top:8px;">
          <div class="pep-trait-group-title">观察区（累计确认 ${PROMOTE_THRESHOLD} 次后自动转正；30 天未再触发自动淡出）</div>
          <div class="pep-trait-list">
            ${observing.length ? observing.map(t => renderTraitRow(t, true)).join('') : '<div class="pep-trait-empty">观察区暂无条目</div>'}
          </div>
        </div>
      `;
    }

    function renderFormalDiffs(run) {
      const diffs = Array.isArray(run?.diffs) && run.diffs.length
        ? run.diffs
        : (Array.isArray(run?.patches) ? run.patches : []);
      if (!diffs.length) return '';
      return `
        <div class="pep-diff-box">
          ${diffs.map(diff => {
            const action = traitActionLabel(diff.action);
            const title = diff.label || diff.section || '习惯条目';
            const before = compactText(diff.before_preview || '');
            const after = compactText(diff.after_preview || '');
            const reason = compactText(diff.reason || '', 240);
            const changeLine = before && after
              ? `<div>前：${escapeHtml(before)}</div><div>后：${escapeHtml(after)}</div>`
              : (after ? `<div>内容：${escapeHtml(after)}</div>` : (before ? `<div>移除：${escapeHtml(before)}</div>` : ''));
            return `
              <div class="pep-diff-card">
                <div><b>[${escapeHtml(action)}] ${escapeHtml(title)}</b></div>
                ${changeLine}
                ${reason ? `<div>原因：${escapeHtml(reason)}</div>` : ''}
              </div>
            `;
          }).join('')}
        </div>
      `;
    }

    function renderMicroDiff(run) {
      const before = String(run?.before_content || '').trim();
      const after = String(run?.after_content || '').trim();
      if (!before && !after) return '';
      if (run?.status === 'conflict') {
        return `
          <div class="pep-diff-box">
            <div class="pep-diff-card">
              <div><b>当前保留</b>：${escapeHtml(before || '（空）')}</div>
              <div style="margin-top:4px;"><b>模型候选稿（未覆盖）</b>：${escapeHtml(after || '（空）')}</div>
            </div>
          </div>
        `;
      }
      if (before === after) {
        return `<div class="pep-diff-box"><div class="pep-diff-card"><b>当时微锚点</b><div>${escapeHtml(after)}</div></div></div>`;
      }
      return `
        <div class="pep-diff-box">
          <div class="pep-diff-card">
            <div><b>修改前</b>：${escapeHtml(before || '（空）')}</div>
            <div style="margin-top:4px;"><b>修改后</b>：${escapeHtml(after || '（空）')}</div>
          </div>
        </div>
      `;
    }

    function renderModalBody() {
      modalEl.querySelectorAll('.pep-modal-tab').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.tab === state.activeTab);
      });
      const bodyEl = qm('modal-body');
      const runs = state.activeTab === 'micro_anchor' ? state.microRuns : state.formalRuns;
      if (!runs.length) {
        bodyEl.innerHTML = '<div class="pep-empty">近 30 天暂无记录</div>';
        return;
      }
      if (state.selectedRunIndex >= runs.length) state.selectedRunIndex = -1;
      const selected = state.selectedRunIndex >= 0 ? runs[state.selectedRunIndex] : null;
      const rowsHtml = runs.map((run, idx) => {
        const active = idx === state.selectedRunIndex;
        const canRollback = run.status === 'applied' && !run.rolled_back_at && (
          state.activeTab === 'micro_anchor'
            ? (run.before_content !== undefined)
            : (run.run_kind === 'traits' || Object.keys(run.before_sections || {}).length > 0 || Array.isArray(run.before_traits))
        );
        const rollbackBtn = run.rolled_back_at
          ? '<span class="pep-btn" style="display:inline-flex;align-items:center;opacity:.65;cursor:default;">已回退</span>'
          : (canRollback
              ? `<button class="pep-btn" type="button" data-run-action="rollback" data-idx="${idx}">回退</button>`
              : '');
        const metaText = state.activeTab === 'micro_anchor'
          ? `摘要 ${run.summary_count || 0} · 点评 ${run.feedback_count || 0}`
          : `${run.feedback_count || 0} 条点评`;
        return `
          <div class="pep-run-row">
            <button class="pep-run-tab ${active ? 'active' : ''}" type="button" data-run-action="select" data-idx="${idx}">
              <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(run.window_label || formatRunTime(run.created_at))}</span>
              <span class="pep-run-status">${active ? '收起' : '查看'} · ${escapeHtml(evolutionStatusLabel(run.status))} · ${escapeHtml(metaText)}</span>
            </button>
            ${rollbackBtn}
            <button class="pep-btn pep-btn-danger" type="button" data-run-action="delete" data-idx="${idx}" title="删除记录">删</button>
          </div>
        `;
      }).join('');

      let detailHtml = '<div class="pep-detail-note">选择一条记录查看详情，或点击「回退」恢复到修改前。</div>';
      if (selected) {
        if (state.activeTab === 'micro_anchor') {
          detailHtml = [
            selected.reason ? `<div class="pep-detail-summary">原因：${escapeHtml(selected.reason)}</div>` : '',
            selected.user_message ? `<div class="pep-detail-note">${escapeHtml(selected.user_message)}</div>` : '',
            selected.error ? `<div class="pep-detail-note">错误：${escapeHtml(selected.error)}</div>` : '',
            renderMicroDiff(selected),
          ].filter(Boolean).join('') || '<div class="pep-detail-note">本轮没有更多详情。</div>';
        } else {
          detailHtml = [
            selected.summary ? `<div class="pep-detail-summary">${escapeHtml(selected.summary)}</div>` : '',
            selected.user_message ? `<div class="pep-detail-note">${escapeHtml(selected.user_message)}</div>` : '',
            selected.error ? `<div class="pep-detail-note">错误：${escapeHtml(selected.error)}</div>` : '',
            renderFormalDiffs(selected),
          ].filter(Boolean).join('') || '<div class="pep-detail-note">本轮没有更多详情。</div>';
        }
      }

      bodyEl.innerHTML = `
        <div class="pep-run-list">${rowsHtml}</div>
        <div class="pep-detail ${selected ? '' : 'collapsed'}">${detailHtml}</div>
      `;
    }

    function openModal(tab) {
      state.activeTab = tab;
      state.selectedRunIndex = -1;
      syncTitles();
      renderModalBody();
      const backdrop = qm('modal-backdrop');
      backdrop.classList.add('show');
      backdrop.setAttribute('aria-hidden', 'false');
    }

    function closeModal() {
      const backdrop = qm('modal-backdrop');
      backdrop.classList.remove('show');
      backdrop.setAttribute('aria-hidden', 'true');
    }

    async function load() {
      syncTitles();
      const todayReview = currentReviewDateString();
      for (const role of ['micro-date', 'formal-date']) {
        const input = q(role);
        input.max = todayReview;
        if (!input.value) input.value = todayReview;
      }
      const [cfg, anchor, traits, microRunsResp, formalRunsResp] = await Promise.all([
        requestJson(`${base}/config`),
        requestJson(`${base}/micro-anchor`),
        requestJson(`${base}/traits`),
        requestJson(`${base}/micro-anchor/runs?limit=50`),
        requestJson(`${base}/runs?limit=50`),
      ]);
      state.formalEnabled = !!cfg.enabled;
      state.microAnchorEnabled = !!cfg.micro_anchor_enabled;
      q('formal-toggle').checked = state.formalEnabled;
      q('micro-toggle').checked = state.microAnchorEnabled;

      state.microAnchorText = anchor.content || '';
      if (!state.microAnchorDirty) {
        q('micro-textarea').value = state.microAnchorText;
        syncMicroCounter();
      }
      state.traits = traits;
      state.microRuns = microRunsResp.runs || [];
      state.formalRuns = formalRunsResp.runs || [];
      renderTraits();
      renderLatest();
      if (qm('modal-backdrop').classList.contains('show')) {
        renderModalBody();
      }
    }

    q('micro-textarea').addEventListener('input', () => {
      const textarea = q('micro-textarea');
      if (textarea.value.length > MICRO_ANCHOR_MAX_CHARS) {
        textarea.value = textarea.value.slice(0, MICRO_ANCHOR_MAX_CHARS);
      }
      state.microAnchorDirty = textarea.value !== state.microAnchorText;
      syncMicroCounter();
    });

    q('micro-save-btn').addEventListener('click', async () => {
      const btn = q('micro-save-btn');
      const cleaned = clampMicroAnchorText(q('micro-textarea').value);
      btn.disabled = true;
      try {
        const res = await requestJson(`${base}/micro-anchor`, {
          method: 'PUT',
          body: JSON.stringify({ content: cleaned }),
        });
        state.microAnchorText = res.micro_anchor?.content || '';
        state.microAnchorDirty = false;
        q('micro-textarea').value = state.microAnchorText;
        syncMicroCounter();
        await load();
        notify('随身微锚点已保存');
      } catch (err) {
        notify(err.message || '微锚点保存失败');
      } finally {
        btn.disabled = false;
      }
    });

    q('micro-toggle').addEventListener('change', async () => {
      if (state.savingMicroToggle) return;
      const input = q('micro-toggle');
      const enabled = !!input.checked;
      state.savingMicroToggle = true;
      input.disabled = true;
      try {
        await requestJson(`${base}/micro-anchor/config`, {
          method: 'PUT',
          body: JSON.stringify({ enabled }),
        });
        state.microAnchorEnabled = enabled;
        notify(enabled ? '每日微锚点自维护已开启' : '每日微锚点自维护已关闭');
      } catch (err) {
        input.checked = !enabled;
        notify(err.message || '开关保存失败');
      } finally {
        input.disabled = false;
        state.savingMicroToggle = false;
      }
    });

    q('formal-toggle').addEventListener('change', async () => {
      if (state.savingFormalToggle) return;
      const input = q('formal-toggle');
      const enabled = !!input.checked;
      state.savingFormalToggle = true;
      input.disabled = true;
      try {
        await requestJson(`${base}/config`, {
          method: 'PUT',
          body: JSON.stringify({ enabled }),
        });
        state.formalEnabled = enabled;
        notify(enabled ? '每日习惯进化已开启' : '每日习惯进化已关闭');
      } catch (err) {
        input.checked = !enabled;
        notify(err.message || '开关保存失败');
      } finally {
        input.disabled = false;
        state.savingFormalToggle = false;
      }
    });

    q('micro-review-btn').addEventListener('click', async () => {
      const btn = q('micro-review-btn');
      const date = q('micro-date').value || currentReviewDateString();
      btn.disabled = true;
      btn.textContent = '回顾中';
      try {
        if (typeof beforeReview === 'function') await beforeReview();
        const result = await requestJson(`${base}/micro-anchor/run-test`, {
          method: 'POST',
          body: JSON.stringify({ date }),
        });
        if (result.status !== 'conflict') {
          state.microAnchorDirty = false;
        }
        await load();
        notify(result.message || '微锚点回顾已完成');
      } catch (err) {
        notify(err.message || '微锚点回顾失败');
      } finally {
        btn.disabled = false;
        btn.textContent = '立即回顾';
      }
    });

    q('formal-review-btn').addEventListener('click', async () => {
      const btn = q('formal-review-btn');
      const date = q('formal-date').value || currentReviewDateString();
      btn.disabled = true;
      btn.textContent = '复盘中';
      try {
        if (typeof beforeReview === 'function') await beforeReview();
        const result = await requestJson(`${base}/run-test`, {
          method: 'POST',
          body: JSON.stringify({ date }),
        });
        await load();
        notify(result.message || '习惯复盘已完成');
      } catch (err) {
        notify(err.message || '习惯复盘失败');
      } finally {
        btn.disabled = false;
        btn.textContent = '立即复盘';
      }
    });

    q('micro-history-btn').addEventListener('click', async () => {
      await load();
      openModal('micro_anchor');
    });

    q('formal-history-btn').addEventListener('click', async () => {
      await load();
      openModal('traits');
    });

    q('trait-add-btn').addEventListener('click', async () => {
      const textInput = q('trait-add-text');
      const text = (textInput.value || '').trim();
      if (!text) {
        notify('先写一条习惯或雷点内容');
        return;
      }
      const category = q('trait-add-cat').value;
      const status = q('trait-add-status').value;
      const btn = q('trait-add-btn');
      btn.disabled = true;
      try {
        const res = await requestJson(`${base}/traits`, {
          method: 'POST',
          body: JSON.stringify({ text, category, status }),
        });
        textInput.value = '';
        state.traits = res.traits || state.traits;
        renderTraits();
        notify('条目已添加');
      } catch (err) {
        notify(err.message || '添加失败');
      } finally {
        btn.disabled = false;
      }
    });

    q('traits-list').addEventListener('click', async (event) => {
      const btn = event.target.closest('button[data-action]');
      if (!btn) return;
      const action = btn.dataset.action;
      const id = btn.dataset.id;
      if (!id) return;
      if (action === 'edit') {
        state.editingTraitId = id;
        renderTraits();
        return;
      }
      if (action === 'cancel-edit') {
        state.editingTraitId = '';
        renderTraits();
        return;
      }
      if (action === 'save-edit') {
        const textEl = q('traits-list').querySelector('input[data-edit-text]');
        const catEl = q('traits-list').querySelector('select[data-edit-cat]');
        const nextText = (textEl?.value || '').trim();
        if (!nextText) {
          notify('条目内容不能为空');
          return;
        }
        try {
          const res = await requestJson(`${base}/traits/${encodeURIComponent(id)}`, {
            method: 'PATCH',
            body: JSON.stringify({ text: nextText, category: catEl?.value }),
          });
          state.editingTraitId = '';
          state.traits = res.traits || state.traits;
          renderTraits();
          notify('条目已更新');
        } catch (err) {
          notify(err.message || '更新失败');
        }
        return;
      }
      if (action === 'promote') {
        try {
          const res = await requestJson(`${base}/traits/${encodeURIComponent(id)}/promote`, { method: 'POST' });
          state.traits = res.traits || state.traits;
          renderTraits();
          notify('已转正并注入长期习惯');
        } catch (err) {
          notify(err.message || '转正失败');
        }
        return;
      }
      if (action === 'delete') {
        if (!confirm('移除这条习惯条目？')) return;
        try {
          const res = await requestJson(`${base}/traits/${encodeURIComponent(id)}`, { method: 'DELETE' });
          state.traits = res.traits || state.traits;
          renderTraits();
          notify('条目已移除');
        } catch (err) {
          notify(err.message || '移除失败');
        }
      }
    });

    modalEl.addEventListener('click', async (event) => {
      if (event.target === qm('modal-backdrop') || event.target.closest('[data-role="modal-close"]')) {
        closeModal();
        return;
      }
      const tabBtn = event.target.closest('.pep-modal-tab');
      if (tabBtn) {
        state.activeTab = tabBtn.dataset.tab;
        state.selectedRunIndex = -1;
        renderModalBody();
        return;
      }
      const actionBtn = event.target.closest('button[data-run-action]');
      if (!actionBtn) return;
      const runAction = actionBtn.dataset.runAction;
      const idx = Number(actionBtn.dataset.idx);
      const runs = state.activeTab === 'micro_anchor' ? state.microRuns : state.formalRuns;
      const run = runs[idx];
      if (!run) return;
      if (runAction === 'select') {
        state.selectedRunIndex = state.selectedRunIndex === idx ? -1 : idx;
        renderModalBody();
        return;
      }
      if (runAction === 'rollback') {
        if (!confirm('确认回退到这条记录修改前的状态？')) return;
        try {
          const prefix = state.activeTab === 'micro_anchor' ? `${base}/micro-anchor` : base;
          const res = await requestJson(`${prefix}/runs/${encodeURIComponent(run.id)}/rollback`, {
            method: 'POST',
          });
          state.microAnchorDirty = false;
          await load();
          if (typeof onAfterRollback === 'function') await onAfterRollback(res);
          notify(res.message || '已回退到修改前');
        } catch (err) {
          notify(err.message || '回退失败');
        }
        return;
      }
      if (runAction === 'delete') {
        if (!confirm('删除这条记录？')) return;
        try {
          const prefix = state.activeTab === 'micro_anchor' ? `${base}/micro-anchor` : base;
          await requestJson(`${prefix}/runs/${encodeURIComponent(run.id)}`, { method: 'DELETE' });
          state.selectedRunIndex = -1;
          await load();
          notify('记录已删除');
        } catch (err) {
          notify(err.message || '删除失败');
        }
      }
    });

    return {
      load,
      setActorName: syncTitles,
      openModal,
      closeModal,
      getFormalEnabled: () => state.formalEnabled,
      getMicroAnchorEnabled: () => state.microAnchorEnabled,
    };
  }

  return {
    REVIEW_HOUR,
    REVIEW_MINUTE,
    MICRO_ANCHOR_MAX_CHARS,
    MAX_CONFIRMED_TRAITS,
    PROMOTE_THRESHOLD,
    beijingDateInfo,
    addDaysToBeijingDate,
    currentReviewDateString,
    clampMicroAnchorText,
    evolutionStatusLabel,
    traitActionLabel,
    traitCategoryLabel,
    compactText,
    mount,
  };
});
