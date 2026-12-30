'use strict'
;(() => {
  const box = document.getElementById('reply-duration')
  const source = document.getElementById('reply-date')
  const until = document.getElementById('reply-until')
  if (!box || source?.type !== 'date' || until?.type !== 'date') return

  const days = box.querySelector('input')
  const apply = box.querySelector('button')
  const status = document.getElementById('reply-duration-status')
  let preview = ''
  let appliedFrom = ''

  function refresh() {
    const raw = days.value.trim()
    const count = Number(raw)
    let message = ''
    preview = ''
    if (raw) {
      if (!/^[0-9]+$/.test(raw) || !Number.isSafeInteger(count) || count < 1) {
        message = '有效天数请填正整数。'
      } else if (!source.value || source.value > source.dataset.today) {
        message = '请先核对供应商回复日期。'
      } else {
        // Native date values count UTC milliseconds. The reply date is day one.
        const end = new Date(source.valueAsNumber + (count - 1) * 86400000)
        if (end.getUTCFullYear() <= 9999) preview = end.toISOString().slice(0, 10)
        else message = '日期超出范围，请核对天数。'
      }
    }
    if (appliedFrom && source.value !== appliedFrom) message = '回复日期已改，有效至未变，请重新核对。' + message
    apply.disabled = !preview
    apply.textContent = preview ? (until.value ? '替换为 ' : '填入 ') + preview : '填入有效至'
    status.textContent = message
  }

  source.addEventListener('input', refresh)
  days.addEventListener('input', refresh)
  days.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.isComposing) {
      event.preventDefault()
      if (!apply.disabled) apply.focus()
    }
  })
  until.addEventListener('input', () => {
    appliedFrom = days.value = ''
    refresh()
  })
  apply.addEventListener('click', () => {
    const shown = preview
    refresh()
    if (!preview || preview !== shown) return
    until.value = preview
    appliedFrom = source.value
    days.value = ''
    refresh()
    status.textContent = '已填入 ' + until.value + '，可直接修改。'
  })
  window.addEventListener('pageshow', refresh)
  refresh()
  box.hidden = false
})()

// A customer offer must fit every selected supplier's validity window.
;(() => {
  const box = document.getElementById('quote-expiry')
  const until = document.getElementById('quote-until')
  if (!box || until?.type !== 'date' || !until.form) return
  const choices = Array.from(until.form.querySelectorAll('select[name^="reply_"]'))
  if (!choices.length) return
  const status = box.querySelector('[role="status"]')
  const fill = box.querySelector('button')
  const date = document.createElement('input')
  date.type = 'date'
  let latest = ''
  function update() {
    const deadlines = choices.map(select => select.selectedOptions[0]?.dataset.validUntil)
    latest = ''
    fill.hidden = true
    status.textContent = '选好每档的供应商回复后，可一键填入报价有效期。'
    if (!deadlines.every(value => {
      date.value = value || ''
      return date.value && date.value === value && value.length === 10 && value >= box.dataset.today
    })) return
    latest = deadlines.sort()[0]
    status.textContent = until.value > latest
      ? '客户报价超过了供应商的有效期，请改为 ' + latest + ' 或更早。'
      : '按所选回复，客户报价最晚有效至 ' + latest + '。'
    fill.hidden = until.value === latest
    fill.textContent = (until.value ? '替换为 ' : '填入 ') + latest
  }
  for (const select of choices) select.addEventListener('change', update)
  until.addEventListener('input', update)
  fill.addEventListener('click', () => {
    const shown = latest
    update()
    if (!latest || latest !== shown || fill.hidden) return
    until.value = latest
    update()
    status.textContent = '已填入报价有效期 ' + latest + '，可在上方改为更早的日期。'
  })
  window.addEventListener('pageshow', update)
  update()
  box.hidden = false
})()
