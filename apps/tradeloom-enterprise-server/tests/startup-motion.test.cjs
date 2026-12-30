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
    let page, show, destroyed = false, now = 1000
    const messages = []
    class BrowserWindow {
      constructor({ webPreferences }) {
        assert.equal(webPreferences.backgroundThrottling, false)
        assert.equal(webPreferences.preload, join(__dirname, '..', 'startup-feedback.cjs'))
        this.webContents = { send: (channel, code) => messages.push([channel, code]) }
      }
      once() {}
      on() {}
      removeListener() {}
      async loadURL(url) { page = decodeURIComponent(url.split(',')[1]) }
      showInactive() {}
      hide() {}
      isDestroyed() { return destroyed }
      destroy() { destroyed = true }
    }
    const begin = vm.runInNewContext(feedback + '\nstartupFeedback', {
      BrowserWindow, AbortController, path: require('node:path'), __dirname: join(__dirname,'..'),
      isStartupProgressStage: require('../backend.cjs').isStartupProgressStage,
      presentation: null, presentationOptions: () => ({}),
      performance: { now: () => now },
      setTimeout(fn) { show = fn; return 1 }, clearTimeout(id) { if (id === 1) show = null },
    })
    const splash = begin(localOwner)
    splash.progress('runtime-files')
    await show()
    splash.progress('runtime-packages')
    splash.progress('runtime-database')
    splash.progress('postgresql')
    splash.progress('unrecognized')
    assert.deepEqual(messages, ['runtime-files', 'runtime-packages', 'runtime-database', 'postgresql']
      .map(code => ['tl-server:splash-phase', code]))
    assert.match(page, /id="startup-stage" role="status"/)
    assert.match(page, /data-phase="runtime-packages"\] \{ --step:80%;/)
    assert.match(page, /data-phase="runtime-database"\] \{ --step:100%;/)
    assert.match(page, /id="startup-elapsed"/)
    assert.match(page, /id="startup-step-time"/)
    assert.match(page, /进度条随步骤更新/)
    assert.match(page, /1\.4s linear infinite/)
    assert.match(page, /data-phase="postgresql"/)
    assert.ok(page.includes(localOwner ? '正在打开老板工作台' : '正在准备服务器'))
    for (const upgrading of [false, true]) {
      if (upgrading) {
        now += 3400
        splash.pause()
        now += 60000
        splash.beginUpgrade()
        assert.match(page, /data-offset-ms="3400"/)
        assert.equal(show, null)
      }
      assert.equal(page.includes('请勿关机'), upgrading)
      assert.equal(page.includes('进度条随步骤更新。'), !upgrading)
      assert.equal(page.includes('进度条保持静止。'), upgrading)
      assert.match(page, /role="progressbar"/)
      assert.doesNotMatch(page, /<progress|aria-valuenow/)
      assertMotion(page)
    }
    now += 1900
    splash.endUpgrade()
    assert.match(page, /id="startup-static">进度条随步骤更新。/)
    assert.match(page, /data-offset-ms="5300"/)
    assert.match(page, /已等待 5 秒/)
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
    let tick, hide, now = 20
    vm.runInNewContext(read(client + 'renderer.js'), {
      URLSearchParams, location: { search }, document: { querySelector },
      performance: { now: () => now },
      setInterval(fn, ms) { assert.equal(ms, 1000); tick = fn; return 1 },
      clearInterval(id) { assert.equal(id, 1); tick = null },
      window: { addEventListener(event, fn) { assert.equal(event, 'pagehide'); hide = fn },
        tradeloomEnterprise: { getConfig: () => new Promise(() => {}) } },
    })
    assert.equal(querySelector('#startup-motion').hidden, !search)
    assert.equal(querySelector('#startup-elapsed').hidden, !search)
    if (search) {
      assert.match(querySelector('#status').textContent, /正在验证/)
      now = 4330
      tick()
      assert.match(querySelector('#startup-elapsed').textContent, /4 秒/)
      hide()
      assert.equal(tick, null)
    } else assert.equal(tick, undefined)
  }
})

test('Reduced motion keeps real stage and seconds live, with a local animation toggle', () => {
  let phase, tick, click, change, moving = false
  const pref = { matches: true, addEventListener(_, handler) { change = handler } }
  const button = { setAttribute() {}, addEventListener(_, handler) { click = handler } }
  let now = 8300
  const status = {}, step = {}, timer = { dataset: { offsetMs: '2100' } }
  const root = { dataset: {}, classList: { remove() { moving = false }, toggle() { return moving = !moving } } }
  vm.runInNewContext(read('startup-feedback.cjs'), {
    require: () => ({ ipcRenderer: { on(channel, handler) {
      assert.equal(channel, 'tl-server:splash-phase')
      phase = handler
    } } }),
    window: { addEventListener(_, handler) { handler() }, matchMedia: () => pref },
    document: { documentElement: root, getElementById: id => ({
      'startup-toggle': button, 'startup-stage': status, 'startup-elapsed': timer, 'startup-step-time': step,
    })[id] },
    performance: { now: () => now },
    setInterval(handler, ms) { assert.equal(ms, 1000); tick = handler },
  })
  phase(null, 'runtime-packages')
  assert.equal(status.textContent, '正在复制工作台所需的组件…')
  phase(null, 'runtime-database')
  assert.equal(status.textContent, '正在复制数据库运行文件…')
  assert.equal(moving, false)
  phase(null, 'postgresql')
  phase(null, 'constructor')
  phase(null, 'unknown')
  tick()
  assert.equal(root.dataset.phase, 'postgresql')
  assert.match(status.textContent, /数据库/)
  phase(null, 'business-data')
  assert.match(status.textContent, /工作簿存储/)
  phase(null, 'pages-access')
  assert.match(status.textContent, /用户组权限/)
  assert.match(timer.textContent, /10 秒/)
  assert.equal(step.textContent, '')
  now += 4500
  tick()
  assert.equal(step.textContent, '')
  phase(null, 'pages-access')
  phase(null, 'unknown')
  now += 1600
  tick()
  assert.equal(step.textContent, '本步已用 6 秒')
  assert.equal(timer.textContent, '已等待 16 秒')
  phase(null, 'workbench')
  assert.equal(step.textContent, '')
  now += 5000
  tick()
  assert.equal(step.textContent, '本步已用 5 秒')
  assert.equal(timer.textContent, '已等待 21 秒')
  assert.equal(button.hidden, false)
  click()
  assert.equal(moving, true)
  pref.matches = false
  change()
  assert.equal(button.hidden, true)
  assert.equal(moving, false)
})
