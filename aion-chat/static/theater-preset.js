/* ══════════════════════════════════════════════════
   小剧场 · SillyTavern 对话预设（中文体检 + 预览）与纯文本正则
   - 展示侧正则只在渲染时执行，绝不修改消息原文、复制、TTS 朗读与导出
   ══════════════════════════════════════════════════ */
window.TheaterPreset = (function () {
  const CATEGORY_ORDER = [
    ['enabled', '已开启'],
    ['all', '全部'],
    ['style', '文风与写作'],
    ['persona_rule', '人称与偏好'],
    ['jailbreak', '破甲与CoT'],
    ['format_tag', '格式与标签'],
    ['nsfw', '限制级描写'],
    ['var_init', '变量与分组'],
  ];

  const state = {
    presets: [],
    modelDefaults: {},
    regexRules: [],
    current: null,
    inspection: null,
    preview: null,
    sampleInput: '',
    dirty: false,
    busy: false,
    tab: 'preset',
    filter: 'enabled',
    search: '',
    regexFilter: 'all',
    regexTestOut: {},
  };

  let previewTimer = null;
  let previewSeq = 0;

  function esc(s) {
    return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  async function req(url, method = 'GET', body, isForm = false) {
    const opts = { method, headers: {} };
    if (isForm) opts.body = body;
    else if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${res.status}`);
    return data;
  }

  function toast(msg) { (window.showToast || alert)(msg); }
  function currentConv() { return (typeof conversations !== 'undefined' ? conversations : []).find(c => c.id === currentConvId); }
  function currentModel() {
    const sel = document.getElementById('modelSelect');
    return (sel && sel.value) || currentConv()?.model || '';
  }

  function resolvedPresetIdForCurrent() {
    const conv = currentConv();
    const convPid = conv?.preset_id || '';
    if (convPid === '__none__') return '';
    if (convPid) return convPid;
    const model = currentModel();
    return (model && state.modelDefaults[model]) || '';
  }

  /* ══════════════════════════════════════════════════
     展示侧纯文本正则（严格只改页面展示，不碰消息原文）
     ══════════════════════════════════════════════════ */
  function compileRegex(patternStr) {
    const raw = String(patternStr || '');
    if (!raw || raw.length > 4096) return null;
    try {
      const m = raw.match(/^\/([\s\S]+)\/([a-zA-Z]*)$/);
      if (m) {
        const flags = [...new Set(m[2].replace(/[^gimsu]/g, ''))].join('');
        return new RegExp(m[1], flags);
      }
      return new RegExp(raw, 'g');
    } catch (_) {
      return null;
    }
  }

  function applyRegexRule(text, rule, names = {}) {
    if (!text || text.length > 100000) return text;
    const re = compileRegex(rule?.find_regex);
    if (!re) return text;
    const trims = Array.isArray(rule.trim_strings) ? rule.trim_strings.filter(Boolean) : [];
    const template = String(rule.replace_string || '');
    const charName = names.charName || '角色';
    const userName = names.userName || '你';
    try {
      return text.replace(re, (...args) => {
        let matched = args[0] || '';
        for (const t of trims) matched = matched.split(t).join('');
        const fullStr = args[args.length - 1];
        const offset = args[args.length - 2];
        const groups = args.slice(1, args.length - 2);
        let tpl = template
          .replace(/\{\{\s*char\s*\}\}/gi, charName)
          .replace(/\{\{\s*user\s*\}\}/gi, userName)
          .replace(/\{\{\s*match\s*\}\}/gi, matched);
        return tpl.replace(/\$\$|\$&|\$`|\$'|\$(\d{1,2})/g, tok => {
          if (tok === '$$') return '$';
          if (tok === '$&') return matched;
          if (tok === '$`') return typeof fullStr === 'string' ? fullStr.slice(0, offset) : '';
          if (tok === "$'") return typeof fullStr === 'string' ? fullStr.slice(offset + (args[0] || '').length) : '';
          const idx = Number(tok.slice(1));
          if (idx === 0) return matched;
          let g = groups[idx - 1] ?? '';
          for (const t of trims) g = g.split(t).join('');
          return g;
        });
      });
    } catch (_) {
      return text;
    }
  }

  function messageDepth(msg, explicitDepth) {
    if (Number.isInteger(explicitDepth)) return explicitDepth;
    const list = typeof currentMessages !== 'undefined' ? currentMessages : [];
    if (!msg || !list.length) return 0;
    const idx = list.findIndex(x => x === msg || (msg.id && x.id === msg.id));
    return idx >= 0 ? Math.max(0, list.length - 1 - idx) : 0;
  }

  function formatDisplay(text, msg, explicitDepth, rulesOverride) {
    let out = String(text ?? '');
    if (!out) return out;
    const rules = Array.isArray(rulesOverride) ? rulesOverride : state.regexRules;
    if (!rules.length) return out;
    const role = msg?.role || 'assistant';
    if (role !== 'user' && role !== 'assistant') return out;
    const place = role === 'user' ? 1 : 2;
    const depth = messageDepth(msg, explicitDepth);
    const activePid = resolvedPresetIdForCurrent();
    const personaName = (typeof personas !== 'undefined' && typeof currentPersonaId !== 'undefined')
      ? (personas.find(p => p.id === currentPersonaId)?.name || '角色')
      : '角色';

    for (const rule of rules) {
      if (!rule || rule.disabled) continue;
      const isDisplay = Boolean(rule.markdown_only) || (!rule.markdown_only && !rule.prompt_only);
      if (!isDisplay) continue;
      if (rule.scope === 'preset' && rule.preset_id !== activePid) continue;
      const placement = Array.isArray(rule.placement) && rule.placement.length ? rule.placement : [2];
      if (!placement.includes(place)) continue;
      if (rule.min_depth != null && depth < rule.min_depth) continue;
      if (rule.max_depth != null && depth > rule.max_depth) continue;
      out = applyRegexRule(out, rule, { charName: personaName, userName: '你' });
    }
    return out;
  }

  function refreshDialogueDisplay() {
    if (document.body?.classList?.contains('novel-mode')) return;
    if (typeof renderMessages === 'function' && typeof currentMessages !== 'undefined' && currentMessages.length) {
      renderMessages();
    }
  }

  /* ══════════════════════════════════════════════════
     数据加载
     ══════════════════════════════════════════════════ */
  async function loadAll() {
    const [pData, rData] = await Promise.all([
      req('/api/theater/presets'),
      req('/api/theater/regex-rules'),
    ]);
    state.presets = pData.presets || [];
    state.modelDefaults = pData.model_defaults || {};
    state.regexRules = rData.rules || [];
    return state;
  }

  async function selectPreset(id, force = false) {
    if (!force && !confirmDiscard()) { render(); return; }
    state.dirty = false;
    state.preview = null;
    if (!id) {
      state.current = null;
      state.inspection = null;
      render();
      return;
    }
    const data = await req(`/api/theater/presets/${encodeURIComponent(id)}`);
    state.current = data.preset;
    state.inspection = data.inspection;
    render();
    schedulePreview(true);
  }

  function schedulePreview(immediate = false) {
    clearTimeout(previewTimer);
    if (!state.current) return;
    const run = async () => {
      const seq = ++previewSeq;
      try {
        const res = await req('/api/theater/presets/preview', 'POST', {
          preset: state.current,
          persona_id: typeof currentPersonaId !== 'undefined' ? currentPersonaId : '',
          conv_id: typeof currentConvId !== 'undefined' ? (currentConvId || '') : '',
          sample_input: state.sampleInput,
        });
        if (seq !== previewSeq) return;
        state.preview = res;
        if (res.inspection) state.inspection = res.inspection;
        updatePreviewDom();
      } catch (_) {}
    };
    if (immediate) run();
    else previewTimer = setTimeout(run, 180);
  }

  /* ══════════════════════════════════════════════════
     弹窗 UI 渲染
     ══════════════════════════════════════════════════ */
  function dialog() {
    let d = document.getElementById('presetDialog');
    if (!d) {
      document.body.insertAdjacentHTML('beforeend', '<dialog class="studio-dialog preset-dialog" id="presetDialog" aria-labelledby="presetDialogTitle"></dialog>');
      d = document.getElementById('presetDialog');
      d.addEventListener('cancel', e => { if (!confirmDiscard()) e.preventDefault(); });
      d.addEventListener('input', onInput);
      d.addEventListener('change', onChange);
    }
    return d;
  }

  function confirmDiscard() {
    return !state.dirty || confirm('当前预设还有未保存的修改，放弃修改？');
  }

  function updateStatusLabel() {
    const el = document.getElementById('presetStatus');
    if (el) el.textContent = state.dirty ? '未保存修改' : '';
  }

  function updatePreviewDom() {
    const pv = state.preview;
    const statEl = document.getElementById('presetPreviewStats');
    const stBox = document.getElementById('presetPreviewStatic');
    const dyBox = document.getElementById('presetPreviewDynamic');
    const warnEl = document.getElementById('presetPreviewNotices');
    if (!pv || !stBox || !dyBox) return;
    if (statEl) {
      statEl.textContent = `约 ${pv.estimated_tokens || 0} tokens · 稳定 ${pv.static_chars || 0} 字 / 尾部 ${pv.dynamic_chars || 0} 字`;
    }
    stBox.textContent = pv.static_text || '（无稳定前段文本）';
    dyBox.textContent = pv.dynamic_text || '（无尾部动态文本）';
    if (warnEl) {
      const notes = [];
      if (pv.ejs_skipped?.length) notes.push(`已跳过 ${pv.ejs_skipped.length} 条含 EJS 脚本段`);
      if (pv.unknown_macros?.length) notes.push(`保留未识别宏：${pv.unknown_macros.slice(0, 5).join('、')}`);
      if (pv.limit_hit) notes.push('宏展开达到上限，已安全截断');
      warnEl.textContent = notes.join('；');
    }
  }

  function renderAuditBanner() {
    const ins = state.inspection;
    if (!ins || !state.current) return '';
    const w = ins.enabled_warnings || {};
    const pills = [];
    if (w.jailbreak) pills.push(`<span class="preset-badge warn">破甲 / CoT 外壳 ${w.jailbreak} 条</span>`);
    if (w.format_tags) pills.push(`<span class="preset-badge warn">强制格式标签 ${w.format_tags} 条</span>`);
    if (w.nsfw) pills.push(`<span class="preset-badge info">限制级描写 ${w.nsfw} 条</span>`);
    if (w.hijack_user) pills.push(`<span class="preset-badge info">含 AI 抢话规则 ${w.hijack_user} 条</span>`);
    if (w.ejs) pills.push(`<span class="preset-badge warn">含 EJS 脚本 ${w.ejs} 条（不执行）</span>`);
    if (w.role_assistant) pills.push(`<span class="preset-badge warn">助手预填开场 ${w.role_assistant} 条</span>`);
    if (!pills.length) pills.push('<span class="preset-badge info">已开启条目干净，无风险外壳</span>');

    return `<div class="preset-audit">
      <div class="preset-audit-head">
        <span>已开启 <strong>${ins.enabled_count}</strong> / ${ins.total_entries} 项（含正文 <strong>${ins.effective_count}</strong> 条）</span>
        <div class="preset-audit-actions">
          ${(w.jailbreak || w.format_tags || w.ejs || w.role_assistant) ? '<button type="button" class="studio-btn" data-act="mute-shells">一键关闭破甲与强制标签</button>' : ''}
          ${w.nsfw ? '<button type="button" class="studio-btn" data-act="mute-nsfw">一键关闭限制级条目</button>' : ''}
        </div>
      </div>
      <div class="preset-badges">${pills.join('')}</div>
    </div>`;
  }

  function filteredItems() {
    const items = state.inspection?.items || [];
    const q = state.search.trim().toLowerCase();
    return items.map((info, idx) => ({ info, raw: state.current.prompts[idx], idx }))
      .filter(({ info }) => {
        if (!info || info.is_marker) return false;
        if (state.filter === 'enabled' && !info.enabled) return false;
        if (state.filter !== 'enabled' && state.filter !== 'all' && info.category !== state.filter) return false;
        if (q && !info.name.toLowerCase().includes(q) && !info.preview.toLowerCase().includes(q)) return false;
        return true;
      });
  }

  function renderPresetTab() {
    const p = state.current;
    const conv = currentConv();
    const model = currentModel();
    const modelDefId = (model && state.modelDefaults[model]) || '';
    const modelDefName = state.presets.find(x => x.id === modelDefId)?.name || '未绑定';
    const options = state.presets.map(x =>
      `<option value="${esc(x.id)}" ${p && x.id === p.id ? 'selected' : ''}>${esc(x.name)}（${x.effective_count}/${x.entry_count} 条）</option>`
    ).join('');

    const convSelectOpts = [
      `<option value="" ${!conv?.preset_id ? 'selected' : ''}>跟随当前模型默认（${esc(modelDefName)}）</option>`,
      `<option value="__none__" ${conv?.preset_id === '__none__' ? 'selected' : ''}>本剧场不使用预设</option>`,
      ...state.presets.map(x => `<option value="${esc(x.id)}" ${conv?.preset_id === x.id ? 'selected' : ''}>固定使用：${esc(x.name)}</option>`),
    ].join('');

    const bindBar = `<div class="preset-bind-bar">
      <label>当前剧场${conv ? `「${esc(conv.title)}」` : ''}
        <select data-bind="conv" ${conv ? '' : 'disabled'}>${convSelectOpts}</select>
      </label>
      ${p ? `<label><input type="checkbox" data-bind="model-default" ${!model ? 'disabled' : ''} ${model && modelDefId === p.id ? 'checked' : ''}> 设为模型「${esc(model || '未选')}」默认预设</label>` : ''}
    </div>`;

    let body = '<p class="field-help">还没有文风预设。可以直接点击「导入 ST 预设」上传从网上下载的 SillyTavern `.json` 预设，或点「新建」。</p>';
    if (p) {
      const rows = filteredItems().map(({ info, raw, idx }) => {
        const flagBadges = (info.flags || []).map(f => `<span class="preset-badge ${esc(f.level)}">${esc(f.label)}</span>`).join('');
        return `<div class="preset-entry ${info.enabled ? '' : 'is-off'}" data-idx="${idx}">
          <div class="preset-entry-row">
            <input type="checkbox" data-entry-toggle="${idx}" ${info.enabled ? 'checked' : ''} aria-label="启用 ${esc(info.name)}">
            <div class="preset-entry-main">
              <div class="preset-entry-top">
                <span class="preset-entry-name">${esc(info.name)}</span>
                <span class="preset-badge cat">${esc(info.category_label)}</span>
                ${flagBadges}
                <span class="preset-entry-meta">${esc(info.role)} · ${info.chars} 字</span>
              </div>
              ${info.preview ? `<div class="preset-entry-preview">${esc(info.preview)}</div>` : ''}
              <details>
                <summary>查看 / 编辑正文</summary>
                <textarea data-entry-content="${idx}">${esc(raw?.content || '')}</textarea>
              </details>
            </div>
          </div>
        </div>`;
      }).join('') || '<p class="field-help">当前筛选条件下没有条目。</p>';

      const chips = CATEGORY_ORDER.map(([key, label]) =>
        `<button type="button" class="preset-chip ${state.filter === key ? 'active' : ''}" data-filter="${key}">${esc(label)}</button>`
      ).join('');

      body = `
        <div class="lore-grid">
          <label>预设名称<input data-preset="name" maxlength="120" value="${esc(p.name)}"></label>
          <label>备注说明<input data-preset="description" maxlength="2000" value="${esc(p.description || '')}"></label>
        </div>
        ${renderAuditBanner()}
        <div class="preset-filters">${chips}<input type="search" class="preset-search" id="presetSearch" placeholder="搜索条目名或内容…" value="${esc(state.search)}"></div>
        <div class="preset-split">
          <div class="preset-pane">
            <div class="preset-pane-title"><strong>中文体检清单（勾选要发给 AI 的条目）</strong><button type="button" class="studio-btn" data-act="add-prompt">＋ 加一条</button></div>
            ${rows}
          </div>
          <div class="preset-pane">
            <div class="preset-pane-title"><strong>最终发给 AI 的预览（宏已展开）</strong><span id="presetPreviewStats">计算中…</span></div>
            <div class="preset-preview-label"><span>稳定前缀（命中缓存）</span></div>
            <div class="preset-preview-box" id="presetPreviewStatic">${esc(state.preview?.static_text || '计算中…')}</div>
            <div class="preset-preview-label"><span>本轮动态尾部（贴近最新消息）</span></div>
            <div class="preset-preview-box" id="presetPreviewDynamic">${esc(state.preview?.dynamic_text || '')}</div>
            <div class="field-help" id="presetPreviewNotices"></div>
            <label>模拟用户最后一句（用于测试 {{lastMessage}}）<textarea class="preset-test-input" id="presetSampleInput" rows="2" placeholder="可选：输入一句话测试动态宏">${esc(state.sampleInput)}</textarea></label>
          </div>
        </div>`;
    }

    return `
      <div class="preset-toolbar">
        <select id="presetSelect" aria-label="选择文风预设" ${state.presets.length ? '' : 'disabled'}>${options}</select>
        <button type="button" class="studio-btn" data-act="new-preset">新建</button>
        <button type="button" class="studio-btn" data-act="import-preset">导入 ST 预设</button>
        <button type="button" class="studio-btn" data-act="export-preset" ${p ? '' : 'disabled'}>导出</button>
        <button type="button" class="studio-btn quiet" data-act="del-preset" ${p ? '' : 'disabled'}>删除</button>
        <input type="file" id="presetImportFile" accept=".json,application/json" hidden>
      </div>
      ${bindBar}
      ${body}`;
  }

  function ruleModeLabel(r) {
    if (r.markdown_only && !r.prompt_only) return '仅改显示（不改朗读/导出）';
    if (r.prompt_only && !r.markdown_only) return '仅改发给 AI 的上下文';
    return '显示 + 上下文同时清洗';
  }

  function renderRegexTab() {
    const rules = state.regexRules.filter(r => {
      if (state.regexFilter === 'global') return r.scope === 'global';
      if (state.regexFilter === 'preset') return state.current ? r.preset_id === state.current.id : r.scope === 'preset';
      return true;
    });

    const cards = rules.map(r => {
      const presetName = r.preset_id ? (state.presets.find(p => p.id === r.preset_id)?.name || '关联预设') : '';
      const scopeText = r.scope === 'preset' ? `跟随预设「${presetName}」` : '全局生效';
      const testOut = state.regexTestOut[r.id];
      return `<div class="regex-card" data-rule-id="${esc(r.id)}">
        <div class="regex-card-head">
          <input type="checkbox" data-rx-toggle="${esc(r.id)}" ${r.disabled ? '' : 'checked'} aria-label="启用 ${esc(r.name)}">
          <span class="regex-card-title">${esc(r.name)}</span>
          <span class="preset-badge info">${esc(ruleModeLabel(r))}</span>
          <span class="preset-badge cat">${esc(scopeText)}</span>
        </div>
        <details style="margin-top:6px;">
          <summary style="cursor:pointer;font-size:12px;color:var(--accent2);">编辑规则 / 试一试</summary>
          <div class="regex-grid">
            <label>名称<input data-rx="name" value="${esc(r.name)}"></label>
            <label>查找正则（如 /&lt;thinking&gt;[\\s\\S]*?&lt;\\/thinking&gt;/gi）<input data-rx="find_regex" value="${esc(r.find_regex)}"></label>
          </div>
          <label>替换为（支持 $1、$&、{{match}}，留空表示删除）<textarea data-rx="replace_string" rows="2">${esc(r.replace_string || '')}</textarea></label>
          <div class="regex-grid">
            <label>生效深度范围（空 = 不限，0 = 最新一条）<div style="display:flex;gap:6px;"><input type="number" data-rx="min_depth" placeholder="最小" value="${r.min_depth ?? ''}"><input type="number" data-rx="max_depth" placeholder="最大" value="${r.max_depth ?? ''}"></div></label>
            <label>作用域<select data-rx="scope">
              <option value="global" ${r.scope === 'global' ? 'selected' : ''}>全局（所有剧场）</option>
              ${state.current ? `<option value="preset" ${r.scope === 'preset' ? 'selected' : ''}>仅跟随当前预设「${esc(state.current.name)}」</option>` : ''}
            </select></label>
          </div>
          <div class="regex-checks">
            <label><input type="checkbox" data-rx-place="1" ${(r.placement || []).includes(1) ? 'checked' : ''}> 作用在用户消息</label>
            <label><input type="checkbox" data-rx-place="2" ${(r.placement || [2]).includes(2) ? 'checked' : ''}> 作用在 AI 回复</label>
            <label><input type="checkbox" data-rx="markdown_only" ${r.markdown_only ? 'checked' : ''}> 仅改显示（不改朗读/导出）</label>
            <label><input type="checkbox" data-rx="prompt_only" ${r.prompt_only ? 'checked' : ''}> 仅改发给 AI</label>
          </div>
          <div class="regex-card-actions">
            <button type="button" class="studio-btn quiet" data-rx-act="delete">删除</button>
            <button type="button" class="studio-btn primary" data-rx-act="save">保存规则</button>
          </div>
          <div class="regex-test-box">
            <textarea data-rx-test-in placeholder="输入测试文本点试一试…"></textarea>
            <button type="button" class="studio-btn" data-rx-act="test" style="margin-top:4px;">试一试</button>
            ${testOut !== undefined ? `<div class="regex-test-out">${esc(testOut)}</div>` : ''}
          </div>
        </details>
      </div>`;
    }).join('') || '<p class="field-help">还没有纯文本正则规则。可以新建，或导入 SillyTavern 正则 JSON（只保留纯文本清洗，自动过滤 HTML/JS 美化块）。</p>';

    return `
      <div class="preset-toolbar">
        <button type="button" class="studio-btn" data-act="new-regex">＋ 新建正则</button>
        <button type="button" class="studio-btn" data-act="import-regex">导入 ST 正则</button>
        <select id="regexScopeFilter" style="max-width:200px;">
          <option value="all" ${state.regexFilter === 'all' ? 'selected' : ''}>全部正则（${state.regexRules.length}）</option>
          <option value="global" ${state.regexFilter === 'global' ? 'selected' : ''}>仅全局</option>
          <option value="preset" ${state.regexFilter === 'preset' ? 'selected' : ''}>仅当前预设关联</option>
        </select>
        <input type="file" id="regexImportFile" accept=".json,application/json" hidden>
      </div>
      <p class="field-help">展示侧正则只改屏幕看到的内容；复制、TTS 语音合成和 Word/TXT 导出始终使用纯净原文。</p>
      <div class="regex-list">${cards}</div>`;
  }

  function render() {
    const d = dialog();
    const content = state.tab === 'preset' ? renderPresetTab() : renderRegexTab();
    d.innerHTML = `<form method="dialog" onsubmit="return false">
      <header>
        <h2 id="presetDialogTitle">预设与纯文本正则</h2>
        <button type="button" class="studio-btn quiet" data-act="close" aria-label="关闭">✕</button>
      </header>
      <div class="preset-tabs">
        <button type="button" class="preset-tab ${state.tab === 'preset' ? 'active' : ''}" data-tab="preset">文风预设</button>
        <button type="button" class="preset-tab ${state.tab === 'regex' ? 'active' : ''}" data-tab="regex">纯文本正则（${state.regexRules.length}）</button>
      </div>
      ${content}
      <footer>
        <span class="preset-status" id="presetStatus">${state.dirty ? '未保存修改' : ''}</span>
        <button type="button" class="studio-btn" data-act="close">关闭</button>
        ${state.tab === 'preset' ? `<button type="button" class="studio-btn primary" data-act="save-preset" ${state.current && !state.busy ? '' : 'disabled'}>保存预设</button>` : ''}
      </footer>
    </form>`;

    d.querySelectorAll('[data-act]').forEach(el => el.addEventListener('click', onAction));
    d.querySelectorAll('[data-tab]').forEach(el => el.addEventListener('click', () => {
      state.tab = el.dataset.tab;
      render();
      if (state.tab === 'preset' && state.current) schedulePreview(true);
    }));
    d.querySelectorAll('[data-filter]').forEach(el => el.addEventListener('click', () => {
      state.filter = el.dataset.filter;
      render();
      updatePreviewDom();
    }));
    d.querySelectorAll('[data-rx-act]').forEach(el => el.addEventListener('click', onRegexCardAction));
    d.querySelector('#presetSelect')?.addEventListener('change', e => { e.stopPropagation(); selectPreset(e.target.value); });
    d.querySelector('#presetImportFile')?.addEventListener('change', e => { e.stopPropagation(); importPresetFile(e.target); });
    d.querySelector('#regexImportFile')?.addEventListener('change', e => { e.stopPropagation(); importRegexFile(e.target); });
    d.querySelector('#regexScopeFilter')?.addEventListener('change', e => { state.regexFilter = e.target.value; render(); });
    if (state.tab === 'preset' && state.preview) updatePreviewDom();
  }

  /* ══════════════════════════════════════════════════
     事件处理
     ══════════════════════════════════════════════════ */
  function onInput(e) {
    const t = e.target;
    if (t.id === 'presetSearch') {
      state.search = t.value;
      const pos = t.selectionStart;
      render();
      const s = document.getElementById('presetSearch');
      if (s) { s.focus(); s.setSelectionRange(pos, pos); }
      return;
    }
    if (t.id === 'presetSampleInput') {
      state.sampleInput = t.value;
      schedulePreview();
      return;
    }
    if (state.current && t.dataset.preset) {
      state.current[t.dataset.preset] = t.value;
      state.dirty = true;
      updateStatusLabel();
      return;
    }
    if (state.current && t.dataset.entryContent !== undefined) {
      const idx = Number(t.dataset.entryContent);
      if (state.current.prompts[idx]) {
        state.current.prompts[idx].content = t.value;
        state.dirty = true;
        updateStatusLabel();
        schedulePreview();
      }
    }
  }

  async function onChange(e) {
    const t = e.target;
    if (t.dataset.bind === 'conv') {
      const conv = currentConv();
      if (!conv) return;
      const pid = t.value;
      try {
        await req(`/api/theater/conversations/${encodeURIComponent(conv.id)}`, 'PUT', { preset_id: pid });
        conv.preset_id = pid;
        refreshDialogueDisplay();
        toast(pid === '__none__' ? '已关闭本剧场预设' : (pid ? '已为本剧场选用该预设' : '已设为跟随模型默认'));
      } catch (err) {
        toast('设置失败：' + err.message);
        render();
      }
      return;
    }
    if (t.dataset.bind === 'model-default') {
      const model = currentModel();
      if (!model || !state.current) return;
      try {
        const res = await req('/api/theater/presets/model-default', 'PUT', {
          model,
          preset_id: t.checked ? state.current.id : '',
        });
        state.modelDefaults = res.model_defaults || {};
        refreshDialogueDisplay();
        toast(t.checked ? `已设为「${model}」默认预设` : `已取消「${model}」默认预设`);
      } catch (err) {
        t.checked = !t.checked;
        toast('绑定失败：' + err.message);
      }
      return;
    }
    if (state.current && t.dataset.entryToggle !== undefined) {
      const idx = Number(t.dataset.entryToggle);
      if (state.current.prompts[idx]) {
        state.current.prompts[idx].enabled = t.checked;
        state.dirty = true;
        updateStatusLabel();
        const row = t.closest('.preset-entry');
        if (row) row.classList.toggle('is-off', !t.checked);
        schedulePreview(true);
      }
      return;
    }
    if (t.dataset.rxToggle) {
      const rid = t.dataset.rxToggle;
      const rule = state.regexRules.find(x => x.id === rid);
      if (!rule) return;
      try {
        const saved = await req(`/api/theater/regex-rules/${encodeURIComponent(rid)}`, 'PUT', { disabled: !t.checked });
        Object.assign(rule, saved);
        refreshDialogueDisplay();
        toast(t.checked ? '已启用正则' : '已停用正则');
      } catch (err) {
        t.checked = !t.checked;
        toast('更新失败：' + err.message);
      }
    }
  }

  async function onAction(e) {
    const act = e.currentTarget.dataset.act;
    if (state.busy) return;
    try {
      if (act === 'close') {
        if (confirmDiscard()) { state.dirty = false; dialog().close(); }
      } else if (act === 'new-preset') {
        if (!confirmDiscard()) return;
        const name = prompt('新文风预设的名称', '我的文风预设');
        if (name === null) return;
        const res = await req('/api/theater/presets', 'POST', {
          name,
          prompts: [{ identifier: 'style_main', name: '文风要求', role: 'system', enabled: true, content: '' }],
        });
        await loadAll();
        state.current = res.preset;
        state.inspection = res.inspection;
        state.dirty = false;
        state.filter = 'all';
        render();
        schedulePreview(true);
      } else if (act === 'import-preset') {
        if (confirmDiscard()) dialog().querySelector('#presetImportFile')?.click();
      } else if (act === 'export-preset') {
        if (!state.current) return;
        if (state.dirty) { toast('先保存再导出'); return; }
        const a = document.createElement('a');
        a.href = `/api/theater/presets/${encodeURIComponent(state.current.id)}/export`;
        a.download = `${state.current.name || 'preset'}.json`;
        document.body.appendChild(a); a.click(); a.remove();
      } else if (act === 'del-preset') {
        if (!state.current) return;
        if (!confirm(`删除预设「${state.current.name}」？关联的预设级正则和模型默认绑定也会清理。`)) return;
        await req(`/api/theater/presets/${encodeURIComponent(state.current.id)}`, 'DELETE');
        await loadAll();
        state.dirty = false;
        await selectPreset(state.presets[0]?.id || '', true);
        refreshDialogueDisplay();
        toast('已删除预设');
      } else if (act === 'save-preset') {
        await savePreset();
      } else if (act === 'add-prompt') {
        if (!state.current) return;
        state.current.prompts.push({
          identifier: 'custom_' + Date.now(),
          name: '新文风规则',
          role: 'system',
          enabled: true,
          is_marker: false,
          content: '',
          injection_position: 0,
          injection_depth: 4,
          injection_order: 100,
        });
        state.dirty = true;
        state.filter = 'all';
        const res = await req('/api/theater/presets/preview', 'POST', { preset: state.current });
        state.preview = res;
        state.inspection = res.inspection;
        render();
      } else if (act === 'mute-shells' || act === 'mute-nsfw') {
        if (!state.current || !state.inspection) return;
        const targets = act === 'mute-shells' ? new Set(['jailbreak', 'format_tags', 'ejs', 'role_assistant']) : new Set(['nsfw']);
        let changed = 0;
        state.inspection.items.forEach((info, idx) => {
          if (info.enabled && (info.flags || []).some(f => targets.has(f.id))) {
            state.current.prompts[idx].enabled = false;
            changed++;
          }
        });
        if (changed) {
          state.dirty = true;
          const res = await req('/api/theater/presets/preview', 'POST', { preset: state.current });
          state.preview = res;
          state.inspection = res.inspection;
          render();
          toast(`已关闭 ${changed} 项（记得点「保存预设」）`);
        }
      } else if (act === 'new-regex') {
        const name = prompt('新正则名称', '隐藏思考标签');
        if (name === null) return;
        await req('/api/theater/regex-rules', 'POST', {
          name,
          find_regex: '/<thinking>[\\s\\S]*?<\\/thinking>/gi',
          replace_string: '',
          placement: [2],
          markdown_only: true,
          prompt_only: false,
          scope: 'global',
        });
        await loadAll();
        render();
        refreshDialogueDisplay();
        toast('已新建正则规则');
      } else if (act === 'import-regex') {
        dialog().querySelector('#regexImportFile')?.click();
      }
    } catch (err) {
      toast(err.message || '操作失败');
    }
  }

  async function onRegexCardAction(e) {
    const act = e.currentTarget.dataset.rxAct;
    const card = e.currentTarget.closest('.regex-card');
    const rid = card?.dataset.ruleId;
    if (!card || !rid) return;

    const getVal = sel => card.querySelector(sel)?.value ?? '';
    const getBool = sel => Boolean(card.querySelector(sel)?.checked);
    const placement = [];
    if (getBool('[data-rx-place="1"]')) placement.push(1);
    if (getBool('[data-rx-place="2"]')) placement.push(2);

    try {
      if (act === 'save') {
        const minD = getVal('[data-rx="min_depth"]');
        const maxD = getVal('[data-rx="max_depth"]');
        const scope = getVal('[data-rx="scope"]') || 'global';
        const payload = {
          name: getVal('[data-rx="name"]'),
          find_regex: getVal('[data-rx="find_regex"]'),
          replace_string: getVal('[data-rx="replace_string"]'),
          min_depth: minD === '' ? null : Number(minD),
          max_depth: maxD === '' ? null : Number(maxD),
          placement: placement.length ? placement : [2],
          markdown_only: getBool('[data-rx="markdown_only"]'),
          prompt_only: getBool('[data-rx="prompt_only"]'),
          scope,
          preset_id: scope === 'preset' ? (state.current?.id || '') : '',
        };
        const saved = await req(`/api/theater/regex-rules/${encodeURIComponent(rid)}`, 'PUT', payload);
        const idx = state.regexRules.findIndex(x => x.id === rid);
        if (idx >= 0) state.regexRules[idx] = saved;
        render();
        refreshDialogueDisplay();
        toast('正则已保存');
      } else if (act === 'delete') {
        if (!confirm('删除这条正则规则？')) return;
        await req(`/api/theater/regex-rules/${encodeURIComponent(rid)}`, 'DELETE');
        state.regexRules = state.regexRules.filter(x => x.id !== rid);
        render();
        refreshDialogueDisplay();
        toast('已删除');
      } else if (act === 'test') {
        const text = getVal('[data-rx-test-in]');
        const res = await req('/api/theater/regex-rules/test', 'POST', {
          find_regex: getVal('[data-rx="find_regex"]'),
          replace_string: getVal('[data-rx="replace_string"]'),
          markdown_only: getBool('[data-rx="markdown_only"]'),
          prompt_only: getBool('[data-rx="prompt_only"]'),
          text,
        });
        state.regexTestOut[rid] = res.error ? `错误：${res.error}` : (res.matched ? res.output : `（未命中）${res.output}`);
        const outEl = card.querySelector('.regex-test-out');
        if (outEl) outEl.textContent = state.regexTestOut[rid];
        else {
          card.querySelector('.regex-test-box')?.insertAdjacentHTML('beforeend', `<div class="regex-test-out">${esc(state.regexTestOut[rid])}</div>`);
        }
      }
    } catch (err) {
      toast(err.message || '操作失败');
    }
  }

  async function savePreset() {
    if (!state.current) return;
    state.busy = true;
    try {
      const saved = await req(`/api/theater/presets/${encodeURIComponent(state.current.id)}`, 'PUT', {
        name: state.current.name,
        description: state.current.description,
        prompts: state.current.prompts,
      });
      state.current = saved.preset;
      state.inspection = saved.inspection;
      state.dirty = false;
      await loadAll();
      render();
      schedulePreview(true);
      toast('预设已保存');
    } finally {
      state.busy = false;
    }
  }

  async function importPresetFile(input) {
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    const fd = new FormData();
    fd.append('file', file);
    state.busy = true;
    try {
      const res = await req('/api/theater/presets/import', 'POST', fd, true);
      await loadAll();
      state.busy = false;
      state.current = res.preset;
      state.inspection = res.inspection;
      state.dirty = false;
      state.tab = 'preset';
      state.filter = 'enabled';
      render();
      schedulePreview(true);
      showImportReport(res);
    } catch (err) {
      toast('导入失败：' + err.message);
    } finally {
      state.busy = false;
    }
  }

  async function importRegexFile(input) {
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    const fd = new FormData();
    fd.append('file', file);
    try {
      const res = await req('/api/theater/regex-rules/import', 'POST', fd, true);
      await loadAll();
      render();
      refreshDialogueDisplay();
      const droppedCount = (res.dropped || []).length;
      toast(`已导入 ${res.imported.length} 条纯文本正则` + (droppedCount ? `（跳过 ${droppedCount} 条 HTML/脚本规则）` : ''));
    } catch (err) {
      toast('导入失败：' + err.message);
    }
  }

  function showImportReport(data) {
    let d = document.getElementById('presetImportResult');
    if (!d) {
      document.body.insertAdjacentHTML('beforeend', '<dialog class="studio-dialog" id="presetImportResult"></dialog>');
      d = document.getElementById('presetImportResult');
    }
    const ins = data.inspection || {};
    const w = ins.enabled_warnings || {};
    const warnLines = [];
    if (w.jailbreak) warnLines.push(`破甲 / CoT 外壳：${w.jailbreak} 条`);
    if (w.format_tags) warnLines.push(`强制输出标签（如 <now_plot>/<draft>）：${w.format_tags} 条`);
    if (w.nsfw) warnLines.push(`限制级描写规则：${w.nsfw} 条`);
    if (w.hijack_user) warnLines.push(`AI 抢话规则：${w.hijack_user} 条`);
    if (w.ejs) warnLines.push(`含 EJS 脚本：${w.ejs} 条（运行时跳过）`);
    const listHtml = arr => arr?.length ? `<ul>${arr.map(x => `<li>${esc(x)}</li>`).join('')}</ul>` : '<p class="field-help">无</p>';

    d.innerHTML = `<form method="dialog"><header><h2>ST 预设已导入</h2><button class="studio-btn quiet" value="cancel" aria-label="关闭">✕</button></header>
      <p>已导入预设「<b>${esc(data.preset?.name || '')}</b>」：共 ${ins.total_entries || 0} 条，当前开启 ${ins.enabled_count || 0} 条（含有效正文 ${ins.effective_count || 0} 条）。</p>
      <p>提取了 <b>${(data.regex_rules || []).length}</b> 条纯文本清洗正则（默认挂载到该预设）。</p>
      <label>体检提醒（可在清单里一键关掉不想要的部分）</label>${listHtml(warnLines)}
      <label>已自动跳过（不执行脚本 / 美化卡片）</label>${listHtml(data.dropped || [])}
      ${(data.notes || []).length ? `<label>说明</label>${listHtml(data.notes)}` : ''}
      <footer><button class="studio-btn primary" value="ok">进入体检清单勾选</button></footer></form>`;
    d.showModal();
  }

  async function open(tab = 'preset') {
    try {
      state.tab = tab;
      await loadAll();
      const want = state.current?.id || resolvedPresetIdForCurrent() || state.presets[0]?.id || '';
      state.dirty = false;
      if (want && state.presets.some(p => p.id === want)) {
        const data = await req(`/api/theater/presets/${encodeURIComponent(want)}`);
        state.current = data.preset;
        state.inspection = data.inspection;
      } else {
        state.current = null;
        state.inspection = null;
      }
      render();
      document.getElementById('studioMenu')?.removeAttribute('open');
      if (!dialog().open) dialog().showModal();
      if (state.current && state.tab === 'preset') schedulePreview(true);
    } catch (err) {
      toast('打开预设管理失败：' + err.message);
    }
  }

  function mount() {
    const basics = document.querySelector('.studio-menu-basics');
    if (basics && !document.getElementById('presetMenuBtn')) {
      basics.insertAdjacentHTML('beforeend', '<button type="button" class="studio-btn" id="presetMenuBtn" title="导入 SillyTavern 文风预设与纯文本清洗正则">预设与正则</button>');
      document.getElementById('presetMenuBtn').addEventListener('click', () => open('preset'));
    }
    loadAll().then(() => {
      if (state.regexRules.some(r => !r.disabled && (r.markdown_only || (!r.markdown_only && !r.prompt_only)))) {
        refreshDialogueDisplay();
      }
    }).catch(() => {});
  }

  return {
    open,
    mount,
    formatDisplay,
    compileRegex,
    applyRegexRule,
    _esc: esc,
    _state: state,
  };
})();
TheaterPreset.mount();
