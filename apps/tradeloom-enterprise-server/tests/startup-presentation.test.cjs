'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const { startupPresentation } = require('../startup-presentation.cjs')

const flag = '--tradeloom-cua-secondary-inactive=-1880,40'

function environment() {
  const secondary = { id: 2, workArea: { x: -960, y: 0, width: 960, height: 800 } }
  const screen = {
    screenToDipPoint: point => ({ x: point.x / 2, y: point.y / 2 }),
    getDisplayNearestPoint: () => secondary,
    getPrimaryDisplay: () => ({ id: 1 }),
  }
  return { secondary, app: startupPresentation([flag], () => screen) }
}

test('manual startup does not expose or resolve a secondary surface', () => {
  assert.equal(startupPresentation([], () => assert.fail('manual startup must not query displays')), null)
})

test('cooperative secondary surface stays placed and inactive during app interaction', () => {
  const { app } = environment()
  const calls = []
  const win = {
    isVisible: () => false,
    getBounds: () => ({ width: 650, height: 720 }),
    getMinimumSize: () => [0, 0],
    setBounds: bounds => calls.push(['bounds', bounds.x, bounds.y]),
    showInactive: () => calls.push(['inactive']),
    show: () => calls.push(['show']),
    focus: () => calls.push(['focus']),
  }

  assert.deepEqual(app.secondarySurface.options(650, 720), { x: -805, y: 40, width: 650, height: 720 })
  app.setInteractive(true)
  assert.deepEqual(app.options(650, 720), {}, 'the existing interactive option behavior remains unchanged')
  assert.deepEqual(app.secondarySurface.options(650, 720), { x: -805, y: 40, width: 650, height: 720 })
  app.show(win, true)
  app.secondarySurface.show(win)
  assert.deepEqual(calls, [
    ['show'], ['focus'], ['bounds', -805, 40], ['inactive'],
  ])
})

test('a secondary workbench leaves room for window edges at 125% scaling', () => {
  const secondary = { id: 2, workArea: { x: -1536, y: 0, width: 1536, height: 864 } }
  const app = startupPresentation(['--tradeloom-cua-secondary-inactive=-600,400'], () => ({
    screenToDipPoint: ({x, y}) => ({x: x / 1.25, y: y / 1.25}),
    getPrimaryDisplay: () => ({id: 1}),
    getDisplayNearestPoint: () => secondary,
  }))
  const area = app.secondarySurface.options(1440, 920, 900, 620)
  assert.deepEqual(area, { x: -1488, y: 8, width: 1440, height: 848 })
  secondary.workArea = { x: -960, y: 0, width: 900, height: 620 }
  assert.deepEqual(app.secondarySurface.options(1440, 920, 900, 620), secondary.workArea)
})

test('node editor uses absolute canvas DIP coordinates without recentering the secondary display', () => {
  const { app } = environment()
  const calls = []
  const win = {
    isVisible: () => false, getMinimumSize: () => [280, 220],
    setBounds: rect => calls.push(rect), showInactive: () => calls.push('inactive'),
    show: () => assert.fail('must not activate'), focus: () => assert.fail('must not focus'),
  }
  const preferred = { x: -870, y: 212, width: 370, height: 270 }
  app.setInteractive(true)
  app.secondarySurface.showWithin(win, preferred)
  assert.deepEqual(calls, [preferred, 'inactive'])
  assert.deepEqual(app.secondarySurface.options(370, 270), { x: -665, y: 265, width: 370, height: 270 })
  app.secondarySurface.showWithin(win, { ...preferred, x: -1920, y: 780 })
  assert.deepEqual(calls.slice(-2), [{ ...preferred, x: -952, y: 522 }, 'inactive'])
  app.secondarySurface.showWithin(win, { ...preferred, x: 3000, y: -90, width: 1600, height: 1800 })
  assert.deepEqual(calls.slice(-2), [{ x: -952, y: 8, width: 944, height: 784 }, 'inactive'])
})

test('node editor rejects invalid bounds and revalidates the pinned monitor before showing', () => {
  const { app, secondary } = environment()
  const calls = []
  const win = {
    isVisible: () => false, getMinimumSize: () => [280, 220],
    setBounds: rect => calls.push(rect), showInactive: () => calls.push('inactive'),
  }
  const b = { x: -850, y: 93, width: 370, height: 270 }
  app.secondarySurface.options(370, 270)
  for (const invalid of [null, {}, { ...b, width: -3 }, { ...b, height: 0 }, { ...b, y: NaN }, { ...b, x: Infinity }]) {
    assert.throws(() => app.secondarySurface.showWithin(win, invalid), /Invalid secondary window bounds/)
  }
  for (const id of [1, 3]) {
    secondary.id = id
    assert.throws(() => app.secondarySurface.showWithin(win, b), /unavailable/)
  }
  secondary.id = 2
  secondary.workArea.width = 279
  assert.throws(() => app.secondarySurface.showWithin(win, b), /unavailable/)
  assert.deepEqual(calls, [])
  secondary.workArea.width = 280
  secondary.workArea.height = 220
  app.secondarySurface.showWithin(win, b)
  assert.deepEqual(calls, [{ x: -960, y: 0, width: 280, height: 220 }, 'inactive'])
})
