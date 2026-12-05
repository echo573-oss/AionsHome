(function (root) {
  'use strict';

  function mount(panel, request) {
    const select = panel.querySelector('#lumiDefaultModel');
    const button = panel.querySelector('#saveLumiDefaultModel');
    const status = panel.querySelector('#lumiDefaultModelStatus');
    const configUrl = '/api/chatroom/config';
    let models = new Map();
    let saved = '';
    let saving = null;
    const canUseForNebula = key => ['antigravity_cli', 'antigravity_acp', 'custom_openai', 'vertex'].includes(models.get(key)?.provider);

    function updateButton() {
      button.disabled = !!saving || !models.has(select.value) || select.value === saved;
    }

    function addOption(key, label, disabled = false) {
      const option = select.ownerDocument.createElement('option');
      option.value = key;
      option.textContent = label;
      option.disabled = disabled;
      select.appendChild(option);
    }

    function showSelection() {
      if (!models.has(select.value)) {
        status.textContent = saved ? '当前模型不在可用列表里，请重新选择。' : '请选择一个模型。';
      } else if (!canUseForNebula(select.value)) {
        status.textContent = '星云不支持这条线路，选它作为全局默认模型会暂停星云整理。';
      } else {
        status.textContent = '';
      }
      updateButton();
    }

    function save() {
      if (saving) return saving;
      const key = select.value;
      if (!models.has(key) || key === saved) return Promise.resolve(true);
      select.disabled = true;
      button.disabled = true;
      status.textContent = '正在保存…';
      saving = Promise.resolve().then(async () => {
        const result = await request('PUT', configUrl, { connor_model: key });
        if (!result?.ok || result.config?.connor_model !== key) throw new Error('未确认保存');
        saved = key;
        status.textContent = canUseForNebula(key)
          ? '已保存为 Lumi 的全局默认模型。'
          : '已保存为 Lumi 的全局默认模型；星云不支持这条线路。';
        return true;
      }).catch(() => {
        status.textContent = '未能确认保存结果，请刷新设置后核对。';
        return false;
      }).finally(() => {
        select.disabled = false;
        saving = null;
        updateButton();
      });
      return saving;
    }

    button.addEventListener('click', save);
    select.addEventListener('change', showSelection);
    Promise.all([request('GET', configUrl), request('GET', '/api/models')]).then(([cfg, rows]) => {
      models = new Map(rows.filter(row => typeof row.key === 'string' && row.key).map(row => [row.key, row]));
      saved = String(cfg.connor_model || '');
      select.replaceChildren();
      if (!models.has(saved)) addOption(saved, saved ? `${saved}（不在可用列表）` : '请选择模型', true);
      for (const key of models.keys()) addOption(key, key);
      select.value = saved;
      select.disabled = models.size === 0;
      showSelection();
    }).catch(() => {
      select.replaceChildren();
      addOption('', '暂时无法读取模型', true);
      status.textContent = '读取模型失败，请刷新设置页再试。';
    });

    return { save };
  }

  root.AionLumiDefaultModelSettings = { mount };
})(globalThis);
