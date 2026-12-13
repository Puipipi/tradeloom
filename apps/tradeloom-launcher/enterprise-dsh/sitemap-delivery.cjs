const taskIdPattern = /^[a-f0-9]{32}$/u
const attemptIdPattern = /^[a-f0-9]{32}$/u
const statuses = new Set(['ready', 'sending', 'queued', 'unconfirmed', 'not_sent'])
const countKeys = ['added', 'removed', 'modified', 'total', 'sitemaps']
const inboxPath = '/enterprise/workbench/assistant/sitemap-deliveries/'

function safeCounts(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)
      || Object.keys(value).sort().join(',') !== [...countKeys].sort().join(',')) return null
  const counts = {}
  for (const key of countKeys) {
    if (!Number.isSafeInteger(value[key]) || value[key] < 0) return null
    counts[key] = value[key]
  }
  return Object.freeze(counts)
}

function safeDeliveryScalars(value, requireAcceptedAt) {
  if (!value || typeof value !== 'object' || Array.isArray(value)
      || typeof value.task_id !== 'string' || !taskIdPattern.test(value.task_id)
      || !Number.isSafeInteger(value.event_revision) || value.event_revision < 0
      || !statuses.has(value.delivery_status)
      || (requireAcceptedAt && (typeof value.accepted_at !== 'string' || !Number.isFinite(Date.parse(value.accepted_at))))) return null
  const counts = safeCounts(value.counts)
  return counts && { task_id: value.task_id, event_revision: value.event_revision,
    counts, delivery_status: value.delivery_status, ...(requireAcceptedAt ? { accepted_at: value.accepted_at } : {}) }
}

function safeDeliveryItem(value) {
  if (!value || Object.keys(value).sort().join(',') !== 'accepted_at,counts,delivery_status,event_revision,task_id') return null
  const item = safeDeliveryScalars(value, true)
  return item ? Object.freeze(item) : null
}

function safeInbox(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)
      || Object.keys(value).sort().join(',') !== 'csrf_token,items'
      || typeof value.csrf_token !== 'string' || !value.csrf_token || value.csrf_token.length > 512
      || !Array.isArray(value.items) || value.items.length > 20) return null
  const items = value.items.map(safeDeliveryItem)
  if (items.some(item => item === null) || new Set(items.map(item => item.task_id)).size !== items.length) return null
  return { csrfToken: value.csrf_token, items }
}

function safeClaim(value, taskId, expected) {
  if (!value || Object.keys(value).sort().join(',') !== 'attempt_id,counts,delivery_status,event_revision,task_id'
      || typeof value.attempt_id !== 'string' || !attemptIdPattern.test(value.attempt_id)) return null
  const item = safeDeliveryScalars(value, false)
  if (!item || item.task_id !== taskId || item.delivery_status !== 'sending'
      || item.event_revision !== expected.event_revision
      || countKeys.some(key => item.counts[key] !== expected.counts[key])) return null
  return { ...item, attempt_id: value.attempt_id }
}

function deliveryPrompt(item) {
  const { added, removed, modified, total, sitemaps } = item.counts
  return [
    '请为已经创建的站点地图人工复核任务草拟审核建议，不要创建新任务。',
    '只使用以下变更数量；不要写入业务数据，不要访问外部网站。',
    `新增 ${added}，移除 ${removed}，修改 ${modified}，合计 ${total}，站点地图 ${sitemaps}。`,
    '输出供人工复核的建议；不代表复核完成。',
  ].join('\n')
}

async function fetchInbox({ session, base, source, signal }) {
  const url = base + inboxPath
  const response = await session.fetch(url, { method: 'GET', cache: 'no-store', credentials: 'include',
    redirect: 'error', signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]),
    headers: { Origin: base, Referer: source } })
  if (!response.ok || response.redirected || (response.url && response.url !== url)) return null
  let body
  try { body = safeInbox(await response.json()) } catch { return null }
  return body
}

async function postDelivery({ session, base, source, url, csrfToken, body, signal }) {
  const response = await session.fetch(url, { method: 'POST', cache: 'no-store', credentials: 'include',
    redirect: 'error', signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]),
    headers: { 'content-type': 'application/json', 'x-csrftoken': csrfToken, Origin: base, Referer: source },
    body: JSON.stringify(body) })
  if (!response.ok || response.redirected || (response.url && response.url !== url)) return null
  try { return await response.json() } catch { return null }
}

module.exports = { taskIdPattern, attemptIdPattern, inboxPath, safeCounts, safeDeliveryItem, safeInbox,
  safeClaim, deliveryPrompt, fetchInbox, postDelivery }
