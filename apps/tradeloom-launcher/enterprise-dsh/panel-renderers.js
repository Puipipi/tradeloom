const enterpriseOverlayIds = ['modal-mask', 'ui-sidebar-backdrop']
let nextEnterpriseSurfaceGeneration = 0

function enterpriseOverlayVisible(element) {
  return element && !element.hidden && getComputedStyle(element).display !== 'none'
}

function enterprisePanelLevel(panel) {
  if (!panel || panel.hidden || panel.classList.contains('pi-closed')
      || panel.classList.contains('pi-tab-inactive')) return null
  const style = getComputedStyle(panel)
  if (style.display === 'none' || style.visibility === 'hidden' || style.visibility === 'collapse') return null
  return Number.parseFloat(style.zIndex) || 0
}

function enterpriseSurfaceBounds(viewport, content, schedule) {
  const level = enterprisePanelLevel(viewport)
  if (level === null) return null
  if (enterpriseOverlayIds.some(id => enterpriseOverlayVisible(document.getElementById(id)))) return null

  const rect = content.getBoundingClientRect()
  const overlaps = overlay => overlay.right > rect.left && overlay.left < rect.right
    && overlay.bottom > rect.top && overlay.top < rect.bottom
  for (const selector of ['body > .theme-menu, .pi-menu', '.titlebar-overflow-menu']) {
    for (const menu of document.querySelectorAll(selector)) {
      if (enterpriseOverlayVisible(menu) && overlaps(menu.getBoundingClientRect())) return null
    }
  }

  // Different columns can be extended independently. Later siblings win equal z levels.
  const layers = [...document.querySelectorAll('#grid .panel-expanded, #grid .pi-maximized')]
  const self = layers.indexOf(viewport)
  for (const [index, panel] of layers.entries()) {
    if (panel === viewport) continue
    const other = enterprisePanelLevel(panel)
    if (other === null || other < level || (other === level && index < self)) continue
    if (panel.classList.contains('pi-maximized')) return null
    // A shell-only panel moves without resizing the underlying native content.
    if (schedule && panel.getAnimations?.().some(animation => animation.playState === 'running'
        && ['top', 'left', 'width', 'height', 'transform'].includes(animation.transitionProperty))) schedule()
    const box = panel.getBoundingClientRect()
    if (box.right > box.left && box.bottom > box.top && overlaps(box)) return null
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
    const returning = detached && !value
    detached = value
    button.textContent = detached ? '↙' : '↗'
    button.title = detached ? '收回工作台' : '独立窗口'
    button.setAttribute('aria-label', button.title)
    // The initial docked placement can resolve long before the page loads.
    if (detached) {
      status.hidden = false
      status.textContent = '工作流画布已在独立窗口打开。'
    } else if (returning) status.hidden = true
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
      if (value === null) {
        status.hidden = false
        status.textContent = failure
      } else if (updateCount === previousCount) update(value)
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
    const otherWindow = value === 'in-main-window' ? '主窗口' : value === 'in-scene-window' ? '独立场景窗口' : null
    button.disabled = value === 'unavailable' || value === 'scheduled-wait' || value === 'reconnecting' || Boolean(otherWindow)
    button.textContent = detached ? '↙' : '↗'
    button.title = detached ? '收回工作台' : value === 'owned-elsewhere' ? '切换到助手独立窗口' : '独立窗口'
    button.setAttribute('aria-label', button.title)
    if (otherWindow) status.textContent = '此助手正在' + otherWindow + '中使用。请在那里继续对话，或关闭那里的助手面板，这里会自动连接。'
    if (value === 'reconnecting') status.textContent = '正在重新连接助手…'
    if (value === 'docked') status.textContent = ''
    if (value === 'scheduled-wait') status.textContent = '定时任务暂时占用此助手会话，稍后会自动重试连接。'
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

// Window-local only. Never put headers in chat, browser storage or tool input.
const mountDotMail = (() => {
  const events = new Map()
  let update
  window.enterpriseWorkbench?.onDotMail?.((id, text) => {
    if (typeof id !== 'string' || !/^[0-9a-f]{32}$/.test(id) || events.has(id)
        || typeof text !== 'string' || !text.trim() || text.length > 2000) return
    events.set(id, text)
    if (events.size > 20) events.delete(events.keys().next().value)
    update?.()
  })
  return content => {
    const log = el('section')
    log.setAttribute('role', 'log')
    log.setAttribute('aria-label', 'Dot 来信提醒')
    log.setAttribute('aria-live', 'polite')
    log.style.cssText = 'flex:none;max-height:40%;overflow:auto;overflow-wrap:anywhere'
    const cards = new Map()
    const render = () => {
      let returnFocus
      for (const [id, card] of cards) {
        if (events.get(id)) continue
        if (card.contains(document.activeElement)) {
          const adjacent = card.nextElementSibling || card.previousElementSibling
          returnFocus = adjacent?.querySelector('button') || content
        }
        card.remove()
        cards.delete(id)
      }
      for (const [id, text] of events) {
        if (!text || cards.has(id)) continue
        const card = el('article')
        card.style.cssText = 'padding:8px 12px;border-bottom:1px solid var(--border);line-height:1.5'
        const close = el('button', 'tb-btn', '知道了')
        close.type = 'button'
        close.style.cssText = 'float:right;width:auto;height:auto;margin-left:8px;padding:3px 8px'
        close.addEventListener('click', () => {
          if (update !== render || !log.isConnected || cards.get(id) !== card) return
          if (events.has(id)) events.set(id, null)
          render()
        })
        const body = el('div')
        body.style.cssText = 'unicode-bidi:plaintext;user-select:text'
        body.textContent = text
        const scope = el('small', '', '本机邮件头提示，未提供会话或执行结果。请到「自动化与来信」核对通知状态。')
        card.append(close, el('strong', '', 'Dot · 关注的来信'), body, scope)
        cards.set(id, card)
        log.prepend(card)
        log.scrollTop = 0
      }
      log.hidden = cards.size === 0
      if (returnFocus?.isConnected) {
        if (returnFocus === content && !content.hasAttribute('tabindex')) content.tabIndex = -1
        returnFocus.focus()
      }
    }
    content.append(log)
    update = render
    render()
    return () => { if (update === render) update = undefined }
  }
})()

function addDatabaseBackup(enterprise, content) {
  const box = el('section', 'enterprise-backup')
  const button = el('button', 'tb-btn', '立即备份数据库')
  button.type = 'button'
  button.disabled = true
  const verifyButton = el('button', 'tb-btn', '验证数据库恢复')
  verifyButton.type = 'button'
  verifyButton.disabled = true
  const offlineButton = el('button', 'tb-btn', '校验离线副本并试恢复')
  offlineButton.type = 'button'
  offlineButton.disabled = true
  offlineButton.hidden = true
  const status = el('p', '', '正在检查备份状态…')
  status.setAttribute('role', 'status')
  const directory = el('p', '')
  directory.style.userSelect = 'text'
  const latest = el('p', '')
  latest.style.userSelect = 'text'
  const history = el('p', '')
  const guide = el('details', '')
  guide.append(
    el('summary', '', '如何核对离线副本，另存工作簿原件、任务图片和交付文件'),
    el('p', '', '在下方保存位置新建 offline 子目录，将从备份介质取回的同名 .dump 和 .hmac 放入其中，再点“校验离线副本并试恢复”。保留原件和 .evidence 记录，不要覆盖。'),
    el('p', '', '按任务编号与另一台机器核对。本机不发送文件，不能确认对方已接收或能恢复。重试校验无需重新备份。'),
    el('p', '', '请先暂停业务录入、上传和文件生成，再备份数据库，并将以下目录完整复制到另一处受控位置。'),
    el('p', '', '从下方保存位置向上两级就是数据目录。以下为默认路径，自定义目录请按实际位置复制。'),
    el('p', '', '工作簿原件在 private/intake（含隐藏文件）'),
    el('p', '', '任务图片在 app/data/runtime/uploads'),
    el('p', '', '交付文件在 app/data/runtime/artifacts（含历史版本）'),
    el('p', '', '请成对保留同一份备份的 .dump 和 .hmac 文件，不要改名。换机前还需核对服务配置和发信凭据。'))
  box.append(el('p', '', '这里只备份数据库中的账号、用户组和业务记录。附件请另存，换机前请核对服务配置和发信凭据。'), guide,
    button, verifyButton, offlineButton, status, directory, latest, history)
  content.append(box)
  let permitted = false
  let verifiable = false
  let jobId
  let record
  function showHistory(archive) {
    record = archive
    const last = seconds => seconds ? new Date(seconds * 1000).toLocaleString() : '无记录'
    history.style.userSelect = 'text'
    history.textContent = !jobId ? '' : archive.invalidEvidence ? '任务记录校验失败，请保留原件并重新备份。'
      : '任务编号 ' + jobId + (archive.creationRecorded ? ' · 本机创建已记录' : ' · 无创建记录')
        + '。上次通过时间（本机） · 原件试恢复 ' + last(archive.localAt)
        + ' · 离线副本文件校验 ' + last(archive.offlineCheckedAt) + ' · 副本试恢复 ' + last(archive.offlineAt)
        + '。本机未自动发送，异机收件和恢复均未确认。'
  }
  const messages = {
    busy: '此安装正在备份或验证备份，请稍后再试。',
    unverified: '最近备份缺少本机签名或完整性检查失败，请创建新备份后再验证。',
    cleanup: '未确认临时数据库已停止。请检查服务端状态后再验证。',
    changed: '最近备份已变更或副本被替换，未记录此次验证。请重新检查备份状态。',
    'missing-copy': '未找到同号离线副本。请将同名 .dump 和 .hmac 放入保存位置下的 offline 目录后重试。',
    'bad-copy': '离线副本校验失败。请核对任务编号并重新取回文件，原件和上次验证记录已保留。',
  }
  async function request(action, copy = 'local') {
    button.disabled = true
    verifyButton.disabled = true
    offlineButton.disabled = true
    const failed = action === 'verify'
      ? '恢复验证失败，请检查本机服务和可用磁盘空间后重试。'
      : '数据库备份操作失败，请确认本机服务状态后重试。'
    if (action === 'verify') status.textContent = copy === 'offline'
      ? '正在核对离线副本并还原到本机临时数据库…' : '正在将最近备份还原到临时数据库，服务仍可使用…'
    if (action === 'start') status.textContent = '正在备份数据库，服务仍可使用…'
    try {
      const pinned = action === 'verify' && jobId
      const result = await enterprise.databaseBackup(pinned ? { jobId, copy } : action)
      if (!result?.ok) {
        if (result?.code === 'denied') {
          box.remove()
          return
        }
        if (result?.code === 'unverified') verifiable = false
        if (result?.code === 'copy-only' && pinned && copy === 'offline' && result.jobId === jobId && result.checkedAt) {
          showHistory({ ...record, offlineCheckedAt: result.checkedAt })
          status.textContent = '离线副本文件校验通过，但本机试恢复失败。请检查本机服务和磁盘空间后重试。'
          return
        }
        if (result?.code === 'changed') {
          permitted = verifiable = false
          latest.textContent = history.textContent = ''
        }
        status.textContent = messages[result?.code] || failed
        return
      }
      if (action === 'verify' && (result.verified !== true || (pinned &&
          (result.latest?.jobId !== jobId || result.checkedCopy !== copy || !result.latest[copy + 'At']
            || (copy === 'offline' && !result.latest.offlineCheckedAt))))) {
        status.textContent = failed
        return
      }
      permitted = true
      jobId = result.latest?.jobId
      offlineButton.hidden = !jobId
      verifiable = result.latest?.verifiable === true
      const separate = '导入的工作簿原件、任务图片和交付文件不在备份内，请另存。'
      const sample = result.latest?.hasSample ? '抽查的订单标识和单号一致。' : '未抽查订单。'
      const scope = copy === 'offline' ? '离线副本校验及本机恢复' : '本机数据库恢复'
      status.textContent = action === 'verify' ? scope + '验证通过。临时库中的公司标识一致，关键表可读取。' + sample + '此次未核对附件。' + separate
        : action === 'start' ? '本机数据库备份已完成。' + separate : '可以开始备份数据库。'
      directory.textContent = '保存位置 ' + result.directory
      const archive = result.latest
      showHistory(archive)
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
      offlineButton.disabled = !verifiable || !jobId
    }
  }
  button.addEventListener('click', () => { void request(permitted ? 'start' : 'status') })
  verifyButton.addEventListener('click', () => { void request('verify') })
  offlineButton.addEventListener('click', () => { if (jobId) void request('verify', 'offline') })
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
    let removeDotMail
    if (panel.surfaceId === 'center/native-chat' && panel.fixedAssistant?.fixed
        && panel.fixedAssistant.roleId === 'center' && enterprise.onDotMail) {
      removeDotMail = mountDotMail(content)
      surface = el('div')
      surface.style.cssText = 'flex:1;min-height:0'
      content.append(surface)
    } else if (panel.databaseBackup) {
      addDatabaseBackup(enterprise, content)
      surface = el('div', 'enterprise-backup-content')
      content.append(surface)
    }
    if (panel.type === 'canvas') status.textContent = '正在打开工作流画布…'
    const tradePanel = panel.surfaceId?.startsWith('trade-')
    if (panel.assistantPopout || panel.type === 'canvas' || tradePanel) status.setAttribute('role', 'status')
    surface.append(status)
    const slow = panel.assistantPopout && setTimeout(() => {
      if (status.isConnected && !status.hidden && status.textContent === assistantLoading)
        status.textContent = '正在连接此场景的助手，可先处理其他业务。'
    }, 2200)
    const viewport = content.parentElement
    // A loaded canvas owns the guarded refresh inside its draft menu, including
    // when detached. Keep the shell's retry reachable while loading or offline.
    const retry = panel.type === 'canvas'
      ? viewport.querySelector?.('.panel-controls .icon-control[aria-label="刷新面板"]') : null
    let retrySlot
    function parkRetry() {
      if (!retry?.parentNode || retrySlot) return
      retrySlot = document.createComment('workflow retry')
      retry.replaceWith(retrySlot)
    }
    function restoreRetry() {
      if (!retrySlot) return
      retrySlot.replaceWith(retry)
      retrySlot = null
    }
    const removeWorkflowControl = panel.workflowPopout
      ? addWorkflowPlacementControl(enterprise, viewport, status) : undefined
    const removeAssistantControl = panel.assistantPopout
      ? addAssistantPlacementControl(enterprise, panel.surfaceId, viewport, status) : undefined
    let frame
    let previous
    let unavailable = false
    let mobileDialog
    const place = () => {
      frame = undefined
      if (!content.isConnected || unavailable) return
      // The QR code arrives after the initial mobile prompt is visible.
      const dialog = document.querySelector('body > .mobile-link-popover')
      if (dialog !== mobileDialog) {
        if (mobileDialog) resize.unobserve(mobileDialog)
        if (dialog) resize.observe(dialog)
        mobileDialog = dialog
      }
      const bounds = enterpriseSurfaceBounds(viewport, surface, schedule)
      const tabbed = viewport.classList.contains('pi-tab-inactive') && !viewport.classList.contains('pi-closed')
      const key = JSON.stringify([bounds, tabbed])
      if (key === previous) return
      previous = key
      enterprise.placePanel(panel.surfaceId, bounds, generation, tabbed)
    }
    // The parser loads panel-interactions after this renderer. Its DOMContentLoaded
    // scan assigns inactive tabs before the first native placement can start a guest.
    let waitingForLayout = document.readyState === 'loading'
    const schedule = () => { if (!waitingForLayout) frame ??= requestAnimationFrame(place) }
    const onParsed = () => { waitingForLayout = false; schedule() }
    if (waitingForLayout) document.addEventListener('DOMContentLoaded', onParsed, { once: true })
    const resize = new ResizeObserver(schedule)
    resize.observe(surface)
    const changes = new MutationObserver(schedule)
    const grid = viewport.closest('#grid')
    const attributes = { attributeFilter: ['class', 'style', 'hidden'] }
    changes.observe(viewport, attributes)
    if (grid) changes.observe(grid, { ...attributes, childList: true, subtree: true })
    // Panel and theme menus are inserted directly into the body.
    changes.observe(document.body, { ...attributes, childList: true })
    for (const id of [...enterpriseOverlayIds, 'toolbar-overflow-menu']) {
      const overlay = document.getElementById(id)
      if (overlay) changes.observe(overlay, attributes)
    }
    const suppressPendingCopy = !panel.assistantPopout && !panel.workflowPopout
      && panel.type !== 'canvas' && panel.hostPanelId !== 'preview'
    const removeReadyListener = (suppressPendingCopy || panel.type === 'canvas') ? enterprise.onPanelReady((id, readyGeneration) => {
      if (id === panel.surfaceId && readyGeneration === generation && content.isConnected && !unavailable) {
        status.hidden = true
        parkRetry()
      }
    }) : undefined
    const removeFocus = enterprise.onAccessTab?.((id, version) => {
      if (id === panel.surfaceId && version === generation && content.isConnected && !unavailable)
        window.sourcePanelTabs?.activate?.(viewport)
    })
    const removeFailureListener = enterprise.onPanelUnavailable((id, failedGeneration) => {
      if (id !== panel.surfaceId || failedGeneration !== generation) return
      unavailable = true
      restoreRetry()
      status.hidden = false
      status.textContent = tradePanel
        ? '单据页面未能加载。请用“刷新面板”重新打开列表，先核对单据是否已保存，避免重复提交。'
        : panel.assistantPopout ? assistantUnavailable : '企业工作区暂不可用。请刷新面板。'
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
      if (slow) clearTimeout(slow)
      removeReadyListener?.()
      removeFailureListener()
      restoreRetry()
      removeWorkflowControl?.()
      removeAssistantControl?.()
      removeDotMail?.()
      window.removeEventListener('resize', schedule)
      document.removeEventListener('DOMContentLoaded', onParsed)
      document.removeEventListener('scroll', schedule, true)
      grid?.removeEventListener('transitionend', schedule)
      enterprise.removePanel(panel.surfaceId, reason, generation)
      content.replaceChildren()
    }
    if (panel.assistantPopout) dispose.placedGeneration = () => previous === undefined ? undefined : generation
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
