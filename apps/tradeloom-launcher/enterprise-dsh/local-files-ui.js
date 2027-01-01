function currentDirectoryReader(workflow) {
  for (const [isCurrent, read] of workflow.currentReaders) {
    if (isCurrent()) return read
  }
}

function mountWorkflowFiles(app, workflow, content, view, isCurrent) {
  // File and directory presentation is adapted from luanyujia-workbench
  // (MIT, Copyright (c) 2026 淋雨家); see WORKFLOW_FILES_UI_LICENSE.txt.
  const files = view === 'files'
  const area = document.createElement('section')
  area.className = 'tl-workflow-directory'
  area.dataset.directoryView = files ? 'files' : 'preview'
  const header = document.createElement('div')
  header.className = 'tl-workflow-directory-bar'
  const pathBar = document.createElement('div')
  pathBar.className = 'tl-workflow-directory-pathbar'
  const body = document.createElement('div')
  body.className = 'tl-workflow-directory-body'
  const status = document.createElement('p')
  status.className = 'tl-workflow-directory-status'
  status.setAttribute('role', 'status')
  const association = document.createElement('div')
  association.className = 'tl-node-file'
  association.hidden = true
  const caption = document.createElement('span')
  caption.setAttribute('role', 'status')
  association.append(caption)
  let lastCue
  area.append(header, association, pathBar, status, body)
  content.prepend(area)
  content.classList.add('tl-workflow-directory-host')
  let pdfMount
  const disposePdfMount = () => {
    const mounted = pdfMount
    pdfMount = undefined
    mounted?.dispose?.()
  }

  const button = (label, onClick, disabled = false) => {
    const node = document.createElement('button')
    node.type = 'button'
    node.className = 'tl-workflow-directory-tool'
    node.textContent = label
    node.disabled = disabled
    node.addEventListener('click', onClick)
    return node
  }
  const panelHeader = content.closest('.panel')?.querySelector('.panel-header')
  const panelTitle = panelHeader?.querySelector('.panel-title')
  const previousPanelTitle = panelTitle?.textContent
  panelHeader?.classList.add('tl-file-companion-header')
  let fileHeaderGroup
  let fileHeaderResize
  let fileHeaderPath
  let fileHeaderOpen
  let fileHeaderUp
  let onFileHeaderMenuAction, displayedDirectory
  let expandedFileId
  if (files && panelHeader && panelTitle) {
    fileHeaderGroup = document.createElement('div')
    fileHeaderGroup.className = 'tl-workflow-file-head-actions'
    fileHeaderPath = document.createElement('span')
    fileHeaderPath.className = 'tl-workflow-file-path-badge'
    const tools = document.createElement('div')
    tools.className = 'tl-workflow-file-head-tools'
    fileHeaderOpen = button('📂', () => void request('pick'))
    fileHeaderOpen.title = '选择并授权一个目录'
    fileHeaderOpen.setAttribute('aria-label', '打开并授权目录')
    fileHeaderUp = button('↑', () => void request('up'))
    fileHeaderUp.title = '返回已授权目录中的上一级'
    fileHeaderUp.setAttribute('aria-label', '返回已授权目录中的上一级')
    for (const control of [fileHeaderOpen, fileHeaderUp]) {
      control.addEventListener('pointerdown', event => event.stopPropagation())
      control.addEventListener('click', event => event.stopPropagation())
      tools.append(control)
    }
    fileHeaderGroup.append(fileHeaderPath, tools)
    panelHeader.classList.add('tl-workflow-file-header')
    panelHeader.insertBefore(fileHeaderGroup, panelHeader.querySelector('.panel-controls'))
    // A splitter resize can hide the active component without changing the tab list.
    if (typeof ResizeObserver === 'function') {
      fileHeaderResize = new ResizeObserver(() => {
        const bar = panelHeader.querySelector('.pi-component-tabs')
        const tab = bar?.querySelector('[aria-selected="true"]')
        if (!tab || tab.offsetParent !== bar || !bar.clientWidth) return
        const end = tab.offsetLeft + tab.offsetWidth
        if (tab.offsetLeft < bar.scrollLeft) bar.scrollLeft = tab.offsetLeft
        else if (end > bar.scrollLeft + bar.clientWidth) bar.scrollLeft = end - bar.clientWidth
      })
      fileHeaderResize.observe(panelHeader)
    }
    const panel = content.closest('.panel')
    onFileHeaderMenuAction = event => {
      // A menu opened before switching to business documents can outlive its local view.
      if (content.hidden || !workflow.directory) return
      if (event.detail?.directoryToken !== body.directoryToken || workflow.folderChanging) {
        announce('目录已变更，请重新打开菜单。')
        refresh()
        return
      }
      if (body.directoryBusy) {
        announce('目录正在更新，请稍后重试。')
        refresh()
        return
      }
      if (event.detail?.action === 'reload') void request('refresh')
      else if (event.detail?.action === 'close') void request('revoke')
    }
    panel?.addEventListener('workflow-files-menu-action', onFileHeaderMenuAction)
  }
  const download = ({ name, data }) => {
    const url = URL.createObjectURL(new Blob([Uint8Array.from(atob(data), c => c.charCodeAt(0))]))
    const link = document.createElement('a')
    link.href = url
    link.download = name
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 30_000)
  }
  const filePath = (directory, name) => {
    const separator = /\\/.test(directory.path) ? '\\' : '/'
    return directory.path.replace(/[\\/]+$/, '') + separator + name
  }
  const formatModified = value => {
    const date = new Date(value)
    const pad = part => String(part).padStart(2, '0')
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
  }
  const fileIcon = name => {
    const value = String(name).toLowerCase()
    if (/\.(png|jpe?g|webp|gif|bmp|exr|hdr)$/.test(value)) return '🖼️'
    if (/\.(mp4|mov|mkv|webm|avi|m4v)$/.test(value)) return '🎬'
    if (/\.(mp3|wav|m4a|flac|aac)$/.test(value)) return '🎵'
    if (/\.pdf$/.test(value)) return '📕'
    if (/\.(zip|7z|rar|tar|gz)$/.test(value)) return '🗜️'
    if (/\.(xls|xlsx|csv)$/.test(value)) return '📊'
    return '📄'
  }
  const copySelectedPath = async () => {
    try {
      if (!window.navigator?.clipboard?.writeText || !workflow.directory || !workflow.selected) throw new Error('clipboard unavailable')
      await window.navigator.clipboard.writeText(filePath(workflow.directory, workflow.selected.name))
      announce('已复制文件路径。')
    } catch { announce('无法复制文件路径。') }
    refresh()
  }
  function announce(message, forNode = false) {
    workflow.error = message
    workflow.nodeNotice = forNode
    if (workflow.noticeTimer) clearTimeout(workflow.noticeTimer)
    workflow.noticeTimer = setTimeout(() => {
      if (workflow.error === message) { workflow.error = ''; refresh() }
    }, 2400)
  }
  // Renders replace the controls synchronously. Keep opaque IDs in this
  // mount only, and move focus only when its original control owned it.
  const rowIds = new WeakMap()
  let previewAction
  const focusVisible = button => {
    if (isCurrent() && button?.isConnected && !button.disabled &&
        !button.closest('[hidden], [inert], [aria-hidden="true"], .pi-closed, .pi-tab-inactive')) {
      button.focus({ preventScroll: true })
    }
  }
  const focusRow = id => {
    if (id) focusVisible([...body.querySelectorAll('.tl-workflow-directory-row')].find(row => rowIds.get(row) === id))
  }
  const focusPreview = () => focusVisible(previewAction)
  if (files) workflow.focusRow = focusRow
  else workflow.focusPreview = focusPreview
  const refresh = () => { for (const render of workflow.panes) render() }
  const canQueuePreview = () => Boolean(workflow.previewRead) && !workflow.dirty
  // Keep the target and opaque preview versions inside this mounted local
  // companion. They are never put in the canvas, a prompt, or a saved draft.
  const links = new Map()
  let target
  let canvasRevision
  const clearTarget = () => {
    if (workflow.nodeNotice) {
      workflow.error = ''
      workflow.nodeNotice = false
    }
    if (workflow.previewRead?.node) workflow.previewRead.cancelled = true
    target = undefined
  }
  const resetLinks = () => {
    links.clear()
    canvasRevision = undefined
    clearTarget()
  }
  const showPreview = () => {
    const panel = content.closest('.panel')
    // A node targets Preview itself, even if it is behind a grouped tab.
    // File rows still request a companion from their active Files panel.
    const visible = files ? window.sourcePanelTabs?.activate?.(panel, 'preview')
      : window.sourcePanelTabs?.activate?.(panel)
    if (!files && visible === false) return false
    workflow.previewOpen = true
    workflow.showLocalPreview?.()
    return true
  }
  const receiveNode = node => {
    if (!isCurrent()) return false
    if (!node) {
      resetLinks()
      refresh()
      return
    }
    // A busy directory refresh or a closed panel must not leave the old
    // node actionable after a different node has already been requested.
    if (!showPreview()) {
      clearTarget()
      refresh()
      return false
    }
    const key = [node.id, node.revision, node.index].join(':')
    const pending = workflow.previewRead
    // Repeated clicks may reveal the same tab. Keep its in-flight read only,
    // never cache a result across clicks or reuse a pending replacement.
    if (target?.key === key && pending?.recall && pending.node === target &&
        !pending.cancelled && canQueuePreview()) return true
    clearTarget()
    if (workflow.busy && !canQueuePreview()) {
      announce('目录正在更新，请稍后再点节点上的文件。')
      refresh()
      return
    }
    const scope = node.id + ':' + node.revision
    if (canvasRevision !== scope) resetLinks()
    canvasRevision = scope
    target = { ...node, key }
    const saved = links.get(key)
    if (saved) void request('preview', saved.id, false, saved)
    else refresh()
  }
  if (!files) {
    workflow.receiveNode = receiveNode
    workflow.forgetNodes = resetLinks
    // Either pane may receive the directory reply. Closing Preview cancels
    // presentation, not the host's last read of that file.
    workflow.checkNodeFiles = directory => {
      if (!links.size) return
      const listed = new Set(directory?.entries.map(item => item.id))
      for (const [key, link] of links) {
        if (listed.has(link.id) && link.id !== directory?.stalePreview) continue
        links.delete(key)
        if (target?.key === key) {
          target.changedName = workflow.directory?.entries.find(item => item.id === link.id)?.name
        }
      }
    }
    workflow.noteFileVersion = (id, version) => {
      for (const link of links.values()) {
        if (link.id === id) link.changed = link.version !== version
      }
    }
    workflow.nodeFileHints = () => {
      const hints = new Map()
      for (const { id, title, changed } of links.values()) {
        if (!hints.has(id)) hints.set(id, { titles: [], changed: false })
        const hint = hints.get(id)
        hint.titles.push(title)
        if (changed) hint.changed = true
      }
      return hints
    }
  }
  function renderAssociation(selected, reading) {
    for (const item of association.querySelectorAll('button, .tl-node-file-previous')) item.remove()
    association.hidden = files || !target || Boolean(reading)
    if (association.hidden) {
      caption.textContent = caption.title = ''
      if (!target) lastCue = undefined
      return
    }
    const node = target
    const linked = links.get(node.key)
    const sameFile = linked && selected && linked.id === selected.id
    const matches = sameFile && linked.version === selected.version
    const changed = sameFile && !matches && selected.version
    const hint = matches ? '已关联' : changed ? '文件已更新，请核对' : selected ? (selected.version ? '请核对文件' : '该文件无法预览，请换一份')
      : linked ? '可重新核对' : workflow.directory ? '请选择文件' : '待关联'
    // The last preview can stay open while switching nodes. Keep the
    // unlinked state readable even if a long node title is truncated.
    // A version token identifies bytes, even when the PDF parser fails.
    // Keep that distinction ahead of a node title that may be truncated.
    const pdf = selected?.preview?.type === 'application/pdf'
    const label = matches && pdf ? '仅关联文件版本 · 内容需核验 · ' + node.title
      : !linked && selected?.version ? '未关联 · ' + node.title : node.title + ' · ' + hint
    if (caption.textContent !== label) caption.textContent = label
    caption.title = label + (pdf ? '。关联只记录文件版本，页面显示情况请看预览区' : '') +
      '。仅在当前画布版本和本次目录列表内有效，不上传文件。'
    // Only the trusted local companion resolves row IDs to display names.
    // Opening a previous link always rechecks its version in the host.
    const original = linked && !sameFile && workflow.directory?.entries.find(item => item.id === linked.id)
    if (original) {
      const recall = button('', () => {
        if (!isCurrent() || !recall.isConnected || workflow.busy || target !== node ||
            links.get(node.key) !== linked || workflow.selected !== selected) return
        void request('preview', linked.id, false, linked)
      }, workflow.busy)
      recall.classList.add('tl-node-file-recall')
      recall.setAttribute('aria-label', '查看原关联文件 ' + original.name)
      recall.title = '重新核对并预览 ' + original.name + '，保留原关联'
      recall.textContent = '↩ 原关联'
      const name = document.createElement('bdi')
      name.textContent = original.name
      recall.append(name)
      association.append(recall)
    } else if (!linked && !selected && node.changedName) {
      const previous = document.createElement('bdi')
      previous.className = 'tl-node-file-previous'
      previous.textContent = previous.title = '原关联已失效 · ' + node.changedName
      association.append(previous)
    }
    if (lastCue !== node) {
      lastCue = node
      if (window.matchMedia?.('(prefers-reduced-motion: no-preference)').matches) {
        association.animate?.([{ boxShadow: 'inset 3px 0 var(--accent)' },
          { boxShadow: 'inset 3px 0 transparent' }], { duration: 380, easing: 'ease-out' })
      }
    }
    if (matches || selected?.version) {
      const action = button(matches ? '解除关联' : changed ? '关联此版本' : linked ? '改用此文件' : '关联此文件', () => {
        if (target !== node || workflow.selected !== selected || !isCurrent() || !action.isConnected || workflow.busy) return
        if (matches) {
          links.delete(node.key)
          refresh()
        } else {
          void request('preview', selected.id, false, { id: selected.id, version: selected.version, bind: true })
        }
      }, workflow.busy)
      action.title = caption.title
      association.append(action)
    }
    const close = button('×', () => {
      if (!isCurrent() || !close.isConnected || target !== node) return
      clearTarget()
      refresh()
    })
    close.setAttribute('aria-label', '收起文件关联')
    association.append(close)
  }
  function invalidateLink(node, read) {
    // A failed attempt to replace A with B must keep A. A failed recheck
    // of A itself can no longer justify a recall button for that version.
    if (node && links.get(node.key)?.id === read.id) {
      links.delete(node.key)
      node.changedName = read.name
    }
  }
  function sameSnapshot(next) {
    const prior = workflow.directory
    if (!next || !prior) return !next && !prior
    // The local directory creates fresh opaque IDs for every listing.
    return !next.stalePreview && !next.resumeId && !workflow.resumeId &&
      next.path === prior.path && next.canGoUp === prior.canGoUp && next.truncated === prior.truncated &&
      next.entries.length === prior.entries.length &&
      next.entries.every((item, i) => item.id === prior.entries[i].id)
  }
  async function request(operation, id, resume = false, expected) {
    const focus = operation === 'focus'
    if (focus) operation = 'current'
    const directoryCommand = operation === 'revoke' || operation === 'refresh'
    const current = operation === 'current' || directoryCommand
      ? () => Boolean(currentDirectoryReader(workflow))
      : isCurrent
    if (!current() || (directoryCommand && !isCurrent())) return
    let waitForPreview
    if (workflow.busy) {
      if (operation === 'current') workflow.dirty = true
      if ((operation === 'revoke' || operation === 'refresh') && workflow.previewRead && !workflow.folderChanging) {
        // Detach the whole preview chain. Its finally block must not release
        // this operation's busy flag. The host accepts revoke even while
        // reading, but refresh must wait for the directory lock.
        if (operation === 'refresh') waitForPreview = workflow.previewRead.promise
        workflow.previewRead.cancelled = true
        workflow.previewRead = undefined
      } else if (operation !== 'preview' || !canQueuePreview()) return
    }
    // Focus can return from the canvas between pointerdown and click. Do
    // not disable or rebuild the clicked row while checking the snapshot.
    let snapshot, failed = false
    if (focus) {
      const probe = workflow.focusProbe = {}
      try {
        snapshot = await app.workflowFiles({ operation })
      } catch { failed = true }
      if (workflow.focusProbe !== probe || !current()) return
      workflow.focusProbe = undefined
      if (!failed && !workflow.readFailed && sameSnapshot(snapshot)) return
    } else if (workflow.focusProbe) {
      // An explicit choice wins. Revalidate after it settles, so even a
      // cancelled folder dialog cannot hide a revocation or changed file.
      workflow.focusProbe = undefined
      if (operation !== 'current') workflow.dirty = true
    }
    // Close cancels presentation only. Serialize an explicit replacement
    // behind the outstanding IPC because the host locks directory reads.
    const priorOffer = operation === 'pick' ? workflow.resumeId : undefined
    if (operation !== 'current') workflow.resumeId = undefined
    const previous = workflow.previewRead
    const read = operation === 'preview' ? Promise.withResolvers() : undefined
    const node = target
    if (read || directoryCommand) workflow.closedRow = undefined
    if (read) {
      if (previous) previous.cancelled = true
      read.id = id
      if (expected) {
        read.node = node
        read.recall = !expected.bind
      }
      read.name = workflow.directory?.entries.find(entry => entry.id === id)?.name
      workflow.previewRead = read
      workflow.selected = null
      if (!expected) showPreview()
    }
    // Do not repaint an old document during the round trip, even when
    // the host has already finished reading it.
    if (directoryCommand) workflow.selected = null
    const folderChange = workflow.folderChanging
    const canApply = () => folderChange === workflow.folderChanging && !read?.cancelled && (!expected || node === target) && current()
    workflow.error = ''
    workflow.nodeNotice = false
    workflow.busy = true
    workflow.directoryAction = operation === 'revoke' ? '正在关闭目录…' : operation === 'refresh' ? '正在重新读取目录…' : ''
    refresh()
    try {
      if (waitForPreview) {
        await waitForPreview
        if (!canApply() || !workflow.panes.size) return
      }
      if (previous) {
        await previous.promise
        if (!canApply()) return
      }
      if (failed) throw new Error('Cannot revalidate local directory')
      const value = focus ? snapshot : await app.workflowFiles(id ? { operation: resume ? 'resume' : operation, id } : { operation })
      if (!canApply() || !workflow.panes.size) return
      if (operation === 'pick' && value === null) {
        // A file may have changed during the picker even without a focus event.
        // Revalidate the open preview as well as any pending resume offer.
        if (priorOffer) workflow.resumeId = priorOffer
        if (priorOffer || workflow.selected?.preview) workflow.dirty = true
        return
      }
      if (operation === 'current') {
        if (value?.stalePreview === workflow.closedRow) workflow.closedRow = undefined
        workflow.checkNodeFiles?.(value)
        const candidate = value?.resumeId ?? workflow.resumeId
        // A focus event can queue another current read. Only return-list supplies the resume ID.
        workflow.resumeId = candidate && !value?.stalePreview && value?.entries.some(item => item.id === candidate) ? candidate : undefined
      }
      if (operation === 'current' && value?.stalePreview && value.stalePreview === workflow.selected?.id) {
        workflow.selected = null
        workflow.forgetNodes?.()
        refresh()
        const latest = await app.workflowFiles({ operation: 'refresh' })
        if (!canApply() || !workflow.panes.size) return
        workflow.directory = latest
        announce('预览文件已变更或移除，请重新选择。')
      }
      else if (operation === 'download') download(value)
      else if (operation === 'preview') {
        workflow.noteFileVersion?.(id, value?.version)
        if (expected) {
          if (!node || node !== target) return
          if (!value?.version || value.version !== expected.version) {
            invalidateLink(node, read)
            announce('文件已变化，请重新核对后再关联。', true)
            return
          }
          if (expected.bind) {
            delete node.changedName
            links.set(node.key, { id, title: node.title, version: value.version })
          }
        }
        workflow.selected = { ...value, id }
      }
      else if (operation === 'open') announce('已请求系统打开所选文件。')
      else if (operation === 'open-directory') announce('已在资源管理器中打开当前授权目录。')
      else if (operation === 'reveal') announce('已在文件夹中定位所选文件。')
      else {
        if (operation !== 'current' && (workflow.directory || operation !== 'pick')) workflow.forgetNodes?.()
        workflow.directory = value
        workflow.readFailed = false
        if (operation !== 'current' || !value?.entries.some(item => item.id === workflow.closedRow)) workflow.closedRow = undefined
        if (operation === 'pick' || operation === 'enter' || operation === 'up') workflow.previewOpen = true
        if (!value?.entries.some(item => item.id === workflow.selected?.id)) workflow.selected = null
      }
    } catch {
      if (!canApply()) return
      if (expected) invalidateLink(node, read)
      if (operation === 'current' || resume) {
        workflow.resumeId = undefined
        workflow.closedRow = undefined
        workflow.forgetNodes?.()
        if (!workflow.directory) {
          workflow.readFailed = true
          return
        }
        workflow.directory = null
        workflow.selected = null
      }
      const error = operation === 'revoke' ? '无法确认目录已关闭，请重新检查。'
        : operation === 'refresh' ? '无法重新读取目录，请检查目录后重试。'
          : expected ? '文件不可用，请重新核对目录和文件。' : '无法访问所选目录或文件。请重新打开目录。'
      announce(error, Boolean(expected))
      if (operation !== 'pick' && operation !== 'current' && !resume) {
        try {
          const directory = await app.workflowFiles({ operation: 'current' })
          if (canApply()) {
            workflow.checkNodeFiles?.(directory)
            workflow.directory = directory
            const selectedId = workflow.selected?.id
            if (!['preview', 'open'].includes(operation) || !selectedId || directory?.stalePreview === selectedId
                || !directory?.entries.some(item => item.id === selectedId)) workflow.selected = null
          }
        } catch { /* Retain the visible directory while a retry is possible. */ }
      }
    } finally {
      if (read) {
        read.resolve()
        if (workflow.previewRead !== read) return
        workflow.previewRead = undefined
      }
      if (operation === 'current' && folderChange === workflow.folderChanging) workflow.folderChanging = undefined
      workflow.directoryAction = ''
      workflow.busy = false
      refresh()
      if (workflow.dirty) {
        workflow.dirty = false
        void currentDirectoryReader(workflow)?.()
      }
    }
  }
  const render = () => {
    const focusedRow = rowIds.get(document.activeElement)
    const keepPreviewFocus = document.activeElement === previewAction
    previewAction = undefined
    const directory = workflow.directory
    const showLocal = Boolean(directory)
    const selected = workflow.selected
    area.hidden = !files && workflow.previewOpen === false
    body.hidden = !files && workflow.previewOpen === false
    const reading = workflow.previewRead && !workflow.previewRead.cancelled
    renderAssociation(selected, reading)
    const readFailed = !directory && workflow.readFailed && !workflow.busy
    const hint = readFailed ? '目录读取失败，请点“刷新面板”重试。' : ''
    const emptyPath = !workflow.readFailed ? '尚未打开本地目录' : workflow.busy ? '正在读取目录…' : '目录读取失败'
    status.textContent = workflow.error || workflow.directoryAction || hint || (workflow.busy && !workflow.previewRead?.cancelled ? '正在读取…' : '')
    status.hidden = !status.textContent || (!files && Boolean(reading))
    if (fileHeaderGroup) {
      // Only an opaque identity is carried by a menu. Never give the menu paths or entries.
      if (displayedDirectory !== directory) {
        displayedDirectory = directory
        body.directoryToken = {}
      }
      body.directoryBusy = Boolean(workflow.folderChanging || (workflow.busy && !workflow.previewRead))
      if (panelTitle) panelTitle.textContent = '本地文件'
      fileHeaderPath.textContent = directory?.path || emptyPath
      fileHeaderPath.tabIndex = directory?.path ? 0 : -1
      fileHeaderPath.title = directory?.path || (workflow.readFailed ? hint || emptyPath : '等待通过系统目录选择器授权')
      fileHeaderOpen.disabled = workflow.busy
      fileHeaderUp.disabled = workflow.busy || !showLocal || !directory.canGoUp
    }
    header.replaceChildren()
    const actionOffset = selected && selected.id === expandedFileId
      ? pathBar.querySelector('.tl-preview-action-track')?.scrollLeft : 0
    pathBar.replaceChildren()
    body.replaceChildren()
    header.hidden = files ? Boolean(fileHeaderGroup) : !selected && !reading
    pathBar.hidden = files || !showLocal
    body.dataset.listView = files ? (showLocal ? 'files' : 'files-empty') : !showLocal ? 'preview-empty' : selected ? 'preview' : 'cards'

    const title = document.createElement('span')
    title.className = 'tl-workflow-directory-path'
    const directoryName = directory?.path?.split(/[\\/]+/).filter(Boolean).at(-1) || directory?.path || '尚未打开本地目录'
    title.textContent = files ? (directory?.path || emptyPath) : selected?.name || `📁 项目文件夹 · ${directoryName}`
    title.title = !files && selected && directory ? filePath(directory, selected.name) : title.textContent
    if (!files && reading) {
      // Keep the floating status out of the Close button's hit area.
      title.textContent = '正在读取' + (workflow.previewRead.name ? ' · ' + workflow.previewRead.name : '…')
      title.title = title.textContent
      title.setAttribute('role', 'status')
    }
    header.append(title)
    const actions = document.createElement('div')
    actions.className = 'tl-workflow-directory-actions'
    if (files) {
      actions.append(button('打开', () => void request('pick'), workflow.busy))
      actions.append(button('上一级', () => void request('up'), workflow.busy || !showLocal || !directory.canGoUp))
      const directoryBusy = Boolean(workflow.folderChanging || (workflow.busy && !workflow.previewRead))
      if (directory) actions.append(button('重读', () => void request('refresh'), directoryBusy))
      if (directory) actions.append(button('关闭目录', () => void request('revoke'), directoryBusy))
    } else {
      if (!selected || selected.id !== expandedFileId) expandedFileId = undefined
      if (selected) {
        const toggle = button('文件操作', () => {
          expandedFileId = expandedFileId === selected.id ? undefined : selected.id
          syncExpanded()
        })
        const syncExpanded = () => {
          pathBar.dataset.expanded = String(expandedFileId === selected.id)
          toggle.setAttribute('aria-expanded', pathBar.dataset.expanded)
        }
        toggle.classList.add('tl-preview-actions-toggle')
        syncExpanded()
        actions.append(toggle)
      }
      const close = button('× 关闭', () => {
        if (!isCurrent() || !close.isConnected || content.hidden || header.hidden) return
        const returnId = document.activeElement === close && (reading ? workflow.previewRead.id : selected?.id)
        if (reading) {
          workflow.previewRead.cancelled = true
          workflow.error = ''
        }
        // Keep only the completed row's opaque ID in this listing. It is
        // not an open preview or permission to read the file again.
        workflow.closedRow = reading ? undefined : selected?.id
        workflow.selected = undefined
        refresh()
        window.sourcePanelTabs?.activate?.(content.closest('.panel'), 'files')
        if (returnId) workflow.focusRow?.(returnId)
      }, workflow.busy && !reading)
      previewAction = close
      close.title = '关闭预览'
      close.setAttribute('aria-label', '关闭预览')
      actions.append(close)
    }
    if (actions.childElementCount) header.append(actions)
    if (!files && showLocal) {
      const path = document.createElement('span')
      path.className = 'tl-workflow-directory-fullpath'
      path.textContent = directory.path
      path.title = directory.path
      pathBar.append(path)
      const tools = document.createElement('div')
      tools.className = 'tl-workflow-directory-actions'
      tools.append(button('刷新', () => void request(selected ? 'preview' : 'refresh', selected?.id), workflow.busy))
      tools.append(button('📂 用资源管理器打开', () => void request('open-directory'), workflow.busy))
      if (!selected) {
        pathBar.append(tools)
        if (workflow.resumeId && !workflow.dirty && !workflow.busy) {
          const id = workflow.resumeId
          const resume = button('继续上次预览', () => {
            if (isCurrent() && resume.isConnected && workflow.resumeId === id) void request('preview', id, true)
          }, workflow.busy)
          previewAction = resume
          pathBar.append(resume)
        }
      } else {
        const track = document.createElement('div')
        track.className = 'tl-preview-action-track'
        const selectedActions = document.createElement('div')
        selectedActions.className = 'tl-workflow-directory-selected-actions'
        const pair = (first, second) => {
          const group = document.createElement('div')
          group.className = 'tl-preview-action-pair'
          group.append(first, second)
          selectedActions.append(group)
        }
        pair(button('复制路径', () => void copySelectedPath(), workflow.busy),
          button('系统打开', () => void request('open', selected.id), workflow.busy))
        pair(button('在文件夹中显示', () => void request('reveal', selected.id), workflow.busy),
          button('下载', () => void request('download', selected.id), workflow.busy))
        track.append(tools, selectedActions)
        pathBar.append(track)
        for (const step of [-1, 1]) {
          const control = document.createElement('input')
          control.type = 'button'
          control.className = 'tl-workflow-directory-tool tl-preview-page'
          control.value = step < 0 ? '←' : '→'
          control.title = step < 0 ? '上一组文件操作' : '下一组文件操作'
          control.setAttribute('aria-label', control.title)
          control.addEventListener('click', () => {
            const width = track.clientWidth
            if (!width) return
            const count = Math.round(track.scrollWidth / width)
            const current = Math.round(track.scrollLeft / width)
            track.scrollLeft = ((current + step + count) % count) * width
          })
          pathBar.append(control)
        }
        // Position the strip only once the preview body has been rebuilt.
        if (actionOffset) queueMicrotask(() => {
          if (track.isConnected) track.scrollLeft = actionOffset
        })
      }
    }
    if (keepPreviewFocus && (reading || selected)) focusPreview()
    if (!files && reading) {
      disposePdfMount()
      return
    }
    if (!showLocal) {
      disposePdfMount()
      if (files) {
        const empty = document.createElement('div')
        empty.className = 'tl-workflow-directory-preview-empty'
        const note = document.createElement('p')
        note.textContent = readFailed ? '也可以重新选择文件夹。' : '选好文件夹后，点文件预览。'
        empty.append(note, button('选择文件夹', () => void request('pick'), workflow.busy))
        body.append(empty)
      } else {
        const empty = document.createElement('div')
        empty.className = 'tl-workflow-directory-preview-empty'
        const title = document.createElement('strong')
        title.textContent = '尚未选择文件'
        const note = document.createElement('p')
        note.textContent = target ? '在「本地文件」选文件夹，再点文件。' : '在「本地文件」中选择要预览的文件。'
        if (!target) empty.append(title)
        empty.append(note)
        body.append(empty)
      }
      return
    }
    if (!files && selected) {
      if (selected.preview?.type === 'text/plain') {
        const text = document.createElement('pre')
        text.textContent = selected.preview.data
        body.append(text)
      } else if (['image/png', 'image/jpeg'].includes(selected.preview?.type)) {
        const img = document.createElement('img')
        img.alt = selected.name
        img.src = 'data:' + selected.preview.type + ';base64,' + selected.preview.data
        body.append(img)
      } else if (selected.preview?.type === 'application/pdf') {
        const sameDocument = pdfMount?.id === selected.id && pdfMount?.data === selected.preview.data
        if (!sameDocument) {
          disposePdfMount()
          const root = document.createElement('div')
          root.className = 'tl-pdf-preview-host'
          const mounted = pdfMount = { id: selected.id, data: selected.preview.data, root, dispose: undefined }
          body.append(root)
          const ready = window.TradeLoomPdfPreviewReady
          if (ready?.then) {
            const current = () => pdfMount === mounted && isCurrent() && workflow.selected === selected
            ready.then(api => {
              if (!current()) return
              if (typeof api?.mount !== 'function') throw new Error('PDF preview unavailable')
              mounted.dispose = api.mount(root, selected.preview.data, selected.name)
            }).catch(() => {
              if (current()) root.textContent = 'PDF 预览组件加载失败。'
            })
          } else root.textContent = 'PDF 预览组件尚未就绪。'
        } else body.append(pdfMount.root)
        return
      } else body.textContent = '此文件暂无可用预览。'
      disposePdfMount()
      return
    }
    disposePdfMount()
    if (!directory.entries.length) body.textContent = '此目录没有可浏览的条目。'
    else {
      const entries = files ? body : document.createElement('div')
      if (!files) {
        entries.className = 'tl-workflow-directory-cards'
        body.append(entries)
      }
      const hints = workflow.nodeFileHints?.()
      for (const item of directory.entries) {
        const folder = item.kind === 'folder'
        const entry = button(item.name, () => {
          const focused = document.activeElement === entry
          void request(folder ? 'enter' : 'preview', item.id)
          if (focused && !folder && workflow.previewRead?.id === item.id && document.activeElement === document.body) {
            workflow.focusPreview?.()
          }
        }, workflow.busy && (folder || !canQueuePreview()))
        if (files) rowIds.set(entry, item.id)
        entry.className = files ? 'tl-workflow-directory-row' : 'tl-workflow-directory-card'
        entry.setAttribute('aria-current', String(item.id === (reading ? workflow.previewRead.id : selected?.id ?? workflow.closedRow)))
        const icon = document.createElement('span')
        icon.className = `tl-workflow-directory-icon${folder ? ' is-folder' : ' is-file'}`
        icon.setAttribute('aria-hidden', 'true')
        const extension = (item.name.match(/\.([a-z0-9]{1,5})$/i)?.[1] || '文件').toUpperCase()
        if (files) icon.textContent = folder ? '📁' : fileIcon(item.name)
        else {
          const badge = document.createElement('span')
          badge.className = folder ? 'tl-workflow-directory-folder-badge' : 'tl-workflow-directory-type-badge'
          badge.textContent = folder ? '📁' : extension
          icon.append(badge)
        }
        const name = document.createElement('span')
        name.className = 'tl-workflow-directory-name'
        name.textContent = item.name
        entry.title = item.name
        entry.replaceChildren(icon, name)
        const hint = !folder && hints?.get(item.id)
        if (!files && !hint) {
          const kind = document.createElement('span')
          kind.className = 'tl-workflow-directory-kind'
          kind.textContent = folder ? '文件夹' : '文件'
          entry.append(kind)
        } else if (files) {
          const modified = document.createElement('time')
          modified.className = 'tl-workflow-directory-row-modified'
          if (Number.isFinite(item.modifiedAt)) {
            modified.dateTime = new Date(item.modifiedAt).toISOString()
            modified.textContent = formatModified(item.modifiedAt)
          }
          entry.append(modified)
        }
        if (hint) {
          const badge = document.createElement('bdi')
          badge.className = 'tl-file-node-hint'
          const label = hint.changed ? '版本变化 · ' : '原关联 · '
          badge.title = label + hint.titles.join('、')
          badge.textContent = label + hint.titles[0] +
            (hint.titles.length > 1 ? ' 等 ' + hint.titles.length + ' 个节点' : '')
          entry.append(badge)
        }
        entries.append(entry)
        if (focusedRow === item.id) focusVisible(entry)
      }
    }
    if (directory.truncated) {
      const note = document.createElement('p')
      note.textContent = '仅显示本目录的部分条目。'
      body.append(note)
    }
  }
  const firstPane = workflow.panes.size === 0
  const readProjectFolder = () => {
    workflow.folderChanging = {}
    workflow.closedRow = undefined
    workflow.forgetNodes?.()
    workflow.resumeId = undefined
    if (workflow.previewRead) workflow.previewRead.cancelled = true
    workflow.selected = null
    workflow.previewOpen = true
    void request('current')
  }
  workflow.currentReaders.set(isCurrent, (reason = 'current') => request(reason))
  workflow.folderReaders.add(readProjectFolder)
  workflow.panes.add(render)
  render()
  if (firstPane) {
    void request('current')
  }
  return () => {
    workflow.panes.delete(render)
    if (workflow.focusRow === focusRow) delete workflow.focusRow
    if (workflow.focusPreview === focusPreview) delete workflow.focusPreview
    if (workflow.receiveNode === receiveNode) {
      const hadLinks = links.size > 0
      resetLinks()
      delete workflow.receiveNode
      delete workflow.forgetNodes
      delete workflow.checkNodeFiles
      delete workflow.nodeFileHints
      delete workflow.noteFileVersion
      if (hadLinks) refresh()
    }
    workflow.currentReaders.delete(isCurrent)
    workflow.folderReaders.delete(readProjectFolder)
    disposePdfMount()
    if (!workflow.panes.size) clearTimeout(workflow.noticeTimer)
    area.remove()
    content.classList.remove('tl-workflow-directory-host')
    fileHeaderResize?.disconnect()
    if (fileHeaderGroup) fileHeaderGroup.remove()
    panelHeader?.classList.remove('tl-file-companion-header')
    if (onFileHeaderMenuAction) content.closest('.panel')?.removeEventListener('workflow-files-menu-action', onFileHeaderMenuAction)
    panelHeader?.classList.remove('tl-workflow-file-header')
    if (panelTitle && previousPanelTitle !== undefined) panelTitle.textContent = previousPanelTitle
  }
}

{
  const workflows = new Map()
  // Keep only the opaque row ID for the next mount of this scene, never its preview.
  const returning = new Map()
  const renderers = window.enterprisePanelRenderers
  const bridge = window.enterpriseWorkbench
  let notice, expiry
  function clearUnavailable() {
    clearTimeout(expiry)
    notice?.remove()
    notice = undefined
  }
  const stopNode = bridge.onWorkflowNodeFile?.((sceneId, node) => {
    clearUnavailable()
    const receive = workflows.get(sceneId)?.receiveNode
    if (receive && receive(node) !== false) return
    if (!node) return
    // A closed preview cannot show its own prompt. Keep this local and do
    // not transmit the window layout, current directory or file to the page.
    notice = document.createElement('div')
    notice.className = 'tl-preview-unavailable'
    notice.setAttribute('role', 'status')
    document.body.append(notice)
    notice.textContent = '请先恢复「本机预览」，再点节点上的「文件」。'
    expiry = setTimeout(clearUnavailable, 4200)
  })
  if (stopNode) window.addEventListener('unload', clearUnavailable, { once: true })
  if (stopNode) window.addEventListener('unload', stopNode, { once: true })
  const revalidateDirectories = () => {
    for (const workflow of workflows.values()) void currentDirectoryReader(workflow)?.('focus')
  }
  // Keep the startup hint invalidated across panel remounts, including project picks.
  const folderRequests = new Set()
  const stopFolder = bridge.onWorkflowFolderChanged(sceneId => {
    folderRequests.add(sceneId)
    returning.delete(sceneId)
    workflows.get(sceneId)?.folderReaders.values().next().value?.()
  })
  window.addEventListener('unload', stopFolder, { once: true })

  renderers['enterprise-local-files'] = (panel, content) => {
    const sceneId = panel.sceneId
    const view = panel.hostPanelId
    let workflow = workflows.get(sceneId)
    if (!workflow) {
      if (!workflows.size) window.addEventListener('focus', revalidateDirectories)
      workflow = { panes: new Set(), currentReaders: new Map(), folderReaders: new Set(), previewOpen: true }
      workflows.set(sceneId, workflow)
    }
    let live = true
    const local = document.createElement('div')
    local.className = 'enterprise-local-companion'
    content.append(local)
    const cleanup = mountWorkflowFiles({
      workflowFiles(request) {
        if (request.operation === 'current' && returning.has(sceneId)) {
          const id = returning.get(sceneId)
          returning.delete(sceneId)
          return bridge.localFiles(sceneId, { operation: 'return-list', id })
        }
        if (request.operation === 'current' && panel.localFilesUntouched === true && !folderRequests.has(sceneId)) return null
        if (request.operation === 'pick') folderRequests.add(sceneId)
        return bridge.localFiles(sceneId, request)
      },
    }, workflow, local, view, () => live && local.isConnected)
    // The shell otherwise remounts just one pane, leaving its companion and
    // the failed initial read intact. Share the current reader for a retry.
    function withRetry(cleanup) {
      const retry = () => {
        if (live && !local.hidden && workflow.readFailed && !workflow.busy && !workflow.focusProbe) {
          void currentDirectoryReader(workflow)?.()
        }
      }
      return Object.defineProperty(cleanup, 'refresh', {
        get() {
          if (live && !local.hidden && !workflow.directory && (workflow.readFailed || workflow.busy)) return retry
        },
      })
    }
    if (!panel.enterpriseFileRoute) return withRetry(dispose)

    const remote = document.createElement('div')
    remote.className = 'enterprise-local-companion'
    remote.hidden = true
    content.append(remote)
    const header = content.closest('.panel')?.querySelector('.panel-header')
    const toggle = document.createElement('button')
    const label = view === 'preview' ? '交付预览' : panel.enterpriseFileRoute
    toggle.type = 'button'
    toggle.className = 'tl-workflow-directory-tool enterprise-local-route'
    toggle.textContent = label
    toggle.setAttribute('aria-pressed', 'false')
    toggle.addEventListener('pointerdown', event => event.stopPropagation())
    const fileActions = header?.querySelector('.tl-workflow-file-head-actions')
    if (fileActions) fileActions.append(toggle)
    else header?.insertBefore(toggle, header.querySelector('.panel-controls'))

    function displayRemote(open) {
      remote.hidden = !open
      local.hidden = open
      header?.classList.toggle('enterprise-local-route-active', open)
      toggle.setAttribute('aria-pressed', String(open))
      toggle.textContent = open ? (view === 'preview' ? '本地预览' : '本地素材') : label
    }

    toggle.addEventListener('click', () => displayRemote(remote.hidden))
    const remoteCleanup = renderers['enterprise-surface'](panel, remote)
    if (view === 'preview') workflow.showLocalPreview = () => displayRemote(false)
    const stopDelivery = view === 'preview' && bridge.onDeliveryPreview(id => {
      if (id === panel.surfaceId && live) {
        displayRemote(true)
        window.sourcePanelTabs?.activate?.(content.closest('.panel'))
      }
    })
    const stopFolderDisplay = bridge.onWorkflowFolderChanged(id => {
      if (id === sceneId && live) displayRemote(false)
    })

    function dispose(reason) {
      if (view === 'preview' && reason === 'scene-change' && !local.hidden && !workflow.busy && workflow.selected?.preview) {
        returning.set(sceneId, workflow.selected.id)
      }
      live = false
      if (view === 'preview') delete workflow.showLocalPreview
      cleanup()
      local.remove()
      if (!workflow.panes.size) {
        workflows.delete(sceneId)
        if (!workflows.size) window.removeEventListener('focus', revalidateDirectories)
      }
    }

    return withRetry(reason => {
      if (stopDelivery) stopDelivery()
      stopFolderDisplay()
      remoteCleanup()
      remote.remove()
      toggle.remove()
      header?.classList.remove('enterprise-local-route-active')
      dispose(reason)
    })
  }
}
