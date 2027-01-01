'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const { startupPresentation } = require('../startup-presentation.cjs')

const flag = '--tradeloom-cua-secondary-inactive=2070,90'
const setup = [940, 710, 450, 500]
const placed = { x: 2090, y: 8, width: 940, height: 664 }

function environment(pinServer = true) {
  const display = { id: 2, scaleFactor: 1.5, rotation: 0, workArea: { x: 1920, y: 0, width: 1280, height: 680 } }
  const screen = {
    screenToDipPoint: ({ x, y }) => ({ x: 1920 + (x - 1920) / 1.5, y: y / 1.5 }),
    getDisplayNearestPoint: () => display,
    getPrimaryDisplay: () => ({ id: 1 }),
  }
  const app = startupPresentation([flag], () => screen, { pinServer })
  const calls = []
  const win = {
    rect: { x: 0, y: 0, width: 940, height: 710 },
    visible: false,
    isDestroyed: () => false,
    isVisible: () => win.visible,
    getMinimumSize: () => [450, 500],
    getBounds: () => ({ ...win.rect }),
    setBounds(rect) { calls.push('bounds'); win.rect = { ...rect } },
    showInactive() { calls.push('inactive'); win.visible = true },
    show() { calls.push('show'); win.visible = true },
    focus() { calls.push('focus') },
  }
  return { app, display, screen, win, calls }
}

test('ordinary Server startup and interactive Local Owner retain their normal focus policy', () => {
  assert.equal(startupPresentation([], () => assert.fail('unexpected display query'), { pinServer: true }), null)
  const { app, win, calls } = environment(false)
  app.setInteractive(true)
  assert.deepEqual(app.options(...setup), {})
  app.show(win, true)
  assert.deepEqual(calls, ['show', 'focus'])
  app.setInteractive(false)
  assert.deepEqual(app.options(...setup), { x: 2090, y: 0, width: 940, height: 680 })
})

test('early splash focus cannot unpin the Server setup options or activate its window', () => {
  const { app, win, calls } = environment()
  app.options(...setup)
  app.setInteractive(true)
  assert.deepEqual(app.options(...setup), placed)
  app.show(win, true)
  assert.deepEqual(calls, ['bounds', 'inactive'])
  assert.deepEqual(win.rect, placed)
})

test('focus arriving between setup creation and first paint still uses inactive placement', () => {
  const { app, win, calls } = environment()
  win.rect = app.options(...setup)
  app.setInteractive(true)
  app.show(win, true)
  assert.deepEqual(calls, ['bounds', 'inactive'])
  assert.deepEqual(win.rect, placed)
})

test('Server rejects changed display geometry or mapping even when the display ID stays the same', () => {
  for (const change of [
    ({ display }) => { display.workArea.width-- },
    ({ display }) => { display.scaleFactor = 1.25 },
    ({ display }) => { display.rotation = 180 },
    ({ screen }) => { screen.screenToDipPoint = () => ({ x: 2021, y: 60 }) },
  ]) {
    const env = environment()
    env.app.options(...setup)
    change(env)
    assert.throws(() => env.app.show(env.win), /display changed/)
    assert.deepEqual(env.calls, [])
  }
})

test('Server allows one DIP of rounding only inside the selected work area', () => {
  for (const [offset, exactFit, allowed] of [[-1, false, true], [-2, false, false], [-1, true, false]]) {
    const { app, display, win, calls } = environment()
    if (exactFit) Object.assign(display.workArea, { width: 450, height: 500 })
    const apply = win.setBounds
    win.setBounds = rect => apply({ ...rect, x: rect.x + offset })
    if (allowed) {
      app.show(win)
      assert.deepEqual(win.rect, { ...placed, x: placed.x - 1 })
      assert.deepEqual(calls, ['bounds', 'inactive'])
    } else {
      assert.throws(() => app.show(win), /bounds not applied/)
      assert.deepEqual(calls, ['bounds'])
    }
  }
})

test('a monitor switch during setBounds stops Server before it can show', () => {
  const { app, display, win, calls } = environment()
  const apply = win.setBounds
  win.setBounds = rect => { apply(rect); display.id++ }
  assert.throws(() => app.show(win), /unavailable/)
  assert.deepEqual(calls, ['bounds'])
})

test('Server checks visibility and monitor identity again after showInactive', () => {
  for (const change of [
    ({ win }) => { win.visible = false },
    ({ display }) => { display.id++ },
    ({ win }) => { win.rect.x = 0 },
  ]) {
    const env = environment()
    const show = env.win.showInactive
    env.win.showInactive = () => { show(); change(env) }
    assert.throws(() => env.app.show(env.win), /not visible in work area/)
    assert.deepEqual(env.calls, ['bounds', 'inactive'])
  }
})

test('placement checks stay live for an already shown Server window', () => {
  const { app, display, win, calls } = environment()
  app.show(win)
  win.rect.x = display.workArea.x - 1
  assert.throws(() => app.show(win), /unavailable/)
  assert.equal(app.isPlaced(win), false)
  assert.deepEqual(calls, ['bounds', 'inactive'])
  win.rect = { ...placed, x: placed.x + 10 }
  assert.equal(app.isPlaced(win), true, 'a move wholly inside the secondary remains valid')
  display.workArea.height--
  assert.equal(app.isPlaced(win), false)
})

function scaledServer(scaleFactor, delta) {
  const { screen, display, win, calls } = environment()
  display.scaleFactor = scaleFactor
  display.workArea = { x: 1707, y: 0, width: 1536, height: 864 }
  screen.screenToDipPoint = () => ({ x: 2379, y: 400 })
  const app = startupPresentation(['--tradeloom-cua-secondary-inactive=3400,500'], () => screen, { pinServer: true })
  const apply = win.setBounds
  const requested = []
  win.setBounds = rect => {
    requested.push({ ...rect })
    apply(rect)
    for (const [key, value] of Object.entries(delta)) win.rect[key] += value
  }
  return { app, display, win, calls, requested }
}

for (const [label, target, observed, minimum] of [
  ['setup', { x: 2001, y: 74, width: 947, height: 716 }, { x: 2001, y: 74, width: 948, height: 718 }, [450, 500]],
  ['splash', { x: 2234, y: 335, width: 481, height: 194 }, { x: 2234, y: 335, width: 481, height: 196 }, [0, 0]],
]) {
  test('Server accepts the 125% ' + label + ' readback inside the pinned work area', () => {
    const { app, win, calls, requested } = scaledServer(1.25, {
      width: observed.width - target.width, height: observed.height - target.height,
    })
    win.getMinimumSize = () => minimum
    win.rect = { ...target }
    app.options(...setup)
    app.setInteractive(true)
    app.show(win, true)
    assert.deepEqual(requested, [target])
    assert.deepEqual(win.rect, observed)
    assert.deepEqual(calls, ['bounds', 'inactive'])
    assert.equal(app.isPlaced(win), true)
  })
}

test('fractional Server rounding applies to size only, up to two DIPs per dimension', () => {
  for (const delta of [{ width: 2 }, { height: -2 }, { width: -2, height: 2, x: 1, y: -1 }]) {
    const { app, win, calls } = scaledServer(1.25, delta)
    app.show(win)
    assert.deepEqual(calls, ['bounds', 'inactive'])
  }
  for (const delta of [{ x: 2 }, { y: -2 }, { width: -3 }, { height: 3 }]) {
    const { app, win, calls } = scaledServer(1.25, delta)
    assert.throws(() => app.show(win), /bounds not applied/)
    assert.deepEqual(calls, ['bounds'])
  }
})

test('integer and unknown scales keep the one-DIP Server size limit', () => {
  for (const factor of [1, 2, undefined, NaN, Infinity]) {
    const { app, win, calls } = scaledServer(factor, { height: 2 })
    assert.throws(() => app.show(win), /bounds not applied/)
    assert.deepEqual(calls, ['bounds'])
  }
})

test('two-DIP rounding cannot exceed the work area, violate the minimum or follow a scale change', () => {
  for (const delta of [{ width: 2 }, { height: 2 }, { width: -2 }, { height: -2 }]) {
    const { app, display, win, calls } = scaledServer(1.25, delta)
    display.workArea = { x: 2300, y: 100, width: 450, height: 500 }
    assert.throws(() => app.show(win), /bounds not applied/)
    assert.deepEqual(calls, ['bounds'])
  }
  const { app, display, win, calls } = scaledServer(1.25, { height: 2 })
  app.options(...setup)
  display.scaleFactor = 1.5
  assert.throws(() => app.show(win), /display changed/)
  assert.deepEqual(calls, [])
})
