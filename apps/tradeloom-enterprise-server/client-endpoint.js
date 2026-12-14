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
let pending = null
let probing = false

function renderControls() {
  const frozen = !ready || pending === publish || pending === activate
  draft.disabled = frozen || pending === save
  company.disabled = frozen || pending === saveCompany
  publishHost.disabled = publishToken.disabled = frozen
  for (const button of [copy, save, saveCompany, activate, publish]) {
    button.disabled = frozen || Boolean(pending) || (button === copy && !canCopy)
      || (probing && (button === activate || button === publish))
  }
  probe.disabled = frozen || probing
  retry.hidden = ready || Boolean(pending)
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
    response => { company.value = response.company.companyName })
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
publish.addEventListener('click', () => {
  void run(publish, '正在核对域名、发布权限和连接器状态，请留意确认窗口…', () => {
    const settings = { hostname: publishHost.value, token: publishToken.value }
    publishToken.value = ''
    return endpoint.publish(settings)
  })
})
function displaySettings(response) {
  canCopy = response.origin.startsWith('https:')
  copy.textContent = response.reusePublished ? '验证并复用已发布连接' : '复制公司连接'
  company.value = response.company.companyName
  activate.hidden = !response.canActivate
  document.getElementById('publish-controls').hidden = !response.canActivate
  const isHttps = response.origin.startsWith('https:')
  const serviceStatus = response.serviceStatus
  const databaseSummary = serviceStatus?.databaseRunning === true ? '运行中'
    : serviceStatus?.databaseRunning === false ? '已停止' : '状态未提供'
  const serviceSummary = serviceStatus
    ? `本机产品状态：${serviceStatus.running && serviceStatus.healthy ? '运行正常' : '需要检查'}；数据库：${databaseSummary}。`
    : '无法读取本机产品状态。'
  const publicSummary = response.reusePublished
    ? '发布记录：本安装已记录此 HTTPS 地址；复制公司连接时仍会重新检查服务健康与公司身份。'
    : isHttps
      ? '当前通过 HTTPS 访问，但未找到本安装对应的 Cloudflare 发布记录；这不代表发布已核验。'
      : '当前为本机 HTTP 地址，尚未建立可供其他电脑使用的公网连接。'
  publicationStatus.textContent = serviceSummary + publicSummary
  publicationHelp.textContent = response.canActivate
    ? '本机管理员可选择 Cloudflare 一键发布，或填写维护人员已经准备好的 HTTPS 地址。保存草稿不会发布；只有明确点击发布或验证并启用后才会变更连接。'
    : isHttps
      ? '此 HTTPS 会话不提供 Cloudflare 发布或重配。需要首次发布或修改隧道、连接器、DNS 时，请在服务器本机以有权限的管理员登录后打开「公网发布」。'
      : 'Cloudflare 一键发布仅在服务器本机以有权限的管理员登录后提供。'
  document.getElementById('instructions').textContent = response.origin.startsWith('https:')
    ? '当前连接使用 HTTPS。若要更换或关闭已启用地址，请由维护人员使用服务器维护脚本。'
    : '填写维护人员为这套服务器准备的 HTTPS 地址。验证通过后才会启用该地址。'
  document.getElementById('current').textContent = response.origin
  document.getElementById('handoff').textContent = response.origin.startsWith('https://')
    ? '复制公司连接后，将整条链接发给使用个人端的同事。'
    : '个人端也装在这台电脑上时，在个人端的「服务器地址」中填写当前地址。其他电脑需要单独启用 HTTPS。'
  draft.value = response.draft
  ready = true
}
function readSettings() {
  publicationStatus.textContent = '正在读取本机服务状态和公司信息…'
  void run(retry, '', endpoint.read, displaySettings)
}
retry.addEventListener('click', readSettings)
readSettings()
