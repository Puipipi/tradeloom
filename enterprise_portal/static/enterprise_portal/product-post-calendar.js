// Saved-page review uses local files. Only a reviewed owner SKU plan offers server persistence.
const format = 'tradeloom-product-posts-v1'
const limit = 24
const invalid = '请选择织贸保存的排期文件，并核对商品、日期和文案。'
const fields = ['target', 'when', 'title', 'copy']
const text = (value, max, optional = false) => {
  if (typeof value !== 'string' || value.length > max || (!optional && !value.trim()) ||
      /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/u.test(value)) throw Error(invalid)
  return value.trim().replace(/\r\n?/g, '\n')
}

export function readPlan(data) {
  if (data?.format !== format || !Array.isArray(data.entries) || !data.entries.length ||
      data.entries.length > limit) throw Error(invalid)
  const ids = new Set()
  const entries = data.entries.map(entry => {
    const { id, when } = entry ?? {}
    if (typeof id !== 'string' || !/^[a-f0-9]{32}$/u.test(id) || ids.has(id) ||
        typeof when !== 'string' || !/^[1-9]\d{3}-\d\d-\d\dT\d\d:\d\d$/u.test(when) ||
        !Number.isFinite(Date.parse(when + 'Z')) || new Date(when + 'Z').toISOString().slice(0, 16) !== when) throw Error(invalid)
    ids.add(id)
    const target = text(entry.target, 300)
    const title = text(entry.title, 200, true)
    if (/[\r\n]/.test(target + title)) throw Error(invalid)
    return { id, when, target, title, copy: text(entry.copy, 2400) }
  })
  const product = text(data.product, 120)
  if (product.includes('\n')) throw Error(invalid)
  return { format, product, entries: entries.sort((a, b) => a.when.localeCompare(b.when)) }
}

const escapeText = value => value.replace(/[\\;,]/g, '\\$&').replace(/\n/g, '\\n')
const stamp = date => date.toISOString().slice(0, 19).replace(/[-:]/g, '') + 'Z'
const encoder = new TextEncoder()
function fold(line) {
  let out = '', count = 0
  for (const char of line) {
    const size = encoder.encode(char).length
    if (count + size > 75) { out += '\r\n '; count = 1 }
    out += char
    count += size
  }
  return out
}

export function calendar(plan, now = new Date()) {
  const lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//TradeLoom//Product Posts//ZH']
  for (const post of plan.entries) {
    lines.push('BEGIN:VEVENT', 'UID:' + post.id + '@tradeloom.invalid', 'DTSTAMP:' + stamp(now),
      'DTSTART:' + stamp(new Date(post.when + ':00+08:00')), 'CLASS:PRIVATE', 'TRANSP:TRANSPARENT',
      'SUMMARY:' + escapeText(plan.product + ' · ' + post.target),
      'DESCRIPTION:' + escapeText([post.title, post.copy].filter(Boolean).join('\n')),
      'END:VEVENT')
  }
  return [...lines, 'END:VCALENDAR', ''].map(fold).join('\r\n')
}

function planner(root) {
  const get = selector => root.querySelector(selector)
  const rows = get('[data-entries]'), product = get('[data-product]'), open = get('[data-open]')
  const add = get('[data-add]'), review = get('[data-review]'), checked = get('[data-checked]')
  const save = get('[data-save]'), exportButton = get('[data-export]')
  const error = get('[role=alert]'), status = get('[role=status]')
  const ownerSave = get('[data-owner-save]')
  let preview

  function invalidate() {
    preview = undefined
    review.hidden = true
    save.disabled = exportButton.disabled = true
    if (ownerSave) ownerSave.disabled = true
    checked.checked = false
    status.textContent = error.textContent = ''
  }
  function numberRows() {
    Array.from(rows.children).forEach((row, i) => {
      row.querySelector('legend').textContent = '第 ' + (i + 1) + ' 条'
      row.querySelector('button').hidden = rows.children.length === 1
    })
    add.disabled = rows.children.length >= limit
    if (add.disabled) status.textContent = '每份文件最多安排 24 条。'
  }
  function append(entry) {
    const row = get('template').content.firstElementChild.cloneNode(true)
    row.dataset.id = entry?.id ?? Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('')
    for (const field of fields) row.querySelector('[data-' + field + ']').value = entry?.[field] ?? ''
    row.querySelector('button').onclick = () => {
      if (rows.children.length === 1 || !confirm('移除这条推广安排？')) return
      row.remove()
      invalidate()
      numberRows()
      add.focus()
    }
    rows.append(row)
    return row
  }
  function snapshot() {
    const entries = Array.from(rows.children, row => {
      const entry = { id: row.dataset.id }
      for (const field of fields) entry[field] = row.querySelector('[data-' + field + ']').value
      return entry
    })
    return readPlan({ format, product: product.value, entries })
  }
  function showPreview() {
    invalidate()
    for (const input of root.querySelectorAll('[required]')) {
      if (!input.reportValidity()) return
      if (!input.value.trim()) { error.textContent = '请填写有效内容，不能只输入空格。'; input.focus(); return }
    }
    try { preview = snapshot() } catch { error.textContent = '请核对商品、计划时间和发布内容。'; return }
    const heading = review.querySelector('h4')
    heading.textContent = preview.product + ' · ' + preview.entries.length + ' 条推广安排（北京时间）'
    review.querySelector('ol').replaceChildren(...preview.entries.map(post => {
      const item = document.createElement('li')
      const time = document.createElement('strong')
      time.textContent = post.when.replace('T', ' ') + ' · ' + post.target
      item.append(time, '\n' + [post.title, post.copy].filter(Boolean).join('\n'))
      return item
    }))
    review.hidden = false
    heading.focus()
  }
  function reviewedPlan() {
    if (!preview || !checked.checked) return
    const json = JSON.stringify(preview)
    let matches = false
    try { matches = JSON.stringify(snapshot()) === json } catch { /* Require a fresh preview. */ }
    if (!matches) { invalidate(); error.textContent = '内容已变动，请重新预览并核对。'; return }
    return json
  }
  function download(ics) {
    const json = reviewedPlan()
    if (!json) return
    const blob = new Blob([ics ? calendar(preview) : json], { type: ics ? 'text/calendar;charset=utf-8' : 'application/json' })
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = 'product-posts-' + preview.entries[0].when.slice(0, 10) + (ics ? '.ics' : '.json')
    link.click()
    setTimeout(() => URL.revokeObjectURL(link.href), 30000)
    status.textContent = '已请求下载 ' + link.download + '，请核对下载结果。'
  }
  product.oninput = rows.oninput = invalidate
  add.onclick = () => {
    invalidate()
    append().querySelector('[data-target]').focus()
    numberRows()
  }
  get('[data-preview]').onclick = showPreview
  checked.onchange = () => {
    save.disabled = exportButton.disabled = !checked.checked || !preview
    if (ownerSave) ownerSave.disabled = save.disabled
  }
  if (ownerSave) get('[data-owner-form]').onsubmit = event => {
    const json = reviewedPlan()
    if (!json) { event.preventDefault(); return }
    event.currentTarget.elements.namedItem('plan').value = json
  }
  save.onclick = () => download(false)
  exportButton.onclick = () => download(true)
  if (open) open.onchange = async () => {
    const file = open.files[0]
    if (!file) return
    open.disabled = true
    try {
      if (file.size > 512 * 1024) throw Error(invalid)
      const plan = readPlan(JSON.parse(await file.text()))
      if ((product.value || Array.from(rows.querySelectorAll('input, textarea')).some(input => input.value))
          && !confirm('用文件中的排期替换当前内容？未保存的修改会丢失。')) return
      product.value = plan.product
      rows.replaceChildren()
      plan.entries.forEach(append)
      numberRows()
      showPreview()
      status.textContent = '排期已打开。可继续修改，保存前请重新核对。'
    } catch { error.textContent = invalid }
    finally { open.disabled = false; open.value = '' }
  }
  const initial = get('#initial-social-plan')
  if (initial) {
    const plan = readPlan(JSON.parse(initial.textContent))
    product.value = plan.product
    plan.entries.forEach(append)
  } else append()
  numberRows()
  root.hidden = false
}

if (typeof document !== 'undefined') document.querySelectorAll('[data-post-calendar]').forEach(planner)
