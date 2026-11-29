'use strict'

const draft = document.querySelector('#draft')
const result = document.querySelector('#result')
const company = document.getElementById('company-name')
const buttons = ['copy', 'probe', 'save', 'activate', 'save-company'].map(id => document.getElementById(id))
const [copy, probe, save, activate, saveCompany] = buttons
const publishZone = document.getElementById('publish-zone')
const publishHost = document.getElementById('publish-host')
const publishToken = document.getElementById('publish-token')
const publish = document.getElementById('publish')
const controls = [draft, company, ...buttons, publishZone, publishHost, publishToken, publish]
let canCopy = false
const endpoint = window.clientEndpoint

async function run(operation, update, enableOnFailure = true) {
  for (const control of controls) control.disabled = true
  result.textContent = '正在处理…'
  let enabled = enableOnFailure
  try {
    const response = await operation()
    if (response.ok) {
      update?.(response)
      enabled = true
    }
    result.textContent = response.message || ''
  } catch { result.textContent = '暂时无法读取服务器设置，请重新打开此窗口。' }
  finally { for (const control of controls) control.disabled = !enabled || (control === copy && !canCopy) }
}
copy.addEventListener('click', () => { void run(endpoint.copy) })
saveCompany.addEventListener('click', () => {
  void run(() => endpoint.saveCompany(company.value), response => { company.value = response.company.companyName })
})
probe.addEventListener('click', () => { void run(() => endpoint.probe(draft.value)) })
save.addEventListener('click', () => { void run(() => endpoint.save(draft.value), response => { draft.value = response.draft }) })
activate.addEventListener('click', () => { void run(() => endpoint.activate(draft.value)) })
publish.addEventListener('click', () => {
  void run(() => {
    const settings = { zone: publishZone.value, hostname: publishHost.value, token: publishToken.value }
    publishToken.value = ''
    return endpoint.publish(settings)
  })
})
void run(endpoint.read, response => {
  canCopy = response.origin.startsWith('https:')
  copy.textContent = response.reusePublished ? '验证并复用已发布连接' : '复制公司连接'
  company.value = response.company.companyName
  activate.hidden = !response.canActivate
  document.getElementById('publish-controls').hidden = !response.canActivate
  document.getElementById('instructions').textContent = response.origin.startsWith('https:')
    ? 'HTTPS 已启用。请由维护人员使用服务器维护脚本更换或关闭当前地址。'
    : '填写维护人员为这套服务器准备的 HTTPS 地址。验证通过后才会启用该地址。'
  document.getElementById('current').textContent = response.origin
  document.getElementById('handoff').textContent = response.origin.startsWith('https://')
    ? '复制公司连接后，将整条链接发给使用个人端的同事。'
    : '个人端也装在这台电脑上时，在个人端的「服务器地址」中填写当前地址。其他电脑需要单独启用 HTTPS。'
  draft.value = response.draft
}, false)
