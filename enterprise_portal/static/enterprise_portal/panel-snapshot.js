'use strict'
;(() => {
  const panel = document.querySelector('[data-panel-version]')
  const revision = document.querySelector('meta[name="enterprise-policy-revision"]')?.content
  if (!panel || !revision) return
  let pending
  const note = document.createElement('p')
  note.setAttribute('role', 'status')
  note.hidden = true
  panel.before(note)
  function stop() { pending?.abort(); pending = null }
  window.addEventListener('pagehide', stop)
  window.addEventListener('tradeloom:suspend', stop)
  window.addEventListener('tradeloom:resume', async () => {
    if (document.documentElement.dataset.tradeloomDesktop !== '1') return
    stop()
    const controller = pending = new AbortController()
    const current = location.href
    const version = panel.dataset.panelVersion
    const valid = () => pending === controller && current === location.href && panel.isConnected
    try {
      const response = await fetch(current, {
        credentials: 'same-origin', cache: 'no-store', redirect: 'error',
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]),
        headers: { 'X-TradeLoom-Panel': revision, 'X-TradeLoom-Version': version },
      })
      if (!valid()) return
      if (response.status === 204) { note.hidden = true; return }
      if (!response.ok || !response.headers.get('content-type')?.startsWith('application/json')) throw new Error()
      const update = await response.json()
      if (!valid()) return
      if (update.revision !== revision || typeof update.html !== 'string' || !/^[a-f0-9]{64}$/.test(update.version)) throw new Error()
      const fragment = document.createElement('template')
      fragment.innerHTML = update.html
      if (fragment.content.querySelector('script, form, iframe, object, embed, base')) throw new Error()
      if (panel.contains(document.activeElement) || panel.querySelector('details[open]')) {
        note.textContent = '有新数据，结束当前操作后可刷新面板。'
        note.hidden = false
        return
      }
      const scroll = panel.querySelector('.table-wrap')?.scrollLeft || 0
      panel.replaceChildren(fragment.content)
      const table = panel.querySelector('.table-wrap')
      if (table) table.scrollLeft = scroll
      panel.dataset.panelVersion = update.version
      const count = document.querySelector('[data-customer-count]')
      if (count && Number.isSafeInteger(update.count)) count.textContent = String(update.count)
      note.hidden = true
    } catch {
      if (!valid()) return
      note.textContent = '未能取得最新数据，保留上次查看的内容。请刷新面板重试。'
      note.hidden = false
    } finally { if (pending === controller) pending = null }
  })
})()
