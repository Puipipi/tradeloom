// Keep drafts and scroll positions in the current, authorized document only.
(() => {
  const tabs = [...document.querySelectorAll('[data-pd-tab]')]
  const views = [...document.querySelectorAll('[data-pd-view]')]
  if (!tabs.length) return
  function show(name) {
    for (const tab of tabs) {
      const on = tab.dataset.pdTab === name
      tab.classList.toggle('is-on', on)
      tab.setAttribute('aria-selected', String(on))
      tab.tabIndex = on ? 0 : -1
    }
    for (const view of views) view.hidden = view.dataset.pdView !== name
    document.dispatchEvent(new CustomEvent('pd:show', { detail: { tab: name } }))
  }
  // The retained Windows pane can stop painting on a fragment change,
  // including replaceState. Keep tab and disclosure state in this document.
  const desktop = () => document.documentElement.dataset.tradeloomDesktop === '1'
  function select(tab) {
    show(tab.dataset.pdTab)
    if (!desktop()) history.replaceState(null, '', '#' + tab.dataset.pdTab)
  }
  for (const [index, tab] of tabs.entries()) {
    tab.addEventListener('click', () => select(tab))
    tab.addEventListener('keydown', event => {
      const next = { ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: tabs.length - 1 }[event.key]
      if (!Number.isInteger(next)) return
      event.preventDefault()
      const target = tabs[(next + tabs.length) % tabs.length]
      select(target)
      target.focus()
    })
  }
  function restore(key = location.hash.slice(1), moveFocus = false) {
    const anchor = document.getElementById(key)
    const view = anchor?.closest('[data-pd-view]')
    show(view?.dataset.pdView || tabs.find(tab => tab.dataset.pdTab === key)?.dataset.pdTab ||
         document.querySelector('#sku-panel').dataset.start)
    if (anchor && view) {
      for (let el = anchor; el; el = el.parentElement) if (el.tagName === 'DETAILS') el.open = true
      if (moveFocus) {
        // Continue keyboard navigation at the revealed form, not the old link.
        if (anchor.tabIndex < 0 && !anchor.hasAttribute('tabindex')) anchor.tabIndex = -1
        anchor.focus({ preventScroll: true })
      }
      anchor.scrollIntoView({ block: 'start' })
    }
  }
  window.addEventListener('hashchange', () => restore())
  document.addEventListener('click', event => {
    const link = event.target.closest('a[href^="#"]')
    if (!link || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
        event.shiftKey || event.altKey || link.hasAttribute('download') || link.target) return
    const key = link.hash.slice(1)
    if (desktop() && document.getElementById(key)?.closest('[data-pd-view]')) {
      event.preventDefault()
      restore(key, true)
    } else if (link.hash === location.hash) restore()
  })
  restore()
})()
