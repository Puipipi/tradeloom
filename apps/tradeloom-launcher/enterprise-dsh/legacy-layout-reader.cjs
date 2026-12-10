const { app, session, BrowserWindow } = require('electron')
const fs = require('node:fs')
const path = require('node:path')

const pageURL = 'dsh-app://app/legacy-layout-import.html'
const closedKey = 'uiClosedPanels:v1'
const tracksKey = 'uiGridTrackWeights:v1'
const splitKey = 'uiPanelSplitTree:v2'
const presetsKey = 'uiSceneLayoutPresets:v1'
const tabsKey = 'uiScenePanelTabs:v1'
const maxRecordBytes = 1024 * 1024

function plainRecord(value) {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function parseRecord(raw) {
  if (raw === null) return {}
  if (typeof raw !== 'string' || Buffer.byteLength(raw, 'utf8') > maxRecordBytes) return null
  try {
    const value = JSON.parse(raw)
    return plainRecord(value) ? value : null
  } catch { return null }
}

function validGroups(value, ids) {
  if (!Array.isArray(value)) return false
  const slots = new Set(), tabs = new Set()
  for (const group of value) {
    if (!group || !ids.includes(group.slot) || slots.has(group.slot) || !Array.isArray(group.tabs)
        || !group.tabs.includes(group.active)) return false
    slots.add(group.slot)
    for (const id of group.tabs) {
      if (!ids.includes(id) || tabs.has(id)) return false
      tabs.add(id)
    }
  }
  return tabs.size === ids.length
}

function validTree(tree, ids) {
  const leaves = []
  const visit = (node, depth = 0) => {
    if (!node || typeof node !== 'object' || depth > 12) return false
    if (node.kind === 'leaf') {
      if (typeof node.id !== 'string') return false
      leaves.push(node.id)
      return true
    }
    if (node.kind !== 'split' || !['x', 'y'].includes(node.axis) || !Number.isFinite(node.ratio)
        || node.ratio < 0 || node.ratio > 1 || !Number.isSafeInteger(node.boundary)
        || typeof node.path !== 'string' || node.path.length > 256) return false
    return visit(node.first, depth + 1) && visit(node.second, depth + 1)
  }
  return visit(tree) && leaves.length === ids.length && new Set(leaves).size === leaves.length
    && JSON.stringify([...leaves].sort()) === JSON.stringify([...ids].sort())
}

function treeTopology(tree) {
  return tree.kind === 'leaf' ? `p:${tree.id}` : `${tree.axis}${tree.boundary}[${treeTopology(tree.first)}|${treeTopology(tree.second)}]`
}

function cleanTree(tree) {
  return tree.kind === 'leaf' ? { kind: 'leaf', id: tree.id } : {
    kind: 'split', axis: tree.axis, boundary: tree.boundary, ratio: tree.ratio, path: tree.path,
    first: cleanTree(tree.first), second: cleanTree(tree.second),
  }
}

function cleanGeometry(value) {
  return value.map(({ id, col, row, w, h }) => ({ id, col, row, w, h }))
}

function cleanGroups(value) {
  return value.map(group => ({ slot: group.slot, tabs: [...group.tabs], active: group.active }))
}

function validGeometry(value, scene) {
  return Array.isArray(value) && value.length === scene.panels.size
    && new Set(value.map(panel => panel?.id)).size === value.length
    && [...scene.panels].every(id => value.some(panel => panel?.id === id
      && ['col', 'row', 'w', 'h'].every(key => Number.isSafeInteger(panel[key]) && panel[key] > 0)
      && panel.col + panel.w - 1 <= scene.cols && panel.row + panel.h - 1 <= scene.rows))
}

function validPreset(value, scene) {
  const ids = [...scene.panels]
  if (!plainRecord(value) || !validGeometry(value.geometry, scene)
      || !validWeights(value.tracks?.columns, scene.cols) || !validWeights(value.tracks?.rows, scene.rows)
      || !Array.isArray(value.closedPanelIds) || new Set(value.closedPanelIds).size !== value.closedPanelIds.length
      || !value.closedPanelIds.every(id => ids.includes(id))
      || !(value.tree === null || validTree(value.tree, ids))) return false
  if (value.groups !== undefined && !validGroups(value.groups, ids)) return false
  const groups = value.groups ?? ids.map(id => ({ slot: id, tabs: [id], active: id }))
  const visible = new Set()
  for (const group of groups) {
    const tabs = group.tabs.filter(id => !value.closedPanelIds.includes(id))
    const active = tabs.includes(group.active) ? group.active : tabs[0]
    if (active) visible.add(group.slot)
  }
  return value.projection === undefined || validTree(value.projection, [...visible])
}

function visibleSlotsFor(sceneId, scene, closed, tabs) {
  const ids = [...scene.panels]
  const groups = validGroups(tabs?.[sceneId], ids) ? tabs[sceneId]
    : ids.map(id => ({ slot: id, tabs: [id], active: id }))
  const closedPanels = Array.isArray(closed?.[sceneId])
    ? closed[sceneId].filter(id => typeof id === 'string' && scene.panels.has(id)) : []
  const visible = new Set()
  for (const group of groups) {
    const available = group.tabs.filter(id => !closedPanels.includes(id))
    const active = available.includes(group.active) ? group.active : available[0]
    if (active) visible.add(group.slot)
  }
  return [...visible]
}

function validWeights(value, maximum) {
  return Array.isArray(value) && value.length > 0 && value.length <= maximum
    && value.every(weight => Number.isFinite(weight) && weight > 0 && weight <= 100)
}

function currentScenes() {
  const rendererManifestPath = [
    path.join(__dirname, 'renderer', 'replica-ui', 'scenes.json'),
    path.join(__dirname, '..', 'stage5-source06', 'asar', 'renderer', 'source-shell', 'replica-ui', 'scenes.json'),
  ].find(file => fs.existsSync(file))
  if (!rendererManifestPath) throw new Error('scene_manifest')
  const manifest = JSON.parse(fs.readFileSync(rendererManifestPath, 'utf8'))
  if (manifest?.version !== 1 || !Array.isArray(manifest.scenes)) throw new Error('scene_manifest')
  const scenes = new Map()
  for (const scene of manifest.scenes) {
    if (!scene || typeof scene.id !== 'string' || !/^[A-Za-z0-9_-]{1,80}$/u.test(scene.id)
        || !Number.isInteger(scene.cols) || scene.cols < 1
        || !Number.isInteger(scene.rows) || scene.rows < 1
        || !Array.isArray(scene.panels) || scenes.has(scene.id)) throw new Error('scene_manifest')
    const panels = new Set()
    for (const panel of scene.panels) {
      if (!panel || typeof panel.id !== 'string' || !/^[A-Za-z0-9_-]{1,80}$/u.test(panel.id)) throw new Error('scene_manifest')
      panels.add(panel.id)
    }
    scenes.set(scene.id, { panels, cols: scene.cols, rows: scene.rows })
  }
  // Personal staging adds only the non-optional user-profile panels from the host catalog.
  if (!scenes.has('user-profile')) {
    const hostManifestPath = [
      path.join(__dirname, 'scenes.json'),
      path.join(__dirname, '../../../packages/tradeloom-shell/scenes.json'),
    ].find(file => fs.existsSync(file))
    if (hostManifestPath) {
      const hostManifest = JSON.parse(fs.readFileSync(hostManifestPath, 'utf8'))
      const profile = Array.isArray(hostManifest?.scenes)
        ? hostManifest.scenes.find(scene => scene.id === 'user-profile') : null
      if (profile && Array.isArray(profile.panels)) {
        const panels = new Set(profile.panels.filter(panel => panel && !panel.optional
          && typeof panel.id === 'string' && /^[A-Za-z0-9_-]{1,80}$/u.test(panel.id)).map(panel => panel.id))
        scenes.set('user-profile', { panels, cols: 4, rows: 4 })
      }
    }
  }
  return scenes
}

function compactPayload(closedRaw, tracksRaw, splitRaw, presetsRaw, tabsRaw, scenes) {
  const closed = parseRecord(closedRaw)
  const tracks = parseRecord(tracksRaw)
  const splits = parseRecord(splitRaw)
  const presets = parseRecord(presetsRaw)
  const tabs = parseRecord(tabsRaw)
  const closedPanels = {}
  const gridScenes = {}
  const splitScenes = {}
  const layoutPresets = {}
  const panelTabs = {}
  if (closed) {
    for (const [sceneId, scene] of scenes) {
      const value = closed[sceneId]
      if (!Array.isArray(value)) continue
      const validPanels = [...new Set(value.filter(id => typeof id === 'string' && scene.panels.has(id)))]
      if (value.length === 0 || validPanels.length > 0) closedPanels[sceneId] = validPanels
    }
  }
  if (tracks?.version === 1 && plainRecord(tracks.scenes)) {
    for (const [sceneId, scene] of scenes) {
      const value = tracks.scenes[sceneId]
      if (!plainRecord(value)) continue
      if (validWeights(value.columns, scene.cols) && validWeights(value.rows, scene.rows)) {
        gridScenes[sceneId] = { columns: value.columns, rows: value.rows }
      }
    }
  }
  if (splits?.version === 2 && plainRecord(splits.scenes)) {
    for (const [sceneId, scene] of scenes) {
      const value = splits.scenes[sceneId]
      const ids = [...scene.panels]
      if (!plainRecord(value) || !validGeometry(value.geometry, scene)) continue
      const visible = visibleSlotsFor(sceneId, scene, closed, tabs)
      const fullTree = validTree(value.tree, ids) && value.topology === treeTopology(value.tree)
        && (value.projection === undefined || validTree(value.projection, visible))
      const presetProjection = value.fromPreset === true && value.tree === null && value.topology === null
        && (value.projection === undefined || validTree(value.projection, visible))
      if (!fullTree && !presetProjection) continue
      splitScenes[sceneId] = { tree: value.tree && cleanTree(value.tree), topology: value.topology,
        geometry: cleanGeometry(value.geometry), ...(value.fromPreset === true ? { fromPreset: true } : {}),
        ...(value.configurationGeometryUpdated === true ? { configurationGeometryUpdated: true } : {}),
        ...(value.projection ? { projection: cleanTree(value.projection) } : {}) }
    }
  }
  if (presets) {
    for (const [sceneId, scene] of scenes) {
      const value = presets[sceneId]
      if (!validPreset(value, scene)) continue
      const preset = { geometry: cleanGeometry(value.geometry),
        tracks: { columns: [...value.tracks.columns], rows: [...value.tracks.rows] },
        closedPanelIds: [...value.closedPanelIds], tree: value.tree && cleanTree(value.tree) }
      if (value.groups !== undefined) preset.groups = cleanGroups(value.groups)
      if (value.projection !== undefined) preset.projection = cleanTree(value.projection)
      layoutPresets[sceneId] = preset
    }
  }
  if (tabs) {
    for (const [sceneId, scene] of scenes) {
      const value = tabs[sceneId]
      if (validGroups(value, [...scene.panels])) panelTabs[sceneId] = cleanGroups(value)
    }
  }
  return {
    'uiClosedPanels:v1': closedPanels,
    'uiGridTrackWeights:v1': { version: 1, scenes: gridScenes },
    'uiPanelSplitTree:v2': { version: 2, scenes: splitScenes },
    'uiSceneLayoutPresets:v1': layoutPresets,
    'uiScenePanelTabs:v1': panelTabs,
  }
}

async function runLegacyLayoutReader({ profileDir, outputPath }) {
  let win
  try {
    const scenes = currentScenes()
    const ses = session.fromPath(path.resolve(profileDir))
    await ses.protocol.handle('dsh-app', async request => {
      if (request.url !== pageURL) return new Response('not found', { status: 404 })
      return new Response('<!doctype html><meta charset=utf-8><title>layout import</title>', { headers: { 'content-type': 'text/html; charset=utf-8' } })
    })
    win = new BrowserWindow({
      show: false,
      webPreferences: { session: ses, offscreen: true, sandbox: true, contextIsolation: true, nodeIntegration: false },
    })
    await win.loadURL(pageURL)
    const origin = await win.webContents.executeJavaScript('location.origin')
    if (origin !== 'dsh-app://app') throw new Error('origin')
    const raw = await win.webContents.executeJavaScript(
      '(() => ({ closed: localStorage.getItem("' + closedKey + '"), tracks: localStorage.getItem("' + tracksKey
        + '"), splits: localStorage.getItem("' + splitKey + '"), presets: localStorage.getItem("' + presetsKey
        + '"), tabs: localStorage.getItem("' + tabsKey + '") }))()')
    const result = compactPayload(raw.closed, raw.tracks, raw.splits, raw.presets, raw.tabs, scenes)
    fs.writeFileSync(outputPath, JSON.stringify(result), { flag: 'wx' })
    win.destroy()
    win = null
    app.exit(0)
  } catch {
    try { if (outputPath) fs.writeFileSync(outputPath, JSON.stringify({ error: 'read_failed' }), { flag: 'wx' }) } catch {}
    if (win && !win.isDestroyed()) win.destroy()
    app.exit(1)
  }
}

module.exports = { compactPayload, currentScenes, runLegacyLayoutReader }
