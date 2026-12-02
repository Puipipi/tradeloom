const { readFileSync, renameSync, rmSync, writeFileSync } = require('node:fs')
const { randomUUID } = require('node:crypto')

const paletteKeys = Object.freeze([
  'canvas', 'panel', 'header', 'border', 'text', 'muted', 'accent', 'accentStrong', 'accentSoft',
  'teal', 'buttonInk', 'danger', 'dangerBackground', 'dangerBorder',
  'warning', 'warningBackground', 'warningBorder', 'success', 'successBackground',
])

// Stage 6.17 Workbench UI metrics from the DSH business shell.
const bodySize = 14
const metrics = Object.freeze({
  'top-row-height': 48, 'nav-height': 38, 'model-control': 31, 'scene-tab-height': 28,
  'dock-tab-height': 28, 'control-height': 28, 'toolbar-height': 30, 'icon-size': 15, 'corner-radius': 8,
})

function panelThemeVariables(theme) {
  if (!theme || Object.keys(theme).sort().join(',') !== 'colorScheme,palette,scale'
      || !['light', 'dark'].includes(theme.colorScheme) || ![0.9, 1, 1.1].includes(theme.scale)
      || !theme.palette || Object.keys(theme.palette).length !== paletteKeys.length
      || !paletteKeys.every(key => Object.hasOwn(theme.palette, key)
        && typeof theme.palette[key] === 'string' && /^#[0-9a-f]{6}$/i.test(theme.palette[key]))) return null

  const fontSize = Math.round(bodySize * theme.scale)
  const scale = fontSize / bodySize
  const variables = Object.fromEntries(paletteKeys.map(key => ['--wb-theme-' + key, theme.palette[key]]))
  Object.assign(variables, {
    '--wb-font-family': '"Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif',
    '--wb-font-body': fontSize + 'px',
    '--wb-font-compact': (fontSize - 2) + 'px',
    '--wb-line-height': '1.45',
    '--wb-ui-scale': String(scale),
  })
  for (const [key, value] of Object.entries(metrics)) variables['--wb-' + key] = Math.round(value * scale) + 'px'
  return variables
}

const isThemePreference = value => ['light', 'dark', 'system'].includes(value)
const uiKeys = [
  'fontFamily', 'fontBody', 'fontCompact', 'lineHeight', 'topRowHeight', 'navHeight',
  'modelControl', 'sceneTabHeight', 'dockTabHeight', 'controlHeight', 'toolbarHeight', 'iconSize', 'cornerRadius',
]
const exactKeys = (value, keys) => value && typeof value === 'object' && !Array.isArray(value)
  && Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key))
const validPalette = value => exactKeys(value, paletteKeys)
  && paletteKeys.every(key => typeof value[key] === 'string' && /^#[0-9a-f]{6}$/i.test(value[key]))

function createAccountThemeStore(filename) {
  return {
    read() {
      if (filename) {
        try {
          const record = JSON.parse(readFileSync(filename, 'utf8'))
          if (exactKeys(record, ['preference', 'pending']) && [record.preference, record.pending].every(
            value => value === null || isThemePreference(value),
          )) return record
        } catch { /* A missing or invalid UI preference has no effect on startup. */ }
      }
      return { preference: null, pending: null }
    },
    write(record) {
      if (!filename) return
      const temporary = `${filename}.${randomUUID()}.tmp`
      try {
        writeFileSync(temporary, JSON.stringify(record), { flag: 'wx', mode: 0o600 })
        renameSync(temporary, filename)
      } finally { rmSync(temporary, { force: true }) }
    },
  }
}

function validAccountSnapshot(value) {
  return exactKeys(value, ['preference', 'colorScheme', 'palette', 'palettes', 'ui'])
    && isThemePreference(value.preference) && ['light', 'dark'].includes(value.colorScheme)
    && (value.preference === 'system' || value.preference === value.colorScheme)
    && validPalette(value.palette) && exactKeys(value.palettes, ['light', 'dark'])
    && validPalette(value.palettes.light) && validPalette(value.palettes.dark)
    && exactKeys(value.ui, uiKeys) && uiKeys.every(key => {
      const token = value.ui[key]
      return key === 'fontFamily' ? typeof token === 'string' && token.length > 0 && token.length <= 128
        : Number.isFinite(token) && token > 0 && token <= 512
    })
}

function createAccountThemeSession({ generation, send, publish, timeout = 5000 }) {
  let sequence = 0, pending, ready = false
  function finish(ok) {
    if (!pending) return
    clearTimeout(pending.timer)
    pending.resolve(ok)
  }
  return {
    needsReattach: () => pending?.expired === true,
    snapshot(value) {
      if (!validAccountSnapshot(value)) throw new Error('Invalid Account theme snapshot')
      ready = true
      if (pending) pending.snapshot = value
      else publish(value)
      return true
    },
    setPreference(preference) {
      if (!ready || pending || !isThemePreference(preference)) return false
      const request = { generation, requestId: ++sequence }
      const { promise, resolve } = Promise.withResolvers()
      pending = { request, preference, resolve, timer: setTimeout(() => {
        // The guest publishes before acknowledging. Keep that late publication
        // fenced until its result arrives or the guest is destroyed.
        pending.expired = true
        finish(false)
      }, timeout) }
      try { send(preference, request) }
      catch { finish(false); pending = undefined }
      return promise
    },
    complete(request, ok) {
      if (!pending || !exactKeys(request, ['generation', 'requestId']) || typeof ok !== 'boolean'
          || request.generation !== generation || request.requestId !== pending.request.requestId) return false
      const result = !pending.expired && ok && pending.snapshot?.preference === pending.preference
      if (result) publish(pending.snapshot, pending.preference)
      finish(result)
      pending = undefined
      return result
    },
    close() {
      finish(false)
      pending = undefined
      ready = false
    },
  }
}

module.exports = {
  paletteKeys, panelThemeVariables, exactKeys, isThemePreference, createAccountThemeSession, createAccountThemeStore,
}
