(() => {
  const root = document.querySelector('[data-state-url][data-sync-url]')
  if (!root) return

  const EXPECTED_STATE = '/enterprise/workbench/panes/products/trade/state/'
  const EXPECTED_SYNC = '/enterprise/workbench/panes/products/trade/sync/'
  const markets = [
    ['US', '美国'], ['EU', '欧盟五国'], ['GB', '英国'], ['JP', '日本'], ['AU', '澳大利亚'], ['HK', '中国香港'],
  ]
  const stateBox = root.querySelector('[data-trade-status]')
  const coverageBox = root.querySelector('[data-trade-coverage]')
  const invalidBox = root.querySelector('[data-trade-invalid]')
  const matrixBody = root.querySelector('[data-trade-matrix-rows]')
  const adviceList = root.querySelector('[data-trade-advice]')
  const runsList = root.querySelector('[data-trade-runs]')
  const refreshButton = root.querySelector('[data-trade-refresh]')

  function endpoint(expected, configured) {
    if (configured !== expected) throw new Error('产品资料贸易接口路径未通过固定校验')
    const url = new URL(expected, window.location.origin)
    if (url.origin !== window.location.origin || url.pathname !== expected) {
      throw new Error('贸易接口必须使用当前页面的同源地址')
    }
    return url.href
  }

  function status(text, state = '') {
    stateBox.textContent = text
    stateBox.dataset.state = state
  }

  async function readJson(response) {
    const type = response.headers.get('content-type') || ''
    if (!type.toLowerCase().includes('application/json')) throw new Error('服务器没有返回 JSON')
    const payload = await response.json()
    if (payload.error_code === 'no_valid_hs6') throw new Error('所选 SKU 均缺少可用编码，请为每个 SKU 填写一个至少六位的 HS 编码')
    if (!response.ok || payload.ok !== true) throw new Error(payload.error_code || `HTTP ${response.status}`)
    return payload
  }

  function attemptNote(attempt, hasOldData) {
    if (!attempt) return ''
    if (attempt.status === 'failed') {
      return `最新尝试 ${attempt.year} 年失败（${attempt.code || '未知错误'}）${hasOldData ? '；当前值来自保留的较早快照' : ''}`
    }
    if (attempt.status === 'empty') {
      return `最新尝试 ${attempt.year} 年未返回记录${hasOldData ? '；当前值来自保留的较早快照' : ''}`
    }
    return `最新尝试 ${attempt.year} 年请求已返回；报告国覆盖见上方`
  }

  function cellText(cell, attempt) {
    if (!cell) return ['需求未知', attemptNote(attempt, false) || '尚未读回该市场的数据']
    const source = cell.sources?.length ? ' · 进口记录来源：' + cell.sources.join('、') : ''
    if (cell.import_value === null) {
      return [`金额缺失 · 已收到 ${cell.reporter_count}/${cell.reporter_expected} 个报告国记录`,
        `${cell.source_year} 年报告行金额不可用${source}${attempt ? ` · ${attemptNote(attempt, true)}` : ''}`]
    }
    const label = cell.coverage_complete ? cell.import_value_text : `部分合计 ${cell.import_value_text}`
    const coverage = `${cell.valued_count ?? cell.reporter_count}/${cell.reporter_expected} 个报告国有金额${cell.coverage_complete ? '' : ' · 不可视为完整市场容量'}`
    const china = cell.cn_share_text === '—'
      ? ` · 来自中国的进口额有 ${cell.china_valued_count ?? cell.china_reporter_count ?? 0}/${cell.china_reporter_expected || 0} 国提供，占比待核对`
      : ` · 中国 ${cell.cn_share_text}`
    const growth = cell.growth_text === '—' ? '' : ` · 同比 ${cell.growth_text}`
    const price = cell.unit_price_text === '—' ? '' : ` · ${cell.unit_price_text}`
    return [`${cell.source_year} 年 ${label}`, `${coverage}${source}${china}${growth}${price}${attempt ? ` · ${attemptNote(attempt, true)}` : ''}`]
  }

  function updateState(payload) {
    const coverage = payload.coverage || {}
    coverageBox.replaceChildren()
    for (const [label, value] of [
      ['HS6 覆盖', [coverage.hs6_with_data || 0, coverage.hs6_total || 0].join('/')],
      ['部分市场覆盖', coverage.partial_market_cells || 0],
      ['账号原始观测', payload.snapshot_count || 0],
      ['账号最近读回', payload.synced_at ? new Date(payload.synced_at).toLocaleDateString() : '尚无同步记录'],
    ]) {
      const stat = document.createElement('div')
      stat.className = 'sku-stat'
      const caption = document.createElement('span')
      caption.textContent = label
      const number = document.createElement('strong')
      number.textContent = value
      stat.append(caption, number)
      coverageBox.append(stat)
    }
    invalidBox.replaceChildren()
    if (payload.invalid?.length) {
      const heading = document.createElement('p')
      heading.textContent = '未参与查询的 SKU：'
      const list = document.createElement('ul')
      for (const item of payload.invalid) {
        const entry = document.createElement('li')
        const reason = item.reason === 'hs6_missing' ? '未登记 HS 编码'
          : item.reason === 'hs6_too_short' ? '编码不足六位' : '请仅填写一个 HS 编码，例如 5806.32'
        entry.textContent = `${item.sku} · ${item.name || '未命名'} · ${reason}`
        list.append(entry)
      }
      invalidBox.append(heading, list)
    }

    matrixBody.replaceChildren()
    if (!payload.hs6?.length) {
      const row = document.createElement('tr')
      const cell = document.createElement('td')
      cell.colSpan = 7
      cell.textContent = '当前账号没有可展示的有效 HS6 编码。'
      row.append(cell)
      matrixBody.append(row)
    }
    for (const item of payload.hs6 || []) {
      const row = document.createElement('tr')
      const skuCell = document.createElement('th')
      skuCell.scope = 'row'
      skuCell.textContent = item.hs6
      const skuNote = document.createElement('small')
      for (const sku of item.skus || []) {
        if (skuNote.childNodes.length) skuNote.append('、')
        const label = sku.name ? `${sku.sku} · ${sku.name}` : sku.sku
        const id = 'sku-details-' + sku.id
        if (document.getElementById(id)) {
          const link = document.createElement('a')
          link.href = '#' + id
          link.textContent = label
          skuNote.append(link)
        } else {
          skuNote.append(label)
        }
      }
      skuCell.append(skuNote)
      if (item.normalized) {
        const normalized = document.createElement('small')
        normalized.textContent = '编码按前六位查询'
        skuCell.append(normalized)
      }
      row.append(skuCell)
      for (const [code] of markets) {
        const cell = document.createElement('td')
        const [title, note] = cellText(item.markets?.[code], item.attempts?.[code])
        cell.textContent = title
        const detail = document.createElement('small')
        detail.textContent = note
        cell.append(detail)
        row.append(cell)
      }
      matrixBody.append(row)
    }

    adviceList.replaceChildren()
    for (const item of payload.advice || []) {
      const entry = document.createElement('li')
      entry.textContent = `${item.sku}${item.name ? ` · ${item.name}` : ''}：${item.text}`
      adviceList.append(entry)
    }
    if (!payload.advice?.length) {
      const entry = document.createElement('li')
      entry.textContent = '选择有 HS6 编码的自有 SKU 并明确市场后，才会产生需求侧事实。'
      adviceList.append(entry)
    }

    runsList.replaceChildren()
    for (const run of payload.runs || []) {
      const entry = document.createElement('li')
      const failed = run.failed?.length || 0
      const empty = run.empty?.length || 0
      entry.textContent = `${new Date(run.created_at).toLocaleString()} · ${run.status} · ` +
        `${run.fetched}/${run.requested} 次查询 · ${run.observations} 条观测 · ${failed} 失败 · ${empty} 无记录`
      if (failed || empty) {
        const details = document.createElement('details')
        const summary = document.createElement('summary')
        summary.textContent = '失败与无记录明细'
        const failures = document.createElement('ul')
        for (const item of run.failed || []) {
          const line = document.createElement('li')
          line.textContent = `${item.hs6} / ${item.year} · 失败：${item.code}`
          failures.append(line)
        }
        for (const item of run.empty || []) {
          const line = document.createElement('li')
          line.textContent = `${item.hs6} / ${item.year} · 未返回记录（不作为零进口）`
          failures.append(line)
        }
        details.append(summary, failures)
        entry.append(details)
      }
      runsList.append(entry)
    }
    if (!payload.runs?.length) {
      const entry = document.createElement('li')
      entry.textContent = '当前账号尚无贸易查询记录。'
      runsList.append(entry)
    }
  }

  async function loadState(skuIds = []) {
    const url = new URL(endpoint(EXPECTED_STATE, root.dataset.stateUrl))
    for (const id of skuIds) url.searchParams.append('sku_id', id)
    const response = await fetch(url.href, { credentials: 'same-origin', cache: 'no-store', redirect: 'error', headers: { Accept: 'application/json' } })
    return readJson(response)
  }

  async function sendSync(body) {
    const csrf = document.querySelector('input[name="csrfmiddlewaretoken"]')?.value || ''
    const response = await fetch(endpoint(EXPECTED_SYNC, root.dataset.syncUrl), {
      method: 'POST', credentials: 'same-origin', cache: 'no-store', redirect: 'error',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
      body: JSON.stringify(body),
    })
    return readJson(response)
  }

  const settings = root.querySelector('#trade-settings-dlg')
  const settingsButton = root.querySelector('#trade-settings')
  const settingError = root.querySelector('[data-trade-error]')
  const progress = root.querySelector('#trade-progress')
  function openSettings(message = '') {
    settingError.textContent = message
    if (!settings.open) settings.showModal()
  }
  settingsButton.addEventListener('click', () => openSettings())
  root.querySelector('[data-trade-close]').addEventListener('click', () => settings.close())
  root.querySelector('[data-trade-confirm]').addEventListener('click', () => refreshButton.click())
  refreshButton.addEventListener('click', async () => {
    const skuIds = [...root.querySelectorAll('[data-trade-sku]:checked')].map(input => input.value)
    const selectedMarkets = [...root.querySelectorAll('[data-trade-market]:checked')].map(input => input.value)
    if (!skuIds.length || skuIds.length > 20) return openSettings('请选择 1–20 个自有 SKU。')
    if (!selectedMarkets.length) return openSettings('请至少明确选择一个市场；系统不会替你猜目的市场。')
    const lookback = Number(root.querySelector('[data-trade-lookback]').value)
    const base = { sku_ids: skuIds, markets: selectedMarkets, lookback_years: lookback }
    const version = ++readVersion
    if (settings.open) settings.close()
    refreshButton.disabled = true
    settingsButton.disabled = true
    progress.hidden = false
    progress.removeAttribute('value')
    status('正在同步所选市场数据…', 'working')
    for (const input of root.querySelectorAll('[data-trade-sku], [data-trade-market], [data-trade-lookback]')) input.disabled = true
    try {
      let result = await sendSync(base)
      if (version !== readVersion) return
      savedSelection = skuIds
      dirty = false
      updateState(result.state)
      while (!result.done) {
        progress.max = result.total
        progress.value = result.cursor
        status(`正在同步 ${result.cursor}/${result.total}，本轮读回 ${result.observations} 条…`, 'working')
        result = await sendSync({ ...base, run_id: result.run_id, cursor: result.cursor })
        if (version !== readVersion) return
        updateState(result.state)
      }
      const run = result.state.runs?.find(item => item.id === result.run_id)
      const failed = run?.failed?.length || 0
      const empty = run?.empty?.length || 0
      status(`已完成 ${result.cursor}/${result.total} 次预览请求；本轮保存 ${run?.observations || 0} 条不可变原始观测，` +
        `${failed} 次失败，${empty} 次未返回记录。${failed ? '失败项已标明 HS6/年份，保留的旧快照不会覆盖成空数据；可重新发起查询重试。' : ''}`, failed ? 'error' : '')
    } catch (error) {
      status(`查询未完成：${error.message || '请求失败'}。已有原始观测会保留，可重新选择后重试。`, 'error')
    } finally {
      progress.hidden = true
      settingsButton.disabled = false
      refreshButton.disabled = false
      document.dispatchEvent(new Event('trade:updated'))
      if (dirty) readSaved()
      for (const input of root.querySelectorAll('[data-trade-sku], [data-trade-market], [data-trade-lookback]')) input.disabled = false
    }
  })

  // Keep the last accepted query separate from unsubmitted choices in the dialog.
  let savedSelection = []
  let dirty = true
  let readVersion = 0
  async function readSaved() {
    if (!dirty || refreshButton.disabled) return
    const version = ++readVersion
    dirty = false
    try {
      const payload = await loadState(savedSelection)
      if (version !== readVersion) return
      updateState(payload)
      status(payload.snapshot_count ? '已读回当前账号保存的贸易快照；选择市场后可显式刷新。' : '尚无贸易快照；选择 SKU 和市场后可显式查询。')
    } catch (error) {
      if (version !== readVersion) return
      dirty = true
      status(`读取已保存数据失败：${error.message || '请求失败'}`, 'error')
    }
  }
  document.addEventListener('sku:hs-updated', () => {
    ++readVersion
    dirty = true
    for (const box of [coverageBox, invalidBox, matrixBody, adviceList]) box.replaceChildren()
    status('HS 编码已更新，正在重新核对已保存的需求数据…')
    if (!root.closest('[hidden]')) readSaved()
  })
  document.addEventListener('pd:show', event => {
    if (event.detail.tab === 'trade') readSaved()
  })
  if (!root.closest('[data-pd-view]')) readSaved()
})()
