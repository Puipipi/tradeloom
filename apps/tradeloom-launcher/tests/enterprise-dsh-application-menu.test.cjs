const { test } = require('node:test')
const assert = require('node:assert/strict')
const { mkdtempSync, readFileSync, rmSync } = require('node:fs')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { runInNewContext } = require('node:vm')
const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')

test('application submenu scopes compact wrapping and preserves menu dispatch on reopen', async t => {
  const tmp = mkdtempSync(path.join(tmpdir(), 'tl-submenu-'))
  t.after(() => rmSync(tmp, { recursive: true, force: true }))
  stageRenderer(tmp)
  const read = name => readFileSync(path.join(tmp, 'replica-ui', name), 'utf8')
  const js = read('renderer.js')
  const css = read('style.css')
  const slice = (start, end) => js.slice(js.indexOf(start), js.indexOf(end, js.indexOf(start)))
  const body = make()
  const document = { body, activeElement: body }
  const calls = []
  function make(tag, className, label) {
    return { tag, className, label, children: [], isConnected: true,
      append(child) { this.children.push(child) },
      setAttribute(key, value) { this[key] = value },
      addEventListener(key, fn) { this[key] = fn },
      getBoundingClientRect() { return { left: 6, top: 9, bottom: 46 } },
      focus() { document.activeElement = this } }
  }
  const title = {}, mask = { style: {} }
  body.replaceChildren = () => { body.children.length = 0 }
  body.querySelector = () => null
  const context = { make, document, $: id => ({ '#modal-body': body, '#modal-title': title, '#modal-mask': mask })[id],
    ensureModalHeader() {}, enterpriseApplicationMenus: true, enterpriseSourceEditor: null,
    window: { enterpriseWorkbench: { openApplicationMenu(...args) { calls.push(args); return true } } } }
  const { openModal, closeModal, showAppsEditor } = runInNewContext(
    'let toolModalBack;\n' + slice('let releaseAppearanceFocus', 'function modalRows(') +
    slice('function showAppsEditor()', 'function showAssistantCapabilities()') +
    '\n;({ openModal, closeModal, showAppsEditor })', context)
  for (const [local, quit] of [[true, true], [true, false], [false, true], [false, false]]) {
    Object.assign(context, { enterpriseLocalOwnerEdition: local, enterpriseOwnerQuit: quit })
    showAppsEditor()
    assert.equal(title.textContent, '应用 / 编辑')
    assert.equal(body.children[0].className, 'enterprise-app-menus')
    assert.equal(body.children.length, local && quit ? 2 : 1)
    assert.deepEqual(body.children[0].children.map(n => n.label), ['打开应用菜单', '打开编辑菜单'])
    if (local && quit) {
      const exit = body.children[1]
      assert.equal(exit.label, '退出织贸…')
      assert.equal(exit['aria-haspopup'], 'dialog')
      const pending = exit.click()
      assert.equal(exit.disabled, true)
      await exit.click()
      await pending
      assert.equal(document.activeElement, exit)
      assert.equal(exit.disabled, false)
      assert.deepEqual(calls.splice(0), [['quit', 6, 9, false]])
    }
    openModal('工作台工具', el => el.append(make('button', 'preview-action-open')))
    assert.deepEqual(body.children.map(el => el.className), ['preview-action-open'])
    closeModal()
    for (const [i, command] of ['application', 'edit'].entries()) {
      showAppsEditor()
      await body.children[0].children[i].click()
      assert.deepEqual(calls.splice(0), [[command, 6, 46, false]])
      assert.equal(mask.style.display, 'none')
      assert.equal(body.children.length, 0)
    }
  }
  assert.match(css, /\.modal\{\s*width:min\(760px,92vw\);max-height:82vh/)
  assert.match(css, /\.modal-body\{[^}]*overflow:auto/)
  assert.match(css, /#modal-mask \.modal:has\(> #modal-body > \.enterprise-app-menus\) \{ width:min\(376px,92vw\); \}/)
  assert.match(css, /#modal-body > \.enterprise-app-menus \{ display:flex; flex-wrap:wrap; gap:10px; \}/)
  assert.match(css, /\.enterprise-app-menus > button \{ flex:1 1 10em; \}/)
  assert.match(css, /\.enterprise-app-menus:has\(\+ button\)[^}]+border-bottom:1px solid var\(--line\)/)
  assert.match(css, /\.enterprise-app-menus \+ button:focus-visible[^}]+outline:2px solid var\(--accent\)/)
  // Contract arithmetic in CSS pixels, not a browser layout measurement.
  for (const font of [12, 13, 14]) {
    for (const [width, height, wrapped, scroll] of [[1600, 800, false, false], [280, 540, true, false], [220, 180, true, true]]) {
      const inner = Math.min(376, width * .92) - 38
      assert.equal(inner < 20 * font + 10, wrapped)
      assert.equal((wrapped ? 3 : 2) * 36 + (wrapped ? 10 : 0) + 25 + 32 + 55 + 2 > height * .82, scroll)
    }
  }
})
