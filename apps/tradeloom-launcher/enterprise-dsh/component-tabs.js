  // This code runs inside the scene tab controller. No tabs outside the current
  // projected grid are addressable, including panels from a previous login.
  // A failed preference write may not strand the user on a tab. Keep
  // selection only, never a failed drag, split or layout preset.
  const temporaryTabs = new WeakMap()
  function clearTemporaryTabs(info) {
    temporaryTabs.delete(info.panels?.[0])
  }

  const compactErpLayouts = new WeakMap()
  const compactErpSelection = new WeakMap()
  function ownerCenter(info) {
    return info.sceneId === 'center' && info.panels?.some(panel => {
      const seat = panel.__meta?.fixedAssistant
      return panel.dataset.panelId === 'center-chat' && seat?.id === 'center/native-chat'
        && seat.fixed === true && seat.roleId === 'center'
    })
  }
  function centerDefaults(info, layout) {
    // Earlier first renders saved a single stack. Only recognize the exact untouched default.
    if (layout.length !== 1 || !ownerCenter(info)) return layout
    const [group] = layout
    if (group.slot !== 'overview' || group.active !== 'overview'
        || !['overview,files,preview,center-chat', 'overview,center-chat'].includes(group.tabs.join(','))) return layout
    try {
      for (const key of ['uiPanelSplitTree:v2', 'uiClosedPanels:v1', 'uiGridTrackWeights:v1', 'uiSceneLayoutPresets:v1']) {
        const value = JSON.parse(window.localStorage.getItem(key))
        if (value?.scenes?.center !== undefined || value?.center !== undefined) return layout
      }
    } catch { return layout }
    return initialTabs(info, panelIds(info))
  }
  function groups(info) {
    const layout = centerDefaults(info, workflowDefaults(info, storedGroups(info)))
    const overview = ownerCenter(info) && layout.length === 2 && layout[0].slot === 'overview'
      && layout[1].slot === 'center-chat' && layout[1].tabs.join(',') === 'center-chat'
    if (overview || (info.sceneId === 'erpnext' && layout.length === 2
        && layout.some(group => group.tabs.includes('erp-center'))
        && layout.some(group => group.tabs.includes('business-main')))) {
      // The 1/4-width assistant needs room for its title, controls and input.
      // Project tabs only for the current viewport. Never overwrite the wide split.
      const anchor = info.panels[0]
      const width = anchor.closest('#grid')?.clientWidth
      if (width > 0 && width < 1040) {
        const primary = overview ? layout[0] : { slot: 'business-main', active: 'business-main' }
        const tabs = overview ? layout.flatMap(group => group.tabs) : ['business-main', 'erp-center']
        const active = compactErpSelection.get(anchor)
        const compact = [{ slot: primary.slot, tabs, active: tabs.includes(active) ? active : primary.active }]
        compactErpLayouts.set(compact, layout)
        return compact
      }
    }
    const local = temporaryTabs.get(info.panels?.[0])
    if (!local) return layout
    if (local.sceneId !== info.sceneId || local.base !== JSON.stringify(layout)) {
      clearTemporaryTabs(info)
      return layout
    }
    for (const group of layout) {
      const id = local.selected.get(group.slot)
      if (group.tabs.includes(id)) group.active = id
    }
    return layout
  }

  function workflowGroups(ids) {
    // Only group the complete projected set. Never introduce an absent seat.
    return normalize([
      { slot: 'workflow-main', active: 'workflow-main', tabs: ['workflow-main', 'workflow-plan', 'workflow-runs'] },
      ...['files', 'preview', 'workflow-chat'].map(slot => ({ slot, active: slot, tabs: [slot] })),
    ], ids)
  }

  // Both earlier defaults were persisted on first render. Match exact groups,
  // active tabs and order, leaving explicit geometry and saved presets alone.
  function workflowDefaults(info, layout) {
    if (info.sceneId !== 'agent-center' || !Array.isArray(layout) || ![2, 3].includes(layout.length)) return layout
    const expected = layout.length === 2
      ? ['workflow-main,workflow-plan,workflow-runs,files,preview', 'workflow-chat']
      : ['workflow-main,workflow-plan,workflow-runs', 'files,preview', 'workflow-chat']
    if (!layout.every((group, i) => Array.isArray(group?.tabs) && group.slot === group.active &&
        group.slot === group.tabs[0] && JSON.stringify(group.tabs) === JSON.stringify(expected[i].split(',')))) return layout
    try {
      for (const key of ['uiPanelSplitTree:v2', 'uiClosedPanels:v1', 'uiGridTrackWeights:v1', 'uiSceneLayoutPresets:v1']) {
        const data = JSON.parse(window.localStorage.getItem(key))
        if (data?.scenes?.[info.sceneId] !== undefined || data?.[info.sceneId] !== undefined) return layout
      }
    } catch { return layout }
    return workflowGroups(panelIds(info)) ?? layout
  }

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
    if (info.sceneId === 'agent-center') {
      const workflow = workflowGroups(ids)
      if (workflow) return workflow
    }
    const ordered = [primary, 'workflow-plan', 'workflow-runs', ...ids]
    const tabs = [...new Set(ordered)].filter(id => ids.includes(id))
    if (info.sceneId === 'user-profile' && tabs.includes('files') && tabs.includes('preview')) {
      return [{ slot: primary, active: primary, tabs: [primary] },
        { slot: 'files', active: 'files', tabs: tabs.slice(1) }]
    }
    // Product handoffs and workflow execution require a mounted assistant.
    const seat = ownerCenter(info) ? 'center-chat' : { products: 'product-chat', 'agent-center': 'workflow-chat' }[info.sceneId]
    if (seat && tabs.includes(seat)) {
      return [{ slot: primary, active: primary, tabs: tabs.filter(id => id !== seat) },
        { slot: seat, active: seat, tabs: [seat] }]
    }
    return [{ slot: primary, active: primary, tabs }]
  }

  // Re-read once on release, not for every pointermove. The scene can be
  // replaced while the old header is still connected to the document.
  function dragStillCurrent(state) {
    if (document.hidden || !state.button.isConnected || state.button.closest('.panel') !== state.panel) return false
    const fresh = infoFor(state.panel)
    if (!fresh || fresh.sceneId !== state.info.sceneId || fresh.grid !== state.info.grid
        || fresh.signature !== state.info.signature || fresh.panels.length !== state.info.panels.length
        || !fresh.panels.every((panel, index) => panel === state.info.panels[index])) return false
    if (![state.panel, state.component].every(panel => canMove(panel) && !panel.classList.contains('pi-closed'))) return false
    return JSON.stringify(groups(fresh)) === JSON.stringify(state.layout)
  }
  window.addEventListener('pagehide', cancel)
  document.addEventListener('visibilitychange', () => { if (document.hidden) cancel() })

  function labelOf(panel) {
    return panel.querySelector('.panel-title')?.textContent?.trim() || panel.dataset.panelId
  }

  function showSelected(panel, focus) {
    if (panel.isConnected === false) return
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
    if (!group || !target || target.classList.contains('pi-closed')) return false
    const current = visible(info, layout).get(group.slot)
    if (companion && current !== panel.dataset.panelId) return false
    if (!group.tabs.includes(id)) {
      // Dragging Files away can leave Preview behind another tab. Reveal it
      // in its own group without moving either pane or taking keyboard focus.
      return panel.dataset.panelId === 'files' && id === 'preview'
        && canMove(panel) && canMove(target) && activate(target)
    }
    if (current === id) return true
    const from = info.panels.find(item => item.dataset.panelId === current)
    const change = () => {
      const before = window.enterprisePanelMotion.tabRect(from)
      group.active = id
      if (compactErpLayouts.has(layout)) {
        compactErpSelection.set(info.panels[0], id)
        window.dispatchEvent(new CustomEvent('scene-panel-tabs-changed'))
      } else if (!replace(info, layout)) {
        temporaryTabs.set(info.panels[0], {
          sceneId: info.sceneId, base: JSON.stringify(centerDefaults(info, workflowDefaults(info, storedGroups(info)))),
          selected: new Map(layout.map(item => [item.slot, item.active])),
        })
        window.dispatchEvent(new CustomEvent('scene-panel-tabs-changed'))
      }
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
    if (!tab || event.defaultPrevented || event.isComposing || event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return
    const tabs = [...tab.parentElement.querySelectorAll('[data-component-tab]')]
    const index = tabs.indexOf(tab)
    if (index < 0) return
    const target = { ArrowLeft: index - 1, ArrowRight: (index + 1) % tabs.length, Home: 0, End: -1 }[event.key]
    if (!Number.isInteger(target)) return
    event.preventDefault()
    event.stopPropagation()
    activate(tab.closest('.panel'), tabs.at(target).dataset.componentTab, true)
  }, true)
