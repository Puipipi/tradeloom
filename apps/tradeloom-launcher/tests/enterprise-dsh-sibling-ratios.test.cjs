'use strict'

const { test } = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { runInNewContext } = require('node:vm')
const source = readFileSync(join(__dirname, '../stage5-source06/asar/renderer/source-shell/replica-ui/panel-interactions.js'), 'utf8')
const between = (a, b) => source.slice(source.indexOf(a), source.indexOf(b, source.indexOf(a)))

function fixture(axis = 'x', ratio = .5) {
  const outer = axis === 'x' ? 'y' : 'x'
  const leaf = id => ({ kind: 'leaf', id })
  const branch = (path, a, b, fraction) => ({
    kind: 'split', axis, path, boundary: 3, ratio: fraction, first: leaf(a), second: leaf(b),
  })
  const tree = {
    kind: 'split', axis: outer, path: 'r', boundary: 2, ratio,
    first: branch('r0', 'a', 'b', .62), second: branch('r1', 'c', 'd', .58),
  }
  const transpose = axis === 'y'
  const rect = { width: transpose ? 800 : 1200, height: transpose ? 1200 : 800, left: 0, top: 0 }
  rect.right = rect.width
  rect.bottom = rect.height
  const history = { scenes: {} }, resizeTrees = new Map()
  const { treeFor, treeTopology, treeRects, sceneGridInfo } = runInNewContext([
    between('function validSplitTree(', 'function saveSplitTree('),
    between('const panelRect =', 'function gridContentBounds('),
    between('function sceneGridInfo(', 'function exposedVerticalRows('),
    '({ treeFor, treeTopology, treeRects, sceneGridInfo })',
  ].join('\n'), { resizeTrees, readSplitTrees: () => structuredClone(history) })
  const rects = treeRects(tree, rect, { x: 6, y: 6 })
  let reads = 0
  const panels = [...rects].map(([id, box], i) => {
    const [col,row,w,h] = [i%2 ? 4 : 1, i<2 ? 1 : 3, i%2 ? 2 : 3, 2]
    const coords = transpose ? { col: row, row: col, w: h, h: w } : { col, row, w, h }
    return { __meta: { sceneId: 'example' }, dataset: { panelId: id, ...coords },
      getBoundingClientRect() { reads++; return box } }
  })
  const grid = { clientWidth: rect.width, clientHeight: rect.height, querySelectorAll: () => panels,
    style: { getPropertyValue: name => (name === '--cols') !== transpose ? '5' : '4' } }
  const info = () => sceneGridInfo(grid)
  const saved = history.scenes.example = { tree, topology: treeTopology(tree), geometry: info().geometry }
  const initial = treeFor(info())
  const resized = () => { grid.clientWidth -= 80; grid.clientHeight -= 50; return treeFor(info()) }
  return { initial, saved, resized, history, panels, reads: () => reads }
}

for (const axis of ['x', 'y']) test('resizing preserves independent sibling '+axis+' ratios with the same grid boundary', () => {
  const f = fixture(axis)
  const state = f.resized()
  assert.deepEqual([state.tree.first.ratio, state.tree.second.ratio], [.62, .58])
  assert.equal(f.reads(), 0)
})

test('resizing an uneven split keeps the saved hierarchy instead of electing another root', () => {
  const f = fixture('x', .7)
  assert.equal(f.resized().topology, f.saved.topology)
})

test('changed rows still rebuild and keep the two unchanged column splits separate', () => {
  const f = fixture()
  for (const [i,panel] of f.panels.entries()) {
    panel.dataset.h = i < 2 ? 1 : 3
    if (i >= 2) panel.dataset.row = 2
  }
  const { tree } = f.resized()
  assert.equal(tree.boundary, 1)
  assert.deepEqual([tree.first.ratio, tree.second.ratio], [.62, .58])
  assert.ok(f.reads() > 0)
})

test('a reset or invalid saved tree still remeasures the live grid', () => {
  for (const cleared of [null, { topology: 'invalid' }, { configurationGeometryUpdated: true }]) {
    const f = fixture()
    f.history.scenes.example = cleared
    f.resized()
    assert.ok(f.reads() > 0)
  }
})
