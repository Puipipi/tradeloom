'use strict'
const { app, BrowserWindow } = require('electron')
const fs = require('node:fs')
const path = require('node:path')
const http = require('node:http')
const assert = require('node:assert/strict')
const { openInstalledSignIn, openServerWindow } = require('../main.cjs')

const evidence = process.argv.at(-1)
app.setPath('userData', path.join(path.dirname(evidence), 'isolated-electron-profile'))
app.on('window-all-closed', () => {})
const fresh = { ok: true, installed: false, running: false }
const state = { ...fresh }
const calls = []
const windowMenus = new WeakMap()
const setMenu = BrowserWindow.prototype.setMenu
BrowserWindow.prototype.setMenu = function (menu) {
  windowMenus.set(this, menu)
  return setMenu.call(this, menu)
}
let loginRequests = 0
const server = http.createServer((request, response) => {
  if (request.url === '/accounts/login/') {
    loginRequests++
    response.setHeader('Content-Type', 'text/html')
    response.end('<!doctype html><title>合成管理登录</title><a href="/enterprise/">进入测试首页</a>')
  } else if (request.url === '/enterprise/') {
    response.setHeader('Content-Type', 'text/html')
    response.setHeader('Set-Cookie', 'synthetic_session=fixture; Path=/; HttpOnly')
    response.end('<!doctype html><title>合成认证首页</title>')
  } else response.writeHead(404).end()
})

async function backend(action, data) {
  calls.push(action === 'mail' ? data.operation : action)
  if (action === 'start') Object.assign(state, { installed: true, running: true, admin_email_state: 'missing', has_admin: false, smtp_configured: false })
  if (action === 'mail') Object.assign(state, { smtp_configured: true, smtp_from_email: data.smtp.from_email })
  if (action === 'create' && data.code) {
    if (data.code !== '12345678') return { ...state, ok: false, message: '验证码不正确。' }
    Object.assign(state, { has_admin: true, admin_email_state: 'ready', admin_email_verified: true })
  }
  return { ...state }
}
backend.consoleTarget = () => 'http://127.0.0.1:' + server.address().port + '/enterprise/console/'

async function wait(check, label) {
  const deadline = Date.now() + 10000
  while (Date.now() < deadline) {
    if (await check()) return
    await new Promise((resolve) => setTimeout(resolve, 40))
  }
  throw new Error(label + ' timeout')
}

async function workflow() {
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  let shellCalls = 0
  let shell
  let workbenchSession
  const win = openServerWindow(backend, { show: false, openWorkbench: async options => {
    const { origin, parent, session, mode } = options
    shellCalls++
    assert.equal(mode, 'server')
    assert.ok(Object.hasOwn(options, 'startupPresentation'), 'the authenticated workbench inherits the native window presentation')
    assert.equal(parent.webContents.getURL(), origin + '/enterprise/')
    assert.equal(parent.webContents.session, session)
    assert.equal((await session.cookies.get({ name: 'synthetic_session' })).length, 1)
    workbenchSession = session
    shell = new BrowserWindow({ show: false })
    return shell
  } })
  const evaluate = (script) => win.webContents.executeJavaScript(script)
  const visible = (id) => wait(() => evaluate(`Boolean(document.getElementById("${id}").getClientRects().length) && !document.querySelector("#refresh").disabled`), id)
  const click = (id) => evaluate(`document.getElementById("${id}").click();true`)
  function fields(id, values, submit = true) {
    return evaluate(`(() => {const form=document.getElementById("${id}");
      for (const [key,value] of Object.entries(${JSON.stringify(values)})) form.elements[key].value=value;
      if (${submit}) form.requestSubmit(); return true})()`)
  }

  await visible('smtp-form')
  assert.ok(calls.includes('start'))
  assert.equal((await evaluate('tradeLoomServer.invoke("manage-stop")')).ok, false)
  await fields('smtp-form', { host: 'smtp.fixture.test', from_email: 'sender@fixture.test', username: 'sender@fixture.test', password: 'fixture' })
  await visible('smtp-saved')
  assert.equal(await evaluate('document.querySelector("#smtp-back").textContent'), '继续设置首位管理员')
  assert.ok(await evaluate('Array.from(document.querySelectorAll("#smtp-saved input")).every((field) => field.matches(":disabled"))'))
  assert.equal(await evaluate('document.querySelector("#sender-address").value'), 'sender@fixture.test')
  await click('refresh')
  await visible('smtp-saved')
  await click('smtp-edit')
  await visible('smtp-form')
  await click('smtp-cancel')
  await visible('smtp-saved')
  assert.deepEqual(calls.filter((action) => action.startsWith('smtp')), ['smtp'])
  await click('smtp-back')
  await visible('admin')

  const identity = { username: 'owner-fixture', email: 'owner@fixture.test' }
  await fields('admin-form', identity, false)
  await click('send-admin-code')
  await wait(() => calls.includes('create'), 'code send')
  await visible('admin')
  assert.equal(state.has_admin, false)
  const credentials = { password: 'synthetic-check', password_confirm: 'synthetic-check' }
  await fields('admin-form', { ...identity, ...credentials, code: '00000000' })
  await wait(() => evaluate('document.querySelector("#notice").textContent.includes("验证码不正确")'), 'wrong code')
  assert.equal(state.has_admin, false)
  await fields('admin-form', { ...identity, ...credentials, code: '12345678' })
  await wait(() => win.isDestroyed(), 'setup window closes')
  const login = BrowserWindow.getAllWindows()[0]
  assert.equal(loginRequests, 1)
  assert.ok(login.webContents.getURL().endsWith('/accounts/login/'))
  const addressMenu = windowMenus.get(login).getMenuItemById('personal-client-address').submenu
  assert.equal(addressMenu.items[0].label, new URL(backend.consoleTarget()).origin)
  assert.equal(addressMenu.items[1].label, '仅供本机个人端使用')
  assert.equal(addressMenu.getMenuItemById('copy-personal-client-address').label, '登录后可在设置中复制公司连接')
  assert.equal(await login.webContents.executeJavaScript('typeof tradeLoomServer'), 'undefined')
  assert.equal(shellCalls, 0)
  await login.webContents.executeJavaScript('document.querySelector("a").click();true')
  await wait(() => shell && !shell.isDestroyed(), 'workbench after authenticated landing')
  assert.equal(shellCalls, 1)
  shell.destroy()
  await wait(() => loginRequests === 2 && login.webContents.getURL().endsWith('/accounts/login/'), 'restored real sign-in')
  assert.equal((await workbenchSession.cookies.get({ name: 'synthetic_session' })).length, 0)
  login.destroy()

  assert.equal(await openInstalledSignIn(backend, () => {}), true)
  const stopped = Object.assign(async (action) => {
    if (action === 'status') return { ...state, running: false }
    assert.equal(action, 'start')
    return state
  }, { consoleTarget: backend.consoleTarget })
  assert.equal(await openInstalledSignIn(stopped, () => {}), true)
  for (const status of [fresh, { ok: false }, { ...state, smtp_from_email: '' }, { ...state, admin_email_state: 'unbound' }]) {
    assert.equal(await openInstalledSignIn(async () => status, () => {}), false)
  }

  const reopen = openServerWindow(async () => ({ ...state, has_admin: false, admin_email_state: 'missing' }), { show: false })
  await wait(() => reopen.webContents.executeJavaScript('!document.querySelector("#mail-tab").hidden'), 'saved SMTP after reopen')
  await reopen.webContents.executeJavaScript('document.querySelector("#mail-tab").click();true')
  assert.equal(await reopen.webContents.executeJavaScript('document.querySelector("#sender-address").value'), 'sender@fixture.test')
  reopen.destroy()
  fs.writeFileSync(evidence, JSON.stringify({
    genuineElectron: true, syntheticBackend: true, preparedAutomatically: true,
    smtpLockedAfterSaveRefreshReopen: true, smtpCancelNoWrite: true, wrongCodeKeepsSetup: true,
    verifiedCreatesThenOpensLogin: true, personalClientAddressMenuUsesServiceOrigin: true,
    setupWindowClosed: true, directReadyAndStoppedRelaunch: true,
    legacyAndUnknownDoNotLaunchSignIn: true, privilegedPreloadAbsentInSignIn: true,
    authenticatedLandingUsesSameSession: true, closedWorkbenchClearsSessionAndRestoresSignIn: true,
  }, null, 2))
}

app.whenReady().then(workflow).then(() => app.exit(0), (error) => {
  console.error(error.stack)
  app.exit(1)
})
