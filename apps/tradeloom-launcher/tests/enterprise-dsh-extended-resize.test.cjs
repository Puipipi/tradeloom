const test = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { runInNewContext } = require('node:vm')

const source = readFileSync(require.resolve('../stage5-source06/asar/renderer/source-shell/replica-ui/panel-interactions.js'), 'utf8')
const between = (a, b) => source.slice(source.indexOf('function ' + a + '('), source.indexOf('function ' + b + '('))

function fixture() {
  const leaf = id => ({ kind: 'leaf', id })
  const row = (a, b, ratio) => ({ kind: 'split', axis: 'x', boundary: 3, ratio, first: leaf(a), second: leaf(b) })
  const tree = { kind: 'split', axis: 'y', ratio: .5, first: row('up', 'side', .62), second: row('down', 'chat', .58) }
  const state = { tree, geometrySignature: 'old' }
  const original = JSON.stringify(tree)
  const node = id => ({ dataset: { panelId: id }, style: {}, classList: { contains: name => name === node.mode && id === 'up' } })
  node.mode = 'panel-expanded'
  const panels = ['up', 'side', 'down', 'chat'].map(node)
  panels[0].style = { position: 'fixed', zIndex: '125' }
  const slot = node('slot')
  let receive, refreshes = 0
  const expansion = { slot, onResize() { refreshes++ } }
  const info = { sceneId: 'demo', panels, signature: 'new' }
  const region = { left: 5, top: 83, width: 1008, height: 608, right: 1013, bottom: 691 }
  const grid = { querySelectorAll: () => panels, append(layer) { layer.parentElement = this }, classList: { contains: () => true } }
  const resizeTrees = new Map([[info.sceneId, state]])
  const context = {
    document: { getElementById: () => grid, createElement: () => ({ setAttribute() {} }) },
    window: { expandedStateOf: panel => panel === panels[0] ? expansion : null },
    ResizeObserver: class { constructor(fn) { receive = fn } observe() {} },
    gridContentBounds: () => region, gridScale: () => ({ x: 1, y: 1 }), sceneGridGap: () => 8,
    activeGridResize: null, activeTreeResize: null, resizeLayer: null, resizeObserver: null, resizeTrees,
    sceneGridInfo: () => info, updateClosedProjectionHandles: () => false,
    getSceneTracks: () => ({}), savedTree: () => state,
    treeFor: () => { state.geometrySignature = info.signature; return state },
  }
  const update = runInNewContext([
    between('treeRects', 'gridContentBounds'),
    between('positionTreePanels', 'collectTreeRegions'),
    between('updateResizeHandles', 'positionResizeHandles'),
    'updateResizeHandles',
  ].join('\n'), context)
  function verify() {
    assert.deepEqual(panels[0].style, { position: 'fixed', zIndex: '125' })
    assert.equal(slot.style.width, '620px')
    assert.equal(panels[1].style.left, '628px')
    assert.equal(panels[1].style.height, '300px')
    assert.equal(panels[2].style.width, '580px')
    assert.equal(panels[3].style.top, '308px')
    assert.equal(context.resizeLayer.hidden, true)
    assert.equal(JSON.stringify(tree), original)
  }
  return { update, verify, slot, panels, region, info, observer: () => receive(), refreshes: () => refreshes,
    maximize: () => { node.mode = 'pi-maximized' } }
}

test('saved split places the placeholder and both independent rows while keeping the extension fixed', () => {
  const f = fixture()
  f.update()
  f.verify()
  f.observer()
  assert.equal(f.refreshes(), 0)
})

test('grid-only resize repositions the extension once, without reapplying a later observation', () => {
  const f = fixture()
  f.update()
  f.info.signature = 'wider'
  f.region.width += 100
  f.region.right += 100
  f.observer()
  f.observer()
  assert.equal(f.slot.style.width, '682px')
  assert.equal(f.panels[1].style.left, '690px')
  assert.equal(f.refreshes(), 1)
})

test('full maximize remains outside ordinary split placement', () => {
  const f = fixture()
  f.maximize()
  f.update()
  assert.deepEqual(f.panels[0].style, { position: 'fixed', zIndex: '125' })
  assert.deepEqual(f.slot.style, {})
  assert.deepEqual(f.panels[1].style, {})
})
