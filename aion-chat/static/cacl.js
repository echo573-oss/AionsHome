(() => {
  const panel = document.getElementById('cacl');
  if (!['localhost', '127.0.0.1', '[::1]'].includes(location.hostname)) return;
  panel.hidden = false;
  const form = panel.querySelector('form');
  const status = panel.querySelector('[role=status]');
  const records = panel.querySelector('section');
  let options;
  const routes = form.querySelector('[data-routes]');
  function renderRoutes(models) {
    routes.replaceChildren();
    for (const [actor, name] of [['aion','岚'], ['connor','Lumi']]) {
      for (const mode of ['light','deep']) {
        const deep = mode === 'deep';
        const row = document.createElement('div');
        row.dataset.actor = actor;
        row.dataset.mode = mode;
        const dial = options.dials[actor]?.[mode];
        const enabled = document.createElement('input');
        enabled.type = 'checkbox';
        enabled.checked = !!dial;
        const label = document.createElement('label');
        label.append(enabled, name + (deep ? ' · 深想' : ' · 轻想'));
        row.append(label);
        const fields = document.createElement('div');
        function select(key, items, fallback) {
          const el = document.createElement('select');
          el.className = 'form-input';
          el.dataset.key = key;
          el.setAttribute('aria-label', key === 'model' ? '模型' : '推理强度');
          for (const value of items) el.add(new Option(value, value));
          el.value = dial?.[key] ?? fallback;
          fields.append(el);
        }
        select('model', models, deep ? options.model : 'gpt-5.6-luna');
        select('effort', ['none','low','medium','high'], deep ? options.effort : 'none');
        for (const [key, title, min, max, fallback] of [
          ['context','输入字符',2000,200000,deep ? options.context : 8000],
          ['limit','每日次数',0,60,deep ? options.deep_limit : options.light_limit]
        ]) {
          const field = document.createElement('input');
          Object.assign(field, {type:'number', min, max, required:true, className:'form-input', value:dial?.[key] ?? fallback});
          field.dataset.key = key;
          const caption = document.createElement('label');
          caption.append(title, field);
          fields.append(caption);
        }
        enabled.onchange = () => {
          fields.hidden = !enabled.checked;
          for (const el of fields.querySelectorAll('[data-key]')) el.disabled = fields.hidden;
        };
        enabled.onchange();
        row.append(fields);
        routes.append(row);
      }
    }
  }
  form.querySelector('[type=file]').onchange = async event => {
    const box = form.elements.examples;
    for (const file of event.target.files) {
      const block = '@' + file.name + '\n' + (await file.text()).replace(/^---\s*$/gm, ' ———');
      if (box.value.length + block.length + 5 > box.maxLength) {
        status.textContent = '容量不足，未导入：' + file.name;
        break;
      }
      box.value += (box.value ? '\n---\n' : '') + block;
    }
    event.target.value = '';
  };
  async function refresh() {
    try {
      const res = await fetch('/api/cacl', {cache: 'no-store'});
      if (!res.ok) throw new Error();
      const data = await res.json();
      options = data.options;
      renderRoutes(data.models);
      for (const [name, value] of Object.entries(options)) {
        if (name === "dials") continue;
        const field = form.elements.namedItem(name);
        if (typeof value === 'boolean') field.checked = value;
        else field.value = value;
      }
      form.hidden = false;
      const usage = data.usage;
      const last = usage.calls.at(-1);
      status.textContent = '今日轻想 ' + usage.light + ' 次，深想 ' + usage.deep + ' 次。' +
        (last ? '最近一次：' + last.status + (last.total_tokens ? ' · ' + last.total_tokens + ' tokens' : '') : '');
      records.replaceChildren();
      if (!data.records.length) records.textContent = '还没有可见的线索或分享。';
      for (const item of data.records) {
        const title = document.createElement('strong');
        title.textContent = (item.actor === 'aion' ? '岚' : 'Lumi') + ' · ' + item.window;
        records.append(title);
        for (const text of item.lines) {
          const p = document.createElement('p');
          p.textContent = text;
          records.append(p);
        }
      }
    } catch {
      status.textContent = '读取失败，请从本机 localhost:8080 打开。';
    }
  }
  panel.addEventListener('toggle', () => { if (panel.open && !options) refresh(); });
  form.querySelector('[type=button]').onclick = refresh;
  form.onsubmit = async event => {
    event.preventDefault();
    const next = {dials:{}};
    for (const row of routes.children) {
      if (!row.querySelector('input').checked) continue;
      const actor = next.dials[row.dataset.actor] ??= {};
      const dial = actor[row.dataset.mode] = {};
      for (const el of row.querySelectorAll('[data-key]')) {
        dial[el.dataset.key] = el.type === 'number' ? el.valueAsNumber : el.value;
      }
    }
    for (const [name, value] of Object.entries(options)) {
      if (name === "dials") continue;
      const field = form.elements.namedItem(name);
      next[name] = typeof value === 'boolean' ? field.checked :
        typeof value === 'number' ? field.valueAsNumber : field.value;
    }
    try {
      const res = await fetch('/api/cacl', {
        method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(next)
      });
      if (!res.ok) throw new Error();
      await refresh();
      showToast('联想设置已保存');
    } catch {
      status.textContent = '保存失败，请检查填写范围和本机连接。';
    }
  };
})();
