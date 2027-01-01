const test = require('node:test')
const assert = require('node:assert/strict')
const { checkCompany, CompanyDiscoveryUnavailableError, CompanyMismatchError, normalizeServerOrigin, enterpriseUrl, isSameOriginRequest } = require('../security.cjs')

test('requires HTTPS for enterprise hosts and allows explicit loopback HTTP for local development', () => {
  assert.equal(normalizeServerOrigin('https://trade.example.com/'), 'https://trade.example.com')
  assert.equal(normalizeServerOrigin('http://127.0.0.1:8000'), 'http://127.0.0.1:8000')
  assert.equal(normalizeServerOrigin('http://[::1]:8000'), 'http://[::1]:8000')
  for (const value of ['http://trade.example.com', 'https://user:pass@trade.example.com', 'https://trade.example.com/path', 'https://trade.example.com/?next=/']) {
    assert.throws(() => normalizeServerOrigin(value))
  }
})

test('targets the enterprise entry and permits only the exact same origin', () => {
  assert.equal(enterpriseUrl('https://trade.example.com'), 'https://trade.example.com/enterprise/')
  assert.equal(isSameOriginRequest('https://trade.example.com/static/app.css', 'https://trade.example.com'), true)
  assert.equal(isSameOriginRequest('https://other.example.com/static/app.css', 'https://trade.example.com'), false)
  assert.equal(isSameOriginRequest('file:///C:/secret.txt', 'https://trade.example.com'), false)
})


test('reports Cloudflare challenges only from the requested company identity URL', async () => {
  const origin = 'https://trade.example.com'
  const endpoint = origin + '/api/connection-info/'
  const message = '公司地址被 Cloudflare 网页验证拦截，请联系公司管理员检查个人端连接地址。'
  const generic = /无法确认织贸企业服务/
  for (const status of [403, 200]) {
    let calls = 0
    await assert.rejects(checkCompany(async (url, options) => {
      calls++
      assert.equal(url, endpoint)
      assert.equal(options.method, 'GET')
      assert.equal(options.credentials, 'omit')
      assert.equal(options.redirect, 'error')
      assert.equal(options.headers, undefined)
      assert.equal(options.body, undefined)
      return { url, status, ok: status === 200, redirected: false,
        headers: new Headers({ 'content-type': 'text/html', 'cf-mitigated': 'challenge' }),
        json: () => assert.fail('challenge body must not be parsed'),
      }
    }, origin), { message })
    assert.equal(calls, 1)
  }
  const challenge = { url: endpoint, ok: false, headers: new Headers({ 'cf-mitigated': 'challenge' }) }
  await assert.rejects(checkCompany(async () => ({ ...challenge, url: '', redirected: false }), origin), { message })
  for (const untrusted of [
    { ...challenge, url: 'https://elsewhere.example/api/connection-info/' },
    { ...challenge, url: origin + '/another-path/' },
    { ...challenge, redirected: true },
    { ...challenge, status: 302 },
    { ...challenge, headers: new Headers() },
  ]) {
    await assert.rejects(checkCompany(async () => untrusted, origin), generic)
  }
  await assert.rejects(checkCompany(async () => { throw new Error('certificate failure') }, origin), generic)
})

test('reports a direct identity 403 without treating it as a challenge or sending credentials', async () => {
  const origin = 'https://company.invalid'
  const endpoint = origin + '/api/connection-info/'
  const message = '企业信息核对请求被拒绝（HTTP 403）。本次核对未发送账号或密码，请联系公司管理员确认访问权限。'
  for (const url of [endpoint, '']) {
    for (const type of ['application/json', 'text/html', 'text/plain']) {
      let attempts = 0
      let reads = 0
      const read = () => { reads++ }
      const response = { url, status: 403, ok: false, redirected: false,
        headers: new Headers({ 'content-type': type }), json: read, text: read }
      await assert.rejects(checkCompany(async (address, options) => {
        attempts++
        assert.equal(address, endpoint)
        assert.equal(options.method, 'GET')
        assert.equal(options.credentials, 'omit')
        assert.equal(options.redirect, 'error')
        assert.equal(options.cache, 'no-store')
        assert.equal(options.headers, undefined)
        assert.equal(options.body, undefined)
        return response
      }, origin), { message })
      assert.equal(attempts, 1)
      assert.equal(reads, 0)
    }
  }
  for (const fields of [{ redirected: true }, { url: origin + '/other/' }, { url: 'https://other.invalid/' }]) {
    await assert.rejects(checkCompany(async () => ({ status: 403, ok: false, ...fields }), origin), /无法确认织贸企业服务/)
  }
})

test('reports a missing Enterprise route without reading a 404 HTML body', async () => {
  const origin = 'https://trade.example.com'
  const endpoint = origin + '/api/connection-info/'
  const routing = '已连接到该地址，但未找到织贸企业服务。请联系公司管理员核对端口和服务分流。'
  const generic = /无法确认织贸企业服务/
  const html404 = {
    url: '', status: 404, ok: false, redirected: false,
    headers: new Headers({ 'content-type': 'text/html; charset=utf-8' }),
    json: () => assert.fail('routing error body must not be parsed'),
  }
  await assert.rejects(checkCompany(async () => html404, origin), { message: routing })
  const foreignJson = { url: endpoint, status: 200, ok: true,
    json: async () => ({ product: 'other-service', error: 'fixture-private-body' }) }
  await assert.rejects(checkCompany(async () => foreignJson, origin), { message: routing })
  for (const response of [
    { ...html404, url: origin + '/wrong/' },
    { ...html404, redirected: true },
    { ...html404, status: 500 },
    { ...html404, headers: new Headers({ 'content-type': 'application/json' }) },
    { ...html404, status: 200, ok: true, json: () => assert.fail('HTML must not be parsed') },
    { ...foreignJson, status: 200, headers: new Headers({ 'content-type': 'application/json' }),
      json: async () => { throw new SyntaxError('fixture-private-body') } },
    { ...foreignJson, redirected: true },
    { ...foreignJson, json: async () => ({ product: 'tradeloom-enterprise', protocol: 2 }) },
  ]) await assert.rejects(checkCompany(async () => response, origin), generic)
})

test('reports a direct temporary upstream failure before parsing the response body', async () => {
  const origin = 'https://example.invalid'
  const url = origin + '/api/connection-info/'
  const message = '公司服务器暂时无法响应，请稍后重试。如果问题持续，请联系公司管理员检查服务状态。'
  for (const status of [502, 503, 504]) {
    const response = { status, url, ok: false, json: () => assert.fail('upstream error body must not be parsed') }
    await assert.rejects(checkCompany(async () => response, origin), error =>
      error instanceof CompanyDiscoveryUnavailableError && error.message === message)
    await assert.rejects(checkCompany(async () => ({ ...response, redirected: true }), origin), /无法确认织贸企业服务/)
    await assert.rejects(checkCompany(async () => ({ ...response, url: 'https://other.invalid/' }), origin), /无法确认织贸企业服务/)
  }
})

test('reports a temporary public connection outage for a direct HTTP 530 without reading the body', async () => {
  const origin = 'https://trade.example.com'
  const endpoint = origin + '/api/connection-info/'
  const headers = { 'content-type': 'text/plain', 'cf-ray': 'fixture-ray' }
  let bodyReads = 0
  const readBody = () => { bodyReads++ }
  const response = {
    url: endpoint, status: 530, ok: false, redirected: false,
    headers: new Headers(headers), json: readBody, text: readBody,
  }
  const message = '公司服务器的公网连接暂不可用。请联系公司管理员检查发布状态，稍后重试。'
  await assert.rejects(checkCompany(async () => response, origin), { message })
  await assert.rejects(checkCompany(async () => ({
    ...response, headers: new Headers({ ...headers, 'cf-mitigated': 'challenge' }),
  }), origin), { message: '公司地址被 Cloudflare 网页验证拦截，请联系公司管理员检查个人端连接地址。' })
  for (const untrusted of [
    { ...response, redirected: true },
    { ...response, url: 'https://elsewhere.example/api/connection-info/' },
  ]) await assert.rejects(checkCompany(async () => untrusted, origin), /无法确认织贸企业服务/)
  assert.equal(bodyReads, 0)
})

test('keeps normal company identity and company mismatch checks', async () => {
  const companyId = '12345678-1234-4321-9876-123456789abc'
  const origin = 'https://trade.example.com'
  const fetch = async url => ({
    url, ok: true, headers: new Headers(),
    json: async () => ({ product: 'tradeloom-enterprise', protocol: 1, companyId, companyName: 'Synthetic' }),
  })
  assert.deepEqual(await checkCompany(fetch, origin, companyId), { serverOrigin: origin, companyId, companyName: 'Synthetic' })
  await assert.rejects(checkCompany(fetch, origin, '12345678-1234-4321-9876-123456789def'), CompanyMismatchError)
})
