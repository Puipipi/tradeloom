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
  area.append(header, pathBar, status, body)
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
  let fileHeaderPath
  let fileHeaderOpen
  let fileHeaderUp
  let onFileHeaderMenuAction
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
    const panel = content.closest('.panel')
    onFileHeaderMenuAction = event => {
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
  function announce(message) {
    workflow.error = message
    if (workflow.noticeTimer) clearTimeout(workflow.noticeTimer)
    workflow.noticeTimer = setTimeout(() => {
      if (workflow.error === message) { workflow.error = ''; refresh() }
    }, 2400)
  }
  const refresh = () => { for (const render of workflow.panes) render() }
  async function request(operation, id) {
    const canApply = operation === 'current'
      ? () => Boolean(currentDirectoryReader(workflow))
      : isCurrent
    if (!canApply()) return
    if (workflow.busy) {
      if (operation === 'current') workflow.dirty = true
      return
    }
    workflow.error = ''
    workflow.busy = true
    refresh()
    try {
      const value = await app.workflowFiles(id ? { operation, id } : { operation })
      if (!canApply() || !workflow.panes.size || (operation === 'pick' && value === null)) return
      if (operation === 'download') download(value)
      else if (operation === 'preview') {
        workflow.selected = { ...value, id }
        workflow.previewOpen = true
        workflow.showLocalPreview?.()
        window.sourcePanelTabs?.activate?.(content.closest('.panel'), 'preview')
      }
      else if (operation === 'open') announce('已请求系统打开所选文件。')
      else if (operation === 'open-directory') announce('已在资源管理器中打开当前授权目录。')
      else if (operation === 'reveal') announce('已在文件夹中定位所选文件。')
      else {
        workflow.directory = value
        if (operation === 'pick' || operation === 'enter' || operation === 'up') workflow.previewOpen = true
        if (!value?.entries.some(item => item.id === workflow.selected?.id)) workflow.selected = null
      }
    } catch {
      if (!canApply()) return
      if (operation === 'current') {
        if (!workflow.directory) return
        workflow.directory = null
        workflow.selected = null
      }
      announce('无法访问所选目录或文件。请重新打开目录。')
      if (operation !== 'pick' && operation !== 'current') {
        try {
          const directory = await app.workflowFiles({ operation: 'current' })
          if (isCurrent()) {
            workflow.directory = directory
            workflow.selected = null
          }
        } catch { /* Retain the visible directory while a retry is possible. */ }
      }
    } finally {
      workflow.busy = false
      refresh()
      if (workflow.dirty) {
        workflow.dirty = false
        void currentDirectoryReader(workflow)?.()
      }
    }
  }
  const render = () => {
    const directory = workflow.directory
    const showLocal = Boolean(directory)
    const selected = workflow.selected
    area.hidden = !files && workflow.previewOpen === false
    body.hidden = !files && workflow.previewOpen === false
    status.textContent = workflow.error || (workflow.busy ? '正在读取…' : '')
    status.hidden = !status.textContent
    if (fileHeaderGroup) {
      if (panelTitle) panelTitle.textContent = '本地文件'
      fileHeaderPath.textContent = directory?.path || '尚未打开本地目录'
      fileHeaderPath.title = directory?.path || '等待通过系统目录选择器授权'
      fileHeaderOpen.disabled = workflow.busy
      fileHeaderUp.disabled = workflow.busy || !showLocal || !directory.canGoUp
    }
    header.replaceChildren()
    pathBar.replaceChildren()
    body.replaceChildren()
    header.hidden = files ? Boolean(fileHeaderGroup) : !workflow.selected
    pathBar.hidden = files || !showLocal
    body.dataset.listView = files ? (showLocal ? 'files' : 'files-empty') : !showLocal ? 'preview-empty' : selected ? 'preview' : 'cards'

    const title = document.createElement('span')
    title.className = 'tl-workflow-directory-path'
    const directoryName = directory?.path?.split(/[\\/]+/).filter(Boolean).at(-1) || directory?.path || '尚未打开本地目录'
    title.textContent = files ? (directory?.path || '尚未打开本地目录') : `📁 项目文件夹 · ${directoryName}`
    title.title = title.textContent
    header.append(title)
    const actions = document.createElement('div')
    actions.className = 'tl-workflow-directory-actions'
    if (files) {
      actions.append(button('打开', () => void request('pick'), workflow.busy))
      actions.append(button('上一级', () => void request('up'), workflow.busy || !showLocal || !directory.canGoUp))
      if (directory) actions.append(button('重读', () => void request('refresh'), workflow.busy))
      if (directory) actions.append(button('关闭目录', () => void request('revoke'), workflow.busy))
    } else {
      const close = button('× 关闭', () => { workflow.selected = undefined; refresh()
        window.sourcePanelTabs?.activate?.(content.closest('.panel'), 'files') }, workflow.busy)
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
      pathBar.append(tools)
      if (selected) {
        const selectedActions = document.createElement('div')
        selectedActions.className = 'tl-workflow-directory-selected-actions'
        selectedActions.append(button('复制路径', () => void copySelectedPath(), workflow.busy))
        selectedActions.append(button('系统打开', () => void request('open', selected.id), workflow.busy))
        selectedActions.append(button('在文件夹中显示', () => void request('reveal', selected.id), workflow.busy))
        selectedActions.append(button('下载', () => void request('download', selected.id), workflow.busy))
        pathBar.append(selectedActions)
      }
    }
    if (!showLocal) {
      disposePdfMount()
      if (files) {
        const empty = document.createElement('div')
        empty.className = 'tl-workflow-directory-preview-empty'
        const note = document.createElement('p')
        note.textContent = '选择本机文件夹，点击文件即可预览。'
        empty.append(note, button('选择文件夹', () => void request('pick'), workflow.busy))
        body.append(empty)
      } else {
        const empty = document.createElement('div')
        empty.className = 'tl-workflow-directory-preview-empty'
        const title = document.createElement('strong')
        title.textContent = '尚未选择文件'
        const note = document.createElement('p')
        note.textContent = '在「本地文件」中选择要预览的文件。'
        empty.append(title, note)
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
            ready.then(api => {
              if (pdfMount !== mounted || typeof api?.mount !== 'function') return
              mounted.dispose = api.mount(root, selected.preview.data, selected.name)
            }).catch(() => {
              if (pdfMount === mounted) root.textContent = 'PDF 预览组件加载失败。'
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
      for (const item of directory.entries) {
        const folder = item.kind === 'folder'
        const entry = button(item.name, () => void request(folder ? 'enter' : 'preview', item.id), workflow.busy)
        entry.className = files ? 'tl-workflow-directory-row' : 'tl-workflow-directory-card'
        entry.setAttribute('aria-current', String(item.id === selected?.id))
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
        if (!files) {
          const kind = document.createElement('span')
          kind.className = 'tl-workflow-directory-kind'
          kind.textContent = folder ? '文件夹' : '文件'
          entry.append(kind)
        } else {
          const modified = document.createElement('time')
          modified.className = 'tl-workflow-directory-row-modified'
          if (Number.isFinite(item.modifiedAt)) {
            modified.dateTime = new Date(item.modifiedAt).toISOString()
            modified.textContent = formatModified(item.modifiedAt)
          }
          entry.append(modified)
        }
        entries.append(entry)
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
    workflow.selected = null
    workflow.previewOpen = true
    void request('current')
  }
  workflow.currentReaders.set(isCurrent, () => request('current'))
  workflow.folderReaders.add(readProjectFolder)
  workflow.panes.add(render)
  render()
  if (firstPane) {
    void request('current')
  }
  return () => {
    workflow.currentReaders.delete(isCurrent)
    workflow.folderReaders.delete(readProjectFolder)
    workflow.panes.delete(render)
    disposePdfMount()
    if (!workflow.panes.size) clearTimeout(workflow.noticeTimer)
    area.remove()
    content.classList.remove('tl-workflow-directory-host')
    if (fileHeaderGroup) fileHeaderGroup.remove()
    panelHeader?.classList.remove('tl-file-companion-header')
    if (onFileHeaderMenuAction) content.closest('.panel')?.removeEventListener('workflow-files-menu-action', onFileHeaderMenuAction)
    panelHeader?.classList.remove('tl-workflow-file-header')
    if (panelTitle && previousPanelTitle !== undefined) panelTitle.textContent = previousPanelTitle
  }
}

{
  const workflows = new Map()
  const renderers = window.enterprisePanelRenderers
  const bridge = window.enterpriseWorkbench
  const revalidateDirectories = () => {
    for (const workflow of workflows.values()) void currentDirectoryReader(workflow)?.()
  }
  const stopFolder = bridge.onWorkflowFolderChanged(sceneId => {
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
      workflowFiles: request => bridge.localFiles(sceneId, request),
    }, workflow, local, view, () => live && local.isConnected)
    if (!panel.enterpriseFileRoute) return dispose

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

    function dispose() {
      live = false
      if (view === 'preview') delete workflow.showLocalPreview
      cleanup()
      local.remove()
      if (!workflow.panes.size) {
        workflows.delete(sceneId)
        if (!workflows.size) window.removeEventListener('focus', revalidateDirectories)
      }
    }

    return () => {
      if (stopDelivery) stopDelivery()
      stopFolderDisplay()
      remoteCleanup()
      remote.remove()
      toggle.remove()
      header?.classList.remove('enterprise-local-route-active')
      dispose()
    }
  }
}
