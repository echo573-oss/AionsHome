/* ── 小家统一轻量弹窗（Promise 版 alert / confirm / prompt） ── */
(global => {
  'use strict';

  function openDialog({ mode, title = '', message = '', defaultValue = '', placeholder = '', confirmText = '确定', cancelText = '取消', danger = false } = {}) {
    const doc = global.document;
    if (!doc || !doc.body || typeof doc.createElement !== 'function') {
      if (mode === 'confirm') return Promise.resolve(typeof global.confirm === 'function' ? global.confirm(message) : false);
      if (mode === 'prompt') return Promise.resolve(typeof global.prompt === 'function' ? global.prompt(message, defaultValue) : null);
      if (typeof global.alert === 'function') global.alert(message);
      return Promise.resolve();
    }

    return new Promise(resolve => {
      const dialog = doc.createElement('dialog');
      dialog.className = 'aion-modal-dialog';

      if (title) {
        const heading = doc.createElement('h3');
        heading.className = 'aion-modal-title';
        heading.textContent = String(title);
        dialog.append(heading);
      }

      if (message) {
        const body = doc.createElement('p');
        body.className = 'aion-modal-message';
        body.textContent = String(message);
        dialog.append(body);
      }

      let input = null;
      if (mode === 'prompt') {
        input = doc.createElement('input');
        input.type = 'text';
        input.className = 'aion-modal-input';
        input.value = defaultValue == null ? '' : String(defaultValue);
        if (placeholder) input.placeholder = String(placeholder);
        dialog.append(input);
      }

      const actions = doc.createElement('div');
      actions.className = 'aion-modal-actions';

      let settled = false;
      const finish = value => {
        if (settled) return;
        settled = true;
        if (dialog.open && typeof dialog.close === 'function') dialog.close();
        dialog.remove();
        resolve(value);
      };

      if (mode !== 'alert') {
        const cancelBtn = doc.createElement('button');
        cancelBtn.type = 'button';
        cancelBtn.className = 'aion-modal-btn-cancel';
        cancelBtn.textContent = cancelText;
        cancelBtn.addEventListener('click', () => finish(mode === 'confirm' ? false : null));
        actions.append(cancelBtn);
      }

      const confirmBtn = doc.createElement('button');
      confirmBtn.type = 'button';
      confirmBtn.className = 'aion-modal-btn-confirm' + (danger ? ' is-danger' : '');
      confirmBtn.textContent = confirmText;
      confirmBtn.addEventListener('click', () => {
        if (mode === 'prompt') finish(input ? input.value : '');
        else if (mode === 'confirm') finish(true);
        else finish(undefined);
      });
      actions.append(confirmBtn);

      dialog.append(actions);

      if (input) {
        input.addEventListener('keydown', event => {
          if (event.key === 'Enter' && !event.isComposing) {
            event.preventDefault();
            confirmBtn.click();
          }
        });
      }

      dialog.addEventListener('cancel', event => {
        event.preventDefault();
        finish(mode === 'confirm' ? false : mode === 'prompt' ? null : undefined);
      });
      dialog.addEventListener('click', event => {
        if (event.target === dialog) {
          finish(mode === 'confirm' ? false : mode === 'prompt' ? null : undefined);
        }
      });

      doc.body.append(dialog);
      if (typeof dialog.showModal === 'function') dialog.showModal();
      else dialog.setAttribute('open', '');

      if (input) {
        input.focus();
        if (typeof input.select === 'function') input.select();
      } else {
        confirmBtn.focus();
      }
    });
  }

  global.aionAlert = (message, opts = {}) => openDialog({ ...opts, mode: 'alert', message });
  global.aionConfirm = (message, opts = {}) => openDialog({ ...opts, mode: 'confirm', message });
  global.aionPrompt = (message, defaultValue = '', opts = {}) => openDialog({ ...opts, mode: 'prompt', message, defaultValue });
})(typeof window !== 'undefined' ? window : globalThis);
