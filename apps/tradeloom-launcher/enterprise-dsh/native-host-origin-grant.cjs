const { createHash } = require('node:crypto')

const grantHeader = 'x-tradeloom-origin-grant'
const maximumBody = 2 * 1024 * 1024
const maximumGrants = 128
const endpoints = new Set(['session/modelCatalog', 'session/selectModel', 'session/list', 'session/projections', 'session/follow', 'session/page', 'session/prompt', 'session/cancel'])
const seatKeys = ['scope', 'guestId', 'generation', 'sceneId', 'panelId', 'sessionId', 'bindingRevision']

function roleSeat(value) {
  if (value?.scope !== 'role' || !Number.isSafeInteger(value.guestId) || value.guestId <= 0
      || !Number.isSafeInteger(value.generation) || value.generation <= 0
      || !seatKeys.slice(3).every(key => typeof value[key] === 'string' && value[key].length > 0
        && value[key].length <= 128)) return null
  return Object.fromEntries(seatKeys.map(key => [key, value[key]]))
}

function sameSeat(left, right) {
  return right !== null && seatKeys.every(key => left[key] === right[key])
}

function digest(bytes) {
  return createHash('sha256').update(bytes).digest('hex')
}

function plainRecord(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function scopedBody(endpoint, bytes, seat) {
  if (!endpoints.has(endpoint) || bytes.byteLength === 0 || bytes.byteLength > maximumBody) return false
  let envelope
  try { envelope = JSON.parse(Buffer.from(bytes).toString('utf8')) } catch { return false }
  const payload = envelope?.payload
  if (envelope?.type !== 'client-request' || envelope.method !== endpoint
      || typeof envelope.rpcId !== 'string' || !envelope.rpcId.length || envelope.rpcId.length > 128
      || !payload || typeof payload !== 'object' || Array.isArray(payload)) return false
  if (Object.keys(payload).length !== 1) return false
  const args = payload.args
  if (endpoint === 'session/modelCatalog') return plainRecord(args) && Object.keys(args).length === 0
  const operand = endpoint === 'session/list' ? '_request' : 'request'
  if (!plainRecord(args) || Object.keys(args).length !== 1
      || !plainRecord(args[operand])) return false
  const request = args[operand]
  if (endpoint === 'session/list') return Object.keys(request).length === 0
  if (endpoint !== 'session/follow' && endpoint !== 'session/page') return request.sessionId === seat.sessionId
  const address = request.address
  return address?.kind === 'session' && address.sessionId === seat.sessionId
    && Object.keys(address).length === 2
}

async function boundedBytes(request) {
  if (request.body === null) return null
  const reader = request.clone().body.getReader()
  const chunks = []
  let size = 0
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      size += value.byteLength
      if (size > maximumBody) {
        void reader.cancel().catch(() => {})
        return null
      }
      chunks.push(value)
    }
    return Buffer.concat(chunks, size)
  } finally {
    reader.releaseLock()
  }
}

function createRoleGrantTransport(child, signal, authorizeGuest) {
  const pending = new Map()
  const issued = new Map()
  let nextRequest = 1
  const unavailable = () => new Error('Native DSH role request is unavailable')
  const current = event => signal.aborted ? null : roleSeat(authorizeGuest?.('grant', event))
  let epoch = 0
  function invalidate() {
    epoch++
    for (const complete of pending.values()) complete()
    issued.clear()
  }
  signal.addEventListener('abort', invalidate, { once: true })

  function accept(message) {
    pending.get(message.requestId)?.(message.grant)
  }

  async function issue(event, request) {
    const generation = epoch
    const seat = current(event)
    if (!seat || request?.httpMethod !== 'POST' || !(request.bodyBytes instanceof Uint8Array)
        || !scopedBody(request.endpoint, request.bodyBytes, seat) || !child.connected) throw unavailable()
    // The body copy fixes the exact bytes used for both the IPC grant and eventual forwarding.
    const bytes = Buffer.from(request.bodyBytes)
    const endpoint = request.endpoint
    const now = Date.now()
    for (const [token, record] of issued) if (record.allowUntil <= now) issued.delete(token)
    if (pending.size + issued.size >= maximumGrants) throw unavailable()

    const requestId = nextRequest++
    const grant = await new Promise((resolve, reject) => {
      const complete = result => {
        if (!pending.delete(requestId)) return
        clearTimeout(timer)
        if (result === undefined) reject(unavailable())
        else resolve(result)
      }
      const timer = setTimeout(complete, 15000)
      pending.set(requestId, complete)
      try {
        child.send({
          type: 'scene-memory-origin-grant', requestId,
          request: { endpoint, httpMethod: 'POST', bodyBytesBase64: bytes.toString('base64'), source: seat },
        }, error => { if (error) complete() })
      } catch {
        complete()
      }
    })
    if (generation !== epoch || !sameSeat(seat, current(event)) || typeof grant?.token !== 'string'
        || !/^[A-Za-z0-9_-]{43}$/u.test(grant.token) || !Number.isSafeInteger(grant.expiresAt)
        || grant.expiresAt <= Date.now() || grant.expiresAt > Date.now() + 15000
        || typeof grant.hostEpoch !== 'string' || !grant.hostEpoch || issued.has(grant.token)) throw unavailable()
    issued.set(grant.token, { event, seat, endpoint, digest: digest(bytes), allowUntil: grant.expiresAt, used: false })
    return { token: grant.token, expiresAt: grant.expiresAt, hostEpoch: grant.hostEpoch }
  }

  async function authorize(request, endpoint, authorized) {
    const token = request.headers.get(grantHeader)
    const record = issued.get(token)
    const seat = roleSeat(authorized())
    if (!record || !sameSeat(record.seat, seat) || record.endpoint !== endpoint
        || record.allowUntil <= Date.now()) return null
    const bytes = await boundedBytes(request)
    if (issued.get(token) !== record || bytes === null || digest(bytes) !== record.digest || signal.aborted
        || !sameSeat(seat, current(record.event)) || !sameSeat(seat, roleSeat(authorized()))
        || record.allowUntil <= Date.now()) return null
    // RC3 allows a bounded repeat of the identical RPC body for its response replay.
    if (!record.used) {
      record.used = true
      record.allowUntil = Date.now() + 30000
    }
    return { token, bytes, endpoint, sessionId: seat.sessionId, isCurrent: () => issued.get(token) === record && !signal.aborted
      && sameSeat(seat, current(record.event)) && sameSeat(seat, roleSeat(authorized())) }
  }

  return { issue, accept, authorize, invalidate }
}

module.exports = { createRoleGrantTransport, grantHeader, boundedBytes }
