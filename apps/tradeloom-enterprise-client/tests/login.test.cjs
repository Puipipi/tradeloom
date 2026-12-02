const test = require('node:test')
const assert = require('node:assert/strict')
const { signIn, signOut, verifyCode } = require('../login.cjs')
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
test('Django CSRF POST requires explicit success redirect before checking existing session', async () => {
  const ses = fixture({ status: 302, headers: new Headers({ location: '/enterprise/' }) })
  const post = (ses, url, options) => ses.fetch(url, options)
  assert.equal(await verifyCode(ses, origin, '123456', post), origin)
  const { url, options } = ses.requests[1]
  assert.equal(url, `${origin}/accounts/login/?next=/enterprise/`)
  assert.equal(options.redirect, 'manual')
  assert.equal(options.headers.Origin, origin)
  assert.equal(new URLSearchParams(options.body).get('csrfmiddlewaretoken'), token)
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

test('password success only starts email challenge, password-only redirect is rejected', async () => {
  const post = (ses, url, options) => ses.fetch(url, options)
  const started = fixture({ status: 202, text: async () => JSON.stringify({ step: 'email_code' }) })
  assert.deepEqual(await signIn(started, origin, 'synthetic', 'secret', post), { step: 'email_code' })
  assert.equal(started.requests.length, 2)
  const legacy = fixture({ status: 302, headers: new Headers({ location: '/enterprise/' }) })
  await assert.rejects(signIn(legacy, origin, 'synthetic', 'secret', post))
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
