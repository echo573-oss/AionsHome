/* ── 窗口滚动压缩目录（Window TOC）共享侧栏组件 ── */
(function initWindowTocModule(global) {
  'use strict';

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatTime(ts) {
    if (!ts) return '';
    const d = new Date(Number(ts) * 1000);
    if (Number.isNaN(d.getTime())) return '';
    const hh = String(d.getHours()).padStart(2, '0');
    const mm = String(d.getMinutes()).padStart(2, '0');
    return `${hh}:${mm}`;
  }

  function formatVolumePeriod(startTs, endTs) {
    const asDate = ts => {
      const n = Number(ts);
      if (!Number.isFinite(n) || n <= 0) return null;
      const date = new Date(n * 1000);
      return Number.isNaN(date.getTime()) ? null : date;
    };
    const start = asDate(startTs);
    const end = asDate(endTs);
    if (!start && !end) return '';
    const dateLabel = date => `${date.getMonth() + 1}月${date.getDate()}日`;
    const timeLabel = date => formatTime(date.getTime() / 1000);
    const first = start || end;
    const last = end || start;
    const rangeCrossesYear = first.getFullYear() !== last.getFullYear();
    const stamp = date => `${rangeCrossesYear ? `${date.getFullYear()}年` : ''}${dateLabel(date)} ${timeLabel(date)}`;
    const startLabel = stamp(first);
    if (startLabel === stamp(last)) return startLabel;
    const sameDay = !rangeCrossesYear && dateLabel(first) === dateLabel(last);
    return `${startLabel}—${sameDay ? timeLabel(last) : stamp(last)}`;
  }

  function memoryDayForTs(ts) {
    const shifted = new Date(Math.max(Number(ts || 0), 86400) * 1000 - 5 * 3600 * 1000);
    const y = shifted.getFullYear();
    const m = String(shifted.getMonth() + 1).padStart(2, '0');
    const d = String(shifted.getDate()).padStart(2, '0');
    return `${y}-${m}-${d}`;
  }

  function formatDayLabel(dayKey) {
    const nowSec = Date.now() / 1000;
    const todayKey = memoryDayForTs(nowSec);
    const yesterdayKey = memoryDayForTs(nowSec - 86400);
    if (dayKey === todayKey) return '今天';
    if (dayKey === yesterdayKey) return '昨天';
    return dayKey || '未分组';
  }

  async function requestJson(url, options = {}) {
    const resp = await fetch(url, {
      ...options,
      headers: {
        'Content-Type': 'application/json',
        ...(options.headers || {}),
      },
    });
    const text = await resp.text();
    let data = null;
    if (text) {
      try { data = JSON.parse(text); } catch { data = { detail: text }; }
    }
    if (!resp.ok) {
      throw new Error(data?.detail || data?.error || `请求失败 (${resp.status})`);
    }
    return data;
  }

  class WindowTocController {
    constructor(options) {
      this.scopeType = options.scopeType;
      this.panes = {
        list: options.listPaneEl,
        toc: options.tocPaneEl,
        shortcuts: options.stackEl?.querySelector('[data-wtoc-pane="shortcuts"]'),
      };
      this.tocBodyEl = options.tocBodyEl;
      this.listCountEl = options.listCountEl;
      this.tocCountEl = options.tocCountEl;
      this.getScopeId = options.getScopeId;
      this.getContextLimit = options.getContextLimit || (() => 30);
      this.onJump = options.onJump;
      this.nativeModalHost = options.nativeModalHost;
      this.closeMobileSidebar = options.closeMobileSidebar || (() => {});
      this.notify = options.notify || ((msg) => {
        if (typeof global.toast === 'function') global.toast(msg);
      });
      this.fetcher = options.fetcher || requestJson;

      this.activePane = 'list';
      this.shortcutsPinKey = `aionshome.wtoc.shortcutsPinned.${this.scopeType}`;
      this.shortcutsPinned = false;
      if (this.panes.shortcuts) {
        try { this.shortcutsPinned = global.localStorage?.getItem(this.shortcutsPinKey) === '1'; } catch {}
      }
      this.shortcutsOpen = this.shortcutsPinned;
      this.scopeId = '';
      this.payload = null;
      this.loadError = '';
      this.loading = false;
      this._resetScrollNextRender = false;
      this.searchQuery = '';
      this.showSummaries = false;
      this.mergeMode = false;
      this.selectedIds = new Set();
      this.expandedDays = new Set();
      this.expandedChapters = new Set();
      this.expandedVolumes = new Set();
      this.hasInitializedDays = false;
      this._refreshSeq = 0;
      this._injectModeOps = new Map();
      this._composingSearch = false;
      this._shellContainerEl = null;
      this._shellRootEl = null;
      this._searchInputEl = null;
      this._actionsBarEl = null;
      this._statusBarEl = null;
      this._listEl = null;
      this._mergeSlotEl = null;

      this._bindHeaderClicks();
      this._renderPaneState();
      this._renderTocBody();
    }

    _bindHeaderClicks() {
      for (const [key, pane] of Object.entries(this.panes)) {
        const header = pane?.querySelector(`[data-wtoc-toggle="${key}"]`);
        header?.addEventListener('click', () => this.switchPane(key));
      }
      this.panes.shortcuts?.querySelector('[data-wtoc-pin-shortcuts]')?.addEventListener('click', () => {
        this.shortcutsPinned = !this.shortcutsPinned;
        if (this.shortcutsPinned) this.shortcutsOpen = true;
        try { global.localStorage?.setItem(this.shortcutsPinKey, this.shortcutsPinned ? '1' : '0'); } catch {}
        this._renderPaneState();
      });
    }

    setListCount(count) {
      if (this.listCountEl) {
        this.listCountEl.textContent = count > 0 ? `${count}` : '0';
      }
    }

    _renderPaneState() {
      for (const [key, el] of Object.entries(this.panes)) {
        if (!el) continue;
        const open = key === 'shortcuts' ? this.shortcutsOpen : key === this.activePane;
        const header = el.querySelector(`[data-wtoc-toggle="${key}"]`);
        el.classList.toggle('is-open', open);
        header?.setAttribute('aria-expanded', String(open));
        if (key === 'shortcuts') {
          header?.setAttribute('aria-disabled', String(this.shortcutsPinned));
          const pin = el.querySelector('[data-wtoc-pin-shortcuts]');
          pin?.setAttribute('aria-pressed', String(this.shortcutsPinned));
          pin?.setAttribute('title', this.shortcutsPinned ? '取消固定快捷入口' : '将快捷入口固定在底部');
        }
      }
    }

    switchPane(pane) {
      if (pane === 'shortcuts') {
        if (!this.panes.shortcuts || this.shortcutsPinned) return;
        this.shortcutsOpen = !this.shortcutsOpen;
        this._renderPaneState();
        return;
      }
      this.activePane = pane === 'toc' ? 'toc' : 'list';
      this._renderPaneState();
      if (this.activePane === 'toc' && this.scopeId) {
        this.refresh();
      }
    }

    setScope(scopeId) {
      const nextId = String(scopeId || '').trim();
      if (nextId !== this.scopeId) {
        this.scopeId = nextId;
        this.payload = null;
        this.loadError = '';
        this._resetScrollNextRender = true;
        this._composingSearch = false;
        this.mergeMode = false;
        this.selectedIds.clear();
        this.expandedDays.clear();
        this.expandedChapters.clear();
        this.expandedVolumes.clear();
        this.hasInitializedDays = false;
        const modal = global.document?.getElementById?.('wtocSharedModalOverlay');
        if (this.nativeModalHost && modal?.open) modal.close();
        else modal?.classList?.remove?.('show');
        this._renderTocBody();
      }
      if (this.scopeId) {
        this.refresh();
      } else if (this.tocCountEl) {
        this.tocCountEl.textContent = '0';
      }
    }

    async refresh() {
      const sid = this.scopeId || (typeof this.getScopeId === 'function' ? this.getScopeId() : '');
      if (!sid) {
        this.payload = null;
        this.loadError = '';
        if (this.tocCountEl) this.tocCountEl.textContent = '0';
        this._renderTocBody();
        return null;
      }
      this.scopeId = sid;
      const seq = ++this._refreshSeq;
      this.loading = true;
      const limit = Number(this.getContextLimit?.() || 30) || 30;
      try {
        const url = `/api/window-toc?scope_type=${encodeURIComponent(this.scopeType)}&scope_id=${encodeURIComponent(sid)}&context_limit=${encodeURIComponent(limit)}`;
        const data = await this.fetcher(url);
        if (seq !== this._refreshSeq || sid !== this.scopeId) return null;
        this.loadError = '';
        this.payload = data;
        const count = Array.isArray(data?.chapters) ? data.chapters.length : 0;
        if (this.tocCountEl) this.tocCountEl.textContent = `${count}`;
        if (!this.hasInitializedDays && count > 0) {
          const days = [...new Set(data.chapters.map(c => c.day_key || '未分组'))];
          days.slice(-2).forEach(d => this.expandedDays.add(d));
          this.hasInitializedDays = true;
        }
        return data;
      } catch (err) {
        console.warn('[WindowTOC] refresh failed:', err);
        if (seq === this._refreshSeq && sid === this.scopeId) {
          this.loadError = err?.message || '目录加载失败';
        }
        return null;
      } finally {
        if (seq === this._refreshSeq && sid === this.scopeId) {
          this.loading = false;
          this._renderTocBody();
        }
      }
    }

    onWsEvent(msg) {
      if (!msg || !msg.type) return;
      const d = msg.data || {};
      if (d.scope_type !== this.scopeType || d.scope_id !== this.scopeId) return;
      if (msg.type === 'window_toc_updated') {
        this.refresh();
      } else if (msg.type === 'window_toc_backfill_status') {
        if (!this.payload) this.payload = {};
        this.payload.backfill = d;
        this._renderTocBody();
      }
    }

    async jumpChapter(chapterId) {
      const originScopeId = this.scopeId;
      if (!originScopeId) return;
      try {
        const res = await this.fetcher(`/api/window-toc/chapters/${encodeURIComponent(chapterId)}/jump`);
        if (this.scopeId !== originScopeId || (res?.scope_id && res.scope_id !== originScopeId)) {
          return;
        }
        if (res?.ok && res.msg_id && typeof this.onJump === 'function') {
          const chapter = this._findChapter(chapterId);
          await this.onJump(res.msg_id, chapter, originScopeId);
          if (this.scopeId === originScopeId) {
            this.closeMobileSidebar?.();
          }
        }
      } catch (err) {
        if (this.scopeId === originScopeId) {
          this.notify(err.message || '定位原话失败');
        }
      }
    }

    async toggleEnabled() {
      const originScopeId = this.scopeId;
      if (!originScopeId) return;
      const cur = this.payload?.state?.enabled ?? this.scopeType !== 'theater';
      try {
        await this.fetcher('/api/window-toc/state', {
          method: 'PATCH',
          body: JSON.stringify({
            scope_type: this.scopeType,
            scope_id: originScopeId,
            enabled: !cur,
          }),
        });
        if (this.scopeId !== originScopeId) return;
        await this.refresh();
        this.notify(!cur ? '本窗口已开启自动滚动目录' : '本窗口已暂停自动滚动目录');
      } catch (err) {
        if (this.scopeId === originScopeId) {
          this.notify(err.message || '切换失败');
        }
      }
    }

    setInjectMode(mode) {
      const originScopeId = this.scopeId;
      if (!originScopeId) return Promise.resolve();
      if (!['off', 'standard', 'detailed'].includes(mode)) return Promise.resolve();

      const existing = this._injectModeOps.get(originScopeId);
      if (existing) {
        if (existing.desiredMode !== mode) {
          existing.desiredMode = mode;
          if (this.scopeId === originScopeId) {
            this._renderTocBody();
          }
        }
        return existing.promise;
      }

      const curMode = this.payload?.state?.inject_mode || 'standard';
      if (curMode === mode) return Promise.resolve();

      const op = { desiredMode: mode, promise: null };
      this._injectModeOps.set(originScopeId, op);
      if (this.scopeId === originScopeId) {
        this._renderTocBody();
      }

      const msgMap = {
        off: '已设为「不注入」：侧栏仍保留目录，不会发给 AI',
        standard: '已设为「标准」注入模式',
        detailed: '已设为「详细」模式：注入更多章节，新摘要保留更多论点与细节',
      };

      op.promise = (async () => {
        let lastConfirmed = mode;
        let failed = false;
        try {
          while (true) {
            const targetMode = op.desiredMode;
            let res;
            try {
              res = await this.fetcher('/api/window-toc/state', {
                method: 'PATCH',
                body: JSON.stringify({
                  scope_type: this.scopeType,
                  scope_id: originScopeId,
                  inject_mode: targetMode,
                }),
              });
              if (res?.ok !== true) {
                throw new Error(res?.error || res?.detail || '切换模式失败');
              }
            } catch (err) {
              // 丢回包不等于未落库，仍要实际提交后来选择的档位。
              if (op.desiredMode !== targetMode) continue;
              throw err;
            }
            const confirmed = ['off', 'standard', 'detailed'].includes(res.inject_mode)
              ? res.inject_mode
              : targetMode;
            lastConfirmed = confirmed;
            if (this.scopeId === originScopeId && this.payload?.state) {
              this.payload.state.inject_mode = confirmed;
            }
            if (op.desiredMode === targetMode) {
              break;
            }
          }
        } catch (err) {
          failed = true;
          if (this._injectModeOps.get(originScopeId) === op) {
            this._injectModeOps.delete(originScopeId);
          }
          if (this.scopeId === originScopeId) {
            this.notify(err?.message || '切换模式失败');
            this._renderTocBody();
            await this.refresh().catch(() => {});
          }
          return;
        } finally {
          if (this._injectModeOps.get(originScopeId) === op) {
            this._injectModeOps.delete(originScopeId);
          }
        }

        if (!failed && this.scopeId === originScopeId) {
          await this.refresh().catch(() => {});
          const newer = this._injectModeOps.get(originScopeId);
          if (!newer && this.scopeId === originScopeId) {
            const shown = ['off', 'standard', 'detailed'].includes(this.payload?.state?.inject_mode)
              ? this.payload.state.inject_mode
              : lastConfirmed;
            if (msgMap[shown]) this.notify(msgMap[shown]);
          }
        }
      })();

      return op.promise;
    }

    async triggerNow() {
      const originScopeId = this.scopeId;
      if (!originScopeId) return;
      try {
        const res = await this.fetcher('/api/window-toc/trigger', {
          method: 'POST',
          body: JSON.stringify({
            scope_type: this.scopeType,
            scope_id: originScopeId,
            keep_recent: Number(this.getContextLimit?.() || 30) || 30,
            force: true,
          }),
        });
        if (this.scopeId !== originScopeId) return;
        if (res?.skipped === 'no_overflow') {
          this.notify('目前没有超出当前上下文窗口的未编目新消息');
        } else if (res?.skipped === 'in_flight') {
          this.notify('该窗口正在整理目录中，请稍候');
        } else if (res?.skipped === 'stale_snapshot') {
          this.notify('整理期间原话有变动，本次结果已作废，请重试');
        } else if (res?.skipped === 'disabled') {
          this.notify('本窗口自动整理已暂停');
        } else if (res?.skipped === 'cooldown') {
          this.notify('上次整理刚失败，正在冷却中，请稍后再试');
        } else if (res?.skipped) {
          this.notify('暂未触发整理，请稍后再试');
        } else if (res?.ok) {
          this.notify(`已整理 ${res.processed_messages || 0} 条消息进目录`);
        } else {
          this.notify(res?.error || '整理失败');
        }
        await this.refresh();
      } catch (err) {
        if (this.scopeId === originScopeId) {
          this.notify(err.message || '整理失败');
        }
      }
    }

    async regenerateChapter(chapterId) {
      const originScopeId = this.scopeId;
      if (!originScopeId) return;
      const genModeLabel = this.payload?.state?.inject_mode === 'detailed' ? '详细' : '标准';
      try {
        await this.fetcher(`/api/window-toc/chapters/${encodeURIComponent(chapterId)}/regenerate`, {
          method: 'POST',
          body: JSON.stringify({}),
        });
        if (this.scopeId !== originScopeId) return;
        await this.refresh();
        this.notify(`章节摘要已按「${genModeLabel}」档重新生成`);
      } catch (err) {
        if (this.scopeId === originScopeId) {
          this.notify(err.message || '重生成失败');
        }
      }
    }

    async deleteChapter(chapterId) {
      const originScopeId = this.scopeId;
      if (!originScopeId) return;
      const msg = '确定删除这条目录章节？（不会删除原始聊天记录）';
      const confirmed = typeof global.aionConfirm === 'function'
        ? await global.aionConfirm(msg, { title: '删除目录章节', confirmText: '删除', danger: true })
        : (typeof global.confirm === 'function' ? global.confirm(msg) : true);
      if (!confirmed) {
        return;
      }
      try {
        await this.fetcher(`/api/window-toc/chapters/${encodeURIComponent(chapterId)}`, {
          method: 'DELETE',
        });
        if (this.scopeId !== originScopeId) return;
        this.selectedIds.delete(chapterId);
        await this.refresh();
      } catch (err) {
        if (this.scopeId === originScopeId) {
          this.notify(err.message || '删除失败');
        }
      }
    }

    _findChapter(chapterId) {
      const chapter = (this.payload?.chapters || []).find(c => c.id === chapterId);
      if (chapter || this.scopeType !== 'theater') return chapter || null;
      return (this.payload?.volumes || []).find(c => c.id === chapterId) || null;
    }

    openEditModal(chapterId) {
      const originScopeId = this.scopeId;
      if (!originScopeId) return;
      const ch = this._findChapter(chapterId);
      if (!ch) return;
      const isStale = ch.status === 'stale';
      const curMode = this.payload?.state?.inject_mode || 'standard';
      const maxSummaryLen = 600;
      const summaryLabel = isStale
        ? '要点摘要（最多600字；原话已变动，修改摘要或点重生成后才能恢复注入）'
        : (this.scopeType === 'theater' && ch.level && ch.ai_visible === 0
          ? '总览摘要（最多600字；子幕已修改，保存新的总览摘要后恢复注入）'
          : (curMode === 'off'
          ? '要点摘要（最多600字；当前设为不注入，仅留侧栏查看）'
          : (curMode === 'detailed'
            ? '要点摘要（最多600字；修改后会同步给 AI）'
            : '要点摘要（最多600字；当前为标准档，发给 AI 时最多截取前320字）')));
      this._showModal({
        title: this.scopeType === 'theater' ? (ch.level ? '编辑阶段总览' : '编辑分幕摘要') : '编辑目录章节',
        bodyHtml: `
          <div>
            <label for="wtocEditTitle">章节标题</label>
            <input type="text" id="wtocEditTitle" maxlength="40" value="${esc(ch.title)}">
          </div>
          <div>
            <label for="wtocEditSummary">${esc(summaryLabel)}</label>
            <textarea id="wtocEditSummary" maxlength="${maxSummaryLen}">${esc(ch.summary)}</textarea>
          </div>
        `,
        confirmText: '保存',
        onConfirm: async (modalEl) => {
          if (this.scopeId !== originScopeId) {
            throw new Error('窗口已切换，请重新打开编辑框');
          }
          const title = modalEl.querySelector('#wtocEditTitle')?.value?.trim() || '';
          const summary = modalEl.querySelector('#wtocEditSummary')?.value?.trim() || '';
          if (!title || !summary) throw new Error('标题和摘要不能为空');
          const updates = {};
          if (title !== String(ch.title || '').trim()) updates.title = title;
          if (summary !== String(ch.summary || '').trim()) updates.summary = summary;
          if (!Object.keys(updates).length) return;
          if (!ch.edit_version) throw new Error('目录版本不可用，请刷新后重新打开编辑框');
          await this.fetcher(`/api/window-toc/chapters/${encodeURIComponent(chapterId)}`, {
            method: 'PATCH',
            body: JSON.stringify({ ...updates, expected_version: ch.edit_version }),
          });
          if (this.scopeId !== originScopeId) return;
          await this.refresh();
          this.notify('目录章节已更新');
        },
      });
    }

    _isSelectedContiguous() {
      const chapters = Array.isArray(this.payload?.chapters) ? this.payload.chapters : [];
      if (this.selectedIds.size < 2) return false;
      const indices = [];
      chapters.forEach((ch, idx) => {
        if (this.selectedIds.has(ch.id)) indices.push(idx);
      });
      if (indices.length !== this.selectedIds.size) return false;
      for (let i = 1; i < indices.length; i += 1) {
        if (indices[i] !== indices[i - 1] + 1) return false;
      }
      return true;
    }

    async runAiMerge() {
      const originScopeId = this.scopeId;
      const selectedSnapshot = [...this.selectedIds];
      if (!originScopeId) return;
      if (selectedSnapshot.length < 2) {
        this.notify('请至少勾选 2 个章节');
        return;
      }
      if (!this._isSelectedContiguous()) {
        this.notify('只能合并相邻的章节');
        return;
      }
      const genModeLabel = this.payload?.state?.inject_mode === 'detailed' ? '详细' : '标准';
      try {
        await this.fetcher('/api/window-toc/merge', {
          method: 'POST',
          body: JSON.stringify({
            scope_type: this.scopeType,
            scope_id: originScopeId,
            chapter_ids: selectedSnapshot,
            mode: 'ai',
          }),
        });
        if (this.scopeId !== originScopeId) return;
        this.mergeMode = false;
        this.selectedIds.clear();
        await this.refresh();
        this.notify(`已按「${genModeLabel}」档合并并替换所选章节`);
      } catch (err) {
        if (this.scopeId === originScopeId) {
          this.notify(err.message || 'AI 合并失败');
        }
      }
    }

    openManualMergeModal() {
      const originScopeId = this.scopeId;
      const selectedSnapshot = [...this.selectedIds];
      if (!originScopeId) return;
      if (selectedSnapshot.length < 2) {
        this.notify('请至少勾选 2 个章节');
        return;
      }
      if (!this._isSelectedContiguous()) {
        this.notify('只能合并相邻的章节');
        return;
      }
      const chosen = (this.payload?.chapters || []).filter(c => selectedSnapshot.includes(c.id));
      const hasStale = chosen.some(c => c.status === 'stale');
      const maxSummaryLen = 600;
      const defaultTitle = chosen.slice(0, 2).map(c => c.title).join(' · ').slice(0, 40);
      const combinedSummary = chosen.map(c => c.summary).join('；');
      const tooLong = combinedSummary.length > maxSummaryLen;
      const defaultSummary = hasStale || tooLong ? '' : combinedSummary;
      const summaryPlaceholder = hasStale
        ? '包含原话已变动章节，请重新填写合并后的摘要'
        : (tooLong ? '原摘要合计超过600字，请填写精简后的摘要' : '');
      this._showModal({
        title: `手动合并（${chosen.length} 章）`,
        bodyHtml: `
          <div>
            <label>合并后标题</label>
            <input type="text" id="wtocMergeTitle" maxlength="40" value="${esc(defaultTitle)}">
          </div>
          <div>
            <label>合并后摘要</label>
            <textarea id="wtocMergeSummary" maxlength="${maxSummaryLen}" placeholder="${esc(summaryPlaceholder)}">${esc(defaultSummary)}</textarea>
          </div>
        `,
        confirmText: '确认合并',
        onConfirm: async (modalEl) => {
          if (this.scopeId !== originScopeId) {
            throw new Error('窗口已切换，请重新选择要合并的章节');
          }
          const title = modalEl.querySelector('#wtocMergeTitle')?.value?.trim() || '';
          const summary = modalEl.querySelector('#wtocMergeSummary')?.value?.trim() || '';
          if (!title || !summary) throw new Error('标题和摘要不能为空');
          if (chosen.length !== selectedSnapshot.length || chosen.some(c => !c.edit_version)) {
            throw new Error('目录版本不可用，请刷新后重新打开合并框');
          }
          await this.fetcher('/api/window-toc/merge', {
            method: 'POST',
            body: JSON.stringify({
              scope_type: this.scopeType,
              scope_id: originScopeId,
              chapter_ids: selectedSnapshot,
              mode: 'manual',
              title,
              summary,
              expected_versions: Object.fromEntries(chosen.map(c => [c.id, c.edit_version])),
            }),
          });
          if (this.scopeId !== originScopeId) return;
          this.mergeMode = false;
          this.selectedIds.clear();
          await this.refresh();
          this.notify('已手动合并所选章节');
        },
      });
    }

    async openBackfillModal() {
      const originScopeId = this.scopeId;
      if (!originScopeId) return;
      const olderCount = Number(this.payload?.unindexed_older_count || 0);
      const isArchiveOrder = !!this.payload?.archive_order;
      let models = [];
      try {
        const res = await this.fetcher('/api/window-toc/backfill/models');
        models = Array.isArray(res?.models) ? res.models : [];
      } catch (err) {
        if (this.scopeId === originScopeId) {
          this.notify(err.message || '加载模型列表失败');
        }
        return;
      }
      if (this.scopeId !== originScopeId) return;
      if (!models.length) {
        this.notify('当前没有可用的补全模型');
        return;
      }
      const preferred = models.find(m => m.recommended) || models[0];
      const optionsHtml = models.map(m => {
        const hint = m.slow_serial ? '（串行慢速）' : (m.recommended ? '（推荐快模型）' : '');
        return `<option value="${esc(m.key)}"${m.key === preferred.key ? ' selected' : ''}>${esc(m.key)}${hint}</option>`;
      }).join('');
      const last7dOptionHtml = isArchiveOrder
        ? ''
        : '<option value="last_7d">最近 7 天内未编目消息</option>';

      this._showModal({
        title: '补全老消息目录',
        bodyHtml: `
          <p class="wtoc-modal-hint">当前窗口更早还有 <b>${olderCount}</b> 条历史消息未编目。为了不干扰正常聊天与节省额度，老消息请按需自选模型和范围补全。</p>
          <div>
            <label>选择补全模型</label>
            <select id="wtocBackfillModel">${optionsHtml}</select>
          </div>
          <div>
            <label>补全范围（从最近的未编目消息往回扫）</label>
            <select id="wtocBackfillRange">
              <option value="last_100" selected>最近 100 条未编目消息</option>
              <option value="last_200">最近 200 条未编目消息</option>
              ${last7dOptionHtml}
              <option value="all">全部未编目消息（${olderCount} 条）</option>
            </select>
          </div>
        `,
        confirmText: '开始补全',
        onConfirm: async (modalEl) => {
          if (this.scopeId !== originScopeId) {
            throw new Error('窗口已切换，请重新打开补全面板');
          }
          const modelKey = modalEl.querySelector('#wtocBackfillModel')?.value || '';
          const rangeMode = modalEl.querySelector('#wtocBackfillRange')?.value || 'last_100';
          const res = await this.fetcher('/api/window-toc/backfill', {
            method: 'POST',
            body: JSON.stringify({
              scope_type: this.scopeType,
              scope_id: originScopeId,
              model_key: modelKey,
              range_mode: rangeMode,
            }),
          });
          if (this.scopeId !== originScopeId) return;
          await this.refresh();
          if (res && res.ok === false) {
            this.notify(res.error || '该窗口正在补全历史目录');
            return;
          }
          this.notify('已开始后台补全历史目录');
        },
      });
    }

    async stopBackfill() {
      const originScopeId = this.scopeId;
      if (!originScopeId) return;
      try {
        await this.fetcher('/api/window-toc/backfill/stop', {
          method: 'POST',
          body: JSON.stringify({ scope_type: this.scopeType, scope_id: originScopeId }),
        });
        if (this.scopeId === originScopeId) {
          this.notify('正在停止历史补全...');
        }
      } catch (err) {
        if (this.scopeId === originScopeId) {
          this.notify(err.message || '停止失败');
        }
      }
    }

    _showModal({ title, bodyHtml, confirmText, onConfirm }) {
      const doc = global.document;
      if (!doc?.body) return;
      const native = Boolean(this.nativeModalHost);
      let overlay = doc.getElementById('wtocSharedModalOverlay');
      if (!overlay) {
        overlay = doc.createElement(native ? 'dialog' : 'div');
        overlay.id = 'wtocSharedModalOverlay';
        overlay.className = native ? 'theater-toc-editor' : 'wtoc-modal-overlay';
        if (native) overlay.setAttribute('aria-labelledby', 'wtocEditHeading');
        overlay.addEventListener('click', (e) => {
          if (!native && e.target === overlay) overlay.classList.remove('show');
        });
        (this.nativeModalHost || doc.body).appendChild(overlay);
      }
      const close = () => native ? overlay.close() : overlay.classList.remove('show');
      overlay.innerHTML = `
        <div class="wtoc-modal"${native ? '' : ' role="dialog" aria-modal="true"'}>
          <h3 id="wtocEditHeading">${esc(title)}</h3>
          ${bodyHtml}
          ${native ? '<p class="wtoc-modal-hint" role="alert" data-wtoc-error></p>' : ''}
          <div class="wtoc-modal-actions">
            <button type="button" class="wtoc-btn-secondary" data-wtoc-cancel>取消</button>
            <button type="button" class="wtoc-btn-primary" data-wtoc-confirm>${esc(confirmText || '确定')}</button>
          </div>
        </div>
      `;
      if (native) {
        if (!overlay.open) overlay.showModal();
      } else {
        overlay.classList.add('show');
      }
      overlay.querySelector('[data-wtoc-cancel]')?.addEventListener('click', () => {
        close();
      });
      const confirmBtn = overlay.querySelector('[data-wtoc-confirm]');
      confirmBtn?.addEventListener('click', async () => {
        confirmBtn.disabled = true;
        const error = overlay.querySelector('[data-wtoc-error]');
        if (error) error.textContent = '';
        try {
          await onConfirm(overlay);
          if (!native || overlay.contains(confirmBtn)) close();
        } catch (err) {
          if (error) error.textContent = err.message || '操作失败';
          else this.notify(err.message || '操作失败');
        } finally {
          confirmBtn.disabled = false;
        }
      });
    }

    _filteredChapters() {
      const chapters = Array.isArray(this.payload?.chapters) ? this.payload.chapters : [];
      const q = this.searchQuery.trim().toLowerCase();
      if (!q) return chapters;
      return chapters.filter(c =>
        String(c.title || '').toLowerCase().includes(q)
        || String(c.summary || '').toLowerCase().includes(q)
      );
    }

    _renderChapterCard(ch) {
      const isExpanded = this.showSummaries || this.expandedChapters.has(ch.id);
      const isStale = ch.status === 'stale';
      const selected = this.selectedIds.has(ch.id);
      const timeText = formatTime(ch.start_ts);
      return `
        <div class="wtoc-chapter${isStale ? ' is-stale' : ''}" data-wtoc-chapter="${esc(ch.id)}">
          <div class="wtoc-chapter-head">
            ${this.mergeMode ? `<input type="checkbox" class="wtoc-select-box" data-wtoc-select="${esc(ch.id)}" ${selected ? 'checked' : ''} aria-label="选择章节">` : ''}
            <button type="button" class="wtoc-chapter-jump" data-wtoc-jump="${esc(ch.id)}" title="点击跳回这段原话">
              <span class="wtoc-chapter-title">${esc(ch.title)}</span>
              <span class="wtoc-chapter-sub">
                <span>${esc(timeText)}</span>
                <span>· ${Number(ch.msg_count || 0)}条</span>
                ${isStale ? '<span class="wtoc-stale-tag">原话已变动 · 暂不注入</span>' : ''}
              </span>
            </button>
            ${this.scopeType === 'theater' ? this._renderEditButton(ch) : ''}
            <button type="button" class="wtoc-expand-btn" data-wtoc-detail="${esc(ch.id)}" aria-expanded="${isExpanded}" title="展开摘要与操作">${isExpanded ? '▾' : '▸'}</button>
          </div>
          ${isExpanded ? `
            <div class="wtoc-chapter-detail">
              ${this._renderSummary(ch)}
              ${this.scopeType === 'theater' ? '' : `<div class="wtoc-chapter-ops">
                <button type="button" class="wtoc-op-btn" data-wtoc-edit="${esc(ch.id)}">编辑</button>
                <button type="button" class="wtoc-op-btn" data-wtoc-regen="${esc(ch.id)}" title="按当前「${this.payload?.state?.inject_mode === 'detailed' ? '详细' : '标准'}」档位重新生成并替换摘要">重生成</button>
                <button type="button" class="wtoc-op-btn danger" data-wtoc-del="${esc(ch.id)}">删除</button>
              </div>`}
            </div>
          ` : ''}
        </div>
      `;
    }

    _renderEditButton(ch) {
      return `<button type="button" class="wtoc-op-btn" data-wtoc-edit="${esc(ch.id)}" aria-label="编辑标题和摘要">编辑</button>`;
    }

    _renderSummary(ch) {
      if (this.scopeType !== 'theater') return `<div class="wtoc-chapter-summary">${esc(ch.summary)}</div>`;
      return `<button type="button" class="wtoc-chapter-summary theater-toc-summary-jump" data-wtoc-jump="${esc(ch.id)}" title="定位到这段原文">${esc(ch.summary)}</button>`;
    }

    _clearShellRefs() {
      this._shellContainerEl = null;
      this._shellRootEl = null;
      this._searchInputEl = null;
      this._actionsBarEl = null;
      this._modeBarEl = null;
      this._statusBarEl = null;
      this._listEl = null;
      this._mergeSlotEl = null;
    }

    _ensureShell(container) {
      if (this._shellRootEl && this._shellContainerEl === container) {
        return true;
      }
      const doc = global.document;
      if (!doc || typeof doc.createElement !== 'function' || typeof container.appendChild !== 'function') {
        return false;
      }
      const root = doc.createElement('div');
      root.className = 'wtoc-root';
      const toolbar = doc.createElement('div');
      toolbar.className = 'wtoc-toolbar';
      const searchRow = doc.createElement('div');
      searchRow.className = 'wtoc-search-row';
      const searchInput = doc.createElement('input');
      searchInput.type = 'search';
      searchInput.className = 'wtoc-search-input';
      searchInput.placeholder = '搜目录标题或摘要...';
      searchInput.setAttribute('data-wtoc-search', '');
      searchInput.value = this.searchQuery || '';

      searchInput.addEventListener('compositionstart', () => {
        this._composingSearch = true;
      });
      searchInput.addEventListener('compositionend', (e) => {
        this._composingSearch = false;
        this.searchQuery = (e?.target?.value ?? searchInput.value) || '';
        this._renderTocBody();
      });
      searchInput.addEventListener('input', (e) => {
        if (this._composingSearch || e?.isComposing) return;
        this.searchQuery = (e?.target?.value ?? searchInput.value) || '';
        this._renderTocBody();
      });

      const actionsBar = doc.createElement('div');
      actionsBar.className = 'wtoc-actions-row';
      const modeBar = doc.createElement('div');
      modeBar.className = 'wtoc-mode-row';
      const statusBar = doc.createElement('div');
      statusBar.className = 'wtoc-status-bar';
      const listEl = doc.createElement('div');
      listEl.className = 'wtoc-list';
      const mergeSlot = doc.createElement('div');
      mergeSlot.className = 'wtoc-merge-slot';

      searchRow.appendChild(searchInput);
      toolbar.appendChild(searchRow);
      toolbar.appendChild(actionsBar);
      toolbar.appendChild(modeBar);
      root.appendChild(toolbar);
      root.appendChild(statusBar);
      root.appendChild(listEl);
      root.appendChild(mergeSlot);

      container.innerHTML = '';
      container.appendChild(root);

      this._shellContainerEl = container;
      this._shellRootEl = root;
      this._searchInputEl = searchInput;
      this._actionsBarEl = actionsBar;
      this._modeBarEl = modeBar;
      this._statusBarEl = statusBar;
      this._listEl = listEl;
      this._mergeSlotEl = mergeSlot;
      return true;
    }

    _renderTocBody() {
      const container = this.tocBodyEl;
      if (!container) return;
      if (!this.scopeId) {
        this._resetScrollNextRender = false;
        this._clearShellRefs();
        container.innerHTML = '<div class="wtoc-empty">请先选择一个对话或聊天室</div>';
        return;
      }

      if (!this._ensureShell(container)) {
        return;
      }

      const doc = global.document;
      const savedScrollTop = Number(this._listEl?.scrollTop || 0);
      if (this._searchInputEl && doc?.activeElement !== this._searchInputEl && !this._composingSearch) {
        if (this._searchInputEl.value !== (this.searchQuery || '')) {
          this._searchInputEl.value = this.searchQuery || '';
        }
      }

      const data = this.payload || {};
      const isTheater = this.scopeType === 'theater';
      const state = data.state || { enabled: !isTheater };
      const enabled = state.enabled !== false;
      const committedMode = ['off', 'standard', 'detailed'].includes(state.inject_mode) ? state.inject_mode : 'standard';
      const pendingMode = this._injectModeOps.get(this.scopeId)?.desiredMode;
      const injectMode = ['off', 'standard', 'detailed'].includes(pendingMode) ? pendingMode : committedMode;
      const genModeLabel = committedMode === 'detailed' ? '详细' : '标准';
      const overflow = Number(data.overflow_count || 0);
      const remaining = Number(data.remaining_to_trigger ?? 20);
      const olderCount = Number(data.unindexed_older_count || 0);
      const bf = data.backfill;
      const chapters = this._filteredChapters();
      const volumes = Array.isArray(data.volumes) ? data.volumes : [];
      const isSearching = !!this.searchQuery.trim();
      const hasError = !!this.loadError;

      let statusText = '';
      let statusActionHtml = '';
      if (hasError && !this.payload) {
        statusText = '目录加载失败';
        statusActionHtml = '<button type="button" class="wtoc-status-action" data-wtoc-action="retry-load">重试</button>';
      } else if (hasError) {
        statusText = `刷新失败：${this.loadError}`;
        statusActionHtml = '<button type="button" class="wtoc-status-action" data-wtoc-action="retry-load">重试</button>';
      } else {
        statusText = !enabled
          ? (isTheater ? '本剧场未启用剧情压缩' : '本窗自动目录已暂停')
          : (data.running
            ? '正在整理目录...'
            : (isTheater && state.last_error
              ? '上次整理未成功，原文保留，可重试'
              : (overflow > 0
                ? (isTheater ? `${overflow} 条旧消息待整理` : `已溢出 ${overflow} 条（差 ${remaining} 条自动整理）`)
                : '当前记录已与窗口同步')));
      }

      const childMap = new Map();
      for (const ch of chapters) {
        if (ch.parent_id) {
          if (!childMap.has(ch.parent_id)) childMap.set(ch.parent_id, []);
          childMap.get(ch.parent_id).push(ch);
        }
      }

      const timelineItems = [];
      // 阶段总览按最后一条原话的日期和时间排序，不按总览生成时间置顶。
      if (!isSearching) {
        for (const vol of volumes) {
          const children = childMap.get(vol.id) || [];
          const volOpen = this.expandedVolumes.has(vol.id);
          const endTs = Number(vol.end_ts || vol.start_ts || 0);
          const period = formatVolumePeriod(vol.start_ts, vol.end_ts);
          const toggleLabel = volOpen ? '收起阶段总览' : '展开阶段总览';
          timelineItems.push({
            day: endTs > 0 ? memoryDayForTs(endTs) : (vol.day_key || ''),
            time: endTs,
            html: `<div class="wtoc-day-group"><div class="wtoc-day-items">
            <div class="wtoc-chapter is-volume" data-wtoc-volume="${esc(vol.id)}">
              <div class="wtoc-chapter-head">
                <button type="button" class="wtoc-chapter-jump" ${isTheater
                  ? `data-wtoc-jump="${esc(vol.id)}" title="定位到这个阶段的原文"`
                  : `data-wtoc-vol-toggle="${esc(vol.id)}" aria-expanded="${volOpen}"`}>
                  <span class="wtoc-chapter-title">📚 ${esc(vol.title)}</span>
                  <span class="wtoc-chapter-sub">
                    ${period ? `<span>${esc(period)}</span>` : ''}
                  <span>${period ? '· ' : ''}阶段总览 · ${children.length}${isTheater ? '幕' : '章'} · ${Number(vol.msg_count || 0)}条</span>
                  ${isTheater && vol.ai_visible === 0 ? '<span class="wtoc-stale-tag">子幕已修改 · 总览暂不发给 AI</span>' : ''}
                  </span>
                </button>
                ${isTheater ? this._renderEditButton(vol) : ''}
                <button type="button" class="wtoc-expand-btn" data-wtoc-vol-toggle="${esc(vol.id)}" aria-expanded="${volOpen}" aria-label="${toggleLabel}">${volOpen ? '▾' : '▸'}</button>
              </div>
              ${volOpen ? `<div class="wtoc-chapter-detail">
                ${this._renderSummary(vol)}
                ${children.length ? `<div class="wtoc-vol-children">${children.map(c => this._renderChapterCard(c)).join('')}</div>` : ''}
              </div>` : ''}
            </div>
            </div></div>`,
          });
        }
      }

      // 普通章节按天分组（未入卷的，或搜索命中全部显示）
      const visibleChapters = isSearching ? chapters : chapters.filter(c => !c.parent_id);
      const dayBuckets = new Map();
      for (const ch of visibleChapters) {
        const dayKey = ch.day_key || '未分组';
        if (!dayBuckets.has(dayKey)) dayBuckets.set(dayKey, []);
        dayBuckets.get(dayKey).push(ch);
      }

      for (const [dayKey, list] of dayBuckets) {
        const open = isSearching || this.expandedDays.has(dayKey);
        const totalMsgs = list.reduce((acc, item) => acc + Number(item.msg_count || 0), 0);
        const latestTs = list.reduce((latest, item) => Math.max(latest, Number(item.end_ts || item.start_ts || 0)), 0);
        timelineItems.push({
          day: dayKey === '未分组' ? '' : dayKey,
          time: latestTs,
          html: `
            <div class="wtoc-day-group">
              <button type="button" class="wtoc-day-header" data-wtoc-day="${esc(dayKey)}">
                <span>${open ? '▾' : '▸'} ${esc(formatDayLabel(dayKey))}</span>
                <span class="wtoc-day-meta">${list.length}章 · ${totalMsgs}条</span>
              </button>
              ${open ? `<div class="wtoc-day-items">${list.map(c => this._renderChapterCard(c)).join('')}</div>` : ''}
            </div>
          `,
        });
      }

      let timelineHtml = '';
      if (!timelineItems.length) {
        if (this.loading && !this.payload) {
          timelineHtml = '<div class="wtoc-empty">目录加载中...</div>';
        } else if (hasError) {
          timelineHtml = `<div class="wtoc-error"><span>目录暂不可用：${esc(this.loadError)}</span><button type="button" class="wtoc-chip-btn" data-wtoc-action="retry-load">重新加载</button></div>`;
        } else {
          timelineHtml = isTheater
            ? '<div class="wtoc-empty">暂无剧情章节。<br>开启后，滑出原文窗口的剧情会按条数或字数自动分幕。</div>'
            : '<div class="wtoc-empty">暂无目录章节。<br>对话超出当前上下文窗口满 20 条后会自动整理，也可以点上方「整理」或下方「补全」。</div>';
        }
      } else {
        timelineHtml = timelineItems
          .sort((a, b) => b.day.localeCompare(a.day) || b.time - a.time)
          .map(item => item.html).join('');
      }

      let olderHtml = '';
      if (bf && bf.running) {
        olderHtml = `
          <div class="wtoc-older-banner">
            <span>${esc(bf.message || `补全中 ${bf.done || 0}/${bf.total || 0}`)}</span>
            <button type="button" class="wtoc-status-action" data-wtoc-action="stop-backfill">停止</button>
          </div>
        `;
      } else if (olderCount > 0) {
        olderHtml = `
          <div class="wtoc-older-banner">
            <span>更早 ${olderCount} 条未编目</span>
            <button type="button" class="wtoc-status-action" data-wtoc-action="open-backfill">补全目录</button>
          </div>
        `;
      }

      this._actionsBarEl.innerHTML = `
        <button type="button" class="wtoc-chip-btn${this.showSummaries ? ' active' : ''}" data-wtoc-action="toggle-summary">摘要</button>
        ${isTheater ? '' : `<button type="button" class="wtoc-chip-btn${this.mergeMode ? ' active' : ''}" data-wtoc-action="toggle-merge">合并</button>`}
        <button type="button" class="wtoc-chip-btn" data-wtoc-action="trigger-now"${overflow === 0 || (isTheater && !enabled) ? ' disabled' : ''}>整理</button>
        <button type="button" class="wtoc-chip-btn${enabled ? ' active' : ''}" data-wtoc-action="toggle-enabled" title="开关本窗自动滚动"${isTheater && !this.payload ? ' disabled' : ''}>${enabled ? '自动开' : (isTheater ? '开启剧情压缩' : '已暂停')}</button>
      `;

      if (this._modeBarEl) {
        this._modeBarEl.innerHTML = `
          <span class="wtoc-mode-label">发给AI</span>
          <div class="wtoc-mode-seg" role="group" aria-label="目录注入与详略模式">
            <button type="button" class="wtoc-mode-btn${injectMode === 'off' ? ' active' : ''}" data-wtoc-mode="off" title="目录照常保留与自动整理，但不注入进对话上下文">${isTheater ? '关闭' : '不注入'}</button>
            <button type="button" class="wtoc-mode-btn${injectMode === 'standard' ? ' active' : ''}" data-wtoc-mode="standard" title="默认模式：精炼摘要（约1100字预算，优先保最新5章）">标准</button>
            <button type="button" class="wtoc-mode-btn${injectMode === 'detailed' ? ' active' : ''}" data-wtoc-mode="detailed" title="${isTheater ? '发给模型更多剧情细节（摘要预算约3000字）' : '辩论/深聊推荐：详细摘要保留论点与依据（约3000字预算，优先保最新12章）'}">详细</button>
          </div>
        `;
      }

      this._statusBarEl.innerHTML = `
        <span>${esc(statusText)}</span>
        ${statusActionHtml}
      `;

      this._listEl.innerHTML = `${timelineHtml}${olderHtml}`;

      if (this.mergeMode) {
        const contiguous = this.selectedIds.size >= 2 ? this._isSelectedContiguous() : true;
        const mergeHint = !contiguous ? ' · 请选相邻章节' : '';
        this._mergeSlotEl.innerHTML = `
          <div class="wtoc-merge-bar">
            <span>已选 ${this.selectedIds.size} 章${mergeHint}</span>
            <div class="wtoc-merge-btns">
              <button type="button" class="wtoc-chip-btn active" data-wtoc-action="merge-ai" title="按当前「${genModeLabel}」档位 AI 生成并替换摘要">AI合并</button>
              <button type="button" class="wtoc-chip-btn" data-wtoc-action="merge-manual">手写</button>
            </div>
          </div>
        `;
      } else {
        this._mergeSlotEl.innerHTML = '';
      }

      this._bindSubtreeEvents([
        this._actionsBarEl,
        this._modeBarEl,
        this._statusBarEl,
        this._listEl,
        this._mergeSlotEl,
      ]);

      this._listEl.scrollTop = this._resetScrollNextRender ? 0 : savedScrollTop;
      this._resetScrollNextRender = false;
    }

    _bindSubtreeEvents(roots) {
      for (const root of roots) {
        if (!root) continue;

        root.querySelectorAll('[data-wtoc-mode]').forEach(btn => {
          btn.addEventListener('click', () => {
            this.setInjectMode(btn.getAttribute('data-wtoc-mode'));
          });
        });

        root.querySelectorAll('[data-wtoc-action]').forEach(btn => {
          btn.addEventListener('click', () => {
            const act = btn.getAttribute('data-wtoc-action');
            if (act === 'toggle-summary') {
              this.showSummaries = !this.showSummaries;
              this._renderTocBody();
            } else if (act === 'toggle-merge') {
              this.mergeMode = !this.mergeMode;
              if (!this.mergeMode) this.selectedIds.clear();
              this._renderTocBody();
            } else if (act === 'trigger-now') {
              this.triggerNow();
            } else if (act === 'toggle-enabled') {
              this.toggleEnabled();
            } else if (act === 'merge-ai') {
              this.runAiMerge();
            } else if (act === 'merge-manual') {
              this.openManualMergeModal();
            } else if (act === 'open-backfill') {
              this.openBackfillModal();
            } else if (act === 'stop-backfill') {
              this.stopBackfill();
            } else if (act === 'retry-load') {
              this.refresh();
            }
          });
        });

        root.querySelectorAll('[data-wtoc-day]').forEach(btn => {
          btn.addEventListener('click', () => {
            const key = btn.getAttribute('data-wtoc-day');
            if (this.expandedDays.has(key)) this.expandedDays.delete(key);
            else this.expandedDays.add(key);
            this._renderTocBody();
          });
        });

        root.querySelectorAll('[data-wtoc-vol-toggle]').forEach(btn => {
          btn.addEventListener('click', () => {
            const vid = btn.getAttribute('data-wtoc-vol-toggle');
            if (this.expandedVolumes.has(vid)) this.expandedVolumes.delete(vid);
            else this.expandedVolumes.add(vid);
            this._renderTocBody();
          });
        });

        root.querySelectorAll('[data-wtoc-select]').forEach(box => {
          box.addEventListener('change', () => {
            const cid = box.getAttribute('data-wtoc-select');
            if (box.checked) this.selectedIds.add(cid);
            else this.selectedIds.delete(cid);
            this._renderTocBody();
          });
        });

        root.querySelectorAll('[data-wtoc-jump]').forEach(btn => {
          btn.addEventListener('click', () => {
            const cid = btn.getAttribute('data-wtoc-jump');
            if (this.mergeMode) {
              if (this.selectedIds.has(cid)) this.selectedIds.delete(cid);
              else this.selectedIds.add(cid);
              this._renderTocBody();
              return;
            }
            this.jumpChapter(cid);
          });
        });

        root.querySelectorAll('[data-wtoc-detail]').forEach(btn => {
          btn.addEventListener('click', () => {
            const cid = btn.getAttribute('data-wtoc-detail');
            if (this.expandedChapters.has(cid)) this.expandedChapters.delete(cid);
            else this.expandedChapters.add(cid);
            this._renderTocBody();
          });
        });

        root.querySelectorAll('[data-wtoc-edit]').forEach(btn => {
          btn.addEventListener('click', () => this.openEditModal(btn.getAttribute('data-wtoc-edit')));
        });
        root.querySelectorAll('[data-wtoc-regen]').forEach(btn => {
          btn.addEventListener('click', () => this.regenerateChapter(btn.getAttribute('data-wtoc-regen')));
        });
        root.querySelectorAll('[data-wtoc-del]').forEach(btn => {
          btn.addEventListener('click', () => this.deleteChapter(btn.getAttribute('data-wtoc-del')));
        });
      }
    }
  }

  let _instance = null;

  global.WindowTocUI = {
    mount(options) {
      _instance = new WindowTocController(options);
      return _instance;
    },
    get instance() {
      return _instance;
    },
    setScope(scopeId) {
      _instance?.setScope(scopeId);
    },
    setListCount(count) {
      _instance?.setListCount(count);
    },
    switchPane(pane) {
      _instance?.switchPane(pane);
    },
    refresh() {
      return _instance?.refresh();
    },
    onWsEvent(msg) {
      _instance?.onWsEvent(msg);
    },
    _Controller: WindowTocController,
  };
})(typeof window !== 'undefined' ? window : globalThis);
