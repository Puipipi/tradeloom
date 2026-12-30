(() => {
  for (const form of document.querySelectorAll('form.owner-quote-form')) {
    const note = form.querySelector('[data-working-status]');
    const button = form.querySelector('[data-save-input]');
    const version = form.elements.namedItem('copy_version');
    // The hidden input named "action" shadows form.action.
    const endpoint = form.getAttribute('action');
    const key = form.elements.namedItem('request_key')?.value;
    if (!note || !button || !version || !endpoint || !key) continue;
    let pending = false, dirty = false, timer, submitting = false;
    let retryMessage = '';
    button.hidden = false;
    async function save() {
      clearTimeout(timer);
      if (pending || !dirty || submitting || retryMessage ||
          form.querySelector('[name="source_token"], input[type="password"], input[type="file"]')) return;
      const body = new URLSearchParams(new FormData(form));
      body.set('action', 'keep_input');
      body.delete('manual_basis_confirmed');
      pending = true;
      button.disabled = true;
      dirty = false;
      note.textContent = '正在暂存，尚未收到确认。请保留本页。';
      try {
        const response = await fetch(endpoint, {
          method: 'POST', body, credentials: 'same-origin', mode: 'same-origin',
          keepalive: true, redirect: 'error', signal: AbortSignal.timeout(10000),
        });
        const result = await response.json();
        if (response.ok && Number.isSafeInteger(result.version) && result.version > 0) {
          version.value = String(result.version);
          note.textContent = dirty ? '上次修改已确认，最新修改尚未暂存。'
            : '已暂存到当前账号。7 天内可继续填写，尚未生成报价版本。';
        } else {
          retryMessage = result.error || '暂存未确认，请核对当前账号后点「立即暂存」重试。';
        }
      } catch {
        retryMessage = '暂存未确认，请保留本页。核对账号和连接后点「立即暂存」重试。';
      } finally {
        pending = false;
        button.disabled = false;
        if (retryMessage) {
          // The server may have saved the request even if its reply was lost.
          clearTimeout(timer);
          note.textContent = (dirty ? '最新修改尚未暂存。' : '') + retryMessage;
          dirty = true;
        } else if (dirty) save();
      }
    }
    form.addEventListener('input', event => {
      if (event.target.name === 'manual_basis_confirmed') return;
      dirty = true;
      if (retryMessage) {
        note.textContent = '最新修改尚未暂存。' + retryMessage;
        return;
      }
      if (pending) {
        note.textContent = '上次修改正在暂存，最新修改尚未暂存。请保留本页。';
        return;
      }
      note.textContent = '本次修改尚未暂存…';
      clearTimeout(timer);
      timer = setTimeout(save, 900);
    });
    button.addEventListener('click', () => {
      if (pending || submitting) return;
      retryMessage = '';
      dirty = true;
      save();
    });
    document.addEventListener('submit', event => {
      if (event.defaultPrevented) return;
      const fields = event.target.elements;
      if (event.target === form || (fields?.namedItem('action')?.value === 'discard_input' &&
          fields.namedItem('request_key')?.value === key)) {
        submitting = true;
        clearTimeout(timer);
      }
    });
    // A parked desktop guest can stay alive without a browser navigation.
    window.addEventListener('tradeloom:suspend', save);
    window.addEventListener('blur', save);
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'hidden') save();
    });
    window.addEventListener('pagehide', save);
    window.addEventListener('pageshow', () => { submitting = false; });
  }
})();
