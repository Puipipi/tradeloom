const { randomUUID } = require('node:crypto')
const path = require('node:path')
const { pathToFileURL } = require('node:url')

const labels = { input: '输入', agent: '助手', review: '人工确认', external: '外部步骤', output: '输出' }
const originGrantHeader = 'x-tradeloom-origin-grant'
const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/u
const credentials = /(?:\b(?:token|password|secret|api[_ -]?key)\b|密码|授权码|密钥)\s*[:=：]|\b(?:sk-(?:proj-)?|ghp_|github_pat_|AKIA)[a-z\d_-]{12,}/iu
const locations = /(?:[a-z][a-z\d+.-]*:\/\/[^\s<>"）】]+|[a-z]:[\\/][^\r\n<>"）】]+|\\\\[^\r\n<>"）】]+|(?<![\p{L}\d_.~-])\/(?:[\p{L}\d_.~-]+\/)*[\p{L}\d_.~-]+)/giu

function queueRequestBody(rpcId, sessionId, text) {
  return Buffer.from(JSON.stringify({
    type: 'client-request', rpcId, method: 'session/prompt',
    payload: { args: { request: { requestId: rpcId, sessionId, mode: 'queue', content: [{ type: 'text', text }] } } },
  }))
}

function queueAcknowledged(envelope, rpcId) {
  return envelope?.type === 'server-response' && envelope.rpcId === rpcId
    && envelope.result?.ok === true && envelope.result.value?.accepted === true
}

function workflowTicketURL(source, base, route, selection) {
  const pane = new URL(base + route)
  if (source === pane.href && selection === null) {
    pane.searchParams.set('ticket', 'draft')
    return pane.href
  }
  if (typeof selection?.id !== 'string' || !uuid.test(selection.id)
      || typeof selection.revision !== 'string' || !/^(0|[1-9][0-9]{0,15})$/u.test(selection.revision)
      || Object.keys(selection).length !== 2) return null
  pane.searchParams.set('canvas', selection.id)
  if (source !== pane.href && source !== base + route) return null
  pane.searchParams.set('ticket', '1')
  pane.searchParams.set('revision', selection.revision)
  return pane.href
}

function workflowTicket({ title, nodes, edges } = {}) {
  const validText = (value, length) => typeof value === 'string' && value.length <= length
    && !/[\0-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029]/u.test(value)
  const safe = value => value.split('\n').map(line => credentials.test(line)
    ? '［已省略可能包含凭据的文本］' : line.replace(locations, '［位置已省略］'))
  const inline = value => safe(value)[0].replace(/[\\`*_{}\[\]<>#]/gu, '\\$&')
  if (!validText(title, 100) || !title.trim() || title.includes('\n') || !Array.isArray(nodes)
      || !nodes.length || nodes.length > 40 || !Array.isArray(edges) || edges.length > 80) return null
  const lines = ['按画布开始跑工作流。下面是当前画布的工单。', '', '# ' + inline(title), '', '## 节点']
  for (const [index, node] of nodes.entries()) {
    if (!node || !Object.hasOwn(labels, node.kind) || !validText(node.title, 80) || !node.title.trim()
        || node.title.includes('\n') || !validText(node.description, 500)) return null
    lines.push(`- ${index + 1}. **${inline(node.title)}**（${labels[node.kind]}）`)
    if (node.description) lines.push(...safe(node.description).map(line => '  > ' + line.replace(/[<>`]/gu, '\\$&')))
  }
  lines.push('', '## 连线与依赖')
  if (!edges.length) lines.push('- （空）')
  for (const edge of edges) {
    if (!Array.isArray(edge) || edge.length !== 2
        || !edge.every(index => Number.isInteger(index) && index >= 0 && index < nodes.length)) return null
    const [start, end] = edge
    lines.push(`- ${start + 1}. ${inline(nodes[start].title)} → ${end + 1}. ${inline(nodes[end].title)}`)
  }
  return lines.join('\n')
}

async function queueWorkflowTicket({ text, sessionId, transport, frameEvent, isCurrent, signal }) {
  if (!isCurrent() || typeof transport.issueSceneMemoryOriginGrant !== 'function') return false
  const endpoint = 'session/prompt'
  const rpcId = 'canvas-' + randomUUID()
  const bodyBytes = queueRequestBody(rpcId, sessionId, text)
  const grant = await transport.issueSceneMemoryOriginGrant(frameEvent, { endpoint, httpMethod: 'POST', bodyBytes })
  if (!isCurrent() || !grant?.token) return false
  const response = await transport.forward(new Request('dsh-app://app/api/' + endpoint, {
    method: 'POST', body: bodyBytes, signal: AbortSignal.any([signal, AbortSignal.timeout(20000)]),
    headers: { 'content-type': 'application/json', [originGrantHeader]: grant.token },
  }))
  if (response.status !== 200) return false
  const envelope = await response.json()
  return queueAcknowledged(envelope, rpcId)
}

async function queueSitemapDelivery({ text, sessionId, attemptId, transport, frameEvent, isCurrent, signal }) {
  if (typeof attemptId !== 'string' || !/^[a-f0-9]{32}$/u.test(attemptId) || !isCurrent()
      || typeof transport.issueSceneMemoryOriginGrant !== 'function') return 'not_sent'
  const endpoint = 'session/prompt'
  const rpcId = 'sitemap-' + attemptId
  const bodyBytes = queueRequestBody(rpcId, sessionId, text)
  let grant
  try {
    grant = await transport.issueSceneMemoryOriginGrant(frameEvent, { endpoint, httpMethod: 'POST', bodyBytes })
  } catch { return 'not_sent' }
  if (!isCurrent() || !grant?.token) return 'not_sent'
  let request
  try {
    request = new Request('dsh-app://app/api/' + endpoint, {
      method: 'POST', body: bodyBytes, signal: AbortSignal.any([signal, AbortSignal.timeout(20000)]),
      headers: { 'content-type': 'application/json', [originGrantHeader]: grant.token },
    })
  } catch { return 'not_sent' }
  if (!isCurrent()) return 'not_sent'
  let response
  try {
    response = await transport.forward(request)
  } catch { return 'unconfirmed' }
  try {
    if (!isCurrent() || response.status !== 200) return 'unconfirmed'
    const envelope = await response.json()
    return queueAcknowledged(envelope, rpcId) ? 'queued' : 'unconfirmed'
  } catch { return 'unconfirmed' }
}

function previewWorkflowTicket({ BrowserWindow, owner, text, signal }) {
  if (signal.aborted || owner.isDestroyed()) return Promise.resolve(false)
  const page = pathToFileURL(path.join(__dirname, 'workflow-start-preview.html')).href
  const preview = new BrowserWindow({
    parent: owner, modal: true, show: false, title: '开始工作流', autoHideMenuBar: true,
    width: 640, height: 480, minWidth: 390, minHeight: 270,
    webPreferences: { preload: path.join(__dirname, 'workflow-start-preload.cjs'), sandbox: true,
      contextIsolation: true, nodeIntegration: false, webSecurity: true },
  })
  const contents = preview.webContents
  const trusted = event => !signal.aborted && event.sender === contents
    && event.senderFrame === contents.mainFrame && event.senderFrame?.url === page
  return new Promise(resolve => {
    let settled = false
    function finish(confirmed) {
      if (settled) return
      settled = true
      resolve(confirmed)
      signal.removeEventListener('abort', cancel)
      if (!preview.isDestroyed()) preview.destroy()
    }
    const cancel = () => finish(false)
    signal.addEventListener('abort', cancel, { once: true })
    preview.once('closed', cancel)
    contents.once('render-process-gone', cancel)
    contents.setWindowOpenHandler(() => ({ action: 'deny' }))
    contents.on('will-navigate', event => event.preventDefault())
    contents.on('will-frame-navigate', event => event.preventDefault())
    contents.ipc.handle('enterprise-dsh:workflow-preview-text', event => trusted(event) ? text : null)
    contents.ipc.on('enterprise-dsh:workflow-preview-choice', (event, confirmed) => {
      if (trusted(event) && typeof confirmed === 'boolean') finish(confirmed)
    })
    preview.once('ready-to-show', () => { if (!signal.aborted && !preview.isDestroyed()) preview.show() })
    void contents.loadURL(page).catch(cancel)
  })
}

module.exports = { workflowTicketURL, workflowTicket, queueWorkflowTicket, queueSitemapDelivery, previewWorkflowTicket }
