// File selection only fills the local editor. Preview stays an explicit form submission.
(() => {
  // Reassemble only the current event's cited buyer lines, including any gaps in their numbering.
  for (const source of document.querySelectorAll('[data-inquiry-resume]')) {
    const text = source.closest('details').querySelector('textarea[name=excerpt_text]')
    const fields = text.form.elements
    const status = source.querySelector('[role=status]')
    const restore = () => {
      if (text.value || fields.buyer_label.value || fields.seller_label.value || fields.topic.value) {
        status.textContent = '编辑框已有内容，未替换。请先核对并清空后再载入。'
        return false
      }
      const lines = []
      for (const {citation} of JSON.parse(source.querySelector('script').textContent)) {
        lines[citation.line - 1] = citation.quote
      }
      fields.buyer_label.value = source.dataset.buyer
      fields.topic.value = source.dataset.topic
      text.value = lines.join('\n')
      text.dispatchEvent(new Event('input', {bubbles: true}))
      status.textContent = '已载入买方原文，修改后请重新预览。'
      return true
    }
    if (source.dataset.confirm) {
      const save = document.getElementById(source.dataset.confirm)
      const invalidate = () => {
        save.disabled = true
        status.textContent = '内容已变更，请重新预览后再保存。'
      }
      if (!restore()) invalidate()
      text.form.addEventListener('input', invalidate)
      text.form.addEventListener('reset', invalidate)
    } else {
      const button = source.querySelector('button')
      button.addEventListener('click', restore)
      button.hidden = false
    }
  }

  if (typeof TextDecoder !== 'function' || typeof File !== 'function' ||
      typeof File.prototype.arrayBuffer !== 'function') return

  for (const panel of document.querySelectorAll('[data-inquiry-import]')) {
    const picker = panel.querySelector('input[type=file]')
    const status = panel.querySelector('[role=status]')
    const text = document.getElementById(picker.getAttribute('aria-controls'))
    const occupied = '已有摘录，未替换。请先核对并手动清空摘录框，再选择文件。'
    const tooLong = '摘录过长，请分段处理。每段最多 12000 字（含换行）、200 行。'
    let generation = 0

    // An edit followed by deletion must still invalidate a pending read.
    function cancel() {
      generation++
      status.textContent = ''
    }
    text.addEventListener('input', cancel)
    text.addEventListener('compositionstart', cancel)
    text.form.addEventListener('reset', cancel)
    window.addEventListener('pagehide', cancel)
    picker.addEventListener('change', async () => {
      const current = ++generation
      const file = picker.files[0]
      picker.value = ''
      if (!file) return
      if (text.value) {
        status.textContent = occupied
        return
      }
      if (!/\.txt$/i.test(file.name) || (file.type && file.type !== 'text/plain')) {
        status.textContent = '请选择 UTF-8 编码的 .txt 纯文本文件。'
        return
      }
      // At most three UTF-8 bytes per UTF-16 code unit plus the optional BOM.
      if (file.size > 3 * text.maxLength + 3) {
        status.textContent = tooLong
        return
      }
      status.textContent = '正在本机读取…'
      try {
        const bytes = await file.arrayBuffer()
        if (current !== generation || !panel.isConnected) return
        if (text.value) {
          status.textContent = occupied
          return
        }
        const value = new TextDecoder('utf-8', { fatal: true }).decode(bytes).replace(/\r\n?|\u2028|\u2029/g, '\n')
        if (bytes.byteLength !== file.size || !value.trim() || /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ufeff]/.test(value)) {
          status.textContent = '文件为空或含非文本字符，请检查文件或直接粘贴。'
          return
        }
        // Native form submission sends CRLF. A final line break does not create another line.
        const breaks = value.split('\n').length - 1
        const lines = breaks + (value.endsWith('\n') ? 0 : 1)
        if (lines > 200 || value.length > text.maxLength || Array.from(value).length + breaks > text.maxLength) {
          status.textContent = tooLong
          return
        }
        text.value = value
        text.dispatchEvent(new Event('input', {bubbles: true}))
        status.textContent = '已在本机读入 ' + lines + ' 行。请核对下方摘录后再预览。'
      } catch {
        if (current === generation) status.textContent = '无法读取，请检查文件是否为 UTF-8 纯文本，或直接粘贴。'
      }
    })
    panel.hidden = false
  }
})()
