const test = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { runInNewContext } = require('node:vm')

async function loginWindow() {
  const fields = new Map()
  const field = id => {
    if (!fields.has(id)) fields.set(id, {
      value: '', addEventListener(evt, handler) { this[evt] = handler },
      scrollIntoView() {}, focus() { this.focused = true },
    })
    return fields.get(id)
  }
  const api = {
    async getConfig() { return { serverOrigin: 'https://example.invalid', recentOrigins: [] } },
    async checkCompany() { return { companyName: 'Sample', companyId: 'test' } },
    async confirmCompany() { return {} },
    async signIn() { return { step: 'email_code', resumed: true } },
  }
  runInNewContext(readFileSync(join(__dirname, '../renderer.js'), 'utf8'), {
    window: { tradeloomEnterprise: api }, document: { querySelector: field, querySelectorAll: () => [] },
    location: { search: '' }, URLSearchParams,
  })
  await new Promise(resolve => setImmediate(resolve))
  await field('#check-company').click()
  await field('#confirm-company').click()
  field('#username').value = 'test-account'
  field('#password').value = 'synthetic'
  const submit = () => field('#connect-form').submit({ preventDefault() {} })
  await submit()
  assert.equal(field('#email-step').hidden, false)
  assert.match(field('#status').textContent, /未重复发送/)
  return { field, api, submit }
}

test('expired code returns to confirmed login and clears secret fields', async () => {
  const { api, field, submit } = await loginWindow()
  api.verifyCode = async () => { throw Error("Error invoking remote method 'enterprise:verify-code': Error: 验证码已失效，请重新输入账号密码获取验证码。") }
  field('#email-code').value = '123456'
  await submit()
  assert.equal(field('#password-step').hidden, false)
  assert.equal(field('#account-fields').hidden, false)
  assert.equal(field('#server-origin').value, 'https://example.invalid')
  assert.equal(field('#username').value, 'test-account')
  assert.equal(field('#email-code').value, '')
  assert.equal(field('#password').value, '')
  assert.equal(field('#password').focused, true)
  assert.equal(field('#login-button').disabled, false)
  assert.match(field('#status').textContent, /^验证码已失效/)
})

test('ordinary wrong code and resend cooldown allow retry, expired resend prompts for password', async () => {
  const { api, field, submit } = await loginWindow()
  api.verifyCode = async () => { throw Error('验证码不正确，请重试；连续错误 5 次后需要重新登录。') }
  await submit()
  assert.equal(field('#email-step').hidden, false)
  api.resendCode = async () => { throw Error('验证码仍在发送冷却中，请 20 秒后再试。') }
  await field('#resend-code').click()
  assert.equal(field('#email-step').hidden, false)
  api.resendCode = async () => { throw Error('验证请求已失效，请重新输入账号密码。') }
  await field('#resend-code').click()
  assert.equal(field('#email-step').hidden, true)
  assert.equal(field('#password').disabled, false)
})

async function providerEditor() {
  const nodes = new Map()
  const field = id => {
    if (!nodes.has(id)) nodes.set(id, { value: '', addEventListener() {} })
    return nodes.get(id)
  }
  const api = {
    async getConfig() { return { connected: true, edition: 'personal', recentOrigins: [] } },
    async describeDeepSeekKey() { return { configured: false, token: 1 } },
  }
  const context = {
    window: { tradeloomEnterprise: api }, document: { querySelector: field, querySelectorAll: () => [] },
    location: { search: '' }, URLSearchParams,
  }
  const source = readFileSync(join(__dirname, '../renderer.js'), 'utf8')
  const controls = runInNewContext(source + '\n;({ updateDeepSeekKey, showDeepSeekSettings })', context)
  await new Promise(resolve => setImmediate(resolve))
  return { field, status: field('#deepseek-key-status'), ...controls }
}

test('Personal provider confirmations distinguish an app restart from a tray restore', async () => {
  const { field, status, updateDeepSeekKey } = await providerEditor()
  assert.equal(status.textContent, '本机尚未保存。')
  for (const configured of [true, false]) {
    await updateDeepSeekKey(async () => ({ configured }))
    assert.ok(status.textContent.startsWith(configured ? '已保存。' : '已移除。'))
    assert.match(status.textContent, /保存工作.*彻底退出织贸.*再打开/)
    assert.match(status.textContent, /托盘.*右键.*「彻底退出」/)
    assert.equal(field('#remove-deepseek-key').disabled, !configured)
    assert.equal(field('#save-deepseek-key').disabled, false)
    assert.equal(field('#deepseek-api-key').value, '')
  }
})

test('Personal provider stale or failed writes never announce a restart', async () => {
  const { status, updateDeepSeekKey, showDeepSeekSettings } = await providerEditor()
  await updateDeepSeekKey(async () => { throw Error('simulated failure') })
  assert.match(status.textContent, /无法更新本机密钥/)
  const pending = Promise.withResolvers()
  const write = updateDeepSeekKey(() => pending.promise)
  await showDeepSeekSettings(true)
  pending.resolve({ configured: true })
  await write
  assert.equal(status.textContent, '本机尚未保存。')
})
