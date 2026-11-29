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
      return () => calls.push(['remove', panel.surfaceId])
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
    dispose()
    assert.equal(window.enterpriseAssistantTabs.has(panel), false)
    assert.deepEqual(calls.at(-1), ['remove', fixed.id])
  }
})
