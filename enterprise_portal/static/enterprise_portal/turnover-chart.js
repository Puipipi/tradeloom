'use strict';
(() => {
  const root = document.querySelector('[data-turnover-chart]')
  if (!root) return
  const dialog = root.querySelector('dialog')
  if (typeof dialog.showModal !== 'function') return
  const content = root.querySelector('.turnover-chart__content')
  const bar = root.querySelector('.turnover-chart__bar')
  const toggle = root.querySelector('[data-chart-toggle]')
  const plot = root.querySelector('.turnover-chart__plot')
  const month = root.querySelector('[data-chart-month]')
  let view = null

  // Highlight only existing data points. The server's comparison rings and drilldowns stay intact.
  function highlight() {
    const x = month?.selectedOptions[0]?.dataset.x || plot.dataset.focusX
    for (const dot of plot.querySelectorAll('circle[r="4"]')) {
      const selected = x === dot.getAttribute('cx')
      if (month) dot.toggleAttribute('data-highlight', selected)
      if (selected) {
        const bounds = dot.getBoundingClientRect()
        plot.scrollLeft += bounds.left + bounds.width / 2 - plot.getBoundingClientRect().left - plot.clientWidth / 2
      }
    }
  }
  if (month && month.options.length > 1) {
    month.closest('label').hidden = false
    month.addEventListener('change', highlight)
  }
  if (plot.dataset.focusX || month?.value) highlight()

  function blocked() {
    return !root.isConnected || toggle.closest('[inert],[aria-disabled="true"],:disabled')
  }

  // The shared policy watcher can disable buttons or replace the page during an open dialog.
  const policy = new MutationObserver(() => {
    if (blocked()) restore(false)
  })

  function restore(returnFocus = true) {
    if (!view) return
    const saved = view
    view = null
    policy.disconnect()
    if (dialog.open) dialog.close()
    document.documentElement.classList.remove('turnover-chart-open')
    if (!root.isConnected) return
    root.insertBefore(content, dialog)
    root.style.height = ''
    toggle.setAttribute('aria-expanded', 'false')
    toggle.setAttribute('aria-haspopup', 'dialog')
    plot.scrollLeft = saved.left
    plot.scrollTop = saved.top
    if (month && month.value !== saved.month) highlight()
    if (returnFocus && !blocked()) toggle.focus({preventScroll: true})
    window.scrollTo({left: saved.x, top: saved.y, behavior: 'instant'})
  }

  function expand() {
    if (view || blocked()) return
    const travel = plot.scrollWidth - plot.clientWidth
    view = {
      x: window.scrollX, y: window.scrollY, month: month?.value,
      left: plot.scrollLeft, top: plot.scrollTop,
      pan: travel > 0 ? plot.scrollLeft / travel : null,
    }
    // Keep the same chart, selection and links. Reserve its original place until it returns.
    root.style.height = root.getBoundingClientRect().height + 'px'
    dialog.append(content)
    toggle.setAttribute('aria-expanded', 'true')
    toggle.removeAttribute('aria-haspopup')
    document.documentElement.classList.add('turnover-chart-open')
    try {
      dialog.showModal()
    } catch {
      restore()
      return
    }
    dialog.scrollTop = 0
    // Respect a manual pan even when the selected point is outside the viewport.
    plot.scrollLeft = (view.pan ?? .5) * (plot.scrollWidth - plot.clientWidth)
    plot.scrollTop = view.top
    if (view.pan === null && (plot.dataset.focusX || month?.value)) highlight()
    toggle.focus({preventScroll: true})
    policy.observe(toggle, {attributes: true, attributeFilter: ['inert', 'aria-disabled', 'disabled']})
    policy.observe(document.body, {childList: true})
  }

  toggle.addEventListener('click', () => view ? restore() : expand())
  dialog.addEventListener('keydown', event => {
    if (event.key !== 'Tab' || !view) return
    const stops = [...dialog.querySelectorAll('button, select, [tabindex="0"], a[href]')]
      .filter(node => !node.closest('[hidden],[inert],[aria-disabled="true"],:disabled'))
    const first = stops[0], last = stops[stops.length - 1]
    if (first && event.target === (event.shiftKey ? first : last)) {
      event.preventDefault()
      const next = event.shiftKey ? last : first
      next.focus()
    }
  })
  dialog.addEventListener('cancel', event => {
    event.preventDefault()
    restore()
  })
  // A queued close from the previous cycle must not dismiss a newly expanded chart.
  dialog.addEventListener('close', () => { if (!dialog.open) restore() })
  window.addEventListener('pagehide', () => restore(false))
  bar.hidden = false
})()
