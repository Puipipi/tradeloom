'use strict'

const fs = require('node:fs/promises')
const path = require('node:path')
const { randomUUID } = require('node:crypto')

const id = /^[a-f0-9]{32}$/u
const tunnelId = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/u
const dnsName = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/u
const apiToken = /^[A-Za-z0-9_-]{35,128}$/u
const connectorToken = /^[A-Za-z0-9+/=_-]{80,4096}$/u

const operations = {
  readZone: ['读取站点区域', '目标区域的 Zone Read（Zone / Zone / Read）'],
  verifyAccountToken: ['验证账户 API 令牌', '令牌是否属于所选账户且处于启用状态'],
  verifyUserToken: ['验证用户 API 令牌', '用户令牌的启用状态及其账户和区域范围'],
  readTunnel: ['查找专用隧道', '同账户的 Cloudflare Tunnel Read 或 Write'],
  createTunnel: ['创建专用隧道', '同账户的 Cloudflare Tunnel Write'],
  readRoute: ['读取隧道路由配置', '同账户的 Cloudflare Tunnel Read 或 Write'],
  writeRoute: ['写入隧道路由配置', '同账户的 Cloudflare Tunnel Write'],
  readDns: ['读取目标域名的 DNS 记录', '目标区域的 DNS Read 或 Write'],
  writeDns: ['创建目标域名的 DNS CNAME 记录', '目标区域的 DNS Write'],
  readConnectorToken: ['获取隧道连接器令牌', '同账户的 Cloudflare Tunnel Write'],
}

class PublishError extends Error {
  constructor(message, status) {
    super(message)
    this.status = status
  }
}

function validatePublish(input) {
  const hostname = typeof input?.hostname === 'string' ? input.hostname.trim().toLowerCase() : ''
  const zone = typeof input?.zone === 'string' ? input.zone.trim().toLowerCase() : ''
  const token = typeof input?.token === 'string' ? input.token.trim() : ''
  if (hostname.length > 253 || zone.length > 253 || !dnsName.test(hostname) || !dnsName.test(zone)
      || hostname.slice(hostname.indexOf('.') + 1) !== zone || !apiToken.test(token)) {
    throw new PublishError('请输入 Cloudflare 区域内的工作台网址和有效 API 令牌。')
  }
  return { hostname, zone, token }
}

function createCloudflareApi(token, fetch, signal, report) {
  return async (operation, resource, method = 'GET', data) => {
    const [step, access] = operation
    report?.(step + '…')
    let response
    let payload
    try {
      response = await fetch('https://api.cloudflare.com/client/v4' + resource, {
        method, redirect: 'error', credentials: 'omit', cache: 'no-store',
        headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
        body: data === undefined ? undefined : JSON.stringify(data), signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(15000)]) : AbortSignal.timeout(15000),
      })
      if (response.ok) payload = await response.json()
    } catch {
      if (signal) throw new PublishError('读取域名超时或连接失败，请检查网络后重试。')
      throw new PublishError(`Cloudflare 发布在「${step}」时未收到有效响应。请检查连接，稍后用同一域名重试。`)
    }
    if (response.status === 403 && operation === operations.createTunnel) {
      const ray = response.headers?.get('cf-ray')
      const correlation = typeof ray === 'string' && ray.length === 20 && /^[0-9a-fA-F]{16}-[A-Z]{3}$/.test(ray)
        ? `Cloudflare Ray ID：${ray}。` : ''
      throw new PublishError(`Cloudflare 拒绝在所选域名的所属账户中创建专用隧道（HTTP 403）。请核对该账户的 Cloudflare Tunnel Write 权限及令牌有效期，然后用同一域名重试。${correlation}`, 403)
    }
    if (response.status === 401 || response.status === 403) {
      throw new PublishError(`Cloudflare 拒绝「${step}」。请核对${access}及令牌有效期，然后用同一域名重试。`, response.status)
    }
    if (response.status === 404 && method === 'GET') return null
    const multiplePages = (payload?.result_info?.total_pages ?? 1) > 1
    if (!response.ok || !payload || payload.success !== true || !Object.hasOwn(payload, 'result')
        || (multiplePages && operation !== operations.readZone)) {
      throw new PublishError(`Cloudflare 未确认「${step}」。请检查 Cloudflare 状态，稍后用同一域名重试。`)
    }
    if (multiplePages && operation === operations.readZone && Array.isArray(payload.result)) {
      const requested = Number(new URL(resource, 'https://api.cloudflare.com').searchParams.get('page') || 1)
      if (!Number.isInteger(payload.result_info.total_pages) || (payload.result_info.page != null && payload.result_info.page !== requested)) {
        throw new PublishError('Cloudflare 域名列表分页异常，请重新读取。')
      }
      Object.defineProperty(payload.result, 'hasMore', { value: requested < payload.result_info.total_pages })
    }
    return payload.result
  }
}

async function readExactDns(api, dnsBase, name) {
  const records = await api(operations.readDns, dnsBase + '?' + new URLSearchParams({ 'name.exact': name }))
  if (!Array.isArray(records) || records.some(record => record.name !== name)) throw new PublishError('无法核对发布域名的 DNS 记录。')
  return records
}

function checkExactDnsOwnership(records, journal, content) {
  const [record] = records
  if (records.length && (records.length !== 1 || !journal?.dnsAttempted || record.type !== 'CNAME'
      || record.proxied !== true || record.content !== content || !id.test(record.id)
      || record.comment !== journal.name || (journal.dnsId && record.id !== journal.dnsId))) {
    throw new PublishError('此域名已有 DNS 记录，当前安装无法确认归属。要连接原公司，请登录保留了原公司数据的服务端，在「个人端连接地址」核对并复制公司连接。新公司请选择尚未使用的域名。')
  }
}

async function writeJournal(file, value) {
  const temporary = file + '.' + randomUUID()
  try {
    await fs.writeFile(temporary, JSON.stringify(value) + '\n', { flag: 'wx' })
    await fs.rename(temporary, file)
  } finally { await fs.rm(temporary, { force: true }).catch(() => {}) }
}

async function completedCloudflareTunnelId(dataRoot, origin) {
  if (!origin.startsWith('https://')) return null
  try {
    const journal = JSON.parse(await fs.readFile(path.join(dataRoot, 'cloudflare-publish.json'), 'utf8'))
    // The configured HTTPS origin and completed local preparation identify the
    // publish record. The caller separately verifies the public company link.
    return !!journal && typeof journal === 'object' && !Array.isArray(journal)
      && typeof journal.hostname === 'string' && journal.hostname.length <= 253
      && dnsName.test(journal.hostname) && origin === 'https://' + journal.hostname
      && [journal.accountId, journal.zoneId, journal.dnsId].every(value => typeof value === 'string' && id.test(value))
      && typeof journal.name === 'string' && /^tradeloom-[a-f0-9]{32}$/u.test(journal.name)
      && typeof journal.tunnelId === 'string' && tunnelId.test(journal.tunnelId)
      && typeof journal.origin === 'string' && /^http:\/\/127\.0\.0\.1:[1-9]\d{3,4}$/u.test(journal.origin)
      && journal.tunnelAttempted === true && journal.configVerified === true && journal.dnsAttempted === true ? journal.tunnelId : null
  } catch { return null }
}

async function hasCompletedCloudflarePublish(dataRoot, origin) {
  return Boolean(await completedCloudflareTunnelId(dataRoot, origin))
}

async function readPublishJournal(dataRoot, origin) {
  const file = path.join(dataRoot, 'cloudflare-publish.json')
  const journal = JSON.parse(await fs.readFile(file, 'utf8').catch(error => {
    if (error.code === 'ENOENT') return 'null'
    throw error
  }))
  if (journal !== null) {
    if (!journal || typeof journal !== 'object' || Array.isArray(journal)
        || !dnsName.test(journal.hostname || '') || !id.test(journal.zoneId || '')
        || !id.test(journal.accountId || '') || journal.origin !== origin
        || !/^tradeloom-[a-f0-9]{32}$/u.test(journal.name || '')
        || (journal.tunnelId !== undefined && !tunnelId.test(journal.tunnelId))
        || (journal.dnsId !== undefined && !id.test(journal.dnsId))) {
      throw new PublishError('本安装已有无法确认的 Cloudflare 发布记录，请由维护人员核对。')
    }
  }
  return journal
}

// Only return validated names. The publish path re-resolves the selected zone,
// checks the account and DNS ownership, then asks for explicit confirmation.
async function listCloudflareZones({ dataRoot, origin, fetch, signal }, value) {
  const token = typeof value === 'string' ? value.trim() : ''
  if (!apiToken.test(token)) throw new PublishError('请填写完整的 Cloudflare API 令牌。')
  if (!/^http:\/\/127\.0\.0\.1:[1-9]\d{3,4}$/u.test(origin)) throw new PublishError('仅允许在服务器本机读取域名。')
  const journal = await readPublishJournal(dataRoot, origin)
  const api = createCloudflareApi(token, fetch, signal)
  const zones = new Map()
  for (let page = 1; ; page++) {
    if (page > 100) throw new PublishError('可见域名过多，请缩小令牌的区域范围。')
    const query = new URLSearchParams({ status: 'active', per_page: '50', page: String(page), order: 'name' })
    const records = await api(operations.readZone, '/zones?' + query)
    if (!Array.isArray(records) || records.length > 50 || (records.hasMore && !records.length)) {
      throw new PublishError('域名列表不完整，请重新读取。')
    }
    for (const item of records) {
      if (item?.status !== 'active' || typeof item.name !== 'string' || !dnsName.test(item.name)
          || item.name.length > 253 || !id.test(item.id) || !id.test(item.account?.id)) {
        throw new PublishError('无法核实 Cloudflare 返回的域名，请检查区域读取权限。')
      }
      if (zones.has(item.name)) throw new PublishError('检测到重复域名，请将令牌授权范围限定到目标账户。')
      zones.set(item.name, item)
    }
    if (!records.hasMore) break
  }
  if (!zones.size) throw new PublishError('没有找到已启用的域名。请先在 Cloudflare 添加并启用域名，或检查令牌的 Zone Read 范围。')
  if (journal) {
    const name = journal.hostname.slice(journal.hostname.indexOf('.') + 1)
    const selected = zones.get(name)
    if (selected?.id !== journal.zoneId || selected.account.id !== journal.accountId) {
      throw new PublishError('令牌无法读取本机已绑定的域名，请检查账户和区域权限。')
    }
    return { zones: [name], boundHost: journal.hostname }
  }
  return { zones: [...zones.keys()].sort(), boundHost: '' }
}

async function resolveCloudflareTarget({ dataRoot, fetch, origin, report }, input) {
  const token = typeof input?.token === 'string' ? input.token.trim() : ''
  const suppliedHostname = typeof input?.hostname === 'string' ? input.hostname.trim() : ''
  const httpsAddress = /^https:\/\/([^/?#:@]+)\/?$/iu.exec(suppliedHostname)
  const hostname = (httpsAddress ? httpsAddress[1] : suppliedHostname).toLowerCase()
  if (suppliedHostname.startsWith('https://') && !httpsAddress) {
    throw new PublishError('请输入工作台网址，不要包含路径、端口或其他地址部分。')
  }
  if (!apiToken.test(token)) throw new PublishError('请输入有效的 Cloudflare API 令牌。')
  if (!/^http:\/\/127\.0\.0\.1:[1-9]\d{3,4}$/u.test(origin)) throw new PublishError('请从本机 HTTP 管理页面发布。')
  const api = createCloudflareApi(token, fetch, undefined, report)
  const journal = await readPublishJournal(dataRoot, origin)
  let zone
  let targetHost
  if (journal !== null) {
    const record = await api(operations.readZone, '/zones/' + journal.zoneId)
    zone = record && [record]
    if (zone?.length !== 1 || record.id !== journal.zoneId || record.account?.id !== journal.accountId
        || record.status !== 'active' || journal.hostname.slice(journal.hostname.indexOf('.') + 1) !== record.name) {
      throw new PublishError('无法用当前令牌核实本安装已绑定的 Cloudflare 区域。')
    }
    targetHost = journal.hostname
    if (hostname && hostname !== targetHost) {
      const retryFields = ['hostname', 'zoneId', 'accountId', 'origin', 'name', 'tunnelAttempted', 'createDenied']
      if (!dnsName.test(hostname) || hostname.slice(hostname.indexOf('.') + 1) !== record.name
          || journal.tunnelAttempted !== true || journal.createDenied !== true
          || Object.keys(journal).some(key => !retryFields.includes(key))) {
        throw new PublishError('本安装已有发布记录，请继续使用记录中的域名。')
      }
      targetHost = hostname
    }
  } else if (hostname) {
    const separator = hostname.indexOf('.')
    const name = separator > 0 ? hostname.slice(separator + 1) : ''
    if (!dnsName.test(hostname) || !dnsName.test(name)) throw new PublishError('请输入该区域内的一级子域名工作台网址。')
    const zones = await api(operations.readZone, '/zones?' + new URLSearchParams({ name, status: 'active' }))
    const [selected] = Array.isArray(zones) ? zones : []
    if (zones?.hasMore || zones?.length !== 1 || selected?.name !== name || selected.status !== 'active'
        || !id.test(selected.id) || !id.test(selected.account?.id)) {
      throw new PublishError('Cloudflare 未返回唯一的启用区域。请核对工作台网址和令牌的区域读取权限。')
    }
    zone = [selected]
    targetHost = hostname
  } else {
    const zones = await api(operations.readZone, '/zones?' + new URLSearchParams({ status: 'active', per_page: '5' }))
    if (!Array.isArray(zones) || zones.hasMore || zones.length !== 1 || !zones[0] || zones[0].status !== 'active'
        || !dnsName.test(zones[0].name || '') || !id.test(zones[0].id) || !id.test(zones[0].account?.id)) {
      return { needsHostname: true, message: '检测到多个区域或无法安全判断默认域名。请填写工作台网址。' }
    }
    zone = zones
    targetHost = 'workbench.' + zones[0].name
  }
  const selected = zone[0]
  const accountToken = await api(operations.verifyAccountToken, '/accounts/' + selected.account.id + '/tokens/verify').catch(error => {
    if (error instanceof PublishError && [401, 403].includes(error.status)) return null
    throw error
  })
  const verifiedToken = accountToken ?? await api(operations.verifyUserToken, '/user/tokens/verify')
  if (verifiedToken?.status !== 'active') throw new PublishError('Cloudflare 未确认此 API 令牌处于启用状态。')
  const dnsBase = '/zones/' + selected.id + '/dns_records'
  const priorOwnership = journal?.hostname === targetHost ? journal : null
  const priorContent = priorOwnership?.dnsAttempted === true && tunnelId.test(priorOwnership.tunnelId || '')
    ? priorOwnership.tunnelId + '.cfargotunnel.com' : null
  checkExactDnsOwnership(await readExactDns(api, dnsBase, targetHost), priorOwnership, priorContent)
  return { hostname: targetHost, zone: selected.name, target: 'https://' + targetHost }
}

async function prepareCloudflare({ dataRoot, fetch, connector, authorize, origin, report }, input) {
  const { hostname, zone, token } = validatePublish(input)
  if (!/^http:\/\/127\.0\.0\.1:[1-9]\d{3,4}$/u.test(origin)) throw new PublishError('请从本机 HTTP 管理页面发布。')
  const target = 'https://' + hostname
  const api = createCloudflareApi(token, fetch, undefined, report)
  const reauthorize = async () => {
    if (!await authorize()) throw new PublishError('管理员权限已变化，请重新登录后再试。')
  }
  // The runtime preflight happens before the first network write.
  if (!await connector('check')) throw new PublishError('未找到发布所需的受信 Cloudflare 连接器，请使用完整的 Windows 服务器包。')
  const zones = await api(operations.readZone, '/zones?' + new URLSearchParams({ name: zone, status: 'active' }))
  const [selected] = Array.isArray(zones) ? zones : []
  if (zones?.hasMore || zones?.length !== 1 || selected?.name !== zone || selected.status !== 'active'
      || !id.test(selected.id) || !id.test(selected.account?.id)) {
    throw new PublishError('Cloudflare 未返回唯一的启用区域。请核对区域名称和令牌的区域读取权限。')
  }
  const accountToken = await api(operations.verifyAccountToken, '/accounts/' + selected.account.id + '/tokens/verify').catch(error => {
    if (error instanceof PublishError && [401, 403].includes(error.status)) return null
    throw error
  })
  const verifiedToken = accountToken ?? await api(operations.verifyUserToken, '/user/tokens/verify')
  if (verifiedToken?.status !== 'active') throw new PublishError(`Cloudflare「${accountToken ? operations.verifyAccountToken[0] : operations.verifyUserToken[0]}」未返回启用状态。请核对令牌后用同一域名重试。`)
  const binding = { hostname, zoneId: selected.id, accountId: selected.account.id, origin }
  const file = path.join(dataRoot, 'cloudflare-publish.json')
  let journal = JSON.parse(await fs.readFile(file, 'utf8').catch(error => {
    if (error.code === 'ENOENT') return 'null'
    throw error
  }))
  if (journal && (['accountId', 'zoneId', 'origin'].some(key => journal[key] !== binding[key])
      || !/^tradeloom-[a-f0-9]{32}$/u.test(journal.name)
      || (journal.tunnelId !== undefined && !tunnelId.test(journal.tunnelId)))) {
    throw new PublishError('本安装已有不同的 Cloudflare 发布记录。请在原域名继续，或由维护人员核对后处理。')
  }

  const tunnelBase = '/accounts/' + binding.accountId + '/cfd_tunnel'
  const dnsBase = '/zones/' + binding.zoneId + '/dns_records'
  const readDns = (name = hostname) => readExactDns(api, dnsBase, name)
  const checkDns = (records, content) => checkExactDnsOwnership(records, journal, content)
  const findTunnel = async () => {
    const tunnels = await api(operations.readTunnel, tunnelBase + '?' + new URLSearchParams({ name: journal.name, is_deleted: 'false' }))
    if (!Array.isArray(tunnels) || tunnels.some(item => item.name !== journal.name) || tunnels.length > 1) {
      throw new PublishError('无法唯一确认本安装的 Cloudflare 隧道。')
    }
    const [tunnel] = tunnels
    if (tunnel && (tunnel.config_src !== 'cloudflare' || tunnel.deleted_at || !tunnelId.test(tunnel.id)
        || (tunnel.account_tag && tunnel.account_tag !== binding.accountId))) {
      throw new PublishError('Cloudflare 隧道与本安装的发布记录不一致。')
    }
    return tunnel
  }
  if (journal && journal.hostname !== hostname) {
    // Only a confirmed rejection with no earlier uncertain POST may be retired.
    const fields = ['hostname', 'zoneId', 'accountId', 'origin', 'name', 'tunnelAttempted', 'createDenied']
    if (!dnsName.test(journal.hostname) || journal.hostname.slice(journal.hostname.indexOf('.') + 1) !== zone
        || journal.createDenied !== true || journal.tunnelAttempted !== true
        || Object.keys(journal).some(key => !fields.includes(key))) {
      throw new PublishError('无法确认原发布未创建资源。请在原域名继续，或由维护人员核对后处理。')
    }
    if ((await readDns(journal.hostname)).length || await findTunnel()) {
      throw new PublishError('原发布域名或隧道已有资源，请由维护人员核对。')
    }
    checkDns(await readDns())
    await reauthorize()
    await fs.writeFile(file + '.retired-' + randomUUID(), JSON.stringify(journal) + '\n', { flag: 'wx' })
    journal = { ...binding, name: 'tradeloom-' + randomUUID().replaceAll('-', '') }
    await writeJournal(file, journal)
  }
  checkDns(await readDns(), journal?.tunnelId && journal.tunnelId + '.cfargotunnel.com')
  await reauthorize()
  if (!journal) {
    journal = { ...binding, name: 'tradeloom-' + randomUUID().replaceAll('-', '') }
    // Exclusive first claim. Each later remote mutation is recoverable by its recorded intent.
    await fs.writeFile(file, JSON.stringify(journal) + '\n', { flag: 'wx' })
  }
  const save = async patch => {
    journal = { ...journal, ...patch }
    await writeJournal(file, journal)
  }
  let tunnel = await findTunnel()
  if (journal.tunnelId ? tunnel?.id !== journal.tunnelId : tunnel && !journal.tunnelAttempted) {
    throw new PublishError('Cloudflare 隧道与本安装的发布记录不一致。')
  }
  if (!tunnel) {
    const noUncertainAttempt = !journal.tunnelAttempted || journal.createDenied === true
    await reauthorize()
    await save({ tunnelAttempted: true, createDenied: false })
    await reauthorize()
    try {
      await api(operations.createTunnel, tunnelBase, 'POST', { name: journal.name, config_src: 'cloudflare' })
    } catch (error) {
      if (noUncertainAttempt && error instanceof PublishError && error.status === 403) await save({ createDenied: true })
      throw error
    }
    tunnel = await findTunnel()
    if (!tunnel) throw new PublishError('Cloudflare 尚未返回新隧道。请用同一域名重试。')
  }
  if (!journal.tunnelId) await save({ tunnelId: tunnel.id })
  const tunnelPath = tunnelBase + '/' + tunnel.id
  const config = { ingress: [{ hostname, service: origin, originRequest: { httpHostHeader: hostname } }, { service: 'http_status:404' }] }
  const validEnvelope = current => current && (current.source === undefined || current.source === 'cloudflare')
    && (current.tunnel_id === undefined || current.tunnel_id === tunnel.id)
    && (current.account_id === undefined || current.account_id === binding.accountId)
  const emptyObject = object => object === undefined || object === null
    || (typeof object === 'object' && !Array.isArray(object) && Object.keys(object).length === 0)
  const isPublicConfig = value => value && Object.entries(value).every(([key, field]) =>
    key === 'ingress' || (key === 'originRequest' && emptyObject(field))
      || (key === 'warp-routing' && (emptyObject(field)
        || (Object.keys(field).length === 1 && field.enabled === false))))
  const matchedRoute = (entry, host, service) => entry?.service === service && (entry.hostname || '') === host
    && (entry.path === undefined || entry.path === '')
    && Object.keys(entry).every(key => ['hostname', 'path', 'service', 'originRequest'].includes(key))
    && (host ? entry.originRequest?.httpHostHeader === host && Object.keys(entry.originRequest).length === 1
      : emptyObject(entry.originRequest))
  const expected = current => validEnvelope(current) && isPublicConfig(current.config)
    && current.config.ingress?.length === 2
    && matchedRoute(current.config.ingress[0], hostname, origin)
    && matchedRoute(current.config.ingress[1], '', 'http_status:404')
  const fresh = current => current === null || (validEnvelope(current) && (current.version === undefined || current.version === 0)
    && (emptyObject(current.config) || (isPublicConfig(current.config)
      && (current.config.ingress === undefined || current.config.ingress.length === 0
        || (current.config.ingress.length === 1 && matchedRoute(current.config.ingress[0], '', 'http_status:404'))))))
  const current = await api(operations.readRoute, tunnelPath + '/configurations')
  if (!expected(current)) {
    if (journal.configVerified || !fresh(current)) throw new PublishError('本安装的 Cloudflare 隧道配置已变化，请由维护人员核对。')
    await reauthorize()
    await api(operations.writeRoute, tunnelPath + '/configurations', 'PUT', { config })
    if (!expected(await api(operations.readRoute, tunnelPath + '/configurations'))) throw new PublishError('Cloudflare 隧道配置未通过读回核对。')
  }
  if (!journal.configVerified) await save({ configVerified: true })

  const content = tunnel.id + '.cfargotunnel.com'
  let records = await readDns()
  checkDns(records, content)
  if (!records.length) {
    if (journal.dnsId) throw new PublishError('本安装记录的 DNS 条目已移除，请由维护人员核对。')
    await save({ dnsAttempted: true })
    await reauthorize()
    await api(operations.writeDns, dnsBase, 'POST', { type: 'CNAME', name: hostname, content, proxied: true, ttl: 1, comment: journal.name })
    records = await readDns()
    checkDns(records, content)
    if (!records.length) throw new PublishError('Cloudflare 尚未返回 DNS 条目。请用同一域名重试。')
  }
  if (!journal.dnsId) await save({ dnsId: records[0].id })

  const runtimeToken = await api(operations.readConnectorToken, tunnelPath + '/token')
  if (typeof runtimeToken !== 'string' || !connectorToken.test(runtimeToken)) throw new PublishError('Cloudflare 未返回可用的隧道连接器凭据。')
  await reauthorize()
  report?.('正在准备本机连接器…')
  if (!await connector('prepare', { target, tunnelId: tunnel.id, token: runtimeToken })) {
    throw new PublishError('无法为当前 Windows 用户保存专用连接器。请核对安装目录与权限。')
  }
  return target
}

module.exports = { listCloudflareZones, prepareCloudflare, resolveCloudflareTarget, validatePublish, PublishError, hasCompletedCloudflarePublish, completedCloudflareTunnelId }
