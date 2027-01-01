'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { runInNewContext } = require('node:vm')

const read = name => readFileSync(join(__dirname, '..', name), 'utf8')
const html = read('index.html')
const css = html.match(/<style>([\s\S]*?)<\/style>/)[1]

test('native fields, labels, live announcements and the local brand stay on the Personal entry', () => {
  const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map(m => m[1])
  assert.equal(new Set(ids).size, ids.length)
  for (const [, id] of html.matchAll(/<input\b[^>]*\bid="([^"]+)"/g)) {
    assert.equal(html.split('<label for="' + id + '">').length, 2, id)
  }
  for (const [, hint] of html.matchAll(/aria-describedby="([^"]+)"/g)) assert.ok(ids.includes(hint))
  assert.match(html, /id="email-code" inputmode="numeric" autocomplete="one-time-code" maxlength="6"/)
  assert.match(html, /id="status" role="status" aria-live="polite"/)
  assert.match(html, /id="startup-motion" hidden[^>]+role="progressbar" aria-label="正在验证公司与登录会话"/)
  assert.match(html, /id="startup-elapsed" hidden role="timer"/)
  assert.doesNotMatch(html, /aria-valuenow|tabindex=|autofocus|@import/)
  assert.deepEqual([...css.matchAll(/url\(([^)]+)\)/g)].map(m => m[1]), ['"enterprise-dsh/notification.png"'])
  assert.match(css, /\[hidden\]\s*\{\s*display:none !important/)
  assert.match(css, /:focus-visible\s*\{\s*outline:2px solid var\(--tl-focus\);\s*outline-offset:3px/)
  assert.match(css, /@media \(forced-colors:active\)[^]*--tl-focus:Highlight;[^]*GrayText/)
  assert.match(css, /@media \(prefers-reduced-motion:reduce\)\s*\{\s*\.startup-track::after\s*\{\s*display:none;/)
  assert.equal(css.match(/animation:/g).length, 1)
})

function luminance(hex) {
  const rgb = hex.length === 3 ? hex.replace(/./g, '$&$&') : hex
  const channels = rgb.match(/../g).map(value => parseInt(value, 16) / 255)
  const [r, g, b] = channels.map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

test('dark and light text contrast is at least 4.5, input edges and focus at least 3', () => {
  const colors = block => Object.fromEntries([...block.matchAll(/--([\w-]+):#([\da-f]+);/gi)].map(m => [m[1], m[2]]))
  const dark = colors(css.match(/:root\s*\{([^}]+)\}/)[1])
  const light = {...dark, ...colors(css.match(/prefers-color-scheme:light\)\s*\{\s*:root\s*\{([^}]+)\}/)[1])}
  assert.equal(dark['tl-bg'], '04070f')
  assert.notEqual(dark['tl-bg'], light['tl-bg'])
  assert.match(css, /--tl-focus:var\(--tl-cyan\)/)
  for (const theme of [dark, light]) {
    function check(fg, bg, minimum) {
      const a = luminance(theme[fg]), b = luminance(theme[bg])
      const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)
      assert.ok(ratio >= minimum, fg + ' on ' + bg + ' = ' + ratio)
    }
    for (const bg of ['tl-bg', 'tl-panel', 'tl-raised']) {
      for (const fg of ['tl-text', 'tl-muted', 'tl-cyan']) check(fg, bg, 4.5)
      for (const edge of ['control-line', 'tl-blue', 'tl-pink']) check(edge, bg, 3)
    }
    for (const fill of ['primary', 'primary-hover']) check('on-primary', fill, 4.5)
  }
})

test('compact window reserves focus space, wraps actions and permits vertical overflow', () => {
  // CSS budgets only. Frame and scrollbar deductions are synthetic, not a browser measurement.
  const compact = css.slice(css.indexOf('@media (max-height:660px)'), css.indexOf('@media (max-width:360px)'))
  const small = css.slice(css.indexOf('@media (max-width:360px)'))
  const dimensions = block => ({
    outer: Number(block.match(/body\s*\{\s*padding:(\d+)px/)[1]),
    inner: Number(block.match(/main\s*\{\s*padding:(?:\d+px )?(\d+)px/)[1]),
  })
  const gap = Number(compact.match(/--gap:(\d+)px/)[1])
  const column = Number(compact.match(/minmax\(min\(100%, (\d+)em\)/)[1])
  const otp = Number(css.match(/#email-step \.secondary-actions button\s*\{\s*flex-basis:(\d+)em/)[1])
  const font = Number(css.match(/font:(\d+)px\//)[1])
  assert.match(css, /#connect-form, \.secondary-actions\s*\{[^}]*flex-wrap:wrap/)
  assert.match(css, /#company-info dd\s*\{[^}]*overflow-wrap:anywhere/)
  assert.match(css, /#status\s*\{[^}]*overflow-wrap:anywhere/)
  assert.match(small, /#account-fields\s*\{ grid-template-columns:minmax\(0, 1fr\)/)
  assert.match(small, /#company-info div\s*\{ grid-template-columns:minmax\(0, 1fr\)/)
  assert.doesNotMatch(css.replace(/\.startup-track\s*\{[^}]*\}/g, ''), /overflow(?:-[xy])?:hidden|text-overflow:ellipsis|position:fixed/)
  for (const width of [500, 484, 430, 414, 398, 320]) {
    const {outer, inner} = dimensions(width > 360 ? compact : small)
    const space = width - 2 * (outer + inner + 1)
    assert.ok(inner >= 5 && gap >= 10)
    assert.ok(space >= 2 * otp * font + gap, 'OTP buttons at ' + width)
    if (width > 360) assert.ok(space >= 2 * column * font + gap, 'account fields at ' + width)
  }
})

test('real Personal renderer preserves company review, sign-in, OTP error and return focus', async () => {
  const nodes = new Map()
  let focused, scrolled
  for (const [, tag, attrs, id] of html.matchAll(/<(h1|[\w-]+)\b([^>]*?\bid="([^"]+)"[^>]*)>/g)) {
    nodes.set('#' + id, {
      tag, value: '', hidden: /\bhidden\b/.test(attrs), disabled: /\bdisabled\b/.test(attrs),
      addEventListener(name, fn) { this[name] = fn },
      focus() { focused = id },
      scrollIntoView(options) { scrolled = [id, options.block] },
    })
  }
  nodes.set('h1', {})
  const field = name => nodes.get('#' + name)
  const pending = Promise.withResolvers()
  const api = {
    async getConfig() { return {edition: 'personal', serverOrigin: 'https://shop.invalid', recentOrigins: []} },
    async checkCompany() { return {ok: false, message: '未能确认企业连接。'} },
    async confirmCompany() { return {browserLoginAvailable: true} },
    signIn() { return pending.promise },
    async verifyCode() { throw Error('验证码不正确，请重试。') },
    async restartLogin() {},
  }
  runInNewContext(read('renderer.js'), {
    document: {
      querySelector: selector => nodes.get(selector),
      querySelectorAll: () => [...nodes].filter(([id, el]) => el.tag === 'button' && !id.endsWith('deepseek-key')).map(([, el]) => el),
    },
    window: {tradeloomEnterprise: api}, location: {search: ''}, URLSearchParams,
  })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(nodes.get('h1').textContent, '登录织贸 · 个人端')
  await field('check-company').click()
  assert.equal(field('status').textContent, '未能确认企业连接。')
  assert.equal(field('account-fields').disabled, true)
  const address = 'https://' + 'a'.repeat(48) + '.invalid'
  field('server-origin').value = address
  api.checkCompany = async () => ({companyName: '合成企业', companyId: 'X'.repeat(36), serverOrigin: address})
  await field('check-company').click()
  assert.equal(field('company-info').hidden, false)
  assert.equal(field('company-address').textContent, address)
  assert.equal(field('company-id').textContent.length, 36)
  assert.equal(field('account-fields').hidden, true)
  await field('confirm-company').click()
  assert.equal(focused, 'username')
  assert.equal(field('account-fields').disabled, false)
  assert.equal(field('open-browser-login').hidden, false)
  const submit = () => field('connect-form').submit({preventDefault() {}})
  const operation = submit()
  assert.equal(field('login-button').disabled, true)
  assert.match(field('status').textContent, /正在验证账号/)
  pending.resolve({step: 'email_code'})
  await operation
  assert.equal(focused, 'email-code')
  assert.equal(field('password-step').hidden, true)
  assert.equal(field('login-button').textContent, '验证并登录')
  await submit()
  assert.equal(field('email-step').hidden, false)
  assert.match(field('status').textContent, /验证码不正确/)
  assert.deepEqual(scrolled, ['status', 'nearest'])
  await field('restart-login').click()
  assert.equal(focused, 'server-origin')
  assert.equal(field('email-step').hidden, true)
  assert.equal(field('account-fields').hidden, true)
  assert.equal(field('status').textContent, '')
})
