(() => {
  const root = document.getElementById('readiness-board')
  if (!root || root.dataset.watching || !root.dataset.readinessScope) return
  root.dataset.watching = '1'
  const status = root.querySelector('[data-ready-status]')
  const button = root.querySelector('[data-readiness-refresh]')
  const content = root.querySelector('[data-ready-content]')
  let active, timer, paused = false

  function schedule() {
    clearTimeout(timer)
    if (!paused && !document.hidden) timer = setTimeout(refresh, 30000)
  }

  function cancel() {
    clearTimeout(timer)
    active?.abort()
    active = null
    button.disabled = false
  }

  function denied() {
    content.replaceChildren()
    status.textContent = '无法确认当前权限，请重新打开页面。'
    paused = true
    button.disabled = true
  }

  async function refresh() {
    if (document.hidden || paused || active) return
    clearTimeout(timer)
    const controller = active = new AbortController()
    const timeout = setTimeout(() => controller.abort(), 15000)
    button.disabled = true
    status.textContent = '正在核对…'
    try {
      const url = new URL(location.pathname, location.origin)
      url.searchParams.set('report', 'readiness')
      if (root.dataset.mode === 'summary') url.searchParams.set('summary', '1')
      else url.searchParams.set('page', root.dataset.page)
      const res = await fetch(url.href, {
        signal: controller.signal, mode: 'same-origin', credentials: 'same-origin',
        redirect: 'manual', cache: 'no-store', headers: {'X-Readiness-Scope': root.dataset.readinessScope}
      })
      if (active !== controller) return
      if (res.type === 'opaqueredirect' || res.redirected || [401, 403].includes(res.status)) return denied()
      if (!res.ok) throw new Error()
      const html = await res.text()
      if (active !== controller) return
      if (controller.signal.aborted) throw new Error()
      const doc = new DOMParser().parseFromString(html, 'text/html')
      const next = doc.querySelector('#readiness-board')
      const list = next?.querySelector('[data-ready-content]')
      if (!list || next.dataset.readinessScope !== root.dataset.readinessScope ||
          next.dataset.mode !== root.dataset.mode) return denied()
      const details = content.querySelectorAll('details[data-ready-key]')
      const expanded = new Map(Array.from(details, d => [d.dataset.readyKey, d.open]))
      for (const d of list.querySelectorAll('details[data-ready-key]')) {
        if (expanded.has(d.dataset.readyKey)) d.open = expanded.get(d.dataset.readyKey)
      }
      const changed = content.innerHTML !== list.innerHTML
      if (changed) {
        const focused = document.activeElement
        const focusKey = focused.closest('details')?.dataset.readyKey
        const href = content.contains(focused) && focused.getAttribute('href')
        content.replaceChildren(...list.childNodes)
        const target = focusKey
          ? [...content.querySelectorAll('details')].find(d => d.dataset.readyKey === focusKey)?.querySelector('summary')
          : href && [...content.querySelectorAll('a')].find(a => a.getAttribute('href') === href)
        if (target) target.focus({preventScroll: true})
      }
      root.dataset.page = next.dataset.page
      status.textContent = (changed ? '齐套记录已更新 · ' : '已核对 · ') + new Date().toLocaleTimeString()
    } catch {
      if (active === controller) status.textContent = '核对失败，仍显示上次记录。请重试。'
    } finally {
      clearTimeout(timeout)
      if (active === controller) {
        active = null
        button.disabled = paused
        schedule()
      }
    }
  }

  button.addEventListener('click', refresh)
  document.addEventListener('visibilitychange', () => document.hidden ? cancel() : refresh())
  window.addEventListener('pagehide', cancel)
  window.addEventListener('pageshow', event => { if (event.persisted) refresh() })
  schedule()
})()
