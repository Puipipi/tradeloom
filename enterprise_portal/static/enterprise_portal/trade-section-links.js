// In the desktop host a fragment navigation can interrupt a live business pane.
// Only these two templates opt in. Full URLs and form submissions stay native.
(() => {
  // The stage list has its own scrollport. Reveal the current stage without
  // changing document scroll, focus, or a restored navigation position.
  const stages = document.getElementById('order-steps')
  if (stages) window.addEventListener('pageshow', event => {
    if (event.persisted || stages.scrollTop || window.performance?.getEntriesByType?.('navigation')[0]?.type === 'back_forward') return
    const current = stages.querySelector('[aria-current="page"]')
    if (!current || stages.scrollHeight <= stages.clientHeight) return
    const bounds = stages.getBoundingClientRect()
    const active = current.getBoundingClientRect()
    if (active.bottom > bounds.bottom) stages.scrollTop = active.top - bounds.top - (stages.clientHeight - active.height) / 2
  }, { once: true })
  // A preview replaces the separate report editor. Mobile owns its own leave prompt.
  const report = document.querySelector('main.trade section > #quick-report + form#step-form[method="post"]')
  if (report) {
    let dirty = !!report.querySelector('.errorlist') ||
      !!document.querySelector(':is(main.trade, main.trade .trade-step-body) > aside[role="alert"] ~ section > #quick-report + form#step-form input[name="good"]')
    const mark = event => {
      if (event.target.form === report && !['submit', 'button', 'reset', 'password', 'hidden'].includes(event.target.type)) dirty = true
    }
    report.addEventListener('input', mark)
    report.addEventListener('change', mark)
    report.parentElement.addEventListener('submit', event => {
      const form = event.target
      if (!dirty || event.defaultPrevented || document.documentElement.dataset.tradeloomDesktop !== '1' ||
          typeof document.__tradeLoomFormClean === 'function' || (form.target && form.target !== '_self') ||
          !form.matches('#quick-report > form[method="post"][action="#quick-report"]') ||
          !form.querySelector('input[name="action"][value="read_report"]')) return
      if (!window.confirm('重新预览会替换下方未保存的日报内容，确定继续吗？')) event.preventDefault()
    })
  }
  // Only the worker's own visible reports, newest saved first. Never use the stage total.
  for (const previous of document.querySelectorAll('main.trade form#step-form #worker-last-report')) {
    const form = previous.closest('form')
    const plan = form.elements.namedItem('plan')
    const rows = [...previous.closest('main.trade').querySelectorAll('summary > [data-own-report-plan]')]
    const review = form.querySelector('.report-review input[type="checkbox"][name="revision"][required]')
    let lastPlan = plan?.value
    let cached = false
    const refresh = () => {
      // Acknowledging an additional report applies only to the selected operation.
      if (review && lastPlan !== plan?.value) review.checked = false
      lastPlan = plan?.value
      const last = rows.find(row => row.dataset.ownReportPlan === plan?.value)
      previous.textContent = cached ? '页面已从缓存恢复，请重新打开本单核对本人日报。'
        : !plan?.value ? '请选择工序，核对本人上次日报。'
        : last ? '本页载入时，本人上次' + last.textContent : '本单该工序暂无本人日报。'
      // A restored document can outlive the worker's assignment. Keep the review target, discard its old rows.
      if (cached && rows.length) {
        const history = rows[0].closest('details')?.parentElement
        if (history?.matches('section') && !history.contains(form) &&
            rows.every(row => row.closest('details')?.parentElement === history)) {
          history.textContent = previous.textContent
          rows.length = 0
        }
      }
    }
    plan?.addEventListener('input', refresh)
    plan?.addEventListener('change', refresh)
    form.addEventListener('reset', () => queueMicrotask(refresh))
    window.addEventListener('pagehide', event => { if (event.persisted) { cached = true; refresh() } })
    window.addEventListener('pageshow', event => { cached = cached || event.persisted; refresh() })
    refresh()
  }
  const jumps = /^#(?:supplier-reply|supplier-comparison|customer-quote|order-steps|step-form|trial|sheet-rows|sheet-review-issues|(?:operation|order-entry)-[0-9]+)$/
  // A POST can return several screens of order controls above the result.
  // Allow fragment scrolling to finish first. Never reset Back/Forward or a user's focus.
  const result = document.querySelector('main.trade [data-sheet-result]')
  if (result) window.addEventListener('pageshow', event => {
    if (event.persisted || window.performance?.getEntriesByType?.('navigation')[0]?.type === 'back_forward') return
    const active = document.activeElement
    if (active && active !== document.body && (!location.hash || active.id !== location.hash.slice(1))) return
    result.focus({ preventScroll: true })
    result.scrollIntoView({ block: 'start' })
  }, { once: true })
  // Do not filter away other rows. The first row can carry a whole-sheet warning.
  const find = document.querySelector('#sheet-rows [data-sheet-find]')
  if (find) {
    const input = find.querySelector('input')
    const next = find.querySelector('button')
    const status = find.querySelector('[role=status]')
    const entries = Array.from(document.querySelectorAll('#sheet-rows form'), row => ({
      button: row.querySelector('[value=prefill]'),
      number: row.elements.namedItem('sheet_row').value,
      text: row.querySelector('.sheet-values').textContent.toLowerCase()
    }))
    const back = document.createElement('button')
    back.type = 'button'
    back.textContent = '回到查找'
    back.addEventListener('click', () => {
      input.focus()
      input.select()
    })
    let matches, index
    const update = () => {
      const query = input.value.trim().toLowerCase()
      const line = /^第?\s*(\d+)\s*行?$/.exec(query)
      index = 0
      back.remove()
      matches = query ? entries.filter(e => e.text.includes(query) || e.number === line?.[1]) : []
      if (line) matches.sort((a, b) => Number(b.number === line[1]) - Number(a.number === line[1]))
      status.textContent = !query ? '' : matches.length ? '找到 ' + matches.length + ' 行' : '未找到，请核对行号或内容'
      next.disabled = !matches.length
    }
    const locate = () => {
      if (!matches.length) return
      const match = matches[index]
      status.textContent = '第 ' + (index + 1) + ' / ' + matches.length + ' 条 · 原表第 ' + match.number + ' 行'
      index = (index + 1) % matches.length
      match.button.form.querySelector('.sheet-detail').append(back)
      match.button.focus({ preventScroll: true })
      match.button.scrollIntoView({ block: 'center' })
    }
    input.addEventListener('input', update)
    input.addEventListener('keydown', event => {
      if (event.key !== 'Enter' || event.isComposing || event.repeat) return
      event.preventDefault()
      locate()
    })
    next.addEventListener('click', locate)
    update()
    find.hidden = false
  }
  document.addEventListener('click', event => {
    if (event.defaultPrevented ||
        event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
    const link = event.target.closest('main a[href^="#"]:not([target]):not([download])')
    if (!link) return
    if (link.closest('[data-sheet-errors]') && link.hash.startsWith('#id_')) {
      const field = document.getElementById(link.hash.slice(1))
      if (!field || !field.closest('form#step-form') || field.matches(':disabled,[type="hidden"]')) return
      event.preventDefault()
      for (let parent = field.closest('details'); parent; parent = parent.parentElement?.closest('details')) parent.open = true
      const group = field.closest('label,fieldset') || field
      group.scrollIntoView({ block: 'center' })
      field.focus({ preventScroll: true })
      return
    }
    // Keep the cost/payment draft in this document when opening the authorized review.
    const review = link.matches('.trade-review-link[href="#order-review"]')
    if (!review && (document.documentElement.dataset.tradeloomDesktop !== '1' || !jumps.test(link.getAttribute('href')))) return
    const target = document.getElementById(link.hash.slice(1))
    if (!target || target.closest('[hidden],[inert],[aria-hidden="true"]')) return
    event.preventDefault()
    // Explicit receipt and sample links should show the referenced record.
    if (target.matches('details')) target.open = true
    const focus = target.matches('details') ? target.querySelector(':scope > summary') || target : target
    if (focus.tabIndex < 0 && !focus.hasAttribute('tabindex')) focus.tabIndex = -1
    focus.focus({ preventScroll: true })
    target.scrollIntoView({ block: 'start' })
  })
})()
