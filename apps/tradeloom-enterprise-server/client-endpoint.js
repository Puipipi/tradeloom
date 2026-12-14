'use strict'

const draft = document.querySelector('#draft')
const result = document.querySelector('#result')
const company = document.getElementById('company-name')
const publicationStatus = document.getElementById('publication-status')
const publicationHelp = document.getElementById('publication-help')
const buttons = ['copy', 'probe', 'save', 'activate', 'save-company'].map(id => document.getElementById(id))
const [copy, probe, save, activate, saveCompany] = buttons
const publishHost = document.getElementById('publish-host')
const publishToken = document.getElementById('publish-token')
const publish = document.getElementById('publish')
const retry = document.getElementById('retry-read')
const endpoint = window.clientEndpoint
let ready = false
let canCopy = false
let localSetup = false
let pending = null
let probing = false

function renderControls() {
  const frozen = !ready || pending === publish || pending === activate
  draft.disabled = frozen || pending === save
  company.disabled = frozen || pending === saveCompany
  publishToken.disabled = frozen || !localSetup
  zoneRetry.disabled = frozen || !localSetup || discovering
  zoneSelect.disabled = frozen || zones.length < 2
  document.getElementById('zone-fields').hidden = !zones.length
  document.getElementById('host-fields').hidden = !zones.includes(zoneSelect.value)
  publishHost.disabled = frozen || !zones.includes(zoneSelect.value)
  for (const button of [copy, save, saveCompany, activate, publish]) {
    button.disabled = frozen || Boolean(pending) || (button === copy && !canCopy)
      || ((!localSetup || probing) && (button === activate || button === publish))
  }
  publish.disabled = publish.disabled || !validHost() || !publishToken.value?.trim()
  probe.disabled = frozen || probing
  retry.hidden = ready || Boolean(pending)
  result.hidden = !ready
}

async function run(button, message, operation, update) {
  if (pending || (button !== retry && !ready)) return
  pending = button
  renderControls()
  result.textContent = message
  try {
    const response = await operation()
    if (response.ok) update?.(response)
    result.textContent = response.message || ''
    if (response.ok === false && ready) result.scrollIntoView?.({ block: 'nearest' })
  } catch { result.textContent = '操作未确认完成，请核对服务器状态后重试。' }
  finally {
    pending = null
    if (!ready) publicationStatus.textContent = result.textContent || '暂时无法读取服务器设置。'
    renderControls()
  }
}

const probeResult = document.getElementById('probe-result')
draft.addEventListener('input', () => { probeResult.textContent = '' })
probe.addEventListener('click', async () => {
  if (probe.disabled) return
  const target = draft.value
  probing = true
  renderControls()
  probeResult.textContent = '正在检查 HTTPS 连通性…'
  let message
  try { message = (await endpoint.probe(target)).message }
  catch { message = '未能完成连通检查，请重试。' }
  finally {
    probing = false
    probeResult.textContent = draft.value === target ? message : '地址已更改，请重新检查。'
    renderControls()
  }
})
copy.addEventListener('click', () => {
  void run(copy, '正在核验公网服务、公司身份和复制权限…', endpoint.copy)
})
saveCompany.addEventListener('click', () => {
  void run(saveCompany, '正在保存公司名称…', () => endpoint.saveCompany(company.value),
    response => {
      company.value = response.company.companyName
      document.getElementById('company-display').textContent = company.value
    })
})
save.addEventListener('click', () => {
  void run(save, '正在保存草稿…', () => endpoint.save(draft.value), response => {
    draft.value = response.draft
    probeResult.textContent = ''
  })
})
activate.addEventListener('click', () => {
  void run(activate, '正在核对启用条件，请在确认窗口中选择…', () => endpoint.activate(draft.value))
})
const zoneSelect = document.getElementById('publish-zone')
const zoneMessage = document.getElementById('zone-message')
const zoneRetry = document.getElementById('zone-retry')
const hostHelp = document.getElementById('host-help')
const feedback = document.getElementById('publish-feedback')
const progressBar = document.getElementById('publish-progress')
const publishMessage = document.getElementById('publish-message')
const publishTime = document.getElementById('publish-time')
let generation = 0
let debounce
let zones = []
let boundHost = ''
let discovering = false
let started = 0
let clock

function option(value, text = value) {
  const node = document.createElement('option')
  node.value = value
  node.textContent = text
  return node
}
function validHost() {
  const host = publishHost.value?.trim().toLowerCase().replace(/^https:\/\//, '').replace(/\/$/, '') || ''
  const suffix = zoneSelect.value
  return zones.includes(suffix) && host.length <= 253 && host.slice(host.indexOf('.') + 1) === suffix
    && /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\./.test(host)
}
function selectZone() {
  publishHost.value = zoneSelect.value ? boundHost || 'workbench.' + zoneSelect.value : ''
  hostHelp.textContent = boundHost ? '已识别本机发布记录，优先沿用原地址。'
    : '可修改第一段名称。发布前将核对地址归属和 DNS 占用。'
  renderControls()
}
zoneSelect.addEventListener('change', selectZone)
publishHost.addEventListener('input', () => {
  hostHelp.textContent = validHost() ? '发布前将核对地址归属和 DNS 占用。'
    : '请填写所选域名下的一级子域名，例如 workbench.' + zoneSelect.value
  renderControls()
})
function resetZones() {
  clearTimeout(debounce)
  generation++
  discovering = false
  zones = []
  boundHost = ''
  zoneSelect.replaceChildren(option('', '等待读取域名'))
  publishHost.value = ''
  hostHelp.textContent = '选择域名后自动生成工作台网址。'
  zoneRetry.hidden = true
}
function scheduleRead(now = false) {
  if (!localSetup || publishToken.disabled) return
  resetZones()
  const revision = generation
  feedback.hidden = true
  const length = publishToken.value.trim().length
  const complete = /^[a-zA-Z0-9_-]{35,128}$/.test(publishToken.value.trim())
  zoneMessage.textContent = complete ? '即将读取域名…' : length ? '请填写完整的 API 令牌。' : ''
  renderControls()
  if (!complete) return
  debounce = setTimeout(async () => {
    if (revision !== generation) return
    discovering = true
    zoneMessage.textContent = '正在读取已启用的域名…'
    renderControls()
    let reply
    try { reply = await endpoint.zones(publishToken.value.trim()) } catch { /* retry below */ }
    if (revision !== generation) return
    discovering = false
    if (!reply?.ok || !reply.zones?.length) {
      zoneMessage.textContent = reply?.message || '未能读取域名，请检查令牌和网络后重试。'
      zoneRetry.hidden = false
      renderControls()
      return
    }
    zones = reply.zones
    boundHost = reply.boundHost
    const single = zones.length === 1
    zoneSelect.replaceChildren(...(single ? [] : [option('', '请选择要使用的域名')]), ...zones.map(name => option(name)))
    zoneSelect.value = single ? zones[0] : ''
    zoneMessage.textContent = boundHost ? '已找到本机绑定的域名。' : single ? '已自动选中唯一可用的域名。'
      : '已读取 ' + zones.length + ' 个域名，请选择其中一个。'
    selectZone()
  }, now ? 0 : 650)
}
publishToken.addEventListener('input', () => scheduleRead())
zoneRetry.addEventListener('click', () => scheduleRead(true))
function updateClock() {
  const elapsed = Math.floor((Date.now() - started) / 1000)
  publishTime.textContent = '已等待 ' + elapsed + ' 秒' + (elapsed >= 20 ? ' · 请勿重复发布，留意确认弹窗。' : '')
}
endpoint.onPublishProgress?.(message => {
  if (pending === publish) publishMessage.textContent = message
})
async function submitPublish() {
  if (publish.disabled || !validHost()) return
  const settings = { hostname: publishHost.value.trim(), token: publishToken.value.trim() }
  publishToken.value = ''
  resetZones()
  zoneMessage.textContent = '令牌输入框已清空。'
  started = Date.now()
  publish.textContent = '正在处理…'
  publishMessage.textContent = '正在核对本机服务和管理员权限…'
  feedback.hidden = progressBar.hidden = false
  updateClock()
  clock = setInterval(updateClock, 1000)
  feedback.scrollIntoView?.({ block: 'nearest' })
  try {
    await run(publish, publishMessage.textContent, () => endpoint.publish(settings))
  } finally {
    clearInterval(clock)
    publish.textContent = '发布并验证 HTTPS'
    progressBar.hidden = true
    publishTime.textContent = ''
    publishMessage.textContent = result.textContent || '请核对发布结果。'
    zoneMessage.textContent = '如需重新发布，请再次填写令牌。'
    feedback.scrollIntoView?.({ block: 'nearest' })
  }
}
publish.addEventListener('click', submitPublish)
function displaySettings(response) {
  const isHttps = response.origin.startsWith('https:')
  localSetup = !isHttps && response.canActivate === true
  canCopy = isHttps
  copy.hidden = !isHttps
  company.value = response.company.companyName
  document.getElementById('company-display').textContent = company.value
  activate.hidden = !localSetup
  document.getElementById('publish-controls').hidden = !localSetup
  const service = response.serviceStatus
  const database = service?.databaseRunning === true ? '运行中'
    : service?.databaseRunning === false ? '已停止' : '状态未提供'
  const summary = service
    ? `本机服务${service.running && service.healthy ? '运行正常' : '需要检查'} · 数据库${database}。`
    : '无法读取本机产品状态。'
  const connection = isHttps
    ? response.reusePublished ? '本机有此 HTTPS 地址的发布记录。' : '当前通过 HTTPS 访问，未找到对应的本机发布记录。'
    : '当前使用本机 HTTP 地址。'
  publicationStatus.textContent = summary + connection
  publicationHelp.textContent = localSetup
    ? '选择 Cloudflare 一键发布，或验证维护人员已准备好的 HTTPS 地址。只保存草稿不会更改当前连接。'
    : isHttps ? '此 HTTPS 会话不提供 Cloudflare 发布或重配。更换或停用地址请联系服务器维护人员。'
      : '本次连接只能检查和保存草稿。启用 HTTPS 需要服务器本机管理员权限。'
  document.getElementById('access-title').textContent = localSetup ? '为其他电脑启用 HTTPS' : '地址维护与连通检查'
  document.getElementById('manual-https-title').textContent = localSetup ? '使用已有 HTTPS 地址' : '检查地址或保存草稿'
  document.getElementById('instructions').textContent = localSetup
    ? '填写为本机服务准备的地址。启用前会再次验证并请求确认。'
    : '检查或保存草稿不会替换当前连接。'
  document.getElementById('connection-title').textContent = isHttps ? '分享公司连接' : '同一台电脑连接'
  document.getElementById('current').textContent = response.origin
  document.getElementById('handoff').textContent = isHttps
    ? '复制前会核验服务和公司身份。请将复制的完整链接发给个人端同事。'
    : '把上方地址填入本机个人端的「服务器地址」。此地址仅在这台电脑上有效。'
  draft.value = response.draft
  document.getElementById('connection-settings').hidden = false
  ready = true
}
function readSettings() {
  publicationStatus.textContent = '正在读取本机服务状态和公司信息…'
  void run(retry, '', endpoint.read, displaySettings)
}
retry.addEventListener('click', readSettings)
readSettings()
