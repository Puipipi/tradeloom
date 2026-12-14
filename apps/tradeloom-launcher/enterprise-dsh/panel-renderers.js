const enterpriseOverlayIds = ['modal-mask', 'ui-sidebar-backdrop', 'toolbar-overflow-menu']
let nextEnterpriseSurfaceGeneration = 0

function enterpriseOverlayVisible(element) {
  return element && !element.hidden && getComputedStyle(element).display !== 'none'
}

function enterpriseSurfaceBounds(viewport, content) {
  if (!enterpriseOverlayVisible(viewport) || viewport.classList.contains('pi-closed')
      || viewport.classList.contains('pi-tab-inactive')) return null
  if (enterpriseOverlayIds.some(id => enterpriseOverlayVisible(document.getElementById(id)))
      || document.body.classList.contains('titlebar-overflow-open')) return null

  const rect = content.getBoundingClientRect()
  const menus = document.querySelectorAll('body > .theme-menu, .pi-menu')
  for (const menu of menus) {
    if (!enterpriseOverlayVisible(menu)) continue
    const overlay = menu.getBoundingClientRect()
    if (overlay.right > rect.left && overlay.left < rect.right
        && overlay.bottom > rect.top && overlay.top < rect.bottom) return null
  }

  const expanded = [...document.querySelectorAll('#grid .panel-expanded, #grid .pi-maximized')]
    .filter(enterpriseOverlayVisible)
    .sort((a, b) => (Number.parseFloat(getComputedStyle(b).zIndex) || 0)
      - (Number.parseFloat(getComputedStyle(a).zIndex) || 0))[0]
  if (expanded && expanded !== viewport) {
    if (expanded.classList.contains('pi-maximized')) return null
    const overlay = expanded.getBoundingClientRect()
    if (overlay.right > rect.left && overlay.left < rect.right) return null
  }
  return rect.width > 0 && rect.height > 0 ? [rect.left, rect.top, rect.right, rect.bottom] : null
}

function addWorkflowPlacementControl(enterprise, viewport, status) {
  const button = el('button', 'icon-control')
  button.type = 'button'
  let detached = false
  let updateCount = 0
  let disposed = false
  const update = value => {
    if (typeof value !== 'boolean' || disposed) return
    updateCount++
    detached = value
    button.textContent = detached ? '↙' : '↗'
    button.title = detached ? '收回工作台' : '独立窗口'
    button.setAttribute('aria-label', button.title)
    status.textContent = detached ? '工作流画布已在独立窗口打开。' : ''
  }
  const removeListener = enterprise.onWorkflowPlacement(update)
  void enterprise.workflowPlacement('status').then(value => {
    if (updateCount === 0) update(value)
  }).catch(() => {})
  button.addEventListener('click', async event => {
    event.preventDefault()
    event.stopPropagation()
    const requestingReturn = detached
    const failure = requestingReturn ? '暂时无法收回工作流画布。' : '暂时无法打开工作流画布独立窗口。'
    button.disabled = true
    const previousCount = updateCount
    try {
      const value = await enterprise.workflowPlacement(requestingReturn ? 'return' : 'open')
      if (value === null) status.textContent = failure
      else if (updateCount === previousCount) update(value)
    } catch {
      status.textContent = failure
    } finally {
      button.disabled = false
    }
  })
  button.textContent = '↗'
  button.title = '独立窗口'
  button.setAttribute('aria-label', button.title)
  viewport.querySelector('.panel-controls').append(button)
  return () => {
    disposed = true
    removeListener()
    button.remove()
  }
}

function addAssistantPlacementControl(enterprise, id, viewport, status) {
  const button = el('button', 'icon-control')
  button.type = 'button'
  let placement
  let revision = 0
  let disposed = false
  function update(value) {
    if (disposed) return
    revision++
    placement = value
    const detached = value === 'popped-out'
    button.disabled = value === 'unavailable'
    button.textContent = detached ? '↙' : '↗'
    button.title = detached ? '收回工作台' : value === 'owned-elsewhere' ? '切换到助手独立窗口' : '独立窗口'
    button.setAttribute('aria-label', button.title)
    if (value === 'docked') status.textContent = ''
    if (detached) status.textContent = '助手已在独立窗口打开。'
    if (value === 'owned-elsewhere') status.textContent = '此助手会话已在独立窗口打开。'
  }
  update('unavailable')
  const removeListener = enterprise.onAssistantPlacement((surfaceId, value) => {
    if (surfaceId === id) update(value)
  })
  const startup = revision
  void enterprise.assistantPlacement(id, 'status').then(value => {
    if (revision === startup) update(value)
  }).catch(() => {})
  button.addEventListener('click', async event => {
    event.preventDefault()
    event.stopPropagation()
    const action = placement === 'popped-out' ? 'return' : 'open'
    const request = revision
    const showFailure = () => {
      if (!disposed && revision === request) {
        status.textContent = action === 'return' ? '暂时无法收回助手。' : '暂时无法打开助手独立窗口。'
        button.disabled = false
      }
    }
    button.disabled = true
    try {
      const value = await enterprise.assistantPlacement(id, action)
      if (value && revision === request) update(value)
      else if (!value) showFailure()
    } catch { showFailure() }
  })
  viewport.querySelector('.panel-controls').append(button)
  const dispose = () => {
    disposed = true
    removeListener()
    button.remove()
  }
  dispose.refresh = () => {
    const request = revision
    void enterprise.assistantPlacement(id, 'refresh').then(value => {
      if (!disposed && revision === request && value) update(value)
    }).catch(() => {})
  }
  return dispose
}

function addDatabaseBackup(enterprise, content) {
  const box = el('section', 'enterprise-backup')
  const button = el('button', 'tb-btn', '立即备份数据库')
  button.type = 'button'
  button.disabled = true
  const verifyButton = el('button', 'tb-btn', '验证备份可恢复')
  verifyButton.type = 'button'
  verifyButton.disabled = true
  const status = el('p', '', '正在检查备份状态…')
  status.setAttribute('role', 'status')
  const directory = el('p', '')
  directory.style.userSelect = 'text'
  const latest = el('p', '')
  box.append(el('p', '', '备份包括数据库中的账号、用户组和业务记录。完整恢复需另行操作，并准备业务附件、服务配置和发信凭据。'),
    button, verifyButton, status, directory, latest)
  content.append(box)
  let permitted = false
  let verifiable = false
  const messages = {
    busy: '此安装正在备份或验证备份，请稍后再试。',
    unverified: '最近备份缺少本机签名或完整性检查失败，请创建新备份后再验证。',
    cleanup: '未确认临时数据库已停止。请检查服务端状态后再验证。',
  }
  async function request(action) {
    button.disabled = true
    verifyButton.disabled = true
    const failed = action === 'verify'
      ? '恢复验证失败，请检查本机服务和可用磁盘空间后重试。'
      : '数据库备份操作失败，请确认本机服务状态后重试。'
    if (action === 'verify') status.textContent = '正在将最近备份还原到临时数据库，服务仍可使用…'
    if (action === 'start') status.textContent = '正在备份数据库，服务仍可使用…'
    try {
      const result = await enterprise.databaseBackup(action)
      if (!result?.ok) {
        if (result?.code === 'denied') {
          box.remove()
          return
        }
        if (result?.code === 'unverified') verifiable = false
        status.textContent = messages[result?.code] || failed
        return
      }
      permitted = true
      verifiable = result.latest?.verifiable === true
      status.textContent = action === 'verify' ? '恢复验证通过。临时数据库中的公司标识一致，关键表可读取。'
        : action === 'start' ? '数据库备份已完成。' : '数据库备份已就绪。'
      directory.textContent = '保存位置 ' + result.directory
      const archive = result.latest
      latest.textContent = archive
        ? '最近备份 ' + new Date(archive.createdAt).toLocaleString()
          + ' · ' + archive.bytes.toLocaleString() + ' 字节 · ' + archive.name
          + (verifiable ? '' : ' · 请创建新备份以验证恢复。')
        : '暂无备份记录。'
    } catch {
      status.textContent = failed
    } finally {
      button.textContent = permitted ? '立即备份数据库' : '重新检查备份状态'
      button.disabled = false
      verifyButton.disabled = !verifiable
    }
  }
  button.addEventListener('click', () => { void request(permitted ? 'start' : 'status') })
  verifyButton.addEventListener('click', () => { void request('verify') })
  // The active-scene IPC is sent before this frame's status request.
  requestAnimationFrame(() => { if (box.isConnected) void request('status') })
}

window.enterprisePanelRenderers = {
  'enterprise-unavailable'(panel, content) {
    const message = panel.type === 'chat' ? '企业工作区尚未接入此场景助手。' : '企业工作区尚未接入此面板。'
    content.append(el('p', 'reserved-copy', message))
    return () => content.replaceChildren()
  },
  'enterprise-surface'(panel, content) {
    const enterprise = window.enterpriseWorkbench
    const generation = ++nextEnterpriseSurfaceGeneration
    const assistantLoading = '正在加载助手…'
    const assistantUnavailable = '助手暂不可用。请刷新面板。'
    const status = el('p', 'reserved-copy', panel.hostPanelId === 'preview'
      ? '从已登记的交付版本选择「安全预览」。'
      : panel.assistantPopout ? assistantLoading : '正在打开企业工作区…')
    let surface = content
    if (panel.databaseBackup) {
      addDatabaseBackup(enterprise, content)
      surface = el('div', 'enterprise-backup-content')
      content.append(surface)
    }
    surface.append(status)
    const viewport = content.parentElement
    const removeWorkflowControl = panel.workflowPopout
      ? addWorkflowPlacementControl(enterprise, viewport, status) : undefined
    const removeAssistantControl = panel.assistantPopout
      ? addAssistantPlacementControl(enterprise, panel.surfaceId, viewport, status) : undefined
    let frame
    let previous
    let unavailable = false
    const place = () => {
      frame = undefined
      if (!content.isConnected || unavailable) return
      const bounds = enterpriseSurfaceBounds(viewport, surface)
      const tabbed = viewport.classList.contains('pi-tab-inactive') && !viewport.classList.contains('pi-closed')
      const key = JSON.stringify([bounds, tabbed])
      if (key === previous) return
      previous = key
      enterprise.placePanel(panel.surfaceId, bounds, generation, tabbed)
    }
    const schedule = () => { frame ??= requestAnimationFrame(place) }
    const resize = new ResizeObserver(schedule)
    resize.observe(surface)
    const changes = new MutationObserver(schedule)
    const grid = viewport.closest('#grid')
    const attributes = { attributeFilter: ['class', 'style', 'hidden'] }
    changes.observe(viewport, attributes)
    if (grid) changes.observe(grid, { ...attributes, childList: true, subtree: true })
    // Panel and theme menus are inserted directly into the body.
    changes.observe(document.body, { ...attributes, childList: true })
    for (const id of enterpriseOverlayIds) {
      const overlay = document.getElementById(id)
      if (overlay) changes.observe(overlay, attributes)
    }
    const suppressPendingCopy = !panel.assistantPopout && !panel.workflowPopout
      && panel.type !== 'canvas' && panel.hostPanelId !== 'preview'
    const removeReadyListener = suppressPendingCopy ? enterprise.onPanelReady((id, readyGeneration) => {
      if (id === panel.surfaceId && readyGeneration === generation && content.isConnected) status.hidden = true
    }) : undefined
    const removeFocus = enterprise.onAccessTab?.((id, version) => {
      if (id === panel.surfaceId && version === generation && content.isConnected && !unavailable)
        window.sourcePanelTabs?.activate?.(viewport)
    })
    const removeFailureListener = enterprise.onPanelUnavailable((id, failedGeneration) => {
      if (id !== panel.surfaceId || failedGeneration !== generation) return
      unavailable = true
      status.hidden = false
      status.textContent = panel.assistantPopout ? assistantUnavailable : '企业工作区暂不可用。请刷新面板。'
      if (panel.surfaceId.startsWith('trade-')) {
        status.textContent = '单据页面未能加载。请重新打开场景，先核对单据是否已保存，避免重复提交。'
      }
    })
    window.addEventListener('resize', schedule)
    document.addEventListener('scroll', schedule, true)
    grid?.addEventListener('transitionend', schedule)
    schedule()
    const dispose = reason => {
      cancelAnimationFrame(frame)
      resize.disconnect()
      changes.disconnect()
      removeFocus?.()
      removeReadyListener?.()
      removeFailureListener()
      removeWorkflowControl?.()
      removeAssistantControl?.()
      window.removeEventListener('resize', schedule)
      document.removeEventListener('scroll', schedule, true)
      grid?.removeEventListener('transitionend', schedule)
      enterprise.removePanel(panel.surfaceId, reason, generation)
      content.replaceChildren()
    }
    if (panel.type === 'canvas' || panel.assistantPopout) {
      dispose.refresh = () => {
        if (unavailable) {
          unavailable = false
          previous = undefined
          status.hidden = false
          status.textContent = panel.assistantPopout ? assistantLoading : '正在打开企业工作区…'
          schedule()
        } else if (panel.type === 'canvas') {
          void enterprise.refreshWorkflowPanel().catch(() => {})
        } else {
          removeAssistantControl?.refresh()
        }
      }
    }
    return dispose
  },
}
