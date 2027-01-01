'use strict'

const { test } = require('node:test')
const assert = require('node:assert/strict')
const { mkdtempSync, readFileSync, rmSync } = require('node:fs')
const { join } = require('node:path')
const { tmpdir } = require('node:os')
const { runInNewContext } = require('node:vm')
const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')

function stageTabs(t) {
  const directory = mkdtempSync(join(tmpdir(), 'tl-drop-'))
  t.after(() => rmSync(directory, { recursive: true, force: true }))
  stageRenderer(directory)
  return directory
}

function setup(t) {
  const directory = stageTabs(t)
  const grid = {}, strip = { getBoundingClientRect: () => ({ top: 0, bottom: 35 }) }
  const ids = ['files', 'preview', 'overview', 'chat']
  const panels = ids.map(id => {
    const classes = new Set(id === 'preview' ? ['pi-closed'] : [])
    return { dataset: { panelId: id }, classList: {
      add: key => classes.add(key), contains: key => classes.has(key), remove: key => classes.delete(key),
    }, closest: key => key === '#grid' ? grid : null }
  })
  const info = { sceneId: 'center', panels, geometry: ids.map(id => ({ id })) }
  const [files, , overview] = panels
  const button = (panel, id) => ({
    dataset: { componentTab: id }, isConnected: true,
    closest: key => ({ '.panel': panel, '#grid > .panel': panel, '.pi-component-tabs': strip,
      '[data-component-tab]': panel.buttons.find(b => b.dataset.componentTab === id) })[key],
    getBoundingClientRect: () => ({ left: 80, width: 60 }),
    removeAttribute(name) { if (name === 'data-drop-edge') delete this.dataset.dropEdge },
  })
  files.buttons = [button(files, 'files')]
  overview.buttons = [button(overview, 'overview'), button(overview, 'chat')]
  overview.querySelectorAll = () => overview.buttons
  const listeners = {}
  const storage = new Map()
  let removed = 0
  const scope = {
    addEventListener(name, fn) { (listeners[name] ||= []).push(fn) },
    localStorage: { getItem: key => storage.get(key) ?? null, setItem: (key, val) => storage.set(key, val) },
    dispatchEvent() {}, elementFromPoint: () => overview.buttons[0],
  }
  runInNewContext(readFileSync(join(directory, 'replica-ui/panel-tabs.js'), 'utf8'), {
    document: scope, window: scope, CustomEvent: class {},
  })
  const tabs = scope.sourcePanelTabs
  tabs.getSceneInfo = () => info
  const set = groups => storage.set(tabs.storageKey, JSON.stringify({ center: groups }))
  set([{ slot: 'files', active: 'files', tabs: ['files'] },
    { slot: 'overview', active: 'overview', tabs: ['preview', 'overview', 'chat'] }])
  scope.enterprisePanelMotion.startDrag = () => ({ move() {}, remove() { removed++ } })
  const emit = (name, x = 85) => {
    for (const fn of listeners[name]) fn({ pointerId: 2, button: 0, buttons: 1,
      target: files.buttons[0], clientX: x, clientY: 8, stopPropagation() {} })
  }
  emit('pointerdown', 0)
  emit('pointermove')
  return { emit, overview, files, set, info, scope, groups: () => JSON.parse(storage.get(tabs.storageKey)).center,
    removed: () => removed }
}

test('the marker and actual drop agree when an earlier tab is closed', t => {
  const { emit, overview, groups, removed } = setup(t)
  const [first, second] = overview.buttons
  assert.equal(first.dataset.dropEdge, 'before')
  assert.equal(second.dataset.dropEdge, undefined)
  emit('pointermove', 137)
  assert.equal(second.dataset.dropEdge, 'before')
  assert.equal(first.dataset.dropEdge, undefined)
  emit('pointerup', 137)
  assert.deepEqual(groups()[0].tabs, ['preview', 'overview', 'files', 'chat'])
  assert.equal(groups()[0].active, 'files')
  assert.equal(removed(), 1)
  assert.equal(second.dataset.dropEdge, undefined)
  assert.equal(overview.classList.contains('snap-target'), false)
})

test('cancellation clears the ghost and keeps the saved groups', t => {
  const { emit, files, groups, overview, removed } = setup(t)
  const original = groups()
  emit('pointercancel')
  emit('pointerup')
  assert.deepEqual(groups(), original)
  assert.equal(removed(), 1)
  assert.equal(files.classList.contains('pi-tab-dragging'), false)
  assert.equal(overview.classList.contains('snap-target'), false)
  assert.ok(overview.buttons.every(tab => !tab.dataset.dropEdge))
})

for (const reason of ['layout', 'closed', 'scene', 'hidden', 'detached']) {
  test('a pending drag cannot overwrite updates after ' + reason, t => {
    const { emit, overview, files, groups, set, info, scope, removed } = setup(t)
    if (reason === 'layout') {
      const updated = groups()
      updated[1].active = 'chat'
      set(updated)
    }
    if (reason === 'closed') files.classList.add('pi-closed')
    if (reason === 'scene') info.sceneId = 'products'
    if (reason === 'hidden') { scope.hidden = true; emit('visibilitychange') }
    if (reason === 'detached') {
      files.buttons[0].isConnected = false
      files.buttons[0].closest = () => null
    }
    const latest = groups()
    emit('pointerup')
    assert.deepEqual(groups(), latest)
    assert.equal(removed(), 1)
    assert.equal(files.classList.contains('pi-tab-dragging'), false)
    assert.equal(overview.classList.contains('snap-target'), false)
  })
}

test('failed tab persistence keeps navigation local to the current projection', t => {
  const { emit, scope, info, overview, groups, set } = setup(t)
  emit('pointercancel')
  const tabs = scope.sourcePanelTabs
  const saved = groups()
  const storage = scope.localStorage
  const write = storage.setItem
  storage.setItem = () => { throw Error('QuotaExceededError') }
  const original = info.panels.slice()
  scope.enterprisePanelMotion.tabRect = () => null
  let switches = 0
  scope.enterprisePanelMotion.switchTab = () => switches++
  const visible = () => tabs.visible(info).get('overview')
  assert.equal(tabs.activate(overview, 'chat'), true)
  assert.equal(visible(), 'chat')
  assert.equal(tabs.activate(info.panels[3], 'preview'), false, 'closed panel')
  assert.equal(tabs.activate(overview, 'chat'), false, 'inactive panel')
  assert.equal(switches, 1)
  assert.deepEqual(groups(), saved)
  info.panels = original.slice(0, 3)
  info.geometry = info.geometry.slice(0, 3)
  assert.equal(visible(), 'overview', 'revoked panel is not addressable')
  info.panels = original
  info.geometry = original.map(panel => ({ id: panel.dataset.panelId }))
  assert.equal(visible(), 'overview', 'an obsolete selection does not come back')
  assert.equal(tabs.activate(overview, 'chat'), true)
  set([{ slot: 'overview', tabs: ['overview', 'chat', 'preview'], active: 'overview' }, saved[0]])
  assert.equal(visible(), 'overview', 'a new saved layout wins')
  assert.equal(tabs.activate(overview, 'chat'), true)
  storage.setItem = write
  assert.equal(tabs.activate(info.panels[3], 'overview'), true)
  assert.equal(visible(), 'overview', 'switch back to original saved id')
  assert.equal(tabs.activate(overview, 'chat'), true)
  assert.equal(groups()[0].active, 'chat', 'storage can recover')
})

test('selecting a file reveals Preview after Files was moved to another tab group', t => {
  const { emit, scope, info, files, overview, set, groups } = setup(t)
  emit('pointercancel')
  const tabs = scope.sourcePanelTabs
  scope.enterprisePanelMotion.tabRect = () => null
  scope.enterprisePanelMotion.switchTab = () => {}
  const layout = [
    { slot: 'overview', active: 'overview', tabs: ['overview', 'preview'] },
    { slot: 'chat', active: 'files', tabs: ['chat', 'files'] },
  ]
  set(layout)
  const preview = info.panels[1]
  assert.equal(tabs.activate(files, 'preview'), false, 'respect a closed Preview')
  preview.classList.remove('pi-closed')
  assert.equal(tabs.activate(files, 'overview'), false, 'no arbitrary cross-group switch')
  assert.equal(tabs.activate(overview, 'files'), false)
  assert.deepEqual(groups(), layout)

  assert.equal(tabs.activate(files, 'preview'), true)
  assert.deepEqual(groups(), [{ ...layout[0], active: 'preview' }, layout[1]])
  assert.equal(tabs.visible(info).get('chat'), 'files')
  set([layout[0], { ...layout[1], active: 'chat' }])
  assert.equal(tabs.activate(files, 'preview'), false, 'ignore an inactive file pane')
  assert.equal(tabs.visible(info).get('overview'), 'overview')
})

test('a scene drag consumes only its own release click, including after Escape or blur', t => {
  const source = readFileSync(join(stageTabs(t), 'replica-ui/renderer.js'), 'utf8')
  const listeners = {}
  const target = { addEventListener(type, fn) { listeners[type] = fn } }
  const classList = { add() {}, remove() {}, contains: () => false }
  const nav = {
    ...target, classList, scrollLeft: 0, scrollWidth: 200, clientWidth: 200, clientLeft: 0,
    getAttribute() {}, setAttribute() {}, insertBefore() {}, appendChild() {}, querySelector() {},
    getBoundingClientRect: () => ({ left: 0, right: 200 }),
  }
  const tab = {
    parentNode: nav, classList, style: { removeProperty() {} }, offsetWidth: 80, offsetHeight: 30,
    offsetLeft: 0, offsetTop: 0, closest: key => key === '.tab' ? tab : null,
  }
  const start = source.indexOf('function initScenarioTabBar(opts)')
  const init = runInNewContext(source.slice(start, source.indexOf('function panelHead(', start)) +
    '\ninitScenarioTabBar', {
    window: target, document: target, TABBAR_VERSION: 'test', tabListOf: () => [tab],
    make: () => ({ style: {}, remove() {} }), tabDropIndex: () => 0, flipNav: (_, move) => move(),
    measureTabWidths() {}, applyTabCollapse() {}, setTimeout() {}, clearTimeout() {},
  })
  init({ nav })
  const down = { button: 0, pointerId: 1, target: tab, clientX: 3, clientY: 3 }
  const clickBlocked = (pointerId, detail, clientX = 3) => {
    let blocked = false
    listeners.click({ pointerId, detail, clientX, clientY: 3, target: tab, preventDefault() { blocked = true }, stopPropagation() {} })
    return blocked
  }
  assert.equal(clickBlocked(1, 1), false)
  assert.equal(clickBlocked(1, 2), true, 'stationary second click after folding')
  listeners.pointermove({ ...down, clientX: 57 })
  listeners.pointermove(down)
  assert.equal(clickBlocked(1, 2), false, 'deliberate travel back to a different scene')
  assert.equal(clickBlocked(1, 2, 65), false, 'moved to a detach control')
  assert.equal(clickBlocked(2, 2, 65), false, 'different pointer')
  for (const reason of ['keydown', 'blur']) {
    listeners.pointerdown(down)
    listeners[reason]({ key: 'Escape' })
    assert.equal(clickBlocked(1, 1), true, 'cancel before crossing the drag threshold')
    assert.equal(clickBlocked(1, 1), false)
  }
  for (const reason of ['keydown', 'blur', 'pointerup']) {
    listeners.pointerdown(down)
    listeners.pointermove({ ...down, clientX: 30 })
    listeners[reason]({ key: 'Escape', pointerId: reason === 'pointerup' ? 1 : undefined })
    assert.equal(clickBlocked(1, 0), false, 'keyboard activation')
    assert.equal(clickBlocked(2, 1), false, 'unrelated pointer')
    assert.equal(clickBlocked(1, 1), true, reason)
    assert.equal(clickBlocked(1, 1), false, 'consumed once')
  }
  listeners.pointerdown(down)
  listeners.pointermove({ ...down, clientX: 30 })
  listeners.pointercancel(down)
  listeners.pointerdown(down)
  listeners.pointerup(down)
  assert.equal(clickBlocked(1, 1), false, 'a new press resets a cancellation with no click')
})

test('only committed scene choices persist and repeated choices keep panels mounted', async t => {
  const source = readFileSync(join(stageTabs(t), 'replica-ui/renderer.js'), 'utf8')
  const section = (a, b) => source.slice(source.indexOf(a), source.indexOf(b, source.indexOf(a)))
  const tabs = {}, saved = [], mounts = []
  const nav = { enterpriseSceneObserver: {}, replaceChildren() {}, append(tab) { tabs[tab.dataset.scId] = tab } }
  let prepare = async () => ({ ok: true }), fail = false
  const api = runInNewContext([
    section('let sceneRequestVersion', 'let initialSceneCommit'),
    section('function runSceneLoadQueue()', 'function updateSidebarScene('),
    section('function buildTabs()', 'function getOrder()'),
    'buildTabs(); ({ loadScenario, pending: () => sceneLoadPromise, count: () => sceneRequestVersion })',
  ].join('\n'), {
    data: { scenes: ['a', 'b', 'c'].map(id => ({ id })) }, currentTab: 'a', sceneLoadPromise: null,
    initialSceneCommit: null, window: { businessBridge: { prepareSceneTransition: () => prepare() } },
    $: () => nav, getOrder: () => [], saveOrder() {}, initScenarioTabBar() {}, applyTabCollapse() {},
    make: () => ({ dataset: {}, append() {}, addEventListener(type, fn) { this[type] = fn } }),
    el: () => ({ addEventListener() {} }), createSceneIcon() {}, createReplicaIcon() {},
    setStatus() {}, clearScene() {}, persistActiveScene(id) { saved.push(id) },
    commitScenario(scene) { if (fail) throw Error('synthetic panel failure'); mounts.push(scene.id); return true },
  })
  await api.loadScenario('a')
  tabs.a.click()
  await api.pending()
  assert.deepEqual(mounts, ['a'])
  assert.deepEqual(saved, [])
  let release
  prepare = () => new Promise(resolve => { release = resolve })
  tabs.b.click()
  tabs.b.click()
  tabs.c.click()
  assert.equal(api.count(), 3)
  assert.deepEqual(saved, [])
  release({ ok: true })
  await api.pending()
  assert.deepEqual(mounts, ['a', 'c'])
  assert.deepEqual(saved, ['c'])
  tabs.b.click()
  tabs.c.click()
  release({ ok: true })
  await api.pending()
  assert.deepEqual(mounts, ['a', 'c'])
  tabs.b.click()
  release({ ok: false })
  await api.pending()
  prepare = async () => ({ ok: true })
  fail = true
  tabs.b.click()
  await api.pending()
  assert.deepEqual(saved, ['c'])
  fail = false
  tabs.b.click()
  await api.pending()
  assert.deepEqual(saved, ['c', 'b'])
  assert.deepEqual(mounts, ['a', 'c', 'b'])
})

test('a keyboard preview stays open on remeasure and is revealed without transitionend', t => {
  const source = readFileSync(join(stageTabs(t), 'replica-ui/renderer.js'), 'utf8')
  const handlers = {}
  let focused = false, folded = true, reveals = 0
  const tab = {
    classList: { contains: () => false, toggle(name, value) { if (name === 'tab-collapsed') folded = value } },
    closest: () => tab, matches: key => key === ':focus-visible' && focused,
    scrollIntoView(options) { assert.equal(options.inline, 'nearest'); reveals++ },
  }
  const nav = {
    getAttribute() {}, setAttribute() {}, replaceChildren() {}, scrollWidth: 410, clientWidth: 180,
    addEventListener(type, fn) { handlers[type] = fn }, querySelector: key => key === '.tab:focus-visible' && focused ? tab : null,
  }
  const section = (a, b) => source.slice(source.indexOf(a), source.indexOf(b, source.indexOf(a)))
  const refresh = runInNewContext([
    section('function applyTabCollapse(', 'function measureTabWidths('),
    section('function initScenarioTabBar(', 'function panelHead('),
    section('function buildTabs()', 'function getOrder()'),
    'buildTabs(); () => applyTabCollapse(nav)',
  ].join('\n'), {
    data: { scenes: [] }, $: () => nav, nav, TABBAR_VERSION: 'test', tabListOf: () => [tab],
    getOrder: () => [], saveOrder() {}, measureTabWidths() {}, ResizeObserver: class { observe() {} },
    window: { addEventListener() {} }, document: { addEventListener() {}, getElementById() {} },
  })
  focused = true
  handlers.focusin({ target: tab })
  assert.equal(reveals, 1)
  refresh()
  assert.equal(folded, false)
  focused = false
  refresh()
  assert.equal(folded, true)
})
