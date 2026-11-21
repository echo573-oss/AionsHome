/* ── 三人独立房间与笔记系统前端逻辑 ── */

(function () {
  const ROOM_ORDER = ['user', 'aion', 'connor'];
  const STATUS_LABELS = {
    diary: '日记',
    locked: '暗号页',
    private: '私人页',
    sealed: '未开放',
  };
  const EXPECT_ICONS = {
    silent: '🌿 只是想让你看见，不用特意回复',
    open: '💬 想说什么都可以',
    eager: '✨ 很想听到你的回应',
  };
  const THOUGHT_ACTIONS = {
    memory_browse: '翻看记忆',
    diary_browse: '重读旧日记',
    river_browse: '重读《河》',
    album_browse: '翻看相册',
    home_dynamics: '查看家庭动态',
    web_roam: '上网冲浪',
    wish_pool: '许愿池',
    xhs_roam: '逛小红书',
    taobao_roam: '逛淘宝',
    friend_visit: '拜访好友',
  };

  let overviewData = null;
  let activeRoom = 'user';
  let activeThoughtActor = 'aion';
  let thoughtItemsByActor = { aion: [], connor: [] };
  let thoughtCards = [];
  let editingThoughtCardId = null;
  let activeFilter = 'all';
  let activeMonth = ''; // 空字符串表示全部月份，筛选或打开日历时用 YYYY-MM
  let activeDate = '';  // YYYY-MM-DD
  let calendarVisible = false;
  let searchQuery = '';
  let searchTimer = null;
  let roomPayload = null;
  let userNotesCache = [];
  let openedDetailNote = null;
  let replyToComment = null;
  let editingCommentId = null;

  // 编辑器状态
  let editorNote = null;
  let editorStatus = 'private';
  let readersTouched = false;
  let commentersTouched = false;

  // TTS 播放状态
  let roomTtsPlayingId = null;
  let roomTtsLoadingId = null;
  const roomTtsAudio = new Audio();
  roomTtsAudio.addEventListener('ended', () => { roomTtsPlayingId = null; refreshTtsButtons(); });
  roomTtsAudio.addEventListener('error', () => { roomTtsPlayingId = null; roomTtsLoadingId = null; refreshTtsButtons(); });

  function renderMarkdownBody(value) {
    return window.ChatroomMarkdown?.render
      ? window.ChatroomMarkdown.render(String(value || ''))
      : escHtml(String(value || '')).replace(/\n/g, '<br>');
  }

  function plainSnippet(value, maxLen = 140) {
    const clean = String(value || '')
      .replace(/```[\s\S]*?```/g, ' ')
      .replace(/[#>*_`~]/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();
    return clean.length > maxLen ? `${clean.slice(0, maxLen)}…` : clean;
  }

  function formatTimeHM(ts) {
    if (!ts) return '';
    return new Date(ts * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
  }

  function formatFullDateTime(ts) {
    if (!ts) return '';
    return new Date(ts * 1000).toLocaleString('zh-CN', {
      year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
    });
  }

  function currentMonthStr() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
  }

  function shiftMonth(ym, delta) {
    const base = ym || currentMonthStr();
    const [y, m] = base.split('-').map(Number);
    const d = new Date(y, m - 1 + delta, 1);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
  }

  function actorName(id) {
    const room = overviewData?.rooms?.find(r => r.owner_id === id);
    if (room?.owner_label) return room.owner_label;
    return { user: '知', aion: '岚', connor: 'Lumi' }[id] || id;
  }

  function syncBodyThemeFromStorage() {
    const saved = localStorage.getItem('aion_chat_theme') || 'dark';
    window.AionTheme?.apply(saved, { persist: false });
  }

  async function loadOverview() {
    overviewData = await api('GET', '/api/rooms/overview');
    renderRoomTabs();
  }

  function renderRoomTabs() {
    const wrap = $('roomTabs');
    const rooms = overviewData?.rooms || ROOM_ORDER.map(id => ({
      owner_id: id,
      room_title: { user: '知的房间', aion: '岚的房间', connor: 'Lumi 的房间' }[id],
      badge_count: 0,
      note_count: 0,
    }));

    wrap.innerHTML = rooms.map(r => {
      const isActive = r.owner_id === activeRoom;
      const badge = r.badge_count > 0 ? String(r.badge_count) : '';
      const subText = r.owner_id === 'user'
        ? `${r.note_count || 0} 篇记录`
        : (r.unseen_count > 0 ? `${r.unseen_count} 篇待读` : `${r.note_count || 0} 篇记录`);
      return `
        <button type="button" class="room-tab ${isActive ? 'active' : ''}" data-room="${escHtml(r.owner_id)}">
          <div class="room-tab-head">
            <span class="room-tab-title">${escHtml(r.room_title)}</span>
            <span class="room-tab-badge">${escHtml(badge)}</span>
          </div>
          <span class="room-tab-sub">${escHtml(subText)}</span>
        </button>`;
    }).join('');

    wrap.querySelectorAll('.room-tab').forEach(btn => {
      btn.addEventListener('click', () => {
        const nextRoom = btn.dataset.room;
        if (nextRoom && nextRoom !== activeRoom) {
          switchRoom(nextRoom);
        }
      });
    });
  }

  function switchRoom(roomOwner) {
    activeRoom = roomOwner;
    if (activeRoom !== 'user' && activeFilter === 'private') {
      activeFilter = 'all';
    }
    activeDate = '';
    renderRoomTabs();
    renderFilters();
    loadRoomNotes({ recordVisit: true });
    loadThoughtCards();
  }

  function renderFilters() {
    const pills = [
      { key: 'all', label: '全部' },
      { key: 'diary', label: '日记' },
      { key: 'locked', label: '暗号页' },
    ];
    if (activeRoom === 'user') {
      pills.push({ key: 'private', label: '私人页' });
    }
    pills.push({ key: 'commented', label: '有新留言' });

    const wrap = $('filterPills');
    wrap.innerHTML = pills.map(p => `
      <button type="button" class="room-filter-pill ${activeFilter === p.key ? 'active' : ''}" data-filter="${p.key}">
        ${escHtml(p.label)}
      </button>
    `).join('');

    wrap.querySelectorAll('.room-filter-pill').forEach(btn => {
      btn.addEventListener('click', () => {
        activeFilter = btn.dataset.filter;
        renderFilters();
        loadRoomNotes({ recordVisit: false });
      });
    });
  }

  async function loadRoomNotes(options = {}) {
    const params = new URLSearchParams();
    params.set('filter', activeFilter);
    if (activeMonth) params.set('month', activeMonth);
    if (activeDate) params.set('date', activeDate);
    if (searchQuery.trim()) params.set('q', searchQuery.trim());
    params.set('record_visit', options.recordVisit === false ? 'false' : 'true');

    try {
      roomPayload = await api('GET', `/api/rooms/${encodeURIComponent(activeRoom)}/notes?${params.toString()}`);
      if (activeRoom === 'user' && activeFilter === 'all' && !activeMonth && !activeDate && !searchQuery.trim()) {
        userNotesCache = (roomPayload.items || []).filter(i => i.access_state === 'owner');
      }
      renderMonthBar();
      renderAlerts();
      renderMiniCalendar();
      renderNotesFeed();
      if (options.recordVisit !== false) {
        loadOverview().catch(() => {});
      }
    } catch (err) {
      $('notesFeed').innerHTML = `<div class="rooms-empty">加载房间失败：${escHtml(err.message || '请稍后再试')}</div>`;
    }
  }

  function renderMonthBar() {
    const label = $('monthLabel');
    if (activeMonth) {
      const [y, m] = activeMonth.split('-');
      label.textContent = `${y}年${Number(m)}月`;
    } else {
      label.textContent = '全部月份';
    }
    const chip = $('selectedDateChip');
    if (activeDate) {
      chip.hidden = false;
      chip.textContent = `${activeDate} ×`;
    } else {
      chip.hidden = true;
    }
  }

  function renderAlerts() {
    const box = $('roomAlerts');
    const alerts = roomPayload?.alerts || [];
    if (activeRoom !== 'user' || !alerts.length) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    $('roomAlertsList').innerHTML = alerts.map(a => `
      <div class="room-alert-item ${a.note_id ? 'clickable' : ''}" data-note-id="${escHtml(a.note_id || '')}">
        <span>${escHtml(a.text)}</span>
        <span class="room-alert-time">${escHtml(formatTimeHM(a.created_at))}</span>
      </div>
    `).join('');

    $('roomAlertsList').querySelectorAll('.room-alert-item.clickable').forEach(el => {
      el.addEventListener('click', () => {
        const nid = el.dataset.noteId;
        if (nid) openNoteDetail(activeRoom, nid);
      });
    });
  }

  function renderMiniCalendar() {
    const panel = $('miniCalendarPanel');
    panel.hidden = !calendarVisible;
    if (!calendarVisible) return;

    const calMonth = activeMonth || currentMonthStr();
    const [year, month] = calMonth.split('-').map(Number);
    const firstDay = new Date(year, month - 1, 1);
    const startOffset = (firstDay.getDay() + 6) % 7; // 周一为 0
    const daysInMonth = new Date(year, month, 0).getDate();
    const litSet = new Set(Array.isArray(roomPayload?.day_lights) ? roomPayload.day_lights : Object.keys(roomPayload?.day_lights || {}));

    const cells = [];
    for (let i = 0; i < startOffset; i++) {
      cells.push('<span class="mini-cal-cell blank"></span>');
    }
    for (let day = 1; day <= daysInMonth; day++) {
      const dk = `${calMonth}-${String(day).padStart(2, '0')}`;
      const isLit = litSet.has(dk);
      const isSel = activeDate === dk;
      cells.push(`
        <button type="button" class="mini-cal-cell ${isLit ? 'lit' : ''} ${isSel ? 'selected' : ''}" data-day="${dk}">
          ${day}
        </button>
      `);
    }
    $('miniCalendarGrid').innerHTML = cells.join('');
    $('miniCalendarGrid').querySelectorAll('.mini-cal-cell[data-day]').forEach(btn => {
      btn.addEventListener('click', () => {
        const day = btn.dataset.day;
        activeDate = activeDate === day ? '' : day;
        if (!activeMonth) activeMonth = calMonth;
        renderMonthBar();
        loadRoomNotes({ recordVisit: false });
      });
    });
  }

  function renderNotesFeed() {
    const feed = $('notesFeed');
    const items = roomPayload?.items || [];
    if (!items.length) {
      feed.innerHTML = `<div class="rooms-empty">这个筛选条件下还没有笔记<br>${activeRoom === 'user' ? '点击右上角「+ 写一篇」留下只属于这里的一页' : '门口的灯暂时还没亮起来'}</div>`;
      return;
    }

    // 按 YYYY-MM 分组
    const groups = new Map();
    for (const item of items) {
      const ym = String(item.day_key || '').slice(0, 7) || '未知日期';
      if (!groups.has(ym)) groups.set(ym, []);
      groups.get(ym).push(item);
    }

    const htmlParts = [];
    for (const [ym, groupItems] of groups.entries()) {
      const [y, m] = ym.split('-');
      const monthTitle = m ? `${y}年${Number(m)}月` : ym;
      htmlParts.push(`
        <div class="month-group">
          <div class="month-group-title">${escHtml(monthTitle)} · ${groupItems.length} 篇</div>
          <div class="month-group-cards">${groupItems.map(renderCardHTML).join('')}</div>
        </div>
      `);
    }
    feed.innerHTML = htmlParts.join('');

    // 绑定卡片交互
    feed.querySelectorAll('.note-card[data-open="1"]').forEach(card => {
      card.addEventListener('click', e => {
        if (e.target.closest('button, input, form')) return;
        openNoteDetail(activeRoom, card.dataset.noteId);
      });
    });

    feed.querySelectorAll('.lock-form').forEach(form => {
      form.addEventListener('submit', async e => {
        e.preventDefault();
        const noteId = form.dataset.noteId;
        const input = form.querySelector('input');
        const feedback = form.parentElement.querySelector('.lock-feedback');
        const guess = input.value;
        if (!guess.trim()) {
          feedback.textContent = '先写下你猜到的暗号吧';
          return;
        }
        try {
          const res = await api('POST', `/api/rooms/${encodeURIComponent(activeRoom)}/notes/${encodeURIComponent(noteId)}/unlock`, {
            passphrase: guess,
          });
          if (res.unlocked && res.note) {
            showToast('这页暗号打开了');
            openedDetailNote = res.note;
            renderDetailModal(res.note);
            loadRoomNotes({ recordVisit: false });
          } else {
            feedback.textContent = res.message || '还没打开';
          }
        } catch (err) {
          feedback.textContent = err.message || '还没打开';
        }
      });
    });

    feed.querySelectorAll('[data-edit-id]').forEach(btn => {
      btn.addEventListener('click', async e => {
        e.stopPropagation();
        const nid = btn.dataset.editId;
        try {
          const detail = await api('GET', `/api/rooms/user/notes/${encodeURIComponent(nid)}?mark_opened=false`);
          openComposer(detail);
        } catch (err) { showToast(err.message || '读取失败'); }
      });
    });

    feed.querySelectorAll('[data-delete-id]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.stopPropagation();
        deleteUserNote(btn.dataset.deleteId);
      });
    });

    feed.querySelectorAll('[data-tts-id]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.stopPropagation();
        toggleNoteTts(activeRoom, btn.dataset.ttsId);
      });
    });

    refreshTtsButtons();
  }

  function renderCardHTML(item) {
    const state = item.access_state;
    if (state === 'sealed') {
      return `
        <article class="note-card sealed" data-note-id="${escHtml(item.id)}">
          <div class="note-card-head">
            <span class="note-status-badge sealed">门内有光</span>
            <span class="note-date">${escHtml(item.day_key)} · 第 ${Number(item.day_seq || 1)} 篇</span>
          </div>
          <div class="note-excerpt">这一天在这里亮过一盏灯，正文尚未向你开放。</div>
        </article>`;
    }

    if (state === 'locked_invited') {
      const hintText = item.passphrase_hint ? `线索提示：${item.passphrase_hint}` : '作者没有留下文字提示，凭你们的默契试试吧';
      const expectChip = item.response_expectation_label
        ? `<span class="note-chip">${escHtml(item.response_expectation_label)}</span>` : '';
      return `
        <article class="note-card" data-note-id="${escHtml(item.id)}">
          <div class="note-card-head">
            <span class="note-status-badge locked">暗号页 · 待打开</span>
            <span class="note-date">${escHtml(item.day_key)} ${escHtml(formatTimeHM(item.created_at))}</span>
            ${expectChip}
          </div>
          <div class="lock-hint">${escHtml(hintText)}</div>
          <form class="lock-form" data-note-id="${escHtml(item.id)}">
            <input type="text" placeholder="输入暗号试试看…" autocomplete="off">
            <button type="submit">打开看看</button>
          </form>
          <div class="lock-feedback"></div>
        </article>`;
    }

    // 可读正文卡片（owner / diary_open / locked_unlocked）
    const statusKey = item.status || 'diary';
    const statusText = state === 'locked_unlocked' ? '暗号页 · 已解锁' : (STATUS_LABELS[statusKey] || statusKey);
    const titleText = item.title ? escHtml(item.title) : '无题';
    const unreadChip = state !== 'owner' && !(item.opened_by_me ?? item.viewer_opened)
      ? '<span class="note-chip unread">未读</span>' : '';
    const newCommentChip = item.has_new_comments
      ? '<span class="note-chip unread">有新留言</span>' : '';
    const moodChip = item.mood ? `<span class="note-chip">${escHtml(item.mood)}</span>` : '';
    const freezeChip = state === 'owner'
      ? (item.is_frozen ? '<span class="note-chip frozen">已读固定</span>' : '<span class="note-chip">未读可改</span>')
      : '';
    const readersChip = state === 'owner'
      ? `<span class="note-chip">可见：${item.readers?.length ? item.readers.map(actorName).join('、') : '仅自己'}</span>`
      : '';

    const canTts = activeRoom !== 'user';
    const ttsBtn = canTts
      ? `<button type="button" class="note-mini-btn" data-tts-id="${escHtml(item.id)}">▶ 朗读</button>`
      : '';
    const ownerBtns = state === 'owner'
      ? `<button type="button" class="note-mini-btn" data-edit-id="${escHtml(item.id)}">${item.is_frozen ? '权限' : '编辑'}</button>`
        + (!item.is_frozen ? `<button type="button" class="note-mini-btn danger" data-delete-id="${escHtml(item.id)}">删除</button>` : '')
      : '';

    const previewText = item.content || item.excerpt || (
      state === 'diary_open' && !(item.opened_by_me ?? item.viewer_opened)
        ? '尚未翻开正文，点击展开阅读。'
        : ''
    );
    const previewHtml = previewText
      ? `<div class="note-excerpt">${escHtml(plainSnippet(previewText))}</div>`
      : '';

    return `
      <article class="note-card readable" data-open="1" data-note-id="${escHtml(item.id)}">
        <div class="note-card-head">
          <span class="note-status-badge ${escHtml(statusKey)}">${escHtml(statusText)}</span>
          <span class="note-date">${escHtml(item.day_key)} ${escHtml(formatTimeHM(item.created_at))}</span>
          ${unreadChip}${newCommentChip}${moodChip}${freezeChip}${readersChip}
        </div>
        <h3 class="note-title">${titleText}</h3>
        ${previewHtml}
        <div class="note-foot">
          <span>${escHtml(EXPECT_ICONS[item.response_expectation] || '')}${item.comment_count ? ` · ${item.comment_count} 条留言` : ''}</span>
          <div class="note-foot-actions">${ttsBtn}${ownerBtns}</div>
        </div>
      </article>`;
  }

  async function openNoteDetail(roomOwner, noteId) {
    try {
      const detail = await api('GET', `/api/rooms/${encodeURIComponent(roomOwner)}/notes/${encodeURIComponent(noteId)}?mark_opened=true`);
      openedDetailNote = detail;
      replyToComment = null;
      editingCommentId = null;
      renderDetailModal(detail);
      $('detailOverlay').classList.add('show');
      loadRoomNotes({ recordVisit: false });
    } catch (err) {
      showToast(err.message || '还不能打开这一页');
    }
  }

  function closeDetailModal() {
    $('detailOverlay').classList.remove('show');
    openedDetailNote = null;
    replyToComment = null;
    editingCommentId = null;
  }

  function renderDetailModal(note) {
    $('detailTitle').textContent = note.title || '无题';
    const isOwner = note.access_state === 'owner';
    const statusText = note.access_state === 'locked_unlocked'
      ? '暗号页 · 已解锁'
      : (STATUS_LABELS[note.status] || note.status);

    let freezeHtml = '';
    if (isOwner) {
      if (note.is_frozen) {
        const whoList = (note.opened_readers || []).map(r => `${actorName(r.viewer_id)}`).join('、');
        freezeHtml = `
          <div class="detail-freeze-banner">
            🔒 原文已固定：<strong>${escHtml(whoList || '受邀者')}</strong> 已实际读过正文，标题、正文与心情不能无痕修改，也不再撤回已读者的可见权限。你可以继续补充留言、扩邀新读者，或基于此篇另写关联新笔记。
          </div>`;
      } else {
        freezeHtml = `
          <div class="detail-freeze-banner mutable">
            ✏️ 目前还没有受邀者实际读过正文：你可以随时修改标题正文、调整可见范围或流转状态（私人页 ⇄ 暗号页 ⇄ 日记）。
          </div>`;
      }
    } else if (note.is_frozen) {
      freezeHtml = `<div class="detail-freeze-banner">📖 你已打开过这篇正文：作者为你保留了永久可见权，原文也会保持此刻的原貌。</div>`;
    }

    let passphraseHtml = '';
    if (isOwner && note.status === 'locked') {
      const pwText = note.passphrase
        ? `🔑 暗号：<strong>${escHtml(note.passphrase)}</strong>`
        : '🔑 暗号：未保留原文（写于支持查看原暗号之前，未读前可编辑重设）';
      const hintPart = note.passphrase_hint ? ` · 提示：${escHtml(note.passphrase_hint)}` : '';
      passphraseHtml = `<div class="detail-expect-banner">${pwText}${hintPart}</div>`;
    }

    let refHtml = '';
    if (note.referenced_note) {
      const ref = note.referenced_note;
      if (ref.accessible) {
        refHtml = `<button type="button" class="detail-ref-link" data-jump-note="${escHtml(ref.id)}" data-jump-owner="${escHtml(ref.owner_id)}">🔗 关联笔记：《${escHtml(ref.title || '无题')}》（${escHtml(ref.day_key)}）</button>`;
      } else {
        refHtml = `<div class="detail-expect-banner">🔗 关联了一篇 ${escHtml(ref.day_key)} 的旧笔记（当前未向你开放正文）</div>`;
      }
    }

    const ownerButtons = isOwner
      ? `<div class="detail-owner-actions">
          <button type="button" class="btn-secondary" id="detailEditBtn">${note.is_frozen ? '调整权限 / 流转' : '编辑 / 切换状态'}</button>
          <button type="button" class="btn-secondary" id="detailFollowBtn">+ 基于这篇续写</button>
          ${!note.is_frozen ? '<button type="button" class="btn-secondary" id="detailDeleteBtn" style="color:var(--danger)">删除</button>' : ''}
        </div>`
      : '';

    const ttsSection = note.owner_id !== 'user'
      ? `<div><button type="button" class="note-mini-btn" data-tts-id="${escHtml(note.id)}">▶ 听 TA 念给你听</button></div>`
      : '';

    const comments = note.comments || [];
    const commentsHtml = comments.length
      ? comments.map(c => renderCommentHTML(c)).join('')
      : '<div style="font-size:12px;color:var(--text3);">还没有留言，留一句给彼此看吧。</div>';

    const canCommentHtml = note.can_comment
      ? `
        <div class="comment-reply-banner" id="replyBanner" ${replyToComment ? '' : 'hidden'}>
          <span>回复 ${escHtml(replyToComment?.author_label || '')}：${escHtml(plainSnippet(replyToComment?.content || '', 36))}</span>
          <button type="button" class="note-mini-btn" id="cancelReplyBtn">取消回复</button>
        </div>
        <form class="comment-compose" id="commentForm">
          <textarea id="commentInput" placeholder="写下想补充或回应的话（保留作者、时间与回复关系）…"></textarea>
          <div style="display:flex;justify-content:flex-end;">
            <button type="submit" class="btn-primary">发送留言</button>
          </div>
        </form>`
      : `<div style="font-size:12px;color:var(--text3);">作者本篇未向你开放留言权限。</div>`;

    $('detailBody').innerHTML = `
      <div class="detail-meta-bar">
        <span class="note-status-badge ${escHtml(note.status)}">${escHtml(statusText)}</span>
        <span class="note-date">${escHtml(formatFullDateTime(note.created_at))}</span>
        ${note.mood ? `<span class="note-chip">${escHtml(note.mood)}</span>` : ''}
        ${isOwner ? `<span class="note-chip">可见：${note.readers?.length ? note.readers.map(actorName).join('、') : '仅自己'}</span>` : ''}
        ${isOwner ? `<span class="note-chip">可留言：${note.commenters?.length ? note.commenters.map(actorName).join('、') : '仅作者'}</span>` : ''}
      </div>
      <div class="detail-expect-banner">${escHtml(EXPECT_ICONS[note.response_expectation] || note.response_expectation_label || '')}</div>
      ${passphraseHtml}
      ${freezeHtml}
      ${refHtml}
      ${ttsSection}
      <div class="detail-content chatroom-md">${renderMarkdownBody(note.content)}</div>
      ${ownerButtons}
      <section class="comments-section">
        <h4>留言板（${comments.length}）</h4>
        <div id="detailCommentsList" style="display:flex;flex-direction:column;gap:8px;">${commentsHtml}</div>
        ${canCommentHtml}
      </section>
    `;

    // 绑定详情内事件
    $('detailBody').querySelector('[data-jump-note]')?.addEventListener('click', e => {
      const btn = e.currentTarget;
      openNoteDetail(btn.dataset.jumpOwner, btn.dataset.jumpNote);
    });
    $('detailBody').querySelector('[data-tts-id]')?.addEventListener('click', () => {
      toggleNoteTts(note.owner_id, note.id);
    });
    $('detailEditBtn')?.addEventListener('click', () => {
      const snapshot = note;
      closeDetailModal();
      openComposer(snapshot);
    });
    $('detailFollowBtn')?.addEventListener('click', () => {
      const refId = note.id;
      closeDetailModal();
      openComposer(null, { referencedNoteId: refId });
    });
    $('detailDeleteBtn')?.addEventListener('click', async () => {
      if (await deleteUserNote(note.id)) closeDetailModal();
    });

    $('detailCommentsList').querySelectorAll('[data-reply-cid]').forEach(btn => {
      btn.addEventListener('click', () => {
        const cid = btn.dataset.replyCid;
        replyToComment = comments.find(x => x.id === cid) || null;
        const banner = $('replyBanner');
        if (banner && replyToComment) {
          banner.hidden = false;
          banner.querySelector('span').textContent = `回复 ${replyToComment.author_label || actorName(replyToComment.author_id)}：${plainSnippet(replyToComment.content, 36)}`;
        }
        $('commentInput')?.focus();
      });
    });

    $('cancelReplyBtn')?.addEventListener('click', () => {
      replyToComment = null;
      if ($('replyBanner')) $('replyBanner').hidden = true;
    });

    $('detailCommentsList').querySelectorAll('[data-edit-cid]').forEach(btn => {
      btn.addEventListener('click', async () => {
        const cid = btn.dataset.editCid;
        const target = comments.find(x => x.id === cid);
        if (!target) return;
        const nextText = window.prompt('修改这条留言（保存后会保留“已编辑”标记）：', target.content);
        if (nextText === null) return;
        if (!nextText.trim()) {
          showToast('留言内容不能为空');
          return;
        }
        try {
          const res = await api('PUT', `/api/rooms/${encodeURIComponent(note.owner_id)}/notes/${encodeURIComponent(note.id)}/comments/${encodeURIComponent(cid)}`, {
            content: nextText.trim(),
          });
          if (res.note) {
            openedDetailNote = res.note;
            renderDetailModal(res.note);
            loadRoomNotes({ recordVisit: false });
          }
        } catch (err) {
          showToast(err.message || '编辑留言失败');
        }
      });
    });

    $('commentForm')?.addEventListener('submit', async e => {
      e.preventDefault();
      const input = $('commentInput');
      const text = input.value.trim();
      if (!text) return;
      try {
        const res = await api('POST', `/api/rooms/${encodeURIComponent(note.owner_id)}/notes/${encodeURIComponent(note.id)}/comments`, {
          content: text,
          reply_to_comment_id: replyToComment?.id || null,
        });
        if (res.note) {
          replyToComment = null;
          openedDetailNote = res.note;
          renderDetailModal(res.note);
          loadRoomNotes({ recordVisit: false });
        }
      } catch (err) {
        showToast(err.message || '留言失败');
      }
    });

    refreshTtsButtons();
  }

  function renderCommentHTML(c) {
    const editedMark = c.edited_at ? '<span class="comment-edited">（已编辑）</span>' : '';
    const replyQuote = c.reply_to_preview
      ? `<div class="comment-quote">↩ 回复 ${escHtml(c.reply_to_preview.author_label)}：${escHtml(c.reply_to_preview.excerpt)}</div>`
      : '';
    const canEdit = c.author_id === 'user';
    const actions = openedDetailNote?.can_comment || canEdit
      ? `<div class="comment-actions">
          ${openedDetailNote?.can_comment ? `<button type="button" class="note-mini-btn" data-reply-cid="${escHtml(c.id)}">回复</button>` : ''}
          ${canEdit ? `<button type="button" class="note-mini-btn" data-edit-cid="${escHtml(c.id)}">编辑</button>` : ''}
        </div>`
      : '';
    return `
      <div class="comment-item">
        <div class="comment-head">
          <span><span class="comment-author">${escHtml(c.author_label || actorName(c.author_id))}</span>${editedMark}</span>
          <span>${escHtml(formatFullDateTime(c.created_at))}</span>
        </div>
        ${replyQuote}
        <div class="comment-text">${escHtml(c.content)}</div>
        ${actions}
      </div>`;
  }

  async function deleteUserNote(noteId) {
    if (!window.confirm('确定删除这篇尚未被读过的笔记吗？')) return false;
    try {
      await api('DELETE', `/api/rooms/user/notes/${encodeURIComponent(noteId)}`);
      showToast('已删除');
      await loadOverview();
      await loadRoomNotes({ recordVisit: false });
      return true;
    } catch (err) {
      showToast(err.message || '删除失败');
      return false;
    }
  }

  // ── 编辑器 / 权限设置弹窗 ─────────────────────────────────

  async function openComposer(existingNote = null, opts = {}) {
    editorNote = existingNote;
    readersTouched = Boolean(existingNote);
    commentersTouched = Boolean(existingNote);

    if (!userNotesCache.length) {
      try {
        const res = await api('GET', '/api/rooms/user/notes?filter=all&record_visit=false');
        userNotesCache = (res.items || []).filter(i => i.access_state === 'owner');
      } catch (_) {}
    }

    const refSel = $('noteRefSelect');
    const options = userNotesCache
      .filter(n => !existingNote || n.id !== existingNote.id)
      .slice(0, 60)
      .map(n => `<option value="${escHtml(n.id)}">${escHtml(n.day_key)} · 《${escHtml(n.title || '无题')}》</option>`)
      .join('');
    refSel.innerHTML = `<option value="">不关联</option>${options}`;

    const isFrozen = Boolean(existingNote?.is_frozen);
    const openedSet = new Set((existingNote?.opened_readers || []).map(r => r.viewer_id));

    $('composerHeading').textContent = existingNote
      ? (isFrozen ? '调整笔记权限与流转' : '编辑笔记')
      : '在知的房间写一篇新笔记';

    const notice = $('composerFreezeNotice');
    if (isFrozen) {
      notice.hidden = false;
      notice.textContent = '这篇笔记已有受邀者读过正文：标题、正文、心情、暗号与关联笔记已固定；你仍可扩邀新读者、调整留言权与回应期待，或把暗号页公开成日记。';
    } else {
      notice.hidden = true;
    }

    editorStatus = existingNote?.status || 'private';
    $('noteTitleInput').value = existingNote?.title || '';
    $('noteMoodInput').value = existingNote?.mood || '';
    $('noteContentInput').value = existingNote?.content || '';
    $('notePassphraseInput').value = existingNote?.status === 'locked' ? (existingNote.passphrase || '') : '';
    $('notePassphraseInput').placeholder = existingNote?.status === 'locked'
      ? (existingNote.passphrase ? '输入开启这一页的暗号' : (isFrozen ? '历史旧笔记未保留暗号原文' : '留空则保持原暗号，输入新词则更换暗号'))
      : '输入开启这一页的暗号';
    $('noteHintInput').value = existingNote?.passphrase_hint || '';
    $('noteExpectSelect').value = existingNote?.response_expectation || 'open';
    refSel.value = existingNote?.referenced_note_id || opts.referencedNoteId || '';

    $('noteTitleInput').disabled = isFrozen;
    $('noteMoodInput').disabled = isFrozen;
    $('noteContentInput').disabled = isFrozen;
    $('notePassphraseInput').disabled = isFrozen;
    $('noteHintInput').disabled = isFrozen;
    refSel.disabled = isFrozen;

    const initReaders = new Set(existingNote?.readers || []);
    const initCommenters = new Set(existingNote?.commenters || []);
    document.querySelectorAll('#readersCheckboxes input').forEach(cb => {
      cb.checked = initReaders.has(cb.value);
      cb.disabled = isFrozen && openedSet.has(cb.value);
    });
    document.querySelectorAll('#commentersCheckboxes input').forEach(cb => {
      cb.checked = initCommenters.has(cb.value);
      cb.disabled = false;
    });

    syncEditorStatusUI();
    $('composerOverlay').classList.add('show');
  }

  function closeComposer() {
    $('composerOverlay').classList.remove('show');
    editorNote = null;
  }

  function syncEditorStatusUI() {
    const isFrozen = Boolean(editorNote?.is_frozen);
    document.querySelectorAll('#statusSegment .status-seg-btn').forEach(btn => {
      const st = btn.dataset.status;
      btn.classList.toggle('active', st === editorStatus);
      let disabled = false;
      if (isFrozen) {
        if (st === 'private') disabled = true;
        if (editorNote?.status === 'diary' && st === 'locked') disabled = true;
      }
      btn.disabled = disabled;
    });

    $('lockedFieldsGroup').hidden = editorStatus !== 'locked';
    $('lockedFieldsGroup').style.display = editorStatus === 'locked' ? 'flex' : 'none';
    $('permGridGroup').style.display = editorStatus === 'private' ? 'none' : 'grid';
  }

  function getCheckedValues(selector) {
    return Array.from(document.querySelectorAll(`${selector} input:checked`)).map(cb => cb.value);
  }

  async function submitComposer(e) {
    e.preventDefault();
    const isFrozen = Boolean(editorNote?.is_frozen);
    const readers = editorStatus === 'private' ? [] : getCheckedValues('#readersCheckboxes');
    const commenters = editorStatus === 'private' ? [] : getCheckedValues('#commentersCheckboxes');

    const payload = {
      status: editorStatus,
      readers,
      commenters,
      response_expectation: $('noteExpectSelect').value,
    };
    if (!isFrozen) {
      payload.title = $('noteTitleInput').value;
      payload.mood = $('noteMoodInput').value;
      payload.content = $('noteContentInput').value;
      payload.referenced_note_id = $('noteRefSelect').value || '';
      if (editorStatus === 'locked') {
        payload.passphrase = $('notePassphraseInput').value;
        payload.passphrase_hint = $('noteHintInput').value;
      }
    }

    try {
      if (editorNote) {
        await api('PUT', `/api/rooms/user/notes/${encodeURIComponent(editorNote.id)}`, payload);
        showToast('已更新');
      } else {
        await api('POST', '/api/rooms/user/notes', payload);
        showToast('已写入知的房间');
      }
      closeComposer();
      activeRoom = 'user';
      renderRoomTabs();
      renderFilters();
      await loadOverview();
      await loadRoomNotes({ recordVisit: false });
    } catch (err) {
      showToast(err.message || '保存失败');
    }
  }

  // ── 语音朗读 ──────────────────────────────────────────────

  function refreshTtsButtons() {
    document.querySelectorAll('[data-tts-id]').forEach(btn => {
      const id = btn.dataset.ttsId;
      const playing = roomTtsPlayingId === id && !roomTtsAudio.paused;
      const loading = roomTtsLoadingId === id;
      btn.textContent = loading ? '⏳ 生成中' : (playing ? '⏹ 停止' : '▶ 朗读');
      btn.classList.toggle('playing', playing);
    });
  }

  async function toggleNoteTts(roomOwner, noteId) {
    if (roomTtsPlayingId === noteId && !roomTtsAudio.paused) {
      roomTtsAudio.pause();
      roomTtsPlayingId = null;
      refreshTtsButtons();
      return;
    }
    roomTtsAudio.pause();
    roomTtsLoadingId = noteId;
    roomTtsPlayingId = null;
    refreshTtsButtons();
    try {
      const res = await api('POST', `/api/rooms/${encodeURIComponent(roomOwner)}/notes/${encodeURIComponent(noteId)}/tts`, {});
      roomTtsLoadingId = null;
      roomTtsPlayingId = noteId;
      roomTtsAudio.src = `${res.url}?t=${Date.now()}`;
      await roomTtsAudio.play();
    } catch (err) {
      roomTtsLoadingId = null;
      roomTtsPlayingId = null;
      showToast(err.message || '朗读失败');
    } finally {
      refreshTtsButtons();
    }
  }

  // ── 近期想法抽屉（只读非隐私的岚 / Lumi 脑海念头） ────────────────

  function thoughtActorLabel(actor) {
    const fallback = actor === 'connor' ? 'Lumi' : '岚';
    const rooms = overviewData?.rooms || [];
    const matched = rooms.find(r => r.owner_id === actor);
    return matched?.owner_name || fallback;
  }

  function renderRecentThoughts() {
    const titleEl = $('thoughtsDrawerTitle');
    if (titleEl) {
      titleEl.textContent = `${thoughtActorLabel(activeThoughtActor)}近期留在脑海里的念头（不含私人房间内容）`;
    }
    document.querySelectorAll('#thoughtsActorTabs .thought-actor-btn').forEach(btn => {
      const actor = btn.dataset.thoughtActor;
      const count = (thoughtItemsByActor[actor] || []).length;
      btn.classList.toggle('active', actor === activeThoughtActor);
      btn.textContent = count ? `${thoughtActorLabel(actor)} (${count})` : thoughtActorLabel(actor);
    });
    const items = thoughtItemsByActor[activeThoughtActor] || [];
    const list = $('recentThoughtsList');
    if (!items.length) {
      list.innerHTML = `<div style="font-size:12px;color:var(--text3);padding:6px 0;">${escHtml(thoughtActorLabel(activeThoughtActor))}现在没有特别留在心里的念头。</div>`;
      return;
    }
    list.innerHTML = items.map(item => `
      <article class="thought-item">
        <div class="thought-meta">
          <span>${escHtml(formatFullDateTime(item.updated_at || item.created_at))} · ${escHtml(THOUGHT_ACTIONS[item.source_action] || '自主活动')}</span>
          <div class="thought-actions">
            <button type="button" class="thought-action-btn" data-thought-promote="${escHtml(item.id)}" data-target="memory_card">存长期卡</button>
            <button type="button" class="thought-action-btn" data-thought-promote="${escHtml(item.id)}" data-target="private_note">移私人页</button>
            <button type="button" class="thought-dismiss" data-thought-id="${escHtml(item.id)}">归档</button>
          </div>
        </div>
        <div>${escHtml(item.content)}</div>
      </article>
    `).join('');
    list.querySelectorAll('[data-thought-promote]').forEach(btn => {
      btn.addEventListener('click', async () => {
        const thoughtId = btn.dataset.thoughtPromote;
        const target = btn.dataset.target || 'memory_card';
        btn.disabled = true;
        try {
          await api(
            'POST',
            `/api/idle-autonomy/recent-thoughts/${encodeURIComponent(thoughtId)}/promote?actor=${encodeURIComponent(activeThoughtActor)}`,
            { target },
          );
          await loadRecentThoughts();
          if (target === 'memory_card') {
            await loadThoughtCards();
            showToast('已升格为长期想法卡并同步记忆库');
          } else {
            loadOverview().catch(() => {});
            showToast('已转存为对方房间私人页（仅对方可见）');
          }
        } catch (err) {
          showToast(err.message || '转移失败');
        } finally {
          btn.disabled = false;
        }
      });
    });
    list.querySelectorAll('[data-thought-id]').forEach(btn => {
      btn.addEventListener('click', async () => {
        try {
          await api('DELETE', `/api/idle-autonomy/recent-thoughts/${encodeURIComponent(btn.dataset.thoughtId)}?actor=${encodeURIComponent(activeThoughtActor)}`);
          await loadRecentThoughts();
        } catch (_) { showToast('归档失败'); }
      });
    });
  }

  async function loadRecentThoughts() {
    try {
      const [aionRes, connorRes] = await Promise.all([
        api('GET', '/api/idle-autonomy/recent-thoughts?actor=aion&limit=20'),
        api('GET', '/api/idle-autonomy/recent-thoughts?actor=connor&limit=20'),
      ]);
      const pick = res => (res.items || []).filter(item => item.status === 'active' || item.status === 'resting');
      thoughtItemsByActor = {
        aion: pick(aionRes),
        connor: pick(connorRes),
      };
      const total = thoughtItemsByActor.aion.length + thoughtItemsByActor.connor.length;
      $('recentThoughtCount').textContent = total ? String(total) : '';
      renderRecentThoughts();
    } catch (_) {
      $('recentThoughtsList').innerHTML = '<div style="font-size:12px;color:var(--text3);">近期想法暂时无法读取。</div>';
    }
  }

  // ── 长期想法映射区（AI 房间专属，直连记忆卡片库） ───────────────

  function renderThoughtCards() {
    const section = $('thoughtCardsSection');
    if (!section) return;
    if (activeRoom !== 'aion' && activeRoom !== 'connor') {
      section.hidden = true;
      return;
    }
    section.hidden = false;
    const ownerLabel = thoughtActorLabel(activeRoom);
    $('thoughtCardsTitle').textContent = `💡 ${ownerLabel}的长期想法映射区（${thoughtCards.length}）`;
    const list = $('thoughtCardsList');
    if (!thoughtCards.length) {
      list.innerHTML = `<div class="rooms-empty" style="padding:14px 10px;">${escHtml(ownerLabel)}还没有长期想法卡片。从近期想法「存长期卡」、或点右上角新增，都会直接写入对应记忆库。</div>`;
      return;
    }
    list.innerHTML = thoughtCards.map(card => {
      const ts = Number(card.updated_at || card.created_at || 0);
      const timeText = Number.isFinite(ts) && ts > 0 ? formatFullDateTime(ts) : '';
      const storeLabel = card.store === 'chatroom' ? 'Lumi 想法卡' : '岚的想法卡';
      const staleLabel = (card.embedding_stale || card.embedding_ready === false) ? ' · 向量待重建' : '';
      return `
        <article class="thought-card-row">
          <div class="thought-card-top">
            <span>${escHtml(storeLabel)}${timeText ? ` · 更新于 ${escHtml(timeText)}` : ''}${escHtml(staleLabel)}</span>
            <div class="thought-actions">
              <button type="button" class="thought-action-btn" data-card-edit="${escHtml(card.id)}">编辑</button>
              <button type="button" class="thought-dismiss" data-card-archive="${escHtml(card.id)}">归档</button>
            </div>
          </div>
          <div class="thought-card-body">${escHtml(card.content)}</div>
          ${card.keywords ? `<div class="thought-card-kw">关键词：${escHtml(card.keywords)}</div>` : ''}
        </article>
      `;
    }).join('');

    list.querySelectorAll('[data-card-edit]').forEach(btn => {
      btn.addEventListener('click', () => {
        const matched = thoughtCards.find(c => String(c.id) === String(btn.dataset.cardEdit));
        if (matched) openThoughtCardModal(matched);
      });
    });
    list.querySelectorAll('[data-card-archive]').forEach(btn => {
      btn.addEventListener('click', () => archiveThoughtCard(btn.dataset.cardArchive));
    });
  }

  async function loadThoughtCards() {
    const reqRoom = activeRoom;
    if (reqRoom !== 'aion' && reqRoom !== 'connor') {
      thoughtCards = [];
      renderThoughtCards();
      return;
    }
    try {
      const res = await api('GET', `/api/rooms/${encodeURIComponent(reqRoom)}/thought-cards?limit=40`);
      if (reqRoom !== activeRoom) return;
      thoughtCards = Array.isArray(res.cards) ? res.cards : [];
      renderThoughtCards();
    } catch (err) {
      if (reqRoom !== activeRoom) return;
      $('thoughtCardsSection').hidden = false;
      $('thoughtCardsList').innerHTML = `<div class="rooms-empty" style="padding:14px 10px;">长期想法映射区加载失败：${escHtml(err.message || '请稍后再试')}</div>`;
    }
  }

  function openThoughtCardModal(card) {
    if (activeRoom !== 'aion' && activeRoom !== 'connor') return;
    editingThoughtCardId = card ? card.id : null;
    $('thoughtCardHeading').textContent = card ? `编辑 ${thoughtActorLabel(activeRoom)}的长期想法卡` : `为 ${thoughtActorLabel(activeRoom)} 新增长期想法卡`;
    $('thoughtCardContent').value = card?.content || '';
    $('thoughtCardKeywords').value = card?.keywords || '';
    $('thoughtCardOverlay').classList.add('show');
    setTimeout(() => $('thoughtCardContent').focus(), 40);
  }

  function closeThoughtCardModal() {
    editingThoughtCardId = null;
    $('thoughtCardOverlay').classList.remove('show');
  }

  async function submitThoughtCard(e) {
    e.preventDefault();
    if (activeRoom !== 'aion' && activeRoom !== 'connor') return;
    const content = $('thoughtCardContent').value.trim();
    const keywords = $('thoughtCardKeywords').value.trim();
    if (content.length < 4) {
      showToast('长期想法内容至少需要 4 个字');
      $('thoughtCardContent').focus();
      return;
    }
    const saveBtn = $('saveThoughtCardBtn');
    saveBtn.disabled = true;
    try {
      const payload = { content, keywords };
      if (editingThoughtCardId) {
        const saved = await api('PUT', `/api/rooms/${encodeURIComponent(activeRoom)}/thought-cards/${encodeURIComponent(editingThoughtCardId)}`, payload);
        if (saved?.card?.embedding_stale) {
          showToast('长期想法卡正文已更新，但向量重算失败，暂时沿用旧向量索引');
        } else if (saved?.card?.embedding_ready === false) {
          showToast('长期想法卡已保存；向量暂未生成，可稍后重建索引');
        } else {
          showToast('长期想法卡已更新并同步记忆库');
        }
      } else {
        const saved = await api('POST', `/api/rooms/${encodeURIComponent(activeRoom)}/thought-cards`, payload);
        if (saved?.card?.embedding_ready === false) {
          showToast('已新增长期想法卡；向量暂未生成，可稍后重建索引');
        } else {
          showToast('已新增长期想法卡并同步记忆库');
        }
      }
      closeThoughtCardModal();
      await loadThoughtCards();
    } catch (err) {
      showToast(err.message || '保存长期想法卡失败');
    } finally {
      saveBtn.disabled = false;
    }
  }

  async function archiveThoughtCard(cardId) {
    if (activeRoom !== 'aion' && activeRoom !== 'connor') return;
    try {
      await api('DELETE', `/api/rooms/${encodeURIComponent(activeRoom)}/thought-cards/${encodeURIComponent(cardId)}`);
      await loadThoughtCards();
      showToast('长期想法卡已归档（记忆库同步归档）');
    } catch (err) {
      showToast(err.message || '归档失败');
    }
  }

  // ── 事件绑定与初始化 ──────────────────────────────────────

  function bindEvents() {
    $('newNoteBtn').addEventListener('click', () => openComposer(null));
    $('closeDetailBtn').addEventListener('click', closeDetailModal);
    $('detailOverlay').addEventListener('click', e => {
      if (e.target.id === 'detailOverlay') closeDetailModal();
    });
    $('closeComposerBtn').addEventListener('click', closeComposer);
    $('cancelComposerBtn').addEventListener('click', closeComposer);
    $('composerOverlay').addEventListener('click', e => {
      if (e.target.id === 'composerOverlay') closeComposer();
    });
    $('composerForm').addEventListener('submit', submitComposer);

    document.querySelectorAll('#statusSegment .status-seg-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        if (btn.disabled) return;
        const nextStatus = btn.dataset.status;
        editorStatus = nextStatus;
        if (!editorNote && !readersTouched) {
          const checkReader = nextStatus === 'diary' || nextStatus === 'locked';
          document.querySelectorAll('#readersCheckboxes input').forEach(cb => {
            cb.checked = nextStatus === 'private' ? false : (checkReader && cb.value === 'aion');
          });
        }
        if (!editorNote && !commentersTouched) {
          const checkedReaders = new Set(getCheckedValues('#readersCheckboxes'));
          document.querySelectorAll('#commentersCheckboxes input').forEach(cb => {
            cb.checked = nextStatus === 'private' ? false : checkedReaders.has(cb.value);
          });
        }
        syncEditorStatusUI();
      });
    });

    document.querySelectorAll('#readersCheckboxes input').forEach(cb => {
      cb.addEventListener('change', () => { readersTouched = true; });
    });
    document.querySelectorAll('#commentersCheckboxes input').forEach(cb => {
      cb.addEventListener('change', () => { commentersTouched = true; });
    });

    $('ackAlertsBtn').addEventListener('click', async () => {
      try {
        await api('POST', '/api/rooms/user/events/ack', {});
        $('roomAlerts').hidden = true;
        await loadOverview();
      } catch (err) { showToast(err.message || '操作失败'); }
    });

    $('prevMonthBtn').addEventListener('click', () => {
      activeMonth = shiftMonth(activeMonth, -1);
      activeDate = '';
      renderMonthBar();
      loadRoomNotes({ recordVisit: false });
    });
    $('nextMonthBtn').addEventListener('click', () => {
      activeMonth = shiftMonth(activeMonth, 1);
      activeDate = '';
      renderMonthBar();
      loadRoomNotes({ recordVisit: false });
    });
    $('allMonthBtn').addEventListener('click', () => {
      activeMonth = '';
      activeDate = '';
      renderMonthBar();
      loadRoomNotes({ recordVisit: false });
    });
    $('toggleCalBtn').addEventListener('click', () => {
      calendarVisible = !calendarVisible;
      if (calendarVisible && !activeMonth) {
        activeMonth = currentMonthStr();
        renderMonthBar();
        loadRoomNotes({ recordVisit: false });
      } else {
        renderMiniCalendar();
      }
    });
    $('selectedDateChip').addEventListener('click', () => {
      activeDate = '';
      renderMonthBar();
      loadRoomNotes({ recordVisit: false });
    });

    $('roomSearchInput').addEventListener('input', e => {
      searchQuery = e.target.value;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => loadRoomNotes({ recordVisit: false }), 240);
    });

    $('recentThoughtsBtn').addEventListener('click', () => {
      const opening = $('thoughtsDrawer').hidden;
      if (opening && (activeRoom === 'aion' || activeRoom === 'connor')) {
        activeThoughtActor = activeRoom;
      }
      $('thoughtsDrawer').hidden = !opening;
      $('recentThoughtsBtn').classList.toggle('active', opening);
      $('recentThoughtsBtn').setAttribute('aria-expanded', String(opening));
      if (opening) loadRecentThoughts();
    });
    document.querySelectorAll('#thoughtsActorTabs .thought-actor-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        activeThoughtActor = btn.dataset.thoughtActor || 'aion';
        renderRecentThoughts();
      });
    });
    $('closeThoughtsBtn').addEventListener('click', () => {
      $('thoughtsDrawer').hidden = true;
      $('recentThoughtsBtn').classList.remove('active');
      $('recentThoughtsBtn').setAttribute('aria-expanded', 'false');
    });

    $('newThoughtCardBtn').addEventListener('click', () => openThoughtCardModal(null));
    $('closeThoughtCardBtn').addEventListener('click', closeThoughtCardModal);
    $('cancelThoughtCardBtn').addEventListener('click', closeThoughtCardModal);
    $('thoughtCardOverlay').addEventListener('click', e => {
      if (e.target.id === 'thoughtCardOverlay') closeThoughtCardModal();
    });
    $('thoughtCardForm').addEventListener('submit', submitThoughtCard);

    document.addEventListener('keydown', e => {
      if (e.key !== 'Escape') return;
      if ($('thoughtCardOverlay').classList.contains('show')) closeThoughtCardModal();
      else if ($('composerOverlay').classList.contains('show')) closeComposer();
      else if ($('detailOverlay').classList.contains('show')) closeDetailModal();
    });
  }

  async function init() {
    syncBodyThemeFromStorage();
    bindEvents();
    const params = new URLSearchParams(window.location.search);
    const reqRoom = params.get('room');
    if (reqRoom && ROOM_ORDER.includes(reqRoom)) {
      activeRoom = reqRoom;
    }
    renderFilters();
    await loadOverview();
    await Promise.all([
      loadRoomNotes({ recordVisit: true }),
      loadRecentThoughts(),
      loadThoughtCards(),
    ]);

    connectCommonWS(msg => {
      if (msg.type === 'rooms_changed') {
        loadOverview().catch(() => {});
        loadRoomNotes({ recordVisit: false });
        loadThoughtCards();
        if (openedDetailNote && msg.data?.owner_id === openedDetailNote.owner_id) {
          api('GET', `/api/rooms/${encodeURIComponent(openedDetailNote.owner_id)}/notes/${encodeURIComponent(openedDetailNote.id)}?mark_opened=false`)
            .then(detail => {
              if (openedDetailNote?.id === detail.id) {
                openedDetailNote = detail;
                renderDetailModal(detail);
              }
            })
            .catch(() => {});
        }
      } else if (msg.type === 'recent_thoughts_changed' && ['aion', 'connor'].includes(msg.data?.actor)) {
        loadRecentThoughts();
      } else if (
        ['memory_added', 'memory_updated', 'memory_deleted', 'memory_collection_changed'].includes(msg.type)
        && (activeRoom === 'aion' || activeRoom === 'connor')
      ) {
        loadThoughtCards();
      }
    }, {
      reconcile: () => {
        loadOverview().catch(() => {});
        loadRoomNotes({ recordVisit: false });
        loadRecentThoughts();
        loadThoughtCards();
      },
    });
  }

  init();
})();
