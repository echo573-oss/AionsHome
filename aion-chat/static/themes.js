(function () {
  const CATEGORY_TITLES = {
    backgrounds: '背景图（桌面 / 私聊 / 聊天室）',
    avatars: '角色头像（我 / Aion / 第二AI）',
    icons: '桌面图标（全部 App 入口）',
  };

  const state = {
    themes: [],
    activeThemeId: '',
    selectedThemeId: '',
    selectedDetail: null,
    activeCategory: 'all',
    onlyDefault: false,
    toastTimer: null,
  };

  function $(id) {
    return document.getElementById(id);
  }

  function esc(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function showToast(msg) {
    const el = $('skinToast');
    if (!el) return;
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      el.hidden = true;
    }, 2800);
  }

  async function apiJson(url, options = {}) {
    const res = await fetch(url, { cache: 'no-store', ...options });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `请求失败 (${res.status})`);
    }
    return data;
  }

  function syncActiveSkinIfMatched(themeId) {
    if (themeId && themeId === state.activeThemeId && window.AionSkin) {
      window.AionSkin.refresh(true);
    }
  }

  function renderThemesGrid() {
    const grid = $('themesGrid');
    const hint = $('themeCountHint');
    if (!grid) return;
    if (hint) hint.textContent = `共 ${state.themes.length} 套主题`;

    if (!state.themes.length) {
      grid.innerHTML = '<div class="hint">暂无主题，可点击上方新建或抓取当前网站资源。</div>';
      return;
    }

    grid.innerHTML = state.themes.map(theme => {
      const isSelected = theme.id === state.selectedThemeId;
      const preview = theme.preview || {};
      const sampleIcons = Array.isArray(preview.icons) ? preview.icons.slice(0, 6) : [];
      const counts = theme.counts || {};
      const canDelete = !theme.is_active && !theme.builtin;
      return `
        <article class="theme-card${theme.is_active ? ' is-active' : ''}${isSelected ? ' is-selected' : ''}" data-theme-id="${esc(theme.id)}">
          <div class="theme-preview-strip">
            <div class="theme-preview-bg" style="background-image:url('${esc(preview.home_light || '/public/BackGround.png')}')"><span>桌面白天</span></div>
            <div class="theme-preview-bg" style="background-image:url('${esc(preview.home_dark || '/public/BackGroundN.png')}')"><span>桌面黑夜</span></div>
            <div class="theme-preview-icons">
              ${sampleIcons.map(url => `<img src="${esc(url)}" alt="">`).join('')}
            </div>
          </div>
          <div class="theme-card-head">
            <div class="theme-card-title">${esc(theme.name)}</div>
            <div class="theme-badges">
              ${theme.is_active ? '<span class="theme-badge active">使用中</span>' : ''}
              ${theme.builtin ? '<span class="theme-badge builtin">基础封存</span>' : ''}
            </div>
          </div>
          <p class="theme-card-desc">${esc(theme.description || '无备注说明')}</p>
          <div class="theme-card-counts">
            已配置：背景 ${counts.backgrounds || 0}/${counts.backgrounds_total || 6} · 头像 ${counts.avatars || 0}/${counts.avatars_total || 4} · 图标 ${counts.icons || 0}/${counts.icons_total || 35}
          </div>
          <div class="theme-card-actions">
            <button type="button" class="action-btn ${theme.is_active ? 'secondary' : 'primary'}" data-action="activate" data-id="${esc(theme.id)}" ${theme.is_active ? 'disabled' : ''}>
              ${theme.is_active ? '当前使用中' : '启用这套'}
            </button>
            <button type="button" class="action-btn secondary" data-action="edit" data-id="${esc(theme.id)}">编辑换图</button>
            <button type="button" class="action-btn secondary" data-action="clone" data-id="${esc(theme.id)}" data-name="${esc(theme.name)}">复制一份</button>
            <button type="button" class="action-btn secondary" data-action="export" data-id="${esc(theme.id)}">导出</button>
            ${canDelete ? `<button type="button" class="action-btn danger" data-action="delete" data-id="${esc(theme.id)}" data-name="${esc(theme.name)}">删除</button>` : ''}
          </div>
        </article>
      `;
    }).join('');
  }

  function renderEditor() {
    const panel = $('themeEditorPanel');
    const detail = state.selectedDetail;
    if (!panel || !detail) {
      if (panel) panel.hidden = true;
      return;
    }
    panel.hidden = false;
    $('editorTitle').textContent = `正在编辑：${detail.name}`;
    $('editorActiveBadge').hidden = !detail.is_active;
    $('editorBuiltinBadge').hidden = !detail.builtin;
    $('editorBuiltinTip').hidden = !detail.builtin;
    $('editorActivateBtn').disabled = !!detail.is_active;
    $('editorActivateBtn').textContent = detail.is_active ? '当前正在使用' : '启用这套主题';
    $('editorNameInput').value = detail.name || '';
    $('editorDescInput').value = detail.description || '';

    const container = $('slotsContainer');
    const slotsMap = detail.slots || {};
    const categories = state.activeCategory === 'all'
      ? ['backgrounds', 'avatars', 'icons']
      : [state.activeCategory];

    const blocksHtml = categories.map(category => {
      const rawRows = Array.isArray(slotsMap[category]) ? slotsMap[category] : [];
      const rows = state.onlyDefault ? rawRows.filter(r => !r.customized) : rawRows;
      if (!rows.length) {
        return `
          <div>
            <div class="slot-group-title">${esc(CATEGORY_TITLES[category] || category)}</div>
            <p class="hint">当前筛选下没有槽位（本组全部已自定义替换）。</p>
          </div>
        `;
      }
      const gridCls = category === 'backgrounds' ? 'slots-grid is-backgrounds' : 'slots-grid';
      const thumbCls = category === 'backgrounds'
        ? 'slot-thumb-wrap is-bg'
        : (category === 'avatars' ? 'slot-thumb-wrap is-avatar' : 'slot-thumb-wrap');
      const cardsHtml = rows.map(slot => `
        <div class="slot-card${slot.customized ? ' is-customized' : ''}">
          <div class="${thumbCls}">
            <img src="${esc(slot.url)}" alt="${esc(slot.label)}" loading="lazy">
          </div>
          <div class="slot-meta">
            <div class="slot-label-row">
              <span class="slot-label" title="${esc(slot.label)}">${esc(slot.label)}</span>
              <span class="slot-status${slot.customized ? ' customized' : ''}">${slot.customized ? '已换图' : '默认兜底'}</span>
            </div>
            <div class="slot-key">${esc(slot.key)}</div>
          </div>
          <div class="slot-actions">
            <button type="button" class="action-btn secondary" data-slot-upload="${esc(category)}:${esc(slot.key)}">上传换图</button>
            ${slot.customized ? `<button type="button" class="action-btn danger" data-slot-clear="${esc(category)}:${esc(slot.key)}">清回默认</button>` : ''}
          </div>
        </div>
      `).join('');

      return `
        <div>
          <div class="slot-group-title">${esc(CATEGORY_TITLES[category] || category)}（显示 ${rows.length} / ${rawRows.length}）</div>
          <div class="${gridCls}">${cardsHtml}</div>
        </div>
      `;
    }).join('');

    container.innerHTML = blocksHtml;
  }

  async function loadThemeDetail(themeId) {
    if (!themeId) return;
    state.selectedThemeId = themeId;
    renderThemesGrid();
    const detail = await apiJson(`/api/themes/${encodeURIComponent(themeId)}`);
    state.selectedDetail = detail;
    renderEditor();
  }

  async function loadThemes(preferredThemeId = '') {
    const data = await apiJson('/api/themes');
    state.themes = Array.isArray(data.themes) ? data.themes : [];
    state.activeThemeId = data.active_theme_id || '';
    const candidateId = preferredThemeId
      || (state.themes.some(t => t.id === state.selectedThemeId) ? state.selectedThemeId : '')
      || state.activeThemeId
      || (state.themes[0] && state.themes[0].id)
      || '';
    state.selectedThemeId = candidateId;
    renderThemesGrid();
    if (candidateId) {
      await loadThemeDetail(candidateId);
    } else {
      state.selectedDetail = null;
      renderEditor();
    }
  }

  async function activateTheme(themeId) {
    const data = await apiJson(`/api/themes/${encodeURIComponent(themeId)}/activate`, {
      method: 'POST',
    });
    if (data.active && window.AionSkin) {
      window.AionSkin.apply(data.active);
    }
    showToast(`已启用主题「${data.active?.name || themeId}」`);
    await loadThemes(themeId);
  }

  function openCreateModal(mode, sourceId = '', baseName = '') {
    $('createModeInput').value = mode;
    $('createSourceIdInput').value = sourceId;
    if (mode === 'clone') {
      $('createModalTitle').textContent = '复制为主题新套图';
      $('createNameInput').value = baseName ? `${baseName}（改版）` : '新皮肤';
      $('createModeTip').textContent = '会把原主题里已配置好的背景、头像和图标完整复制过去，之后只替换想改的部分即可。';
    } else if (mode === 'snapshot_public') {
      $('createModalTitle').textContent = '抓取当前网站资源存为主题';
      $('createNameInput').value = `当前套图备份 ${new Date().toLocaleDateString('zh-CN')}`;
      $('createModeTip').textContent = '会从服务器当前的 public 静态目录读取目前展示的背景、图标与头像并独立打包保存。';
    } else {
      $('createModalTitle').textContent = '新建空白主题';
      $('createNameInput').value = '';
      $('createModeTip').textContent = '新建时所有槽位先以系统默认图兜底，您可以只上传自己想换的背景或图标。';
    }
    $('createDescInput').value = '';
    $('createThemeModal').hidden = false;
    setTimeout(() => $('createNameInput').focus(), 20);
  }

  async function uploadSingleSlot(category, slotKey, file) {
    const themeId = state.selectedThemeId;
    if (!themeId || !file) return;
    const form = new FormData();
    form.append('file', file);
    await apiJson(
      `/api/themes/${encodeURIComponent(themeId)}/slots/${encodeURIComponent(category)}/${encodeURIComponent(slotKey)}`,
      { method: 'POST', body: form },
    );
    showToast(`已替换：${slotKey}`);
    syncActiveSkinIfMatched(themeId);
    await loadThemes(themeId);
  }

  async function clearSingleSlot(category, slotKey) {
    const themeId = state.selectedThemeId;
    if (!themeId) return;
    await apiJson(
      `/api/themes/${encodeURIComponent(themeId)}/slots/${encodeURIComponent(category)}/${encodeURIComponent(slotKey)}`,
      { method: 'DELETE' },
    );
    showToast(`已恢复默认：${slotKey}`);
    syncActiveSkinIfMatched(themeId);
    await loadThemes(themeId);
  }

  async function uploadBatchFiles(fileList) {
    const themeId = state.selectedThemeId;
    const files = Array.from(fileList || []).filter(f => f && f.size > 0);
    if (!themeId || !files.length) return;

    const form = new FormData();
    files.forEach(file => form.append('files', file));
    showToast(`正在上传并匹配 ${files.length} 张图片…`);
    const result = await apiJson(`/api/themes/${encodeURIComponent(themeId)}/batch-upload`, {
      method: 'POST',
      body: form,
    });

    const box = $('batchResultBox');
    const matched = Array.isArray(result.matched) ? result.matched : [];
    const unmatched = Array.isArray(result.unmatched) ? result.unmatched : [];
    const parts = [`<strong>批量处理完成：</strong>成功匹配 ${matched.length} 个槽位`];
    if (matched.length) {
      parts.push(`<div>✅ 已匹配：${matched.map(m => `${esc(m.filename)} → ${esc(m.label)}`).join('、')}</div>`);
    }
    if (unmatched.length) {
      parts.push(`<div style="color:var(--danger)">⚠ 未识别（请检查文件名或在下方手动点击「上传换图」）：${unmatched.map(u => `${esc(u.filename)}（${esc(u.reason || '未命中')}）`).join('、')}</div>`);
    }
    box.innerHTML = parts.join('');
    box.hidden = false;

    if (matched.length) {
      syncActiveSkinIfMatched(themeId);
      await loadThemes(themeId);
    }
  }

  function bindEvents() {
    $('themesBackBtn')?.addEventListener('click', () => {
      if (window.history.length > 1) {
        history.back();
      } else {
        location.href = '/settings';
      }
    });

    $('themesRefreshBtn')?.addEventListener('click', () => {
      loadThemes(state.selectedThemeId).then(() => showToast('已刷新')).catch(e => showToast(e.message));
    });

    $('newBlankThemeBtn')?.addEventListener('click', () => openCreateModal('blank'));
    $('snapshotPublicBtn')?.addEventListener('click', () => openCreateModal('snapshot_public'));
    $('importZipBtn')?.addEventListener('click', () => {
      $('importZipForm').reset();
      $('importZipModal').hidden = false;
    });

    document.querySelectorAll('[data-close-modal]').forEach(btn => {
      btn.addEventListener('click', () => {
        const modal = $(btn.getAttribute('data-close-modal'));
        if (modal) modal.hidden = true;
      });
    });

    $('createThemeForm')?.addEventListener('submit', async event => {
      event.preventDefault();
      const btn = $('createSubmitBtn');
      btn.disabled = true;
      try {
        const data = await apiJson('/api/themes', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            name: $('createNameInput').value.trim(),
            description: $('createDescInput').value.trim(),
            mode: $('createModeInput').value,
            source_theme_id: $('createSourceIdInput').value || null,
          }),
        });
        $('createThemeModal').hidden = true;
        showToast(`已创建主题「${data.theme?.name || ''}」`);
        await loadThemes(data.theme?.id || '');
      } catch (err) {
        showToast(err.message || '创建失败');
      } finally {
        btn.disabled = false;
      }
    });

    $('importZipForm')?.addEventListener('submit', async event => {
      event.preventDefault();
      const file = $('importZipFileInput').files?.[0];
      if (!file) return;
      const btn = $('importSubmitBtn');
      btn.disabled = true;
      try {
        const form = new FormData();
        form.append('file', file);
        const customName = $('importThemeNameInput').value.trim();
        if (customName) form.append('name', customName);
        const data = await apiJson('/api/themes/import', {
          method: 'POST',
          body: form,
        });
        $('importZipModal').hidden = true;
        const unmatchedCount = Array.isArray(data.unmatched_files) ? data.unmatched_files.length : 0;
        showToast(`导入成功（匹配 ${data.matched_count || 0} 项${unmatchedCount ? `，${unmatchedCount} 项未识别` : ''}）`);
        await loadThemes(data.theme?.id || '');
      } catch (err) {
        showToast(err.message || '导入失败');
      } finally {
        btn.disabled = false;
      }
    });

    $('themesGrid')?.addEventListener('click', async event => {
      const btn = event.target.closest('[data-action]');
      if (!btn) return;
      const action = btn.getAttribute('data-action');
      const id = btn.getAttribute('data-id');
      if (!id) return;
      try {
        if (action === 'activate') {
          await activateTheme(id);
        } else if (action === 'edit') {
          await loadThemeDetail(id);
          $('themeEditorPanel')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
        } else if (action === 'clone') {
          openCreateModal('clone', id, btn.getAttribute('data-name') || '');
        } else if (action === 'export') {
          location.href = `/api/themes/${encodeURIComponent(id)}/export`;
        } else if (action === 'delete') {
          const name = btn.getAttribute('data-name') || id;
          if (!confirm(`确定删除主题「${name}」吗？删除后该主题上传的图片文件也会一并清理。`)) return;
          await apiJson(`/api/themes/${encodeURIComponent(id)}`, { method: 'DELETE' });
          showToast(`已删除「${name}」`);
          await loadThemes('');
        }
      } catch (err) {
        showToast(err.message || '操作失败');
      }
    });

    $('editorActivateBtn')?.addEventListener('click', async () => {
      if (!state.selectedThemeId) return;
      try {
        await activateTheme(state.selectedThemeId);
      } catch (err) {
        showToast(err.message || '启用失败');
      }
    });

    $('editorExportBtn')?.addEventListener('click', () => {
      if (!state.selectedThemeId) return;
      location.href = `/api/themes/${encodeURIComponent(state.selectedThemeId)}/export`;
    });

    $('editorMetaForm')?.addEventListener('submit', async event => {
      event.preventDefault();
      if (!state.selectedThemeId) return;
      const btn = $('editorSaveMetaBtn');
      btn.disabled = true;
      try {
        await apiJson(`/api/themes/${encodeURIComponent(state.selectedThemeId)}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            name: $('editorNameInput').value.trim(),
            description: $('editorDescInput').value.trim(),
          }),
        });
        showToast('主题信息已更新');
        syncActiveSkinIfMatched(state.selectedThemeId);
        await loadThemes(state.selectedThemeId);
      } catch (err) {
        showToast(err.message || '保存失败');
      } finally {
        btn.disabled = false;
      }
    });

    $('slotTabs')?.addEventListener('click', event => {
      const tab = event.target.closest('.slot-tab');
      if (!tab) return;
      state.activeCategory = tab.getAttribute('data-category') || 'all';
      document.querySelectorAll('.slot-tab').forEach(el => {
        el.classList.toggle('active', el === tab);
      });
      renderEditor();
    });

    $('onlyDefaultFilter')?.addEventListener('change', event => {
      state.onlyDefault = !!event.target.checked;
      renderEditor();
    });

    $('slotsContainer')?.addEventListener('click', event => {
      const uploadBtn = event.target.closest('[data-slot-upload]');
      if (uploadBtn) {
        const [category, slotKey] = uploadBtn.getAttribute('data-slot-upload').split(':');
        const input = document.createElement('input');
        input.type = 'file';
        input.accept = 'image/*,.svg';
        input.onchange = () => {
          const file = input.files?.[0];
          if (file) {
            uploadSingleSlot(category, slotKey, file).catch(err => showToast(err.message || '上传失败'));
          }
        };
        input.click();
        return;
      }
      const clearBtn = event.target.closest('[data-slot-clear]');
      if (clearBtn) {
        const [category, slotKey] = clearBtn.getAttribute('data-slot-clear').split(':');
        clearSingleSlot(category, slotKey).catch(err => showToast(err.message || '恢复失败'));
      }
    });

    $('batchPickBtn')?.addEventListener('click', () => {
      $('batchFileInput').value = '';
      $('batchFileInput').click();
    });

    $('batchFileInput')?.addEventListener('change', event => {
      uploadBatchFiles(event.target.files).catch(err => showToast(err.message || '批量上传失败'));
    });

    const dropzone = $('batchDropzone');
    if (dropzone) {
      dropzone.addEventListener('dragover', event => {
        event.preventDefault();
        dropzone.classList.add('drag-over');
      });
      dropzone.addEventListener('dragleave', () => {
        dropzone.classList.remove('drag-over');
      });
      dropzone.addEventListener('drop', event => {
        event.preventDefault();
        dropzone.classList.remove('drag-over');
        uploadBatchFiles(event.dataTransfer?.files).catch(err => showToast(err.message || '批量上传失败'));
      });
    }

    if (typeof connectCommonWS === 'function') {
      connectCommonWS();
    }
    window.addEventListener('aion-skin-changed', () => {
      loadThemes(state.selectedThemeId).catch(() => {});
    });
  }

  bindEvents();
  loadThemes().catch(err => showToast(err.message || '加载主题列表失败'));
})();
