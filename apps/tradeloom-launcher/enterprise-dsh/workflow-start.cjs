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

async function queueWorkflowTicket({ text, sessionId, transport, frameEvent, isCurrent, signal, onAccepted, onConflict, onRejected }) {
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
  // A conflict must not offer the rejected snapshot for manual delivery.
  if (response.status === 409) {
    onConflict?.()
    return false
  }
  // The forwarder can also deny access after the upstream call has returned.
  if (response.status === 401 || response.status === 403) onRejected?.('denied')
  if (response.status !== 200) return false
  const envelope = await response.json()
  if (envelope?.type === 'server-response' && envelope.rpcId === rpcId
      && envelope.result?.ok === true && envelope.result.value?.accepted === false) onRejected?.()
  const accepted = queueAcknowledged(envelope, rpcId)
  if (accepted && isCurrent()) onAccepted?.(rpcId)
  return accepted
}

// A queue receipt only identifies a submitted input. Match the actual
// consumed user message, never the most recent reply or an inbox splice.
function workflowOutcome(events, requestId) {
  const matches = events.filter(event => event.type === 'user/message'
    && event.data?.source?.kind === 'user' && event.data.source.rpcId === requestId)
  if (matches.length > 1) return 'unknown'
  if (!matches.length) return null
  const at = events.indexOf(matches[0])
  const start = events.findLastIndex((event, index) => index < at
    && (event.type === 'turn/start' || event.type === 'turn/end'))
  if (start === -1) return null
  const turn = events[start].data?.turn
  if (events[start].type !== 'turn/start' || !Number.isSafeInteger(turn) || turn < 1) return 'unknown'
  let answer
  for (let i = start + 1; i < events.length; i++) {
    const event = events[i]
    const { type, data } = event
    if (type === 'turn/start' || (type === 'turn/end' && data?.turn !== turn)) return 'unknown'
    // DSH compaction rewrites earlier model context, not a new transcript input.
    if (type === 'user/message' && data?.source?.kind === 'compact-checkpoint'
        && event.surfaceOp?.op === 'replace') continue
    if (type === 'user/message' && event !== matches[0] && data?.source?.kind !== 'runtime-context') return 'mixed'
    if (type === 'assistant/message') {
      if (data?.turn !== turn || event.seq < matches[0].seq) return 'unknown'
      answer = data.message?.content
    }
    if (type !== 'turn/end') continue
    // A second, incompatible end in the same turn makes this receipt ambiguous.
    // Never let record order choose a verdict or inspect the next turn for it.
    for (let j = i + 1; j < events.length; j++) {
      const next = events[j]
      if (next.type === 'turn/start') break
      if (next.type === 'turn/end' && next.data?.turn === turn
          && next.data?.reason?.kind !== data.reason?.kind) return 'unknown'
    }
    if (data.reason?.kind !== 'completed') {
      return ['blocked', 'error', 'aborted', 'cancelled', 'max-tokens'].includes(data.reason?.kind)
        ? 'stopped' : 'unknown'
    }
    if (!Array.isArray(answer) || answer.some(part => part?.type === 'tool-call')) return 'unknown'
    return answer.some(part => part?.type === 'text' && typeof part.text === 'string' && part.text.trim())
      ? 'reply' : 'unknown'
  }
  return 'unfinished'
}

// Keep history in the host only. Limit both page count and decoded size;
// incomplete history can never establish a successful reply.
async function workflowPage(response, rpcId) {
  if (response.status !== 200 || !response.body) return null
  const reader = response.body.getReader()
  const chunks = []
  let total = 0
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      total += value.byteLength
      if (total > 1024 * 1024) {
        void reader.cancel().catch(() => {})
        return null
      }
      chunks.push(value)
    }
  } finally { reader.releaseLock() }
  const envelope = JSON.parse(Buffer.concat(chunks).toString('utf8'))
  if (envelope?.type !== 'server-response' || envelope.rpcId !== rpcId || envelope.result?.ok !== true) return null
  return envelope.result.value
}

async function readWorkflowStatus({ requestId, sessionId, transport, frameEvent, isCurrent, signal }) {
  if (!/^canvas-[a-f0-9-]{36}$/.test(requestId) || !sessionId) return 'unknown'
  const endpoint = 'session/page'
  const live = () => !signal.aborted && isCurrent()
  let throughSeq, beforeSeq
  const events = []
  try {
    for (let page = 0; page < 3 && live(); page++) {
      const rpcId = 'check-' + randomUUID()
      const request = { address: { kind: 'session', sessionId }, maxMessages: 24 }
      if (page) Object.assign(request, { throughSeq, beforeSeq })
      const bodyBytes = Buffer.from(JSON.stringify({
        type: 'client-request', rpcId, method: endpoint, payload: { args: { request } },
      }))
      const grant = await transport.issueSceneMemoryOriginGrant(frameEvent, { endpoint, httpMethod: 'POST', bodyBytes })
      if (!live() || !grant?.token) return 'unknown'
      const response = await transport.forward(new Request('dsh-app://app/api/' + endpoint, {
        method: 'POST', body: bodyBytes, signal,
        headers: { 'content-type': 'application/json', [originGrantHeader]: grant.token },
      }))
      if (!live()) return 'unknown'
      const data = await workflowPage(response, rpcId)
      if (!live() || !Number.isSafeInteger(data?.cursor) || data.cursor < 0
          || (page && data.cursor !== throughSeq) || typeof data.hasMore !== 'boolean'
          || !Array.isArray(data.records) || !data.records.length || data.records.length > 2048) return 'unknown'
      throughSeq = data.cursor
      const first = (beforeSeq ?? throughSeq + 1) - data.records.length
      if (first < 0 || data.hasMore !== (first > 0)
          || !data.records.every((row, i) => row?.type === 'event' && row.event?.seq === first + i
            && typeof row.event.type === 'string')) return 'unknown'
      events.unshift(...data.records.map(row => row.event))
      const status = workflowOutcome(events, requestId)
      if (status) return status
      if (!data.hasMore) break
      beforeSeq = first
    }
  } catch { /* An unreadable or incomplete history is never a positive receipt. */ }
  return 'unknown'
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

// Keep the confirmation on the owner's display, including a detached workflow.
// Window bounds and work areas already use DIP. Never scale either rectangle again.
function previewBounds(owner, screen) {
  const defaults = { width: 640, height: 480, minWidth: 390, minHeight: 270 }
  const valid = r => r && [r.x, r.y, r.width, r.height].every(Number.isSafeInteger)
    && r.width > 0 && r.height > 0
  try {
    const pane = owner.getBounds()
    if (!valid(pane)) return defaults
    const work = (screen || require('electron').screen).getDisplayMatching(pane).workArea
    if (!valid(work)) return defaults
    const width = Math.min(work.width, defaults.width)
    const height = Math.min(work.height, defaults.height)
    const intersects = pane.x < work.x + work.width && pane.x + pane.width > work.x
      && pane.y < work.y + work.height && pane.y + pane.height > work.y
    const center = (pos, size, length) => {
      const lo = Math.max(pane[pos], work[pos])
      const hi = Math.min(pane[pos] + pane[size], work[pos] + work[size])
      const start = intersects ? lo + Math.floor((hi - lo - length) / 2)
        : work[pos] + Math.floor((work[size] - length) / 2)
      return Math.max(work[pos], Math.min(start, work[pos] + work[size] - length))
    }
    return { width, height, minWidth: Math.min(defaults.minWidth, width),
      minHeight: Math.min(defaults.minHeight, height),
      x: center('x', 'width', width), y: center('y', 'height', height) }
  } catch { return defaults }
}
function previewWorkflowTicket({ BrowserWindow, owner, text, signal, screen, repeat = false }) {
  if (signal.aborted || owner.isDestroyed()) return Promise.resolve(false)
  const page = pathToFileURL(path.join(__dirname, 'workflow-start-preview.html')).href
  const preview = new BrowserWindow({
    parent: owner, modal: true, show: false, title: '预览工作流工单', autoHideMenuBar: true,
    ...previewBounds(owner, screen),
    webPreferences: { preload: path.join(__dirname, 'workflow-start-preload.cjs'), sandbox: true,
      additionalArguments: repeat ? ['--tradeloom-review-previous-workflow'] : [],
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
    contents.ipc.on('enterprise-dsh:workflow-preview-choice', (event, confirmed, reviewed) => {
      if (trusted(event) && typeof confirmed === 'boolean'
          && (!confirmed || !repeat || reviewed === true)) finish(confirmed)
    })
    preview.once('ready-to-show', () => { if (!signal.aborted && !preview.isDestroyed()) preview.show() })
    void contents.loadURL(page).catch(cancel)
  })
}

module.exports = { workflowTicketURL, workflowTicket, queueWorkflowTicket, readWorkflowStatus, queueSitemapDelivery, previewWorkflowTicket }
