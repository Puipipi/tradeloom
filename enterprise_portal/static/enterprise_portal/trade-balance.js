(() => {
  const root = document.getElementById('balance-watch')
  if (!root || root.dataset.active) return
  root.dataset.active = '1'
  const form = root.querySelector('form')
  const status = root.querySelector('[data-status]')
  const button = root.querySelector('[data-refresh]')
  const result = root.querySelector('#comparison')
  const field = name => form.elements.namedItem(name)
  let active, timer, closed = false
  function invalidate() {
    if (result.textContent.trim()) result.textContent = '原试算已失效，请重新核对。'
  }
  form.addEventListener('input', event => {
    invalidate()
    if (event.target !== field('checked')) field('checked').checked = false
  })
  function cancel() {
    clearTimeout(timer)
    active?.abort()
    active = null
    button.disabled = false
  }
  function deny() {
    closed = true
    root.replaceChildren('无法确认当前权限，请重新打开订单。')
  }
  function schedule() {
    clearTimeout(timer)
    if (!document.hidden && !closed) timer = setTimeout(refresh, 30000)
  }
  async function refresh() {
    if (active || closed || document.hidden) return
    clearTimeout(timer)
    const controller = active = new AbortController()
    const timeout = setTimeout(() => controller.abort(), 15000)
    button.disabled = true
    try {
      const res = await fetch(location.pathname + location.search, {
        mode: 'same-origin', credentials: 'same-origin', redirect: 'manual', cache: 'no-store',
        headers: {'X-Balance-Scope': root.dataset.scope}, signal: controller.signal
      })
      if (active !== controller) return
      if (res.type === 'opaqueredirect' || res.redirected || [401,403,404].includes(res.status)) return deny()
      if (!res.ok) throw new Error()
      const text = await res.text()
      if (active !== controller) return
      if (controller.signal.aborted) throw new Error()
      const next = new DOMParser().parseFromString(text, 'text/html').getElementById('balance-watch')
      if (!next || next.dataset.scope !== root.dataset.scope) return deny()
      const incoming = next.querySelector('form').elements
      const changed = incoming.namedItem('snapshot').value !== field('snapshot').value
      if (changed) {
        invalidate()
        field('checked').checked = false
        root.querySelector('[data-wip]').replaceWith(next.querySelector('[data-wip]'))
        for (const key of ['origin','target']) {
          const select = field(key)
          const value = select.value
          select.replaceChildren(...incoming.namedItem(key).children)
          select.value = [...select.options].some(o => o.value === value) ? value : ''
        }
        for (const key of ['revision','snapshot']) field(key).value = incoming.namedItem(key).value
      }
      status.textContent = (changed ? '数据有变，请复核人员与工序 · ' : '已核对 · ') + new Date().toLocaleTimeString()
    } catch {
      if (active === controller) {
        invalidate()
        field('checked').checked = false
        status.textContent = '刷新失败，仍显示上次记录，请重新核对。'
      }
    } finally {
      clearTimeout(timeout)
      if (active === controller) {
        active = null
        button.disabled = false
        schedule()
      }
    }
  }
  button.addEventListener('click', refresh)
  document.addEventListener('visibilitychange', () => document.hidden ? cancel() : refresh())
  window.addEventListener('pagehide', cancel)
  window.addEventListener('pageshow', e => { if (e.persisted) refresh() })
  schedule()
})()
