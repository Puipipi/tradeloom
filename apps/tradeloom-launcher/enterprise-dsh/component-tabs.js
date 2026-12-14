  // This code runs inside the scene tab controller. No tabs outside the current
  // projected grid are addressable, including panels from a previous login.
  function initialTabs(info, ids) {
    const layout = normalize(undefined, ids)
    // Group only newly projected scenes. Existing splits, closed panels and
    // explicitly saved tab layouts must take precedence over these defaults.
    const primary = {
      center: 'overview', products: 'products-main', customers: 'customers-main',
      'order-production': 'orders-main', deliverables: 'deliverables-main',
      'agent-center': 'workflow-main', runs: 'runs-main', quotations: 'business-main',
      'user-profile': 'business-main',
    }[info.sceneId]
    if (!primary || ids.length < 2) return layout
    try {
      for (const key of ['uiPanelSplitTree:v2', 'uiClosedPanels:v1', 'uiGridTrackWeights:v1']) {
        const data = JSON.parse(window.localStorage.getItem(key))
        if (data?.scenes?.[info.sceneId] || data?.[info.sceneId] !== undefined) return layout
      }
    } catch { return layout }
    if (!ids.includes(primary)) return layout
    const ordered = [primary, 'workflow-plan', 'workflow-runs', ...ids]
    const tabs = [...new Set(ordered)].filter(id => ids.includes(id))
    if (info.sceneId === 'user-profile' && tabs.includes('files') && tabs.includes('preview')) {
      return [{ slot: primary, active: primary, tabs: [primary] },
        { slot: 'files', active: 'files', tabs: tabs.slice(1) }]
    }
    // Product handoffs and workflow execution require a mounted assistant.
    const seat = { products: 'product-chat', 'agent-center': 'workflow-chat' }[info.sceneId]
    if (seat && tabs.includes(seat)) {
      return [{ slot: primary, active: primary, tabs: tabs.filter(id => id !== seat) },
        { slot: seat, active: seat, tabs: [seat] }]
    }
    return [{ slot: primary, active: primary, tabs }]
  }

  function labelOf(panel) {
    return panel.querySelector('.panel-title')?.textContent?.trim() || panel.dataset.panelId
  }

  function showSelected(panel, focus) {
    const bar = bars.get(panel)
    const selected = bar?.querySelector('[aria-selected="true"]')
    if (!selected) return
    if (focus) selected.focus({ preventScroll: true })
    const box = bar.getBoundingClientRect()
    const tab = selected.getBoundingClientRect()
    if (tab.left < box.left) bar.scrollLeft += tab.left - box.left
    else if (tab.right > box.right) bar.scrollLeft += tab.right - box.right
  }

  function activate(panel, companion, focus = false) {
    const info = infoFor(panel)
    if (!info?.panels.includes(panel) || panel.classList.contains('pi-closed')) return false
    const layout = groups(info)
    const group = layout.find(item => item.tabs.includes(panel.dataset.panelId))
    const id = companion || panel.dataset.panelId
    const target = info.panels.find(item => item.dataset.panelId === id)
    if (!group?.tabs.includes(id) || !target || target.classList.contains('pi-closed')) return false
    const current = visible(info, layout).get(group.slot)
    if (companion && current !== panel.dataset.panelId) return false
    if (current === id) return true
    const from = info.panels.find(item => item.dataset.panelId === current)
    const change = () => {
      const before = window.enterprisePanelMotion.tabRect(from)
      group.active = id
      if (!replace(info, layout)) return false
      showSelected(target, focus)
      window.enterprisePanelMotion.switchTab(before, target)
      return true
    }
    if (from?.classList.contains('pi-maximized')) return window.sourcePanelTabs.switchMaximized(from, target, change)
    return from && canMove(from) && canMove(target) && change()
  }

  function moveTab(panel, other) {
    const info = infoFor(panel)
    if (!info?.panels.includes(panel) || !info.panels.includes(other)
        || ![panel, other].every(item => canMove(item) && !item.classList.contains('pi-closed'))) return
    const layout = groups(info)
    const id = other.dataset.panelId
    const source = layout.find(group => group.tabs.includes(id))
    const destination = layout.find(group => group.tabs.includes(panel.dataset.panelId))
    if (!source || !destination || visible(info, layout).get(destination.slot) !== panel.dataset.panelId) return
    if (panel === other) {
      if (source.tabs.length < 2) return
      const free = panelIds(info).filter(slot => !layout.some(group => group.slot === slot))
      if (!free.length) return
      let slot = free.includes(id) ? id : free[0]
      // If the original host leaves its group, keep its old size and put the
      // remaining tabs in their own released space whenever possible.
      if (source.slot === id) {
        source.slot = source.tabs.find(tab => free.includes(tab)) || free[0]
        slot = id
      }
      layout.push({ slot, tabs: [id], active: id })
    } else {
      if (source === destination) return
      destination.tabs.push(id)
      destination.active = id
    }
    const index = source.tabs.indexOf(id)
    source.tabs.splice(index, 1)
    if (source.active === id) source.active = source.tabs[index] || source.tabs.at(-1)
    const next = normalize(layout.filter(group => group.tabs.length), panelIds(info))
    if (next && replace(info, next)) showSelected(other, true)
  }

  function entries(panel) {
    const info = infoFor(panel)
    if (!info) return []
    const group = groups(info).find(item => item.tabs.includes(panel.dataset.panelId))
    if (!group) return []
    const available = info.panels.filter(item => item !== panel && !item.classList.contains('pi-closed'))
    const same = item => group.tabs.includes(item.dataset.panelId)
    const result = [{ label: '当前 · ' + labelOf(panel), disabled: true }]
    for (const item of available) {
      if (same(item)) result.push({
        label: '标签 · ' + labelOf(item), componentAction: () => activate(panel, item.dataset.panelId, true),
      })
      else result.push({ label: (item.classList.contains('pi-tab-inactive') ? '其他标签 · ' : '已展开 · ') + labelOf(item),
        componentAction: () => {
          if (activate(item)) item.querySelector('[aria-selected="true"]')?.focus()
        } })
    }
    if (canMove(panel)) {
      if (available.some(same)) result.push({ label: '拆出当前标签 · ' + labelOf(panel), componentAction: () => moveTab(panel, panel) })
      for (const item of available.filter(item => !same(item) && canMove(item))) {
        result.push({ label: '并入此处 · ' + labelOf(item), componentAction: () => moveTab(panel, item) })
      }
    }
    return result
  }

  document.addEventListener('keydown', event => {
    const tab = event.target.closest?.('[data-component-tab]')
    if (!tab || event.ctrlKey || event.altKey || event.metaKey) return
    const tabs = [...tab.parentElement.querySelectorAll('[data-component-tab]')]
    const index = tabs.indexOf(tab)
    const target = { ArrowLeft: index - 1, ArrowRight: (index + 1) % tabs.length, Home: 0, End: -1 }[event.key]
    if (!Number.isInteger(target)) return
    event.preventDefault()
    event.stopPropagation()
    activate(tab.closest('.panel'), tabs.at(target).dataset.componentTab, true)
  }, true)
