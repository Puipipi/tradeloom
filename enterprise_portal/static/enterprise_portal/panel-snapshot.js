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
  function stop() { pending?.controller.abort(); pending = null }
  window.addEventListener('pagehide', stop)
  window.addEventListener('tradeloom:suspend', stop)
  const overview = Boolean(panel.querySelector('.journey'))
  window.addEventListener('tradeloom:resume', refresh)
  if (overview) window.addEventListener('pageshow', event => {
    if (event.persisted) return refresh(event)
  })
  async function refresh(event) {
    if (event.detail?.preserveEdits) {
      if (overview) stop()
      return
    }
    if (document.documentElement.dataset.tradeloomDesktop !== '1') return
    const current = location.href
    // Resume can supersede Back before the queued subtotal focus has run.
    const returning = overview && (event.persisted || pending?.returnURL === current)
    stop()
    const controller = new AbortController()
    pending = { controller, returnURL: returning ? current : null }
    const version = panel.dataset.panelVersion
    const valid = () => pending?.controller === controller && current === location.href && panel.isConnected
      && (!overview || panel.dataset.panelVersion === version)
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
      // The response can arrive before or after the queued Back focus callback.
      const active = document.activeElement
      const id = overview && new URL(current).hash.slice(1)
      const previous = id && document.getElementById(id)
      const restore = previous && panel.contains(previous) && (previous.matches('a.jr-subtotal') || previous.matches('a.jr-metric[id]'))
        && (active === previous || (returning && active === document.body)) && fragment.content.getElementById(id)
      if ((panel.contains(active) && !restore) || panel.querySelector('details[open]:not([data-overview-batches])')) {
        note.textContent = '有新数据，结束当前操作后可刷新面板。'
        note.hidden = false
        return
      }
      // The populated overview opens its read-only batch group by default.
      const batches = panel.querySelector('details[data-overview-batches]')
      const nextBatches = fragment.content.querySelector('details[data-overview-batches]')
      if (batches && nextBatches) nextBatches.open = batches.open
      const scroll = panel.querySelector('.table-wrap')?.scrollLeft || 0
      panel.replaceChildren(fragment.content)
      const table = panel.querySelector('.table-wrap')
      if (table) table.scrollLeft = scroll
      panel.dataset.panelVersion = update.version
      if (restore) {
        restore.focus({ preventScroll: true })
        if (active === document.body) restore.scrollIntoView({ block: 'center' })
      }
      const count = document.querySelector('[data-customer-count]')
      if (count && Number.isSafeInteger(update.count)) count.textContent = String(update.count)
      note.hidden = true
    } catch {
      if (!valid()) return
      note.textContent = '未能取得最新数据，保留上次查看的内容。请刷新面板重试。'
      note.hidden = false
    } finally { if (pending?.controller === controller) pending = null }
  }
})()
