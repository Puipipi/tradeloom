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
  function select(tab) {
    show(tab.dataset.pdTab)
    history.replaceState(null, '', '#' + tab.dataset.pdTab)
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
  function restore() {
    const key = location.hash.slice(1)
    const anchor = document.getElementById(key)
    const view = anchor?.closest('[data-pd-view]')
    show(view?.dataset.pdView || tabs.find(tab => tab.dataset.pdTab === key)?.dataset.pdTab ||
         document.querySelector('#sku-panel').dataset.start)
    if (anchor && view) {
      for (let el = anchor; el; el = el.parentElement) if (el.tagName === 'DETAILS') el.open = true
      anchor.scrollIntoView({ block: 'start' })
    }
  }
  window.addEventListener('hashchange', restore)
  document.addEventListener('click', event => {
    const link = event.target.closest('a[href^="#"]')
    if (link && link.hash === location.hash) restore()
  })
  restore()
})()
