const { ipcRenderer } = require('electron')

function installProjectFolder(canvas, status) {
  const menu = canvas.querySelector('[data-project-folder-menu]')
  const group = canvas.querySelector('[data-project-folder-group]')
  const card = canvas.querySelector('[data-project-folder-card]')
  const open = group?.querySelector('[data-project-folder-open]')
  const change = group?.querySelector('[data-project-folder-change]')
  const name = card?.querySelector('[data-project-folder-name]')
  const pick = menu?.querySelector('[data-project-folder-pick]')
  const id = canvas.dataset.canvasId
  if (!menu || !pick || !name || !open || !change || !id) return
  const route = '/enterprise/workbench/panes/workflow-canvas/'
  const selected = route + '?canvas=' + id
  // The server may render the most recent saved workflow at the bare route.
  // Give that document the same stable local identity as selecting its tab.
  if (location.pathname + location.search + location.hash === route) window.history.replaceState(null, '', selected)
  if (location.pathname + location.search + location.hash !== selected) return
  canvas.dataset.localNodeFiles = 'true'
  let latestFileRequest = 0
  const checking = '正在核对节点…'
  const failed = '无法核对节点，请刷新画布后重试。'
  function clearCheck() {
    if (status.textContent !== checking && status.textContent !== failed) return
    status.hidden = true
    status.textContent = ''
  }
  new MutationObserver(changes => {
    if (!latestFileRequest || !changes.some(c => c.oldValue !== canvas.getAttribute(c.attributeName))) return
    ++latestFileRequest
    clearCheck()
    ipcRenderer.send('enterprise-dsh:workflow-node-clear')
  }).observe(canvas, { attributes: true, attributeOldValue: true, attributeFilter: ['data-canvas-id', 'data-revision'] })
  // The graph can request a preview in the local shell only on a real action.
  canvas.addEventListener('click', async event => {
    const control = event.target.closest?.('[data-local-node-file]')
    if (!control || !event.isTrusted || event.button !== 0 || canvas.inert
        || canvas.getAttribute('aria-busy') === 'true') return
    const revision = canvas.dataset.revision
    const request = ++latestFileRequest
    // Avoid shifting the graph for fast local requests. The preview owns
    // the result. Never overwrite a newer save error or another node.
    const current = () => request === latestFileRequest && canvas.isConnected
      && canvas.dataset.revision === revision
    const previous = status.textContent
    const progress = setTimeout(() => {
      if (current() && status.textContent === previous) {
        status.textContent = checking
        status.hidden = false
      }
    }, 180)
    let accepted = false
    try {
      accepted = await ipcRenderer.invoke('enterprise-dsh:workflow-node-file',
        { id, revision }, Number(control.dataset.localNodeFile))
    } catch {}
    clearTimeout(progress)
    if (!current()) return
    if (accepted) {
      clearCheck()
    } else if (status.textContent === previous || status.textContent === checking) {
      status.textContent = failed
      status.hidden = false
    }
  }, true)
  let pending = false
  menu.hidden = false
  async function request(operation, event) {
    if ((event && !event.isTrusted) || pending) return
    if (canvas.getAttribute('aria-busy') === 'true') {
      if (event) {
        status.textContent = '请等待画布保存后重试。'
        status.hidden = false
      }
      return
    }
    pending = true
    pick.disabled = card.disabled = open.disabled = change.disabled = true
    const revision = canvas.dataset.revision
    let result
    try { result = await ipcRenderer.invoke('enterprise-dsh:workflow-project-folder', operation, { id, revision }) } catch {}
    pending = false
    pick.disabled = card.disabled = open.disabled = change.disabled = false
    if (!canvas.isConnected || canvas.dataset.revision !== revision) return
    if (typeof result?.name === 'string') {
      name.textContent = result.name
      card.setAttribute('aria-label', '打开项目文件夹 ' + result.name)
      menu.open = false
      menu.hidden = true
      group.hidden = false
    }
    if (operation === 'read') return result?.status ?? 'denied'
    if (result?.status === 'cancelled') return
    status.textContent = result?.status === 'selected' ? '已关联项目文件夹。'
      : result?.status === 'opened' ? '已在素材栏打开项目文件夹。'
        : operation === 'open' ? '无法打开项目文件夹。请重新选择并授权同一文件夹。'
          : '无法关联项目文件夹。请确认当前画布已保存并重试。'
    status.hidden = false
  }
  pick.addEventListener('click', event => {
    if (event.isTrusted) menu.open = false
    void request('pick', event)
  })
  card.addEventListener('dblclick', event => void request('open', event))
  card.addEventListener('click', event => { if (event.detail === 0) void request('open', event) })
  open.addEventListener('click', event => void request('open', event))
  change.addEventListener('click', event => void request('pick', event))
  void (async () => {
    for (const delay of [0, 120, 400, 1000]) {
      if (delay) await new Promise(resolve => setTimeout(resolve, delay))
      if (!canvas.isConnected || location.pathname + location.search + location.hash !== selected) return
      if (await request('read') !== 'denied') return
    }
  })()
}

if (process.isMainFrame && location.pathname === '/enterprise/workbench/panes/workflow-canvas/') {
  window.addEventListener('DOMContentLoaded', () => {
    const canvas = document.querySelector('main.tl-wf')
    const button = canvas?.querySelector('button[data-workflow-start]')
    const status = canvas?.querySelector('[data-node-message]')
    if (!button || !status) return
    // A folder binding also canonicalizes the URL. Only an ordinary, accepted
    // saved-tab click expresses a choice to carry across a scene change.
    window.addEventListener('click', event => {
      if (!event?.isTrusted || event.defaultPrevented || event.button !== 0
          || event.ctrlKey || event.shiftKey || event.altKey || event.metaKey
          || canvas.inert || canvas.getAttribute('aria-busy') === 'true') return
      const tab = event.target.closest?.('.tl-wf-tabs a[href]:not([aria-current])')
      if (!tab || !canvas.contains(tab) || tab.target || tab.hasAttribute('download')) return
      const query = tab.getAttribute('href')
      if (tab.href === location.origin + location.pathname + query && query.startsWith('?canvas=')) {
        ipcRenderer.send('enterprise-dsh:workflow-tab-choice', query)
      }
    })
    if (process.argv.includes('--tradeloom-workflow-project-folder')) installProjectFolder(canvas, status)
    if (process.argv.includes('--tradeloom-workflow-folder-only')) return

    const label = '预览工单'
    const unknown = '排队状态未知。请先核对中心助手会话，避免重复发送。'
    const messages = {
      sent: '工单已排队。尚未确认中心助手是否开始执行。请在「工作流」的「中心助手」查看回复。',
      copied: '工单已复制到剪贴板。' + unknown,
      manual: '自动复制失败。' + unknown + '确认未送达后，可手动复制下方工单。',
      stale: '工作流已更新，请刷新画布后重新预览。若曾确认发送，请到「中心助手」核对原会话。',
      conflict: '提交工单时发生冲突。请先到「中心助手」核对原会话，再刷新画布重新预览。',
      rejected: '本次工单未被接受。请到「中心助手」核对原会话。',
      unverified: '暂时无法核对当前画布版本，本次未发送。请检查连接，恢复后重新预览。',
      denied: '无法确认工单状态。请检查工作区和登录状态，再次发送前先核对中心助手会话。',
      cancelled: '',
    }

    // An older Server may still serve the shared notice without the new receipt.
    const receipt = canvas.querySelector('[data-workflow-receipt]') || status
    const toggle = receipt !== status && canvas.querySelector('[data-receipt-toggle]')
    const check = toggle && canvas.querySelector('[data-receipt-check]')
    const ticketBar = toggle && receipt.closest?.('.wf-ticket')
    // The receipt describes this conversation only. No state here asserts
    // that a file has been delivered or approved.
    let receiptState
    function markReceipt(state) {
      if (state !== 'checking') receiptState = state
      if (!ticketBar) return
      if (state) ticketBar.dataset.receiptState = state
      else delete ticketBar.dataset.receiptState
    }
    const outcomes = {
      reply: ['本轮有回复', '中心助手已回复。交付文件仍需另行核对。'],
      unfinished: ['已收到工单', '已收到工单，尚未查到本轮结束记录。请稍后再核对。'],
      mixed: ['本轮有多条输入', '本轮有其他输入。请到中心助手核对回复对应哪条消息。'],
      stopped: ['本轮已中断', '本轮没有正常结束。请到中心助手查看原因。'],
      unknown: ['工单 · 待核对', '暂时无法确认回复。请先查看中心助手，避免重复发送。'],
    }
    let manual, dispatchMessage, summary, lastStatus, checkable = false, checkSequence = 0
    const checkingMessage = '正在核对中心助手对本轮工单的回复…'
    const needsRefresh = () => lastStatus === 'stale' || lastStatus === 'conflict'
    function showingTicket() {
      return dispatchMessage && (receipt.textContent === dispatchMessage || receipt.textContent === checkingMessage)
    }
    function showReceipt(expanded) {
      receipt.hidden = !expanded
      if (manual) manual.hidden = !expanded
      if (check) check.hidden = !expanded || !checkable
      if (toggle) {
        toggle.hidden = false
        toggle.setAttribute('aria-expanded', String(expanded))
        toggle.textContent = expanded ? '收起' : check?.disabled ? '正在核对…' : summary
        receipt.closest?.('.wf-feedback')?.scrollTo?.(0, 0)
      }
    }
    if (toggle) toggle.addEventListener('click', () => {
      if (dispatchMessage) showReceipt(receipt.hidden)
    })
    let selectionEpoch = 0
    if (check) check.addEventListener('click', async event => {
      if (!event.isTrusted || check.disabled || check.hidden || !checkable || pending
          || canvas.inert || canvas.getAttribute('aria-busy') === 'true') return
      const sequence = ++checkSequence
      const { canvasId: id, revision } = canvas.dataset
      check.disabled = true
      check.textContent = '核对中…'
      receipt.textContent = checkingMessage
      markReceipt('checking')
      let state
      try {
        state = await ipcRenderer.invoke('enterprise-dsh:workflow-receipt', { id, revision })
      } catch {}
      if (sequence !== checkSequence || !canvas.isConnected
          || id !== canvas.dataset.canvasId || revision !== canvas.dataset.revision) return
      check.disabled = false
      check.textContent = '核对回复'
      const key = typeof state === 'string' && Object.hasOwn(outcomes, state) ? state : 'unknown'
      ;[summary, dispatchMessage] = outcomes[key]
      markReceipt(key)
      receipt.textContent = dispatchMessage
      showReceipt(!receipt.hidden)
    })
    function clearDispatch() {
      ++checkSequence
      markReceipt()
      checkable = false
      if (check) {
        check.hidden = true
        check.disabled = false
        check.textContent = '核对回复'
      }
      if (manual) {
        manual.value = ''
        manual.remove()
        manual = undefined
      }
      if (showingTicket()) {
        receipt.textContent = ''
        receipt.hidden = true
      }
      if (toggle) toggle.hidden = true
      dispatchMessage = undefined
      lastStatus = undefined
    }
    let pending = false, attempt = 0, activeAttempt
    ipcRenderer.on?.('enterprise-dsh:workflow-sending', (_event, id) => {
      if (activeAttempt && id === activeAttempt && canvas.isConnected) button.textContent = '发送中…'
    })
    new MutationObserver(changes => {
      if (!changes.some(change => change.oldValue !== canvas.getAttribute(change.attributeName))) return
      selectionEpoch++
      if (activeAttempt) ipcRenderer.send?.('enterprise-dsh:workflow-receipt-clear', activeAttempt)
      activeAttempt = undefined
      if (pending) button.textContent = '处理中…'
      else if (needsRefresh()) button.disabled = false
      if (checkable) ipcRenderer.send?.('enterprise-dsh:workflow-receipt-clear')
      clearDispatch()
    }).observe(canvas, {
      attributes: true, attributeOldValue: true, attributeFilter: ['data-canvas-id', 'data-revision'],
    })
    canvas.addEventListener?.('workflow-revision-stale', () => {
      if (!canvas.isConnected) return
      ++selectionEpoch
      clearDispatch()
      showResult({ status: 'stale' })
      activeAttempt = undefined
    })
    button.textContent = label
    button.hidden = false
    button.addEventListener('click', async event => {
      if (!event.isTrusted || pending || button.disabled) return
      if (canvas.getAttribute('aria-busy') === 'true') {
        status.textContent = '请等待画布保存后重试。'
        status.hidden = false
        return
      }
      pending = true
      button.disabled = true
      button.textContent = '处理中…'
      // Cancelling a preview is not a new dispatch. Keep only a safe note
      // for this document; never keep the manual ticket or another notice.
      const prior = showingTicket()
        && ['sent', 'copied', 'manual', 'unknown'].includes(lastStatus)
        ? { status: lastStatus === 'manual' ? 'unknown' : lastStatus, expanded: !receipt.hidden,
          checkable, checked: checkable ? { summary, dispatchMessage, receiptState } : null }
        : null
      clearDispatch()
      const epoch = selectionEpoch
      const { canvasId, revision } = canvas.dataset
      const selection = canvasId ? { id: canvasId, revision } : null
      let result
      activeAttempt = ++attempt
      try { result = await ipcRenderer.invoke('enterprise-dsh:workflow-start', selection, activeAttempt) } catch {}
      activeAttempt = undefined
      pending = false
      button.disabled = needsRefresh()
      button.textContent = label
      // A save or navigation may have replaced the reviewed revision during dispatch.
      if (!canvas.isConnected || epoch !== selectionEpoch
          || canvas.dataset.canvasId !== canvasId || canvas.dataset.revision !== revision) {
        // An acknowledgement may arrive after the old graph has been replaced.
        if (canvas.isConnected && result?.checkable) ipcRenderer.send?.('enterprise-dsh:workflow-receipt-clear')
        return
      }
      showResult(result, prior, selection)
    })
    function showResult(result, prior, selection) {
      const cancelled = result?.status === 'cancelled'
      if (cancelled) {
        if (!prior || (receipt === status && !status.hidden)) {
          if (receipt.hidden && !receipt.textContent) receipt.textContent = ''
          return
        }
        result = prior
      }
      lastStatus = Object.hasOwn(messages, result?.status) ? result.status : 'unknown'
      if (needsRefresh()) {
        button.disabled = true
        button.textContent = label
        ipcRenderer.send?.('enterprise-dsh:workflow-receipt-clear', activeAttempt)
      }
      checkable = Boolean(check && selection && lastStatus === 'sent' && result.checkable === true)
      dispatchMessage = checkable ? '工单已排队，尚未确认中心助手是否开始执行。'
        : Object.hasOwn(messages, result?.status) ? messages[result.status] : unknown
      summary = result?.status === 'sent' ? '已排队 · 看中心助手'
        : result?.status === 'stale' ? '工单 · 请刷新画布'
        : result?.status === 'conflict' ? '提交冲突 · 请刷新画布'
        : result?.status === 'rejected' ? '工单未被接受'
        : result?.status === 'unverified' ? '版本未核实 · 未发送'
        : result?.status === 'manual' ? '复制失败，先核对中心助手'
        : result?.status === 'copied' ? '已复制，先核对中心助手' : '工单 · 待核对'
      if (cancelled && prior.checked) {
        summary = prior.checked.summary
        dispatchMessage = prior.checked.dispatchMessage
      }
      const previousState = cancelled && prior.checked?.receiptState
      markReceipt(previousState || lastStatus)
      receipt.textContent = dispatchMessage
      const compact = toggle && canvas.clientHeight > 0 && canvas.clientHeight < 220
      showReceipt(cancelled ? prior.expanded : Boolean(dispatchMessage) && !compact)
      if (result?.status === 'manual') {
        manual = document.createElement('textarea')
        manual.setAttribute('aria-label', '待复制的工作流工单')
        manual.readOnly = true
        manual.value = result.text
        receipt.after(manual)
        manual.hidden = Boolean(compact)
        if (!compact) {
          manual.focus({ preventScroll: true })
          manual.select()
        }
      }
    }
  }, { once: true })
}

// Read only the same masked ticket the user can inspect in full. Any format
// change falls back to that text instead of hiding an unrecognized line.
function workflowPreviewOutline(text) {
  const lines = text.split('\n')
  if (lines[0] !== '按画布开始跑工作流。下面是当前画布的工单。' || lines[1] !== ''
      || !lines[2]?.startsWith('# ') || lines[3] !== '' || lines[4] !== '## 节点') return null
  const label = value => value.replace(/\\([\\\x60*_{}\[\]<>#])/gu, '$1')
  const steps = [], refs = [], links = []
  let i = 5
  for (; i < lines.length && lines[i]; i++) {
    if (lines[i].startsWith('  > ') && steps.length) {
      steps.at(-1).notes.push(lines[i].slice(4).replace(/\\([<>\x60])/gu, '$1'))
      continue
    }
    const step = /^- (\d+)\. \*\*(.+)\*\*（(输入|助手|人工确认|外部步骤|输出)）$/u.exec(lines[i])
    if (!step || step[1] !== String(steps.length + 1)) return null
    refs.push(step[1] + '. ' + step[2])
    steps.push({ name: label(step[2]), type: step[3], notes: [] })
  }
  if (!steps.length || lines[i] !== '' || lines[i+1] !== '## 连线与依赖') return null
  const edges = lines.slice(i+2)
  if (!edges.length) return null
  if (edges.length !== 1 || edges[0] !== '- （空）') {
    for (const line of edges) {
      const from = refs.find(ref => line.startsWith('- ' + ref + ' → '))
      if (!from) return null
      const to = line.slice(('- ' + from + ' → ').length)
      if (!refs.includes(to)) return null
      links.push(label(from) + ' → ' + label(to))
    }
  }
  return { title: label(lines[2].slice(2)), steps, links }
}

function displayWorkflowPreview(text) {
  const raw = document.querySelector('textarea')
  raw.value = text
  const outline = workflowPreviewOutline(text)
  const list = document.querySelector('[data-outline]')
  const toggle = document.querySelector('[data-original]')
  if (!outline || !list || !toggle) return
  const add = (parent, tag, value) => {
    const item = document.createElement(tag)
    if (value !== undefined) item.textContent = value
    parent.append(item)
    return item
  }
  add(list, 'h2', outline.title)
  const steps = add(list, 'ol')
  for (const step of outline.steps) {
    const row = add(steps, 'li')
    add(row, 'strong', step.name)
    add(row, 'span', step.type)
    if (step.notes.length) add(row, 'p', step.notes.join('\n'))
  }
  add(list, 'h3', '连线与依赖')
  if (outline.links.length) {
    const links = add(list, 'ul')
    for (const link of outline.links) add(links, 'li', link)
  } else add(list, 'p', '当前节点之间没有连线。')
  const summary = outline.steps.length + ' 个节点 · ' + outline.links.length + ' 条连线'
  const showOriginal = visible => {
    raw.hidden = !visible
    list.hidden = visible
    toggle.setAttribute('aria-expanded', String(visible))
    toggle.textContent = visible ? '返回步骤' : '查看原文'
    document.querySelector('[data-counts]').textContent = visible ? '将发送的完整工单' : summary
  }
  showOriginal(false)
  toggle.hidden = false
  toggle.addEventListener('click', () => showOriginal(raw.hidden))
}

if (process.isMainFrame && location.protocol === 'file:' && location.pathname.endsWith('/workflow-start-preview.html')) {
  window.addEventListener('DOMContentLoaded', async () => {
    const send = document.querySelector('[data-send]')
    let review
    function complete(accepted) {
      return event => {
        if (!event.isTrusted || (accepted && review && !review.checked)) return
        ipcRenderer.send('enterprise-dsh:workflow-preview-choice', accepted, review?.checked === true)
      }
    }
    document.querySelector('[data-cancel]').addEventListener('click', complete(false))
    document.addEventListener('keydown', event => { if (event.key === 'Escape') complete(false)(event) })
    send.addEventListener('click', event => {
      if (!send.disabled) complete(true)(event)
    })
    try {
      const text = await ipcRenderer.invoke('enterprise-dsh:workflow-preview-text')
      if (typeof text === 'string' && text) {
        displayWorkflowPreview(text)
        if (process.argv?.includes('--tradeloom-review-previous-workflow')) {
          const label = document.createElement('label')
          review = document.createElement('input')
          review.type = 'checkbox'
          label.append(review, '我已核对中心助手原会话，仍需另发一份工单。')
          send.before(label)
          review.addEventListener('change', () => { send.disabled = !review.checked })
          return
        }
        send.disabled = false
      }
    } catch {}
    if (send.disabled) document.querySelector('[data-preview-message]').textContent =
      '未能读取工单。请取消并返回画布，核对当前内容后重新预览。'
  }, { once: true })
}
