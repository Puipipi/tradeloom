import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

const script = readFileSync(new URL('../static/enterprise_portal/console.js', import.meta.url), 'utf8')
const tick = () => new Promise(resolve => setImmediate(resolve))

function node() {
  const handlers = new Map()
  return {
    textContent: '',
    children: [],
    addEventListener: (event, handler) => handlers.set(event, handler),
    dispatch: event => handlers.get(event)({ preventDefault() {} }),
    replaceChildren() { this.children = [] },
    append(...children) { this.children.push(...children) },
    get text() { return this.textContent + this.children.map(child => child.text).join('') },
  }
}

for (const fullConsole of [false, true]) {
  test(`credential receipts and refresh on ${fullConsole ? 'the full console' : 'the independent pane'}`, async () => {
    const ids = ['credential-form', 'delete-credential', 'credential-feedback', 'service-status', 'credential-status']
    if (fullConsole) ids.push('cloudflare-form', 'cloudflare-site', 'cloudflare-target', 'cloudflare-status')
    const controls = new Map(ids.map(id => [id, node()]))
    const form = controls.get('credential-form')
    const feedback = controls.get('credential-feedback')
    const status = controls.get('credential-status')
    const password = 'fixture-secret'
    form.elements = { slot: { value: 'deepseek_api_key' }, secret: { value: '' } }
    form.dataset = { canManage: 'true' }
    form.querySelector = () => ({ value: 'fixture-csrf' })
    form.querySelectorAll = () => [controls.get('delete-credential')]
    if (fullConsole) controls.get('cloudflare-form').elements = { path: node() }

    let saved = false
    let fail = false
    let refreshes = 0
    runInNewContext(script, {
      document: { getElementById: id => controls.get(id) ?? null, createElement: node },
      window: { addEventListener() {}, confirm: () => true },
      async fetch(url, options) {
        if (url.endsWith('/status/')) {
          refreshes++
          return Response.json({ credential_storage: 'ready', credentials: { deepseek_api_key: saved } })
        }
        assert.match(url, /\/credentials\/$/)
        const body = JSON.parse(options.body)
        if (fail) return Response.json({ detail: '模拟凭据写入失败。' }, { status: 400 })
        saved = body.action === 'set'
        assert.equal(body.secret, saved ? password : undefined)
        return Response.json({ ok: true })
      },
    })
    await tick()
    form.elements.secret.value = password
    form.dispatch('submit')
    await tick()
    assert.equal(feedback.textContent, '凭据已保存。')
    assert.equal(form.elements.secret.value, '')
    assert.match(status.text, /DeepSeek API Key是/)
    assert.ok(!status.text.includes(password))
    assert.equal(refreshes, 2)
    if (fullConsole) {
      assert.equal(controls.get('cloudflare-form').hidden, true)
      assert.match(controls.get('cloudflare-status').textContent, /重新查询网站状态/)
    }
    controls.get('delete-credential').dispatch('click')
    await tick()
    assert.equal(feedback.textContent, '凭据已删除。')
    assert.match(status.text, /DeepSeek API Key否/)
    assert.equal(refreshes, 3)
    fail = true
    form.elements.secret.value = password
    form.dispatch('submit')
    await tick()
    assert.equal(feedback.textContent, '模拟凭据写入失败。')
    assert.equal(form.elements.secret.value, '')
    assert.equal(refreshes, 3)
  })
}
