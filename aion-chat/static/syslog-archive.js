(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  }
  root.SysLogArchive = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const ARCHIVE_CLEAR_PHRASE = 'CLEAR_ARCHIVE';

  const HOST_CONFIGS = {
    private: {
      modalId: 'sysLogModal',
      tabsId: 'sysLogModeTabs',
      cachePaneId: 'sysLogCachePane',
      archivePaneId: 'sysLogArchivePane',
      cacheActionsId: 'sysLogCacheActions',
      archiveActionsId: 'sysLogArchiveActions',
    },
    chatroom: {
      modalId: 'crSysLogModal',
      tabsId: 'crSysLogModeTabs',
      cachePaneId: 'crSysLogCachePane',
      archivePaneId: 'crSysLogArchivePane',
      cacheActionsId: 'crSysLogCacheActions',
      archiveActionsId: 'crSysLogArchiveActions',
    },
  };

  const _hosts = Object.create(null);
  const _states = Object.create(null);
  const _boundPanes = typeof WeakSet === 'function' ? new WeakSet() : null;

  function _esc(v) {
    return String(v ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function _json(v) {
    if (v === null || v === undefined) return '';
    if (typeof v === 'string') return v;
    try { return JSON.stringify(v, null, 2); } catch (_) { return String(v); }
  }

  function _pad2(n) {
    return String(n).padStart(2, '0');
  }

  function formatTimestamp(ts) {
    if (ts === null || ts === undefined || ts === '' || Number.isNaN(Number(ts))) return 'unknown';
    const d = new Date(Number(ts) * 1000);
    if (Number.isNaN(d.getTime())) return 'unknown';
    return `${d.getFullYear()}-${_pad2(d.getMonth() + 1)}-${_pad2(d.getDate())} ${_pad2(d.getHours())}:${_pad2(d.getMinutes())}:${_pad2(d.getSeconds())}`;
  }

  function formatLocalDateTimeInput(ts) {
    if (ts === null || ts === undefined || Number.isNaN(Number(ts))) return '';
    const d = new Date(Number(ts) * 1000);
    if (Number.isNaN(d.getTime())) return '';
    return `${d.getFullYear()}-${_pad2(d.getMonth() + 1)}-${_pad2(d.getDate())}T${_pad2(d.getHours())}:${_pad2(d.getMinutes())}`;
  }

  function parseLocalDateTimeToTs(value) {
    const raw = String(value || '').trim();
    if (!raw) return null;
    const ms = Date.parse(raw);
    if (Number.isNaN(ms)) return null;
    return ms / 1000;
  }

  function createDefaultFilters(defaultRoomId) {
    return {
      startDate: '',
      endDate: '',
      scope: defaultRoomId ? 'chatroom' : '',
      conv_id: '',
      room_id: defaultRoomId || '',
      provider: '',
      model: '',
      category: '',
      tool_name: '',
      tool_status: '',
      status: '',
      q: '',
    };
  }

  function _getState(hostName) {
    if (!_states[hostName]) {
      _states[hostName] = {
        mode: 'cache',
        filters: createDefaultFilters(''),
        page: 1,
        page_size: 20,
        total: 0,
        total_pages: 0,
        items: [],
        meta: null,
        filterOptions: null,
        loading: false,
        filtersLoading: false,
        error: '',
        detailCache: Object.create(null),
        detailLoadingId: null,
        expandedIds: new Set(),
        confirmDeleteId: null,
        confirmClearOpen: false,
        clearInput: '',
        clearing: false,
        migrating: false,
        userTouchedRoom: false,
        tasks: [],
        tasksLoading: false,
        tasksError: '',
      };
    }
    return _states[hostName];
  }

  function buildQueryParams(filters, pagination) {
    const f = filters || {};
    const params = new URLSearchParams();
    if (pagination && pagination.includePaging !== false) {
      params.set('page', String(Math.max(1, Number(pagination.page || 1))));
      params.set('page_size', String(Math.min(200, Math.max(1, Number(pagination.page_size || 20)))));
    }
    const startTs = f.start_ts != null ? Number(f.start_ts) : parseLocalDateTimeToTs(f.startDate);
    const endTs = f.end_ts != null ? Number(f.end_ts) : parseLocalDateTimeToTs(f.endDate);
    if (startTs !== null && !Number.isNaN(startTs)) params.set('start_ts', String(startTs));
    if (endTs !== null && !Number.isNaN(endTs)) params.set('end_ts', String(endTs));
    const keys = ['scope', 'conv_id', 'room_id', 'provider', 'model', 'category', 'tool_name', 'tool_status', 'status', 'q'];
    for (const key of keys) {
      const val = String(f[key] || '').trim();
      if (val) params.set(key, val);
    }
    return params;
  }

  function buildExportUrl(format, filters) {
    const fmt = String(format || 'jsonl').toLowerCase() === 'json' ? 'json' : 'jsonl';
    const params = buildQueryParams(filters, { includePaging: false });
    params.set('format', fmt);
    return `/api/system-logs/archive/export?${params.toString()}`;
  }

  function buildClearQueryParams(filters) {
    const f = filters || {};
    const params = new URLSearchParams();
    params.set('confirm', 'true');
    params.set('confirm_phrase', ARCHIVE_CLEAR_PHRASE);
    const endTs = f.end_ts != null ? Number(f.end_ts) : parseLocalDateTimeToTs(f.endDate);
    if (endTs !== null && !Number.isNaN(endTs)) params.set('before_ts', String(endTs));
    for (const key of ['scope', 'conv_id', 'room_id']) {
      const val = String(f[key] || '').trim();
      if (val) params.set(key, val);
    }
    return params;
  }

  function hasLegacyMissingFields(entry) {
    if (!entry || typeof entry !== 'object') return false;
    return !entry.runtime_info || !entry.generation_params || entry.tool_executions == null;
  }

  function _formatLegacyUnknownHtml(entry) {
    const missing = [];
    if (!entry.runtime_info) {
      missing.push(['runtime_info', 'unknown（第一阶段前历史记录，保持原样）']);
      missing.push(['model_version', 'unknown']);
      missing.push(['provider', 'unknown']);
    }
    if (!entry.generation_params) missing.push(['generation_params', 'unknown（历史记录未采集）']);
    if (entry.tool_executions === undefined || entry.tool_executions === null) {
      missing.push(['tool_executions', 'unknown（历史记录未采集）']);
    }
    if (!missing.length) return '';
    const rows = missing
      .map(([k, v]) => `<div class="syslog-kv-row"><span class="syslog-kv-k">${_esc(k)}</span><span class="syslog-kv-v">${_esc(v)}</span></div>`)
      .join('');
    return `<details class="syslog-section"><summary class="syslog-section-summary">📜 历史记录缺失字段（保持原样 · 标为 unknown）</summary><div class="syslog-section-body syslog-kv-grid">${rows}</div></details>`;
  }

  function _fallbackDetailHtml(d) {
    const blocks = [];
    if (d.has_error && d.error_text) {
      blocks.push(`<div style="color:#f44336;margin-bottom:8px;word-break:break-all;">⚠️ ${_esc(d.error_text)}</div>`);
    }
    if (d.usage) {
      blocks.push(`<details class="syslog-section"><summary class="syslog-section-summary">🔤 Token 用量</summary><div class="syslog-section-body"><pre class="syslog-tool-pre">${_esc(_json(d.usage))}</pre></div></details>`);
    }
    if (Array.isArray(d.prompt_messages) && d.prompt_messages.length) {
      blocks.push(`<details class="syslog-section"><summary class="syslog-section-summary">📝 完整 Prompt（${d.prompt_messages.length} 条）</summary><div class="syslog-section-body"><pre class="syslog-tool-pre">${_esc(_json(d.prompt_messages))}</pre></div></details>`);
    }
    if (d.reasoning_content) {
      blocks.push(`<details class="syslog-section"><summary class="syslog-section-summary">💭 思考过程</summary><div class="syslog-section-body"><pre class="syslog-tool-pre">${_esc(d.reasoning_content)}</pre></div></details>`);
    }
    const out = d.final_output || d.output_text || (d.output_data != null ? _json(d.output_data) : '');
    if (out) {
      blocks.push(`<details class="syslog-section"><summary class="syslog-section-summary">📤 模型最终输出</summary><div class="syslog-section-body"><pre class="syslog-tool-pre">${_esc(out)}</pre></div></details>`);
    }
    return blocks.join('');
  }

  function _fallbackFormatCopy(d) {
    const lines = [];
    lines.push(`[${d._ts || formatTimestamp(d.started_at)}] ${d.model || '?'}`);
    if (d.log_id) lines.push(`log_id: ${d.log_id}`);
    if (d.conv_id) lines.push(`conv_id: ${d.conv_id}`);
    if (d.room_id) lines.push(`room_id: ${d.room_id}`);
    if (d.status) lines.push(`状态: ${d.status}`);
    if (d.has_error && d.error_text) lines.push(`错误: ${d.error_text}`);
    lines.push(_json(d));
    return lines.join('\n\n');
  }

  function renderDetailHtml(detail, itemMeta, host) {
    if (!detail || typeof detail !== 'object') {
      return '<div class="syslog-empty">未获取到运行现场详情</div>';
    }
    const withTs = detail._ts ? detail : { ...detail, _ts: formatTimestamp(detail.started_at ?? itemMeta?.started_at) };
    const hostBody = host && typeof host.renderDetailHtml === 'function'
      ? host.renderDetailHtml(withTs)
      : _fallbackDetailHtml(withTs);
    const metaRows = [
      ['日志 ID (log_id)', withTs.log_id || itemMeta?.log_id || 'unknown'],
      ['归档范围 (scope)', (itemMeta?.scope || (withTs.room_id ? 'chatroom' : 'private'))],
      ['对话 ID (conv_id)', withTs.conv_id || itemMeta?.conv_id || 'unknown'],
      ['聊天室 (room_id)', withTs.room_id || itemMeta?.room_id || 'unknown'],
      ['开始时间', formatTimestamp(withTs.started_at ?? itemMeta?.started_at)],
      ['结束时间', formatTimestamp(withTs.finished_at ?? itemMeta?.finished_at)],
      ['归档时间', formatTimestamp(itemMeta?.archived_at)],
      ['消息 / 轮次关联', [withTs.msg_id ? `msg=${withTs.msg_id}` : '', withTs.turn_id ? `turn=${withTs.turn_id}` : ''].filter(Boolean).join(' · ') || 'unknown'],
    ];
    const metaHtml = `<details class="syslog-section"><summary class="syslog-section-summary">🗂️ 归档索引与关联信息</summary><div class="syslog-section-body syslog-kv-grid">${
      metaRows.map(([k, v]) => `<div class="syslog-kv-row"><span class="syslog-kv-k">${_esc(k)}</span><span class="syslog-kv-v">${_esc(v)}</span></div>`).join('')
    }</div></details>`;
    const legacyHtml = _formatLegacyUnknownHtml(withTs);
    const rawHtml = `<details class="syslog-section"><summary class="syslog-section-summary">🧾 原始完整 JSON（保留未改写结构）</summary><div class="syslog-section-body"><pre class="syslog-archive-raw">${_esc(_json(detail))}</pre></div></details>`;
    return metaHtml + legacyHtml + hostBody + rawHtml;
  }

  function _renderOptions(list, currentVal, emptyLabel, mapper) {
    const opts = [`<option value="">${_esc(emptyLabel)}</option>`];
    for (const item of list || []) {
      const mapped = mapper ? mapper(item) : { value: String(item), label: String(item) };
      if (!mapped.value) continue;
      const sel = String(currentVal || '') === mapped.value ? ' selected' : '';
      opts.push(`<option value="${_esc(mapped.value)}"${sel}>${_esc(mapped.label)}</option>`);
    }
    return opts.join('');
  }

  function _categoryLabel(cat) {
    return ({
      chat: '主聊天',
      sentinel: '哨兵',
      memory: '记忆',
      voice_asr: '语音',
      tool: '工具',
      proactive: '主动',
      background: '后台',
    })[cat] || cat;
  }

  function _scopeLabel(scope) {
    if (scope === 'chatroom') return '聊天室';
    if (scope === 'private') return '私聊与后台';
    return scope || 'unknown';
  }

  function _statusLabel(status, host) {
    if (host && typeof host.formatStatus === 'function') return host.formatStatus(status);
    return ({ running: '调用中', success: '成功', error: '失败', cancelled: '已中断' })[status] || status || 'unknown';
  }

  function _getDom(hostName) {
    const cfg = HOST_CONFIGS[hostName];
    if (!cfg || typeof document === 'undefined') return null;
    const byId = id => (id ? document.getElementById(id) : null);
    return {
      cfg,
      modal: byId(cfg.modalId),
      tabs: byId(cfg.tabsId),
      cachePane: byId(cfg.cachePaneId),
      archivePane: byId(cfg.archivePaneId),
      cacheActions: byId(cfg.cacheActionsId),
      archiveActions: byId(cfg.archiveActionsId),
    };
  }

  function _syncModeVisibility(hostName) {
    const dom = _getDom(hostName);
    const state = _getState(hostName);
    if (!dom) return;
    const showCache = state.mode === 'cache';
    if (dom.tabs && typeof dom.tabs.querySelectorAll === 'function') {
      dom.tabs.querySelectorAll('[data-mode]').forEach(btn => {
        btn.classList.toggle('active', btn.getAttribute('data-mode') === state.mode);
      });
    }
    if (dom.cachePane) {
      dom.cachePane.classList.toggle('is-hidden', !showCache);
      if (dom.cachePane.style) dom.cachePane.style.display = showCache ? '' : 'none';
    }
    if (dom.archivePane) {
      dom.archivePane.classList.toggle('is-hidden', showCache);
      if (dom.archivePane.style) dom.archivePane.style.display = showCache ? 'none' : '';
    }
    if (dom.cacheActions) {
      dom.cacheActions.classList.toggle('is-hidden', !showCache);
      if (dom.cacheActions.style) dom.cacheActions.style.display = showCache ? '' : 'none';
    }
    if (dom.archiveActions) {
      dom.archiveActions.classList.toggle('is-hidden', showCache);
      if (dom.archiveActions.style) dom.archiveActions.style.display = showCache ? 'none' : '';
    }
  }

  function _notify(hostName, msg) {
    const host = _hosts[hostName];
    if (host && typeof host.toast === 'function') {
      host.toast(msg);
      return;
    }
    if (typeof showToast === 'function') showToast(msg);
    else if (typeof toast === 'function') toast(msg);
    else if (typeof alert === 'function') alert(msg);
  }

  function renderArchivePaneHtml(hostName, state) {
    const host = _hosts[hostName];
    const opts = state.filterOptions || {};
    const meta = state.meta || opts.meta || {};
    const f = state.filters;
    const totalArchived = meta.total_archived != null ? meta.total_archived : state.total;
    const covStart = formatTimestamp(meta.coverage_start_ts);
    const pendingOutbox = meta.pending_outbox != null ? meta.pending_outbox : 0;

    const topBar = `
      <div class="syslog-archive-topbar">
        <div class="syslog-archive-meta-items">
          <span>累计归档 <strong>${_esc(totalArchived)}</strong> 条</span>
          <span>覆盖起点 <strong>${_esc(covStart)}</strong></span>
          <span>待落盘 Outbox <strong>${_esc(pendingOutbox)}</strong></span>
        </div>
        <div class="syslog-archive-actions">
          <button type="button" class="syslog-archive-btn" data-archive-action="refresh">刷新</button>
          <button type="button" class="syslog-archive-btn" data-archive-action="migrate-now" ${state.migrating ? 'disabled' : ''}>${state.migrating ? '迁移校验中...' : '补迁移当前缓存'}</button>
          <button type="button" class="syslog-archive-btn" data-archive-action="export-jsonl">导出 JSONL</button>
          <button type="button" class="syslog-archive-btn" data-archive-action="export-json">导出 JSON</button>
          <button type="button" class="syslog-archive-btn danger" data-archive-action="open-clear">清空档案...</button>
        </div>
      </div>`;

    const filtersBar = `
      <div class="syslog-archive-filters">
        <div class="syslog-archive-filter-row">
          <label class="syslog-archive-field">起
            <input type="datetime-local" class="syslog-archive-input" data-filter-key="startDate" value="${_esc(f.startDate)}">
          </label>
          <label class="syslog-archive-field">止
            <input type="datetime-local" class="syslog-archive-input" data-filter-key="endDate" value="${_esc(f.endDate)}">
          </label>
          <button type="button" class="syslog-archive-preset-btn" data-archive-action="preset-range" data-range="24h">近24小时</button>
          <button type="button" class="syslog-archive-preset-btn" data-archive-action="preset-range" data-range="7d">近7天</button>
          <button type="button" class="syslog-archive-preset-btn" data-archive-action="preset-range" data-range="30d">近30天</button>
          <button type="button" class="syslog-archive-preset-btn" data-archive-action="preset-range" data-range="all">全部时间</button>
          <label class="syslog-archive-field">关键词
            <input type="text" class="syslog-archive-input wide" data-filter-key="q" placeholder="搜索错误/模型/工具/内容" value="${_esc(f.q)}">
          </label>
          <button type="button" class="syslog-archive-btn primary" data-archive-action="apply-filters">筛选</button>
          <button type="button" class="syslog-archive-btn" data-archive-action="reset-filters">重置</button>
        </div>
        <div class="syslog-archive-filter-row">
          <select class="syslog-archive-select" data-filter-key="scope" aria-label="范围筛选">
            <option value="">全部范围</option>
            <option value="private"${f.scope === 'private' ? ' selected' : ''}>主私聊与后台</option>
            <option value="chatroom"${f.scope === 'chatroom' ? ' selected' : ''}>聊天室</option>
          </select>
          <select class="syslog-archive-select" data-filter-key="conv_id" aria-label="对话筛选">
            ${_renderOptions(opts.conversations, f.conv_id, '全部对话', c => ({ value: c.id, label: c.title && c.title !== c.id ? `${c.title} (${c.id})` : c.id }))}
          </select>
          <select class="syslog-archive-select" data-filter-key="room_id" aria-label="聊天室筛选">
            ${_renderOptions(opts.rooms, f.room_id, '全部聊天室', r => ({ value: r.id, label: r.title && r.title !== r.id ? `${r.title} (${r.id})` : r.id }))}
          </select>
          <select class="syslog-archive-select" data-filter-key="provider" aria-label="Provider 筛选">
            ${_renderOptions(opts.providers, f.provider, '全部 Provider')}
          </select>
          <select class="syslog-archive-select" data-filter-key="model" aria-label="模型筛选">
            ${_renderOptions(opts.models, f.model, '全部模型')}
          </select>
          <select class="syslog-archive-select" data-filter-key="category" aria-label="类别筛选">
            ${_renderOptions(opts.categories, f.category, '全部类别', c => ({ value: c, label: _categoryLabel(c) }))}
          </select>
          <select class="syslog-archive-select" data-filter-key="tool_name" aria-label="工具筛选">
            ${_renderOptions(opts.tools, f.tool_name, '全部工具')}
          </select>
          <select class="syslog-archive-select" data-filter-key="tool_status" aria-label="工具执行状态筛选">
            ${_renderOptions(opts.tool_statuses, f.tool_status, '全部工具状态')}
          </select>
          <select class="syslog-archive-select" data-filter-key="status" aria-label="运行状态筛选">
            ${_renderOptions(opts.statuses, f.status, '全部运行状态', s => ({ value: s, label: _statusLabel(s, host) }))}
          </select>
        </div>
      </div>`;

    const hasClearScopeFilter = !!(f.scope || f.conv_id || f.room_id || f.endDate);
    const clearScopeDesc = hasClearScopeFilter
      ? `将仅清除当前选定的范围/对话/聊天室/截止时间条件下的长期档案记录`
      : `将永久清空全部长期归档记录（不可恢复，不影响最近 100 条缓存）`;
    const clearBox = state.confirmClearOpen ? `
      <div class="syslog-archive-clear-box">
        <div>⚠️ <strong>高风险操作确认：</strong>${_esc(clearScopeDesc)}。</div>
        <div class="syslog-archive-clear-controls">
          <span>请输入 <code>${ARCHIVE_CLEAR_PHRASE}</code> 确认：</span>
          <input type="text" class="syslog-archive-input" data-clear-input="true" value="${_esc(state.clearInput)}" placeholder="${ARCHIVE_CLEAR_PHRASE}">
          <button type="button" class="syslog-archive-btn danger" data-archive-action="confirm-clear" ${(state.clearInput.trim() !== ARCHIVE_CLEAR_PHRASE || state.clearing) ? 'disabled' : ''}>${state.clearing ? '清空中...' : '确认永久清空'}</button>
          <button type="button" class="syslog-archive-btn" data-archive-action="cancel-clear">取消</button>
        </div>
      </div>` : '';

    let listBody = '';
    if (state.error) {
      listBody = `<div class="syslog-empty" style="color:#f44336;">⚠️ ${_esc(state.error)}</div>`;
    } else if (state.loading && !state.items.length) {
      listBody = '<div class="syslog-empty">正在读取长期归档...</div>';
    } else if (!state.items.length) {
      listBody = '<div class="syslog-empty">当前筛选条件下暂无归档日志</div>';
    } else {
      listBody = state.items.map(item => {
        const lid = item.log_id;
        const isExpanded = state.expandedIds.has(lid);
        const isConfirmDel = state.confirmDeleteId === lid;
        const cachedDetail = state.detailCache[lid];
        const tsText = formatTimestamp(item.started_at);
        const errorTag = item.has_error ? '<span class="syslog-error-tag">❌ 错误</span>' : '';
        const redactedTag = item.redacted ? '<span class="syslog-redacted-tag">🔒 已脱敏</span>' : '';
        const unknownTag = (!item.has_runtime_info || !item.has_generation_params)
          ? '<span class="syslog-unknown-tag">历史格式(含 unknown)</span>'
          : '';
        const targetLabel = item.room_id
          ? `聊天室: ${item.room_title || item.room_id}`
          : (item.conv_id ? `对话: ${item.conv_title || item.conv_id}` : _scopeLabel(item.scope));
        const durText = item.duration_seconds != null ? ` · ${item.duration_seconds}s` : '';
        const toolsLabel = item.tool_count > 0
          ? `🛠️ ${item.tool_count}次 (${(item.tool_names || []).slice(0, 3).join(', ')})`
          : '';
        let tok = item.usage && (item.usage.total_tokens || item.usage.prompt_tokens || item.usage.completion_tokens)
          ? `🔤 ${item.usage.total_tokens || ((item.usage.prompt_tokens || 0) + (item.usage.completion_tokens || 0))} tok`
          : '';
        if (typeof item.kiro_credits === 'number' && Number.isFinite(item.kiro_credits) && item.kiro_credits >= 0) {
          const creditTag = `💳 ${Number(item.kiro_credits.toFixed(3))} 积分`;
          tok = tok ? `${tok} · ${creditTag}` : creditTag;
        }
        const preview = item.error_text
          ? `错误: ${item.error_text}`
          : (item.output_preview ? `输出: ${item.output_preview}` : '');
        let detailBlock = '';
        if (isExpanded) {
          if (state.detailLoadingId === lid && !cachedDetail) {
            detailBlock = '<div class="syslog-archive-detail">正在加载完整运行现场...</div>';
          } else {
            detailBlock = `<div class="syslog-archive-detail">${renderDetailHtml(cachedDetail, item, host)}</div>`;
          }
        }
        const delBtns = isConfirmDel
          ? `<button type="button" class="syslog-archive-btn danger" data-archive-action="confirm-delete" data-log-id="${_esc(lid)}">确认删除</button>
             <button type="button" class="syslog-archive-btn" data-archive-action="cancel-delete">取消</button>`
          : `<button type="button" class="syslog-archive-btn danger" data-archive-action="ask-delete" data-log-id="${_esc(lid)}">删除</button>`;
        return `
          <div class="syslog-archive-entry${item.has_error ? ' error-entry' : ''}">
            <div class="syslog-archive-entry-head">
              <span class="syslog-time">${_esc(tsText)}</span>
              ${errorTag}${redactedTag}${unknownTag}
              <span class="syslog-model">📦 ${_esc(item.model || '?')}</span>
              ${item.provider && item.provider !== 'unknown' ? `<span class="syslog-mem">${_esc(item.provider)}</span>` : '<span class="syslog-unknown-tag">provider: unknown</span>'}
              <span class="syslog-mem">${_esc(targetLabel)}</span>
              ${item.source ? `<span class="syslog-mem">${_esc(item.source)}</span>` : ''}
              <span class="syslog-mem">${_esc(_statusLabel(item.status, host))}${_esc(durText)}</span>
              ${tok ? `<span class="syslog-tokens">${_esc(tok)}</span>` : ''}
              ${toolsLabel ? `<span class="syslog-mem">${_esc(toolsLabel)}</span>` : ''}
              <div class="syslog-archive-entry-actions">
                <button type="button" class="syslog-archive-btn" data-archive-action="toggle-detail" data-log-id="${_esc(lid)}">${isExpanded ? '收起现场 ▴' : '运行现场 ▾'}</button>
                <button type="button" class="syslog-archive-btn" data-archive-action="copy-formatted" data-log-id="${_esc(lid)}">复制全文</button>
                <button type="button" class="syslog-archive-btn" data-archive-action="copy-raw" data-log-id="${_esc(lid)}">复制 JSON</button>
                ${delBtns}
              </div>
            </div>
            ${preview ? `<div class="syslog-archive-entry-sub">${_esc(preview)}</div>` : ''}
            ${detailBlock}
          </div>`;
      }).join('');
    }

    const totalPages = Math.max(1, state.total_pages || 1);
    const pager = `
      <div class="syslog-archive-pager">
        <div>共 <strong>${_esc(state.total)}</strong> 条匹配 · 第 <strong>${_esc(state.page)}</strong> / ${_esc(totalPages)} 页</div>
        <div class="syslog-archive-pager-btns">
          <label class="syslog-archive-field">每页
            <select class="syslog-archive-select" data-page-size="true">
              ${[20, 50, 100].map(sz => `<option value="${sz}"${Number(state.page_size) === sz ? ' selected' : ''}>${sz} 条</option>`).join('')}
            </select>
          </label>
          <button type="button" class="syslog-archive-btn" data-archive-action="page-prev" ${state.page <= 1 || state.loading ? 'disabled' : ''}>上一页</button>
          <button type="button" class="syslog-archive-btn" data-archive-action="page-next" ${state.page >= totalPages || state.loading ? 'disabled' : ''}>下一页</button>
        </div>
      </div>`;

    return topBar + filtersBar + clearBox + `<div class="syslog-archive-list">${listBody}</div>` + pager;
  }

  function _renderArchivePane(hostName) {
    if (_getState(hostName).mode === 'tasks') return;
    const dom = _getDom(hostName);
    if (!dom || !dom.archivePane) return;
    _bindPaneEvents(hostName, dom.archivePane);
    dom.archivePane.innerHTML = renderArchivePaneHtml(hostName, _getState(hostName));
  }

  function renderTaskPaneHtml(state) {
    const labels = { success: '成功', skipped: '跳过', failed: '失败', waiting: '等待', partial: '未全部完成' };
    const toolbar = `<div class="syslog-archive-topbar"><strong>小家后台任务</strong>
      <button type="button" class="syslog-archive-btn" data-archive-action="refresh-tasks" ${state.tasksLoading ? 'disabled' : ''}>刷新</button></div>`;
    if (state.tasksLoading || state.tasksError) {
      return toolbar + `<div class="syslog-task-list" role="status">${_esc(state.tasksError || '正在读取自动任务状态…')}</div>`;
    }
    const displayTime = ts => ts ? formatTimestamp(ts).slice(0, 16) : '暂无记录';
    const cards = state.tasks.map(task => `<article class="syslog-task-card">
      <header><strong>${_esc(task.label)}</strong><span>${_esc(Object.hasOwn(labels, task.status) ? labels[task.status] : '暂无运行记录')}</span></header>
      <div>最近成功：${_esc(displayTime(task.last_success_at))}${task.recorded_at ? ` · 状态更新：${_esc(displayTime(task.recorded_at))}` : ''}</div>
      ${task.reason ? `<div>${_esc(task.reason)}</div>` : ''}
      <div>重试方式：${_esc(task.retry)}${task.retry_at ? ` 预计再检查：${_esc(displayTime(task.retry_at))}` : ''}</div>
    </article>`).join('');
    return toolbar + `<div class="syslog-task-list">${cards || '暂无自动任务状态。'}</div>`;
  }

  function _renderTaskPane(hostName) {
    const state = _getState(hostName);
    const pane = _getDom(hostName)?.archivePane;
    if (!pane || state.mode !== 'tasks') return;
    _bindPaneEvents(hostName, pane);
    pane.innerHTML = renderTaskPaneHtml(state);
  }

  async function loadTasks(hostName) {
    const state = _getState(hostName);
    if (state.tasksLoading) return;
    state.tasksLoading = true;
    state.tasksError = '';
    _renderTaskPane(hostName);
    try {
      const data = await _fetchJson('/api/system-logs/automatic-tasks', undefined,
        '请在运行小家的电脑上通过 localhost:8080 查看自动任务状态。');
      state.tasks = Array.isArray(data.items) ? data.items : [];
    } catch (err) {
      state.tasksError = err?.message || '暂时无法读取自动任务状态。';
    } finally {
      state.tasksLoading = false;
      _renderTaskPane(hostName);
    }
  }

  const LOCAL_ONLY_ARCHIVE_HINT = '长期档案包含完整运行上下文，仅支持在本机电脑浏览器（http://localhost:8080）查看与导出；手机与局域网访问已按安全限制拦截。';

  async function _readErrorDetail(resp, localOnlyHint = LOCAL_ONLY_ARCHIVE_HINT) {
    let detail = `请求失败 (${resp.status})`;
    try {
      const errData = await resp.json();
      if (errData && errData.detail) detail = String(errData.detail);
    } catch (_) {}
    if (resp.status === 403) {
      return localOnlyHint;
    }
    return detail;
  }

  async function _fetchJson(url, options, localOnlyHint) {
    const resp = await fetch(url, { cache: 'no-store', ...(options || {}) });
    if (!resp.ok) {
      throw new Error(await _readErrorDetail(resp, localOnlyHint));
    }
    return resp.json();
  }

  async function loadFilterOptions(hostName) {
    const state = _getState(hostName);
    state.filtersLoading = true;
    try {
      const data = await _fetchJson('/api/system-logs/archive/filters');
      state.filterOptions = data;
      if (data && data.meta) state.meta = data.meta;
    } catch (err) {
      state.error = err?.message || '读取归档筛选项失败';
    } finally {
      state.filtersLoading = false;
    }
  }

  async function loadArchivePage(hostName, targetPage) {
    const state = _getState(hostName);
    if (targetPage != null) state.page = Math.max(1, Number(targetPage) || 1);
    state.loading = true;
    state.error = '';
    _renderArchivePane(hostName);
    try {
      const params = buildQueryParams(state.filters, { page: state.page, page_size: state.page_size });
      const data = await _fetchJson(`/api/system-logs/archive?${params.toString()}`);
      state.items = Array.isArray(data.items) ? data.items : [];
      state.total = Number(data.total || 0);
      state.page = Number(data.page || state.page || 1);
      state.total_pages = Number(data.total_pages || 0);
      if (data.meta) state.meta = data.meta;
    } catch (err) {
      state.error = err?.message || '查询长期归档失败';
    } finally {
      state.loading = false;
      _renderArchivePane(hostName);
    }
  }

  async function _ensureDetail(hostName, logId) {
    const state = _getState(hostName);
    if (state.detailCache[logId]) return state.detailCache[logId];
    state.detailLoadingId = logId;
    _renderArchivePane(hostName);
    try {
      const data = await _fetchJson(`/api/system-logs/archive/${encodeURIComponent(logId)}`);
      state.detailCache[logId] = data;
      return data;
    } finally {
      if (state.detailLoadingId === logId) state.detailLoadingId = null;
    }
  }

  async function _handlePaneAction(hostName, actionEl) {
    const action = actionEl.getAttribute('data-archive-action');
    const logId = actionEl.getAttribute('data-log-id') || '';
    const state = _getState(hostName);
    const host = _hosts[hostName];

    if (action === 'refresh') {
      await Promise.all([loadFilterOptions(hostName), loadArchivePage(hostName)]);
      return;
    }
    if (action === 'refresh-tasks') {
      await loadTasks(hostName);
      return;
    }
    if (action === 'apply-filters') {
      await loadArchivePage(hostName, 1);
      return;
    }
    if (action === 'reset-filters') {
      const defaultRoom = hostName === 'chatroom' && host?.getDefaultRoomId ? host.getDefaultRoomId() : '';
      state.filters = createDefaultFilters(defaultRoom);
      state.userTouchedRoom = false;
      await loadArchivePage(hostName, 1);
      return;
    }
    if (action === 'preset-range') {
      const range = actionEl.getAttribute('data-range');
      const nowSec = Math.floor(Date.now() / 1000);
      if (range === 'all') {
        state.filters.startDate = '';
        state.filters.endDate = '';
      } else {
        const spanSec = range === '24h' ? 86400 : (range === '7d' ? 86400 * 7 : 86400 * 30);
        state.filters.startDate = formatLocalDateTimeInput(nowSec - spanSec);
        state.filters.endDate = '';
      }
      await loadArchivePage(hostName, 1);
      return;
    }
    if (action === 'migrate-now') {
      state.migrating = true;
      _renderArchivePane(hostName);
      try {
        const res = await _fetchJson('/api/system-logs/archive/migrate', { method: 'POST' });
        _notify(hostName, `归档补迁移完成：新增 ${res.newly_migrated || 0} 条，总计 ${res.total_archived || 0} 条`);
        await Promise.all([loadFilterOptions(hostName), loadArchivePage(hostName, 1)]);
      } catch (err) {
        _notify(hostName, err?.message || '迁移失败');
      } finally {
        state.migrating = false;
        _renderArchivePane(hostName);
      }
      return;
    }
    if (action === 'export-json' || action === 'export-jsonl') {
      const fmt = action === 'export-json' ? 'json' : 'jsonl';
      const url = buildExportUrl(fmt, state.filters);
      try {
        const resp = await fetch(url, { cache: 'no-store' });
        if (!resp.ok) {
          const msg = await _readErrorDetail(resp);
          state.error = msg;
          _renderArchivePane(hostName);
          _notify(hostName, msg);
          return;
        }
        const blob = await resp.blob();
        if (typeof document !== 'undefined' && typeof URL !== 'undefined' && URL.createObjectURL) {
          const objUrl = URL.createObjectURL(blob);
          const a = document.createElement('a');
          a.href = objUrl;
          a.download = `system-logs-archive.${fmt}`;
          a.style.display = 'none';
          document.body?.appendChild?.(a);
          a.click();
          a.remove?.();
          setTimeout(() => URL.revokeObjectURL?.(objUrl), 1000);
        }
      } catch (err) {
        const msg = err?.message || '导出失败';
        state.error = msg;
        _renderArchivePane(hostName);
        _notify(hostName, msg);
      }
      return;
    }
    if (action === 'page-prev') {
      if (state.page > 1) await loadArchivePage(hostName, state.page - 1);
      return;
    }
    if (action === 'page-next') {
      if (state.page < (state.total_pages || 1)) await loadArchivePage(hostName, state.page + 1);
      return;
    }
    if (action === 'toggle-detail' && logId) {
      if (state.expandedIds.has(logId)) {
        state.expandedIds.delete(logId);
        _renderArchivePane(hostName);
        return;
      }
      state.expandedIds.add(logId);
      try {
        await _ensureDetail(hostName, logId);
      } catch (err) {
        state.expandedIds.delete(logId);
        _notify(hostName, err?.message || '加载详情失败');
      }
      _renderArchivePane(hostName);
      return;
    }
    if ((action === 'copy-formatted' || action === 'copy-raw') && logId) {
      try {
        const detail = await _ensureDetail(hostName, logId);
        const item = state.items.find(x => x.log_id === logId);
        const withTs = detail._ts ? detail : { ...detail, _ts: formatTimestamp(detail.started_at ?? item?.started_at) };
        const text = action === 'copy-raw'
          ? JSON.stringify(detail, null, 2)
          : (host && typeof host.formatForCopy === 'function' ? host.formatForCopy(withTs) : _fallbackFormatCopy(withTs));
        await navigator.clipboard.writeText(text);
        _notify(hostName, action === 'copy-raw' ? '已复制原始完整 JSON' : '已复制归档日志全文');
      } catch (err) {
        _notify(hostName, err?.message || '复制失败');
      } finally {
        _renderArchivePane(hostName);
      }
      return;
    }
    if (action === 'ask-delete' && logId) {
      state.confirmDeleteId = logId;
      _renderArchivePane(hostName);
      return;
    }
    if (action === 'cancel-delete') {
      state.confirmDeleteId = null;
      _renderArchivePane(hostName);
      return;
    }
    if (action === 'confirm-delete' && logId) {
      try {
        await _fetchJson(`/api/system-logs/archive/${encodeURIComponent(logId)}?confirm=true`, { method: 'DELETE' });
        delete state.detailCache[logId];
        state.expandedIds.delete(logId);
        state.confirmDeleteId = null;
        _notify(hostName, '已删除该归档日志');
        await Promise.all([loadFilterOptions(hostName), loadArchivePage(hostName)]);
      } catch (err) {
        _notify(hostName, err?.message || '删除失败');
      }
      return;
    }
    if (action === 'open-clear') {
      state.confirmClearOpen = true;
      state.clearInput = '';
      _renderArchivePane(hostName);
      return;
    }
    if (action === 'cancel-clear') {
      state.confirmClearOpen = false;
      state.clearInput = '';
      _renderArchivePane(hostName);
      return;
    }
    if (action === 'confirm-clear') {
      if (state.clearInput.trim() !== ARCHIVE_CLEAR_PHRASE) {
        _notify(hostName, `请输入 ${ARCHIVE_CLEAR_PHRASE} 完成确认`);
        return;
      }
      state.clearing = true;
      _renderArchivePane(hostName);
      try {
        const params = buildClearQueryParams(state.filters);
        const res = await _fetchJson(`/api/system-logs/archive?${params.toString()}`, { method: 'DELETE' });
        state.confirmClearOpen = false;
        state.clearInput = '';
        state.detailCache = Object.create(null);
        state.expandedIds.clear();
        _notify(hostName, `已清空 ${res.deleted || 0} 条长期归档记录`);
        await Promise.all([loadFilterOptions(hostName), loadArchivePage(hostName, 1)]);
      } catch (err) {
        _notify(hostName, err?.message || '清空失败');
      } finally {
        state.clearing = false;
        _renderArchivePane(hostName);
      }
    }
  }

  function _bindPaneEvents(hostName, paneEl) {
    if (!paneEl || typeof paneEl.addEventListener !== 'function') return;
    if (_boundPanes && _boundPanes.has(paneEl)) return;
    if (_boundPanes) _boundPanes.add(paneEl);

    paneEl.addEventListener('click', e => {
      const target = e.target?.closest?.('[data-archive-action]');
      if (!target) return;
      _handlePaneAction(hostName, target);
    });

    paneEl.addEventListener('change', e => {
      const el = e.target;
      if (!el) return;
      const state = _getState(hostName);
      if (el.getAttribute('data-page-size')) {
        state.page_size = Math.min(200, Math.max(1, Number(el.value || 20)));
        loadArchivePage(hostName, 1);
        return;
      }
      const key = el.getAttribute('data-filter-key');
      if (!key) return;
      state.filters[key] = el.value || '';
      if (key === 'room_id') state.userTouchedRoom = true;
      if (el.tagName === 'SELECT' || el.type === 'datetime-local') {
        loadArchivePage(hostName, 1);
      }
    });

    paneEl.addEventListener('input', e => {
      const el = e.target;
      if (!el) return;
      const state = _getState(hostName);
      if (el.getAttribute('data-clear-input')) {
        state.clearInput = el.value || '';
        const btn = paneEl.querySelector?.('[data-archive-action="confirm-clear"]');
        if (btn) btn.disabled = state.clearInput.trim() !== ARCHIVE_CLEAR_PHRASE || state.clearing;
        return;
      }
      const key = el.getAttribute('data-filter-key');
      if (key === 'q') {
        state.filters.q = el.value || '';
      }
    });

    paneEl.addEventListener('keydown', e => {
      if (e.key === 'Enter' && e.target?.getAttribute?.('data-filter-key') === 'q') {
        e.preventDefault();
        loadArchivePage(hostName, 1);
      }
    });
  }

  function registerHost(hostName, callbacks) {
    _hosts[hostName] = callbacks || {};
    _getState(hostName);
    _syncModeVisibility(hostName);
  }

  function onOpen(hostName, opts) {
    const state = _getState(hostName);
    const defaultRoomId = opts && opts.defaultRoomId ? String(opts.defaultRoomId) : '';
    if (hostName === 'chatroom' && !state.userTouchedRoom) {
      state.filters.room_id = defaultRoomId;
      state.filters.scope = defaultRoomId ? 'chatroom' : state.filters.scope;
    }
    _syncModeVisibility(hostName);
    if (state.mode === 'archive') {
      loadFilterOptions(hostName).then(() => loadArchivePage(hostName));
    } else if (state.mode === 'tasks') {
      _renderTaskPane(hostName);
      loadTasks(hostName);
    }
  }

  async function switchMode(hostName, mode) {
    const state = _getState(hostName);
    state.mode = ['archive', 'tasks'].includes(mode) ? mode : 'cache';
    _syncModeVisibility(hostName);
    if (state.mode === 'archive') {
      await loadFilterOptions(hostName);
      await loadArchivePage(hostName, 1);
    } else if (state.mode === 'tasks') {
      _renderTaskPane(hostName);
      await loadTasks(hostName);
    }
  }

  return {
    ARCHIVE_CLEAR_PHRASE,
    HOST_CONFIGS,
    registerHost,
    onOpen,
    switchMode,
    buildQueryParams,
    buildExportUrl,
    buildClearQueryParams,
    parseLocalDateTimeToTs,
    formatTimestamp,
    formatLocalDateTimeInput,
    createDefaultFilters,
    hasLegacyMissingFields,
    renderDetailHtml,
    renderArchivePaneHtml,
    loadFilterOptions,
    loadArchivePage,
    getState: _getState,
  };
});
