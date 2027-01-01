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
const starter = !editUrl && nodes.length === 1 && !edges.length && nodes[0].kind === 'input'
const editor = root.querySelector('.workbench-node-editor')
const message = root.querySelector('[data-node-message]')
const editorMessage = editor?.querySelector('[data-editor-message]')
const removeButton = root.querySelector('[data-remove-node]')
const undoDelete = root.querySelector('[data-undo-delete]')
let saving = false
let refreshRequired = false
const refreshNotice = '画布已保存，请刷新画布查看最新内容。'
let edgeProgress = ''
let linking
let linkDrag
let connectedEdges
let edgePaths
let nodeElements
let floatingEditor
let locateAdded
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

// Use the board's one-based positions, never node descriptions or storage IDs.
function stepLabels() {
  const key = title => title.normalize().replace(/\s+/g, ' ')
  const counts = new Map()
  for (const { title } of nodes) {
    const name = key(title)
    counts.set(name, (counts.get(name) || 0) + 1)
  }
  const numbered = (node, index) => `节点 ${index + 1} · ${node.title}`
  const labels = nodes.map((node, index) =>
    counts.get(key(node.title)) > 1 ? numbered(node, index) : node.title)
  // A literal title may itself match a generated label.
  return new Set(labels.map(key)).size === labels.length ? labels : nodes.map(numbered)
}

function workflowMarkdown() {
  const labels = stepLabels()
  const title = root.querySelector('.tl-wf-tabs [aria-current="page"]').title
  const lines = [`# ${markdownValue(title)}`, '', '## 节点']
  if (!nodes.length) lines.push('- （空）')
  for (const [index, node] of nodes.entries()) {
    const { label } = NODE_APPEARANCE[node.kind] ?? agentFallback
    lines.push(`- **${markdownValue(labels[index])}**（${markdownValue(label)}）`)
  }
  lines.push('', '## 连线与依赖')
  if (!edges.length) lines.push('- （空）')
  for (const [start, end] of edges) {
    lines.push(`- ${markdownValue(labels[start])} → ${markdownValue(labels[end])}`)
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
    const title = document.createElementNS(SVG, 'title')
    title.textContent = '双击删除连线'
    edge.append(title)
    const remove = async () => {
      if (!await saveGraph('remove-edge', { edge_from: start, edge_to: end })) return
      // Do not steal focus from a control chosen while the save was pending.
      if (document.activeElement === edge || document.activeElement === document.body) surface.focus()
    }
    // Chromium otherwise selects nearby hint text before the double click.
    edge.addEventListener('mousedown', event => {
      if (event.button === 0 && event.detail === 2) event.preventDefault()
    })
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
  if (direction === 'out') port.setAttribute('aria-pressed', 'false')
  port.addEventListener('click', event => {
    if (saving) return
    if (direction === 'in') connect(index)
    else if (event.detail === 0) selectOutput(linking === index ? null : index)
  })
  if (direction === 'out') port.addEventListener('pointerdown', event => {
    if (!event.isPrimary || event.button !== 0 || saving || drag || linkDrag) return
    port.setPointerCapture(event.pointerId)
    selectOutput(index)
    linkDrag = {
      id: event.pointerId, x: event.clientX, y: event.clientY,
      blocked: blockedReceivers(index), target: null,
    }
  })
  return port
}

// This is a structural diagram. Captions describe the saved step, never its execution.
function nodeCaption(node, label) {
  const description = node.description?.trim()
  if (description) return description
  if (node.title !== label) return label
  return ({
    input: editUrl ? '双击填写起始资料' : '从内容或模板开始',
    review: '双击填写核对要求',
    output: '双击填写交付要求',
  })[node.kind] || '双击查看步骤'
}

// Walk only the incident edges, even on a long diagram. Focus wins back its
// highlight on pointer leave. These hints never mutate the graph or its zoom.
function traceNeighbors(item, index) {
  function mark(attribute, on) {
    if (nodeElements[index] !== item) return
    for (const i of connectedEdges[index]) {
      if (on) edgePaths[i].setAttribute(attribute, '')
      else edgePaths[i].removeAttribute(attribute)
    }
  }
  item.addEventListener('pointerenter', () => mark('data-near-pointer', true))
  item.addEventListener('pointerleave', () => mark('data-near-pointer', false))
  item.addEventListener('focusin', () => mark('data-near-focus', true))
  item.addEventListener('focusout', () => mark('data-near-focus', false))
}

// The draft projection has topology, not execution results. Never copy user
// text, paths, identifiers, tool arguments or the ticket into the preview.
function installNodePreview(panel) {
  if (!panel) return
  const heading = panel.querySelector('[data-step-heading]')
  const content = panel.querySelector('[data-step-content]')
  const pin = panel.querySelector('[data-step-pin]')
  const canvasId = root.dataset.canvasId
  let revision = root.dataset.revision
  let active, timer, stale = false, restoring = false, moved = false
  const number = i => String(i + 1).padStart(2, '0')
  const kind = i => (NODE_APPEARANCE[nodes[i].kind] ?? agentFallback).label
  const label = i => number(i) + ' · ' + kind(i)
  const available = () => !stale && !root.inert && !surface.inert && !refreshRequired && !saving &&
    !drag && !linkDrag && linking == null && !dismissNodeMenu && !editor?.open &&
    !(floatingEditor && !floatingEditor.window.closed) && canvasId === root.dataset.canvasId &&
    revision === root.dataset.revision
  function close(restore = false) {
    clearTimeout(timer)
    if (!active) return
    const { index, item } = active
    active = undefined
    panel.hidden = true
    content.replaceChildren()
    delete item.dataset.previewed
    item.setAttribute('aria-expanded', 'false')
    for (const i of connectedEdges[index]) edgePaths[i].removeAttribute('data-preview-edge')
    if (restore && item.isConnected) {
      restoring = true
      item.focus({ preventScroll: true })
      restoring = false
    }
  }
  function position() {
    if (!active || panel.hidden) return
    const box = panel.parentElement.getBoundingClientRect()
    if (!box.width || !box.height) return close()
    const rect = active.item.getBoundingClientRect()
    const gap = 12, pad = 6
    const w = panel.offsetWidth, h = panel.offsetHeight
    const left = rect.left - box.left, top = rect.top - box.top
    const right = left + rect.width, bottom = top + rect.height
    let x = right + gap, y = top + (rect.height - h) / 2
    if (x + w > box.width - pad) {
      if (left >= w + gap + pad) x = left - gap - w
      else {
        x = left + (rect.width - w) / 2
        y = box.height - bottom >= top ? bottom + gap : top - h - gap
        // A hover must not cover the only pointer target in a small pane.
        if ((active.mode === 'hover' || active.mode === 'focus') &&
            (y < pad || y + h > box.height - pad)) return close()
      }
    }
    const clamp = (v, max) => Math.round(Math.max(pad, Math.min(v, max - pad))) + 'px'
    panel.style.left = clamp(x, box.width - w)
    panel.style.top = clamp(y, box.height - h)
  }
  function setMode(mode) {
    active.mode = mode
    active.item.dataset.previewed = panel.dataset.mode = mode
    pin.setAttribute('aria-pressed', String(mode === 'pinned'))
    pin.textContent = mode === 'pinned' ? '取消固定' : '固定'
    position()
  }
  function related(title, list, empty) {
    const group = element('div', 'wf-step-links')
    group.append(element('strong', '', title + ' · ' + list.length))
    if (!list.length) group.append(element('span', '', empty))
    for (const i of list) {
      const link = element('button', '', label(i))
      link.type = 'button'
      link.dataset.stepTarget = i
      link.setAttribute('aria-label', '定位' + title + '节点 ' + label(i))
      group.append(link)
    }
    content.append(group)
  }
  function show(index, mode) {
    clearTimeout(timer)
    if (!available() || !nodes[index]) return
    if (active?.mode === 'pinned') {
      if (mode !== 'selected') return
      mode = 'pinned'
    }
    if (active?.index === index) {
      if (mode === 'selected' || mode === 'pinned' || active.mode === 'hover') setMode(mode)
      return
    }
    close()
    const node = nodes[index], item = nodeElements[index]
    active = { index, item, mode }
    const incoming = [], outgoing = []
    for (const i of connectedEdges[index]) {
      const [from, to] = edges[i]
      if (from === index) outgoing.push(to)
      else incoming.push(from)
      edgePaths[i].setAttribute('data-preview-edge', from === index ? 'out' : 'in')
    }
    const group = workflowNodeGroup(node.kind)
    panel.dataset.group = group.id
    heading.textContent = '节点 ' + label(index)
    const config = element('div', 'wf-step-config')
    const state = incoming.length + outgoing.length ? '已连线' : '未连线'
    const length = Array.from(node.description?.trim() || '').length
    config.append(element('span', '', group.label), element('span', '', state),
      element('span', '', length ? '说明 ' + length + ' 字' : '未填说明'))
    content.append(config)
    related('上游输入', incoming, node.kind === 'input' ? '起始节点' : '未连接上游')
    related('下游输出', outgoing, node.kind === 'output' ? '交付节点' : '未连接下游')
    item.setAttribute('aria-expanded', 'true')
    panel.hidden = false
    panel.scrollTop = 0
    setMode(mode)
  }
  function leave() {
    clearTimeout(timer)
    if (active?.mode === 'hover') timer = setTimeout(() => close(), 220)
  }
  function bind(item, index) {
    item.dataset.stepNumber = number(index)
    item.dataset.group = workflowNodeGroup(nodes[index].kind).id
    item.setAttribute('aria-controls', panel.id)
    item.setAttribute('aria-expanded', 'false')
    item.setAttribute('aria-keyshortcuts', 'Space Enter Shift+F10')
    item.setAttribute('aria-describedby', 'wf-node-keys')
    item.addEventListener('pointerenter', event => {
      if (event.pointerType === 'touch' || active?.mode === 'pinned' || active?.mode === 'selected' ||
          active?.mode === 'focus' || !available()) return
      clearTimeout(timer)
      timer = setTimeout(() => show(index, 'hover'), 230)
    })
    item.addEventListener('pointerleave', leave)
    item.addEventListener('focus', () => {
      if (!restoring && item.matches(':focus-visible') && active?.mode !== 'pinned') show(index, 'focus')
    })
    item.addEventListener('blur', event => {
      if (active?.index === index && active.mode === 'focus' && !panel.contains(event.relatedTarget)) close()
    })
    item.addEventListener('pointerdown', event => {
      moved = false
      clearTimeout(timer)
      if (event.target.closest('[data-port],[data-local-node-file]')) close()
    })
    item.addEventListener('click', event => {
      if ((moved && event.detail) || event.detail > 1 || event.target.closest('[data-port],[data-local-node-file]')) return
      if (nodeElements[index] === item) show(index, 'selected')
    })
    item.addEventListener('keydown', event => {
      if (event.target !== item || event.key !== ' ' || event.repeat) return
      event.preventDefault()
      if (!available()) return
      show(index, 'selected')
      pin.focus({ preventScroll: true })
    })
  }
  panel.addEventListener('pointerenter', () => clearTimeout(timer))
  panel.addEventListener('pointerleave', leave)
  panel.addEventListener('focusin', () => {
    clearTimeout(timer)
    if (active?.mode === 'hover') setMode('focus')
  })
  panel.addEventListener('focusout', event => {
    if (active?.mode === 'focus' && !panel.contains(event.relatedTarget)) close()
  })
  panel.addEventListener('click', event => {
    const button = event.target.closest('button')
    if (!button || !active) return
    if (button.hasAttribute('data-step-close')) return close(true)
    if (!available()) return close()
    if (button === pin) return setMode(active.mode === 'pinned' ? 'selected' : 'pinned')
    const { index } = active
    if (button.hasAttribute('data-step-edit')) {
      close(true)
      openEditor(index)
    } else {
      const next = button.hasAttribute('data-step-center') ? index : Number(button.dataset.stepTarget)
      if (!nodes[next]) return
      centerNode(next, view.scale)
      show(next, 'selected')
    }
  })
  root.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || event.isComposing || event.defaultPrevented) return
    clearTimeout(timer)
    if (!active) return
    const inside = panel.contains(event.target)
    if (inside || event.target === active.item) event.preventDefault()
    close(inside)
  })
  root.addEventListener('pointerdown', event => {
    if (panel.contains(event.target)) return
    clearTimeout(timer)
    if (active?.mode !== 'pinned' && !active?.item.contains(event.target)) close()
  }, true)
  // Hover can begin before this document has a focused canvas control.
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !event.isComposing && !event.defaultPrevented &&
        (!active || active.mode === 'hover')) close()
  })
  root.addEventListener('workflow-revision-stale', () => { stale = true; close() })
  document.addEventListener('visibilitychange', () => { if (document.hidden) close() })
  window.addEventListener('pagehide', () => close())
  surface.addEventListener('scroll', position)
  const invalidation = new MutationObserver(() => { if (!available()) close() })
  invalidation.observe(root, { attributes: true, attributeFilter: ['data-canvas-id', 'data-revision', 'inert'] })
  invalidation.observe(surface, { attributes: true, attributeFilter: ['inert'] })
  return { bind, close, position,
    changed() { close(); revision = root.dataset.revision },
    moved() { moved = true; close() },
  }
}
const nodePreview = installNodePreview(root.querySelector('[data-node-preview]'))

function makeNode(node, index) {
  const look = NODE_APPEARANCE[node.kind] ?? agentFallback
  const item = element('div', 'tl-wf-node')
  if (editUrl) {
    item.dataset.nodeIndex = index
    item.dataset.nodeKind = node.kind
    item.setAttribute('role', 'group')
    item.tabIndex = 0
    if (nodePreview) nodePreview.bind(item, index)
    else item.title = '双击编辑节点，右键打开节点菜单'
    item.setAttribute('aria-haspopup', 'menu')
    item.addEventListener('contextmenu', event => {
      if (event.target.closest('[data-port]')) return
      event.preventDefault()
      showNodeMenu(index, event.clientX, event.clientY)
    })
    item.addEventListener('dblclick', event => {
      if (!event.target.closest('[data-port], [data-local-node-file]')) openEditor(index)
    })
    item.addEventListener('keydown', event => {
      if (event.target !== item) return
      if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) {
        event.preventDefault()
        if (!event.repeat) showNodeMenu(index)
        return
      }
      if (event.key !== 'Enter' && (nodePreview || event.key !== ' ')) return
      event.preventDefault()
      if (!event.repeat) openEditor(index)
    })
  }
  Object.assign(item.style, {
    left: node.x + 'px', top: node.y + 'px', width: NODE_W + 'px', height: NODE_H + 'px',
  })
  item.style.setProperty('--tl-wf-color', look.color)
  if (!nodePreview || !editUrl) item.style.setProperty('--tl-wf-category-color', workflowNodeGroup(node.kind).color)
  const bar = element('span', 'tl-wf-node-category-bar')
  const icon = element('span', 'tl-wf-icon', look.icon)
  icon.setAttribute('aria-hidden', 'true')
  const text = element('span', 'tl-wf-text')
  const detail = element('small', '', nodeCaption(node, look.label))
  text.append(element('strong', '', node.title), detail)
  if (editUrl) traceNeighbors(item, index)
  item.append(bar, icon, text)
  if (editUrl && ['input', 'output'].includes(node.kind)) {
    const file = element('button', 'wf-node-file', '关联或预览文件')
    file.type = 'button'
    file.dataset.localNodeFile = index
    file.title = '在本机预览中关联或核对文件'
    file.setAttribute('aria-label', node.title + '，关联或预览文件（仅本机）')
    item.append(file)
  }
  if (node.kind !== 'input') item.append(makePort(index, 'in'))
  if (node.kind !== 'output') item.append(makePort(index, 'out'))
  layer.append(item)
  return item
}

function centerNode(index, scale) {
  cancelInitialFit()
  surface.scrollLeft = surface.scrollTop = 0
  view.scale = scale
  view.x = surface.clientWidth / 2 - (nodes[index].x + NODE_W / 2) * scale
  view.y = surface.clientHeight / 2 - (nodes[index].y + NODE_H / 2) * scale
  paint()
  nodeElements[index].focus({ preventScroll: true })
}

function dismissLocate() {
  if (!locateAdded) return
  locateAdded.button.remove()
  locateAdded = undefined
}

// Only the last confirmed addition can offer a one-shot, same-zoom jump.
function offerLocate(index) {
  const summary = root.querySelector('[data-kinds]')
  const available = () => !document.hidden && canReload() && !refreshRequired && !renameTab?.hidden &&
    !surface.scrollLeft && !surface.scrollTop && surface.clientWidth && surface.clientHeight
  if (nodes.length !== index + 1 || !summary || !available()) return
  const target = nodeElements[index]
  const area = surface.getBoundingClientRect()
  const visible = item => {
    const box = item.getBoundingClientRect()
    return box.left >= area.left && box.right <= area.right && box.top >= area.top && box.bottom <= area.bottom
  }
  if (visible(target) && [...target.querySelectorAll('[data-port]')].every(visible)) return
  const button = element('button', '', '定位新增节点 ' + (index + 1))
  button.dataset.locateAdded = ''
  button.type = 'button'
  button.setAttribute('aria-label', button.textContent + ' ' + nodes[index].title)
  button.addEventListener('click', () => {
    if (button !== locateAdded?.button || !button.offsetWidth || target !== nodeElements[index] || !available()) return
    centerNode(index, view.scale)
  })
  // Prefer unused toolbar space, without wrapping or moving another control.
  const before = summary.getBoundingClientRect()
  summary.before(button)
  locateAdded = { button, area }
  const after = summary.getBoundingClientRect()
  if (after.left === before.left && after.top === before.top && surface.getBoundingClientRect().top === area.top) return

  // The compact toolbar can end in a text-only row. Keep its geometry intact.
  const hint = root.querySelector('.tl-wf-canvas-hint')
  if (!hint?.offsetHeight) return dismissLocate()
  surface.before(button)
  const text = document.createRange()
  text.selectNodeContents(hint)
  const readout = root.querySelector('.wf-footer .tl-wf-primary')
  if (readout) button.style.right = (readout.offsetWidth + 14) + 'px'
  if (button.getBoundingClientRect().left < text.getBoundingClientRect().right + 8) dismissLocate()
}

// A reply is not proof of delivery. Only focus a local preview control,
// never activate it or open a file on behalf of the user.
function updateOutputLocator() {
  const bar = root.querySelector('.wf-ticket')
  const toggle = bar?.querySelector('[data-receipt-toggle]')
  if (!editUrl || !toggle) return
  bar.querySelector('[data-receipt-locate]')?.remove()
  const outputs = nodes.flatMap((node, i) => node.kind === 'output' ? [i] : [])
  if (!outputs.length) return
  const button = element('button', '')
  button.type = 'button'
  button.dataset.receiptLocate = ''
  // Put the number on the target, not on the action that advances to it.
  if (outputs.length > 1) outputs.forEach((index, i) => {
    const file = nodeElements[index].querySelector('[data-local-node-file]')
    if (!file) return
    file.textContent = (i + 1) + '/' + outputs.length + ' · 关联或预览'
    file.setAttribute('aria-label', nodes[index].title + '，第 ' + (i + 1) + ' 个输出，共 ' + outputs.length + ' 个，关联或预览文件（仅本机）')
  })
  let next = 0
  function label(advanced) {
    const prefix = outputs.length > 1 ? (next + 1) + '/' + outputs.length + ' ' : ''
    button.textContent = prefix && advanced ? '下个输出' : '定位输出'
    button.title = '定位输出节点 ' + prefix + nodes[outputs[next]].title + '（不打开文件）'
    button.setAttribute('aria-label', button.title)
  }
  label()
  button.addEventListener('click', () => {
    if (!button.offsetWidth || !canReload() || refreshRequired || root.inert || document.hidden
        || bar.dataset.receiptState !== 'reply' || root.dataset.localNodeFiles !== 'true') return
    const item = nodeElements[outputs[next]]
    const file = item.querySelector('[data-local-node-file]')
    if (!file?.offsetWidth || !surface.clientHeight || !surface.clientWidth) return
    // A short pane overlays the canvas with the disclosure. Collapse it
    // before measuring so the actual target cannot disappear behind it.
    if (feedback.getBoundingClientRect().top < surface.getBoundingClientRect().bottom - 1) toggle.click()
    const area = surface.getBoundingClientRect()
    let box = file.getBoundingClientRect()
    // Preserve manual zoom unless even the file control cannot fit.
    // Leave a little room for the focus ring, without fitting the whole graph.
    if (box.width > area.width || box.height > area.height) {
      zoom(view.scale * Math.min((area.width - 6) / box.width, (area.height - 6) / box.height))
      box = file.getBoundingClientRect()
    }
    if (box.left < area.left || box.right > area.right || box.top < area.top || box.bottom > area.bottom) {
      cancelInitialFit()
      const pad = Math.max(0, Math.min(6, (area.height - box.height) / 2))
      view.x += area.left + (area.width - box.width) / 2 - box.left - surface.scrollLeft
      view.y += area.bottom - pad - box.bottom - surface.scrollTop
      view.y -= Math.max(0, (area.height - item.getBoundingClientRect().height) / 2 - pad)
      surface.scrollLeft = surface.scrollTop = 0
      paint()
    }
    file.focus({ preventScroll: true })
    next = (next + 1) % outputs.length
    label(true)
  })
  toggle.before(button)
}

// Reserve the toolbar slot even when a full breakdown will not fit. Hiding
// the slot with display:none would prevent it measuring a wider split later.
function positionKindTotals() {
  const summary = root.querySelector('[data-kinds]')
  const structure = root.querySelector('[data-structure]')
  if (!summary || !structure) return
  const overflow = summary.scrollWidth > summary.clientWidth
  summary.style.visibility = overflow ? 'hidden' : ''
  const extra = structure.querySelector('[data-kind-totals]')
  if (!overflow) return extra?.remove()
  if (extra) return
  const line = element('small', '', summary.textContent)
  line.dataset.kindTotals = ''
  structure.append(line)
}

// Read the projected diagram only. A jump must not start an assistant or
// save the graph, and a node label is always treated as plain text.
function updateBoard() {
  const labels = stepLabels()
  // Renaming one step may change the spoken names of its same-title siblings.
  if (editUrl) root.querySelectorAll('.tl-wf-node[data-node-index]').forEach(item => {
    const index = Number(item.dataset.nodeIndex)
    const kind = (NODE_APPEARANCE[nodes[index].kind] ?? agentFallback).label
    item.setAttribute('aria-label', `${labels[index]}，${kind}`)
    item.querySelectorAll('[data-port]').forEach(port => {
      port.setAttribute('aria-label', `${labels[index]}：${port.dataset.port === 'out' ? '输出端口' : '输入端口'}`)
    })
  })
  // A rename can also disambiguate an endpoint on an unrelated edge.
  if (editUrl) edges.forEach(([start, end], index) => {
    edgePaths[index].setAttribute('aria-label', `删除连线：${labels[start]} → ${labels[end]}`)
  })
  updateOutputLocator()
  const board = root.querySelector('[data-board]')
  if (!board) return
  const tools = root.querySelector('[data-tools]')
  const structure = root.querySelector('[data-structure]')
  // Keep the toolbar order even when a category has no nodes.
  const totals = new Map(['内容', '方式', '工具', '看板', '位置'].map(label => [label, 0]))
  const connected = new Set(edges.flat())
  board.replaceChildren()
  tools.replaceChildren()
  const link = (index, label) => {
    const button = element('button', '', label)
    button.type = 'button'
    button.addEventListener('click', () => {
      if (drag || saving || linkDrag || !nodes[index]) return
      button.closest('details').open = false
      centerNode(index, 1)
    })
    return button
  }
  nodes.forEach((node, index) => {
    const group = workflowNodeGroup(node.kind)
    const category = group.label.replace(/节点$/, '')
    totals.set(category, (totals.get(category) || 0) + 1)
    const label = `${index + 1}  ${node.title}`
    board.append(link(index, label))
    if (group.id === 'tool') tools.append(link(index, label))
  })
  root.querySelector('[data-kinds]').textContent = Array.from(totals, ([key, n]) => key + ' ' + n).join(' · ')
  structure.replaceChildren(element('strong', '', `${nodes.length} 个节点 · ${edges.length} 条连线`))
  const isolated = labels.filter((_, i) => !connected.has(i))
  structure.append(element('small', '', isolated.length
    ? '尚未连线的节点 ' + isolated.join('、') : '所有节点均有连线'))
  const start = root.querySelector('[data-workflow-start]')
  if (start && !start.hidden) {
    structure.append(element('small', '', '画布工单的回复请看「中心助手」。'))
  }
  positionKindTotals()
}

function installCompactTools() {
  const toggle = root.querySelector('.wf-tools-toggle')
  const tools = root.querySelector('#wf-tools')
  if (!toggle || !tools) return
  const expanded = () => toggle.getAttribute('aria-expanded') === 'true'
  const close = (restore = false) => {
    if (!expanded()) return
    toggle.setAttribute('aria-expanded', 'false')
    for (const menu of tools.querySelectorAll('details[open]')) menu.open = false
    if (restore) toggle.focus()
  }
  toggle.addEventListener('click', () => {
    if (expanded()) return close()
    toggle.setAttribute('aria-expanded', 'true')
    tools.querySelector('summary')?.focus({ preventScroll: true })
  })
  tools.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !event.defaultPrevented && expanded()) {
      event.preventDefault()
      close(true)
    }
  })
  const leave = event => {
    if (event.target !== toggle && !tools.contains(event.target)) close()
  }
  root.addEventListener('pointerdown', leave)
  root.addEventListener('focusin', leave)
  tools.addEventListener('click', event => {
    const action = event.target.closest('[data-fit], [data-arrange], [data-copy-markdown], [data-project-folder-pick], [data-project-folder-open], [data-project-folder-change]')
    // Keep the card in place through the first pointer click. Keyboard activation opens it directly.
    if (action || (event.detail === 0 && event.target.closest('[data-project-folder-card]'))) close(true)
  })
  tools.addEventListener('dblclick', event => {
    if (event.target.closest('[data-project-folder-card]')) close(true)
  })
}

function installPreviewTip() {
  const button = root.querySelector('[data-workflow-start]')
  const tip = root.querySelector('#wf-preview-tip')
  if (!button || !tip) return
  let timer
  const hide = () => {
    clearTimeout(timer)
    tip.hidden = true
  }
  const show = () => {
    if (button.hidden || button.disabled || root.inert || root.getAttribute('aria-busy') === 'true') return
    const rect = button.getBoundingClientRect()
    if (!rect.width || !rect.height) return
    tip.hidden = false
    tip.style.left = Math.max(8, Math.min(rect.right, window.innerWidth - 8) - tip.offsetWidth) + 'px'
    tip.style.top = (rect.bottom + tip.offsetHeight > window.innerHeight && rect.top >= tip.offsetHeight
      ? rect.top - tip.offsetHeight : rect.bottom) + 'px'
  }
  button.addEventListener('pointerenter', event => {
    if (event.pointerType !== 'touch' && tip.hidden) timer = setTimeout(show, 300)
  })
  for (const item of [button, tip]) {
    item.addEventListener('pointerleave', event => {
      if (event.relatedTarget !== button && event.relatedTarget !== tip && !button.matches(':focus-visible')) hide()
    })
  }
  button.addEventListener('focus', () => { if (button.matches(':focus-visible')) show() })
  button.addEventListener('blur', hide)
  button.addEventListener('click', hide)
  document.addEventListener('keydown', event => { if (event.key === 'Escape') hide() })
  document.addEventListener('visibilitychange', hide)
  window.addEventListener('pagehide', hide)
  window.addEventListener('blur', hide)
  window.addEventListener('resize', hide)
  const observer = new MutationObserver(hide)
  observer.observe(button, { attributes:true, attributeFilter:['disabled', 'hidden'] })
  observer.observe(root, { attributes:true, attributeFilter:['inert', 'aria-busy', 'data-canvas-id', 'data-revision'] })
}

// The desktop preload temporarily disables these buttons while it waits for a reply.
// A keyboard invocation then loses focus. Never reclaim it after another interaction.
function restoreWorkflowActionFocus(event) {
  const button = event.target
  if (!event.isTrusted || event.detail !== 0 || !button.disabled ||
      !button.matches('[data-workflow-start], [data-receipt-check]')) return
  const { canvasId, revision } = root.dataset
  const controller = new AbortController()
  const stop = () => {
    observer.disconnect()
    controller.abort()
  }
  const observer = new MutationObserver(() => {
    if (button.disabled) return
    stop()
    if (document.activeElement === document.body && document.hasFocus() && !document.hidden &&
        !root.inert && root.dataset.canvasId === canvasId && root.dataset.revision === revision &&
        button.isConnected && button.offsetWidth) button.focus({ preventScroll: true })
  })
  observer.observe(button, { attributes: true, attributeFilter: ['disabled'] })
  const options = { capture: true, signal: controller.signal }
  for (const type of ['focusin', 'pointerdown', 'keydown', 'visibilitychange']) {
    document.addEventListener(type, stop, options)
  }
  window.addEventListener('blur', stop, { signal: controller.signal })
}

function installCanvasMenus() {
  root.addEventListener('click', restoreWorkflowActionFocus)
  installPreviewTip()
  installCompactTools()
  const summary = root.querySelector('[data-kinds]')
  if (summary && viewport.ResizeObserver) new viewport.ResizeObserver(positionKindTotals).observe(summary)
  const menus = [...root.querySelectorAll('details')]
  if (!menus.length) return
  const closeOthers = keep => {
    for (const menu of menus) if (menu !== keep && menu.open) menu.open = false
  }
  for (const menu of menus) {
    menu.addEventListener('toggle', () => {
      if (!menu.open) return
      closeOthers(menu)
      const popup = menu.querySelector(':scope > div')
      if (!popup) return
      popup.style.removeProperty('transform')
      const box = popup.getBoundingClientRect()
      const shift = Math.max(5 - box.left, Math.min(0, root.clientWidth - box.right - 5))
      if (shift) popup.style.transform = 'translateX(' + shift + 'px)'
      popup.style.maxHeight = Math.max(64, root.clientHeight - box.top - 6) + 'px'
    })
    menu.addEventListener('keydown', event => {
      if (event.key === 'Escape' && menu.open) {
        event.preventDefault()
        menu.open = false
        menu.querySelector('summary').focus()
      }
    })
  }
  root.addEventListener('pointerdown', flushWheel, true)
  root.addEventListener('keydown', flushWheel, true)
  root.addEventListener('pointerdown', event => closeOthers(event.target.closest('details')))
  root.addEventListener('focusin', event => closeOthers(event.target.closest('details')))
}

function renderGraph() {
  dismissNodeMenu?.()
  const defs = edgeLayer.querySelector?.('defs')
  if (defs) edgeLayer.replaceChildren(defs)
  else edgeLayer.replaceChildren()
  edgePaths = edges.map(makeEdge)
  nodeElements?.forEach(node => node.remove())
  nodeElements = nodes.map(makeNode)
  connectedEdges = nodes.map(() => [])
  edges.forEach(([a, b], i) => {
    connectedEdges[a].push(i)
    connectedEdges[b].push(i)
  })
  updateBoard()
  root.querySelectorAll('[data-add-node]').forEach(button => {
    button.disabled = nodes.length >= Number(root.dataset.maxNodes)
  })
  paint()
}

function updateNode(index, node) {
  const old = nodes[index]
  const renamed = old.title !== node.title
  nodes[index] = node
  if (renamed || old.description !== node.description) {
    const caption = nodeElements[index].querySelector('small')
    if (caption) caption.textContent = nodeCaption(node, (NODE_APPEARANCE[node.kind] ?? agentFallback).label)
  }
  if (!renamed && node.x === old.x && node.y === old.y) return
  const item = nodeElements[index]
  item.style.left = node.x + 'px'
  item.style.top = node.y + 'px'
  if (renamed) {
    item.querySelector('strong').textContent = node.title
    item.querySelector('[data-local-node-file]')?.setAttribute('aria-label', node.title + '，关联或预览文件（仅本机）')
    updateBoard()
  }
  // Pointer moves only touch connections adjacent to this node.
  for (const edgeIndex of connectedEdges[index]) {
    const [start, end] = edges[edgeIndex]
    edgePaths[edgeIndex].setAttribute('d', edgePath(nodes[start], nodes[end]))
  }
}

function reportStatus(text) {
  message.hidden = !text || Boolean(editor?.open)
  message.textContent = message.hidden ? '' : text
  if (editorMessage) {
    editorMessage.hidden = !text || !editor.open
    editorMessage.textContent = editorMessage.hidden ? '' : text
  }
}

async function save(operation, change, values, status = reportStatus, publish) {
  if (refreshRequired) {
    status(refreshNotice)
    return null
  }
  if (saving) return null
  dismissLocate()
  const reveal = change === 'add-node' && canRevealAdd()
  if (!reveal && change !== 'undo-delete') cancelInitialFit()
  nodePreview?.close()
  saving = true
  root.setAttribute('aria-busy', 'true')
  status('')
  const csrf = root.querySelector('[name="csrfmiddlewaretoken"]').value
  let progressTimer
  let accepted
  if (change === 'add-edge' || change === 'remove-edge') {
    progressTimer = setTimeout(() => {
      edgeProgress = change === 'add-edge' ? '连线保存中' : '连线删除中'
      updateCounts()
    }, 250)
  }
  try {
    const { canvasId, revision } = root.dataset
    const body = new URLSearchParams({
      csrfmiddlewaretoken: csrf, operation, revision, change, ...values,
    })
    const response = await fetch(editUrl, { method: 'POST', body, redirect: 'error' })
    const result = await response.json()
    // A delayed connection refers to the originating graph's node indexes only.
    if (change === 'add-edge' && (root.dataset.canvasId !== canvasId || root.dataset.revision !== revision)) return null
    if (!response.ok) {
      if (response.status === 409 && root.dataset.canvasId === canvasId && root.dataset.revision === revision) {
        root.dispatchEvent(new Event('workflow-revision-stale'))
      }
      status(result.error || '未能保存画布。')
      return null
    }
    // Publish the accepted revision and its display before clearing aria-busy.
    accepted = result
    root.dataset.revision = result.revision
    nodePreview?.changed()
    if (undoDelete) undoDelete.hidden = change !== 'remove-node' && change !== 'remove-edge'
    if (operation === 'edit-graph') {
      const count = nodes.length
      replaceGraph(result.graph)
      if (reveal && canRevealAdd() && nodes.length === count + 1) fit(false, nodes[count])
    }
    if (operation === 'edit-node') updateNode(values.index, result.node)
    publish?.(result)
    return result
  } catch {
    if (!accepted) {
      status('未能保存画布。请刷新画布后重试。')
      return null
    }
    // Old DOM indexes can now name different nodes. Keep the editor's save
    // acknowledgement, but require a fresh projection before another edit.
    refreshRequired = true
    surface.inert = true
    reportStatus(refreshNotice)
    return accepted
  } finally {
    // A rejected add can be retried. Its error banner must not trigger a resize fit.
    if (reveal) cancelInitialFit(!accepted && canRevealAdd())
    clearTimeout(progressTimer)
    if (edgeProgress) {
      edgeProgress = ''
      updateCounts()
    }
    saving = false
    root.removeAttribute('aria-busy')
  }
}

async function saveGraph(change, values = {}) {
  if (drag || linkDrag) return false
  selectOutput(null)
  return Boolean(await save('edit-graph', change, values)) && !refreshRequired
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

// Compute once per gesture. A dependency back to an ancestor would close a cycle.
// Direct successors already have this edge. Validation on drop stays with the server.
function blockedReceivers(start) {
  // The template exposes maxNodes only. Match portable_canvas.MAX_EDGES for the hint.
  if (edges.length >= 80) return new Set(nodes.keys())
  const blocked = new Set([start])
  for (const node of blocked) {
    for (const i of connectedEdges[node]) {
      const [from, to] = edges[i]
      if (to === node) blocked.add(from)
    }
  }
  for (const [from, to] of edges) if (from === start) blocked.add(to)
  return blocked
}

function travelledFromPort(event) {
  return Math.hypot(event.clientX - linkDrag.x, event.clientY - linkDrag.y) >= 4
}

// The output holds pointer capture, so event.target and :hover cannot identify the receiver.
function receiverAt(event) {
  const node = document.elementFromPoint(event.clientX, event.clientY)?.closest('[data-node-index]')
  if (!node) return null
  const index = Number(node.dataset.nodeIndex)
  return nodeElements[index] === node && index !== linking && node.querySelector('[data-port="in"]') ? node : null
}

function markReceiver(node) {
  if (linkDrag.target === node) return
  if (linkDrag.target) delete linkDrag.target.dataset.linkTarget
  linkDrag.target = node
  if (node) node.dataset.linkTarget = ''
}

function endLinkDrag() {
  if (!linkDrag) return
  markReceiver(null)
  linkDrag = null
  preview.remove()
}

function selectOutput(index) {
  if (index != null) nodePreview?.close()
  endLinkDrag()
  if (linking != null) nodeElements[linking]?.querySelector('[data-port="out"]')?.setAttribute('aria-pressed', 'false')
  linking = index
  if (index != null) nodeElements[index].querySelector('[data-port="out"]').setAttribute('aria-pressed', 'true')
}

async function connect(end) {
  const start = linking
  if (start == null) return
  const focused = document.activeElement
  if (!await saveGraph('add-edge', { edge_from: start, edge_to: end })) return
  // Replacing the old ports can leave focus on the body. Respect any newly focused control.
  if (!root.inert && !document.hidden && document.hasFocus() &&
      (document.activeElement === focused || document.activeElement === document.body)) {
    nodeElements[end].querySelector('[data-port="in"]').focus({ preventScroll: true })
  }
}

let dismissNodeMenu
function showNodeMenu(index, x, y) {
  nodePreview?.close()
  flushWheel()
  if (refreshRequired || saving || drag || linkDrag || editor.open) return
  dismissNodeMenu?.()
  const node = nodeElements[index]
  const menu = element('div', 'tl-wf-doc-actions')
  menu.dataset.nodeMenu = ''
  menu.setAttribute('role', 'menu')
  const labels = stepLabels()
  menu.setAttribute('aria-label', labels[index])
  const edit = element('button', '', '编辑节点…')
  edit.type = 'button'
  edit.setAttribute('role', 'menuitem')
  menu.append(edit)
  // Only offer real destinations on this revision. No fabricated file links.
  const actions = [edit]
  if (root.dataset.localNodeFiles === 'true' && ['input', 'output'].includes(nodes[index].kind)) {
    const file = element('button', '', '关联或预览本机文件')
    file.type = 'button'
    file.dataset.localNodeFile = index
    file.setAttribute('role', 'menuitem')
    file.addEventListener('click', () => dismiss(true))
    menu.append(file)
    actions.push(file)
  }
  for (const i of connectedEdges[index]) {
    const [from, to] = edges[i]
    const source = to === index
    const target = source ? from : to
    const action = element('button', '', (source ? '上一步 · ' : '下一步 · ') + labels[target])
    action.type = 'button'
    action.setAttribute('role', 'menuitem')
    action.addEventListener('click', () => {
      if (dismissNodeMenu !== dismiss || drag || linkDrag || saving || refreshRequired) return
      dismiss()
      centerNode(target, view.scale)
    })
    menu.append(action)
    actions.push(action)
  }
  root.append(menu)
  const bounds = root.getBoundingClientRect()
  if (x == null || (!x && !y)) {
    const box = node.getBoundingClientRect()
    x = box.left + box.width / 2
    y = box.top + box.height / 2
  }
  menu.style.left = Math.max(4, Math.min(x - bounds.left, bounds.width - menu.offsetWidth - 4)) + 'px'
  menu.style.top = Math.max(4, Math.min(y - bounds.top, bounds.height - menu.offsetHeight - 4)) + 'px'
  node.classList.add('is-selected')
  function dismiss(restore = false) {
    if (dismissNodeMenu !== dismiss) return
    dismissNodeMenu = undefined
    menu.remove()
    node.classList.remove('is-selected')
    if (restore) node.focus({ preventScroll: true })
  }
  dismissNodeMenu = dismiss
  const leave = event => {
    if (!event.relatedTarget || !menu.contains(event.relatedTarget)) dismiss()
  }
  const navigate = event => {
    if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
      event.preventDefault()
      const shift = event.key === 'ArrowDown' ? 1 : -1
      const next = (actions.indexOf(event.currentTarget) + shift + actions.length) % actions.length
      actions[event.key === 'Home' ? 0 : event.key === 'End' ? actions.length - 1 : next].focus()
      return
    }
    if (event.key === 'Escape') {
      event.preventDefault()
      dismiss(true)
    }
  }
  for (const action of actions) {
    action.addEventListener('blur', leave)
    action.addEventListener('keydown', navigate)
  }
  edit.addEventListener('click', () => {
    if (dismissNodeMenu !== dismiss) return
    // Restore the invoker before opening either the dialog or the desktop popup.
    dismiss(true)
    openEditor(index)
  })
  edit.focus({ preventScroll: true })
}

function openEditor(index) {
  nodePreview?.close()
  flushWheel()
  if (refreshRequired || saving || editor.open) return
  dismissLocate()
  cancelInitialFit()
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
  const title = editor.querySelector('input')
  const description = editor.querySelector('textarea')
  title.value = nodes[index].title
  description.value = nodes[index].description || ''
  // As in the standalone form, compare edits with the displayed values on open.
  title.defaultValue = title.value
  description.defaultValue = description.value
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
  return Boolean(result)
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
  const apply = async change => {
    if (saving) return false
    const { node_title: title, description } = form.elements
    const button = change === 'rename' ? form.querySelector('[type=submit]') : removeButton
    const label = button.textContent
    const priorTitle = title.readOnly
    const priorDescription = description.readOnly
    title.readOnly = description.readOnly = true
    button.textContent = change === 'rename' ? '保存中…' : '删除中…'
    try {
      return await applyEditorChange(
        Number(editor.dataset.nodeIndex), editor.dataset.revision, change,
        title.value, description.value, reportStatus)
    } finally {
      title.readOnly = priorTitle
      description.readOnly = priorDescription
      button.textContent = label
    }
  }
  form.addEventListener('submit', async event => {
    event.preventDefault()
    if (await apply('rename')) closeEditor()
  })
  function closeEditor(target = nodeElements[Number(editor.dataset.nodeIndex)] || surface) {
    const restoreFocus = editor.contains(document.activeElement)
    editor.close()
    if (refreshRequired) reportStatus(refreshNotice)
    if (restoreFocus) target.focus({ preventScroll: true })
  }
  editor.querySelector('[data-node-cancel]').addEventListener('click', () => closeEditor())
  editor.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !event.isComposing) {
      event.preventDefault()
      closeEditor()
    }
  })
  removeButton.addEventListener('click', async () => {
    // After a deletion the old index can refer to a different node.
    if (await apply('remove-node')) closeEditor(surface)
  })
}

let wheelFrame
function flushWheel() {
  if (wheelFrame !== undefined) paint()
}

function finishViewportChange({ width, height } = {}) {
  nodePreview?.position()
  // Adding a digit to the counts can wrap the toolbar. Its observer reports
  // the same post-save size that offerLocate already measured.
  if (width !== locateAdded?.area.width || height !== locateAdded?.area.height) dismissLocate()
  flushWheel()
  dismissNodeMenu?.(true)
}
const viewport = root.ownerDocument.defaultView
let initialSize, explicitFitSize, fitTimer, addEligible = false
let awaitingFirstLayout = true
function canRevealAdd() {
  return addEligible && !document.hidden && !drag && !linkDrag && !surface.scrollLeft && !surface.scrollTop
}
surface.addEventListener('scroll', () => {
  dismissLocate()
  if (surface.scrollLeft || surface.scrollTop) cancelInitialFit()
})
document.addEventListener('visibilitychange', dismissLocate)
viewport.addEventListener?.('resize', finishViewportChange)
viewport.addEventListener?.('pagehide', finishViewportChange)
if (viewport.ResizeObserver) new viewport.ResizeObserver(([entry]) => {
  finishViewportChange(entry.contentRect)
  const fittedSize = initialSize || explicitFitSize
  if (!fittedSize) return
  clearTimeout(fitTimer)
  const { width, height } = entry.contentRect
  if (!width || !height) return
  // A guest can start hidden or with provisional bounds. Correct the untouched
  // view before its first paint, then debounce ordinary splitter movement.
  const firstLayout = awaitingFirstLayout && initialSize
  awaitingFirstLayout = false
  if (width === fittedSize.width && height === fittedSize.height) return
  // A ticket or a longer reply can take a row from the bottom of the
  // surface. Keep the reader's place if all nodes and edges still fit.
  // Splitter changes and user pans/zooms keep their existing semantics.
  if (!firstLayout && width === fittedSize.width && fittedSize.graphBottom <= height
      && fittedSize.paneHeight === root.clientHeight
      && Math.abs(height + (feedback?.offsetHeight || 0) - fittedSize.withFeedback) < 1) return
  // A taller split already contains the entire fitted graph. Keep its original
  // framing through expansion and return, unless the user explicitly chose Fit.
  if (!firstLayout && initialSize?.fullyFramed && width === initialSize.width && height > initialSize.height) return
  const refit = () => {
    if (!drag && !linkDrag && !surface.scrollLeft && !surface.scrollTop) fit(Boolean(initialSize))
  }
  if (firstLayout) refit()
  else fitTimer = setTimeout(refit, 100)
}).observe(surface)

function paint(resting = true) {
  dismissLocate()
  if (wheelFrame !== undefined) {
    cancelAnimationFrame(wheelFrame)
    wheelFrame = undefined
  }
  // Snap only the rendered offsets. Keep the zoom pivot and drag math unrounded.
  const ratio = root.ownerDocument.defaultView.devicePixelRatio || 1
  const pixel = value => resting ? Math.round(value * ratio) / ratio : value
  layer.style.transform = 'translate(' + pixel(view.x) + 'px, ' + pixel(view.y) + 'px) scale(' + view.scale + ')'
  nodePreview?.position()
  updateCounts()
}

function updateCounts() {
  const percentage = Math.round(view.scale * 100) + '%'
  if (zoomReset.textContent !== percentage) zoomReset.textContent = percentage
  const summary = (edgeProgress || '节点 ' + nodes.length + ' · 连线 ' + edges.length) + ' · ' + percentage
  if (counts.textContent !== summary) counts.textContent = summary
}

function cancelInitialFit(allowRetry = false) {
  addEligible = allowRetry
  if (!initialSize && !explicitFitSize) return
  initialSize = explicitFitSize = undefined
  clearTimeout(fitTimer)
}

const feedback = root.querySelector('.wf-feedback')
function fit(initial = false, added) {
  if (!initial || !nodes.length) cancelInitialFit()
  if (!nodes.length) return
  const { width, height } = surface.getBoundingClientRect()
  if (initial) initialSize = { width, height }
  else if (!added) explicitFitSize = { width, height }
  if (width <= 0 || height <= 0) return
  if (added) {
    // New nodes share the last column. Leave an already visible row alone.
    const y = view.y + added.y * view.scale
    if (y >= 0 && y + NODE_H * view.scale <= height) return
  }
  surface.scrollLeft = surface.scrollTop = 0
  const left = Math.min(...nodes.map(node => node.x)) - 8
  const right = Math.max(...nodes.map(node => node.x)) + NODE_W + 8
  const top = Math.min(...nodes.map(node => node.y)) - 8
  // The original backward edge travels below same-row nodes.
  const hasBackwardEdges = edges.some(([a, b]) => nodes[b].x < nodes[a].x + NODE_W)
  const bottom = Math.max(...nodes.map(node => node.y)) + NODE_H + (hasBackwardEdges ? 48 : 8)
  // The bounds already include vertical padding. On add, use it without
  // the extra outer gutter, and never shrink a sparse graph to a thumbnail.
  const available = Math.min((width - 32) / (right - left), (added ? height : height - 32) / (bottom - top))
  if (initial && starter) {
    // Keep the empty draft at its original position unless a small split would clip it.
    const scale = Math.min(1, width / (right - left), height / (bottom - top))
    Object.assign(view, {
      x: Math.min(0, width - right * scale),
      y: Math.min(0, height - bottom * scale),
      scale,
    })
    paint()
    return
  }
  if (initial) {
    initialSize.fullyFramed = available >= .65
    addEligible = initialSize.fullyFramed
  }
  if (added && available < .65) return
  // Fit a compact graph in a split pane. Keep the entry readable if a
  // sparse graph would otherwise shrink the whole page to a thumbnail.
  const scale = added ? Math.min(view.scale, available)
    : initial ? (available >= .65 ? Math.min(1, available) : .9)
    : Math.min(1.6, Math.max(.05, available))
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
  const frame = initialSize || explicitFitSize
  if (frame && feedback && view.y + top * scale >= 0 && view.y + bottom * scale <= height) {
    frame.graphBottom = Math.ceil(view.y + bottom * scale)
    frame.paneHeight = root.clientHeight
    frame.withFeedback = height + feedback.offsetHeight
  }
  paint()
}

function zoom(scale, x = surface.clientWidth / 2, y = surface.clientHeight / 2, wheel = false) {
  cancelInitialFit()
  const next = Math.min(2, Math.max(.05, scale))
  // Tab navigation can scroll even a surface with overflow:hidden.
  x += surface.scrollLeft || 0
  y += surface.scrollTop || 0
  const previousX = view.x
  const previousY = view.y
  view.x = x - (x - view.x) * next / view.scale
  view.y = y - (y - view.y) * next / view.scale
  view.scale = next
  if (drag && !drag.original) {
    // Keep the grab point when a wheel gesture changes the in-progress pan.
    drag.offsetX += previousX - view.x
    drag.offsetY += previousY - view.y
  }
  if (!wheel) return paint()
  // Apply every pivot and clamp in order. Batch text and transform writes
  // so another wheel event can read the surface without forcing layout.
  wheelFrame ??= requestAnimationFrame(() => {
    wheelFrame = undefined
    paint()
  })
}

let drag
surface.addEventListener('pointerdown', event => {
  // A mouse and a touch can both be primary. Keep the current gesture until release or capture loss.
  if (refreshRequired || !event.isPrimary || event.button !== 0 || drag || linkDrag) return
  if (event.target.closest('[data-local-node-file]') || event.target.closest('[data-port], [data-edge-from], .wf-starter')) return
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
  surface.focus({ preventScroll: true })
  drag = { id: event.pointerId, offsetX: event.clientX - view.x, offsetY: event.clientY - view.y }
  surface.setPointerCapture(event.pointerId)
})
surface.addEventListener('pointermove', event => {
  if (linkDrag?.id === event.pointerId) {
    cancelInitialFit()
    const { left, top } = surface.getBoundingClientRect()
    const target = travelledFromPort(event) ? receiverAt(event) : null
    markReceiver(target && !linkDrag.blocked.has(Number(target.dataset.nodeIndex)) ? target : null)
    preview.setAttribute('d', edgePath(nodes[linking], {
      x: (event.clientX - left + surface.scrollLeft - view.x) / view.scale,
      y: (event.clientY - top + surface.scrollTop - view.y) / view.scale - NODE_H / 2,
    }))
    edgeLayer.append(preview)
    return
  }
  if (drag?.id !== event.pointerId) return
  if (drag.original) {
    const dx = event.clientX - drag.startX
    const dy = event.clientY - drag.startY
    if (!drag.moved && Math.hypot(dx, dy) < 4) return
    cancelInitialFit()
    if (!drag.moved) nodePreview?.moved()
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
    const travelled = travelledFromPort(event)
    endLinkDrag()
    if (!travelled) return
    const target = receiverAt(event)
    if (target) {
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
  if (!await save('edit-node', 'move', { index, x, y })) updateNode(index, original)
})
surface.addEventListener('pointerleave', event => {
  if (linkDrag?.id === event.pointerId) markReceiver(null)
})
function cancelPointer(event) {
  if (linkDrag?.id === event.pointerId) selectOutput(null)
  if (drag?.id !== event.pointerId) return
  if (!drag.original) paint()
  if (drag.moved) updateNode(drag.index, drag.original)
  drag = null
}
surface.addEventListener('pointercancel', cancelPointer)
surface.addEventListener('lostpointercapture', cancelPointer)
surface.addEventListener('wheel', event => {
  event.preventDefault()
  if (!event.deltaY || drag?.original || linkDrag) return
  dismissNodeMenu?.(true)
  const bounds = surface.getBoundingClientRect()
  zoom(view.scale * (event.deltaY < 0 ? 1.1 : .9), event.clientX - bounds.left, event.clientY - bounds.top, true)
}, { passive: false })
surface.addEventListener('keydown', event => {
  if (event.key === 'Escape' && linking != null) {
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

const reload = root.querySelector('[data-reload]')
const editingNode = () => editor?.open || (floatingEditor && !floatingEditor.window.closed)
const canReload = () => !saving && !drag && !linkDrag && !editingNode()
const renameTab = root.querySelector('[data-rename-tab]')
renameTab?.scrollIntoView({ inline: 'nearest', block: 'nearest' })
if (renameTab) {
  const renameForm = root.querySelector('[data-tab-rename]')
  const titleInput = renameForm.elements.title
  let pendingRename
  const beginRename = () => {
    if (refreshRequired || saving || drag || linkDrag) return
    dismissLocate()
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
  root.querySelector('[data-open-rename]')?.addEventListener('click', beginRename)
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
    const result = await save('rename-canvas', '', { title: titleInput.value }, reportStatus, saved => {
      renameTab.title = saved.title
      renameTab.textContent = saved.title
      finishRename()
    })
    titleInput.readOnly = false
    if (!result) return false
    if (refreshRequired) {
      if (!renameForm.hidden) finishRename()
      return false
    }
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
    const link = event.target.closest('.tl-wf-tabs-row a[href], .tl-wf-toolbar a[href], .tl-wf-head a[href]')
    if (!link || link === renameTab || event.defaultPrevented ||
        event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
    if (editingNode()) {
      event.preventDefault()
      if (editor.open) {
        if (!saving && editorMessage?.hidden) reportStatus('请先保存或取消当前节点编辑，再切换画布。')
        editor.querySelector('input').focus({ preventScroll: true })
      } else floatingEditor.window.focus()
      return
    }
    if (renameForm.hidden) return
    event.preventDefault()
    navigateAfterRename(() => location.assign(link.href))
  })
  reload.addEventListener('click', () => {
    // The unqualified entry URL may now resolve to another, more recently edited draft.
    if (canReload()) navigateAfterRename(() => { if (canReload()) location.replace(editUrl) })
  })
  const createForm = root.querySelector('.tl-wf-new-workflow').form
  createForm.addEventListener('submit', event => {
    if (!canReload() && renameForm.hidden) {
      event.preventDefault()
      reportStatus('请先完成当前节点编辑，再新建画布。')
      return
    }
    if (renameForm.hidden) return
    event.preventDefault()
    navigateAfterRename(() => createForm.requestSubmit(event.submitter))
  })
} else {
  reload.addEventListener('click', () => { if (canReload()) location.reload() })
}
root.querySelector('[data-fit]').addEventListener('click', () => fit())
root.querySelector('[data-arrange]')?.addEventListener('click', () => saveGraph('arrange'))
undoDelete?.addEventListener('click', async () => {
  if (undoDelete.hidden || editor?.open || saving || drag || linkDrag) return
  const previousCount = nodes.length
  if (await saveGraph('undo-delete')) {
    surface.focus({ preventScroll: true })
    reportStatus('已恢复上次删除的内容。')
    // A reopened canvas was framed without the deleted node. Respect manual views.
    if (initialSize && nodes.length > previousCount && !drag && !surface.scrollLeft && !surface.scrollTop) fit(true)
  }
})
root.querySelector('[data-copy-markdown]').addEventListener('click', copyWorkflowMarkdown)
root.querySelectorAll('[data-add-node]').forEach(button => {
  button.addEventListener('click', async () => {
    const index = nodes.length
    if (await saveGraph('add-node', { kind: button.dataset.addNode })) {
      const menu = button.closest('details')
      menu.open = false
      menu.querySelector('summary').focus()
      offerLocate(index)
    }
  })
})
root.querySelector('[data-zoom="in"]').addEventListener('click', () => zoom(view.scale * 1.1))
root.querySelector('[data-zoom="out"]').addEventListener('click', () => zoom(view.scale / 1.1))
zoomReset.addEventListener('click', () => zoom(1))
renderGraph()
installCanvasMenus()
// The blank, first-node and template buttons all submit this single form.
const newDraftForm = root.querySelector('#wf-create')
if (newDraftForm) {
  let creating = false
  newDraftForm.addEventListener('submit', event => {
    if (event.defaultPrevented) return
    if (creating) event.preventDefault()
    creating = true
  })
  window.addEventListener('pageshow', () => { creating = false })
}
if (starter || root.querySelector('.tl-wf-tabs a[aria-current="page"]')) fit(true)

const startup = root.previousElementSibling
if (startup?.matches('.wf-startup')) {
  startup.remove()
  root.removeAttribute('inert')
}
