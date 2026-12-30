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
      let written = false
      try {
        writeFileSync(temporary, JSON.stringify(record), { flag: 'wx', mode: 0o600 })
        written = true
        renameSync(temporary, filename)
      } catch (error) {
        // A successful rename already consumed the temporary path.
        // An exclusive-create collision did not give us ownership of that file.
        if (written || error.code !== 'EEXIST') rmSync(temporary, { force: true })
        throw error
      }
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

const desktopPanelStyle = `/* The desktop shell supplies scale and colors. Keep labels, fields and
   ordinary text on the same scale regardless of the embedded page. */
html[data-tradeloom-desktop] {
  --tl-body:var(--wb-font-body,14px);
  --tl-note:calc(var(--tl-body) - 1px);
  --tl-heading:calc(var(--tl-body) + 2px);
  --tl-line:var(--wb-theme-border,#d7dce4);
  --tl-surface:var(--wb-theme-panel,#fff);
  --tl-ink:var(--wb-theme-text,#20242b);
  --tl-accent:var(--wb-theme-accent,#4967d1);
  --tl-hover:color-mix(in srgb,var(--tl-accent) 10%,var(--tl-surface));
  --wb-font-xs:var(--tl-note);
  --wb-font-sm:var(--tl-note);
  --wb-font-lg:var(--tl-heading);
  --wb-font-heading:var(--tl-heading);
  --wb-font-display:calc(var(--tl-body) + 4px);
  font-family:var(--wb-font-family,"Segoe UI","Microsoft YaHei",sans-serif);
  font-size:var(--tl-body);
}
html[data-tradeloom-desktop] body {
  font-family:inherit;
  font-size:var(--tl-body);
  line-height:1.5;
}
html[data-tradeloom-desktop] body :is(h1,h2,h3,h4) {
  line-height:1.45; font-weight:650; letter-spacing:normal; overflow-wrap:anywhere;
}
html[data-tradeloom-desktop] body main.trade {font-size:var(--tl-body)}
html[data-tradeloom-desktop] body main.trade b {font-size:var(--tl-heading)}
html[data-tradeloom-desktop] body h1 {font-size:calc(var(--tl-body) + 4px)}
html[data-tradeloom-desktop] body :is(h2,.panel-heading h2,.journey nav b) {font-size:var(--tl-heading)}
html[data-tradeloom-desktop] body :is(h3,h4,.journey .jr-row b) {font-size:calc(var(--tl-body) + 1px)}
html[data-tradeloom-desktop] body :is(.journey nav a,.journey .jr-row,.entry-form label,.field label,.panel-heading p,
 .portal-content label,.entry-form-section label,form label,.record-switch a,fieldset legend,summary) {font-size:var(--tl-body)}
html[data-tradeloom-desktop] body :is(.field label,.entry-form label,form label,fieldset legend) {font-weight:500;line-height:1.5}
html[data-tradeloom-desktop] body :is(small,.helptext,.hint,.eyebrow,.muted,th,td,.table-wrap table) {font-size:var(--tl-note)}
html[data-tradeloom-desktop] body :is(button,input,textarea,select,.button) {font-family:inherit}
html[data-tradeloom-desktop] body :is(.entry-form,.field,form) :is(input:not([type=checkbox],[type=radio],[type=color],[type=range],[type=hidden]),textarea,select) {
  box-sizing:border-box;min-width:0;max-width:100%;min-height:calc(var(--tl-body) + 18px);
  font-size:var(--tl-body);font-weight:400;line-height:1.45;padding:5px 9px;
  background-color:var(--tl-surface);color:var(--tl-ink);border:1px solid var(--tl-line);border-radius:6px;
}
html[data-tradeloom-desktop] body :is(button.button,a.button,form button[type=submit],.entry-form button,.record-switch a,.journey .button,
  .panel-heading button:not([aria-label]),.entry-form-section button) {
  box-sizing:border-box;min-height:calc(var(--tl-body) + 16px);max-width:100%;
  padding:4px 11px;font-size:var(--tl-body);line-height:1.45;font-weight:500;
  color:var(--tl-ink);background-color:var(--tl-surface);border:1px solid var(--tl-line);border-radius:6px;text-decoration:none;
}
html[data-tradeloom-desktop] body :is(.button.primary,.entry-form button[type=submit],.journey .panel-heading .button) {
  background:var(--tl-hover);border-color:color-mix(in srgb,var(--tl-accent) 48%,var(--tl-line));color:var(--tl-ink)
}
html[data-tradeloom-desktop] body :is(.button,form button[type=submit],.record-switch a):not(:disabled):hover {
  background-color:var(--tl-hover);border-color:var(--tl-accent)
}
html[data-tradeloom-desktop] body form :is(input,select,textarea):focus-visible {
  outline:2px solid color-mix(in srgb,var(--tl-accent) 45%,transparent);outline-offset:1px;border-color:var(--tl-accent)
}
html[data-tradeloom-desktop] body .entry-form-section h2 {margin:0 0 12px;font-size:var(--tl-heading)}
html[data-tradeloom-desktop] body .entry-form {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(240px,100%),1fr));gap:12px}
html[data-tradeloom-desktop] body .entry-form label {display:flex;min-width:0;flex-direction:column;gap:5px}
html[data-tradeloom-desktop] body .entry-form :is(.entry-body,button[type=submit]) {grid-column:1/-1}
html[data-tradeloom-desktop] body .entry-form button[type=submit] {justify-self:start}
html[data-tradeloom-desktop] body .journey nav a {padding:12px 14px;line-height:1.5}
html[data-tradeloom-desktop] body :is(.journey nav a,.panel,.card) {border-color:var(--tl-line)}
html[data-tradeloom-desktop] body form input[type=file]::file-selector-button {
  font:inherit;padding:3px 9px;margin-right:8px;border:1px solid var(--tl-line);
  border-radius:5px;background:var(--tl-hover);color:var(--tl-ink);cursor:pointer
}
@media(max-width:540px){
 html[data-tradeloom-desktop] body .journey nav {grid-template-columns:minmax(0,1fr)}
 html[data-tradeloom-desktop] body .panel-heading {flex-wrap:wrap;gap:8px}
}
/* Preserve hierarchy and usable contrast on both fixed and system themes. */
html[data-tradeloom-desktop][data-color-scheme=light] {
  color-scheme:light;--tl-link:#264fa8;--tl-secondary:#52637a;--tl-alert:#993d10;
  --tl-ink:#1e293b;--tl-field:#fff;--tl-outline:#bac7d8
}
html[data-tradeloom-desktop][data-color-scheme=dark] {
  color-scheme:dark;--tl-link:#a6c5ff;--tl-secondary:#b5c1d3;--tl-alert:#ffc585;
  --tl-surface:var(--wb-theme-panel,#131722);--tl-line:var(--wb-theme-border,#303746);
  --tl-ink:#e8edf6;--tl-field:#181f2c;--tl-outline:#47566e
}
html[data-tradeloom-desktop][data-color-scheme] {
  --dim:var(--tl-secondary);--text:var(--tl-ink);
  --wb-theme-muted:var(--tl-secondary) !important;
  --wb-theme-accentStrong:var(--tl-link) !important
}
html[data-tradeloom-desktop] body :is(.portal-header,.trade,.journey,.portal-content,.entry-form-section) {
  --accent:var(--tl-link);color:var(--tl-ink)
}
html[data-tradeloom-desktop] body :is(.journey nav b,.journey .jr-row b,.tl-home,a[data-tl-panel-home]) {color:var(--tl-link)}
html[data-tradeloom-desktop] body :is(.trade em,.trade .errorlist,.quote-page [role=alert]) {color:var(--tl-alert)}
html[data-tradeloom-desktop] body :is(input,textarea)::placeholder {color:var(--tl-secondary);opacity:1}
html[data-tradeloom-desktop] body form :is(input:not([type=radio],[type=checkbox],[type=range],[type=color],[type=hidden]),textarea,select) {
  color:var(--tl-ink);background-color:var(--tl-field);border-color:var(--tl-outline)
}
html[data-tradeloom-desktop] body :is(select option,select optgroup) {background:var(--tl-field);color:var(--tl-ink)}
html[data-tradeloom-desktop] body :is(.quote-action,.trade,.portal-content) form button.primary,
html[data-tradeloom-desktop] body .quote-action button.primary {
  background:#2655bd;color:#fff;border-color:transparent;font-weight:600;padding:7px 15px
}
html[data-tradeloom-desktop] body :is(.trade,.quote-page,.portal-content) button.primary:not(:disabled):hover {
  background:#19479f;color:#fff
}
html[data-tradeloom-desktop] body a[data-tl-panel-home] {
  display:inline-flex;align-items:center;min-height:32px;padding:4px 10px;
  border-radius:6px;background:var(--tl-surface);border:1px solid var(--tl-line);
  font-size:var(--tl-body);font-weight:600;text-decoration:none
}
html[data-tradeloom-desktop] body>a[data-tl-panel-home] {margin:10px 14px 0}
html[data-tradeloom-desktop] body a[data-tl-panel-home]:hover {border-color:var(--tl-link)}

`

module.exports = {
  desktopPanelStyle,
  paletteKeys, panelThemeVariables, exactKeys, isThemePreference, createAccountThemeSession, createAccountThemeStore,
}
