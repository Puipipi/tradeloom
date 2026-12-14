const assert = require('node:assert/strict')
const { mkdtempSync, readFileSync, rmSync } = require('node:fs')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { runInNewContext } = require('node:vm')
const { projectWorkbench } = require('../enterprise-dsh/projection.cjs')
const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')

class Element {
  constructor(tag, className, textContent) {
    Object.assign(this, { tag, className, textContent, children: [], dataset: {}, style: {}, attributes: {} })
  }
  setAttribute(name, value) { this.attributes[name] = value }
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
  const readFunction = (name, next, scope) => runInNewContext('(' + interactions.slice(
    interactions.indexOf('function ' + name), interactions.indexOf('function ' + next)).trim() + ')', scope)
  const grid = { querySelector(query) {
    const id = query.split('"')[1]
    return registrar.panels.find(panel => panel.id === id)
  } }
  const restoreEntries = readFunction('restoreEntries', 'layoutPresetEntries', { closedPanelIdsFor: () => ['center-chat'] })
  assert.equal(restoreEntries('center', grid).length, 0, 'a stored closed chat cannot return via Restore Panel')
  const validPreset = readFunction('validPresetGeometry', 'componentGeometry', {})
  const info = { columns: registrar.cols, rows: registrar.rows,
    panels: Array.from(registrar.panels, panel => ({ dataset: { panelId: panel.id } })) }
  const geometry = scene => Array.from(scene.panels, ({ id, col, row, w, h }) => ({ id, col, row, w, h }))
  assert.equal(validPreset(info, geometry(owner)), false, 'a legacy four-panel preset safely falls back')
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
      assert.ok(menu.children.some(item => item.textContent === second.label))
      click(menu.children.find(item => item.textContent === seat.label))
      assert.equal(selected(), seat.label)
      assert.deepEqual(calls.at(-1), ['mount', seat.id])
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
    assert.deepEqual(calls.at(-1), ['remove', fixed.id, 'scene-change'])
  }
})
