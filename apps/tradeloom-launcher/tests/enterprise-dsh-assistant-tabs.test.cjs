const assert = require('node:assert/strict')
const { mkdtempSync, readFileSync, rmSync } = require('node:fs')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { runInNewContext } = require('node:vm')
const { projectWorkbench } = require('../enterprise-dsh/projection.cjs')
const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')

function sectionOf(source, name, next) {
  const start = source.indexOf('function ' + name + '(')
  const end = source.indexOf('function ' + next + '(', start + 1)
  assert.ok(start >= 0 && end > start, 'missing or reordered staged functions: ' + name + ' → ' + next)
  return source.slice(start, end)
}

class Element {
  constructor(tag, className, textContent) {
    Object.assign(this, { tag, className, textContent, children: [], dataset: {}, style: {}, attributes: {}, offsetWidth: 180, offsetHeight: 130 })
  }
  getAttribute(name) { return this.attributes[name] ?? null }
  setAttribute(name, value) { this.attributes[name] = String(value) }
  removeAttribute(name) { delete this.attributes[name] }
  append(...children) { this.children.push(...children); children.forEach(child => { child.parentElement = this }) }
  replaceChildren(...children) { this.children = []; this.append(...children) }
  after(node) { this.parentElement.append(node) }
  remove() { this.parentElement.children = this.parentElement.children.filter(child => child !== this) }
  addEventListener(name, action) { this[name] = action }
  focus() {}
  getBoundingClientRect() { return { bottom: 100, left: 30 } }
  querySelector(selector) {
    const matches = child => selector === child.tag || selector === '.' + child.className
      || (selector === '[aria-selected="true"]' && child.attributes['aria-selected'] === 'true')
    return this.children.find(matches) || this.children.map(child => child.querySelector(selector)).find(Boolean)
  }
}

test('staged Personal registrar overview omits the assistant from clean and saved layouts', t => {
  const destination = mkdtempSync(path.join(tmpdir(), 'tl-registrar-stage-'))
  t.after(() => rmSync(destination, { recursive: true, force: true }))
  stageRenderer(destination)
  const read = name => readFileSync(path.join(destination, 'replica-ui', name), 'utf8')
  const source = read('renderer.js')
  const context = { window: {} }
  runInNewContext(read('scenes-data.js'), context)
  const templates = context.window.__SCENES__.scenes
  const project = source.slice(source.indexOf('const visibleConfiguredScenes'), source.indexOf('function applyTrustedSceneConfiguration'))
  const start = source.indexOf('      data.scenes = visibleConfiguredScenes(config).map(projectTrustedScene)')
  const staged = source.slice(start, source.indexOf('\n    } else {', start))
  const policy = { ui_revision: 'test', configuration_conflict: false, authentication: { email_verified: true },
    workbench: { personal: ['records', 'products'] } }
  function overview(role, nativeRuntime = true) {
    const projection = projectWorkbench({ ...policy, role }, 'personal')
    const routes = new Set(projection.routes.keys())
    const assistantSeats = nativeRuntime ? [...projection.assistantSeats.values()] : []
    const data = {}
    runInNewContext(project + staged, { configurationTemplates: templates, routes, assistantSeats, data,
      localFileScenes: new Set(), config: { scenes: projection.scenes, registrar: projection.registrar } })
    return data.scenes.find(scene => scene.id === 'center')
  }

  const owner = overview('owner')
  const assistant = owner.panels.find(panel => panel.id === 'center-chat')
  assert.equal(assistant.enterpriseType, 'enterprise-assistant-tabs')
  assert.equal(assistant.closedByDefault, true)
  assert.equal(assistant.optionalAssistants[0].id, 'center/assistant-product')
  assert.equal(overview('owner', false).panels.find(panel => panel.id === 'center-chat').enterpriseType, 'enterprise-unavailable')
  assert.equal(overview('member').panels.find(panel => panel.id === 'center-chat').enterpriseType, 'enterprise-unavailable')

  const registrar = overview('registrar')
  assert.deepEqual(Array.from(registrar.panels, panel => [panel.id, panel.col, panel.row, panel.w, panel.h]), [
    ['overview', 1, 1, 3, 4], ['files', 4, 1, 1, 2], ['preview', 4, 3, 1, 2],
  ])
  const interactions = read('panel-interactions.js')
  const readFunction = (name, next, scope) => runInNewContext('(' + sectionOf(interactions, name, next).trim() + ')', scope)
  const grid = { querySelector(query) {
    const id = query.split('"')[1]
    return registrar.panels.find(panel => panel.id === id)
  } }
  const restoreEntries = readFunction('restoreEntries', 'layoutPresetEntries', { closedPanelIdsFor: () => ['center-chat'] })
  assert.equal(restoreEntries('center', grid).length, 0, 'a stored closed chat cannot return via Restore Panel')
  const validPreset = readFunction('validPresetGeometry', 'saveSplitTree', {})
  const info = { columns: registrar.cols, rows: registrar.rows,
    panels: Array.from(registrar.panels, panel => ({ dataset: { panelId: panel.id } })) }
  const geometry = scene => Array.from(scene.panels, ({ id, col, row, w, h }) => ({ id, col, row, w, h }))
  assert.equal(validPreset(info, geometry(owner)), false, 'a legacy four-panel preset safely falls back')
  const replaced = geometry(registrar)
  replaced[0].id = 'center-chat'
  assert.equal(validPreset(info, replaced), false, 'a matching panel count cannot restore a hidden seat')
  assert.equal(validPreset(info, geometry(registrar)), true, 'a registrar-only preset remains compatible')
})

test('staged Original assistant menu mounts and switches granted role tabs, including missing legacy seats', t => {
  const destination = mkdtempSync(path.join(tmpdir(), 'tl-assistant-tabs-stage-'))
  t.after(() => rmSync(destination, { recursive: true, force: true }))
  stageRenderer(destination)
  const read = file => readFileSync(path.join(destination, file), 'utf8')
  assert.match(read('source-entry.html'), /<script src="replica-ui\/assistant-tabs\.js">/)
  assert.match(read('replica-ui/panel-interactions.js'), /window\.enterpriseAssistantTabs\.open/)
  assert.match(read('replica-ui/panel-interactions.js'), /window\.enterpriseAssistantTabs\.has\(panel\)/)

  const { assistantSeats } = projectWorkbench({ ui_revision: 'test', role: 'owner', configuration_conflict: false,
    authentication: { email_verified: true },
    workbench: { personal: ['records', 'products', 'deliveries', 'orders', 'workflows'] } }, 'personal')
  const calls = []
  const el = (...args) => new Element(...args)
  const document = { body: el('body') }
  const window = {
    enterprisePanelRenderers: { 'enterprise-surface': panel => {
      calls.push(['mount', panel.surfaceId])
      return reason => calls.push(['remove', panel.surfaceId, ...(reason ? [reason] : [])])
    } },
    enterpriseWorkbench: { closeAssistantTab: id => calls.push(['close', id]) },
    sourcePanelInteractions: { adoptMenu() {}, dismissMenu: menu => menu.remove() },
    innerWidth: 1280, innerHeight: 800,
  }
  let componentChange
  class MutationObserver {
    constructor(callback) { componentChange = callback }
    observe() {}
    disconnect() {}
  }
  runInNewContext(read('replica-ui/assistant-tabs.js'), { document, window, el, MutationObserver })
  const click = button => button.click({ stopPropagation() {} })

  for (const sceneId of ['products', 'center', 'runs']) {
    const seats = [...assistantSeats.values()].filter(seat => seat.sceneId === sceneId)
    const [fixed, first] = seats
    const second = seats.find(seat => seat.roleId === 'order-production')
    const panel = el('section')
    const content = el('div')
    const header = el('header', 'panel-header')
    header.append(el('span', 'panel-title', fixed.label))
    panel.append(header, content)
    const dispose = window.enterprisePanelRenderers['enterprise-assistant-tabs']({
      fixedAssistant: fixed, optionalAssistants: seats.filter(seat => !seat.fixed),
    }, content)
    assert.equal(window.enterpriseAssistantTabs.has(panel), true)
    const tabs = panel.querySelector('.business-assistant-tabs')
    const add = el('button', 'pi-tab-add')
    add.getBoundingClientRect = () => ({ left: 1200, bottom: 140, width: 24 })
    header.append(add)
    tabs.getBoundingClientRect = () => ({ left: 0, bottom: 0, width: 0 })
    const components = el('div', 'pi-component-tabs', fixed.label)
    components.append(el('button', '', fixed.label))
    header.append(components)
    componentChange()
    assert.equal(components.attributes['aria-hidden'], 'true')
    const selected = () => tabs.querySelector('[aria-selected="true"]')?.textContent
    assert.equal(selected(), fixed.label)
    assert.equal(tabs.querySelector('.business-assistant-tab-close'), undefined)
    for (const seat of [first, second]) {
      window.enterpriseAssistantTabs.open(panel)
      const menu = document.body.children[0]
      assert.equal(menu.style.left, '1092px')
      assert.equal(menu.style.top, '145px')
      assert.ok(menu.children.some(item => item.textContent === second.label))
      click(menu.children.find(item => item.textContent === seat.label))
      assert.equal(selected(), seat.label)
      assert.deepEqual(calls.at(-1), ['mount', seat.id])
      const active = tabs.querySelector('[aria-selected="true"]')
      assert.equal(active.dataset.assistantTabRole, seat.roleId)
      if (seat === second) {
        const hint = active.getAttribute('aria-description')
        assert.match(hint, /确认是否查到订单。只读查询不会修改订单。/)
        assert.equal(active.title, seat.label + ' · ' + hint)
      }
    }
    click(tabs.children[0])
    assert.equal(selected(), fixed.label)
    click(tabs.querySelector('.business-assistant-tabs-scroll').children[1].querySelector('button'))
    assert.equal(selected(), second.label)
    click(tabs.querySelector('.business-assistant-tab-current').querySelector('.business-assistant-tab-close'))
    assert.equal(selected(), first.label)
    click(tabs.querySelector('.business-assistant-tab-current').querySelector('.business-assistant-tab-close'))
    assert.equal(selected(), fixed.label)
    assert.equal(tabs.querySelector('.business-assistant-tab-close'), undefined)
    dispose('scene-change')
    assert.equal(window.enterpriseAssistantTabs.has(panel), false)
    assert.equal(components.getAttribute('aria-hidden'), null)
    assert.deepEqual(calls.at(-1), ['remove', fixed.id, 'scene-change'])
  }
})

test('panel trigger icons, keyboard dismissal and the assistant picker share the same focus owner', t => {
  const dir = mkdtempSync(path.join(tmpdir(), 'tl-panel-keyboard-'))
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  stageRenderer(dir)
  const js = readFileSync(path.join(dir, 'replica-ui/panel-interactions.js'), 'utf8')
  const listeners = new Map()
  const doc = {
    addEventListener: (name, handler) => listeners.set(name, handler),
    removeEventListener: name => listeners.delete(name),
    querySelectorAll: () => [],
  }
  const buttons = [0, 1, 2].map(index => ({ index, focus() { doc.activeElement = this } }))
  const icon = {}
  const opener = {
    tabIndex: 0, setAttribute(name, value) { this[name] = value },
    contains: node => node === icon || node === opener,
    focus() { doc.activeElement = this },
  }
  const element = {
    contains: node => buttons.includes(node),
    querySelectorAll(selector) {
      assert.equal(selector, 'button:not(:disabled)')
      return buttons
    },
  }
  const scope = { document: doc, window: {}, menu: null }
  runInNewContext(js.slice(js.indexOf('function closeMenu('), js.indexOf('function restoreEntries(')), scope)
  for (const exit of ['Escape', 'Tab']) {
    opener.focus()
    scope.adoptMenu(element, opener, {})
    buttons[0].focus()
    assert.equal(opener['aria-expanded'], 'true')
    for (const kind of ['pointerdown', 'mousedown']) listeners.get(kind)({ target: icon })
    assert.equal(scope.menu.button, opener)
    for (const [key, index] of [['ArrowUp', 2], ['ArrowDown', 0], ['End', 2], ['Home', 0]]) {
      let handled = false
      listeners.get('keydown')({ key, preventDefault() { handled = true } })
      assert.ok(handled)
      assert.equal(doc.activeElement, buttons[index])
    }
    let handled = false
    listeners.get('keydown')({ key: exit, preventDefault() { handled = true } })
    assert.equal(handled, exit === 'Escape')
    assert.equal(doc.activeElement, opener)
    assert.equal(opener['aria-expanded'], 'false')
    assert.equal(listeners.size, 0)
  }
  scope.adoptMenu(element, opener, {})
  listeners.get('pointerdown')({ target: {} })
  assert.equal(scope.menu, null)
})

test('staged panel menu offers scene presets without changing tabs, popups or scene labels', t => {
  const destination = mkdtempSync(path.join(tmpdir(), 'tl-panel-presets-'))
  t.after(() => rmSync(destination, { recursive: true, force: true }))
  stageRenderer(destination)
  const source = readFileSync(path.join(destination, 'replica-ui/panel-interactions.js'), 'utf8')
  const grid = {}, panel = { closest: () => grid, classList: { contains: () => false }, querySelector: () => null }
  const presets = {}, calls = []
  const scope = {
    ACTIONS: [], states: new Map(), closeMenu() {}, onOutsideMenu() {}, onMenuKey() {},
    window: { sourcePanelTabs: { entries: () => [] } },
    document: { createElement: tag => new Element(tag), getElementById: () => grid, body: new Element('body'), addEventListener() {} },
    sceneGridInfo: () => ({ sceneId: 'center' }), sceneKeyFor: () => 'center', readLayoutPresets: () => presets,
    restoreEntries: () => [], arrangementEntries: () => [], activateMenuEntry: entry => calls.push([entry.sceneId, entry.presetAction]),
  }
  const section = (name, next) => sectionOf(source, name, next)
  runInNewContext(section('layoutPresetEntries', 'arrangeSceneGroup') + section('openMenu', 'setFullscreenButton'), scope)
  const menu = (target, options) => {
    scope.openMenu(null, target, options)
    return scope.document.body.children.at(-1).children
  }
  const labels = ['保存当前为预设', '使用已保存预设', '恢复默认预设']
  const entries = menu(panel)
  assert.deepEqual(entries.map(item => item.textContent), labels.map(label => '场景布局 · ' + label))
  assert.equal(entries[1].disabled, true)
  presets.center = {}
  const enabled = menu(panel)
  assert.equal(enabled[1].disabled, false)
  enabled.forEach(item => item.click())
  assert.deepEqual(calls, [['center', 'save'], ['center', 'apply'], ['center', 'default']])
  const point = { x: 10, y: 20 }
  assert.deepEqual(menu(null, { point }).map(item => item.textContent), labels)
  assert.equal(menu(panel, { tabsOnly: true }).some(item => item.textContent.includes('预设')), false)
  assert.equal(menu({ ...panel, closest: () => null }, { point }).length, 0)
  // The business view retains its local companion and folder in the DOM.
  const local = { hidden: false, closest: selector => selector === '[hidden]' && local.hidden ? local : null }
  const files = { ...panel, querySelector: selector => selector.includes('[data-list-view="files"]') ? local : null }
  const actions = () => menu(files).map(item => item.textContent).filter(label => label.endsWith('目录'))
  assert.deepEqual(actions(), ['重新读取目录', '关闭目录'])
  local.hidden = true
  assert.deepEqual(actions(), [])
  local.hidden = false
  assert.deepEqual(actions(), ['重新读取目录', '关闭目录'])
})

test('grouped source layout rotates visible slots, persists and reapplies the saved projection', t => {
  const destination = mkdtempSync(path.join(tmpdir(), 'tl-projected-layout-'))
  t.after(() => rmSync(destination, { recursive: true, force: true }))
  stageRenderer(destination)
  const read = name => readFileSync(path.join(destination, 'replica-ui', name), 'utf8')
  const source = read('panel-interactions.js'), tabs = read('panel-tabs.js')
  const section = (name, next) => sectionOf(source, name, next)
  const sceneId = 'user-profile', grid = {}, data = new Map(), notices = []
  const ids = ['sources', 'files', 'preview', 'source-chat']
  const geometry = ids.map((id, index) => ({ id, col: index + 1, row: 1, w: 1, h: 1 }))
  const panels = geometry.map(({ id }) => ({ dataset: { panelId: id }, classList: { contains: () => false }, style: {} }))
  const info = { sceneId, geometry, panels, columns: 4, rows: 1 }
  const leaf = id => ({ kind: 'leaf', id })
  const split = (first, second, path = 'r') => ({ kind: 'split', axis: 'x', path, ratio: .5, boundary: 1, first, second })
  const full = split(split(leaf('sources'), leaf('preview'), 'r0'), split(leaf('files'), leaf('source-chat'), 'r1'))
  const store = groups => data.set('uiScenePanelTabs:v1', JSON.stringify({ [sceneId]: groups }))
  store([{ slot: 'sources', tabs: ['sources'], active: 'sources' },
    { slot: 'files', tabs: ids.slice(1), active: 'source-chat' }])
  let failWrite, failedKey
  const localStorage = {
    getItem: key => data.get(key) ?? null,
    setItem(key, value) {
      if (key === failWrite) {
        failedKey = key
        throw new Error('synthetic storage failure')
      }
      data.set(key, String(value))
    },
    removeItem(key) { data.delete(key) },
  }
  const scope = {
    window: { localStorage }, localStorage, document: { getElementById: () => grid }, states: new Map(),
    closedPanelProjection: undefined, activeTreeResize: null, activeGridResize: null, resizeTrees: new Map([[sceneId, { tree: full, geometry }]]),
    SPLIT_TREE_STORAGE_KEY: 'tree', CLOSED_PANELS_STORAGE_KEY: 'closed', TRACK_STORAGE_KEY: 'tracks',
    LAYOUT_PRESETS_STORAGE_KEY: 'presets', sceneGridInfo: () => info, defaultClosedPanelIds: () => [],
    closedPanelStore: () => ({}), readTrackPreferences: () => ({ scenes: {} }), applyClosedPanels() {},
    getSceneTracks: () => ({ columns: [1, 1, 1, 1], rows: [1] }), announce: text => notices.push(text),
    updateResizeHandles() { scope.rects = scope.treeRects(scope.closedPanelProjectionFor(info).tree,
      { left: 0, top: 0, width: 800, height: 600 }, { x: 0, y: 0 }) },
  }
  // Use the staged public API, including the detached-window tab state.
  // Slicing at replace() discarded groups() when its implementation moved.
  scope.window.addEventListener = () => {}
  scope.document.addEventListener = () => {}
  runInNewContext(tabs, { window: scope.window, document: scope.document })
  assert.equal(scope.window.sourcePanelTabs.visible(info).get('files'), 'source-chat')
  runInNewContext(source.slice(0, source.indexOf('})());') + 6)
    + section('projectVisiblePanels', 'applyClosedPanelReflow')
    + section('arrangeProjectedGroup', 'arrangementEntries')
    + section('readSplitTrees', 'updateConfiguredGeometry')
    + section('componentGeometry', 'saveSplitTree')
    + section('savedTree', 'treeFor') + section('treeTopology', 'buildMeasuredTree')
    + section('treeRects', 'gridContentBounds'), scope)
  const arrange = (id, axis) => scope.arrangeSceneGroup(sceneId, id, axis)
  assert.equal(arrange('sources', 'y'), true)
  assert.equal(scope.rects.get('files').top, 300)
  assert.equal(scope.rects.get('sources').width, 800)
  assert.deepEqual(JSON.parse(data.get('tree')).scenes[sceneId].tree, full)
  scope.closedPanelProjection = undefined
  assert.equal(scope.closedPanelProjectionFor(info).tree.axis, 'y')
  scope.runLayoutPreset(grid, 'save', sceneId)
  assert.equal(notices.at(-1), '已保存当前布局为预设。')
  assert.equal(arrange('source-chat', 'x'), true, 'active tab resolves to the files slot')
  assert.equal(scope.rects.get('files').left, 400)
  assert.equal(arrange('preview', 'y'), false, 'inactive tab cannot rotate another group')
  const before = new Map(data)
  assert.equal(localStorage.getItem('tracks'), null)
  failWrite = 'closed'
  scope.runLayoutPreset(grid, 'apply', sceneId)
  assert.equal(failedKey, 'closed')
  assert.equal(notices.at(-1), '布局预设无法应用，已保留当前布局。')
  assert.deepEqual(data, before, 'a later write failure must undo both new and overwritten keys')
  assert.equal(scope.rects.get('files').left, 400)
  failWrite = undefined
  scope.runLayoutPreset(grid, 'apply', sceneId)
  assert.equal(notices.at(-1), '已应用保存的布局预设。')
  assert.equal(scope.rects.get('files').top, 300)
  store([{ slot: 'sources', tabs: ids, active: 'preview' }])
  assert.equal(arrange('preview', 'x'), false, 'one visible group cannot be split by orientation')
})
