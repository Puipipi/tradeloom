// Switch only already-rendered, authorized panels. No reads, form resets or navigation.
(() => {
  const bar = document.querySelector('.erpnext-tabs')
  if (!bar) return
  const tabs = [...bar.querySelectorAll('[role="tab"]')]
  const panels = tabs.map(tab => document.getElementById(tab.getAttribute('aria-controls')))
  if (!tabs.length || panels.some(panel => !panel)) return
  function select(index) {
    tabs.forEach((tab, i) => {
      const active = i === index
      tab.setAttribute('aria-selected', String(active))
      tab.tabIndex = active ? 0 : -1
      panels[i].hidden = !active
    })
  }
  tabs.forEach((tab, index) => {
    panels[index].setAttribute('role', 'tabpanel')
    panels[index].setAttribute('aria-labelledby', tab.id)
    panels[index].tabIndex = 0
    tab.addEventListener('click', () => select(index))
    tab.addEventListener('keydown', event => {
      const target = { ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: tabs.length - 1 }[event.key]
      if (!Number.isInteger(target)) return
      event.preventDefault()
      const next = (target + tabs.length) % tabs.length
      select(next)
      tabs[next].focus()
    })
  })
  select(Math.max(0, panels.findIndex(panel => panel.id === bar.dataset.start)))
  bar.hidden = false
})()
