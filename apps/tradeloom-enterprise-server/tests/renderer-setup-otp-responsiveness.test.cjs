'use strict'

const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const test = require('node:test')

const rendererPath = path.join(__dirname, '..', 'renderer.js')
const htmlPath = path.join(__dirname, '..', 'index.html')

class Element {
  constructor(id, tag = 'div', name = '') {
    this.id = id
    this.tagName = tag.toUpperCase()
    this.name = name
    this.value = ''
    this.textContent = ''
    this.hidden = false
    this.disabled = false
    this.listeners = new Map()
    this.elements = Object.create(null)
    this.dataset = Object.create(null)
    this.attributes = new Map()
  }

  addEventListener(type, listener) {
    const listeners = this.listeners.get(type) || []
    listeners.push(listener)
    this.listeners.set(type, listeners)
  }

  dispatch(type, fields = {}) {
    if (this.disabled) return
    const event = { target: this, preventDefault() {}, ...fields }
    for (const listener of this.listeners.get(type) || []) listener(event)
  }

  click() { this.dispatch('click') }
  reportValidity() { return true }
  reset() { for (const field of Object.values(this.elements)) field.value = '' }
  setAttribute(name, value) { this.attributes.set(name, value) }
  removeAttribute(name) { this.attributes.delete(name) }
}

function createRenderer(initialState = {}, autoStartFresh = false, initialSetupState = null, localOwner = false) {
  const ids = [
    'setup-title', 'setup-subtitle', 'startup-motion', 'notice', 'overview', 'mail', 'admin', 'binding', 'server-state', 'database-state', 'health-state',
    'start', 'install-note', 'open-console', 'admin-status', 'mail-tab', 'smtp-saved', 'smtp-guide', 'smtp-unreadable',
    'sender-address', 'smtp-edit', 'smtp-cancel', 'smtp-form', 'smtp-back', 'smtp-first-admin-next', 'smtp-title',
    'inactive-note', 'binding-form', 'resend-binding', 'code-form', 'refresh', 'send-admin-code', 'admin-form',
  ]
  const elements = new Map(ids.map(id => [id, new Element(id, ['refresh', 'start', 'open-console', 'send-admin-code', 'mail-tab', 'resend-binding'].includes(id) ? 'button' : 'div')]))
  const serverActions = {
    'refresh': 'status', 'start': 'start', 'open-console': 'open', 'smtp-submit': 'smtp',
    'send-admin-code': 'admin-code', 'admin-submit': 'create', 'binding-submit': 'bind-email-start',
    'resend-binding': 'bind-email-resend', 'code-submit': 'bind-email-verify',
  }
  const actionButtons = Object.entries(serverActions).map(([id, action]) => {
    const element = elements.get(id) || new Element(id, 'button')
    elements.set(id, element)
    element.tagName = 'BUTTON'
    element.dataset.serverAction = action
    return element
  })
  const controls = []
  const addField = (formId, name) => {
    const field = new Element(`${formId}-${name}`, 'input', name)
    controls.push(field)
    elements.get(formId).elements[name] = field
    return field
  }
  for (const id of ['admin-form', 'binding-form', 'code-form', 'smtp-form']) {
    if (!elements.has(id)) elements.set(id, new Element(id, 'form'))
  }
  addField('admin-form', 'username')
  addField('admin-form', 'email')
  addField('admin-form', 'code')
  addField('admin-form', 'password')
  addField('admin-form', 'password_confirm')
  addField('binding-form', 'username')
  addField('binding-form', 'email')
  addField('code-form', 'code')
  addField('smtp-form', 'host')
  addField('smtp-form', 'port')
  addField('smtp-form', 'security')
  addField('smtp-form', 'from_email')
  addField('smtp-form', 'username')
  addField('smtp-form', 'password')
  const buttons = [...elements.values()].filter(element => element.tagName === 'BUTTON')
  const document = {
    title: '织贸企业服务器',
    getElementById(id) { return elements.get(id) || null },
    querySelectorAll(selector) {
      if (selector === 'button, input, select') return [...buttons, ...controls]
      if (selector === '[data-server-action]') return actionButtons
      return []
    },
  }
  const state = { ok: true, running: true, has_admin: false, smtp_configured: true, smtp_from_email: 'sender@example.test', admin_email_state: 'missing', ...initialState }
  const calls = []
  const deferred = []
  const progressListeners = new Set()
  const window = {
    tradeLoomServer: {
      onStartupHint(callback) { callback({ autoStartFresh, initialSetupState, localOwner }) },
      onStartupProgress(callback) {
        progressListeners.add(callback)
        return () => progressListeners.delete(callback)
      },
      invoke(action, payload) {
        calls.push({ action, payload })
        if (action === 'status') return Promise.resolve(state)
        return new Promise(resolve => deferred.push({ action, resolve }))
      },
    },
  }
  elements.get('setup-title').textContent = '织贸企业服务器'
  elements.get('setup-subtitle').textContent = '管理本机服务、验证码发信和管理员登录。'
  class FormDataFixture {
    constructor(form) { this.form = form }
    entries() { return Object.entries(this.form.elements).map(([name, field]) => [name, field.value]) }
  }
  vm.runInNewContext(fs.readFileSync(rendererPath, 'utf8'), { document, window, FormData: FormDataFixture })
  return {
    elements, controls, calls, state, document,
    emitStartupProgress(stage) { for (const callback of progressListeners) callback(stage) },
    startupProgressListenerCount: () => progressListeners.size,
    resolve(action, result) {
      const index = deferred.findIndex(item => item.action === action)
      assert.notEqual(index, -1, `no deferred ${action} call`)
      deferred.splice(index, 1)[0].resolve(result)
    },
  }
}

test('saved SMTP sender stays compact until explicitly editing', async () => {
  const { elements } = createRenderer()
  await drainMicrotasks()
  elements.get('mail-tab').click()
  assert.equal(elements.get('smtp-guide').hidden, true)
  assert.equal(elements.get('smtp-form').hidden, true)
  assert.equal(elements.get('sender-address').value, 'sender@example.test')
  elements.get('smtp-edit').click()
  assert.equal(elements.get('smtp-guide').hidden, false)
  assert.equal(elements.get('smtp-form').hidden, false)
})

test('refresh and start keep fields and navigation usable without duplicate service actions', async () => {
  const renderer = createRenderer()
  await drainMicrotasks()
  for (const action of ['refresh', 'start']) {
    const button = renderer.elements.get(action)
    button.click()
    assert.equal(button.disabled, true)
    assert.equal(renderer.elements.get('mail-tab').disabled, false)
    assert.equal(renderer.elements.get('admin-form').elements.username.disabled, false)
    const count = renderer.calls.length
    button.click()
    assert.equal(renderer.calls.length, count)
    if (action === 'start') renderer.resolve('start', renderer.state)
    await drainMicrotasks()
    assert.equal(button.disabled, false)
  }
})

async function drainMicrotasks() {
  for (let index = 0; index < 8; index++) await Promise.resolve()
}

test('fresh uninstalled startup uses its owned probe result without repeating status before autoprepare', async () => {
  const renderer = createRenderer({}, true)
  await drainMicrotasks()
  assert.deepEqual(renderer.calls.map(call => call.action), ['start'])
  assert.equal(renderer.elements.get('install-note').hidden, false)
  assert.match(renderer.elements.get('notice').textContent, /正在准备本机数据库和服务/)
  assert.equal(renderer.elements.get('startup-motion').hidden, false)
  renderer.emitStartupProgress('runtime-files')
  assert.equal(renderer.elements.get('notice').textContent, '正在准备本机运行文件…')
  renderer.emitStartupProgress('untrusted-error-path')
  assert.equal(renderer.elements.get('notice').textContent, '正在准备本机运行文件…')
  renderer.resolve('start', {
    ok: true, installed: true, running: true, database_running: true, healthy: true,
    has_admin: false, smtp_configured: false, message: '启动准备完成。',
  })
  await drainMicrotasks()
  assert.equal(renderer.elements.get('notice').textContent, '启动准备完成。')
  assert.equal(renderer.elements.get('startup-motion').hidden, true)
  assert.equal(renderer.startupProgressListenerCount(), 0)
  renderer.emitStartupProgress('web-service')
  assert.equal(renderer.elements.get('notice').textContent, '启动准备完成。', 'late progress must not overwrite the settled result')
})

test('incomplete installed startup reuses the validated hint once and manual refresh still reads status', async () => {
  const initialSetupState = {
    ok: true, installed: true, running: true, database_running: true, healthy: true,
    has_admin: false, smtp_configured: true, admin_email_state: 'missing',
  }
  const renderer = createRenderer({}, false, initialSetupState)
  await drainMicrotasks()
  assert.deepEqual(renderer.calls.map(call => call.action), [])
  assert.equal(renderer.elements.get('server-state').textContent, '运行中')
  assert.equal(renderer.elements.get('admin-status').hidden, true)

  renderer.elements.get('refresh').click()
  await drainMicrotasks()
  assert.deepEqual(renderer.calls.map(call => call.action), ['status'])
})

test('missing startup hint retains a real status fallback', async () => {
  const renderer = createRenderer({}, false, null)
  await drainMicrotasks()
  assert.deepEqual(renderer.calls.map(call => call.action), ['status'])
})

test('malformed startup hint retains a real status fallback', async () => {
  const renderer = createRenderer({}, false, { ok: true, installed: true })
  await drainMicrotasks()
  assert.deepEqual(renderer.calls.map(call => call.action), ['status'])
})

test('Local Owner setup applies its local-only title and optional SMTP subtitle from the one-shot flag', async () => {
  const server = createRenderer()
  await drainMicrotasks()
  assert.equal(server.document.title, '织贸企业服务器')
  assert.equal(server.elements.get('setup-title').textContent, '织贸企业服务器')
  assert.equal(server.elements.get('setup-subtitle').textContent, '管理本机服务、验证码发信和管理员登录。')

  const owner = createRenderer({}, false, null, true)
  await drainMicrotasks()
  assert.equal(owner.document.title, '织贸本机老板版')
  assert.equal(owner.elements.get('setup-title').textContent, '织贸本机老板版')
  assert.equal(owner.elements.get('setup-subtitle').textContent, '本机服务使用当前 Windows 账号。可在服务器管理的“登录安全”中选配 SMTP。')
})

test('first-admin code delivery keeps identity editable while its IPC request is pending', async () => {
  const html = fs.readFileSync(htmlPath, 'utf8')
  assert.match(html, /id="send-admin-code" data-server-action="admin-code"/)
  assert.match(html, /data-server-action="create" type="submit">验证并创建管理员/)
  const renderer = createRenderer()
  await drainMicrotasks()
  const form = renderer.elements.get('admin-form')
  form.elements.username.value = 'first-admin'
  form.elements.email.value = 'admin@example.test'

  renderer.elements.get('send-admin-code').click()
  await drainMicrotasks()

  const send = renderer.calls.find(call => call.action === 'create')
  assert.equal(JSON.stringify(send.payload), JSON.stringify({ username: 'first-admin', email: 'admin@example.test' }))
  assert.equal(renderer.elements.get('send-admin-code').disabled, true, 'the in-flight action must not be duplicated')
  assert.equal(renderer.elements.get('send-admin-code').attributes.get('aria-busy'), 'true')
  assert.equal(renderer.elements.get('admin-submit').disabled, true, 'admin creation remains guarded')
  assert.equal(form.elements.username.disabled, false, 'username must remain editable')
  assert.equal(form.elements.email.disabled, false, 'email must remain editable')
  assert.equal(renderer.elements.get('mail-tab').disabled, false, 'navigation must remain available')
  assert.match(renderer.elements.get('notice').textContent, /正在发送首位管理员邮箱验证码/)
  const callsBeforeDuplicate = renderer.calls.length
  renderer.elements.get('send-admin-code').click()
  assert.equal(renderer.calls.length, callsBeforeDuplicate, 'a duplicate send must not dispatch')

  form.elements.password.value = 'fixture-password'
  form.elements.password_confirm.value = 'fixture-password'
  form.elements.code.value = '87654321'
  form.dispatch('submit')
  assert.equal(form.elements.password.value, 'fixture-password', 'a blocked keyboard submit must not clear the password')
  assert.equal(form.elements.password_confirm.value, 'fixture-password')
  assert.equal(form.elements.code.value, '87654321')
  const smtp = renderer.elements.get('smtp-form')
  smtp.elements.password.value = 'fixture-smtp-secret'
  smtp.dispatch('submit')
  assert.equal(smtp.elements.password.value, 'fixture-smtp-secret', 'a blocked SMTP submit must not clear the password')
  assert.equal(renderer.calls.length, callsBeforeDuplicate, 'blocked submit events must not invoke another action')

  form.elements.email.value = 'changed@example.test'
  renderer.resolve('create', { ...renderer.state, healthy: true, ok: true, message: '验证码已发送。' })
  await drainMicrotasks()
  assert.match(renderer.elements.get('notice').textContent, /已更改/)
  assert.equal(renderer.elements.get('health-state').textContent, '待检查', 'stale identity results must not update state')
  assert.equal(renderer.elements.get('send-admin-code').disabled, false, 'the action guard must clear on completion')
})

test('binding-code start keeps identity editable and preserves pending server state after an identity change', async () => {
  const renderer = createRenderer({ has_admin: true, admin_email_state: 'unbound' })
  await drainMicrotasks()
  const form = renderer.elements.get('binding-form')
  form.elements.username.value = 'registrar-fixture'
  form.elements.email.value = 'original@example.test'

  form.dispatch('submit')
  await drainMicrotasks()

  const request = renderer.calls.find(call => call.action === 'mail')
  assert.equal(JSON.stringify(request.payload), JSON.stringify({
    operation: 'bind-email-start', username: 'registrar-fixture', email: 'original@example.test',
  }))
  assert.equal(form.elements.username.disabled, false)
  assert.equal(form.elements.email.disabled, false)
  assert.equal(renderer.elements.get('binding-submit').disabled, true)
  assert.equal(renderer.elements.get('binding-submit').attributes.get('aria-busy'), 'true')
  assert.match(renderer.elements.get('notice').textContent, /正在发送管理员邮箱验证码/)

  form.elements.email.value = 'changed@example.test'
  form.dispatch('submit')
  assert.equal(renderer.calls.filter(call => call.action === 'mail').length, 1, 'a pending binding submit must not dispatch')
  renderer.resolve('mail', { ...renderer.state, ok: true, admin_binding_pending: true, message: '验证码已发送。' })
  await drainMicrotasks()

  assert.match(renderer.elements.get('notice').textContent, /邮箱已更改/)
  assert.equal(renderer.elements.get('code-form').hidden, false, 'successful request keeps binding pending')
  assert.equal(renderer.elements.get('resend-binding').hidden, false, 'successful request keeps resend available')
  form.elements.username.value = 'different-fixture'
  renderer.elements.get('code-form').dispatch('submit')
  assert.equal(renderer.calls.filter(call => call.action === 'mail').length, 1, 'stale pending identity cannot be verified as another user')
  assert.match(renderer.elements.get('notice').textContent, /恢复原账号/)
})

test('binding-code resend keeps username editable and guards a stale completion', async () => {
  const renderer = createRenderer({ has_admin: true, admin_email_state: 'pending', admin_binding_pending: true })
  await drainMicrotasks()
  const form = renderer.elements.get('binding-form')
  form.elements.username.value = 'registrar-fixture'

  renderer.elements.get('resend-binding').click()
  await drainMicrotasks()

  const request = renderer.calls.find(call => call.action === 'mail')
  assert.equal(JSON.stringify(request.payload), JSON.stringify({ operation: 'bind-email-resend', username: 'registrar-fixture' }))
  assert.equal(form.elements.username.disabled, false)
  assert.equal(renderer.elements.get('resend-binding').disabled, true)
  assert.equal(renderer.elements.get('code-submit').disabled, true, 'verification remains guarded during resend')
  assert.match(renderer.elements.get('notice').textContent, /正在重发管理员邮箱验证码/)

  form.elements.username.value = 'different-fixture'
  renderer.resolve('mail', { ...renderer.state, ok: true, admin_binding_pending: true, message: '验证码已重发。' })
  await drainMicrotasks()

  assert.match(renderer.elements.get('notice').textContent, /账号已更改/)
  assert.equal(renderer.elements.get('code-form').hidden, false, 'pending state survives resend completion')
  renderer.elements.get('code-form').dispatch('submit')
  assert.equal(renderer.calls.filter(call => call.action === 'mail').length, 1, 'stale resend identity cannot be verified as another user')
})
