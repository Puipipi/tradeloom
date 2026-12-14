import { NODE_W, NODE_H, NODE_APPEARANCE, workflowNodeGroup, edgePath } from './dsh-workflow-geometry.js'

const root = document.querySelector('.workbench-workflow .tl-wf')
const surface = root.querySelector('.tl-wf-surface')
const layer = root.querySelector('.tl-wf-layer')
const edgeLayer = layer.querySelector('svg')
const zoomReset = root.querySelector('[data-zoom="reset"]')
const counts = root.querySelector('.tl-wf-counts')
const graph = JSON.parse(document.getElementById('workbench-workflow-data').textContent)
const { nodes, edges } = graph
const view = { x: 0, y: 0, scale: 1 }
const SVG = 'http://www.w3.org/2000/svg'
const editUrl = root.dataset.editUrl
const editor = root.querySelector('.workbench-node-editor')
const message = root.querySelector('[data-node-message]')
const editorMessage = editor?.querySelector('[data-editor-message]')
const removeButton = root.querySelector('[data-remove-node]')
let saving = false
let linking
let linkDrag
let edgePaths
let nodeElements
let floatingEditor
const staleEditor = '工作流已更新。请关闭编辑器，刷新画布后重新编辑。'

function element(tag, className, label) {
  const item = document.createElement(tag)
  if (className) item.className = className
  if (label) item.textContent = label
  return item
}

const agentFallback = { icon: '◎', color: '#356fc4', label: '助手' }

function markdownValue(value) {
  return String(value ?? '').replace(/\\/g, '\\\\').replace(/[|`*_{}\[\]<>#]/g, '\\$&')
    .replace(/\r\n?/g, '\n').replace(/\n/g, '<br>')
}

function workflowMarkdown() {
  const title = root.querySelector('.tl-wf-tabs [aria-current="page"]').title
  const lines = [`# ${markdownValue(title)}`, '', '## 节点']
  if (!nodes.length) lines.push('- （空）')
  for (const node of nodes) {
    const { label } = NODE_APPEARANCE[node.kind] ?? agentFallback
    lines.push(`- **${markdownValue(node.title)}**（${markdownValue(label)}）`)
  }
  lines.push('', '## 连线与依赖')
  if (!edges.length) lines.push('- （空）')
  for (const [start, end] of edges) {
    lines.push(`- ${markdownValue(nodes[start].title)} → ${markdownValue(nodes[end].title)}`)
  }
  return lines.join('\n')
}

async function copyWorkflowMarkdown() {
  try {
    const clipboard = root.ownerDocument.defaultView.navigator.clipboard
    if (typeof clipboard?.writeText !== 'function') throw new Error('当前窗口未提供剪贴板写入能力')
    await clipboard.writeText(workflowMarkdown())
    reportStatus('工作流 Markdown 已复制到剪贴板。')
  } catch (error) {
    reportStatus(`复制工作流 Markdown 失败：${error?.message || '剪贴板不可用'}`)
  }
}

function makeEdge([start, end]) {
  const edge = document.createElementNS(SVG, 'path')
  edge.setAttribute('class', 'tl-wf-edge')
  edge.setAttribute('d', edgePath(nodes[start], nodes[end]))
  if (editUrl) {
    edge.dataset.edgeFrom = start
    edge.dataset.edgeTo = end
    edge.setAttribute('tabindex', '0')
    edge.setAttribute('role', 'button')
    edge.setAttribute('aria-label', `删除连线：${nodes[start].title} → ${nodes[end].title}`)
    const title = document.createElementNS(SVG, 'title')
    title.textContent = '双击删除连线'
    edge.append(title)
    const remove = async () => {
      if (await saveGraph('remove-edge', { edge_from: start, edge_to: end })) surface.focus()
    }
    edge.addEventListener('dblclick', remove)
    edge.addEventListener('keydown', event => {
      if (!['Delete', 'Enter', ' '].includes(event.key)) return
      event.preventDefault()
      remove()
    })
  }
  edgeLayer.append(edge)
  return edge
}

function makePort(index, direction) {
  const port = element(editUrl ? 'button' : 'span', 'tl-wf-port is-' + direction)
  if (!editUrl) return port
  port.type = 'button'
  port.dataset.port = direction
  const label = direction === 'out' ? '拖到另一个节点上连线' : '连接所选输出端口'
  port.title = label
  port.setAttribute('aria-label', `${nodes[index].title}：${direction === 'out' ? '输出端口' : '输入端口'}`)
  if (direction === 'out') port.setAttribute('aria-pressed', 'false')
  port.addEventListener('click', event => {
    if (saving) return
    if (direction === 'in') connect(index)
    else if (event.detail === 0) selectOutput(linking === index ? null : index)
  })
  if (direction === 'out') port.addEventListener('pointerdown', event => {
    if (!event.isPrimary || event.button !== 0 || saving) return
    selectOutput(index)
    linkDrag = { id: event.pointerId, x: event.clientX, y: event.clientY }
    port.setPointerCapture(event.pointerId)
  })
  return port
}

function makeNode(node, index) {
  const look = NODE_APPEARANCE[node.kind] ?? agentFallback
  const item = element('div', 'tl-wf-node')
  if (editUrl) {
    item.dataset.nodeIndex = index
    item.dataset.nodeKind = node.kind
    item.setAttribute('role', 'group')
    item.setAttribute('aria-label', `${node.title}，${look.label}`)
    item.tabIndex = 0
    item.title = '双击编辑节点名称'
    item.addEventListener('dblclick', event => {
      if (!event.target.closest('[data-port]')) openEditor(index)
    })
    item.addEventListener('keydown', event => {
      if (event.target !== item || !['Enter', ' '].includes(event.key)) return
      event.preventDefault()
      openEditor(index)
    })
  }
  Object.assign(item.style, {
    left: node.x + 'px', top: node.y + 'px', width: NODE_W + 'px', height: NODE_H + 'px',
  })
  item.style.setProperty('--tl-wf-color', look.color)
  item.style.setProperty('--tl-wf-category-color', workflowNodeGroup(node.kind).color)
  const bar = element('span', 'tl-wf-node-category-bar')
  const icon = element('span', 'tl-wf-icon', look.icon)
  icon.setAttribute('aria-hidden', 'true')
  const text = element('span', 'tl-wf-text')
  text.append(element('strong', '', node.title), element('small', '', look.label))
  item.append(bar, icon, text)
  if (node.kind !== 'input') item.append(makePort(index, 'in'))
  if (node.kind !== 'output') item.append(makePort(index, 'out'))
  layer.append(item)
  return item
}

function renderGraph() {
  edgeLayer.replaceChildren()
  edgePaths = edges.map(makeEdge)
  nodeElements?.forEach(node => node.remove())
  nodeElements = nodes.map(makeNode)
  root.querySelectorAll('[data-add-node]').forEach(button => {
    button.disabled = nodes.length >= Number(root.dataset.maxNodes)
  })
  paint()
}

function updateNode(index, node) {
  nodes[index] = node
  const item = nodeElements[index]
  item.style.left = node.x + 'px'
  item.style.top = node.y + 'px'
  item.querySelector('strong').textContent = node.title
  const label = (NODE_APPEARANCE[node.kind] ?? agentFallback).label
  item.setAttribute('aria-label', `${node.title}，${label}`)
  item.querySelectorAll('[data-port]').forEach(port => {
    port.setAttribute('aria-label', `${node.title}：${port.dataset.port === 'out' ? '输出端口' : '输入端口'}`)
  })
  edges.forEach(([start, end], edgeIndex) => {
    if (start === index || end === index) {
      edgePaths[edgeIndex].setAttribute('d', edgePath(nodes[start], nodes[end]))
      edgePaths[edgeIndex].setAttribute('aria-label', `删除连线：${nodes[start].title} → ${nodes[end].title}`)
    }
  })
}

function reportStatus(text) {
  message.hidden = !text || Boolean(editor?.open)
  message.textContent = message.hidden ? '' : text
  if (editorMessage) {
    editorMessage.hidden = !text || !editor.open
    editorMessage.textContent = editorMessage.hidden ? '' : text
  }
}

async function save(operation, change, values, status = reportStatus) {
  if (saving) return null
  saving = true
  root.setAttribute('aria-busy', 'true')
  status('')
  const csrf = root.querySelector('[name="csrfmiddlewaretoken"]').value
  try {
    const body = new URLSearchParams({
      csrfmiddlewaretoken: csrf, operation, revision: root.dataset.revision, change, ...values,
    })
    const response = await fetch(editUrl, { method: 'POST', body, redirect: 'error' })
    const result = await response.json()
    if (!response.ok) {
      status(result.error || '未能保存画布。')
      return null
    }
    root.dataset.revision = result.revision
    return result
  } catch {
    status('未能保存画布。请刷新画布后重试。')
    return null
  } finally {
    saving = false
    root.removeAttribute('aria-busy')
  }
}

async function saveNode(index, change, values) {
  const result = await save('edit-node', change, { index, ...values })
  if (result) updateNode(index, result.node)
  return Boolean(result)
}

async function saveGraph(change, values = {}) {
  if (drag || linkDrag) return false
  selectOutput(null)
  const result = await save('edit-graph', change, values)
  if (!result) return false
  replaceGraph(result.graph)
  return true
}

function replaceGraph(next) {
  selectOutput(null)
  nodes.splice(0, nodes.length, ...next.nodes)
  edges.splice(0, edges.length, ...next.edges)
  renderGraph()
}

const preview = document.createElementNS(SVG, 'path')
preview.setAttribute('class', 'tl-wf-edge is-preview')
preview.setAttribute('aria-hidden', 'true')

function selectOutput(index) {
  if (linking != null) nodeElements[linking]?.querySelector('[data-port="out"]')?.setAttribute('aria-pressed', 'false')
  linking = index
  if (index == null) preview.remove()
  else nodeElements[index].querySelector('[data-port="out"]').setAttribute('aria-pressed', 'true')
}

async function connect(end) {
  const start = linking
  if (start == null) return
  if (await saveGraph('add-edge', { edge_from: start, edge_to: end })) {
    nodeElements[end].querySelector('[data-port="in"]').focus({ preventScroll: true })
  }
}

function openEditor(index) {
  if (saving || editor.open) return
  if (/\bElectron\//.test(navigator.userAgent)) {
    if (floatingEditor && !floatingEditor.window.closed) {
      floatingEditor.window.focus()
      return
    }
    const revision = root.dataset.revision
    const url = new URL(editUrl, location.href)
    url.searchParams.set('node', index)
    url.searchParams.set('revision', revision)
    const child = window.open(url.href, '_blank', 'popup')
    floatingEditor = child ? { window: child, index, revision } : undefined
    if (child) return
  }
  editor.dataset.nodeIndex = index
  editor.dataset.revision = root.dataset.revision
  editor.querySelector('input').value = nodes[index].title
  editor.querySelector('textarea').value = nodes[index].description || ''
  removeButton.disabled = nodes.length <= 1
  const scroll = { x: window.scrollX, y: window.scrollY }
  editor.show()
  window.scrollTo(scroll.x, scroll.y)
  reportStatus('')
}

async function applyEditorChange(index, revision, change, title, description, status) {
  if (revision !== root.dataset.revision) {
    status(staleEditor)
    return false
  }
  if (saving || drag?.original || linkDrag) {
    status('请等待当前画布编辑完成后重试。')
    return false
  }
  const result = change === 'rename'
    ? await save('edit-node', change, { index, node_title: title, description }, status)
    : await save('edit-graph', change, { index }, status)
  if (!result) return false
  if (change === 'rename') updateNode(index, result.node)
  else replaceGraph(result.graph)
  return true
}

async function acceptEditorChange(event) {
  const active = floatingEditor
  if (!active || event.source !== active.window || event.origin !== location.origin) return
  const data = event.data
  if (data?.type !== 'workflow-node-change' || data.index !== active.index
      || data.revision !== active.revision
      || !['rename', 'remove-node'].includes(data.change)
      || (data.change === 'rename' && (typeof data.title !== 'string' || data.title.length > 80
        || typeof data.description !== 'string' || data.description.length > 500))) return
  let error = ''
  const saved = await applyEditorChange(data.index, data.revision, data.change, data.title, data.description,
    text => { error = text })
  if (floatingEditor !== active || active.window.closed) return
  active.window.postMessage({
    type: 'workflow-node-result', index: active.index, revision: active.revision, saved, error,
  }, event.origin)
}

if (editor) {
  window.addEventListener('message', acceptEditorChange)
  window.addEventListener('pagehide', () => floatingEditor?.window.close())
  const form = editor.querySelector('form')
  const apply = change => applyEditorChange(
    Number(editor.dataset.nodeIndex), editor.dataset.revision, change,
    form.elements.node_title.value, form.elements.description.value, reportStatus)
  form.addEventListener('submit', async event => {
    event.preventDefault()
    if (await apply('rename')) closeEditor()
  })
  function closeEditor() {
    const restoreFocus = editor.contains(document.activeElement)
    editor.close()
    if (restoreFocus) (nodeElements[Number(editor.dataset.nodeIndex)] || surface).focus({ preventScroll: true })
  }
  editor.querySelector('[data-node-cancel]').addEventListener('click', closeEditor)
  editor.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !event.isComposing) {
      event.preventDefault()
      closeEditor()
    }
  })
  removeButton.addEventListener('click', async () => {
    if (await apply('remove-node')) closeEditor()
  })
}

function paint(resting = true) {
  // Snap only the rendered offsets. Keep the zoom pivot and drag math unrounded.
  const ratio = root.ownerDocument.defaultView.devicePixelRatio || 1
  const pixel = value => resting ? Math.round(value * ratio) / ratio : value
  layer.style.transform = 'translate(' + pixel(view.x) + 'px, ' + pixel(view.y) + 'px) scale(' + view.scale + ')'
  const percentage = Math.round(view.scale * 100) + '%'
  zoomReset.textContent = percentage
  counts.textContent = '节点 ' + nodes.length + ' · 连线 ' + edges.length + ' · ' + percentage
}

let initialObserver
function cancelInitialFit() {
  initialObserver?.disconnect()
  initialObserver = undefined
}

function fit(initial = false) {
  if (!initial || !nodes.length) cancelInitialFit()
  if (!nodes.length) return
  const { width, height } = surface.getBoundingClientRect()
  if (width <= 0 || height <= 0) {
    if (initial && !initialObserver) {
      initialObserver = new ResizeObserver(() => { if (initialObserver) fit(true) })
      initialObserver.observe(surface)
    }
    return
  }
  cancelInitialFit()
  const left = Math.min(...nodes.map(node => node.x)) - 8
  const right = Math.max(...nodes.map(node => node.x)) + NODE_W + 8
  const top = Math.min(...nodes.map(node => node.y)) - 8
  // The original backward edge travels below same-row nodes.
  const hasBackwardEdges = edges.some(([a, b]) => nodes[b].x < nodes[a].x + NODE_W)
  const bottom = Math.max(...nodes.map(node => node.y)) + NODE_H + (hasBackwardEdges ? 48 : 8)
  const available = Math.min((width - 32) / (right - left), (height - 32) / (bottom - top))
  // Open at reading size. Explicit Fit remains the full-graph overview.
  const scale = initial ? Math.min(1, Math.max(.9, available)) : Math.min(1.6, Math.max(.05, available))
  const entry = nodes.find(node => node.kind === 'input') || nodes[0]
  function offset(size, start, end, anchor) {
    if (!initial || (end - start) * scale <= size - 32) return (size - (end + start) * scale) / 2
    // A sparse graph may have nothing at its midpoint. Keep a real node in view.
    return Math.max(size - 16 - end * scale, Math.min(16 - start * scale, size / 2 - anchor * scale))
  }
  Object.assign(view, {
    x: offset(width, left, right, entry.x + NODE_W / 2),
    y: offset(height, top, bottom, entry.y + NODE_H / 2),
    scale,
  })
  paint()
}

function zoom(scale, x = surface.clientWidth / 2, y = surface.clientHeight / 2) {
  cancelInitialFit()
  const next = Math.min(2, Math.max(.05, scale))
  view.x = x - (x - view.x) * next / view.scale
  view.y = y - (y - view.y) * next / view.scale
  view.scale = next
  paint()
}

let drag
surface.addEventListener('pointerdown', event => {
  if (!event.isPrimary || event.button !== 0) return
  if (event.target.closest('[data-port], [data-edge-from]')) return
  selectOutput(null)
  const target = event.target.closest('.tl-wf-node[data-node-index]')
  if (target) {
    if (saving) return
    const index = Number(target.dataset.nodeIndex)
    target.focus({ preventScroll: true })
    drag = {
      id: event.pointerId, index, original: nodes[index], startX: event.clientX, startY: event.clientY,
      scale: view.scale, moved: false,
    }
    target.setPointerCapture(event.pointerId)
    return
  }
  surface.focus()
  drag = { id: event.pointerId, offsetX: event.clientX - view.x, offsetY: event.clientY - view.y }
  surface.setPointerCapture(event.pointerId)
})
surface.addEventListener('pointermove', event => {
  if (linkDrag?.id === event.pointerId) {
    const { left, top } = surface.getBoundingClientRect()
    preview.setAttribute('d', edgePath(nodes[linking], {
      x: (event.clientX - left - view.x) / view.scale,
      y: (event.clientY - top - view.y) / view.scale - NODE_H / 2,
    }))
    edgeLayer.append(preview)
    return
  }
  if (drag?.id !== event.pointerId) return
  if (drag.original) {
    const dx = event.clientX - drag.startX
    const dy = event.clientY - drag.startY
    if (!drag.moved && Math.hypot(dx, dy) < 4) return
    drag.moved = true
    const coordinate = value => Math.max(-100000, Math.min(100000, Math.round(value)))
    updateNode(drag.index, {
      ...drag.original,
      x: coordinate(drag.original.x + dx / drag.scale),
      y: coordinate(drag.original.y + dy / drag.scale),
    })
    return
  }
  cancelInitialFit()
  view.x = event.clientX - drag.offsetX
  view.y = event.clientY - drag.offsetY
  paint(false)
})
surface.addEventListener('pointerup', async event => {
  if (linkDrag?.id === event.pointerId) {
    const travelled = Math.hypot(event.clientX - linkDrag.x, event.clientY - linkDrag.y) >= 4
    linkDrag = null
    preview.remove()
    if (!travelled) return
    const target = document.elementFromPoint(event.clientX, event.clientY)?.closest('[data-node-index]')
    if (target?.querySelector('[data-port="in"]') && Number(target.dataset.nodeIndex) !== linking) {
      await connect(Number(target.dataset.nodeIndex))
    } else {
      selectOutput(null)
    }
    return
  }
  if (drag?.id !== event.pointerId) return
  const { index, original, moved } = drag
  drag = null
  if (!original) return paint()
  if (!moved) return
  const { x, y } = nodes[index]
  if (x === original.x && y === original.y) return
  if (!await saveNode(index, 'move', { x, y })) updateNode(index, original)
})
surface.addEventListener('lostpointercapture', event => {
  if (linkDrag?.id === event.pointerId) {
    linkDrag = null
    selectOutput(null)
  }
  if (drag?.id !== event.pointerId) return
  if (!drag.original) paint()
  if (drag.moved) updateNode(drag.index, drag.original)
  drag = null
})
surface.addEventListener('wheel', event => {
  event.preventDefault()
  if (drag?.original || linkDrag) return
  const bounds = surface.getBoundingClientRect()
  zoom(view.scale * (event.deltaY < 0 ? 1.1 : .9), event.clientX - bounds.left, event.clientY - bounds.top)
}, { passive: false })
surface.addEventListener('keydown', event => {
  if (event.key === 'Escape' && linking != null) {
    linkDrag = null
    selectOutput(null)
    return
  }
  if (event.target !== surface) return
  const offset = { ArrowLeft: [32, 0], ArrowRight: [-32, 0], ArrowUp: [0, 32], ArrowDown: [0, -32] }[event.key]
  if (!offset) return
  event.preventDefault()
  cancelInitialFit()
  view.x += offset[0]
  view.y += offset[1]
  paint()
})

const createWithNode = root.querySelector('[data-create-with-node]')
if (createWithNode) {
  let submitting = false
  createWithNode.addEventListener('submit', event => {
    if (submitting) event.preventDefault()
    submitting = true
  })
  window.addEventListener('pageshow', event => { if (event.persisted) submitting = false })
}

const reload = root.querySelector('[data-reload]')
const canReload = () => !saving && !drag && !linkDrag && !editor?.open
  && (!floatingEditor || floatingEditor.window.closed)
const renameTab = root.querySelector('[data-rename-tab]')
if (renameTab) {
  const renameForm = root.querySelector('[data-tab-rename]')
  const titleInput = renameForm.elements.title
  let pendingRename
  const beginRename = () => {
    if (saving || drag || linkDrag) return
    reportStatus('')
    titleInput.value = renameTab.title
    renameTab.hidden = true
    renameForm.hidden = false
    titleInput.focus()
    titleInput.select()
  }
  const finishRename = () => {
    const restoreFocus = document.activeElement === titleInput
    renameForm.hidden = true
    renameTab.hidden = false
    if (restoreFocus) renameTab.focus()
  }
  renameTab.addEventListener('click', event => {
    if (event.button === 0 && !event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
      event.preventDefault()
    }
  })
  renameTab.addEventListener('dblclick', beginRename)
  renameTab.addEventListener('keydown', event => {
    if (event.key !== 'F2') return
    event.preventDefault()
    beginRename()
  })
  titleInput.addEventListener('keydown', event => {
    if (event.isComposing || event.key !== 'Escape' || titleInput.readOnly) return
    event.preventDefault()
    reportStatus('')
    finishRename()
  })
  const submitRename = async () => {
    if (renameForm.hidden) return true
    if (saving || drag || linkDrag) {
      reportStatus('请等待当前画布编辑完成后再保存名称。')
      return false
    }
    if (titleInput.value === renameTab.title) {
      finishRename()
      return true
    }
    titleInput.readOnly = true
    const result = await save('rename-canvas', '', { title: titleInput.value })
    titleInput.readOnly = false
    if (!result) return false
    renameTab.title = result.title
    renameTab.textContent = result.title
    finishRename()
    reportStatus('工作流名称已保存。')
    return true
  }
  const saveRename = () => {
    pendingRename ??= submitRename().finally(() => { pendingRename = undefined })
    return pendingRename
  }
  renameForm.addEventListener('submit', event => {
    event.preventDefault()
    saveRename()
  })
  titleInput.addEventListener('blur', () => {
    if (!renameForm.hidden) saveRename()
  })
  let navigating = false
  const navigateAfterRename = async action => {
    if (navigating) return
    if (renameForm.hidden) {
      action()
      return
    }
    navigating = true
    const saved = await saveRename()
    navigating = false
    if (saved) action()
  }
  root.addEventListener('click', event => {
    const link = event.target.closest('.tl-wf-tabs a[href], .tl-wf-toolbar a[href]')
    if (!link || link === renameTab || renameForm.hidden || event.defaultPrevented ||
        event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
    event.preventDefault()
    navigateAfterRename(() => location.assign(link.href))
  })
  reload.addEventListener('click', () => {
    if (canReload()) navigateAfterRename(() => { if (canReload()) location.reload() })
  })
  const createForm = root.querySelector('.tl-wf-new-workflow').form
  createForm.addEventListener('submit', event => {
    if (renameForm.hidden) return
    event.preventDefault()
    navigateAfterRename(() => createForm.requestSubmit(event.submitter))
  })
} else {
  reload.addEventListener('click', () => { if (canReload()) location.reload() })
}
root.querySelector('[data-fit]').addEventListener('click', () => fit())
root.querySelector('[data-arrange]')?.addEventListener('click', () => saveGraph('arrange'))
root.querySelector('[data-copy-markdown]').addEventListener('click', copyWorkflowMarkdown)
root.querySelectorAll('[data-add-node]').forEach(button => {
  button.addEventListener('click', async () => {
    if (await saveGraph('add-node', { kind: button.dataset.addNode })) {
      const menu = button.closest('details')
      menu.open = false
      menu.querySelector('summary').focus()
    }
  })
})
root.querySelector('[data-zoom="in"]').addEventListener('click', () => zoom(view.scale * 1.1))
root.querySelector('[data-zoom="out"]').addEventListener('click', () => zoom(view.scale / 1.1))
zoomReset.addEventListener('click', () => zoom(1))
renderGraph()
if (root.querySelector('.tl-wf-tabs a[aria-current="page"]')) fit(true)
