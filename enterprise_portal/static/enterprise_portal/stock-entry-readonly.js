(() => {
  const root = document.querySelector('#stock-entry-browser')
  if (!root) return

  const listUrl = sameOriginUrl(root.dataset.recordsUrl)
  const detailUrl = sameOriginUrl(root.dataset.recordUrl)
  const loadButton = root.querySelector('[data-stock-entry-load]')
  const previousButton = root.querySelector('[data-stock-entry-previous]')
  const nextButton = root.querySelector('[data-stock-entry-next]')
  const status = root.querySelector('[data-stock-entry-status]')
  const list = root.querySelector('[data-stock-entry-list]')
  const detail = root.querySelector('[data-stock-entry-detail]')
  if (!listUrl || !detailUrl || !loadButton || !previousButton || !nextButton || !status || !list || !detail) return

  const PAGE_SIZE = 20
  const LIST_FIELDS = [
    ['posting_date', '过账日期'], ['stock_entry_type', '类型'], ['purpose', '用途'],
    ['company', '公司'], ['from_warehouse', '来源仓库'], ['to_warehouse', '目标仓库'],
    ['total_amount', '总金额'],
  ]
  const DETAIL_FIELDS = [...LIST_FIELDS, ['remarks', '备注']]
  const ITEM_FIELDS = [
    ['item_code', '物料编码'], ['item_name', '物料名称'], ['qty', '数量'],
    ['transfer_qty', '调拨数量'], ['uom', '单位'], ['s_warehouse', '来源仓库'],
    ['t_warehouse', '目标仓库'], ['amount', '金额'],
  ]
  let busy = false
  let offset = 0
  let nextOffset = null

  function sameOriginUrl(value) {
    if (typeof value !== 'string' || !value) return null
    try {
      const url = new URL(value, document.baseURI)
      if (url.origin !== window.location.origin || url.username || url.password || url.hash) return null
      return url
    } catch { return null }
  }

  function displayValue(value) {
    if (typeof value === 'string') return value
    if (typeof value === 'number' && Number.isFinite(value)) return String(value)
    if (typeof value === 'boolean') return value ? '是' : '否'
    return ''
  }

  function setBusy(value) {
    busy = value
    loadButton.disabled = value
    previousButton.disabled = value
    nextButton.disabled = value
  }

  function fields(parent, data, definitions) {
    const block = document.createElement('dl')
    block.className = 'erpnext-stock-fields'
    for (const [key, label] of definitions) {
      const value = displayValue(data?.[key])
      if (!value) continue
      const row = document.createElement('div')
      const term = document.createElement('dt')
      const description = document.createElement('dd')
      term.textContent = label
      description.textContent = value
      row.append(term, description)
      block.append(row)
    }
    if (block.childElementCount) parent.append(block)
  }

  const accessDenied = Symbol('stock-entry-access-denied')
  async function getJson(url) {
    const response = await fetch(url.href, {
      method: 'GET', credentials: 'same-origin', cache: 'no-store', redirect: 'error',
      headers: { Accept: 'application/json' },
    })
    if (response.status === 401 || response.status === 403) {
      const refocus = list.contains(document.activeElement) || detail.contains(document.activeElement)
      list.replaceChildren()
      detail.replaceChildren()
      detail.hidden = true
      offset = 0
      nextOffset = null
      previousButton.hidden = nextButton.hidden = true
      status.textContent = response.status === 401
        ? '无法读取库存单据。请重新登录。'
        : '无法读取库存单据。请确认账号权限。'
      if (refocus) {
        loadButton.disabled = false
        loadButton.focus({ preventScroll: true })
      }
      return accessDenied
    }
    if (!response.ok || !response.headers.get('content-type')?.toLowerCase().includes('application/json')) {
      throw new Error('read failed')
    }
    return response.json()
  }

  function renderList(records) {
    list.replaceChildren()
    for (const record of records) {
      const data = record?.doctype === 'Stock Entry' && record.data && typeof record.data === 'object'
        && !Array.isArray(record.data) && typeof record.data.name === 'string' && record.data.name.length <= 256
        ? record.data : null
      if (!data?.name) continue
      const row = document.createElement('li')
      row.className = 'erpnext-stock-row'
      const summary = document.createElement('div')
      const title = document.createElement('strong')
      const button = document.createElement('button')
      title.textContent = data.name.slice(0, 256)
      summary.append(title)
      fields(summary, data, LIST_FIELDS)
      button.type = 'button'
      button.textContent = '查看详情'
      button.setAttribute('aria-label', `查看库存单据 ${data.name} 详情`)
      button.dataset.stockEntryName = data.name
      row.append(summary, button)
      list.append(row)
    }
  }

  function renderDetail(record, requestedName) {
    const data = record?.doctype === 'Stock Entry' && record.data && typeof record.data === 'object'
      && !Array.isArray(record.data) && typeof record.data.name === 'string'
      && record.data.name === requestedName ? record.data : null
    if (!data) throw new Error('invalid record')
    detail.replaceChildren()
    const title = document.createElement('h3')
    title.textContent = data.name.slice(0, 256)
    title.tabIndex = -1
    detail.append(title)
    fields(detail, data, DETAIL_FIELDS)
    const items = Array.isArray(data.items) ? data.items : []
    if (items.length) {
      const heading = document.createElement('h4')
      const itemList = document.createElement('ul')
      heading.textContent = '明细'
      itemList.className = 'erpnext-stock-items'
      for (const item of items) {
        if (!item || typeof item !== 'object' || Array.isArray(item)) continue
        const row = document.createElement('li')
        fields(row, item, ITEM_FIELDS)
        itemList.append(row)
      }
      detail.append(heading, itemList)
    }
    detail.hidden = false
    title.focus({ preventScroll: true })
    title.scrollIntoView({ block: 'start' })
  }

  async function loadPage(pageOffset) {
    if (busy) return
    const url = new URL(listUrl.href)
    url.searchParams.set('doctype', 'Stock Entry')
    url.searchParams.set('limit', String(PAGE_SIZE))
    url.searchParams.set('offset', String(pageOffset))
    setBusy(true)
    status.textContent = '正在读取库存单据…'
    try {
      const page = await getJson(url)
      if (page === accessDenied) return
      if (page?.doctype !== 'Stock Entry' || !Array.isArray(page.records)
          || !(page.next_offset === null || (Number.isSafeInteger(page.next_offset) && page.next_offset > pageOffset))) {
        throw new Error('invalid page')
      }
      offset = pageOffset
      nextOffset = page.next_offset
      renderList(page.records)
      detail.replaceChildren()
      detail.hidden = true
      previousButton.hidden = offset <= 0
      nextButton.hidden = nextOffset === null
      status.textContent = page.records.length
        ? `已读取 ${page.records.length} 条库存单据。选择单据可读取只读详情。`
        : '没有更多库存单据。'
    } catch {
      status.textContent = '无法读取库存单据。请确认连接和账号权限后重试。'
    } finally {
      setBusy(false)
    }
  }

  async function loadDetail(name) {
    if (typeof name !== 'string' || !name || name.length > 256 || busy) return
    const url = new URL(detailUrl.href)
    url.searchParams.set('doctype', 'Stock Entry')
    url.searchParams.set('name', name)
    setBusy(true)
    status.textContent = '正在读取库存单据详情…'
    detail.replaceChildren()
    detail.hidden = true
    try {
      const record = await getJson(url)
      if (record === accessDenied) return
      renderDetail(record, name)
      status.textContent = '库存单据详情为只读内容。'
    } catch {
      status.textContent = '无法读取这条库存单据详情。请稍后重试。'
    } finally {
      setBusy(false)
    }
  }

  loadButton.addEventListener('click', () => { if (!busy) void loadPage(0) })
  previousButton.addEventListener('click', () => { if (!busy && offset >= PAGE_SIZE) void loadPage(Math.max(0, offset - PAGE_SIZE)) })
  nextButton.addEventListener('click', () => { if (!busy && nextOffset !== null) void loadPage(nextOffset) })
  list.addEventListener('click', event => {
    const button = event.target.closest?.('button[data-stock-entry-name]')
    if (button && list.contains(button)) void loadDetail(button.dataset.stockEntryName)
  })
})()
