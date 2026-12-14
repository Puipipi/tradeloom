'use strict'
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { test } = require('node:test')
const vm = require('node:vm')

const read = name => readFileSync(join(__dirname, '..', name), 'utf8')
const client = '../tradeloom-enterprise-client/'

function assertMotion(css) {
  assert.match(css, /@media\s*\(prefers-reduced-motion:\s*no-preference\)\s*\{\s*\.startup-track::after\s*\{\s*animation:\s*startup-sweep/)
  const frames = css.match(/@keyframes startup-sweep\s*\{\s*from\s*\{([^}]+)\}\s*to\s*\{([^}]+)\}\s*\}/)
  assert.ok(frames)
  for (const frame of frames.slice(1)) assert.match(frame, /^\s*transform:\s*translateX\([\d%]+\);\s*$/)
}

test('Server and LocalOwner keep the same indeterminate motion through startup and upgrade', async () => {
  const source = read('main.cjs')
  const feedback = source.slice(source.indexOf('function startupFeedback('), source.indexOf('async function start()'))
  for (const localOwner of [false, true]) {
    let page, show, destroyed = false
    class BrowserWindow {
      once() {}
      on() {}
      removeListener() {}
      async loadURL(url) { page = decodeURIComponent(url.split(',')[1]) }
      showInactive() {}
      isDestroyed() { return destroyed }
      destroy() { destroyed = true }
    }
    const begin = vm.runInNewContext(feedback + '\nstartupFeedback', {
      BrowserWindow, AbortController, presentation: null, presentationOptions: () => ({}),
      setTimeout(fn) { show = fn }, clearTimeout() {},
    })
    const splash = begin(localOwner)
    await show()
    assert.ok(page.includes(localOwner ? '正在打开老板工作台' : '正在准备服务器'))
    for (const upgrading of [false, true]) {
      if (upgrading) splash.beginUpgrade()
      assert.equal(page.includes('请勿关机'), upgrading)
      assert.match(page, /role="progressbar"/)
      assert.doesNotMatch(page, /<progress|aria-valuenow/)
      assertMotion(page)
    }
    splash.finish()
    assert.ok(destroyed)
  }
  assertMotion(read('workbench.css'))
})

test('Personal animates only during saved connection validation', () => {
  const html = read(client + 'index.html')
  assertMotion(html)
  assert.match(html, /id="startup-motion" hidden/)
  for (const search of ['?startup=1', '']) {
    const elements = new Map()
    const querySelector = key => {
      if (!elements.has(key)) elements.set(key, { hidden: true, addEventListener() {} })
      return elements.get(key)
    }
    vm.runInNewContext(read(client + 'renderer.js'), {
      URLSearchParams, location: { search }, document: { querySelector },
      window: { tradeloomEnterprise: { getConfig: () => new Promise(() => {}) } },
    })
    assert.equal(querySelector('#startup-motion').hidden, !search)
    if (search) assert.match(querySelector('#status').textContent, /正在验证/)
  }
})
