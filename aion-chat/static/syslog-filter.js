(function (root) {
  'use strict';

  const CATEGORY_IDS = ['chat', 'sentinel', 'memory', 'proactive', 'other'];
  const FILTERS = [
    { id: 'all', label: '全部', icon: '' },
    { id: 'chat', label: '聊天', icon: '💬' },
    { id: 'sentinel', label: '哨兵', icon: '🛡️' },
    { id: 'memory', label: '记忆/日记', icon: '🧠' },
    { id: 'proactive', label: '主动/感知', icon: '⏰' },
    { id: 'other', label: '其他', icon: '🧩' },
    { id: 'error', label: '仅错误', icon: '❌' },
  ];
  const VALID_FILTER_IDS = new Set(FILTERS.map(item => item.id));
  const SENTINEL_PROVIDERS = new Set(['codex_sentinel', 'sentinel_text', 'sentinel_vision']);

  function normalizeFilter(filterId) {
    const id = String(filterId || '').trim().toLowerCase();
    return VALID_FILTER_IDS.has(id) ? id : 'all';
  }

  function isError(entry) {
    return Boolean(entry && (entry.has_error || entry.status === 'error' || entry.status === 'cancelled'));
  }

  function classify(entry) {
    if (!entry || typeof entry !== 'object') return 'other';
    const explicit = String(entry.category || '').trim().toLowerCase();
    if (CATEGORY_IDS.includes(explicit)) return explicit;

    if (entry.log_kind === 'ambient_voice') return 'sentinel';

    const source = String(entry.source || '');
    const provider = String(entry.provider || '').trim().toLowerCase();

    if (
      source.startsWith('post_sentinel.') ||
      source.startsWith('kitchen_sentinel.') ||
      source.includes('_judge_ambient_voice')
    ) {
      return 'sentinel';
    }

    if (
      source.startsWith('life_diary.') ||
      source.startsWith('memory_compression.') ||
      source.startsWith('river_digest.') ||
      source.startsWith('persona_evolution.') ||
      source.startsWith('profile_initialize.') ||
      (source.startsWith('memory.') &&
        !source.startsWith('memory._call_sentinel_text') &&
        !source.startsWith('memory._call_sentinel_vision'))
    ) {
      return 'memory';
    }

    if (
      source === 'kitchen_chat.generate_plan' ||
      source.startsWith('routes.kitchen.') ||
      source.startsWith('routes.moments.') ||
      source.startsWith('english_corner.') ||
      source.startsWith('gift.') ||
      source.startsWith('image_gen.') ||
      source.startsWith('song_gen.') ||
      source.startsWith('routes.book.') ||
      source.startsWith('routes.date_theater.') ||
      source.startsWith('routes.theater.') ||
      source.startsWith('theater_studio.') ||
      source.startsWith('routes.doudizhu.') ||
      source.startsWith('routes.ghost_forest.') ||
      source.startsWith('routes.seeky.') ||
      source.startsWith('routes.playground.') ||
      source.startsWith('qq_social.') ||
      source.startsWith('fund.')
    ) {
      return 'other';
    }

    if (
      source.startsWith('schedule.') ||
      source.startsWith('camera.') ||
      source.startsWith('location.') ||
      source.startsWith('autonomy.')
    ) {
      return 'proactive';
    }

    if (
      source.startsWith('routes.chat.') ||
      source.startsWith('routes.chatroom.') ||
      source.startsWith('chatroom.stream_connor_cli') ||
      source.startsWith('mcp_chat.')
    ) {
      return 'chat';
    }

    if (source.startsWith('chatroom.')) return 'memory';

    if (
      SENTINEL_PROVIDERS.has(provider) ||
      source.startsWith('memory._call_sentinel_text') ||
      source.startsWith('memory._call_sentinel_vision') ||
      source.toLowerCase().includes('sentinel')
    ) {
      return 'sentinel';
    }

    if (source.startsWith('kitchen_chat.')) {
      if (entry.type === 'debug' || entry.actor || entry.msg_id || entry.turn_id || entry.room_id) {
        return 'chat';
      }
      return 'other';
    }

    if (!source && entry.type === 'debug') return 'chat';

    return 'other';
  }

  function matches(entry, filterId) {
    const active = normalizeFilter(filterId);
    if (active === 'all') return true;
    if (active === 'error') return isError(entry);
    return classify(entry) === active;
  }

  function filterLogs(entries, filterId) {
    const list = Array.isArray(entries) ? entries : [];
    const active = normalizeFilter(filterId);
    if (active === 'all') return list;
    return list.filter(item => matches(item, active));
  }

  function countByFilter(entries) {
    const counts = {
      all: 0,
      chat: 0,
      sentinel: 0,
      memory: 0,
      proactive: 0,
      other: 0,
      error: 0,
    };
    const list = Array.isArray(entries) ? entries : [];
    for (const item of list) {
      counts.all += 1;
      const cat = classify(item);
      if (Object.prototype.hasOwnProperty.call(counts, cat)) {
        counts[cat] += 1;
      } else {
        counts.other += 1;
      }
      if (isError(item)) counts.error += 1;
    }
    return counts;
  }

  function getFilterText(filterId) {
    const active = normalizeFilter(filterId);
    const meta = FILTERS.find(item => item.id === active) || FILTERS[0];
    return meta.icon ? `${meta.icon} ${meta.label}` : meta.label;
  }

  function renderFilterBarHtml(entries, activeFilter, options) {
    const opts = options || {};
    const handler = String(opts.handlerName || 'setSystemLogFilter');
    const btnClass = String(opts.buttonClass || 'syslog-filter-btn');
    const activeClass = String(opts.activeClass || 'active');
    const zeroClass = String(opts.zeroClass || 'is-zero');
    const errorClass = String(opts.errorClass || 'is-error');
    const badgeClass = String(opts.badgeClass || 'syslog-filter-count');
    const active = normalizeFilter(activeFilter);
    const counts = countByFilter(entries);

    return FILTERS.map(item => {
      const count = counts[item.id] || 0;
      const classes = [btnClass];
      if (item.id === active) classes.push(activeClass);
      if (count === 0 && item.id !== 'all') classes.push(zeroClass);
      if (item.id === 'error') classes.push(errorClass);
      const label = item.icon ? `${item.icon} ${item.label}` : item.label;
      return `<button type="button" class="${classes.join(' ')}" data-filter="${item.id}" role="tab" aria-selected="${item.id === active ? 'true' : 'false'}" onclick="${handler}('${item.id}')">${label}<span class="${badgeClass}">${count}</span></button>`;
    }).join('');
  }

  function formatCountSummary(options) {
    const opts = options || {};
    const total = Number(opts.total) || 0;
    const filteredCount = Number(opts.filteredCount) || 0;
    const active = normalizeFilter(opts.activeFilter);
    const prefix = String(opts.prefix || '主私聊');
    const suffix = String(opts.suffix || '');
    if (active === 'all') {
      return `${prefix} · 共 ${total} 条${suffix}`;
    }
    const shortSuffix = String(opts.filteredSuffix || suffix);
    return `${prefix} · ${getFilterText(active)} ${filteredCount} 条 / 共 ${total} 条${shortSuffix}`;
  }

  function emptyMessage(total, activeFilter) {
    if (!total) return '暂无日志';
    return `当前筛选「${getFilterText(activeFilter)}」下暂无日志`;
  }

  const api = {
    CATEGORY_IDS,
    FILTERS,
    normalizeFilter,
    isError,
    classify,
    matches,
    filterLogs,
    countByFilter,
    getFilterText,
    renderFilterBarHtml,
    formatCountSummary,
    emptyMessage,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  root.SysLogFilter = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
