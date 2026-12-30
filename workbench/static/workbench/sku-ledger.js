(() => {
  const panel = document.querySelector('#sku-panel')
  if (!panel || panel.dataset.api !== '/enterprise/workbench/panes/products/') return
  const period = panel.querySelector('form[aria-label="选择月度费用期间"]')
  const status = panel.querySelector('#sku-save-status')
  const rows = [...panel.querySelectorAll('tr[data-sku]')]
  const dirty = new Set()
  const pending = new Set()
  const advice = document.querySelector('#sku-advice-form')
  const output = document.querySelector('#sku-advice-output')
  const field = name => period.elements.namedItem(name).defaultValue
  let currentMarket = period.elements.period_market.value
  // Row estimates follow the dashboard even when the expense editor stays closed.
  let rowMarket = currentMarket
  let currentMonth = field('period_month')

  const policy = document.querySelector('meta[name="enterprise-policy-revision"]')?.content
  let paused = false
  let refresh
  function stop() {
    paused = true
    refresh?.abort()
    refresh = null
  }
  window.addEventListener('tradeloom:suspend', stop)
  window.addEventListener('pagehide', stop)
  window.addEventListener('pageshow', () => { paused = false })
  async function post(values, signal) {
    if (!panel.isConnected || !policy || paused || panel.querySelector('button[aria-disabled="true"][inert]')) {
      throw Error('当前权限或窗口状态已变化，请核对后重试。')
    }
    const body = new URLSearchParams({ ...values, policy_revision: policy, csrfmiddlewaretoken: panel.querySelector('[name=csrfmiddlewaretoken]').value })
    const response = await fetch(panel.dataset.api, { method: 'POST', credentials: 'same-origin',
      redirect: 'error', cache: 'no-store', body, signal: signal || AbortSignal.timeout(20000) })
    if (!response.headers.get('Content-Type')?.includes('application/json')) throw Error('请检查登录状态和权限。')
    const data = await response.json()
    if (!response.ok) throw Error(data.error || '操作失败，请刷新后核对。')
    return data
  }

  let adviceKey = output.querySelector('#owner-sku-market-advice-result')
    ? advice.elements.period_market.value + advice.elements.period_month.value : ''
  let sequence = 0
  async function suggest() {
    const market = advice.elements.period_market.value
    const month = advice.elements.period_month.value
    const key = market + month
    if (!market || !month || key === adviceKey) return
    const ticket = ++sequence
    adviceKey = key
    output.textContent = '正在读取已保存的市场情景…'
    try {
      const data = await post({ owner_sku_action: 'ledger_advice', period_market: market, period_month: month })
      if (ticket === sequence) output.innerHTML = data.html
    } catch (error) {
      if (ticket === sequence) {
        adviceKey = ''
        output.textContent = '无法读取建议。' + error.message
      }
    }
  }
  advice.addEventListener('submit', event => { event.preventDefault(); adviceKey = ''; suggest() })
  advice.addEventListener('change', () => { ++sequence; adviceKey = ''; output.textContent = '点击查看选品建议。' })
  document.addEventListener('pd:show', event => { if (event.detail.tab === 'advice') suggest() })
  document.addEventListener('trade:updated', () => { ++sequence; adviceKey = ''; output.textContent = '需求数据已更新，请重新查看建议。' })
  const dashboard = panel.querySelector('#sku-dashboard')
  const notice = panel.querySelector('#sku-dashboard-note')
  const fxButton = panel.querySelector('#sku-fx')
  const monthInput = panel.querySelector('#sku-period-month')
  let selected = dashboard.querySelector('[data-selected-market]').dataset.selectedMarket
  // Carry the displayed market through a normal form navigation, without
  // sharing settings or pricing details across windows or accounts.
  panel.addEventListener('formdata', event => {
    const form = event.target
    if (form.elements?.owner_sku_action?.value !== 'save'
        && form.getAttribute('aria-label') !== '筛选当前账号 SKU') return
    event.formData.set('period_market', selected)
    event.formData.set('period_month', currentMonth)
  })
  if (!advice.elements.period_market.value) advice.elements.period_market.value = selected
  let dashboardVersion = 0
  let writeRate = false
  let recalcTimer
  function clearDutyReference(form) {
    const result = form.closest('article')?.querySelector('.duty-reference')
    if (!result || result.hidden) return
    result.hidden = true
    const note = form.querySelector('[data-duty-changed]')
    if (note) note.hidden = false
  }
  panel.addEventListener('input', event => {
    if (event.target.matches('[data-unit-origin] input[name="origin"]')) clearDutyReference(event.target.form)
  })
  // Update only after the selected market's response has been accepted.
  // The expense editor may still contain an unsaved, different period.
  function syncUnitMarket(market) {
    for (const form of panel.querySelectorAll('.unit-cost-preview form')) {
      if (form.elements.period_month.value !== currentMonth) clearDutyReference(form)
      form.elements.period_month.value = currentMonth
      if (form.elements.period_market.value === market) continue
      form.elements.period_market.value = market
      const label = form.querySelector('[data-unit-market]')
      if (label) label.textContent = market
      const origin = form.querySelector('[data-unit-origin]')
      if (origin) {
        origin.hidden = market !== 'EU'
        form.elements.origin.disabled = origin.hidden
      }
      const article = form.closest('article')
      for (const result of article.querySelectorAll('[data-unit-result]')) result.hidden = true
      form.parentElement.querySelector('[data-market-changed]').hidden = false
    }
  }
  function applyProjection(results) {
    for (const row of rows) {
      const result = results[row.dataset.id]
      const currency = row.querySelector('[data-f="price_currency"]').value
      const expected = dashboard.querySelector('[aria-pressed="true"]').dataset.currency
      const mismatch = currency && currency !== expected
      const price = row.querySelector('[data-f="price"]')
      price.title = mismatch ? '原售价币种为 ' + currency + '，请在明细中重填 ' + expected + ' 售价及币种。' : ''
      price.classList.toggle('mismatch', Boolean(mismatch))
      row.dataset.status = result ? 'ok' : 'pend'
      row.dataset.loss = result?.loss ? '1' : '0'
      for (const cell of row.querySelectorAll('[data-c]')) {
        cell.textContent = cell.dataset.c === 'status' ? (result ? '可算' : mismatch ? '需重填 ' + expected + ' 售价' : '待补') + ' · 明细' : (result?.[cell.dataset.c] || '—')
      }
    }
    filter()
  }
  async function calculate(market, action = 'ledger_market', extra = {}) {
    if (writeRate || switching) return
    if (market !== selected && (saving || expenseDirty()) && !await saveExpenses()) return
    const writing = action !== 'ledger_market'
    const version = ++dashboardVersion
    writeRate = writing
    const dialog = dashboard.querySelector('dialog')
    const dialogNote = dialog.querySelector('[data-rate-status]')
    const message = action === 'ledger_fx' ? '正在刷新参考汇率…' : '正在核算…'
    const focus = document.activeElement
    notice.textContent = dialog.open ? '' : message
    dialogNote.textContent = message
    fxButton.disabled = writing
    try {
      const data = await post({ owner_sku_action: action, period_market: market, period_month: currentMonth,
        visible: rows.map(row => row.dataset.id).join(','), ...extra })
      if (version !== dashboardVersion || !panel.isConnected || paused) return
      const reopen = dialog.open
      const scroll = dialog.scrollTop
      const drafts = new Map()
      if (reopen) {
        for (const form of dialog.querySelectorAll('form[data-kind]')) {
          const field = form.elements.rate
          if (field.value !== field.defaultValue && (form.dataset.code !== extra.hs_code || field.value !== extra.rate)) {
            drafts.set(form.dataset.code, { value: field.value, revision: form.dataset.revision })
          }
        }
      }
      if (reopen) dialog.close()
      dashboard.innerHTML = data.html
      if (selected !== market || advice.elements.period_month.value !== currentMonth) {
        advice.elements.period_market.value = market
        advice.elements.period_month.value = currentMonth
        ++sequence
        adviceKey = ''
        output.textContent = '市场或月份已变化，请重新查看建议。'
      }
      const refreshEstimates = market !== selected && market !== rowMarket
      if (refreshEstimates) {
        rowMarket = market
        refresh?.abort()
        refresh = null
      }
      selected = market
      // The expense panel can remain closed while the dashboard changes markets.
      // Keep server pagination in step even when the initial URL omitted a market.
      for (const link of panel.querySelectorAll('[data-sku-pagination] a[href]')) {
        const target = new URL(link.href)
        target.searchParams.set('period_market', selected)
        target.searchParams.set('period_month', currentMonth)
        link.href = target.href
      }
      syncUnitMarket(selected)
      applyProjection(data.results)
      notice.textContent = data.note
      if (reopen) {
        const next = dashboard.querySelector('dialog')
        for (const form of next.querySelectorAll('form[data-kind]')) {
          const draft = drafts.get(form.dataset.code)
          if (!draft) continue
          form.elements.rate.value = draft.value
          // Retain the optimistic lock for fields the user did not submit.
          if (form.dataset.code !== extra.hs_code) form.dataset.revision = draft.revision
        }
        next.showModal()
        next.scrollTop = scroll
        next.querySelector('[data-rate-status]').textContent = data.note
      } else if (focus?.dataset.market && !focus.isConnected) {
        dashboard.querySelector('[aria-pressed="true"]').focus({ preventScroll: true })
      }
      if (periodBox.open && market !== currentMarket && !period.dataset.edited) loadExpenses(market, currentMonth)
      else if (refreshEstimates && rows.length && untouched()) refreshRows()
      if (!period.dataset.edited) {
        period.elements.period_market.value = market
      }
    } catch (error) {
      if (version !== dashboardVersion) return
      const label = dialog.open ? dialogNote : notice
      label.textContent = '未能更新台账。' + error.message
    } finally {
      if (version === dashboardVersion) {
        writeRate = false
        fxButton.disabled = false
      }
    }
  }
  function recalculate() {
    clearTimeout(recalcTimer)
    recalcTimer = setTimeout(() => {
      if (paused || !panel.isConnected) return
      if (writeRate || pending.size || dashboard.querySelector('dialog[open]')) return
      calculate(selected)
    }, 150)
  }
  dashboard.addEventListener('click', event => {
    const chip = event.target.closest('[data-market]')
    const dialog = dashboard.querySelector('dialog')
    if (chip) {
      clearTimeout(recalcTimer)
      calculate(chip.dataset.market)
    }
    if (event.target.closest('#sku-duty-open') && !writeRate) {
      ++dashboardVersion
      notice.textContent = ''
      dialog.showModal()
    }
    if (event.target.closest('[data-rate-close]')) dialog.close()
  })
  dashboard.addEventListener('input', event => {
    if (event.target.closest('[data-duty-trial]')) dashboard.querySelector('[data-duty-result]')?.remove()
  })
  dashboard.addEventListener('submit', event => {
    event.preventDefault()
    const form = event.target
    if (form.matches('[data-duty-trial]')) {
      clearTimeout(recalcTimer)
      calculate(selected, 'ledger_market', { trial_hs: form.elements.trial_hs.value, trial_points: form.elements.trial_points.value })
      return
    }
    if (!form.dataset.kind) return
    calculate(selected, 'ledger_rate', { kind: form.dataset.kind, hs_code: form.dataset.code,
      rate_revision: form.dataset.revision, rate: form.elements.rate.value })
  })
  fxButton.addEventListener('click', () => calculate(selected, 'ledger_fx'))
  period.addEventListener('input', () => { period.dataset.edited = '1' })
  const expenses = panel.querySelector('#sku-expense-body')
  const expenseNote = panel.querySelector('#sku-expense-status')
  const periodBox = panel.querySelector('#sku-period')
  let expenseTimer, saving, switching = false, expenseEpoch = 0
  function expenseDirty() {
    return [...expenses.querySelectorAll('[data-p]')].some(input => input.value !== input.defaultValue)
  }
  async function saveExpenses() {
    clearTimeout(expenseTimer)
    if (saving) return saving
    if (!expenseDirty()) return true
    saving = (async () => {
      try {
        const form = expenses.querySelector('form')
        while (expenseDirty()) {
          const values = Object.fromEntries([...form.querySelectorAll('[data-p]')].map(input => [input.name, input.value]))
          expenseNote.textContent = '正在保存期间费用…'
          const data = await post({ ...scope(), owner_sku_action: 'ledger_expenses', ...values,
            period_market: form.elements.period_market.value, period_month: form.elements.period_month.value,
            expense_revision: form.dataset.revision })
          form.dataset.revision = data.revision
          for (const [name, value] of Object.entries(values)) form.elements.namedItem(name).defaultValue = value
          const fragment = document.createElement('template')
          fragment.innerHTML = data.html
          expenses.querySelector('#owner-sku-period-summary').replaceWith(fragment.content.querySelector('#owner-sku-period-summary'))
        }
        expenseNote.textContent = '期间费用已保存。'
        return true
      } catch (error) {
        expenseNote.textContent = '费用未保存。' + error.message
        periodBox.open = true
        return false
      }
    })()
    try { return await saving } finally { saving = null }
  }
  expenses.addEventListener('input', event => {
    if (!event.target.matches('[data-p]') || event.isComposing) return
    ++expenseEpoch
    expenseNote.textContent = '费用已修改，等待保存…'
    clearTimeout(expenseTimer)
    expenseTimer = setTimeout(saveExpenses, 650)
  })
  expenses.addEventListener('submit', event => {
    event.preventDefault()
    saveExpenses()
  })
  async function loadExpenses(market, month) {
    if (switching || !market || !month) return false
    if (!untouched()) {
      expenseNote.textContent = '请先保存表格修改并关闭 SKU 明细，再切换期间。'
      return false
    }
    switching = true
    try {
      if (!await saveExpenses()) return false
      const epoch = expenseEpoch
      expenseNote.textContent = '正在读取期间费用…'
      const data = await post({ ...scope(), owner_sku_action: 'ledger_period', period_market: market, period_month: month })
      if (epoch !== expenseEpoch || expenseDirty() || saving || !untouched() || paused) {
        expenseNote.textContent = '当前输入已保留，未切换期间。'
        return false
      }
      expenses.innerHTML = data.html
      currentMonth = monthInput.value = period.elements.period_month.value = month
      rowMarket = currentMarket = period.elements.period_market.value = market
      delete period.dataset.edited
      expenseNote.textContent = market + ' · ' + month + ' 费用修改后自动保存。'
      const filters = panel.querySelector('form[aria-label="筛选当前账号 SKU"]')
      filters.elements.period_month.value = month
      filters.elements.period_market.value = market
      for (const link of panel.querySelectorAll('a[href*="period_market="]')) {
        const target = new URL(link.href)
        target.searchParams.set('period_market', market)
        if (target.hash !== '#owner-sku-period') target.searchParams.set('period_month', month)
        link.href = target.href
      }
      await refreshRows()
      return true
    } catch (error) {
      expenseNote.textContent = '无法切换期间。' + error.message
      return false
    } finally { switching = false }
  }
  periodBox.addEventListener('click', async event => {
    const link = event.target.closest('a')
    if (!link || !link.href || event.ctrlKey || event.metaKey || event.shiftKey) return
    const url = new URL(link.href)
    if (url.hash !== '#owner-sku-period') return
    event.preventDefault()
    if (await loadExpenses(selected, url.searchParams.get('period_month'))) calculate(selected)
  })
  periodBox.addEventListener('toggle', () => {
    if (periodBox.open && (!currentMarket || currentMarket !== selected)) loadExpenses(selected, currentMonth)
    if (!periodBox.open && expenseDirty()) saveExpenses()
  })
  period.addEventListener('submit', async event => {
    event.preventDefault()
    const market = period.elements.period_market.value
    if (await loadExpenses(market, period.elements.period_month.value)) calculate(market)
  })
  monthInput.addEventListener('change', async () => {
    if (await loadExpenses(selected, monthInput.value)) calculate(selected)
    else {
      monthInput.value = currentMonth
      periodBox.open = true
    }
  })
  const bulk = panel.querySelector('#sku-hs-dialog')
  const bulkForm = panel.querySelector('#sku-hs-form')
  const bulkNote = bulk.querySelector('[data-bulk-status]')
  const apply = bulkForm.querySelector('[type="submit"]')
  let groups = []
  let writingHS = false
  panel.querySelector('#sku-hs-open').addEventListener('click', async () => {
    if (!untouched()) return warn('请先保存当前修改并关闭明细，再批量设置。')
    bulkForm.reset()
    bulkForm.elements.group.replaceChildren()
    apply.disabled = true
    bulkNote.textContent = '正在读取本人在售子系列…'
    bulk.showModal()
    try {
      const data = await post({ owner_sku_action: 'ledger_groups', period_market: selected, period_month: currentMonth })
      groups = data.groups
      for (const [index, item] of groups.entries()) {
        const label = [item.series, item.sub].filter(Boolean).join(' / ')
        bulkForm.elements.group.add(new Option(label + '（' + item.count + ' 个，空白 ' + item.blank + ' 个）', index))
      }
      apply.disabled = !groups.length
      bulkNote.textContent = groups.length ? '' : '没有可设置的在售子系列。'
    } catch (error) { bulkNote.textContent = error.message }
  })
  bulk.querySelector('[data-bulk-close]').addEventListener('click', () => { if (!writingHS) bulk.close() })
  bulk.addEventListener('cancel', event => { if (writingHS) event.preventDefault() })
  bulkForm.addEventListener('submit', async event => {
    event.preventDefault()
    if (writingHS || !untouched()) return
    const group = groups[bulkForm.elements.group.value]
    if (!group) return
    writingHS = apply.disabled = true
    bulkNote.textContent = '正在核对清单并追加快照…'
    try {
      const result = await post({ owner_sku_action: 'ledger_hs', period_market: selected, period_month: currentMonth,
        mode: bulkForm.elements.mode.value, hs_code: bulkForm.elements.hs_code.value, series: group.series, sub: group.sub, stamp: group.stamp })
      bulk.close()
      await refreshRows()
      recalculate()
      warn('已为 ' + result.changed + ' 个 SKU 追加 HS 记录。')
    } catch (error) {
      bulkNote.textContent = '未确认批量变更。' + error.message
    } finally { writingHS = apply.disabled = false }
  })
  function untouched() {
    return !pending.size && !dirty.size && !panel.querySelector('.sku-details[open],.sku-details[data-editing]') &&
      !document.activeElement?.closest('.sku-table,.sku-details')
  }
  function stamps() {
    return rows.map(row => row.dataset.id + ':' + row.dataset.revision + ':' + row.dataset.estimate).join(',')
  }
  window.addEventListener('tradeloom:resume', async event => {
    paused = false
    if (event.detail?.preserveEdits) return
    if (document.documentElement.dataset.tradeloomDesktop !== '1' || !untouched()) return
    await refreshRows()
  })
  async function refreshRows() {
    refresh?.abort()
    const controller = refresh = new AbortController()
    const revisions = stamps()
    try {
      const data = await post({ owner_sku_action: 'ledger_refresh', revisions, ...scope() },
        AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]))
      if (refresh !== controller || !panel.isConnected || !untouched() || revisions !== stamps()) return
      let reload = data.reload
      for (const item of data.changes) {
        const row = rows.find(candidate => candidate.dataset.id === item.id)
        const details = document.getElementById('sku-details-' + item.id)
        const body = document.createElement('tbody')
        body.innerHTML = item.row
        const next = body.firstElementChild
        // Names and availability also affect trade/trial forms. Keep those selections intact.
        if (!row || !details || next?.dataset.id !== item.id || next.dataset.sku !== row.dataset.sku ||
            next.dataset.series !== row.dataset.series || next.className !== row.className ||
            next.querySelector('.sku-name').textContent !== row.querySelector('.sku-name').textContent) {
          reload = true
          continue
        }
        row.dataset.key = next.dataset.key
        row.dataset.revision = next.dataset.revision
        row.dataset.estimate = next.dataset.estimate
        row.dataset.status = 'pend'
        row.dataset.loss = '0'
        for (const input of row.querySelectorAll('[data-f]')) {
          const value = next.querySelector('[data-f="' + input.dataset.f + '"]').value
          if (input.dataset.f === 'hs_code' && input.value !== value) updateHS(row, value)
          input.defaultValue = input.value = value
        }
        for (const result of row.querySelectorAll('[data-c]')) {
          result.textContent = result.dataset.c === 'status' ? '待核 · 明细' : '—'
        }
        details.querySelector('article').outerHTML = item.details
      }
      if (data.changes.length) {
        recalculate()
        filter()
        adviceKey = ''
        ++sequence
        output.textContent = '情景或成本已变化，请重新查看建议。'
      }
      if (reload) warn('清单成员或商品信息已变化，请刷新以载入最新清单。')
      else if (data.changes.length) warn('已更新本页变动的成本记录。')
    } catch {
      if (refresh !== controller) return
      warn('未能核对最新成本，请检查登录状态或刷新清单。')
    } finally {
      if (refresh === controller) refresh = null
    }
  }
  function scope() {
    return { period_market: rowMarket, period_month: currentMonth,
      owner_sku_q: field('owner_sku_q'), owner_sku_page: field('owner_sku_page'), owner_sku_active: field('owner_sku_active') }
  }
  function updateHS(row, value) {
    const choice = document.querySelector('[data-trade-sku][value="' + row.dataset.id + '"]')
    if (choice) choice.closest('label').querySelector('small').textContent = 'HS 编码：' + value
    document.dispatchEvent(new Event('sku:hs-updated'))
  }


  const search = panel.querySelector('#sku-q')
  const series = panel.querySelector('#sku-series')
  const state = panel.querySelector('#sku-state')
  for (const label of new Set(rows.map(row => row.dataset.series).filter(Boolean))) series.add(new Option(label, label))
  function filter() {
    let shown = 0
    const query = search.value.trim().toLowerCase()
    for (const row of rows) {
      const negative = row.dataset.loss === '1'
      const matches = (row.dataset.sku + ' ' + row.querySelector('.sku-name').textContent).toLowerCase().includes(query)
      row.hidden = !matches || (series.value && row.dataset.series !== series.value) ||
        (state.value === 'loss' ? !negative : state.value && state.value !== row.dataset.status)
      if (!row.hidden) shown++
    }
    panel.querySelector('#sku-count').textContent = '显示 ' + shown + ' / ' + rows.length
  }
  for (const control of [search, series, state]) control.addEventListener('input', filter)
  const initial = document.getElementById('sku-initial-results')
  if (initial) applyProjection(JSON.parse(initial.textContent))
  else filter()

  function warn(message) {
    status.textContent = message
    status.classList.toggle('form-error', !!dirty.size && !pending.size)
  }
  function changed(input) {
    if (input.value !== input.defaultValue) dirty.add(input)
    else dirty.delete(input)
    input.toggleAttribute('data-dirty', dirty.has(input))
  }
  async function save(row, input, details) {
    const value = input.value
    if (value === input.defaultValue || details.open) return
    pending.add(row)
    details.inert = true
    warn(row.dataset.sku + ' · 保存中…')
    try {
      const data = await post({ owner_sku_action: 'ledger_cell', owner_sku_id: row.dataset.id,
        request_key: row.dataset.key, revision: row.dataset.revision, field: input.dataset.f, value,
        ...scope() })
      row.dataset.revision = data.revision
      row.dataset.estimate = data.estimate_stamp
      row.dataset.key = data.request_key
      input.defaultValue = data.value
      if (input.value === value) input.value = data.value
      changed(input)
      details.querySelector('article').outerHTML = data.details
      syncUnitMarket(selected)
      row.dataset.status = 'pend'
      row.dataset.loss = '0'
      for (const result of row.querySelectorAll('[data-c]')) result.textContent = result.dataset.c === 'status' ? '待核 · 明细' : '—'
      if (input.dataset.f === 'hs_code') updateHS(row, data.value)
      filter()
      warn(row.dataset.sku + ' · 已追加成本记录。' + (dirty.size ? '仍有未保存的修改。' : ''))
    } catch (error) {
      warn(row.dataset.sku + ' · 未确认保存。' + error.message + ' 请核对后重试或按 Esc 撤销。')
    } finally {
      pending.delete(row)
      recalculate()
      details.inert = false
    }
  }
  for (const row of rows) {
    const details = document.getElementById('sku-details-' + row.dataset.id)
    let queue = Promise.resolve()
    const inputs = row.querySelectorAll('input[data-f]')
    function toggle() { for (const input of inputs) input.disabled = details.open || !!details.dataset.editing }
    details.addEventListener('input', () => { details.dataset.editing = '1'; toggle() })
    details.addEventListener('toggle', toggle)
    toggle()
    for (const input of inputs) {
      input.addEventListener('input', () => changed(input))
      input.addEventListener('keydown', event => {
        if (event.isComposing) return
        if (event.key === 'Escape') {
          input.value = input.defaultValue
          changed(input)
          warn(dirty.size ? '仍有未保存的修改。' : '已撤销本次输入。')
        }
        if (event.key === 'Enter') input.blur()
      })
      input.addEventListener('blur', () => {
        if (dirty.has(input)) queue = queue.then(() => save(row, input, details))
      })
    }
  }
  document.addEventListener('submit', event => {
    if (event.target === advice || event.target.dataset.kind || event.target === bulkForm || event.target === period ||
        expenses.contains(event.target)) return
    // A draft, open details, delayed response or failed refresh can leave an old form.
    // Never send it to another period or silently overwrite its original estimate.
    const fields = event.target.elements
    if (fields?.owner_sku_action?.value === 'period_estimate_save' &&
        (fields.period_market.value !== selected || fields.period_month.value !== currentMonth)) {
      event.preventDefault()
      warn('估算仍属于 ' + fields.period_market.value + ' · ' + fields.period_month.value +
        '。请切回原市场和月份保存草稿，或刷新清单后重新填写。')
      status.scrollIntoView({ block: 'nearest' })
      return
    }
    if (expenseDirty() || saving) {
      event.preventDefault()
      periodBox.open = true
      saveExpenses().then(ok => { if (ok) warn('期间费用已保存，请重新提交。') })
      return
    }
    if (dirty.size || pending.size) {
      event.preventDefault()
      warn('表格仍有未保存或正在提交的修改，请核对后再操作。')
      status.scrollIntoView({ block: 'nearest' })
    }
  })
})()
