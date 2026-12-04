const { app, session, BrowserWindow } = require('electron')
const fs = require('node:fs')
const path = require('node:path')

const pageURL = 'dsh-app://app/legacy-layout-import.html'
const closedKey = 'uiClosedPanels:v1'
const tracksKey = 'uiGridTrackWeights:v1'

function plainRecord(value) {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function parseRecord(raw) {
  if (raw === null) return {}
  try {
    const value = JSON.parse(raw)
    return plainRecord(value) ? value : null
  } catch { return null }
}

function validWeights(value, maximum) {
  return Array.isArray(value) && value.length > 0 && value.length <= maximum
    && value.every(weight => Number.isFinite(weight) && weight > 0 && weight <= 100)
}

function currentScenes() {
  const manifest = JSON.parse(fs.readFileSync(path.join(__dirname, 'scenes.json'), 'utf8'))
  const grid = manifest?.grid
  if (manifest?.version !== 1 || !Array.isArray(manifest.scenes)
      || !Number.isInteger(grid?.cols) || grid.cols < 1
      || !Number.isInteger(grid?.rows) || grid.rows < 1) throw new Error('scene_manifest')
  const scenes = new Map()
  for (const scene of manifest.scenes) {
    if (!scene || typeof scene.id !== 'string' || !/^[A-Za-z0-9_-]{1,80}$/u.test(scene.id)
        || !Array.isArray(scene.panels) || scenes.has(scene.id)) throw new Error('scene_manifest')
    const panels = new Set()
    for (const panel of scene.panels) {
      if (!panel || typeof panel.id !== 'string' || !/^[A-Za-z0-9_-]{1,80}$/u.test(panel.id)) throw new Error('scene_manifest')
      panels.add(panel.id)
    }
    scenes.set(scene.id, { panels, cols: grid.cols, rows: grid.rows })
  }
  return scenes
}

function compactPayload(closedRaw, tracksRaw, scenes) {
  const closed = parseRecord(closedRaw)
  const tracks = parseRecord(tracksRaw)
  const closedPanels = {}
  const gridScenes = {}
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
  return {
    'uiClosedPanels:v1': closedPanels,
    'uiGridTrackWeights:v1': { version: 1, scenes: gridScenes },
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
      '(() => ({ closed: localStorage.getItem("' + closedKey + '"), tracks: localStorage.getItem("' + tracksKey + '") }))()')
    const result = compactPayload(raw.closed, raw.tracks, scenes)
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

module.exports = { runLegacyLayoutReader }
