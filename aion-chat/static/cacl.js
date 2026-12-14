(() => {
  const panel = document.getElementById('cacl');
  if (!['localhost', '127.0.0.1', '[::1]'].includes(location.hostname)) return;
  panel.hidden = false;
  const form = panel.querySelector('form');
  const status = panel.querySelector('[role=status]');
  const records = panel.querySelector('section');
  let options;
  async function refresh() {
    try {
      const res = await fetch('/api/cacl', {cache: 'no-store'});
      if (!res.ok) throw new Error();
      const data = await res.json();
      options = data.options;
      for (const [name, value] of Object.entries(options)) {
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
    const next = {};
    for (const [name, value] of Object.entries(options)) {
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
