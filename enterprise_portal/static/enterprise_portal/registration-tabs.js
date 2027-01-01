(() => {
  const bar = document.querySelector('.record-switch')
  const form = document.getElementById('record-new')
  const log = document.getElementById('record-log')
  const desktop = () => document.documentElement.dataset.tradeloomDesktop === '1'
  // Owner shortcuts jump to visible sections. Only the registration switch
  // below may hide a section. Keep both forms and their drafts in this page.
  if (!bar) {
    const shortcuts = document.querySelector('.home-page > .filter-actions')
    shortcuts?.addEventListener('click', event => {
      if (!desktop() || event.defaultPrevented || event.button !== 0 || event.ctrlKey ||
          event.altKey || event.shiftKey || event.metaKey) return
      const link = event.target.closest('a[href^="#"]')
      if (!link || !['#record-new', '#record-log', '#owner-quote-entry-title'].includes(link.hash)) return
      const target = document.getElementById(link.hash.slice(1))
      if (!target || target.hidden) return
      event.preventDefault()
      target.tabIndex = -1
      target.focus({ preventScroll: true })
      // Several targets can share the last viewport. Show which one received focus.
      if (document.activeElement === target) {
        const panel = target.closest('section') || target
        link.setAttribute('aria-current', 'location')
        panel.setAttribute('data-overview-current', '')
        target.addEventListener('blur', () => {
          link.removeAttribute('aria-current')
          panel.removeAttribute('data-overview-current')
        }, { once: true })
      }
      target.scrollIntoView({ block: 'start' })
    })
    return
  }
  if (!form || !log) return
  function render(hash = location.hash) {
    const history = hash === '#record-log'
    form.hidden = history
    log.hidden = !history
    for (const link of bar.querySelectorAll('a')) {
      const current = link.hash === (history ? '#record-log' : '#record-new')
      if (current) link.setAttribute('aria-current','page')
      else link.removeAttribute('aria-current')
      link.style.fontWeight = current ? '700' : '400'
    }
  }
  bar.addEventListener('click', event => {
    const link = event.target.closest('a')
    if (!link || !bar.contains(link) || event.defaultPrevented || event.button !== 0 ||
        event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return
    event.preventDefault()
    if (!desktop()) history.replaceState(history.state, '', link.hash)
    render(link.hash)
  })
  window.addEventListener('hashchange', () => render())
  render()
})()
