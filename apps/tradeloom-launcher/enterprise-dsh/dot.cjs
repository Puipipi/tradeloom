// Only the signed-in owner main window participates. Never accept a URL or
// a session identifier from a task. A lost receipt is not a retry signal.
const roles = new Set(['center', 'user-profile', 'product', 'order-production', 'delivery'])
const path = '/enterprise/workbench/assistant/dot/'

// Electron can report a failure after show() returns. Keep an unknown
// outcome distinct from a confirmed failure so it is never retried blindly.
function showMailNotification(toast, signal) {
  if (signal.aborted) return null
  return new Promise(resolve => {
    const shown = () => finish(true)
    const failed = () => finish(false)
    const uncertain = () => finish(null)
    const timer = setTimeout(uncertain, 10000)
    function finish(result) {
      clearTimeout(timer)
      toast.removeListener('show', shown)
      toast.removeListener('failed', failed)
      signal.removeEventListener('abort', uncertain)
      resolve(result)
    }
    toast.once('show', shown)
    toast.once('failed', failed)
    signal.addEventListener('abort', uncertain, { once: true })
    try { toast.show() } catch { failed() }
  })
}

async function tick({ session, base, revision, signal, authorize, dispatch, notify, onMail }) {
  const url = base + path
  async function request(token, args) {
    const headers = { Origin: base, Referer: base + '/enterprise/business/automation/', 'X-TradeLoom-Revision': revision }
    if (token) {
      headers['X-CSRFToken'] = token
      headers['Content-Type'] = 'application/x-www-form-urlencoded;charset=UTF-8'
    }
    const result = await session.fetch(url, {
      headers, redirect: 'error', cache: 'no-store', credentials: 'include',
      signal: AbortSignal.any([signal, AbortSignal.timeout(30000)]),
      ...(token ? { method: 'POST', body: new URLSearchParams(args).toString() } : {}),
    })
    if (!result.ok || result.redirected || (result.url && result.url !== url) || signal.aborted) return null
    return result.json()
  }
  const config = await request()
  if (config?.enabled !== true || !/^[a-zA-Z0-9]{32,64}$/u.test(config.token)) return
  // Do not impose a full poll interval between tasks due together. Each
  // claim, delivery and receipt is still separate and must complete in order.
  const seen = new Set()
  let receipt
  while (seen.size < 5) {
    if (signal.aborted || !await authorize() || signal.aborted) return
    const result = await request(config.token, { action: 'claim' })
    const job = result?.job
    if (!job || typeof job.id !== 'string' || !/^[0-9a-f]{32}$/u.test(job.id) || seen.has(job.id)
        || !roles.has(job.role) || !['mail', 'daily'].includes(job.kind)
        || typeof job.text !== 'string' || !job.text.trim() || job.text.length > 2000
        || signal.aborted || !await authorize() || signal.aborted) return
    seen.add(job.id)
    let status = 'unconfirmed'
    try {
      if (job.kind === 'mail') {
        // Mail stays local and never becomes a prompt or a reply.
        // A manual retry concerns the system toast only. The local event
        // cannot change the receipt, even if its surface has gone away.
        if (job.role === 'center' && (job.mail_id === undefined || job.mail_id === job.id)) {
          try { onMail?.(job.id, job.text) } catch { /* independent of the toast */ }
        }
        const shown = await notify(job.text)
        status = shown === true ? 'notified' : shown === false ? 'not_sent' : 'unconfirmed'
      } else {
        status = await dispatch(job)
      }
    } catch {
      // Delivery may already have taken place. Never auto-retry.
      status = 'unconfirmed'
    }
    if (signal.aborted || !await authorize() || signal.aborted) return
    receipt = await request(config.token, { action: 'ack', id: job.id, status })
    if (receipt?.ok !== true || receipt.more !== true
        || status !== (job.kind === 'mail' ? 'notified' : 'queued')) break
  }
  return receipt
}

function startDot(options) {
  let pending = false
  const run = async () => {
    if (pending || options.signal.aborted) return
    pending = true
    try { await tick(options) } catch { /* Retry polling, never resend a claimed job. */ }
    finally { pending = false }
  }
  const timer = setInterval(run, 30000)
  timer.unref?.()
  const first = setTimeout(run, 5000)
  first.unref?.()
  options.signal.addEventListener('abort', () => { clearInterval(timer); clearTimeout(first) }, { once: true })
}
module.exports = { startDot, tick, showMailNotification }
