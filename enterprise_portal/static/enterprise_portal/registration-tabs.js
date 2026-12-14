(() => {
  const bar = document.querySelector('.record-switch')
  const form = document.getElementById('record-new')
  const log = document.getElementById('record-log')
  if (!bar || !form || !log) return
  function render() {
    const history = location.hash === '#record-log'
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
    if (!link || !bar.contains(link)) return
    event.preventDefault()
    history.replaceState(history.state, '', link.hash)
    render()
  })
  window.addEventListener('hashchange', render)
  render()
})()
