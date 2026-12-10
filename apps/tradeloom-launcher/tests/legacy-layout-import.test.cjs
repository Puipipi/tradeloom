const { test } = require('node:test')
const assert = require('node:assert/strict')
const Module = require('node:module')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const vm = require('node:vm')
const { EventEmitter } = require('node:events')

function loadImporter(spawn) {
  const originalLoad = Module._load
  Module._load = function (request, parent, isMain) {
    if (request === 'electron') return { app: {} }
    if (request === 'node:child_process' && spawn) return { spawn }
    return originalLoad.call(this, request, parent, isMain)
  }
  const file = require.resolve('../enterprise-dsh/legacy-layout-import.cjs')
  delete require.cache[file]
  try { return require(file) }
  finally { Module._load = originalLoad }
}

function loadReader() {
  const originalLoad = Module._load
  Module._load = function (request, parent, isMain) {
    if (request === 'electron') return { app: {}, session: {}, BrowserWindow: class {} }
    return originalLoad.call(this, request, parent, isMain)
  }
  const file = require.resolve('../enterprise-dsh/legacy-layout-reader.cjs')
  delete require.cache[file]
  try { return require(file) }
  finally { Module._load = originalLoad }
}

function extractFunction(source, name) {
  const marker = 'function ' + name + '('
  const start = source.indexOf(marker)
  assert.notEqual(start, -1, 'missing staged function ' + name)
  const opening = source.indexOf('{', start + marker.length)
  let depth = 0
  for (let index = opening; index < source.length; index++) {
    if (source[index] === '{') depth++
    else if (source[index] === '}' && --depth === 0) return source.slice(start, index + 1)
  }
  assert.fail('unterminated staged function ' + name)
}

function storageFrom(entries = []) {
  const map = new Map(entries)
  return {
    getItem: key => map.has(key) ? map.get(key) : null,
    setItem: (key, value) => map.set(key, String(value)),
    removeItem: key => map.delete(key),
    snapshot: () => [...map],
  }
}

test('portable Stage 6.17 launcher.json resolves its contained local-appdata without requiring ports', t => {
  const { legacyLayoutAvailable, resolveLegacyLayoutLocalAppData } = loadImporter()
  const packageRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'tl-layout-portable-test-'))
  t.after(() => fs.rmSync(packageRoot, { recursive: true, force: true }))

  const programDirectory = path.join(packageRoot, 'program')
  const dataRoot = path.join(packageRoot, 'profile-data-f630-s6-20261122-17')
  const localAppData = path.join(dataRoot, 'local-appdata')
  const levelDb = path.join(localAppData, 'TradeLoom', 'desktop', 'user-data', 'Local Storage', 'leveldb')
  fs.mkdirSync(programDirectory)
  fs.mkdirSync(levelDb, { recursive: true })
  const launcherConfigPath = path.join(programDirectory, 'launcher.json')
  fs.writeFileSync(launcherConfigPath, JSON.stringify({
    schemaVersion: 2,
    dataDirectory: '..\\profile-data-f630-s6-20261122-17',
    hostPort: 0,
    djangoPort: 'offline-backup',
    postgresPort: -1,
    archivedNote: 'non-semantic metadata',
  }))
  fs.writeFileSync(path.join(levelDb, 'CURRENT'), 'MANIFEST-1\n')
  fs.writeFileSync(path.join(levelDb, 'MANIFEST-1'), 'synthetic only\n')

  assert.equal(resolveLegacyLayoutLocalAppData(launcherConfigPath), localAppData)
  assert.equal(legacyLayoutAvailable(localAppData), true)
  assert.equal(resolveLegacyLayoutLocalAppData(path.join(packageRoot, 'launcher.json')), null)

  fs.writeFileSync(launcherConfigPath, JSON.stringify({
    schemaVersion: 2,
    dataDirectory: '..\\..\\outside',
    extra: true,
  }))
  assert.equal(resolveLegacyLayoutLocalAppData(launcherConfigPath), null)
})

test('legacy layout validation follows renderer scene IDs and per-scene dimensions', () => {
  const { compactPayload, currentScenes } = loadReader()
  const scenes = currentScenes()
  const center = scenes.get('center')
  assert.ok(center.panels.has('preview'))
  assert.ok(center.panels.has('center-chat'))
  assert.equal(center.panels.has('business-main'), false)
  assert.equal(center.cols, 4)
  assert.equal(center.rows, 4)
  const profile = scenes.get('user-profile')
  assert.ok(profile?.panels.size > 0)
  const hostCatalog = JSON.parse(fs.readFileSync(path.join(__dirname, '../enterprise-dsh/../../../packages/tradeloom-shell/scenes.json'), 'utf8'))
  const hostProfile = hostCatalog.scenes.find(scene => scene.id === 'user-profile')
  const nonOptionalProfilePanel = hostProfile.panels.find(panel => !panel.optional).id
  const optionalProfilePanel = hostProfile.panels.find(panel => panel.optional).id
  assert.ok(profile.panels.has(nonOptionalProfilePanel))
  assert.equal(profile.panels.has(optionalProfilePanel), false)

  const closed = compactPayload(
    JSON.stringify({ center: ['preview', 'center-chat', 'business-main'],
      'user-profile': [nonOptionalProfilePanel, optionalProfilePanel, 'host-only-profile-panel'] }),
    null, null, null, null, scenes)
  assert.deepEqual(closed['uiClosedPanels:v1'].center, ['preview', 'center-chat'])
  assert.deepEqual(closed['uiClosedPanels:v1']['user-profile'], [nonOptionalProfilePanel])

  const weights = compactPayload(null, JSON.stringify({ version: 1, scenes: {
    center: { columns: [25, 25, 25, 25], rows: [25, 25, 25, 25] },
    'user-profile': { columns: [25, 25, 25, 25], rows: [25, 25, 25, 25] },
  } }), null, null, null, scenes)
  assert.deepEqual(weights['uiGridTrackWeights:v1'].scenes.center,
    { columns: [25, 25, 25, 25], rows: [25, 25, 25, 25] })
  assert.deepEqual(weights['uiGridTrackWeights:v1'].scenes['user-profile'],
    { columns: [25, 25, 25, 25], rows: [25, 25, 25, 25] })
  const invalidWeights = compactPayload(null, JSON.stringify({ version: 1, scenes: {
    center: { columns: [20, 20, 20, 20, 20], rows: [25, 25, 25, 25] },
  } }), null, null, null, scenes)
  assert.equal(invalidWeights['uiGridTrackWeights:v1'].scenes.center, undefined)
})

test('legacy import carries validated split, presets and active tabs through staged merge and reload readback', async t => {
  const { compactPayload } = loadReader()
  const stageRenderer = require('../enterprise-dsh/stage-renderer.cjs').stageRenderer
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'tl-layout-merge-test-'))
  t.after(() => fs.rmSync(temp, { recursive: true, force: true }))

  const splitTree = { kind: 'split', axis: 'x', boundary: 0, ratio: 0.5, path: 'root',
    first: { kind: 'leaf', id: 'main' }, second: { kind: 'leaf', id: 'files' } }
  const geometry = [
    { id: 'main', col: 1, row: 1, w: 1, h: 1, ignored: 'must be dropped' },
    { id: 'files', col: 2, row: 1, w: 1, h: 1, ignored: 'must be dropped' },
  ]
  const groups = [
    { slot: 'main', tabs: ['main'], active: 'main', ignored: 'must be dropped' },
    { slot: 'files', tabs: ['files'], active: 'files' },
  ]
  const projectionGroups = [
    { slot: 'left', tabs: ['left'], active: 'left' },
    { slot: 'right', tabs: ['right'], active: 'right' },
  ]
  const projectionGeometry = [
    { id: 'left', col: 1, row: 1, w: 1, h: 1 },
    { id: 'right', col: 2, row: 1, w: 1, h: 1 },
  ]
  const scenes = new Map([
    ['overview', { panels: new Set(['main', 'files']), cols: 2, rows: 1 }],
    ['preserve', { panels: new Set(['left', 'right']), cols: 2, rows: 1 }],
    ['malformed', { panels: new Set(['one', 'two']), cols: 2, rows: 1 }],
    ['projection', { panels: new Set(['left', 'right']), cols: 2, rows: 1 }],
  ])
  const tracks = { version: 1, scenes: { overview: { columns: [50, 50], rows: [100] } } }
  const splitStore = { version: 2, scenes: {
    overview: { tree: splitTree, topology: 'x0[p:main|p:files]', geometry, configurationGeometryUpdated: true },
    projection: { fromPreset: true, tree: null, topology: null, configurationGeometryUpdated: false,
      projection: { kind: 'leaf', id: 'left' }, geometry: projectionGeometry },
    unauthorized: { tree: splitTree, topology: 'x0[p:main|p:files]', geometry },
  } }
  const preset = { geometry, tracks: { columns: [50, 50], rows: [100] }, closedPanelIds: [], tree: splitTree,
    groups, projection: splitTree, ignored: 'must be dropped' }
  const rawPayload = compactPayload(JSON.stringify({ overview: ['files'], projection: ['right'] }), JSON.stringify(tracks),
    JSON.stringify(splitStore), JSON.stringify({ overview: preset, preserve: preset, malformed: { ...preset, groups: [{ slot: 'ghost', tabs: ['ghost'], active: 'ghost' }] } }),
    JSON.stringify({ overview: groups, projection: projectionGroups, malformed: [{ slot: 'ghost', tabs: ['ghost'], active: 'ghost' }] }), scenes)
  assert.deepEqual(Object.keys(rawPayload).sort(), [
    'uiClosedPanels:v1', 'uiGridTrackWeights:v1', 'uiPanelSplitTree:v2', 'uiSceneLayoutPresets:v1', 'uiScenePanelTabs:v1',
  ].sort())
  assert.deepEqual(rawPayload['uiPanelSplitTree:v2'].scenes.overview.geometry, [
    { id: 'main', col: 1, row: 1, w: 1, h: 1 }, { id: 'files', col: 2, row: 1, w: 1, h: 1 },
  ])
  assert.equal(rawPayload['uiSceneLayoutPresets:v1'].malformed, undefined)
  assert.equal(rawPayload['uiPanelSplitTree:v2'].scenes.unauthorized, undefined)
  assert.equal(rawPayload['uiPanelSplitTree:v2'].scenes.projection.fromPreset, true)
  assert.equal(rawPayload['uiPanelSplitTree:v2'].scenes.overview.configurationGeometryUpdated, true)
  assert.equal(rawPayload['uiPanelSplitTree:v2'].scenes.projection.configurationGeometryUpdated, undefined)
  assert.deepEqual(rawPayload['uiPanelSplitTree:v2'].scenes.projection.projection, { kind: 'leaf', id: 'left' })
  assert.equal(rawPayload['uiScenePanelTabs:v1'].unauthorized, undefined)

  const packageRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'tl-layout-import-source-'))
  t.after(() => fs.rmSync(packageRoot, { recursive: true, force: true }))
  const program = path.join(packageRoot, 'program')
  const localAppData = path.join(packageRoot, 'data', 'local-appdata')
  const leveldb = path.join(localAppData, 'TradeLoom', 'desktop', 'user-data', 'Local Storage', 'leveldb')
  fs.mkdirSync(program, { recursive: true })
  fs.mkdirSync(leveldb, { recursive: true })
  fs.writeFileSync(path.join(leveldb, 'CURRENT'), 'MANIFEST-1\n')
  fs.writeFileSync(path.join(leveldb, 'MANIFEST-1'), 'synthetic only\n')
  let nextPayload = rawPayload
  const spawn = (_exe, args) => {
    const rootArg = args.find(arg => arg.startsWith('--tradeloom-legacy-layout-root='))
    const root = rootArg.slice('--tradeloom-legacy-layout-root='.length)
    const child = new EventEmitter()
    child.kill = () => true
    setImmediate(() => {
      fs.writeFileSync(path.join(root, 'result.json'), JSON.stringify(nextPayload), { flag: 'wx' })
      child.emit('close', 0, null)
    })
    return child
  }
  const importer = loadImporter(spawn)
  const result = await importer.readLegacyLayout(process.execPath, localAppData)
  assert.equal(result.ok, true)

  const currentPresets = { preserve: { sentinel: 'destination preset remains' } }
  const local = storageFrom([
    ['uiClosedPanels:v1', JSON.stringify({ 'existing-scene': ['kept'] })],
    ['uiGridTrackWeights:v1', JSON.stringify({ version: 1, scenes: { 'existing-scene': { columns: [100], rows: [100] } } })],
    ['uiSceneLayoutPresets:v1', JSON.stringify(currentPresets)],
    ['uiScenePanelTabs:v1', JSON.stringify({ 'existing-scene': groups })],
  ])

  const staged = path.join(temp, 'staged')
  stageRenderer(staged)
  const renderer = fs.readFileSync(path.join(staged, 'replica-ui', 'renderer.js'), 'utf8')
  const interactions = fs.readFileSync(path.join(staged, 'replica-ui', 'panel-interactions.js'), 'utf8')
  const tabsSource = fs.readFileSync(path.join(staged, 'replica-ui', 'panel-tabs.js'), 'utf8')
  const entry = fs.readFileSync(path.join(staged, 'source-entry.html'), 'utf8')
  assert.ok(entry.indexOf('replica-ui/panel-tabs.js') < entry.indexOf('replica-ui/renderer.js'))
  assert.ok(entry.indexOf('replica-ui/renderer.js') < entry.indexOf('replica-ui/panel-interactions.js'))
  assert.match(renderer, /!merged\.closedScenes && !merged\.gridScenes && !merged\.splitScenes && !merged\.presetScenes && !merged\.tabScenes/)
  assert.match(renderer, /merged\.splitScenes \+ ' 个场景，预设 ' \+ merged\.presetScenes \+ ' 个场景，组件页签 ' \+ merged\.tabScenes/)
  assert.match(interactions, /sourcePanelLayoutValidation = Object\.freeze\(\{ validSplitTree, treeTopology, isValidLayoutPreset \}\)/)
  assert.equal((renderer.match(/function mergeLegacyLayout\(payload\)/g) || []).length, 1)
  const mergeSource = renderer.slice(renderer.lastIndexOf('function mergeLegacyLayout(payload)'), renderer.indexOf('\nfunction importLegacyLayout(fromLauncher = false)', renderer.lastIndexOf('function mergeLegacyLayout(payload)')))
  const norm = extractFunction(tabsSource, 'normalize')
  const visible = extractFunction(tabsSource, 'visible')
  const validationSource = [
    extractFunction(interactions, 'validPresetGeometry'), extractFunction(interactions, 'validSplitTree'),
    extractFunction(interactions, 'treeTopology'), extractFunction(interactions, 'isValidLayoutPreset'), norm, visible,
    'window.sourcePanelTabs = { normalize, visible }; window.sourcePanelLayoutValidation = { validSplitTree, treeTopology, isValidLayoutPreset };',
  ].join('\n')
  const context = vm.createContext({ data: { scenes: [
    { id: 'overview', cols: 2, rows: 1, panels: [{ id: 'main' }, { id: 'files' }] },
    { id: 'preserve', cols: 2, rows: 1, panels: [{ id: 'left' }, { id: 'right' }] },
    { id: 'projection', cols: 2, rows: 1, panels: [{ id: 'left' }, { id: 'right' }] },
  ] }, localStorage: local, window: {} })
  vm.runInContext(validationSource, context)
  vm.runInContext(mergeSource + '\nthis.mergeLegacyLayout = mergeLegacyLayout;', context)
  context.payload = result.value
  const merged = vm.runInContext('mergeLegacyLayout(payload)', context)
  assert.equal(merged.ok, true)
  assert.equal(merged.closedScenes, 2)
  assert.equal(merged.gridScenes, 1)
  assert.equal(merged.splitScenes, 2)
  assert.equal(merged.presetScenes, 1)
  assert.equal(merged.tabScenes, 2)

  const afterReload = storageFrom(local.snapshot())
  assert.deepEqual(JSON.parse(afterReload.getItem('uiClosedPanels:v1')),
    { 'existing-scene': ['kept'], overview: ['files'], projection: ['right'] })
  assert.deepEqual(JSON.parse(afterReload.getItem('uiPanelSplitTree:v2')).scenes.overview.geometry,
    [{ id: 'main', col: 1, row: 1, w: 1, h: 1 }, { id: 'files', col: 2, row: 1, w: 1, h: 1 }])
  assert.deepEqual(JSON.parse(afterReload.getItem('uiPanelSplitTree:v2')).scenes.projection,
    { tree: null, topology: null, geometry: projectionGeometry, fromPreset: true, projection: { kind: 'leaf', id: 'left' } })
  assert.equal(JSON.parse(afterReload.getItem('uiPanelSplitTree:v2')).scenes.overview.configurationGeometryUpdated, true)
  assert.deepEqual(JSON.parse(afterReload.getItem('uiScenePanelTabs:v1')).overview, groups.map(({ slot, tabs, active }) => ({ slot, tabs, active })))
  assert.deepEqual(JSON.parse(afterReload.getItem('uiSceneLayoutPresets:v1')).preserve, currentPresets.preserve)

  const falseySplitStorage = storageFrom([['uiPanelSplitTree:v2', JSON.stringify({ version: 2, scenes: { overview: null } })]])
  context.localStorage = falseySplitStorage
  const falseyCollision = vm.runInContext('mergeLegacyLayout(payload)', context)
  assert.equal(falseyCollision.ok, true)
  assert.equal(falseyCollision.splitScenes, 1)
  assert.equal(JSON.parse(falseySplitStorage.getItem('uiPanelSplitTree:v2')).scenes.overview, null)

  const rollbackBase = storageFrom([
    ['uiClosedPanels:v1', JSON.stringify({ 'existing-scene': ['kept'] })],
    ['uiGridTrackWeights:v1', JSON.stringify({ version: 1, scenes: { 'existing-scene': { columns: [100], rows: [100] } } })],
    ['uiSceneLayoutPresets:v1', JSON.stringify(currentPresets)],
    ['uiScenePanelTabs:v1', JSON.stringify({ 'existing-scene': groups })],
  ])
  const rollbackValues = new Map(rollbackBase.snapshot())
  let failOnce = true
  const rollbackStorage = {
    getItem: key => rollbackValues.has(key) ? rollbackValues.get(key) : null,
    setItem: (key, value) => {
      rollbackValues.set(key, String(value))
      if (key === 'uiPanelSplitTree:v2' && failOnce) { failOnce = false; throw new Error('synthetic quota failure') }
    },
    removeItem: key => rollbackValues.delete(key),
  }
  context.localStorage = rollbackStorage
  const rollback = vm.runInContext('mergeLegacyLayout(payload)', context)
  assert.equal(rollback.ok, false)
  assert.equal(rollback.reason, 'storage')
  assert.deepEqual([...rollbackValues], [...rollbackBase.snapshot()])

  nextPayload = { ...rawPayload, unapproved: true }
  const rejectedShape = await loadImporter(spawn).readLegacyLayout(process.execPath, localAppData)
  assert.deepEqual(rejectedShape, { ok: false, reason: 'reader_failed' })
  nextPayload = {
    'uiClosedPanels:v1': {}, 'uiGridTrackWeights:v1': { version: 1, scenes: {} },
    'uiPanelSplitTree:v2': { version: 2, scenes: {} },
    'uiSceneLayoutPresets:v1': { padded: 'x'.repeat(1024 * 1024 + 1) }, 'uiScenePanelTabs:v1': {},
  }
  const rejectedSize = await loadImporter(spawn).readLegacyLayout(process.execPath, localAppData)
  assert.deepEqual(rejectedSize, { ok: false, reason: 'reader_failed' })
  nextPayload = { 'uiClosedPanels:v1': {}, 'uiGridTrackWeights:v1': { version: 1, scenes: {} } }
  const twoKeyCompatibility = await loadImporter(spawn).readLegacyLayout(process.execPath, localAppData)
  assert.equal(twoKeyCompatibility.ok, true)
  context.payload = twoKeyCompatibility.value
  assert.equal(vm.runInContext('mergeLegacyLayout(payload).ok', context), true)
})
