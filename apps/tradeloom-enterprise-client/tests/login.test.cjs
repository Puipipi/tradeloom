const test = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { readFileSync } = require('node:fs')
const { runInNewContext } = require('node:vm')
const { browserLoginUrl, signIn, signOut, verifyCode } = require('../login.cjs')
const { normalizeServerOrigin } = require('../security.cjs')
const origin = 'https://trade.example.com'
const token = 'a'.repeat(64)
function fixture(post) {
  const requests = []
  return { requests, async fetch(url, options) {
    requests.push({ url, options })
    if (requests.length === 1) return { ok: true, text: async () => `<title>织贸企业服务登录</title><body class="portal-login"><input name="csrfmiddlewaretoken" value="${token}">` }
    if (requests.length === 2) return post
    return { ok: true, json: async () => ({ role: 'owner', capabilities: {}, authentication: { email_verified: true } }) }
  } }
}
test('bare domain/IP/IPv6 default to HTTPS; disallowed input rejected', () => {
  for (const value of ['trade.example.com', '203.0.113.12:8443', '[2001:db8::1]:8443']) assert.equal(normalizeServerOrigin(value), `https://${value}`)
  for (const value of ['http://203.0.113.12', 'user:pass@trade.example.com', 'trade.example.com/path', 'trade.example.com?x=1', 'trade.example.com\\x', '']) assert.throws(() => normalizeServerOrigin(value))
})
test('browser login opens a fixed path on the validated HTTPS company origin', () => {
  assert.equal(browserLoginUrl('trade.example.com:8443'), 'https://trade.example.com:8443/accounts/login/?next=/enterprise/')
  assert.equal(browserLoginUrl('http://127.0.0.1:41000'), null)
  assert.throws(() => browserLoginUrl('https://trade.example.com/redirect'))
  assert.throws(() => browserLoginUrl('https://trade.example.com@other.example.com/'))
})
test('Django CSRF POST requires explicit success redirect before checking existing session', async () => {
  const ses = fixture({ status: 302, headers: new Headers({ location: '/enterprise/' }) })
  const post = (ses, url, options) => ses.fetch(url, options)
  assert.equal(await verifyCode(ses, origin, '123456', post), origin)
  const { url, options } = ses.requests[1]
  assert.equal(url, `${origin}/accounts/login/?next=/enterprise/`)
  assert.equal(options.redirect, 'manual')
  assert.equal(options.headers.Origin, origin)
  assert.equal(new URLSearchParams(options.body).get('csrfmiddlewaretoken'), token)
  assert.equal(ses.requests[2].url, `${origin}/enterprise/capabilities/?ui=1`)
  assert.equal(ses.requests[2].options.redirect, 'error')
  assert.equal(ses.requests[2].options.credentials, 'include')
  for (const response of [{ status: 200 }, { status: 403 }, { status: 302, headers: new Headers({ location: 'https://other.example.com/enterprise/' }) }]) {
    const failed = fixture(response)
    await assert.rejects(verifyCode(failed, origin, '123456', post))
    assert.equal(failed.requests.length, 2, 'old session must not make failed POST pass')
  }
})
test('generic Django login page never receives credentials', async () => {
  let requests = 0
  const ses = { async fetch() { requests++; return { ok: true, text: async () => `<input name="csrfmiddlewaretoken" value="${token}">` } } }
  await assert.rejects(signIn(ses, origin, 'synthetic', 'secret'), /织贸企业服务登录入口/)
  assert.equal(requests, 1)
})

test('explicit Cloudflare challenge on login GET gives safe guidance and never posts', async () => {
  const requests = []
  let posts = 0
  const ses = { async fetch(url, options) {
    requests.push({ url, options })
    return { ok: false, status: 403, headers: new Headers({ 'cf-mitigated': 'challenge' }) }
  } }
  await assert.rejects(signIn(ses, origin, 'synthetic', 'secret', async () => { posts++; throw new Error('unexpected POST') }), {
    message: '登录入口被 Cloudflare 网页验证拦截。请通过“在浏览器登录”完成网页验证。',
  })
  assert.equal(requests.length, 1)
  assert.equal(requests[0].url, `${origin}/accounts/login/?next=/enterprise/`)
  assert.equal(posts, 0)

  const ordinary403 = { async fetch() { return { ok: false, status: 403, headers: new Headers() } } }
  await assert.rejects(signIn(ordinary403, origin, 'synthetic', 'secret', async () => { posts++; throw new Error('unexpected POST') }), {
    message: '登录入口访问被拒绝（HTTP 403）。本次未提交表单，请联系企业管理员核对访问权限。',
  })
  assert.equal(posts, 0)
})

test('the default Electron login POST distinguishes a Cloudflare challenge from other 403 responses', async () => {
  const module = { exports: {} }
  let headers = { 'cf-mitigated': 'challenge' }
  const electron = { net: { request({ redirect }) {
    assert.equal(redirect, 'manual')
    const request = new EventEmitter()
    request.setHeader = () => {}
    request.end = () => {
      const response = Object.assign(new EventEmitter(), { statusCode: 403, headers })
      request.emit('response', response)
      response.emit('end')
    }
    return request
  } } }
  runInNewContext(readFileSync(require.resolve('../login.cjs'), 'utf8'), {
    module, require: name => name === 'electron' ? electron : require('../security.cjs'),
    AbortSignal, URL, URLSearchParams,
  })

  const challenged = fixture()
  await assert.rejects(module.exports.verifyCode(challenged, origin, '123456'), /在浏览器登录/)
  assert.equal(challenged.requests.length, 1)

  headers = {}
  const forbidden = fixture()
  await assert.rejects(module.exports.verifyCode(forbidden, origin, '123456'), { message: '登录表单提交被拒绝（HTTP 403）。请联系企业管理员核对访问权限和登录安全设置。' })
  assert.equal(forbidden.requests.length, 1)
})

test('password success only starts email challenge, password-only redirect is rejected', async () => {
  const post = (ses, url, options) => ses.fetch(url, options)
  const started = fixture({ status: 202, text: async () => JSON.stringify({ step: 'email_code' }) })
  assert.deepEqual(await signIn(started, origin, 'synthetic', 'secret', post), { step: 'email_code' })
  const resumed = fixture({ status: 202, text: async () => JSON.stringify({ step: 'email_code', resumed: true, message: 'ignore' }) })
  assert.deepEqual(await signIn(resumed, origin, 'synthetic', 'secret', post), { step: 'email_code', resumed: true })
  assert.equal(started.requests.length, 2)
  const legacy = fixture({ status: 302, headers: new Headers({ location: '/enterprise/' }) })
  await assert.rejects(signIn(legacy, origin, 'synthetic', 'secret', post))
})

test('login preserves exact cooldown guidance without forwarding arbitrary errors', async () => {
  const post = (ses, url, options) => ses.fetch(url, options)
  const guidance = '验证码仍在发送冷却中，请 17 秒后再试。'
  const fallback = '登录未完成，请检查账号、绑定邮箱、验证码或发送频率。'
  for (const [error, message] of [
    [guidance, guidance],
    ['发送过于频繁，请 60 秒后重新操作。', '发送过于频繁，请 60 秒后重新操作。'],
    [`${guidance}\n服务器诊断内容`, fallback],
    ['验证码仍在发送冷却中，请 99 秒后再试。', fallback],
  ]) {
    const ses = fixture({ status: 400, text: async () => JSON.stringify({ error }) })
    await assert.rejects(signIn(ses, origin, 'synthetic', 'secret', post), { message })
  }
})

test('logout uses the current origin and home form CSRF and requires the logout redirect', async () => {
  const home = origin + '/enterprise/'
  let posts = 0
  const ses = { async fetch(url, options) {
    assert.equal(url, home)
    assert.equal(options.credentials, 'include')
    return { ok: true, url, text: async () => `<form method="post" action="/other/"><input name="csrfmiddlewaretoken" value="${'b'.repeat(64)}"></form><form method="post" action="/accounts/logout/"><input name="csrfmiddlewaretoken" value="${token}"></form>` }
  } }
  function redirect(location, status = 302) {
    return async (session, url, options) => {
      posts++
      assert.equal(session, ses)
      assert.equal(url, origin + '/accounts/logout/')
      assert.equal(options.headers.Origin, origin)
      assert.equal(options.headers.Referer, home)
      assert.equal(new URLSearchParams(options.body).get('csrfmiddlewaretoken'), token)
      return { status, headers: new Headers({ location }) }
    }
  }
  await signOut(ses, origin, redirect('/accounts/login/'))
  await assert.rejects(signOut(ses, origin, redirect('/accounts/login/', 403)), /无法确认/)
  await assert.rejects(signOut(ses, origin, redirect('https://other.invalid/accounts/login/')), /无法确认/)
  await assert.rejects(signOut({ fetch: async () => ({ ok: true, text: async () => '<form method="post" action="/accounts/logout/"></form>' }) }, origin, redirect('/accounts/login/')), /无法确认/)
  assert.equal(posts, 3)
})

test('login form refusal reports the correct stage and never reads denial text or retries', async () => {
  const entry = '登录入口访问被拒绝（HTTP 403）。本次未提交表单，请联系企业管理员核对访问权限。'
  const submit = '登录表单提交被拒绝（HTTP 403）。请联系企业管理员核对访问权限和登录安全设置。'
  const password = require('node:crypto').randomUUID()
  for (const phase of ['get', 'post']) {
    let gets = 0, posts = 0, reads = 0
    const refused = { status: 403, ok: false, headers: new Headers(), text: async () => { reads++; return password } }
    const page = fixture()
    const session = { fetch: async (url, options) => {
      gets++
      assert.equal(url, origin + '/accounts/login/?next=/enterprise/')
      assert.equal(options.redirect, 'error')
      return phase === 'get' ? refused : page.fetch(url, options)
    } }
    const post = async (ses, url, options) => {
      posts++
      assert.equal(options.redirect, 'manual')
      assert.equal(url, origin + '/accounts/login/?next=/enterprise/')
      assert.equal(ses, session)
      return refused
    }
    await assert.rejects(signIn(session, origin, 'synthetic', password, post), {
      message: phase === 'get' ? entry : submit,
    })
    assert.equal(reads, 0)
    assert.equal(gets, 1)
    assert.equal(posts, phase === 'get' ? 0 : 1)
  }
})

test('only direct 403 responses get the login entry refusal', async () => {
  for (const page of [{ status: 403, redirected: true }, { status: 403, url: origin + '/elsewhere/' }, { status: 503 }]) {
    let calls = 0
    const session = { fetch: async () => { calls++; return { ...page, ok: false, headers: new Headers() } } }
    await assert.rejects(signIn(session, origin, 'synthetic', require('node:crypto').randomUUID()), {
      message: '登录入口不可用。',
    })
    assert.equal(calls, 1)
  }
})
