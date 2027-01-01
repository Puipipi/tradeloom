// TradeLoom chrome. The staged renderer owns scene admission, selection and order.
;(() => {
  'use strict'

  const byId = id => document.getElementById(id)
  const nav = byId('scenario-tabs')
  if (!nav || byId('tl-scene-picker')) return
  const create = (tag, name, text) => {
    const el = document.createElement(tag)
    el.className = name
    if (text != null) el.textContent = text
    return el
  }
  const glyph = d => {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
    svg.setAttribute('viewBox', '0 0 20 20')
    svg.setAttribute('aria-hidden', 'true')
    svg.setAttribute('focusable', 'false')
    const path = document.createElementNS(svg.namespaceURI, 'path')
    path.setAttribute('d', d)
    svg.append(path)
    return svg
  }
  const button = (label, d) => {
    const el = create('button', 'tl-strip-action')
    el.type = 'button'
    el.setAttribute('aria-label', label)
    el.title = label
    el.append(glyph(d))
    return el
  }

  const bar = byId('titlebar')
  const setBarSize = () => {
    const width = bar.clientWidth
    const bucket = width >= 830 ? 'wide' : width >= 540 ? 'regular' : width >= 390 ? 'compact' : 'tiny'
    const tight = width < 312
    if (!width || (bucket === bar.dataset.tlWidth && bar.hasAttribute('data-tl-tight') === tight)) return
    bar.dataset.tlWidth = bucket
    bar.toggleAttribute('data-tl-tight', tight)
    // This event remeasures the original overflow menu (also used by Account).
    window.dispatchEvent(new Event('enterprise-account-presentation'))
  }
  if (bar) {
    setBarSize()
    new ResizeObserver(setBarSize).observe(bar)
    for (const status of [byId('enterprise-workflow-leave'), byId('enterprise-dsh-progress')]) {
      if (!status) continue
      const describe = () => { status.title = status.textContent.trim() }
      new MutationObserver(describe).observe(status, { childList: true, subtree: true, characterData: true })
      describe()
    }
  }

  // The stock overflow budget measures the shortcuts as one fixed-width group.
  // Include the optional publication action in that measurement without changing
  // its ID, business handler, visibility guard or the nested AI group's semantics.
  const publication = byId('enterprise-publication-entry')
  const ai = document.querySelector('#titlebar .titlebar-ai')
  if (publication && ai && publication.parentNode === ai.parentNode) {
    const links = create('div', 'webai-shortcuts tl-shell-links')
    const label = publication.textContent.trim()
    ai.before(links)
    links.append(publication, ai)
    publication.title = label
    publication.setAttribute('aria-label', label)
    publication.replaceChildren(glyph('M6 15H5a4 4 0 0 1-.3-8A5.5 5.5 0 0 1 15.5 8a3.5 3.5 0 0 1-.5 7h-1M10 18V8m-3 3 3-3 3 3'), create('span', '', label))
    let width
    function fitLinks() {
      const next = links.offsetWidth
      if (next === width) return
      width = next
      // Reuse the renderer's own overflow and focus bookkeeping.
      window.dispatchEvent(new Event('enterprise-account-presentation'))
    }
    fitLinks()
    new ResizeObserver(fitLinks).observe(links)
  }

  const pager = create('div', 'tl-strip-pager')
  pager.hidden = true
  const back = button('向左查看场景', 'M12.5 4.5 7 10l5.5 5.5')
  const forward = button('向右查看场景', 'M7.5 4.5 13 10l-5.5 5.5')
  for (const control of [back, forward]) control.setAttribute('aria-controls', nav.id)
  pager.append(back, forward)
  const picker = button('查找场景', 'M14 8.5a5.5 5.5 0 1 1-11 0 5.5 5.5 0 1 1 11 0ZM13 13l4.5 4.5')
  picker.id = 'tl-scene-picker'
  picker.setAttribute('aria-haspopup', 'dialog')
  picker.setAttribute('aria-controls', 'modal-mask')
  picker.setAttribute('aria-expanded', 'false')
  const count = create('span', 'tl-scene-count')
  count.setAttribute('aria-hidden', 'true')
  picker.append(create('span', 'tl-scene-prompt', '场景'), count)
  nav.after(pager, picker)

  const accent = new Map([
    ['center', 'cyan'], ['agent-center', 'purple'], ['customers', 'pink'],
    ['quotations', 'gold'], ['products', 'green'], ['trade-tasks', 'green'],
    ['trade-operations', 'cyan'], ['erpnext', 'cyan'], ['trade-shipping', 'purple'],
    ['runs', 'gold'], ['deliverables', 'green'], ['connections', 'purple']
  ])
  const tabs = () => Array.from(nav.children).filter(el =>
    el.classList.contains('tab') && !el.hidden && el.getAttribute('aria-hidden') !== 'true')
  const nameOf = tab => tab.querySelector('.tab-label')?.textContent.trim() || tab.getAttribute('aria-label') || ''
  const dragging = () => nav.classList.contains('tabs-dragging')
  function reveal(tab) {
    if (!tab || dragging() || !nav.clientWidth) return
    const strip = nav.getBoundingClientRect()
    const target = tab.getBoundingClientRect()
    if (target.left < strip.left) nav.scrollLeft += target.left - strip.left
    else if (target.right > strip.right) nav.scrollLeft += target.right - strip.right
  }
  function syncArrows() {
    back.setAttribute('aria-disabled', String(nav.scrollLeft < 1))
    forward.setAttribute('aria-disabled', String(nav.scrollWidth - nav.clientWidth - nav.scrollLeft < 1))
  }
  function measure() {
    if (dragging() || !nav.clientWidth) return
    const full = nav.clientWidth + (pager.hidden ? 0 : pager.offsetWidth)
    // Measure the folded row, independent of transient pointer expansion.
    // The open tab and icon-only widths are computed by the existing renderer.
    const list = tabs()
    const gap = parseFloat(getComputedStyle(nav).columnGap) || 0
    const required = list.reduce((sum, tab) => {
      const active = tab.classList.contains('active')
      const pixels = parseFloat(tab.style.getPropertyValue(active ? '--tab-w' : '--tab-cw'))
      return sum + Math.min(pixels || tab.offsetWidth, 230, full)
    }, gap * Math.max(0, list.length - 1))
    const hidden = required <= full
    if (hidden && pager.contains(document.activeElement)) picker.focus({ preventScroll: true })
    pager.hidden = hidden
    reveal(nav.querySelector('.tab:focus-visible') || nav.querySelector('.tab.active'))
    syncArrows()
  }
  let pending = false
  function schedule() {
    if (pending) return
    pending = true
    requestAnimationFrame(() => { pending = false; measure() })
  }
  new ResizeObserver(schedule).observe(nav)
  document.fonts?.ready.then(schedule)
  nav.addEventListener('scroll', syncArrows, { passive: true })
  nav.addEventListener('transitionend', event => {
    if (event.propertyName === 'width' && !dragging()) {
      if (event.target.matches('.tab:focus-visible, .tab.active')) reveal(event.target)
      syncArrows()
    }
  })
  for (const [control, step] of [[back, -1], [forward, 1]]) {
    control.addEventListener('click', () => {
      if (dragging() || control.getAttribute('aria-disabled') === 'true') return
      nav.scrollLeft += step * Math.max(1, Math.round(nav.clientWidth * 0.8))
      syncArrows()
    })
  }
  // One Tab stop for the entire strip. Arrow keys move focus without mounting a scene.
  function setTabStop(list, focused) {
    const eligible = tab => tab && list.includes(tab) && !tab.disabled
    const target = eligible(focused) ? focused
      : list.find(tab => !tab.disabled && tab.classList.contains('active')) || list.find(tab => !tab.disabled)
    for (const tab of list) {
      const index = tab === target ? 0 : -1
      if (tab.tabIndex !== index) tab.tabIndex = index
    }
  }
  nav.addEventListener('focusin', event => {
    const tab = event.target.closest('.tab')
    setTabStop(tabs(), tab)
    reveal(tab)
  })
  nav.addEventListener('focusout', event => {
    if (!nav.contains(event.relatedTarget)) setTabStop(tabs())
  })
  nav.addEventListener('keydown', event => {
    if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.metaKey || event.shiftKey || dragging()) return
    const tab = event.target.closest('.tab')
    if (!tab) return
    if (event.altKey) {
      const detach = tab.querySelector('.tab-detach')
      if (event.key === 'Enter' && detach && !tab.disabled) {
        event.preventDefault()
        if (!event.repeat) detach.click()
      }
      return
    }
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
    const list = tabs().filter(item => !item.disabled)
    const index = list.indexOf(tab)
    if (index < 0) return
    event.preventDefault()
    const target = event.key === 'Home' ? list[0] : event.key === 'End' ? list.at(-1)
      : list[(index + (event.key === 'ArrowRight' ? 1 : -1) + list.length) % list.length]
    target.focus({ preventScroll: true })
    reveal(target)
  })

  // Use the real mask so native panes, too, yield while search is open.
  // Only the original tab can request a switch. Pending edits still get a veto.
  let refreshDialog
  function search() {
    const mask = byId('modal-mask')
    if (dragging() || !mask || getComputedStyle(mask).display !== 'none' || !tabs().length) return
    const container = create('div', 'tl-scene-search')
    const input = create('input', 'tl-scene-filter')
    input.type = 'search'
    input.placeholder = '输入场景名称'
    input.autocomplete = 'off'
    input.setAttribute('aria-label', '按名称查找场景')
    const summary = create('div', 'tl-search-summary')
    summary.setAttribute('role', 'status')
    const results = create('div', 'tl-scene-results')
    container.append(input, summary, results)
    window.openModal('查找场景', body => body.append(container))
    const dialog = container.closest('.modal')
    const close = byId('modal-close')
    const original = ['role', 'aria-modal', 'aria-labelledby'].map(key => [key, dialog.getAttribute(key)])
    dialog.setAttribute('role', 'dialog')
    dialog.setAttribute('aria-modal', 'true')
    dialog.setAttribute('aria-labelledby', 'modal-title')
    picker.setAttribute('aria-expanded', 'true')
    const clean = () => {
      observer.disconnect()
      refreshDialog = null
      picker.setAttribute('aria-expanded', 'false')
      dialog.removeEventListener('keydown', onKey)
      if (!byId('modal-body').childElementCount) {
        for (const [key, value] of original) {
          if (value == null) dialog.removeAttribute(key)
          else dialog.setAttribute(key, value)
        }
        if (document.activeElement === document.body || dialog.contains(document.activeElement)) picker.focus({ preventScroll: true })
      }
    }
    const observer = new MutationObserver(() => {
      if (!container.isConnected || mask.style.display === 'none') clean()
    })
    observer.observe(byId('modal-body'), { childList: true })
    observer.observe(mask, { attributes: true, attributeFilter: ['style'] })
    const focusResult = item => {
      item?.focus({ preventScroll: true })
      item?.scrollIntoView({ block: 'nearest' })
    }
    function onKey(event) {
      if (event.isComposing || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return
      const items = [...results.querySelectorAll('button:enabled')]
      const index = items.indexOf(event.target)
      const key = event.key
      if (key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        window.closeModal()
      } else if (key === 'Tab') {
        event.preventDefault()
        const order = [close, input, ...items]
        order[(order.indexOf(event.target) + (event.shiftKey ? -1 : 1) + order.length) % order.length].focus()
      } else if (event.target === input || index >= 0) {
        if (key === 'Enter' && event.target === input) {
          event.preventDefault()
          items[0]?.click()
        } else if (key === 'ArrowUp' || key === 'ArrowDown') {
          event.preventDefault()
          if (key === 'ArrowUp' && index === 0) input.focus()
          else focusResult(key === 'ArrowUp' ? items[index < 0 ? items.length - 1 : index - 1] : items[Math.min(index + 1, items.length - 1)])
        } else if (index >= 0 && (key === 'Home' || key === 'End')) {
          event.preventDefault()
          focusResult(key === 'Home' ? items[0] : items.at(-1))
        }
      }
    }
    dialog.addEventListener('keydown', onKey)
    function render() {
      if (!container.isConnected) return
      const oldFocus = results.contains(document.activeElement) ? document.activeElement.dataset.id : null
      const query = input.value.trim().toLocaleLowerCase()
      const all = tabs()
      const matches = all.filter(tab => nameOf(tab).toLocaleLowerCase().includes(query))
      summary.textContent = matches.length ? '显示 ' + matches.length + ' / ' + all.length + ' 个场景' : '没有匹配的场景，请换个名称'
      const fragment = document.createDocumentFragment()
      let restore
      for (const tab of matches) {
        const item = create('button', 'tl-scene-result')
        item.type = 'button'
        item.dataset.id = tab.dataset.scId
        item.disabled = tab.disabled
        const icon = tab.querySelector('.tab-ico svg')
        if (icon) item.append(icon.cloneNode(true))
        item.append(create('span', 'tl-result-name', nameOf(tab)))
        if (tab.classList.contains('active')) {
          item.setAttribute('aria-current', 'page')
          item.append(create('span', 'tl-result-current', '当前场景'))
        }
        if (item.dataset.id === oldFocus && !item.disabled) restore = item
        item.addEventListener('click', () => {
          if (!item.isConnected || !tabs().includes(tab) || tab.disabled || dragging()) return
          window.closeModal()
          clean()
          tab.focus({ preventScroll: true })
          reveal(tab)
          tab.click()
        })
        fragment.append(item)
      }
      results.replaceChildren(fragment)
      if (oldFocus != null) (restore || input).focus({ preventScroll: true })
      else results.scrollTop = 0
    }
    input.addEventListener('input', render)
    refreshDialog = render
    render()
    input.focus({ preventScroll: true })
  }

  picker.addEventListener('click', search)
  function syncTabs() {
    if (dragging()) return
    const list = tabs()
    setTabStop(list, document.activeElement)
    picker.disabled = !list.length
    picker.setAttribute('aria-label', '查找场景，共 ' + list.length + ' 个')
    count.textContent = String(list.length)
    for (const tab of list) {
      const name = nameOf(tab)
      const detach = tab.querySelector('.tab-detach')
      tab.dataset.tlAccent = accent.get(tab.dataset.scId) || 'blue'
      tab.title = name + (detach ? ' · Alt+Enter 在新窗口打开' : '')
      if (detach) tab.setAttribute('aria-keyshortcuts', 'Alt+Enter')
      if (tab.classList.contains('active')) tab.setAttribute('aria-current', 'page')
      else tab.removeAttribute('aria-current')
    }
    refreshDialog?.()
    schedule()
  }
  new MutationObserver(records => {
    // Ignore hover-only fold/unfold mutations, and never disturb a live drag.
    if (records.some(r => r.attributeName !== 'class' || r.target === nav ||
      (r.oldValue || '').split(/\s+/).includes('active') !== r.target.classList.contains('active'))) syncTabs()
  }).observe(nav, { subtree: true, childList: true, characterData: true, attributes: true,
    attributeOldValue: true, attributeFilter: ['class', 'hidden', 'disabled', 'aria-hidden'] })
  syncTabs()
})()
