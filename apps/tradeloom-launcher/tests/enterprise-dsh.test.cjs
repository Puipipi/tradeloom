const { test } = require('node:test')
const { EventEmitter } = require('node:events')
const { pathToFileURL } = require('node:url')
const assert = require('node:assert/strict')
const { mkdtempSync, readFileSync, rmSync } = require('node:fs')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { runInNewContext } = require('node:vm')
const { projectWorkbench } = require('../enterprise-dsh/projection.cjs')
const { createAccountThemeSession, paletteKeys } = require('../enterprise-dsh/panel-theme.cjs')

function accountThemeSnapshot(preference, colorScheme = preference) {
  const palettes = Object.fromEntries(['light', 'dark'].map((scheme, index) =>
    [scheme, Object.fromEntries(paletteKeys.map(key => [key, index ? '#12141c' : '#fafafa']))]))
  return { preference, colorScheme, palette: palettes[colorScheme], palettes,
    ui: { fontFamily: '"Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif',
      fontBody: 14, fontCompact: 12, lineHeight: 1.45, topRowHeight: 48, navHeight: 38,
      modelControl: 31, sceneTabHeight: 28, dockTabHeight: 28, controlHeight: 28,
      toolbarHeight: 30, iconSize: 15, cornerRadius: 8 } }
}

test('Database verification reports its scope without implying that attachments were recovered', async () => {
  const source = readFileSync(path.join(__dirname, '../enterprise-dsh/panel-renderers.js'), 'utf8')
  const calls = []
  const nodes = []
  function el(tag, className, textContent) {
    const node = { tag, textContent, isConnected: true, style: {}, append() {}, setAttribute() {},
      addEventListener(type, handler) { this[type] = handler } }
    nodes.push(node)
    return node
  }
  const add = runInNewContext(source.slice(source.indexOf('function addDatabaseBackup('),
    source.indexOf('window.enterprisePanelRenderers =')) + '\naddDatabaseBackup',
    { el, requestAnimationFrame: cb => cb() })
  add({ async databaseBackup(action) {
    calls.push(action)
    return { ok: true, verified: action === 'verify', directory: 'example',
      latest: { bytes: 20, verifiable: true, name: 'example', createdAt: 0 } }
  } }, { append() {} })
  await new Promise(resolve => setImmediate(resolve))
  const verify = nodes.find(n => n.tag === 'button' && n.textContent.includes('验证'))
  assert.equal(verify.disabled, false)
  verify.click()
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(calls, ['status', 'verify'])
  assert.match(verify.textContent, /数据库/)
  assert.ok(nodes.some(n => /工作簿原件/.test(n.textContent) && /交付文件/.test(n.textContent)))
  assert.ok(nodes.some(n => /验证通过/.test(n.textContent) && /未核对附件/.test(n.textContent)))
})

test('Account theme without an acknowledgement retains confirmed state and can reattach', async () => {
  const published = []
  const sent = []
  const send = (preference, request) => sent.push({ preference, request })
  const publish = snapshot => published.push(snapshot.preference)
  const closed = createAccountThemeSession({ generation: 7, send, publish, timeout: 5 })
  closed.snapshot(accountThemeSnapshot('light'))
  const result = closed.setPreference('dark')
  const expired = sent.at(-1).request
  assert.equal(await result, false)
  assert.equal(closed.needsReattach(), true)
  closed.snapshot(accountThemeSnapshot('dark'))
  assert.deepEqual(published, ['light'])
  closed.close()
  assert.equal(closed.complete(expired, true), false)

  const fresh = createAccountThemeSession({ generation: 8, send, publish })
  fresh.snapshot(accountThemeSnapshot('light'))
  const freshResult = fresh.setPreference('system')
  assert.equal(fresh.complete(expired, true), false)
  fresh.snapshot(accountThemeSnapshot('system', 'dark'))
  assert.equal(fresh.complete(sent.at(-1).request, true), true)
  assert.equal(await freshResult, true)
  assert.deepEqual(published, ['light', 'light', 'system'])
})

test('generated shell and assistant reuse the same edition mark in both renderer locations', async t => {
  const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
  const { loadBrandStyle } = require('../enterprise-dsh/assistant-guest.cjs')
  const root = mkdtempSync(path.join(tmpdir(), 'tl-edition-brand-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  for (const brand of ['workbench', 'server']) {
    const dest = path.join(root, brand)
    stageRenderer(dest, brand)
    const expected = readFileSync(path.join(__dirname, '../branding', brand + '.svg'))
    for (const asset of ['tradeloom-mark.svg', 'assets/tradeloom-mark.svg']) {
      assert.deepEqual(readFileSync(path.join(dest, 'replica-ui', asset)), expected)
    }
    const style = await loadBrandStyle(dest)
    assert.ok(style.includes('data:image/svg+xml;base64,' + expected.toString('base64')))
  }
  assert.throws(() => stageRenderer(root, '../invalid'), /brand/i)
})

test('empty model picker guidance follows only the primary Local Owner role guest provider gate', () => {
  const host = readFileSync(path.join(__dirname, '../enterprise-dsh/host.cjs'), 'utf8')
  const gate = host.slice(host.indexOf('const canEditLocalProvider ='), host.indexOf('if (canEditLocalProvider)'))
  const enabled = overrides => runInNewContext(gate + '\ncanEditLocalProvider', {
    requireOwner: true, projection: { owner: true }, mode: 'personal', sceneId: undefined,
    editLocalProvider() {}, ...overrides,
  })
  assert.equal(enabled(), true)
  for (const variant of [{ requireOwner: false }, { projection: { owner: false } }, { mode: 'server' },
    { sceneId: 'products' }, { editLocalProvider: undefined }]) assert.equal(enabled(variant), false)
  assert.equal(host.match(/localProviderHint:/g)?.length, 1)
  assert.match(host, /localProviderHint: canEditLocalProvider,\s+WebContentsView, sessionFromPartition, nativeAssistant, current/)

  const guest = readFileSync(path.join(__dirname, '../enterprise-dsh/assistant-guest.cjs'), 'utf8')
  const style = runInNewContext(guest.slice(guest.indexOf('function modelPickerStyle'), guest.indexOf('const assetTypes'))
    + '\nmodelPickerStyle')
  assert.equal(style(true, true), '')
  assert.equal(style(false, false), '')
  assert.equal(style(false), '')
  const css = style(false, enabled())
  assert.ok(css.startsWith('<style>\n[role="group"][aria-label="模型与推理等级"][aria-busy="false"] > '
    + 'div[role="menu"][hidden][id$="-models"]:nth-child(1 of :not([aria-hidden="true"])) + div[role="status"]::after {'))
  assert.match(css, /右上角「工作台工具」→「DeepSeek API Key」.*彻底退出织贸再打开/)
  assert.ok(css.includes('var(--dsw-alias-label-primary, inherit)') && css.includes('overflow-wrap: anywhere'))
  const group = '[role="group"][aria-label="模型与推理等级"][aria-busy="false"]'
  const empty = 'div[role="menu"][hidden][id$="-models"]:nth-child(1 of :not([aria-hidden="true"])) + div[role="status"]'
  const hint = group + ' > ' + empty
  assert.ok(css.includes(hint + ' { min-height: 0; overflow-y: auto; }'))
  const [, short] = css.split('@media (max-height: 210px)')
  assert.ok(short.includes(hint + '::after {'))
  assert.match(short, /工作台工具.*DeepSeek API Key.*彻底退出再打开/)
  assert.doesNotMatch(css, /bottom: auto|100dvh/)
  assert.match(guest, /await brandStyle\s+\+ modelPickerStyle\(account, localProviderHint\)/)
})

test('short assistant menus scroll as one surface above the model trigger in both editions', () => {
  const guest = readFileSync(path.join(__dirname, '../enterprise-dsh/assistant-guest.cjs'), 'utf8')
  const layout = runInNewContext(guest.slice(guest.indexOf('function modelMenuLayout'), guest.indexOf('const assetTypes'))
    + '\nmodelMenuLayout')
  assert.equal(layout(true), '')
  const css = layout(false)
  assert.match(css, /^<style>\s*@media \(max-height: 280px\)/)
  assert.ok(css.includes('[data-menu-material][id$="-menu"][style*="--dsh-model-anchor:"]'))
  assert.ok(css.includes('bottom: calc(anchor(top, 64px) + 4px)'))
  assert.ok(css.includes('overflow-y: auto') && css.includes('align-self: stretch'))
  assert.ok(css.includes('> :not([aria-hidden="true"]) { flex: none; }'))
  assert.ok(css.includes('[id$="-models"]:not([hidden]) { overflow: visible; }'))
  assert.ok(css.includes('[data-menu-group-heading] { position: static; }'))
  assert.doesNotMatch(css, /API Key|模型与推理等级|!important/)
  assert.match(guest, /modelPickerStyle\(account, localProviderHint\) \+ modelMenuLayout\(account\)/)
})

test('a short role picker masks the draft after scroll and a wrapped draft gets two lines', () => {
  const source = readFileSync(path.join(__dirname, '../enterprise-dsh/assistant-guest.cjs'), 'utf8')
  const styles = runInNewContext(source.slice(source.indexOf('function modelMenuLayout'), source.indexOf('const assetTypes'))
    + '\n(account) => [modelMenuLayout(account), compactComposerLayout(account)]')
  assert.deepEqual(Array.from(styles(true)), ['', ''])
  const [menu, composer] = styles(false)
  assert.ok(menu.includes('background: var(--dsw-alias-bg-layer-1, Canvas);'))
  assert.ok(!menu.includes('background: var(--dsw-menu-surface-fill)'))
  assert.ok(composer.includes('@media (min-height: 144px) and (max-height: 280px)'))
  assert.ok(composer.includes('[data-composer-card] [data-input-scroll]'))
  assert.ok(composer.includes('max-height: max(2lh, var(--dsh-composer-text-max-height))'))
})

test('short role panes leave controls reachable beside a scrolling message queue', () => {
  const src = readFileSync(path.join(__dirname, '../enterprise-dsh/assistant-guest.cjs'), 'utf8')
  const layout = runInNewContext(src.slice(src.indexOf('function compactQueueLayout'), src.indexOf('const assetTypes'))
    + '\ncompactQueueLayout')
  assert.equal(layout(true), '')
  const css = layout(false)
  assert.ok(css.includes('[data-conversation-density="compact"] [data-composer-seat]:has([data-queue-dock])'))
  assert.ok(css.includes('button[aria-expanded="true"]'))
  assert.ok(css.includes('overscroll-behavior-y: contain'))
  assert.ok(css.includes('round(down, 100vh - var(--tl-queue-reserved)'))
  assert.ok(css.includes('[data-input-scroll] { max-height: 1lh; }'))
  assert.doesNotMatch(css, /display:\s*none|overflow:\s*hidden|!important|font-size|position:/)
  assert.ok(src.includes('+ compactComposerLayout(account) + compactQueueLayout(account)'))
})

test('keep compact composer actions on one line only in short narrow role panes', () => {
  const guest = readFileSync(path.join(__dirname, '../enterprise-dsh/assistant-guest.cjs'), 'utf8')
  const layout = runInNewContext(guest.slice(guest.indexOf('function compactComposerLayout'), guest.indexOf('const assetTypes'))
    + '\ncompactComposerLayout')
  assert.equal(layout(true), '')
  const css = layout(false)
  assert.match(css, /max-width: 260px\) and \(max-height: 260px\)/)
  assert.match(css, /max-width: 260px\) and \(max-height: 160px\)/)
  assert.match(css, /--dsh-composer-side-clearance: 0px/)
  assert.ok(css.includes('[data-source-native-root][data-conversation-density="compact"] [data-composer-card]'))
  assert.ok(css.includes('[data-source-native-root][data-conversation-density="compact"] [data-composer-seat]'))
  assert.doesNotMatch(css, /display:|overflow|font-size|!important|visibility:|position:/)
  assert.match(guest, /modelMenuLayout\(account\) \+ compactComposerLayout\(account\)/)
})

test('staged Server scene tabs have distinct icons when collapsed', t => {
  const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
  const { runInNewContext } = require('node:vm')
  const destination = mkdtempSync(path.join(tmpdir(), 'tl-enterprise-scene-icons-'))
  t.after(() => rmSync(destination, { recursive: true, force: true }))
  stageRenderer(destination)
  const source = readFileSync(path.join(destination, 'replica-ui/renderer.js'), 'utf8')
  const style = readFileSync(path.join(destination, 'replica-ui/style.css'), 'utf8')
  // Keep the tools aligned without clipping descriptions in narrow windows.
  assert.match(style, /\.preview-action-list > \.preview-action-row\s*\{[^}]*grid-template-columns:minmax\(0,1fr\) auto/)
  assert.match(style, /@media \(max-width:520px\)\s*\{\s*\.preview-action-list > \.preview-action-row\s*\{\s*grid-template-columns:minmax\(0,1fr\);/)
  // The server shell must not mask the shared collapse animation on wide displays.
  assert.match(style, /\.tab\.tab-collapsed\s*\{\s*width:var\(--tab-cw,33px\)/)
  assert.match(style, /\.tab\s*\{[^}]*transition:[^}]*width \.24s/)
  assert.match(style, /\.tab\.tab-collapsed \.tab-label\s*\{[^}]*opacity:0/)
  assert.doesNotMatch(style, /\.enterprise-server[^{}]*\.tab-collapsed/)
  assert.match(source, /nav\.addEventListener\('mouseover',[^}]*applyTabCollapse\(nav, t\)/)
  assert.match(source, /nav\.addEventListener\('mouseout',[^}]*applyTabCollapse\(nav\)/)
  // An OS-cancelled drag must not commit the pending order as pointerup does.
  assert.match(source, /nav\.addEventListener\('pointerup', onUp\)/)
  assert.doesNotMatch(source, /nav\.addEventListener\('pointercancel', onUp\)/)
  for (const event of ['pointercancel', 'lostpointercapture', 'blur', 'pagehide']) {
    assert.ok(source.includes("addEventListener('" + event + "', cancelSceneDrag)"))
  }
  const entryHtml = readFileSync(path.join(destination, 'source-entry.html'), 'utf8')
  // local-files-ui.css loads last. A fixed-width override here used to undo
  // the animation even though every check against style.css passed.
  const finalCss = readFileSync(path.join(destination, 'replica-ui/local-files-ui.css'), 'utf8')
  // A 258px file pane used to leave 102px for 152px of tabs, hiding 资料助手.
  // The last loaded sheet must put the entire tab strip above optional tools.
  const narrowTabs = finalCss.match(/@container \(max-width:360px\)\s*\{[^@]*?\n\}/g) ?? []
  assert.ok(narrowTabs.some(css =>
    /\.pi-component-tabs:has\(> \[data-component-tab\]:nth-child\(3\)\)\s*\{[^}]*grid-column:1 \/ -1; grid-row:2;/.test(css)
    && /:is\([^)]*\.tl-workflow-file-head-actions[^)]*\.enterprise-local-route[^)]*\)\s*\{[^}]*grid-row:3;/.test(css)))

  // Check the last sheet, including its overrides of the base button transitions.
  const compact = finalCss.split('@container (max-width:440px)')[1].split('@container')[0]
  assert.match(compact, /> \.enterprise-local-route\s*\{[^}]*grid-row:2/)
  for (const selector of ['#scenario-tabs .tab:not(.tab-dragging)', '#grid .pi-component-tabs button,', '.titlebar-window-controls .tb-window-btn', '#grid .panel-header .panel-expand']) {
    const rule = finalCss.split('}').find(block => block.includes(selector) && block.includes('transition'))
    assert.ok(rule, 'Missing transition rule for ' + selector)
    assert.match(rule, /transition(?:-property)?:[^;]*background-color/)
    assert.doesNotMatch(rule, /transition(?:-property)?:[^;]*[ ,:]color\b/)
  }
  assert.doesNotMatch(finalCss, /#scenario-tabs \.tab\s*\{[^}]*width:\s*max-content/)
  assert.doesNotMatch(finalCss, /#scenario-tabs \.tab \.tab-label\s*\{[^}]*(?:max-width:\s*none|opacity:\s*1)/)
  assert.match(finalCss, /#scenario-tabs \.tab:not\(\.tab-dragging\)[^{]*\{[^}]*width \.24s[^}]*gap \.24s/)
  for (const id of ['min', 'max', 'close']) {
    assert.match(entryHtml, new RegExp('id="btn-' + id + '"[^>]*aria-label="[^"]+"><svg'))
  }
  assert.match(finalCss, /--tl-caption-size:var\(--ui-font-title-size,11\.5px\)/)
  assert.match(finalCss, /--tl-tool-size:calc\(var\(--tl-caption-size\) - 1px\)/)
  assert.match(finalCss, /--tl-path-size:calc\(var\(--tl-caption-size\) - 1\.5px\)/)
  assert.doesNotMatch(finalCss, /button\[aria-selected=true\]\s*\{[^}]*\scolor:var\(--accent\)/)
  assert.match(entryHtml, /class="caption-restore"/)
  assert.match(finalCss, /#btn-max\[data-maximized="true"\] \.caption-maximize\s*\{\s*display:none/)
  assert.match(entryHtml, /id="enterprise-publication-entry"[^>]*hidden>公网发布/)
  assert.match(source, /publicationEntry\.hidden = !enterpriseServerConnection/)
  assert.match(source, /function clearScene\(reason\)/)
  assert.match(source, /cleanup\?\.\(reason\)/)
  assert.match(source, /clearScene\(window\.enterpriseWorkbench && sceneChanged \? 'scene-change' : 'discard'\)/)
  const iconCode = source.slice(source.indexOf('const SCENE_ICONS'), source.indexOf('function tabListOf'))
  const createSceneIcon = runInNewContext(iconCode + '\ncreateSceneIcon', { createReplicaIcon: shape => shape })
  const serverIds = ['console', 'permissions', 'accounts', 'groups', 'database', 'credentials', 'login-security', 'server-operations', 'operations', 'connections', 'quotations', 'trade-operations', 'trade-shipping', 'trade-tasks']
  const shapes = serverIds.map(id => createSceneIcon({ id }))
  assert.equal(new Set(shapes).size, serverIds.length)
  assert.ok(!shapes.includes(createSceneIcon({ id: 'unknown-scene' })))
  assert.equal(createSceneIcon({ id: 'personal-custom', templateSceneId: 'products' }), createSceneIcon({ id: 'products' }))
})

test('staged panel header and narrow menu share the targeted refresh action', t => {
  const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
  const destination = mkdtempSync(path.join(tmpdir(), 'tl-enterprise-panel-refresh-'))
  t.after(() => rmSync(destination, { recursive: true, force: true }))
  stageRenderer(destination)
  const asset = name => readFileSync(path.join(destination, 'replica-ui', name), 'utf8')
  const source = asset('renderer.js')
  assert.match(source, /'刷新面板', \(\) => refreshSinglePanel\(wrap\)/)
  assert.match(asset('style.css'), /@container \(max-width:180px\)[^}]*}[^@]*\[aria-label="刷新面板"\][^@]*display:none/)
  assert.match(asset('panel-interactions.js'), /label: '刷新面板'[^\n]+forwardButton: refreshButton/)
  const code = source.slice(source.indexOf('function refreshPanel('), source.indexOf('function layoutGeometry('))
  const calls = []
  const panels = type => ({
    __meta: { id: type, type, sceneId: 'current' },
    classList: { contains: () => false },
    querySelector: selector => selector === '.panel-content' ? { replaceChildren: () => calls.push('clear:' + type) } : null,
  })
  const active = ['doc', 'canvas', 'chat', 'erpnext-status'].map(panels)
  const cleanups = new Map(active.map(({ __meta: { id } }) => [id, Object.assign(
    () => calls.push('dispose:' + id), id === 'doc' ? {} : { refresh: () => calls.push('refresh:' + id) },
  )]))
  const context = {
    cleanups, currentTab: 'current', grid: { querySelectorAll: () => active },
    rendererRegistry: {}, unsupportedRenderer: meta => calls.push('render:' + meta.id),
    window: {},
  }
  const { refreshSinglePanel, refreshCurrentScenePanels } = runInNewContext(
    code + '\n({ refreshSinglePanel, refreshCurrentScenePanels })', context)
  for (const panel of active) refreshSinglePanel(panel)
  assert.deepEqual(calls, ['dispose:doc', 'clear:doc', 'render:doc', 'refresh:canvas', 'refresh:chat', 'refresh:erpnext-status'])
  calls.length = 0
  refreshCurrentScenePanels()
  assert.deepEqual(calls, ['clear:doc', 'render:doc'])
  const erp = panels('erpnext-status')
  erp.__meta.enterpriseType = 'enterprise-surface'
  cleanups.delete('erpnext-status')
  calls.length = 0
  refreshSinglePanel(erp)
  assert.deepEqual(calls, ['clear:erpnext-status', 'render:erpnext-status'])
})

test('assistant popout reports its own loading and unavailable state', () => {
  const source = readFileSync(path.join(__dirname, '../enterprise-dsh/panel-renderers.js'), 'utf8')
  assert.match(source, /panel\.assistantPopout \? assistantLoading : '正在打开企业工作区…'/)
  assert.match(source, /panel\.assistantPopout \? assistantUnavailable : '企业工作区暂不可用。请刷新面板。'/)
  assert.match(source, /panel\.assistantPopout \? assistantLoading : '正在打开企业工作区…'\s*\n\s*schedule\(\)/)
  assert.match(source, /panel\.hostPanelId === 'preview'\s*\n\s*\? '从已登记的交付版本选择「安全预览」。'/)
})

test('workflow initial placement never erases progress while the canvas is still loading', async () => {
  const source = readFileSync(path.join(__dirname, '../enterprise-dsh/panel-renderers.js'), 'utf8')
  const control = runInNewContext(source.slice(source.indexOf('function addWorkflowPlacementControl'),
    source.indexOf('function addAssistantPlacementControl')) + '\naddWorkflowPlacementControl',
    { el: () => ({ addEventListener() {}, setAttribute() {}, remove() {} }) })
  const pending = '正在打开工作流画布…'
  const status = { textContent: pending, hidden: false }
  let changed
  const clean = control({
    onWorkflowPlacement(fn) { changed = fn; return () => {} },
    workflowPlacement: async () => false,
  }, { querySelector: () => ({ append() {} }) }, status)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(status.textContent, pending)
  changed(true)
  assert.equal(status.hidden, false)
  assert.match(status.textContent, /独立窗口/)
  changed(false)
  assert.equal(status.hidden, true)
  clean()
})

test('native business pane hides only its matching mounted pending copy', () => {
  const source = readFileSync(path.join(__dirname, '../enterprise-dsh/panel-renderers.js'), 'utf8')
  assert.match(source, /let nextEnterpriseSurfaceGeneration = 0/)
  assert.match(source, /enterprise\.placePanel\(panel\.surfaceId, bounds, generation, tabbed\)/)
  assert.match(source, /enterprise\.onPanelReady\(\(id, readyGeneration\) => \{\s*if \(id === panel\.surfaceId && readyGeneration === generation && content\.isConnected && !unavailable\) \{\s*status\.hidden = true\s*parkRetry\(\)/)
  assert.match(source, /enterprise\.onPanelUnavailable\(\(id, failedGeneration\) => \{\s*if \(id !== panel\.surfaceId \|\| failedGeneration !== generation\) return\s*unavailable = true\s*restoreRetry\(\)\s*status\.hidden = false/)
  assert.match(source, /const suppressPendingCopy = !panel\.assistantPopout && !panel\.workflowPopout\s*&& panel\.type !== 'canvas' && panel\.hostPanelId !== 'preview'/)
})

test('a fresh managed Workbench follows the system before Account loads and respects saved choices', t => {
  const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
  const destination = mkdtempSync(path.join(tmpdir(), 'tl-enterprise-theme-test-'))
  t.after(() => rmSync(destination, { recursive: true, force: true }))
  stageRenderer(destination)
  const source = readFileSync(path.join(destination, 'replica-ui/renderer.js'), 'utf8')
  const theme = source.slice(source.indexOf("const THEME_KEY = 'guiTheme'"), source.indexOf('function initTheme()'))
  function paint(managed, light, saved, legacy = null) {
    const dataset = {}
    const button = { dataset: {}, setAttribute() {} }
    runInNewContext(theme + `
      enterpriseAccountThemeManaged = managed
      enterpriseAccountTheme = saved
      applyTheme(currentThemeMode(), saved?.colorScheme)
    `, {
      managed, saved, localStorage: { getItem: () => legacy },
      window: { matchMedia: () => ({ matches: light }) },
      document: { documentElement: { dataset }, getElementById: () => button },
      readUiScale: () => 1, publishEnterprisePaneTheme() {},
    })
    return [button.dataset.themeIcon, dataset.theme]
  }
  assert.deepEqual(paint(true, true), ['system', 'light'])
  assert.deepEqual(paint(true, false), ['system', 'dark'])
  assert.deepEqual(paint(true, true, { preference: 'system' }), ['system', 'light'])
  assert.deepEqual(paint(true, false, { preference: 'system' }), ['system', 'dark'])
  assert.deepEqual(paint(true, true, { preference: 'dark' }), ['dark', 'dark'])
  assert.deepEqual(paint(true, false, { preference: 'light' }), ['light', 'light'])
  assert.deepEqual(paint(true, false, { preference: 'system', colorScheme: 'light' }), ['system', 'light'])
  assert.deepEqual(paint(false, true), ['dark', 'dark'])
  assert.deepEqual(paint(false, false, undefined, 'light'), ['light', 'light'])

  const colors = new Map()
  const titlebar = { style: {
    setProperty: (key, value) => colors.set(key, value),
    removeProperty: key => colors.delete(key),
  } }
  const renderTitle = runInNewContext(theme + '\napplyAccountTitleTheme', {
    document: { getElementById: id => id === 'titlebar' ? titlebar : null },
  })
  const snapshot = accountThemeSnapshot('dark')
  renderTitle(true, snapshot)
  assert.equal(colors.get('--titlebar'), snapshot.palette.header)
  renderTitle(false, snapshot)
  assert.equal(colors.size, 0)
  assert.match(source, /applyAccountTitleTheme\(open, enterpriseAccountTheme\)/)
})

test('opening Account preserves the fresh system choice and a late read cannot undo a live update', async t => {
  const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
  const destination = mkdtempSync(path.join(tmpdir(), 'tl-theme-return-'))
  t.after(() => rmSync(destination, { recursive: true, force: true }))
  stageRenderer(destination)
  const source = readFileSync(path.join(destination, 'replica-ui/renderer.js'), 'utf8')
  const theme = source.slice(source.indexOf("const THEME_KEY = 'guiTheme'"), source.indexOf('function setStatus('))
  for (const initial of ['light', 'dark']) {
    const other = initial === 'light' ? 'dark' : 'light'
    const button = { dataset: {}, addEventListener() {}, setAttribute() {} }
    const media = { matches: initial === 'light', addEventListener() {} }
    const publishes = [], writes = []
    let deliver, resolveRead
    const pending = new Promise(resolve => { resolveRead = resolve })
    const document = {
      documentElement: { dataset: {} }, body: { classList: { contains: () => false } },
      getElementById: id => id === 'btn-theme' ? button : null,
    }
    const window = {
      addEventListener() {}, matchMedia: () => media,
      enterpriseWorkbench: {
        onAccountTheme(fn) { deliver = fn; return () => {} },
        getAccountTheme: () => pending,
        setAccountTheme: choice => writes.push(choice),
      },
    }
    runInNewContext(theme + '\nenterpriseAccountThemeManaged = enterpriseAccountThemeOwner = true; initTheme()', {
      window, document, readUiScale: () => 1,
      publishEnterprisePaneTheme: (scheme, scale, preference) => publishes.push([preference, scheme]),
    })
    const state = () => [button.dataset.themeIcon, document.documentElement.dataset.theme]
    assert.deepEqual(state(), ['system', initial])
    deliver(accountThemeSnapshot('system', initial))
    assert.deepEqual(state(), ['system', initial])
    resolveRead(accountThemeSnapshot(other))
    await new Promise(resolve => setImmediate(resolve))
    assert.deepEqual(state(), ['system', initial])
    assert.ok(publishes.length && publishes.every(([p, s]) => p === 'system' && s === initial))
    deliver(accountThemeSnapshot(other))
    assert.deepEqual(state(), [other, other])
    assert.deepEqual(writes, [])
  }
})

test('only the compact owned role consumes the native panel fade and two-scheme composer colors', () => {
  const guest = readFileSync(path.join(__dirname, '../enterprise-dsh/assistant-guest.cjs'), 'utf8')
  const layout = runInNewContext(guest.slice(guest.indexOf('function compactComposerLayout'), guest.indexOf('const assetTypes'))
    + '\ncompactComposerLayout')
  assert.equal(layout(true), '')
  const css = layout(false)
  const scope = 'html[data-tl-native-theme] [data-source-owned-role] [data-source-native-root][data-conversation-density="compact"]'
  function rule(marker) {
    const selector = scope + ' [' + marker + ']'
    const start = css.indexOf(selector)
    assert.ok(start >= 0 && css.lastIndexOf(selector) === start)
    const match = css.slice(start + selector.length).match(/^\s*\{([^{}]+)\}/)
    assert.ok(match)
    return match[1]
  }
  assert.match(rule('data-composer-seat'), /--dsw-alias-bg-base:\s*var\(--tl-native-panel\);/)
  const card = rule('data-composer-card')
  assert.match(css, /@supports\s*\(color:\s*light-dark\(/)
  assert.equal(css.split('--dsw-specific-input-major:').length, 2)
  for (const token of ['specific-input-major', 'alias-label-primary', 'alias-label-secondary',
    'alias-label-caption', 'alias-label-tertiary', 'alias-border-l2']) {
    assert.match(card, new RegExp('--dsw-' + token + ':\\s*light-dark\\(#[0-9a-f]{6},\\s*#[0-9a-f]{6}\\);', 'i'))
  }
  const add = scope.replace(' [data-source-owned-role]', ' body[data-ds-dark-theme] [data-source-owned-role]')
    + ' [data-composer-card] :is(button[class$="_add"], button[class*="_add "])'
  const button = css.replace(/\s+/g, ' ').split(add + ' {')[1]?.split('}')[0]
  assert.ok(button, 'dark compact attachment button needs a contrasting fill')
  const luminance = property => {
    const token = button.match(new RegExp(' ' + property + ': var\\((--[\\w-]+)\\);'))[1]
    const dark = card.match(new RegExp(token + ':\\s*light-dark\\(#[\\da-f]+,\\s*#([\\da-f]{6})\\)', 'i'))[1]
    const [r, g, b] = dark.match(/../g).map(hex => parseInt(hex, 16) / 255)
      .map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
    return r * 0.2126 + g * 0.7152 + b * 0.0722
  }
  assert.ok((luminance('color') + 0.05) / (luminance('background-color') + 0.05) >= 3)
})

test('staged Workbench uses the original Stage 6.17 metrics at each saved scale', t => {
  const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
  const destination = mkdtempSync(path.join(tmpdir(), 'tl-enterprise-metrics-test-'))
  t.after(() => rmSync(destination, { recursive: true, force: true }))
  stageRenderer(destination)
  const source = readFileSync(path.join(destination, 'replica-ui/renderer.js'), 'utf8')
  const style = readFileSync(path.join(destination, 'replica-ui/style.css'), 'utf8')
  assert.match(style, /--ui-titlebar-height:38px; --ui-titlebar-leading:48px; --ui-scenebar-height:40px;/)
  assert.match(style, /--ui-panel-header-height:28px; --ui-control-size:20px;/)
  assert.match(style, /enterprise-account-visible #titlebar-action-controls > :not\(#btn-theme\)/)
  assert.match(style, /#enterprise-dsh-progress:not\(\[hidden\]\)\s*\{[^}]*color:var\(--text\)/)
  assert.match(style, /#enterprise-dsh-progress:not\(\[hidden\]\)\s*\{[^}]*order:1; flex:1 1 0;[^}]*text-overflow:ellipsis/)
  assert.doesNotMatch(style, /#enterprise-dsh-progress[^{]*~\s*\.brand/)
  assert.doesNotMatch(style, /enterprise-account-visible #titlebar-action-controls\s*,/)
  assert.match(source, /enterprise-account-visible'\)\) \{\s*trigger.hidden = true/)
  assert.match(source, /addEventListener\('enterprise-account-presentation', syncOverflow\)/)
  const properties = new Map()
  const uploadedThemes = []
  const saved = new Map()
  const apply = runInNewContext(source.slice(source.indexOf('function applyUiScale(value) {'),
    source.indexOf('function applyUiMotion(enabled) {')) + '\napplyUiScale', {
    window: {}, document: { documentElement: { style: { setProperty: (key, value) => properties.set(key, value) },
      dataset: { theme: 'light' } } },
    publishEnterprisePaneTheme: (...theme) => uploadedThemes.push(theme),
    currentThemeMode: () => 'system',
    localStorage: { setItem: (key, value) => saved.set(key, value) },
    requestAnimationFrame() {}, UI_SCALE_KEY: 'existing-scale-key',
  })
  const keys = ['font-size', 'titlebar-height', 'titlebar-leading', 'scenebar-height', 'icon-width',
    'grid-gap', 'grid-padding', 'panel-header-height', 'control-size', 'sidebar-width']
  for (const [scale, expected] of [
    [0.9, [12, 36, 45, 36, 30, 4, 4, 26, 18, 243]],
    [1, [13, 38, 48, 40, 34, 5, 5, 28, 20, 270]],
    [1.1, [14, 42, 54, 44, 38, 6, 6, 31, 22, 297]],
  ]) {
    // Restored settings are numeric. A user selection comes from select.value.
    for (const input of [scale, String(scale)]) {
      properties.clear()
      saved.clear()
      uploadedThemes.length = 0
      apply(input)
      assert.deepEqual(keys.map(key => properties.get('--ui-' + key)), expected.map(value => value + 'px'))
      assert.equal(saved.get('existing-scale-key'), String(scale))
      assert.deepEqual(uploadedThemes.at(-1), ['light', scale, 'system'])
    }
  }
})

test('staged Settings retains edition-specific connections and owner memory in Workbench Tools', async t => {
  const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
  const destination = mkdtempSync(path.join(tmpdir(), 'tl-enterprise-settings-test-'))
  t.after(() => rmSync(destination, { recursive: true, force: true }))
  stageRenderer(destination)
  const source = readFileSync(path.join(destination, 'replica-ui/renderer.js'), 'utf8')
  const segment = (start, end) => source.slice(source.indexOf(start), source.indexOf(end))
  function element(_tag, _className, ...children) {
    return { children, listeners: {}, setAttribute(name, value) { this[name] = value },
      append(...nodes) { this.children.push(...nodes) },
      getBoundingClientRect() { return { left: 10, bottom: 40 } },
      addEventListener(name, handler) { this.listeners[name] = handler } }
  }
  const calls = []
  const statuses = []
  const progress = { hidden: true }
  const sidebar = { ...element(), removeAttribute(name) { delete this[name] } }
  const back = { ...element(), hidden: true, removeAttribute(name) { delete this[name] } }
  const controls = { 'ui-sidebar-toggle': sidebar, 'enterprise-return-workbench': back,
    'enterprise-dsh-progress': progress, titlebar: element() }
  let modal
  let pending = Promise.withResolvers()
  const context = {
    enterpriseNativeAccount: true, enterprisePersonalConnection: true, enterpriseServerConnection: false,
    enterpriseLocalOwnerEdition: false,
    enterpriseWorkbenchMemory: true,
    enterpriseErpNextStatus: true, enterprisePluginNavigation: true, enterpriseApplicationMenus: true, enterpriseSourceEditor: undefined,
    toolModalBack: null, el: element, make: element, readUiScale: () => 1, ensureScaleOption() {},
    applyUiScale: scale => calls.push(scale),
    setStatus: (...status) => statuses.push(status),
    openModal(title, render) { modal = { title, body: element() }; render(modal.body) },
    closeModal() { modal = undefined },
    document: { documentElement: { classList: { contains: () => false } },
      getElementById: id => controls[id] || { textContent: modal?.title } },
    window: { enterpriseWorkbench: {
      resetNativeEditTarget() { calls.push('reset-edit-target') },
      openAccountSettings() { calls.push('native'); return pending.promise },
      async openPersonalConnection() { calls.push('personal'); return true },
      async openServerConnection() { calls.push('server'); return true },
      async openErpNextStatus() { calls.push('erpnext-status'); return true },
      async openPluginManager() { calls.push('plugins'); return true },
      async openMemory() { calls.push('memory'); return true },
      async openApplicationMenu(name, x, y, sourceEditor) { calls.push([name, x, y, sourceEditor]); return true },
    } },
  }
  const actions = runInNewContext([
    segment('function showTools() {', 'function showERPNextService() {'),
    segment('function showAppsEditor() {', 'function showAssistantCapabilities() {'),
    segment('function enterpriseConnectionLabel() {', 'function positionToolbarPanel('),
    '({ showTools, showSettings })',
  ].join('\n'), context)
  function descendants(node) {
    return node.children.flatMap(child => typeof child === 'string' ? [] : [child, ...descendants(child)])
  }
  const byLabel = name => descendants(modal.body).filter(node => node['aria-label'] === name)
  const first = actions.showSettings()
  assert.equal(progress.hidden, false)
  assert.match(progress.textContent, /DSH 设置/)
  assert.equal(sidebar['aria-busy'], 'true')
  await actions.showSettings()
  assert.deepEqual(calls, ['native'])
  assert.equal(modal, undefined)
  pending.resolve(true)
  await first
  assert.equal(progress.hidden, true)
  assert.equal(sidebar.disabled, false)
  assert.equal(modal, undefined)

  actions.showTools()
  assert.equal(modal.title, '工作台工具')
  assert.equal(byLabel('打开ERPNext 服务').length, 1)
  byLabel('打开工作台记忆')[0].listeners.click()
  assert.equal(calls.pop(), 'memory')
  assert.equal(modal, undefined)
  actions.showTools()
  assert.equal(byLabel('打开界面大小与动效').length, 1)
  assert.equal(byLabel('打开服务器与账号').length, 1)
  byLabel('打开界面大小与动效')[0].listeners.click()
  assert.equal(modal.title, '界面大小与动效')
  const note = descendants(modal.body).flatMap(node => node.children).filter(value => typeof value === 'string').join(' ')
  assert.match(note, /工作台.*Windows/)
  assert.doesNotMatch(note, /UI 预览|桌面宿主/)
  const [size] = byLabel('界面大小')
  assert.deepEqual(size.children.map(option => option.value), ['0.9', '1', '1.1'])
  for (const option of size.children) {
    size.value = option.value
    size.listeners.change()
    assert.equal(calls.pop(), option.value)
  }
  descendants(modal.body).find(node => node.children.includes('恢复标准大小')).listeners.click()
  assert.equal(size.value, '1')
  assert.equal(calls.pop(), 1)
  assert.equal(descendants(modal.body).some(node => node.children.includes('服务器与账号')), false)
  actions.showTools()
  byLabel('打开服务器与账号')[0].listeners.click()
  assert.deepEqual(calls, ['native', 'personal'])
  actions.showTools()
  byLabel('打开DSH 插件管理')[0].listeners.click()
  assert.equal(modal, undefined)
  assert.equal(calls.pop(), 'plugins')
  assert.match(progress.textContent, /插件管理/)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(progress.hidden, true)
  actions.showTools()
  byLabel('打开应用 / 编辑')[0].listeners.click()
  const edit = descendants(modal.body).find(node => node.children.includes('打开编辑菜单'))
  await edit.listeners.click()
  assert.deepEqual(calls.pop(), ['edit', 10, 40, false])
  const localFocus = runInNewContext(
    segment('function trackLocalEditFocus(event) {', "      document.addEventListener('pointerdown'") + '\ntrackLocalEditFocus', context,
  )
  const focusAt = selector => localFocus({ target: { closest: value => value === selector ? {} : null } })
  focusAt('#btn-tools, #btn-toolbar-overflow')
  assert.deepEqual(calls, ['native', 'personal'])
  actions.showTools()
  focusAt('#modal-mask')
  assert.deepEqual(calls, ['native', 'personal'])
  focusAt('local-non-editor')
  assert.equal(calls.pop(), 'reset-edit-target')

  pending = Promise.withResolvers()
  const revoked = actions.showSettings()
  pending.resolve(false)
  await revoked
  assert.equal(modal.title, '设置')
  assert.equal(descendants(modal.body).some(node => node.children.includes('DSH 原生设置暂不可用。')), true)
  assert.equal(descendants(modal.body).filter(node => node.children.includes('服务器与账号')).length, 1)
  context.enterpriseNativeAccount = false
  await actions.showSettings()
  assert.equal(calls.filter(call => call === 'native').length, 2)
  assert.equal(descendants(modal.body).some(node => node.children.includes('DSH 原生设置暂不可用。')), false)

  Object.assign(context, { enterpriseNativeAccount: true, enterprisePersonalConnection: false, enterpriseServerConnection: true })
  Object.assign(context, { enterpriseErpNextStatus: false, enterprisePluginNavigation: false, enterpriseApplicationMenus: false })
  await actions.showSettings()
  assert.equal(calls.filter(call => call === 'native').length, 2)
  assert.equal(descendants(modal.body).filter(node => node.children.includes('公网发布')).length, 1)
  actions.showTools()
  assert.equal(byLabel('打开ERPNext 服务').length, 0)
  assert.equal(byLabel('打开DSH 插件管理').length, 0)
  assert.equal(byLabel('打开应用 / 编辑').length, 0)
  byLabel('打开工作台记忆')[0].listeners.click()
  assert.equal(calls.pop(), 'memory')
  context.enterpriseWorkbenchMemory = false
  actions.showTools()
  assert.equal(byLabel('打开工作台记忆').length, 0)
  assert.equal(byLabel('打开公网发布').length, 1)
  byLabel('打开公网发布')[0].listeners.click()
  assert.deepEqual(calls, ['native', 'personal', 'native', 'server'])
  assert.deepEqual(statuses, [['正在核对管理员权限和本机服务状态…']])
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(statuses.at(-1), ['已打开公网发布与个人端连接。'])
  Object.assign(context, { enterpriseServerConnection: false, enterpriseLocalOwnerEdition: true, enterpriseLocalOwnerServer: false })
  actions.showTools()
  assert.equal(byLabel('打开公网发布').length, 0)
  assert.equal(byLabel('打开服务器管理').length, 1)
  assert.equal(byLabel('打开DeepSeek API Key').length, 1)

  const toggle = Promise.withResolvers()
  const bridge = context.window.enterpriseWorkbench
  bridge.toggleAccount = () => { calls.push('sidebar'); return toggle.promise }
  bridge.onAccountState = bridge.placeAccountTitle = () => {}
  let idleJob
  Object.assign(context, { ResizeObserver: class { observe() {} }, openEnterpriseConnection() {},
    setTimeout(fn, ms) { idleJob = { fn, ms }; return idleJob },
    clearTimeout(job) { if (job && idleJob === job) idleJob = undefined },
  })
  controls['enterprise-publication-entry'] = element()
  runInNewContext(segment('function initSidebarOverlay() {', "  const sidebar = document.getElementById('ui-sidebar')") + '} initSidebarOverlay()', context)
  assert.equal(idleJob.ms, 2200)
  const opening = sidebar.listeners.click()
  assert.equal(idleJob, undefined, 'a direct click cancels the speculative request')
  assert.equal(progress.hidden, false)
  assert.match(progress.textContent, /DSH 工作区/)
  assert.equal(back.disabled, true)
  await sidebar.listeners.click()
  assert.equal(calls.filter(x => x === 'sidebar').length, 1)
  toggle.reject(new Error('denied'))
  await opening
  assert.equal(progress.hidden, false)
  assert.match(progress.textContent, /DSH 工作区未打开，请重试/)
  assert.equal(sidebar.disabled, false)
  assert.equal(back.disabled, false)
  assert.equal(statuses.at(-1)[1], true)
  bridge.toggleAccount = async () => true
  await sidebar.listeners.click()
  assert.equal(progress.hidden, true)
  assert.equal(progress.textContent, '')
})

const verified = {
  ui_revision: 'current',
  authentication: { email_verified: true },
  configuration_conflict: false,
  role: 'owner',
  capabilities: { erpnext_status: true },
  workbench: {
    personal: ['products', 'records', 'orders', 'workflows', 'deliveries', '/admin/'],
    server: ['console', 'groups', 'credentials', 'login-security'],
    agents: ['server-operations'],
  },
}

test('Personal role startup overlaps only the first fresh reads and denies interrupted authority', async () => {
  const { createAssistantProvider } = require('../enterprise-dsh/assistant-provider.cjs')
  const origin = 'https://enterprise.fixture.test'
  const revision = 'a'.repeat(64)
  for (const scenario of ['abort', 'lost-session', 'changed-revision', 'failed-reads', 'local-owner']) {
    const controller = new AbortController()
    let owns = true
    const scope = Promise.withResolvers(), policy = Promise.withResolvers()
    const calls = []
    const session = { fetch(url) {
      const scopeRead = url === origin + '/enterprise/workbench/assistant-scope/'
      calls.push(scopeRead ? 'scope' : 'policy')
      return scopeRead ? scope.promise : policy.promise
    } }
    const provider = createAssistantProvider({
      origin, session, localOwner: scenario === 'local-owner', ownsSession: () => owns,
      profileBase: tmpdir(), runtime: { root: __dirname }, launchHost: () => assert.fail('unauthorized startup'),
    })
    const pending = provider.open({ origin, session, mode: 'personal', sceneId: 'products',
      panelId: 'native-chat', roleId: 'product', generation: 1, policyRevision: revision,
      signal: controller.signal, authorizeGuest: () => true, authorizeRequest: () => true })
    assert.deepEqual(calls, scenario === 'local-owner' ? ['scope'] : ['scope', 'policy'])
    if (scenario === 'failed-reads') {
      scope.reject(new Error('scope unavailable'))
      policy.reject(new Error('policy unavailable'))
      await assert.rejects(pending, /unavailable/)
      continue
    }
    policy.resolve(Response.json({ ...verified, ui_revision: revision }))
    await new Promise(resolve => setImmediate(resolve))
    if (scenario === 'abort') controller.abort()
    if (scenario === 'lost-session') owns = false
    scope.resolve(Response.json({ scope: 'b'.repeat(64),
      revision: ['changed-revision', 'local-owner'].includes(scenario) ? 'c'.repeat(64) : revision }))
    assert.equal(await pending, null)
    assert.deepEqual(calls, scenario === 'local-owner' ? ['scope'] : ['scope', 'policy'])
  }
})

test('Local Owner switch is owner-only, rechecks policy and keeps a failed successor attempt in place', async t => {
  const Module = require('node:module')
  const originalLoad = Module._load
  Module._load = function(request, parent, isMain) {
    if (request === 'electron') return { app: { getPath: () => tmpdir() }, Menu: { buildFromTemplate: items => ({ popup() { return items } }) }, screen: {} }
    return originalLoad.call(this, request, parent, isMain)
  }
  let openEnterpriseWorkbench
  try { ({ openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs')) }
  finally { Module._load = originalLoad }
  class Contents extends EventEmitter {
    constructor() {
      super()
      this.mainFrame = { url: '' }
      this.handlers = new Map()
      this.ipc = Object.assign(new EventEmitter(), { handle: (key, handler) => this.handlers.set(key, handler) })
    }
    setWindowOpenHandler() {}
    getURL() { return this.mainFrame.url }
    isDestroyed() { return this.closed === true }
    send() {}
    close() { this.closed = true }
    invoke(key, event, ...args) { return this.handlers.get(key)(event, ...args) }
  }
  class Window extends EventEmitter {
    constructor() {
      super()
      this.webContents = new Contents()
      this.contentView = { addChildView() {}, removeChildView() {} }
    }
    async loadFile(file) { this.webContents.mainFrame.url = pathToFileURL(file).href }
    getContentBounds() { return { width: 1200, height: 800 } }
    isDestroyed() { return this.closed === true }
    show() {}
    destroy() { this.closed = true; this.emit('closed') }
  }
  const opened = []
  let policy = { ...verified, authentication: { windows_local_owner: true, email_verified: false } }
  assert.equal(projectWorkbench(policy, 'personal'), null)
  assert.equal(projectWorkbench(policy, 'server'), null)
  assert.equal(projectWorkbench(verified, 'personal', true), null)
  assert.ok(projectWorkbench(policy, 'server', true))
  let reads = 0
  const session = { fetch: async () => { reads++; return Response.json(policy) } }
  const create = async onEditionSwitch => {
    const win = await openEnterpriseWorkbench({ BrowserWindow: Window, WebContentsView: class {},
      origin: 'http://127.0.0.1:27417', session, mode: 'personal', requireOwner: true,
      localOwnerEdition: true, onEditionSwitch,
      editLocalProvider: async ({ operation, current, revision }) => {
        assert.equal(current(), true)
        assert.equal(revision, verified.ui_revision)
        return { configured: operation === 'set', ignored: true }
      } })
    if (win) opened.push(win)
    return win
  }
  let transitions = []
  let win = await create(async mode => { transitions.push(mode); return false })
  assert.ok(win)
  const event = { sender: win.webContents, senderFrame: win.webContents.mainFrame }
  assert.equal((await win.webContents.invoke('enterprise-dsh:scenes', event)).localOwnerEdition, true)
  const provider = 'enterprise-dsh:local-owner-provider'
  assert.equal(await win.webContents.invoke(provider, { ...event, senderFrame: {} }, 'describe'), null)
  assert.equal(await win.webContents.invoke(provider, event, 'read'), null)
  assert.equal(await win.webContents.invoke(provider, event, 'set', 'invalid value'), null)
  assert.deepEqual(await win.webContents.invoke(provider, event, 'describe'), { configured: false })
  assert.deepEqual(await win.webContents.invoke(provider, event, 'set', 'fixture'), { configured: true })
  assert.deepEqual(await win.webContents.invoke(provider, event, 'unset'), { configured: false })
  assert.equal(await win.webContents.invoke('enterprise-dsh:local-owner-switch', event, 'server'), false)
  assert.deepEqual(transitions, ['server'])
  assert.equal(win.isDestroyed(), false, 'failed successor leaves current workbench active')
  assert.equal(await win.webContents.invoke('enterprise-dsh:local-owner-switch', event, 'personal'), false, 'wrong target is rejected')
  win.destroy()

  transitions = []
  win = await create(async mode => { transitions.push(mode); return true })
  const switchEvent = { sender: win.webContents, senderFrame: win.webContents.mainFrame }
  const readsBeforeSwitch = reads
  assert.equal(await win.webContents.invoke('enterprise-dsh:local-owner-switch', switchEvent, 'server'), true)
  assert.equal(reads - readsBeforeSwitch, 1, 'the current Personal owner policy was re-read before transition')
  assert.deepEqual(transitions, ['server'])
  assert.equal(win.enterpriseWorkbenchCloseReason, 'edition-switch')
  assert.equal(win.isDestroyed(), true)

  policy = { ...verified, role: 'registrar', workbench: { ...verified.workbench, personal: ['records'] } }
  assert.equal(await create(async () => assert.fail('A non-owner must never receive the Local Owner shell')), null)
  for (const candidate of opened) if (!candidate.isDestroyed()) candidate.destroy()
  t.after(() => { for (const candidate of opened) if (!candidate.isDestroyed()) candidate.destroy() })
})

test('staged DSH tools expose Local Owner mode switches only when the authenticated edition flag is present', async t => {
  const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
  const destination = mkdtempSync(path.join(tmpdir(), 'tl-local-owner-menu-'))
  t.after(() => rmSync(destination, { recursive: true, force: true }))
  stageRenderer(destination)
  const source = readFileSync(path.join(destination, 'replica-ui/renderer.js'), 'utf8')
  assert.match(source, /enterpriseLocalOwnerEdition = config\.localOwnerEdition === true/)
  assert.match(source, /type: 'password', autocomplete: 'off'/)
  assert.match(source, /enterprisePersonalConnection \|\| localBusiness/)
  assert.match(source, /'DeepSeek API Key'.*showLocalOwnerProvider/)
  assert.match(source, /enterpriseLocalOwnerEdition \? \[/)
  assert.match(source, /enterpriseLocalOwnerServer = enterpriseLocalOwnerEdition && config\.mode === 'server'/)
  assert.match(source, /enterpriseLocalOwnerServer \? '老板工作台' : '服务器管理'/)
  assert.match(source, /switchLocalOwnerEdition\(\)/)
  assert.match(source, /window\.enterpriseWorkbench\.switchLocalOwnerEdition\(target\)/)
  const entry = readFileSync(path.join(destination, 'source-entry.html'), 'utf8')
  assert.doesNotMatch(entry, /enterprise-owner-management|enterprise-all-scenes/)
  assert.doesNotMatch(source, /getElementById\('enterprise-owner-management'\)/)

  const style = readFileSync(path.join(destination, 'replica-ui/local-files-ui.css'), 'utf8')
  assert.match(style, /\.tl-owner-provider \.tl-key-actions\s*\{[^}]*flex-wrap:wrap/)
  assert.match(style, /\.tl-owner-provider :focus-visible/)
  assert.match(style, /\.tl-owner-provider :disabled/)
  const make = (tag, cls, textContent) => ({
    tag, textContent, isConnected: true, children: [],
    append(...nodes) { this.children.push(...nodes) },
    setAttribute(name, value) { this[name] = value },
    addEventListener(name, fn) { this[name] = fn },
  })
  const body = make('div')
  const ops = []
  const openProvider = (target, hasExit) => runInNewContext(source.slice(source.indexOf('function showLocalOwnerProvider()'),
    source.indexOf('function switchLocalOwnerEdition()')) + '\nshowLocalOwnerProvider', {
    enterpriseApplicationMenus: true, enterpriseOwnerQuit: hasExit,
    make, el: (tag, cls, ...children) => ({ tag, children }), openModal: (_, render) => render(target),
    window: { enterpriseWorkbench: { async localOwnerProvider(op) {
      if (!hasExit) return { configured: false }
      ops.push(op)
      if (ops.length === 4) throw new Error('unavailable')
      return { configured: op === 'set' }
    } } },
  })
  const isolated = make('div')
  openProvider(isolated, false)()
  const isolatedHint = isolated.children[0].children[3].textContent
  assert.match(isolatedHint, /彻底退出织贸再打开/)
  assert.doesNotMatch(isolatedHint, /应用 \/ 编辑|托盘/)
  openProvider(body, true)()
  const [form] = body.children
  const [scope, heading, input, hint, controls] = form.children
  const [label, status] = heading.children
  const [remove, save] = controls.children
  assert.equal(label.tag, 'label')
  assert.equal(label.htmlFor, input.id)
  assert.equal(input.type, 'password')
  assert.equal(input.autocomplete, 'off')
  assert.equal(input['aria-describedby'], scope.id + ' ' + hint.id)
  assert.match(scope.textContent, /当前老板账号.*Windows/)
  assert.match(hint.textContent, /「工作台工具」→「应用 \/ 编辑」.*「退出织贸…」.*仅收至托盘不会生效/)
  assert.equal(status.role, 'status')
  assert.ok(input.disabled && save.disabled && remove.disabled)
  await new Promise(resolve => setImmediate(resolve))
  assert.ok(!input.disabled && !save.disabled && remove.disabled)
  input.value = 'fixture'
  form.submit({ preventDefault() {} })
  assert.equal(input.value, '')
  assert.ok(input.disabled && save.disabled && remove.disabled)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(status.textContent, '本机已保存')
  assert.equal(remove.disabled, false)
  remove.click()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(status.textContent, '已移除')
  assert.ok(remove.disabled)
  assert.deepEqual(ops, ['describe', 'set', 'unset'])
  input.value = 'fixture'
  form.submit({ preventDefault() {} })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(input.value, '')
  assert.match(status.textContent, /暂不可用/)
  assert.ok(input.disabled && save.disabled && remove.disabled)
})

test('Server scene switches restore a verified overview and reject stale views before exposure', async t => {
  const Module = require('node:module')
  const load = Module._load
  t.mock.method(Module, '_load', function (id, parent, isMain) {
    if (id === 'electron' && parent?.filename.includes(path.sep + 'enterprise-dsh' + path.sep)) {
      return { Menu: { buildFromTemplate: items => ({ popup() { return items } }) }, app: { quit() {}, getPath: () => tmpdir() } }
    }
    return load.call(this, id, parent, isMain)
  })
  const { openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs')
  class Contents extends EventEmitter {
    ipc = Object.assign(new EventEmitter(), { handle() {} })
    mainFrame = {}
    loadCount = 0
    failNextBlank = false
    setWindowOpenHandler() {}
    isDestroyed() { return this.closed === true }
    getURL() { return this.mainFrame.url }
    async loadURL(url) {
      this.loadCount++
      if (url === 'about:blank' && this.failNextBlank) {
        this.failNextBlank = false
        throw new Error('simulated blank navigation failure')
      }
      this.mainFrame.url = url
      this.emit('dom-ready')
    }
    async executeJavaScript() {}
    close() { this.closed = true; this.emit('destroyed') }
    send(name, ...args) { this.emit(name, ...args) }
  }
  class Window extends EventEmitter {
    webContents = new Contents()
    views = []
    contentView = {
      addChildView: view => { if (!this.views.includes(view)) this.views.push(view) },
      removeChildView: view => { this.views = this.views.filter(item => item !== view) },
    }
    constructor() { super() }
    async loadFile(file) { this.webContents.mainFrame.url = pathToFileURL(file).href }
    destroy() { this.closed = true; this.emit('closed') }
    isDestroyed() { return this.closed === true }
    getContentBounds() { return { width: 1200, height: 800 } }
    show() {}
  }
  class View {
    webContents = new Contents()
    setBounds(bounds) { this.bounds = bounds }
    setVisible(visible) { this.visible = visible }
  }
  let policy = { ...verified, workbench: { ...verified.workbench, server: ['console', 'groups', 'accounts', 'permissions'] } }
  const session = { fetch: async () => Response.json(policy) }
  const win = await openEnterpriseWorkbench({
    BrowserWindow: Window, WebContentsView: View, origin: 'https://example.test', session, mode: 'server',
  })
  t.after(() => { if (!win.isDestroyed()) win.destroy() })
  const { ipc, mainFrame } = win.webContents
  const local = { senderFrame: mainFrame }
  const tick = () => new Promise(resolve => setImmediate(resolve))
  const activate = id => ipc.emit('enterprise-dsh:active-local-scene', local, id)
  const generations = new Map()
  const ready = []
  win.webContents.on('enterprise-dsh:panel-ready', (id, generation) => ready.push([id, generation]))
  const place = id => {
    const generation = (generations.get(id) || 0) + 1
    generations.set(id, generation)
    ipc.emit('enterprise-dsh:place', local, [id, [0, 0, 600, 600], generation])
    return generation
  }
  const remove = (id, reason, generation = generations.get(id)) =>
    ipc.emit('enterprise-dsh:remove', local, id, reason, generation)

  activate('console')
  assert.equal(place('console'), 1)
  await tick()
  const [consoleView] = win.views
  assert.equal(consoleView.webContents.getURL(), 'https://example.test/enterprise/console/panes/overview/')
  assert.ok(ready.some(([id, generation]) => id === 'console' && generation === 1))
  ipc.emit('enterprise-dsh:place', local, ['console', [0, 0, 600, 600], 1])
  assert.equal(ready.filter(([id, generation]) => id === 'console' && generation === 1).length, 1,
    'repeated placement does not resend readiness for the same renderer generation')

  activate('groups')
  remove('console', 'scene-change')
  await tick()
  assert.ok(!win.views.includes(consoleView) && !consoleView.visible, 'detached during inactivity')
  assert.ok(consoleView.webContents.getURL().endsWith('/panes/overview/'))
  assert.equal(consoleView.webContents.isDestroyed(), false)
  const selectSibling = []
  win.webContents.on('enterprise-dsh:access-tab', (...args) => selectSibling.push(args))
  ipc.emit('enterprise-dsh:place', local, ['groups', null, 1, true])
  await tick()
  assert.equal(win.views.length, 0, 'the inactive group tab must not load a second directory')
  place('members')
  await tick()
  const directory = win.views.find(view => view.webContents.getURL()?.endsWith('/panes/members/'))
  assert.ok(directory)
  const navigate = async (path, blocked) => {
    let prevented = false
    directory.webContents.emit('will-navigate', { preventDefault() { prevented = true } }, 'https://example.test' + path)
    await tick()
    assert.equal(prevented, blocked, path)
  }
  await navigate('/enterprise/console/panes/permissions/?user=4&q=private#permissions', true)
  assert.deepEqual(selectSibling, [['groups', 1]], 'a permitted link can still select the unloaded sibling')
  assert.equal(win.views.length, 1, 'wait for the renderer to confirm visible bounds')
  place('groups')
  await tick()
  const groupsView = win.views.find(view => view !== directory)
  assert.ok(groupsView)
  assert.equal(groupsView.webContents.getURL(), 'https://example.test/enterprise/console/panes/permissions/?user=4')
  assert.equal(groupsView.webContents.loadCount, 1, 'a link into a new tab loads only the requested permission scope')
  await navigate('/enterprise/console/panes/permissions/?user=5&q=private#permissions', true)
  assert.equal(groupsView.webContents.getURL(), 'https://example.test/enterprise/console/panes/permissions/?user=5')
  assert.equal(groupsView.webContents.loadCount, 2)
  assert.deepEqual(selectSibling, [['groups', 1]], 'an already visible permissions tab follows the link directly')
  assert.ok(directory.webContents.getURL().endsWith('/panes/members/'))
  await navigate('/enterprise/console/people/accounts/new/?from_group=2', false)
  await navigate('/admin/auth/user/add/', true)
  await navigate('/enterprise/business/quotation-sourcing/', true)
  await navigate('/enterprise/workbench/panes/overview/', true)
  await navigate('/enterprise/console/panes/groups/', true)
  assert.equal(groupsView.webContents.getURL(), 'https://example.test/enterprise/console/panes/groups/')
  remove('members', 'discard')

  activate('console')
  remove('groups', 'scene-change')
  const consoleGeneration = place('console')
  await tick()
  assert.ok(win.views.includes(consoleView), 'the existing view container is reused')
  assert.equal(consoleView.webContents.getURL(), 'https://example.test/enterprise/console/panes/overview/')
  assert.equal(consoleView.webContents.loadCount, 1, 'authorized return avoids a second document load')
  assert.ok(ready.some(([id, generation]) => id === 'console' && generation === consoleGeneration))
  ipc.emit('enterprise-dsh:place', local, ['console', [0,0,200,200], 1])
  assert.equal(consoleView.bounds.width, 600, 'a stale placement cannot hijack a restored surface')
  remove('console', 'discard', 1)
  assert.equal(consoleView.webContents.isDestroyed(), false, 'a stale removal cannot discard the remounted generation')

  activate('groups')
  place('groups')
  await tick()
  assert.ok(win.views.includes(groupsView), 'fresh authorization restores the group view')
  activate('console')
  groupsView.webContents.mainFrame.url = 'https://example.test/enterprise/console/people/accounts/new/'
  remove('groups', 'scene-change')
  place('console')
  await tick()
  activate('groups')
  place('groups')
  await tick()
  const replacementGroupsView = win.views.find(view => view !== consoleView)
  assert.notEqual(replacementGroupsView, groupsView, 'an editor is never restored as a group permission view')
  assert.equal(groupsView.webContents.isDestroyed(), true)
  assert.equal(replacementGroupsView.webContents.getURL(), 'https://example.test/enterprise/console/panes/groups/')

  remove('console', 'discard')
  assert.equal(consoleView.webContents.isDestroyed(), true, 'explicit disposal destroys the cached view')

  policy = { ...policy, ui_revision: 'changed' }
  activate('console')
  remove('groups', 'scene-change')
  place('console')
  activate('groups')
  place('groups')
  await tick()
  await tick()
  assert.equal(win.isDestroyed(), true, 'changed authorization closes before the parked page is shown')
  assert.equal(replacementGroupsView.webContents.loadCount, 1, 'changed authorization prevents any return navigation')
  assert.equal(replacementGroupsView.webContents.isDestroyed(), true)
  assert.equal(win.views.includes(replacementGroupsView), false)
})

test('Workbench policy retries transient failures, preserves an open Server on outages and closes on denial', async () => {
  const Module = require('node:module')
  const originalLoad = Module._load
  Module._load = function(request, parent, isMain) {
    if (request === 'electron') return { app: { getPath: () => 'C:/synthetic' }, screen: {}, clipboard: {} }
    return originalLoad.call(this, request, parent, isMain)
  }
  let openEnterpriseWorkbench
  try { ({ openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs')) }
  finally { Module._load = originalLoad }
  class Contents extends EventEmitter {
    constructor() {
      super()
      this.mainFrame = { url: '' }
      this.ipc = Object.assign(new EventEmitter(), { handle(name, fn) { this[name] = fn } })
    }
    setWindowOpenHandler() {}
    getURL() { return this.mainFrame.url }
    isDestroyed() { return this.closed === true }
    send() {}
    close() { this.closed = true }
  }
  class Window extends EventEmitter {
    constructor() {
      super()
      this.webContents = new Contents()
      this.contentView = { addChildView() {}, removeChildView() {} }
    }
    async loadFile(file) { this.webContents.mainFrame.url = pathToFileURL(file).href }
    getContentBounds() { return { width: 1200, height: 800 } }
    isDestroyed() { return this.closed === true }
    isVisible() { return true }
    isMinimized() { return false }
    show() {}
    destroy() { this.closed = true; this.emit('closed') }
  }
  const policy = { ...verified, workbench: { ...verified.workbench, personal: ['records'] } }
  async function openWith(statuses, options = {}) {
    const responses = [...statuses]
    let requests = 0
    const session = { async fetch(url) {
      requests++
      const response = responses.shift() ?? { status: 200 }
      if (response instanceof Error) throw response
      const status = typeof response === 'number' ? response : response.status
      return { ...response, status, ok: status === 200, url, json: response.json ?? (async () => policy) }
    } }
    const win = await openEnterpriseWorkbench({ BrowserWindow: Window, WebContentsView: class {},
      origin: 'https://example.test', session, mode: 'personal', ...options })
    return { win, requests }
  }
  let opened = 0
  const home = 'https://example.test/enterprise/'
  const serverOptions = { mode: 'server', openClientEndpoint: async () => { opened++; return true },
    parent: Object.assign(new EventEmitter(), { isDestroyed: () => false, webContents: { getURL: () => home, mainFrame: { url: home } } }) }
  const click = win => win.webContents.ipc['enterprise-dsh:server-connection']({
    sender: win.webContents, senderFrame: win.webContents.mainFrame,
  })
  const network = new Error('net::ERR_CONNECTION_RESET')
  for (const transient of [503, network]) {
    const { win } = await openWith([200, transient, transient, 200, 403], serverOptions)
    const initial = opened
    assert.equal(await click(win), false)
    assert.equal(opened, initial, 'no privileged action during outage')
    assert.equal(win.isDestroyed(), false)
    assert.equal(await click(win), true)
    assert.equal(opened, initial + 1)
    assert.equal(await click(win), false)
    assert.equal(win.enterpriseWorkbenchCloseReason, 'authorization-changed')
    assert.equal(win.isDestroyed(), true)
  }
  const brokenBody = error => ({ status: 200, json: async () => { throw error } })
  const { win: interrupted } = await openWith([200, brokenBody(new Error('net::ERR_INCOMPLETE_CHUNKED_ENCODING')), 200], serverOptions)
  const before = opened
  assert.equal(await click(interrupted), false)
  assert.equal(opened, before)
  assert.equal(interrupted.isDestroyed(), false)
  assert.equal(await click(interrupted), true)
  interrupted.destroy()
  for (const denied of [302, 401, new Error('net::ERR_UNSAFE_REDIRECT'), brokenBody(new SyntaxError('Invalid JSON'))]) {
    const { win } = await openWith([200, denied], serverOptions)
    assert.equal(await click(win), false)
    assert.equal(win.isDestroyed(), true)
  }
  assert.equal((await openWith([503, 503], serverOptions)).win, null)
  for (const transient of [503, network]) {
    const { win } = await openWith([200, transient, transient, 200, 403])
    assert.equal(await win.recheckBeforeRestore(), false)
    assert.equal(win.isDestroyed(), false, 'temporary outage preserves the personal window')
    assert.equal(await win.recheckBeforeRestore(), true)
    assert.equal(await win.recheckBeforeRestore(), false)
    assert.equal(win.isDestroyed(), true, 'explicit denial still closes the window')
  }
  const recovered = await openWith([530, 200])
  assert.ok(recovered.win)
  assert.equal(recovered.requests, 2)
  recovered.win.destroy()
  const persistent = await openWith([530, 530])
  assert.equal(persistent.win, null)
  assert.equal(persistent.requests, 2)
  for (const status of [401, 403, 302]) {
    const denied = await openWith([status, 200])
    assert.equal(denied.win, null, `HTTP ${status}`)
    assert.equal(denied.requests, 1, `HTTP ${status} must not retry`)
  }
  const redirected = await openWith([{ status: 530, redirected: true }, { status: 200 }])
  assert.equal(redirected.win, null)
  assert.equal(redirected.requests, 1, 'a redirected response must not retry')
})

function checkDetachedAppearance(directory, root, child) {
  // A detached scene's title bar and tabs belong to its own renderer, not
  // the embedded business view. Use the real staged shell and preload.
  const staged = path.join(directory, 'staged')
  require('../enterprise-dsh/stage-renderer.cjs').stageRenderer(staged)
  const source = readFileSync(path.join(staged, 'replica-ui/renderer.js'), 'utf8')
  const bridge = new EventEmitter()
  bridge.send = (key, ...args) => child.ipc.emit(key, child.event(), ...args)
  let workbench
  runInNewContext(readFileSync(require.resolve('../enterprise-dsh/preload.cjs'), 'utf8'), {
    require: () => ({ ipcRenderer: bridge, contextBridge: { exposeInMainWorld(key, api) { workbench = api } } }),
  })
  const changes = []
  const motion = enabled => root.ipc.emit('enterprise-dsh:motion', root.event(), enabled)
  motion(false)
  child.on('enterprise-dsh:panel-appearance', delta => {
    changes.push(delta)
    bridge.emit('enterprise-dsh:panel-appearance', {}, delta)
  })
  const resize = scale => root.ipc.emit('enterprise-dsh:theme', root.event(), {
    colorScheme: 'dark', scale, palette: accountThemeSnapshot('dark').palette,
  })
  resize(1.1)
  child.ipc.emit('enterprise-dsh:watch-panel-appearance', { senderFrame: { ...child.mainFrame } })
  assert.deepEqual(changes, [], 'only the Workbench top frame can subscribe')
  const sizes = new Map()
  const writes = []
  let reduced
  let unload
  const window = { enterpriseWorkbench: workbench, addEventListener(key, callback) {
    if (key === 'unload') unload = callback
  } }
  const section = (start, end) => source.slice(source.indexOf(start), source.indexOf(end))
  runInNewContext(section('const UI_SCALE_KEY =', 'function publishEnterprisePaneTheme(')
    + section('function applyUiScale(value) {', 'function ensureScaleOption(')
    + section('function initUiPreferences() {', 'const THEME_KEY =') + '\ninitUiPreferences()', {
    window, document: {
      body: { classList: { contains: name => name === 'solo' } },
      documentElement: { style: { setProperty: (key, value) => sizes.set(key, value) },
        classList: { toggle(key, state) { if (key === 'reduce-motion') reduced = state } },
        dataset: { theme: 'dark' } },
    },
    currentThemeMode: () => 'dark', publishEnterprisePaneTheme: () => writes.push('theme'),
    localStorage: { getItem: () => '1', setItem: key => writes.push(key) }, requestAnimationFrame() {},
  })
  const tabSize = () => sizes.get('--ui-font-tab-size')
  assert.equal(tabSize(), '14px', 'detached tabs catch up even when the parent changed before the child was ready')
  assert.equal(reduced, true, 'ignore stale motion-on setting in detached storage')
  motion(true)
  assert.equal(reduced, false, 'the detached scene can animate again')
  motion(true)
  motion('off')
  child.ipc.emit('enterprise-dsh:motion', child.event(), false)
  root.ipc.emit('enterprise-dsh:motion', { senderFrame: { ...root.mainFrame } }, false)
  assert.equal(reduced, false)
  resize(1.1)
  resize(0.9)
  assert.equal(tabSize(), '12px')
  assert.equal(sizes.get('--ui-panel-header-height'), '26px')
  resize(9)
  resize(1)
  assert.equal(tabSize(), '13px')
  motion(false)
  assert.equal(reduced, true)
  assert.deepEqual(changes, [{ scale: 1.1, motion: false }, { motion: true },
    { scale: 0.9 }, { scale: 1 }, { motion: false }])
  assert.deepEqual(writes, [], 'a detached window must not overwrite the main preferences')
  unload()
  assert.equal(bridge.listenerCount('enterprise-dsh:panel-appearance'), 0)
  const replayed = []
  const off = workbench.onPanelAppearance(delta => replayed.push(delta))
  assert.deepEqual(replayed, [{ scale: 1, motion: false }], 'a reloaded shell receives both preferences')
  off()
}

test('Personal and Server synchronize their own lazy Account and detached Workbench themes', async t => {
  const { openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs')
  const message = 'enterprise-dsh:account-theme-state'
  const publish = 'source-shell:themePublish'
  const complete = 'source-shell:themePreferenceResult'
  const preference = 'source-shell:theme-preference-event'
  class Contents extends EventEmitter {
    mainFrame = {}
    handlers = new Map()
    ipc = Object.assign(new EventEmitter(), { handle: (key, handler) => this.handlers.set(key, handler) })
    event() { return { sender: this, senderFrame: this.mainFrame } }
    invoke(key, ...args) { return this.handlers.get(key)(this.event(), ...args) }
    send(key, ...args) { this.emit(key, ...args) }
    setWindowOpenHandler() {}
    isDestroyed() { return this.closed === true }
    focus() {}
    close() { this.closed = true }
  }
  const windows = []
  class Window extends EventEmitter {
    webContents = new Contents()
    contentView = { addChildView() {}, removeChildView() {} }
    constructor(options) { super(); this.options = options; windows.push(this) }
    async loadFile(file, { query }) {
      const url = pathToFileURL(file)
      if (query) url.search = new URLSearchParams(query)
      this.webContents.mainFrame.url = url.href
    }
    destroy() { this.closed = true; this.emit('closed') }
    isDestroyed() { return this.closed === true }
    getContentBounds() { return { width: 1200, height: 800 } }
    show() { this.shown = true }
    focus() { this.focused = true }
  }
  const mainFrameURL = 'dsh-app://app/'
  const accounts = []
  let accountCreated
  class AccountView {
    webContents = new Contents()
    mount = Promise.withResolvers()
    constructor() {
      accounts.push(this.webContents)
      this.webContents.loadURL = async url => {
        this.webContents.mainFrame.url = url
        await this.mount.promise
        const descriptor = await this.webContents.invoke('dsh-desktop:native-surface-descriptor')
        await this.webContents.invoke('dsh-desktop:native-surface-mounted', descriptor)
      }
      accountCreated(this)
    }
    setBounds() {}
    setVisible(visible) { this.visible = visible }
  }
  const sessionFromPartition = () => Object.assign(new EventEmitter(), {
    protocol: { handle() {}, unhandle() {} },
    webRequest: { onBeforeRequest() {}, onBeforeSendHeaders() {} },
    setPermissionRequestHandler() {}, setPermissionCheckHandler() {},
  })
  let policyReads = 0, scopeReads = 0, scopeValid = true
  const nativeAccount = {
    ownsSession: () => true,
    pluginNavigation: true,
    open: async ({ signal, authorize }) => ({
      transport: { signal }, frontendRoot: __dirname, preloadPath: path.join(__dirname, 'fixture-preload.cjs'),
      isCurrent: () => !signal.aborted, verify: async () => {
        if (!await authorize()) return false
        scopeReads++
        return scopeValid && !signal.aborted
      },
    }),
  }
  for (const mode of ['personal', 'server']) {
    await t.test(mode, async t => {
      const directory = mkdtempSync(path.join(tmpdir(), 'tl-account-theme-restart-'))
      t.after(() => rmSync(directory, { recursive: true, force: true }))
      const themePath = path.join(directory, mode + '-scope.json')
      const otherPath = path.join(directory, mode + '-other-scope.json')
      const record = () => JSON.parse(readFileSync(themePath, 'utf8'))
      async function open(themePreferencePath, policy = verified, panelThemeState, startupPresentation) {
        const win = await openEnterpriseWorkbench({
          BrowserWindow: Window, WebContentsView: AccountView, origin: 'https://example.test', mode, nativeAccount,
          themePreferencePath, panelThemeState, startupPresentation,
          session: { fetch: async () => {
            policyReads++
            return { ok: true, json: async () => policy }
          } }, sessionFromPartition,
        })
        t.after(() => { if (!win.isDestroyed()) win.destroy() })
        return win
      }
      await t.test('detached scenes inherit the secondary display without taking focus', async () => {
        const placed = []
        const area = { x: 2048, y: 16, width: 1280, height: 800 }
        const secondary = {
          options: () => area,
          show: child => placed.push(child),
        }
        const owner = await open(otherPath, verified, undefined, secondary)
        const sender = owner.webContents
        const id = (await sender.invoke('enterprise-dsh:scenes')).scenes[0].id
        assert.equal(await sender.invoke('enterprise-dsh:detach', id), true)
        const child = windows.at(-1)
        assert.notEqual(child, owner)
        assert.deepEqual(placed, [owner, child])
        for (const [key, value] of Object.entries(area)) assert.equal(child.options[key], value)
        assert.equal(await sender.invoke('enterprise-dsh:detach', id), true)
        assert.equal(windows.at(-1), child)
        assert.ok(!child.shown && !child.focused)
        owner.destroy()
        assert.ok(child.isDestroyed())
      })
      const count = accounts.length
      const first = await open(themePath)
      assert.equal((await first.webContents.invoke('enterprise-dsh:scenes')).initialAccountTheme, undefined)
      assert.equal(await first.webContents.invoke('enterprise-dsh:set-account-theme', 'light'), 'queued')
      assert.equal(await first.webContents.invoke('enterprise-dsh:set-account-theme', 'dark'), 'queued')
      assert.deepEqual(record(), { preference: null, pending: 'dark' })
      first.destroy()
      const unrelated = await open(otherPath)
      assert.equal((await unrelated.webContents.invoke('enterprise-dsh:scenes')).initialAccountTheme, undefined)
      unrelated.destroy()
      const win = await open(themePath)
      const root = win.webContents
      const bootstrap = await root.invoke('enterprise-dsh:scenes')
      assert.deepEqual(bootstrap.initialAccountTheme, { preference: 'dark' })
      const scene = bootstrap.scenes[0].id
      assert.equal(accounts.length, count)
      assert.equal(await root.invoke('enterprise-dsh:detach', scene), true)
      assert.equal(windows.at(-1).shown, true)
      assert.equal(windows.at(-1).focused, true)
      const child = windows.at(-1).webContents
      assert.equal(await child.invoke('enterprise-dsh:set-account-theme', 'light'), false)
      checkDetachedAppearance(directory, root, child)
      const received = []
      child.on(message, value => received.push(value))
      const created = new Promise(resolve => { accountCreated = resolve })
      const opening = root.invoke('enterprise-dsh:account')
      const view = await created
      const account = view.webContents
      const before = [policyReads, scopeReads]
      for (let i = 1; i <= 2; ++i) {
        await account.invoke('dsh-desktop:native-surface-descriptor')
        assert.equal(policyReads - before[0], i, 'one fresh policy read per bootstrap request')
        assert.equal(scopeReads - before[1], i, 'fresh scope still required')
      }
      const requests = []
      const requested = new EventEmitter()
      account.on(preference, (...args) => { requests.push(args); requested.emit('write', args) })
      const nextWrite = () => new Promise(resolve => requested.once('write', resolve))
      await assert.rejects(account.handlers.get(publish)({
        sender: account, senderFrame: { url: mainFrameURL },
      }, accountThemeSnapshot('light')))
      account.mainFrame.url = 'dsh-app://foreign/'
      await assert.rejects(account.invoke(publish, accountThemeSnapshot('light')))
      account.mainFrame.url = mainFrameURL
      await assert.rejects(account.invoke(publish, { ...accountThemeSnapshot('light'), injected: true }))
      const firstWrite = nextWrite()
      await account.invoke(publish, accountThemeSnapshot('light'))
      view.mount.resolve()
      const [choice, request] = await firstWrite
      await new Promise(resolve => setImmediate(resolve))
      assert.equal(choice, 'dark')
      assert.equal(view.visible, false)
      assert.equal((await child.invoke('enterprise-dsh:get-account-theme')).preference, 'dark')
      await account.invoke(publish, accountThemeSnapshot('dark'))
      assert.equal(view.visible, false)
      assert.equal(received.length, 0)
      assert.equal(await account.invoke(complete, { ...request, generation: request.generation + 1 }, true), false)
      assert.deepEqual(record(), { preference: null, pending: 'dark' })
      assert.equal(await account.invoke(complete, request, true), true)
      assert.deepEqual(record(), { preference: 'dark', pending: null })
      assert.equal(await opening, true)
      assert.equal(view.visible, true)
      assert.equal(received.at(-1).preference, 'dark')
      const failedWrite = nextWrite()
      const refused = root.invoke('enterprise-dsh:set-account-theme', 'system')
      const [, failedRequest] = await failedWrite
      await account.invoke(publish, accountThemeSnapshot('system', 'dark'))
      await account.invoke(complete, failedRequest, false)
      assert.equal(await refused, false)
      assert.equal(received.at(-1).preference, 'dark')
      assert.deepEqual(record(), { preference: 'dark', pending: 'system' })

      assert.equal(await root.invoke('enterprise-dsh:account'), true)
      await account.invoke(publish, accountThemeSnapshot('system', 'dark'))
      await account.invoke(publish, accountThemeSnapshot('system', 'light'))
      assert.equal(received.at(-1).preference, 'system')
      assert.equal(received.at(-1).colorScheme, 'light')
      assert.equal(received.at(-1).palette.header, '#fafafa')
      assert.deepEqual(record(), { preference: 'system', pending: 'system' })
      assert.equal(requests.length, 2)
      assert.equal(await root.invoke('enterprise-dsh:account'), true)
      assert.equal(accounts.length, count + 1)
      assert.equal((await child.invoke('enterprise-dsh:get-account-theme')).preference, 'system')
      assert.equal(bootstrap.pluginNavigation, mode === 'personal')
      assert.equal((await child.invoke('enterprise-dsh:scenes')).pluginNavigation, false)
      assert.equal(await child.invoke('enterprise-dsh:account-plugins'), false)
      assert.equal(await root.invoke('enterprise-dsh:account-plugins', 'arbitrary-package'), false)
      if (mode === 'personal') {
        const pluginRequest = new Promise(resolve => account.once('dsh-desktop:plugin-navigation-request', resolve))
        const openPlugins = root.invoke('enterprise-dsh:account-plugins')
        const payload = await pluginRequest
        assert.deepEqual(Object.keys(payload).sort(), ['action', 'generation', 'requestId'])
        assert.equal(payload.action, 'openList')
        const result = 'dsh-desktop:plugin-navigation-result'
        await assert.rejects(account.handlers.get(result)({ sender: account, senderFrame: { url: mainFrameURL } }, payload, { opened: true }))
        await assert.rejects(account.invoke(result, { ...payload, generation: payload.generation + 1 }, { opened: true }))
        await assert.rejects(account.invoke(result, payload, { opened: true, extra: true }))
        await account.invoke(result, payload, { opened: true })
        assert.equal(await openPlugins, true)
        await assert.rejects(account.invoke(result, payload, { opened: true }))
        const unavailableRequest = new Promise(resolve => account.once('dsh-desktop:plugin-navigation-request', resolve))
        const unavailable = root.invoke('enterprise-dsh:account-plugins')
        await account.invoke(result, await unavailableRequest, { error: 'unavailable' })
        assert.equal(await unavailable, false)
        const limited = await open(otherPath, { ...verified, role: 'registrar' })
        assert.ok(limited)
        const limitedConfig = await limited.webContents.invoke('enterprise-dsh:scenes')
        assert.equal(limitedConfig.registrar, true)
        assert.equal(limitedConfig.pluginNavigation, false)
        assert.deepEqual(limitedConfig.assistantSeats, [])
        assert.equal(await limited.webContents.invoke('enterprise-dsh:assistant-placement', 'center/native-chat', 'open'), null)
        assert.equal(await limited.webContents.invoke('enterprise-dsh:account-plugins'), false)
      } else {
        assert.equal(await root.invoke('enterprise-dsh:account-plugins'), false)
        assert.equal(account.handlers.has('dsh-desktop:plugin-navigation-result'), false)
        assert.equal(await root.invoke('enterprise-dsh:application-menu', 'edit', 10, 20, false), false)
      }
      scopeValid = false
      await assert.rejects(account.invoke('dsh-desktop:native-surface-descriptor'))
      assert.equal(view.visible, false)
      scopeValid = true
      win.destroy()
      await assert.rejects(account.invoke(publish, accountThemeSnapshot('light')))

      // The same dark mode may have different colors in Account and Workbench.
      const presentation = { colorScheme: 'dark', variables: {}, listeners: new Set() }
      const idle = await open(otherPath, verified, presentation)
      const shell = idle.webContents
      const paintPane = colorScheme => shell.ipc.emit('enterprise-dsh:theme', shell.event(), {
        preference: 'system', colorScheme, scale: 1,
        palette: { ...accountThemeSnapshot(colorScheme).palette, header: '#1b2130', panel: '#12141c' },
      })
      paintPane('light')
      const prepared = new Promise(resolve => { accountCreated = resolve })
      shell.ipc.emit('enterprise-dsh:prepare-account', shell.event())
      const guest = await prepared
      const snapshot = accountThemeSnapshot('system', 'light')
      await guest.webContents.invoke(publish, snapshot)
      assert.equal(presentation.variables['--wb-theme-header'], '#1b2130')
      paintPane('light')
      assert.equal(presentation.variables['--wb-theme-panel'], '#12141c')
      paintPane('dark')
      assert.equal(presentation.colorScheme, 'light', 'ignore an obsolete scheme')
      guest.mount.resolve()
      await new Promise(resolve => setImmediate(resolve))
      guest.webContents.emit('destroyed')
      for (const choice of ['dark', 'light']) {
        assert.equal(await shell.invoke('enterprise-dsh:set-account-theme', choice), 'queued')
        assert.deepEqual(await shell.invoke('enterprise-dsh:get-account-theme'), { preference: choice })
      }
      assert.equal(await shell.invoke('enterprise-dsh:set-account-theme', 'system'), 'queued')
      assert.deepEqual(await shell.invoke('enterprise-dsh:get-account-theme'), { preference: 'system' })
      idle.destroy()
      const reopened = await open(otherPath)
      assert.deepEqual(await reopened.webContents.invoke('enterprise-dsh:get-account-theme'), { preference: 'system' })
    })
  }
})

test('trusted policy selects locally fixed routes and separate edition scenes', () => {
  const personal = projectWorkbench(verified, 'personal')
  const server = projectWorkbench(verified, 'server')
  assert.deepEqual(personal.scenes.map(scene => scene.id),
    ['center', 'user-profile', 'products', 'order-production', 'erpnext', 'deliverables', 'agent-center', 'runs'])
  assert.equal(personal.routes.get('center/business-main'), '/enterprise/workbench/panes/overview/')
  assert.equal(personal.routes.get('products/business-main'), '/enterprise/workbench/panes/products/')
  assert.equal(personal.routes.get('user-profile/business-main'), '/enterprise/workbench/panes/sources/')
  assert.equal(personal.routes.get('user-profile/files'), '/enterprise/workbench/panes/files/')
  assert.equal(personal.routes.get('user-profile/preview'), null)
  assert.equal(personal.routes.get('deliverables/business-main'), '/enterprise/workbench/panes/deliverables/')
  assert.equal(personal.routes.get('deliverables/files'), '/enterprise/workbench/panes/files/')
  assert.equal(personal.routes.get('deliverables/preview'), null)
  assert.equal(personal.routes.get('order-production/business-main'), '/enterprise/workbench/panes/orders/')
  assert.equal(personal.routes.get('order-production/files'), '/enterprise/workbench/panes/files/')
  assert.equal(personal.routes.get('order-production/preview'), null)
  assert.equal(personal.routes.get('agent-center/business-main'), '/enterprise/workbench/panes/workflow-canvas/')
  assert.equal(personal.routes.get('agent-center/business-plan'), '/enterprise/workbench/panes/workflow-plan/')
  assert.equal(personal.routes.get('runs/business-main'), '/enterprise/workbench/panes/runs/')
  assert.equal(personal.routes.get('runs/auxiliary'), '/enterprise/workbench/panes/workflow-plan/')
  assert.equal(personal.routes.get('runs/reference'), '/enterprise/workbench/panes/run-reference/')
  const order = personal.scenes.find(scene => scene.id === 'order-production')
  assert.equal(order.label, '订单与生产')
  assert.equal(order.name, '订单跟进')
  assert.equal(personal.scenes.find(scene => scene.id === 'user-profile').name, '资料导入与核对')
  assert.deepEqual(order.panels.filter(panel => !panel.optional).map(({ id, col, row, w, h }) => [id, col, row, w, h]),
    [['business-main', 1, 1, 3, 3], ['files', 4, 1, 1, 2], ['preview', 4, 3, 1, 2], ['native-chat', 1, 4, 3, 1]])
  assert.equal(personal.routes.has('server-operations'), false)
  assert.equal(personal.erpnextStatus, true)
  assert.equal(server.erpnextStatus, false)
  assert.equal(projectWorkbench({ ...verified, role: 'member' }, 'personal').erpnextStatus, false)
  assert.equal(projectWorkbench({ ...verified, capabilities: {} }, 'personal').erpnextStatus, false)
  assert.deepEqual([...server.routes], [
    ['console', '/enterprise/console/panes/overview/'],
    ['groups', '/enterprise/console/panes/groups/'],
    ['credentials', '/enterprise/console/panes/credentials/'],
    ['login-security', '/enterprise/console/login-security/'],
    ['server-operations', '/enterprise/console/panes/assistant/'],
  ])
  assert.equal(server.routes.has('center'), false)
})

test('conflict, unverified session and registrar restrictions fail closed', () => {
  assert.equal(projectWorkbench({ ...verified, configuration_conflict: true }, 'personal'), null)
  assert.equal(projectWorkbench({ ...verified, authentication: {} }, 'personal'), null)
  const registrar = { ...verified, role: 'registrar' }
  assert.equal(projectWorkbench(registrar, 'server'), null)
  const workflowsOnly = { ...verified, workbench: { personal: ['orders', 'workflows'] } }
  const orders = projectWorkbench(workflowsOnly, 'personal')
  assert.equal(orders.routes.get('order-production/files'), '/enterprise/workbooks/')
  assert.equal(orders.routes.has('order-production/preview'), false)
  const registrarWorkbench = projectWorkbench(registrar, 'personal')
  assert.deepEqual(registrarWorkbench.scenes.map(scene => scene.id), ['center'])
  assert.deepEqual([...registrarWorkbench.routes.keys()], ['center/business-main'])
  assert.equal(registrarWorkbench.assistantSeats.size, 0)
})

test('only granted Personal roles appear as optional assistant seats alongside each fixed assistant', () => {
  const policy = { ...verified, workbench: { personal: ['records', 'products'] } }
  const projected = projectWorkbench(policy, 'personal')
  const seats = scene => [...projected.assistantSeats.values()].filter(seat => seat.sceneId === scene)
  assert.deepEqual(seats('products').map(({ id, label, fixed }) => [id, label, fixed]), [
    ['products/native-chat', '商品助手', true], ['products/assistant-center', '中心助手', false],
  ])
  assert.deepEqual(seats('center').map(({ id, label, fixed }) => [id, label, fixed]), [
    ['center/native-chat', '中心助手', true], ['center/assistant-product', '商品助手', false],
  ])
  assert.equal(projectWorkbench({ ...policy, role: 'registrar' }, 'personal').assistantSeats.size, 0)
  assert.equal(projectWorkbench({ ...policy, role: 'member' }, 'personal').assistantSeats.size, 0)
  assert.equal(projectWorkbench(verified, 'server').assistantSeats.size, 0)
  assert.equal(projected.assistantSeats.has('center/assistant-order-production'), false)
})

test('fills missing optional seats from the permitted fixed role catalog', () => {
  const policy = { ...verified, workbench: { personal: ['records', 'products', 'orders', 'deliveries', 'workflows'] } }
  const { assistantSeats } = projectWorkbench(policy, 'personal')
  for (const sceneId of ['center', 'runs']) {
    const seats = [...assistantSeats.values()].filter(seat => seat.sceneId === sceneId)
    assert.deepEqual(seats.filter(seat => !seat.fixed).map(seat => seat.roleId).sort(),
      ['delivery', 'order-production', 'product', 'user-profile'])
    assert.deepEqual(assistantSeats.get(sceneId + '/assistant-order-production'), {
      id: sceneId + '/assistant-order-production', sceneId, panelId: 'assistant-order-production',
      roleId: 'order-production', label: '订单跟进助手', fixed: false,
      nativeTarget: { sceneId: 'order-production', panelId: 'native-chat' },
    })
  }
  assert.equal(assistantSeats.get('center/assistant-product').nativeTarget, undefined)
})

test('Personal hands only the exact currently visible ERPNext Sales Order to the system browser', async t => {
  const { openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs')
  const origin = 'https://enterprise.fixture.test'
  const orderPane = '/enterprise/workbench/panes/orders/'
  const key = "SO/发货'1"
  const query = new URLSearchParams({ order_key: key }).toString()
  const source = origin + orderPane + '?' + query
  const endpoint = origin + '/enterprise/business/api/orders?' + query
  const target = 'https://erp.fixture.test/site/app/sales-order/SO%2F%E5%8F%91%E8%B4%A7%271'
  const purchase = target.replace('/sales-order/', '/purchase-order/')
  const record = { name: key, doctype: 'Sales Order', url: target,
    external_ref: { system: 'erpnext', instance_id: 'erp-fixture', doctype: 'Sales Order', name: key, modified: null } }
  const body = value => ({ ok: true, order: { schema_version: 'order-followup.v1', order_key: key,
    erpnext: { status: 'matched', records: [value] } } })
  let guest, respond = () => Response.json(body(record)), policy = verified
  const requests = [], opened = []
  class Window extends EventEmitter {
    webContents = Object.assign(new EventEmitter(), {
      ipc: Object.assign(new EventEmitter(), { handle() {} }),
      mainFrame: {}, setWindowOpenHandler() {},
    })
    contentView = { addChildView() {}, removeChildView() {} }
    async loadFile(file) { this.webContents.mainFrame.url = pathToFileURL(file).href }
    destroy() { this.closed = true; this.emit('closed') }
    isDestroyed() { return this.closed === true }
    isMinimized() { return false }
    getContentBounds() { return { width: 1200, height: 800 } }
    show() {}
  }
  class View {
    webContents = Object.assign(new EventEmitter(), {
      mainFrame: { frames: [] }, getURL() { return this.mainFrame.url },
      isDestroyed() { return this.closed === true }, close() { this.closed = true },
      async loadURL(url) { this.mainFrame.url = url },
      setWindowOpenHandler(handler) { this.open = handler },
    })
    constructor() { guest = this.webContents }
    setBounds() {}
    setVisible() {}
  }
  const win = await openEnterpriseWorkbench({
    BrowserWindow: Window, WebContentsView: View, origin, mode: 'personal',
    localFilePlatform: { shell: { async openExternal(url) { opened.push(url) } } },
    session: { fetch: async (url, options) => {
      if (url.endsWith('/capabilities/?ui=1')) return Response.json(policy)
      requests.push({ url, options })
      return respond()
    } },
  })
  t.after(() => { if (!win.isDestroyed()) win.destroy() })
  const { ipc, mainFrame } = win.webContents
  const localEvent = { senderFrame: mainFrame }
  const tick = () => new Promise(resolve => setImmediate(resolve))
  const activate = id => ipc.emit('enterprise-dsh:active-local-scene', localEvent, id)
  const place = area => ipc.emit('enterprise-dsh:place', localEvent, ['order-production/business-main', area])
  const click = (url, overrides) => {
    assert.deepEqual(guest.open({ url, frameName: '', referrer: { url: '' }, ...overrides }), { action: 'deny' })
  }
  place([0, 0, 700, 700])
  await tick()
  await guest.loadURL(source)
  click(target)
  await tick()
  assert.equal(requests.length, 0, 'inactive scene')
  activate('order-production')
  click(target)
  await tick()
  assert.deepEqual(opened, [target])
  assert.equal(requests[0].url, endpoint)
  assert.equal(requests[0].options.redirect, 'error')
  assert.equal(requests[0].options.credentials, 'include')
  assert.equal(requests[0].options.cache, 'no-store')
  for (const url of [source + '&order_key=other', source + '&x=1', source + '#other', source.replace(orderPane, '/enterprise/business/orders/')]) {
    await guest.loadURL(url)
    click(target)
  }
  await guest.loadURL(source)
  guest.mainFrame.frames = [{}]
  click(target)
  guest.mainFrame.frames = []
  click(target, { referrer: { url: 'https://foreign.fixture.test/' } })
  click(target, { postBody: {} })
  place(null)
  click(target)
  place([0, 0, 700, 700])
  await tick()
  assert.equal(requests.length, 1)

  click(purchase)
  await tick()
  click(target.replace('erp.fixture.test', 'foreign.fixture.test'))
  await tick()
  const wrong = [
    { ...record, url: purchase, doctype: 'Purchase Order', external_ref: { ...record.external_ref, doctype: 'Purchase Order' } },
    { ...record, external_ref: { ...record.external_ref, name: 'another-order' } },
    { ...record, url: target.replace('https:', 'http:') },
  ]
  for (const candidate of wrong) {
    respond = () => Response.json(body(candidate))
    click(candidate.url)
    await tick()
  }
  respond = () => new Response(null, { status: 403 })
  click(target)
  await tick()
  respond = () => Object.defineProperty(Response.json(body(record)), 'redirected', { value: true })
  click(target)
  await tick()
  assert.deepEqual(opened, [target])

  const stale = Promise.withResolvers()
  respond = () => stale.promise
  click(target)
  await tick()
  guest.emit('did-navigate-in-page', { isMainFrame: true })
  stale.resolve(Response.json(body(record)))
  await tick()
  assert.deepEqual(opened, [target])
  const hidden = Promise.withResolvers()
  respond = () => hidden.promise
  click(target)
  await tick()
  activate('products')
  activate('order-production')
  hidden.resolve(Response.json(body(record)))
  await tick()
  assert.deepEqual(opened, [target])
  const revoked = Promise.withResolvers()
  respond = () => revoked.promise
  click(target)
  await tick()
  policy = { ...verified, ui_revision: 'revoked' }
  revoked.resolve(Response.json(body(record)))
  await tick()
  assert.deepEqual(opened, [target])
  assert.equal(win.isDestroyed(), true)
})


test('workflow editor centers inside the visible native pane in screen DIP and respects the detached parent', () => {
  const source = readFileSync(path.join(__dirname, '../enterprise-dsh/host.cjs'), 'utf8')
  let area = { x: -1600, y: -400, width: 1600, height: 1000 }
  const win = { getContentBounds: () => ({ x: -1400, y: -300, width: 1200, height: 800 }) }
  const ctx = { win, workflowWindow: null, require: () => ({ screen: { getDisplayMatching: () => ({ workArea: area }) } }) }
  const locate = runInNewContext(source.slice(source.indexOf('  function nodeEditorPlacement('),
    source.indexOf('  async function mountPanel(')) + '\nnodeEditorPlacement', ctx)
  const panel = { bounds: { x: 0, y: 0, width: 600, height: 400 }, view: {} }
  const place = (x, y, width, height) => {
    panel.view.getBounds = () => ({ x, y, width, height })
    const result = locate(panel)
    return result && { ...result }
  }
  assert.deepEqual(place(100, 80, 900, 500), { x: -1035, y: -105, width: 370, height: 270 })
  assert.deepEqual(place(80, 20, 320, 245), { x: -1320, y: -280, width: 320, height: 245 })
  assert.deepEqual(place(-200, -100, 500, 330), { x: -1400, y: -300, width: 300, height: 230 })
  assert.deepEqual(place(1150, 760, 80, 80), { x: -480, y: 280, width: 280, height: 220 })
  assert.ok(!place(1300, 0, 500, 300))
  assert.ok(!place(1, 1, 0, 200))
  assert.ok(!place(NaN, 0, 500, 300))
  panel.view.getVisible = () => false
  assert.ok(!place(1, 1, 500, 300))
  delete panel.view.getVisible
  panel.view.getBounds = () => undefined
  assert.ok(!locate(panel))
  delete panel.view.getBounds
  assert.deepEqual({ ...locate(panel) }, { x: -1285, y: -235, width: 370, height: 270 })
  ctx.workflowWindow = { getContentBounds: () => ({ x: -1750, y: -500, width: 900, height: 600 }) }
  panel.bounds = null
  assert.deepEqual(place(0, 0, 900, 600), { x: -1410, y: -285, width: 370, height: 270 })
  area = { x: 0, y: 0, width: 1200, height: 800 }
  assert.ok(!place(0, 0, 900, 600))
  ctx.workflowWindow.isMinimized = () => true
  area = { x: -1600, y: -400, width: 1600, height: 1000 }
  assert.ok(!place(0, 0, 900, 600))
  ctx.workflowWindow = null
  panel.view = {}
  assert.ok(!locate(panel))
})

test('the isolated host themes fixed panes and opens authenticated previews in the same scene', async t => {
  const Module = require('node:module')
  const load = Module._load
  const menuRequests = []
  const aboutRequests = []
  let matchingWorkArea = { x: 0, y: 0, width: 1200, height: 800 }
  let matchingBounds
  let quits = 0
  t.mock.method(Module, '_load', function (id, parent, isMain) {
    if (id === 'electron' && (parent?.filename.endsWith('enterprise-dsh' + path.sep + 'host.cjs')
        || parent?.filename.endsWith('enterprise-dsh' + path.sep + 'legacy-layout-import.cjs'))) {
      return {
        screen: { getDisplayMatching: bounds => { matchingBounds = bounds; return { workArea: matchingWorkArea } } },
        Menu: { buildFromTemplate: items => ({ popup: options => menuRequests.push({ items, options }) }) },
        dialog: { async showMessageBox(window, options) { aboutRequests.push({ window, options }) } },
        app: { getVersion: () => '0.1.0', quit: () => quits++ },
      }
    }
    return load.call(this, id, parent, isMain)
  })
  const { openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs')
  const { paletteKeys } = require('../enterprise-dsh/panel-theme.cjs')
  const light = { colorScheme: 'light', scale: 1,
    palette: Object.fromEntries(paletteKeys.map(key => [key, '#fafafa'])) }
  const dark = { colorScheme: 'dark', scale: 1.1,
    palette: Object.fromEntries(paletteKeys.map(key => [key, '#12141c'])) }
  class Contents extends EventEmitter {
    ipc = Object.assign(new EventEmitter(), { handlers: new Map(), handle(name, handler) { this.handlers.set(name, handler) } })
    scripts = []
    mainFrame = { send: (...args) => this.send(...args) }
    setWindowOpenHandler(handler) { this.openHandler = handler }
    isDestroyed() { return this.closed === true }
    getURL() { return this.mainFrame.url }
    async loadURL(url) {
      this.mainFrame.url = url
      this.emit('dom-ready')
    }
    async executeJavaScript(source) { this.scripts.push(source) }
    send(name, ...args) { this.emit(name, ...args) }
    focus() { this.focused = true }
    close() { this.closed = true }
  }
  const windows = []
  class Window extends EventEmitter {
    webContents = new Contents()
    views = []
    contentView = {
      addChildView: view => this.views.push(view),
      removeChildView: view => this.views.splice(this.views.indexOf(view), 1),
    }
    constructor(options) { super(); this.options = options; windows.push(this) }
    async loadFile(file, { query }) {
      const url = pathToFileURL(file)
      if (query) url.search = new URLSearchParams(query)
      this.webContents.mainFrame.url = url.href
    }
    async loadURL(url) { await this.webContents.loadURL(url) }
    destroy() { this.closed = true; this.emit('closed') }
    isDestroyed() { return this.closed === true }
    getContentBounds() { return this.bounds ?? { width: 1200, height: 800 } }
    isFocused() { return !this.blurred }
    isMinimized() { return this.minimized === true }
    restore() { this.minimized = false; this.emit('restore') }
    focus() { this.focused = true; this.emit('focus') }
    show() { this.shown = true }
  }
  class View {
    webContents = new Contents()
    constructor(options) {
      this.options = options
      this.webContents.once('dom-ready', () => { this.initialBounds = this.bounds })
    }
    setVisible(visible) { this.visible = visible }
    setBounds(bounds) { this.bounds = bounds }
  }
  let policy = verified
  const session = { fetch: async () => ({ ok: true, json: async () => policy }) }
  let connectionOpens = 0
  const openPersonalConnection = () => { connectionOpens++; return true }
  let mountGate
  const openWorkbench = (startupPresentation, localFilePlatform, nativeAccount) => openEnterpriseWorkbench({
    startupPresentation, localFilePlatform, nativeAccount,
    BrowserWindow: Window, WebContentsView: View, origin: 'https://example.test', session, mode: 'personal',
    openPersonalConnection,
    nativeAssistant: { async open({ signal }) {
      return { sessionId: 'role-session', bindingRevision: '1', transport: { signal },
        verifyWorkflowBinding: async valid => { await mountGate?.promise; return valid() },
        isCurrent: () => !signal.aborted, frontendRoot: __dirname, preloadPath: path.join(__dirname, 'fixture-preload.cjs') }
    } },
    sessionFromPartition: () => Object.assign(new EventEmitter(), {
      protocol: { handle() {}, unhandle() {} },
      webRequest: { onBeforeRequest() {}, onBeforeSendHeaders() {} },
      setPermissionRequestHandler() {}, setPermissionCheckHandler() {},
    }),
  })
  const win = await openWorkbench()
  try {
    const { ipc, mainFrame } = win.webContents
    assert.doesNotThrow(() => ipc.emit('enterprise-dsh:active-local-scene', { senderFrame: mainFrame }, 'products'))
    assert.equal(ipc.handlers.has('enterprise-dsh:local-files'), false)
    ipc.emit('enterprise-dsh:theme', { senderFrame: mainFrame }, light)
    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['products/business-main', null, undefined, true])
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(win.views.length, 0, 'an inactive product tab must not open a hidden document')
    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['products/business-main', [0, 0, 600, 600]])
    await new Promise(resolve => setImmediate(resolve))
    const [view] = win.views
    const guest = view.webContents
    const openConnection = ipc.handlers.get('enterprise-dsh:personal-connection')
    assert.equal(openConnection({ senderFrame: guest.mainFrame }), false)
    assert.equal(openConnection({ senderFrame: { url: mainFrame.url } }), false)
    assert.equal(openConnection({ senderFrame: mainFrame }), true)
    assert.equal(connectionOpens, 1)
    assert.equal(guest.getURL(), 'https://example.test/enterprise/workbench/panes/products/')
    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['products/business-main', null, undefined, true])
    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['products/business-main', [0, 0, 600, 600]])
    await new Promise(resolve => setImmediate(resolve))
    assert.deepEqual(win.views, [view], 'a previously opened tab must retain the same document and draft')
    assert.equal(view.options.webPreferences.preload,
      path.resolve(__dirname, '../enterprise-dsh/sitemap-delivery-preload.cjs'))
    assert.ok(view.options.webPreferences.additionalArguments.includes('--tradeloom-sitemap-delivery'))
    assert.equal(typeof guest.ipc.handlers.get('enterprise-dsh:sitemap-deliveries-list'), 'function')
    assert.equal(typeof guest.ipc.handlers.get('enterprise-dsh:sitemap-delivery-send'), 'function')
    assert.deepEqual(await guest.ipc.handlers.get('enterprise-dsh:sitemap-deliveries-list')({
      sender: guest, senderFrame: guest.mainFrame,
    }), { status: 'unavailable', items: [] }, 'the actual mounted Product view exposes only sanitized server inbox items')
    assert.deepEqual(await guest.ipc.handlers.get('enterprise-dsh:sitemap-delivery-send')({
      sender: guest, senderFrame: guest.mainFrame,
    }, 'a'.repeat(32)), { status: 'denied' }, 'a host-supplied task id cannot bypass the server-derived inbox item')
    const menu = ipc.handlers.get('enterprise-dsh:application-menu')
    const local = { senderFrame: mainFrame }
    assert.equal(await menu({ senderFrame: guest.mainFrame }, 'edit', 12, 24, false), false)
    assert.equal(await menu(local, 'cli', 12, 24, false), false)
    assert.equal(await menu(local, 'edit', Infinity, 24, false), false)
    let copied = 0
    let localCopies = 0
    guest.copy = () => copied++
    win.webContents.copy = () => localCopies++
    guest.emit('focus')
    assert.equal(await menu(local, 'edit', 12, 24, false), true)
    const editMenu = menuRequests.at(-1)
    assert.equal(editMenu.options.window, win)
    const copy = editMenu.items.find(item => item.accelerator === 'CmdOrCtrl+C')
    await copy.click()
    assert.equal(copied, 1)
    assert.equal(await menu(local, 'edit', 12, 24, true), true)
    await menuRequests.at(-1).items.find(item => item.accelerator === 'CmdOrCtrl+C').click()
    assert.equal(localCopies, 1)
    assert.equal(await menu(local, 'edit', 12, 24, false), true)
    const beforeLocalControl = menuRequests.at(-1).items.find(item => item.accelerator === 'CmdOrCtrl+C')
    ipc.emit('enterprise-dsh:reset-native-edit-target', { senderFrame: guest.mainFrame })
    await beforeLocalControl.click()
    assert.equal(copied, 2, 'guest sender cannot change the chrome focus record')
    ipc.emit('enterprise-dsh:reset-native-edit-target', local)
    await beforeLocalControl.click()
    assert.equal(copied, 2, 'a local non-edit interaction invalidates the already open menu')
    assert.equal(await menu(local, 'edit', 12, 24, false), true)
    await menuRequests.at(-1).items.find(item => item.accelerator === 'CmdOrCtrl+C').click()
    assert.equal(copied, 2, 'tools after a local non-edit control never target the old guest')

    guest.emit('focus')
    assert.equal(await menu(local, 'edit', 12, 24, false), true)
    const beforeReload = menuRequests.at(-1).items.find(item => item.accelerator === 'CmdOrCtrl+C')
    guest.emit('did-start-navigation', { isMainFrame: true })
    await beforeReload.click()
    assert.equal(copied, 2, 'reloading the same URL invalidates the captured view')

    guest.emit('focus')
    assert.equal(await menu(local, 'edit', 12, 24, false), true)
    const beforeBlur = menuRequests.at(-1).items.find(item => item.accelerator === 'CmdOrCtrl+C')
    win.blurred = true
    win.emit('blur')
    await beforeBlur.click()
    assert.equal(copied, 2)
    win.blurred = false

    guest.emit('focus')
    await menu(local, 'edit', 12, 24, false)
    const beforeSceneSwitch = menuRequests.at(-1).items.find(item => item.accelerator === 'CmdOrCtrl+C')
    ipc.emit('enterprise-dsh:active-local-scene', local, 'agent-center')
    await beforeSceneSwitch.click()
    assert.equal(copied, 2)
    ipc.emit('enterprise-dsh:active-local-scene', local, 'products')
    assert.equal(await menu(local, 'application', 12, 24, false), true)
    const application = menuRequests.at(-1).items
    assert.deepEqual(application.filter(item => item.label).map(item => item.label), ['关于织贸', '退出织贸'])
    await application[0].click()
    await application.at(-1).click()
    assert.equal(aboutRequests[0].window, win)
    assert.equal(quits, 1)
    assert.equal(view.options.webPreferences.session, session)
    assert.equal(view.options.webPreferences.preload,
      path.resolve(__dirname, '../enterprise-dsh/sitemap-delivery-preload.cjs'))
    for (const path of ['/enterprise/console/', '/enterprise/%63onsole/panes/accounts/', '/enterprise/local-console/', '/admin/', '/enterprise/business/customers/']) {
      let prevented = false
      const event = {
        url: 'https://example.test' + path,
        preventDefault: () => { prevented = true },
      }
      guest.emit('will-navigate', event)
      assert.equal(prevented, path !== '/enterprise/business/customers/', path)
    }
    for (const [eventName, target] of [
      ['will-navigate', '/enterprise/workbench/panes/products/'],
      ['will-frame-navigate', '/enterprise/workbench/panes/products/'],
      ['will-redirect', '/enterprise/business/batches/4ca576df2cb149ddbac5d0e1eb3cae3f/'],
      ['will-navigate', '/enterprise/workbench/panes/products/'],
    ]) {
      let prevented = false
      guest.emit(eventName, {
        url: 'https://example.test' + target,
        preventDefault: () => { prevented = true },
      })
      assert.equal(prevented, false, eventName + ' ' + target)
    }
    assert.match(guest.scripts[0], /dataset\.colorScheme = "light"/)
    assert.match(guest.scripts[0], /"--wb-theme-panel":"#fafafa"/)
    assert.match(guest.scripts[0], /"--wb-font-body":"14px"/)
    ipc.emit('enterprise-dsh:theme', { senderFrame: { url: mainFrame.url } }, dark)
    for (const invalid of [{ ...dark, scale: 2 }, { ...dark, colorScheme: 'system' }, { ...dark, preference: 'light' },
      { ...dark, palette: { ...dark.palette, panel: 'url(https://other.test/)' } },
      { ...dark, palette: { ...dark.palette, arbitrary: '#000000' } }]) {
      ipc.emit('enterprise-dsh:theme', { senderFrame: mainFrame }, invalid)
    }
    assert.equal(guest.scripts.length, 1)
    await guest.loadURL(guest.getURL() + '?q=test')
    ipc.emit('enterprise-dsh:theme', { senderFrame: mainFrame }, dark)
    assert.match(guest.scripts.at(-1), /dataset\.colorScheme = "dark"/)
    assert.match(guest.scripts.at(-1), /"--wb-theme-panel":"#12141c"/)
    assert.match(guest.scripts.at(-1), /"--wb-font-body":"15px"/)
    await guest.loadURL('https://example.test/enterprise/')
    ipc.emit('enterprise-dsh:theme', { senderFrame: mainFrame }, light)
    assert.equal(guest.scripts.length, 3)
    for (const pathname of ['/enterprise/business/automation/', '/enterprise/business/deadlines/',
      '/enterprise/workbench/panes/products/catalog/images/', '/enterprise/portable-canvas/',
      '/enterprise/workflows/workflow-1/handoff/', '/enterprise/business/batches/legacy-batch_01/create-workflow/',
      '/enterprise/business/quotation-drafts/from-trial/0123456789abcdef0123456789abcdef/',
      '/enterprise/business/market-trials/0123456789abcdef0123456789abcdef/prospecting/',
      '/enterprise/business/quotation-sourcing/', '/enterprise/business/products/', '/enterprise/business/batches/legacy-batch_01/',
      '/enterprise/business/batches/4ca576df2cb149ddbac5d0e1eb3cae3f/', '/enterprise/workbooks/',
      '/enterprise/workbench/panes/products/legacy-product_01/',  '/enterprise/workbench/panes/customers/',
      '/enterprise/workbench/panes/customers/4ca576df2cb149ddbac5d0e1eb3cae3f/',
      '/enterprise/business/market-trials/0123456789abcdef0123456789abcdef/customer-events/',
      '/enterprise/workbooks/00000000-0000-0000-0000-000000000001/',
      '/enterprise/workflows/', '/enterprise/workflows/workflow-1/', '/enterprise/workflow-runs/']) {
      const count = guest.scripts.length
      await guest.loadURL('https://example.test' + pathname)
      assert.equal(guest.scripts.length, count + 1, pathname)
      const script = guest.scripts.at(-1)
      const styles = {}
      const context = { location: { origin: 'https://example.test', pathname },
        document: { contentType: 'application/pdf', documentElement: {
          dataset: {}, style: { setProperty: (key, value) => { styles[key] = value } },
        } } }
      runInNewContext(script, context)
      assert.deepEqual(context.document.documentElement.dataset, {})
      assert.deepEqual(styles, {})
      context.document.contentType = 'text/html'
      runInNewContext(script, context)
      assert.equal(context.document.documentElement.dataset.colorScheme, 'light')
      assert.equal(styles['--wb-theme-panel'], '#fafafa')
      assert.equal(styles['--wb-ui-scale'], '1')
      assert.equal(styles['--wb-control-height'], '28px')
      if (pathname === '/enterprise/business/automation/') {
        context.document.adoptedStyleSheets = []
        context.CSSStyleSheet = class { replaceSync() { throw new Error('sheet unavailable') } }
        ipc.emit('enterprise-dsh:theme', { senderFrame: mainFrame }, dark)
        runInNewContext(guest.scripts.at(-1), context)
        assert.equal(context.document.documentElement.dataset.colorScheme, 'dark')
        assert.equal(styles['--wb-theme-panel'], '#12141c')
        assert.equal(styles['--wb-font-body'], '15px')
        assert.equal(context.document.documentElement.dataset.tradeloomTypeset, undefined)
        context.CSSStyleSheet = class { replaceSync(css) { this.css = css } }
        ipc.emit('enterprise-dsh:theme', { senderFrame: mainFrame }, light)
        runInNewContext(guest.scripts.at(-1), context)
        assert.equal(context.document.documentElement.dataset.colorScheme, 'light')
        assert.equal(styles['--wb-font-body'], '14px')
        assert.equal(context.document.adoptedStyleSheets.length, 1)
        assert.match(context.document.adoptedStyleSheets[0].css, /--tl-surface:var\(--wb-theme-panel,#131722\)/)
      }
    }
    // ERP pages have their own return links. A saved order or inbound selection
    // changes the query, but must not cancel live theme updates or add a second home.
    for (const suffix of ['erp/?tab=connection&order=00000000-0000-0000-0000-000000000001', 'erp/inbound/?page=2']) {
      const url = new URL('https://example.test/enterprise/workbench/panes/' + suffix)
      const before = guest.scripts.length
      await guest.loadURL(url.href)
      assert.equal(guest.scripts.length, before + 1, url.pathname)
      const root = { dataset: {}, style: { setProperty(key, value) { this[key] = value } } }
      const doc = { contentType: 'text/html', documentElement: root, body: {},
        querySelectorAll: () => [], querySelector: () => null,
        createElement: () => assert.fail('the ERP page already provides its return path') }
      const apply = () => runInNewContext(guest.scripts.at(-1), { document: doc, location: url })
      apply()
      assert.equal(root.dataset.colorScheme, 'light')
      ipc.emit('enterprise-dsh:theme', { senderFrame: mainFrame }, dark)
      apply()
      assert.equal(root.dataset.colorScheme, 'dark')
      assert.equal(root.style['--wb-theme-panel'], dark.palette.panel)
      ipc.emit('enterprise-dsh:theme', { senderFrame: mainFrame }, light)
      apply()
      assert.equal(root.dataset.colorScheme, 'light')
      assert.equal(root.style['--wb-theme-panel'], light.palette.panel)
    }
    const trialEventsPath = '/enterprise/business/market-trials/0123456789abcdef0123456789abcdef/customer-events/'
    for (const search of ['?page=2', '?page=10000']) {
      const count = guest.scripts.length
      await guest.loadURL('https://example.test' + trialEventsPath + search)
      assert.equal(guest.scripts.length, count + 1, trialEventsPath + search)
      assert.match(guest.scripts.at(-1), /dataset\.colorScheme = "light"/)
    }
    const count = guest.scripts.length
    for (const url of [
      'https://other.test/enterprise/workflows/',
      'https://other.test/enterprise/workbench/panes/erp/',
      'https://example.test/enterprise/workbench/panes/erp/other/',
      'https://example.test/enterprise/workbench/panes/erp/inbound/other/',
      'https://other.test' + trialEventsPath,
      'https://example.test/enterprise/business/market-trials/0123456789ABCDEF0123456789ABCDEF/customer-events/',
      'https://example.test/enterprise/business/market-trials/0123456789abcdef0123456789abcdef/customer-events/?page=0',
      'https://example.test/enterprise/business/market-trials/0123456789abcdef0123456789abcdef/customer-events/?page=10001',
      'https://example.test/enterprise/business/market-trials/0123456789abcdef0123456789abcdef/customer-events/?page=2&other=1',
      'https://example.test/enterprise/business/market-trials/0123456789abcdef0123456789abcdef/customer-events/#other',
      'https://other.test/enterprise/business/batches/legacy-batch_01/',
      'https://other.test/enterprise/workbench/panes/products/legacy-product_01/',
      'https://example.test/enterprise/workbench/panes/products/legacy-product_01/save/',
      'https://example.test/enterprise/workbench/panes/customers/edit/',
      'https://example.test/enterprise/business/batches/legacy-batch_01/confirm/',
      'https://example.test/enterprise/business/batches/legacy-batch_01/?batch=other',
      'https://example.test/enterprise/workflows/workflow-1/english-review/a/image/b/',
      'https://example.test/enterprise/workbooks/00000000-0000-0000-0000-000000000001/download/',
      'https://example.test/enterprise/console/panes/credentials/',
    ]) await guest.loadURL(url)
    assert.equal(guest.scripts.length, count)
    const rect = [0, 0, 600, 600]
    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['products/files', rect])
    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['products/preview', rect])
    await new Promise(resolve => setImmediate(resolve))
    const files = win.views[1].webContents
    assert.equal(files.getURL(), 'https://example.test/enterprise/workbench/panes/files/')
    const previewPath = '/enterprise/deliveries/workflow-1/version-1/preview'
    const previewUrl = 'https://example.test' + previewPath
    assert.deepEqual(files.openHandler({ url: 'https://invalid.test' + previewPath }), { action: 'deny' })
    assert.deepEqual(files.openHandler({ url: previewUrl + '?extra=true' }), { action: 'deny' })
    assert.deepEqual(guest.openHandler({ url: previewUrl }), { action: 'deny' })
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(win.views.length, 2)
    // Multiple valid opens before first authorization must keep the last choice.
    const another = previewUrl.replace('version-1', 'version-2')
    const third = previewUrl.replace('version-1', 'version-3')
    await files.loadURL(files.getURL() + '?versions_page=2')
    for (const url of [previewUrl, another, third]) {
      assert.deepEqual(files.openHandler({ url }), { action: 'deny' })
    }
    await new Promise(resolve => setImmediate(resolve))
    const preview = win.views[2]
    assert.equal(preview.webContents.getURL(), third)
    assert.equal(preview.visible, true)

    // A late load into the same guest must not overwrite the latest choice.
    const viewer = preview.webContents
    const loadPreview = viewer.loadURL.bind(viewer)
    let release
    const pending = new Promise(resolve => { release = resolve })
    const loads = []
    viewer.loadURL = async url => {
      loads.push(url)
      if (url === another) await pending
      return loadPreview(url)
    }
    files.openHandler({ url: another })
    await new Promise(resolve => setImmediate(resolve))
    assert.deepEqual(loads, [another])
    files.openHandler({ url: third })
    files.openHandler({ url: previewUrl })
    release()
    await new Promise(resolve => setImmediate(resolve))
    assert.deepEqual(loads, [another, previewUrl])
    assert.equal(win.views[2], preview)
    assert.equal(preview.visible, true)
    viewer.loadURL = loadPreview
    await files.loadURL('https://example.test/enterprise/workbench/panes/files/')
    assert.equal(preview.webContents.getURL(), previewUrl)
    assert.equal(preview.options.webPreferences.session, session)
    assert.deepEqual(preview.webContents.scripts, [])

    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['agent-center/business-main', rect])
    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['agent-center/business-plan', rect])
    await new Promise(resolve => setImmediate(resolve))
    const [canvas, plan] = win.views.slice(3)
    assert.equal(canvas.webContents.getURL(), 'https://example.test/enterprise/workbench/panes/workflow-canvas/')
    assert.equal(plan.webContents.getURL(), 'https://example.test/enterprise/workbench/panes/workflow-plan/')
    assert.equal(canvas.options.webPreferences.session, session)
    assert.equal(canvas.options.webPreferences.preload, path.resolve(__dirname, '../enterprise-dsh/workflow-start-preload.cjs'))
    assert.match(canvas.webContents.scripts[0], /dataset\.colorScheme = "light"/)
    await canvas.webContents.loadURL(canvas.webContents.getURL() + '?canvas=example')
    assert.match(canvas.webContents.scripts.at(-1), /dataset\.colorScheme = "light"/)

    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['user-profile/business-main', rect])
    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['deliverables/business-main', rect])
    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['deliverables/files', rect])
    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['deliverables/preview', rect])
    await new Promise(resolve => setImmediate(resolve))
    const [sources, delivery, deliveryFiles] = win.views.slice(5).map(view => view.webContents)
    const detailPath = '/enterprise/workbench/panes/sources/00000000-0000-0000-0000-000000000001/'
    for (const [path, shouldPrevent] of [
      [detailPath + '?sheet=2', false],
      ['/enterprise/workbooks/00000000-0000-0000-0000-000000000001/download/', false],
      ['/enterprise/workbench/panes/sources/not-an-id/', true],
      ['/enterprise/workbooks/', true],
      ['/enterprise/workbench/panes/deliverables/', true],
    ]) {
      let prevented = false
      sources.emit('will-navigate', {
        url: 'https://example.test' + path,
        preventDefault: () => { prevented = true },
      })
      assert.equal(prevented, shouldPrevent, path)
    }
    await sources.loadURL('https://example.test' + detailPath + '?sheet=2')
    assert.match(sources.scripts.at(-1), /dataset\.colorScheme = "light"/)
    assert.equal(delivery.getURL(), 'https://example.test/enterprise/workbench/panes/deliverables/')
    assert.match(delivery.scripts[0], /dataset\.colorScheme = "light"/)
    assert.deepEqual(delivery.openHandler({ url: previewUrl }), { action: 'deny' })
    await new Promise(resolve => setImmediate(resolve))
    const deliveryPreview = win.views[8].webContents
    assert.equal(deliveryPreview.getURL(), previewUrl)
    const nextPreview = previewUrl.replace('version-1', 'version-2')
    assert.deepEqual(deliveryFiles.openHandler({ url: nextPreview }), { action: 'deny' })
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(deliveryPreview.getURL(), nextPreview)
    assert.equal(preview.webContents.getURL(), previewUrl)

    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['center/business-main', rect])
    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['center/preview', rect])
    await new Promise(resolve => setImmediate(resolve))
    const overview = win.views.at(-1).webContents
    const enterpriseFiles = 'https://example.test/enterprise/workbench/panes/files/'
    const enterpriseDeliverables = 'https://example.test/enterprise/workbench/panes/deliverables/'
    const workflowPlan = 'https://example.test/enterprise/workbench/panes/workflow-plan/'
    const guardedViewCount = win.views.length
    assert.deepEqual(overview.openHandler({ url: previewUrl }), { action: 'deny' })
    await overview.loadURL(enterpriseFiles + '?arbitrary=1')
    assert.deepEqual(overview.openHandler({ url: previewUrl }), { action: 'deny' })
    await guest.loadURL(enterpriseFiles)
    assert.deepEqual(guest.openHandler({ url: previewUrl }), { action: 'deny' })
    await overview.loadURL(enterpriseFiles)
    assert.deepEqual(overview.openHandler({ url: 'https://other.test' + previewPath }), { action: 'deny' })
    assert.deepEqual(overview.openHandler({ url: previewUrl + '?extra=true' }), { action: 'deny' })
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(win.views.length, guardedViewCount)
    assert.deepEqual(overview.openHandler({ url: previewUrl }), { action: 'deny' })
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(win.views.length, guardedViewCount + 1)
    const overviewPreview = win.views.at(-1).webContents
    assert.equal(overviewPreview.getURL(), previewUrl)
    await overview.loadURL(enterpriseDeliverables + '?arbitrary=1')
    assert.deepEqual(overview.openHandler({ url: nextPreview }), { action: 'deny' })
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(overviewPreview.getURL(), previewUrl)
    await overview.loadURL(enterpriseDeliverables)
    assert.deepEqual(overview.openHandler({ url: nextPreview }), { action: 'deny' })
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(overviewPreview.getURL(), nextPreview)
    assert.equal(deliveryPreview.getURL(), nextPreview)

    // The server renders the Back link with an explicit first page.
    for (const [sender, listing, receiver] of [
      [deliveryFiles, enterpriseFiles, deliveryPreview],
      [delivery, enterpriseDeliverables, deliveryPreview],
      [overview, enterpriseFiles, overviewPreview],
      [overview, enterpriseDeliverables, overviewPreview],
    ]) {
      for (const [page, url] of [[2, previewUrl], [1, nextPreview]]) {
        await sender.loadURL(listing + '?versions_page=' + page)
        assert.deepEqual(sender.openHandler({ url }), { action: 'deny' })
        await new Promise(resolve => setImmediate(resolve))
        assert.equal(receiver.getURL(), url, sender.getURL())
      }
      for (const suffix of ['?versions_page=0', '?versions_page=02', '?versions_page=2&other=1',
        '?versions_page=2&versions_page=1', '?versions_page=2#other']) {
        await sender.loadURL(listing + suffix)
        assert.deepEqual(sender.openHandler({ url: previewUrl }), { action: 'deny' })
        await new Promise(resolve => setImmediate(resolve))
        assert.equal(receiver.getURL(), nextPreview, sender.getURL())
      }
      await sender.loadURL(listing)
    }

    const event = { senderFrame: mainFrame }
    const placement = ipc.handlers.get('enterprise-dsh:workflow-placement')
    assert.equal(ipc.handlers.get('enterprise-dsh:scenes')(event).workflowPopout, true)
    assert.equal(await placement({ senderFrame: canvas.webContents.mainFrame }, 'open'), null)
    assert.equal(await placement({ senderFrame: { url: mainFrame.url } }, 'open'), null)
    assert.equal(await placement(event, 'products/business-main'), null)
    assert.equal(await placement(event, 'https://example.test/enterprise/'), null)
    const canvasURL = canvas.webContents.getURL()
    const refresh = ipc.handlers.get('enterprise-dsh:workflow-refresh')
    assert.equal(await refresh({ senderFrame: canvas.webContents.mainFrame }), false)
    ipc.emit('enterprise-dsh:active-local-scene', event, 'products')
    assert.equal(await refresh(event), false)
    ipc.emit('enterprise-dsh:active-local-scene', event, 'agent-center')
    canvas.webContents.mainFrame.url = ''
    assert.equal(await refresh(event), false)
    win.bounds = { x: 0, y: 0, width: 1200, height: 800 }
    const savedCanvas = new URL(canvasURL)
    savedCanvas.searchParams.set('canvas', '11111111-1111-4111-8111-111111111111')
    await canvas.webContents.loadURL(savedCanvas.href)
    const editorRequest = { url: savedCanvas.href + '&node=0&revision=1', frameName: '_blank', referrer: { url: savedCanvas.href } }
    assert.equal(canvas.webContents.openHandler({ ...editorRequest, referrer: { url: '' } }).action, 'deny')
    assert.equal(canvas.webContents.openHandler(editorRequest).action, 'allow')
    const nodeEditor = new EventEmitter()
    const visibility = []
    nodeEditor.webContents = new Contents()
    nodeEditor.isDestroyed = () => nodeEditor.closed === true
    nodeEditor.isVisible = () => nodeEditor.visible === true
    const setVisible = (name, value) => { visibility.push(name); nodeEditor.visible = value }
    nodeEditor.setBounds = rect => { nodeEditor.bounds = rect }
    nodeEditor.show = () => setVisible('show', true)
    nodeEditor.hide = () => setVisible('hide', false)
    nodeEditor.showInactive = () => setVisible('showInactive', true)
    nodeEditor.destroy = () => { nodeEditor.closed = true; nodeEditor.emit('closed') }
    const canvasContents = canvas.webContents
    const execute = canvasContents.executeJavaScript
    canvasContents.executeJavaScript = code => code.includes('dataset.editUrl') ? true : execute.call(canvasContents, code)
    nodeEditor.webContents.executeJavaScript = async code => code.includes('window.opener')
    canvasContents.emit('did-create-window', nodeEditor, { url: editorRequest.url })
    await nodeEditor.webContents.loadURL(editorRequest.url)
    nodeEditor.webContents.emit('did-finish-load')
    await new Promise(resolve => setImmediate(resolve))
    assert.deepEqual(visibility, ['show'])
    await t.test('ordinary node editor is centered prior to first show', () => {
      assert.deepEqual(nodeEditor.bounds, { x: 115, y: 165, width: 370, height: 270 })
    })
    win.emit('blur')
    nodeEditor.emit('blur')
    assert.deepEqual(visibility, ['show'])
    assert.equal(await refresh(event), false, 'an open node editor blocks canvas refresh')
    ipc.emit('enterprise-dsh:place', event, ['agent-center/business-main', null])
    ipc.emit('enterprise-dsh:place', event, ['agent-center/business-main', null])
    assert.equal(nodeEditor.isDestroyed(), false)
    assert.deepEqual(visibility, ['show', 'hide'])
    assert.equal(canvas.webContents, canvasContents)
    assert.equal(canvasContents.getURL(), savedCanvas.href)
    ipc.emit('enterprise-dsh:place', event, ['agent-center/business-main', rect])
    assert.deepEqual(visibility, ['show', 'hide', 'showInactive'])
    assert.equal(nodeEditor.isDestroyed(), false)
    ipc.emit('enterprise-dsh:active-local-scene', event, 'products')
    assert.equal(nodeEditor.isDestroyed(), true, 'leaving the canvas scene destroys the editor')
    ipc.emit('enterprise-dsh:active-local-scene', event, 'agent-center')
    canvasContents.executeJavaScript = execute
    canvasContents.mainFrame.url = canvasURL
    await refresh(event)
    assert.match(canvas.webContents.scripts.at(-1), /button\[data-reload\]/)
    assert.match(canvas.webContents.scripts.at(-1), /aria-busy/)
    assert.equal(canvas.webContents.getURL(), canvasURL)
    assert.deepEqual(await Promise.all([placement(event, 'open'), placement(event, 'open')]), [true, true])
    assert.equal(await refresh(event), false)
    assert.equal(windows.length, 2)
    const child = windows.at(-1)
    assert.deepEqual(child.views, [canvas])
    assert.equal(child.options.webPreferences.preload, undefined)
    assert.equal(child.options.frame, undefined)
    assert.equal(child.focused, true)
    assert.equal(canvas.webContents.focused, true)
    assert.equal(win.views.includes(canvas), false)
    assert.equal(win.views.includes(plan), true)
    assert.equal(canvas.webContents.getURL(), canvasURL)
    child.emit('blur')
    assert.equal(child.isDestroyed(), false)
    child.minimized = true
    child.bounds = { width: 800, height: 540 }
    assert.equal(await placement(event, 'open'), true)
    assert.equal(child.isMinimized(), false)
    assert.deepEqual(canvas.bounds, { x: 0, y: 0, width: 800, height: 540 })
    ipc.emit('enterprise-dsh:remove', event, 'agent-center/business-main')
    assert.equal(canvas.visible, true)
    let closePrevented = false
    child.emit('close', { preventDefault: () => { closePrevented = true } })
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(closePrevented, true)
    assert.equal(child.isDestroyed(), true)
    assert.equal(await placement(event, 'status'), false)
    assert.equal(canvas.visible, false)
    assert.equal(win.views.includes(canvas), true)
    ipc.emit('enterprise-dsh:place', event, ['agent-center/business-main', rect])
    assert.equal(canvas.visible, true)
    assert.equal(canvas.webContents.getURL(), canvasURL)
    assert.equal(await placement(event, 'open'), true)
    const reopened = windows.at(-1)
    assert.equal(await placement(event, 'return'), false)
    assert.equal(reopened.isDestroyed(), true)
    assert.equal(await placement(event, 'open'), true)
    const revoked = windows.at(-1)
    const erpNext = ipc.handlers.get('enterprise-dsh:open-erpnext-status')
    assert.equal(ipc.handlers.get('enterprise-dsh:scenes')(event).erpnextStatus, true)
    assert.equal(await erpNext({ senderFrame: canvas.webContents.mainFrame }), false)
    win.bounds = { x: 2615, y: 50, width: 1440, height: 920 }
    matchingWorkArea = { x: 2560, y: -40, width: 1920, height: 1080 }
    const priorWindows = windows.length
    assert.deepEqual(await Promise.all([erpNext(event), erpNext(event)]), [true, true])
    assert.equal(windows.length, priorWindows + 1)
    const erpNextWindow = windows.at(-1)
    const expectedErpNext = 'https://example.test/enterprise/workbench/panes/erpnext-status/'
    assert.equal(erpNextWindow.webContents.getURL(), expectedErpNext)
    assert.deepEqual(matchingBounds, win.bounds)
    assert.deepEqual(
      (({ x, y, width, height, minWidth, minHeight }) => ({ x, y, width, height, minWidth, minHeight }))(erpNextWindow.options),
      { x: 2995, y: 290, width: 680, height: 440, minWidth: 420, minHeight: 280 },
    )
    assert.equal(erpNextWindow.options.webPreferences.session, session)
    assert.equal(erpNextWindow.options.webPreferences.preload, undefined)
    assert.equal(erpNextWindow.focused, true)
    assert.deepEqual(erpNextWindow.webContents.openHandler({ url: expectedErpNext }), { action: 'deny' })
    for (const [url, main, prevented] of [[expectedErpNext, true, false], [expectedErpNext, false, true],
      [expectedErpNext + '?url=other', true, true], ['https://other.test/', true, true]]) {
      let blocked = false
      erpNextWindow.webContents.emit('will-frame-navigate', {
        url, isMainFrame: main, preventDefault: () => { blocked = true },
      })
      assert.equal(blocked, prevented)
    }
    erpNextWindow.destroy()
    win.bounds = { x: -1600, y: -80, width: 800, height: 600 }
    matchingWorkArea = { x: -800, y: -100, width: 380, height: 240 }
    assert.equal(await erpNext(event), true)
    const smallErpNextWindow = windows.at(-1)
    assert.deepEqual(
      (({ x, y, width, height, minWidth, minHeight }) => ({ x, y, width, height, minWidth, minHeight }))(smallErpNextWindow.options),
      { x: -800, y: -100, width: 380, height: 240, minWidth: 380, minHeight: 240 },
    )
    assert.equal(await ipc.handlers.get('enterprise-dsh:detach')(event, 'center'), true)
    const detachedOverview = windows.at(-1)
    const detachedFrame = { senderFrame: detachedOverview.webContents.mainFrame }
    const detachedMenu = detachedOverview.webContents.ipc.handlers.get('enterprise-dsh:application-menu')
    assert.equal(await detachedMenu(event, 'edit', 12, 24, false), false)
    assert.equal(await detachedMenu(detachedFrame, 'edit', 12, 24, false), true)
    assert.equal(menuRequests.at(-1).options.window, detachedOverview)
    detachedOverview.webContents.ipc.emit('enterprise-dsh:place', detachedFrame, ['center/business-main', rect])
    await new Promise(resolve => setImmediate(resolve))
    const detachedGuest = detachedOverview.views[0].webContents
    for (const [url, blocked] of [[enterpriseDeliverables, false], [workflowPlan, false],
      [workflowPlan.replace('example.test', 'other.test'), true], ['https://example.test/enterprise/console/', true]]) {
      let prevented = false
      detachedGuest.emit('will-frame-navigate', { url, preventDefault: () => { prevented = true } })
      assert.equal(prevented, blocked, url)
    }
    assert.match(detachedGuest.scripts.at(-1), /"--wb-theme-panel":"#fafafa"/)
    ipc.emit('enterprise-dsh:theme', event, dark)
    assert.match(detachedGuest.scripts.at(-1), /"--wb-theme-panel":"#12141c"/)
    assert.match(overview.scripts.at(-1), /"--wb-theme-panel":"#12141c"/)
    await detachedGuest.loadURL(enterpriseFiles)
    assert.match(detachedGuest.scripts.at(-1), /"--wb-font-body":"15px"/)
    const chatSeat = 'center/native-chat'
    const detachedIpc = detachedOverview.webContents.ipc
    // Without an Account, the detached shell can publish its colors. An
    // older local setting from that window must not resize the whole family.
    detachedIpc.emit('enterprise-dsh:theme', detachedFrame, { ...dark, scale: 1 })
    assert.match(detachedGuest.scripts.at(-1), /"--wb-font-body":"15px"/)
    detachedIpc.emit('enterprise-dsh:active-local-scene', detachedFrame, 'center')
    detachedIpc.emit('enterprise-dsh:place', detachedFrame, [chatSeat, rect])
    await new Promise(resolve => setImmediate(resolve))
    const chat = detachedOverview.views.at(-1)
    const role = chat.webContents
    const roleEvent = { sender: role, senderFrame: role.mainFrame }
    const roleCall = (channel, ...args) => role.ipc.handlers.get(channel)(roleEvent, ...args)
    const descriptor = await roleCall('dsh-desktop:native-surface-descriptor')
    assert.equal(descriptor.kind, 'role')
    mountGate = Promise.withResolvers()
    const mounting = roleCall('dsh-desktop:native-surface-mounted', descriptor)
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(chat.visible, false, 'role must remain hidden until the current binding is confirmed')
    mountGate.resolve()
    await mounting
    assert.equal(chat.visible, true)
    mountGate = undefined
    assert.deepEqual(await roleCall('source-shell:themeSnapshot'), {
      colorScheme: 'dark', preference: 'dark', palette: dark.palette,
    })
    const chatThemes = []
    role.on('source-shell:theme-event', value => chatThemes.push(value))
    const chatPlacement = detachedIpc.handlers.get('enterprise-dsh:assistant-placement')
    assert.equal(await chatPlacement(detachedFrame, chatSeat, 'open'), 'popped-out')
    const popup = windows.at(-1)
    assert.deepEqual(popup.views, [chat])
    ipc.emit('enterprise-dsh:theme', event, { ...light, preference: 'system' })
    ipc.emit('enterprise-dsh:theme', event, { ...dark, preference: 'system' })
    assert.deepEqual(chatThemes, [
      { colorScheme: 'light', preference: 'system', palette: light.palette },
      { colorScheme: 'dark', preference: 'system', palette: dark.palette },
    ])
    assert.equal(await chatPlacement(detachedFrame, chatSeat, 'return'), 'docked')
    assert.equal(popup.isDestroyed(), true)
    assert.ok(detachedOverview.views.includes(chat))
    detachedOverview.destroy()
    ipc.emit('enterprise-dsh:theme', event, light)
    assert.equal(chatThemes.length, 2)
    assert.equal(await menu(event, 'edit', 12, 24, false), true)
    const beforeRevocation = menuRequests.at(-1).items.find(item => item.accelerator === 'CmdOrCtrl+C')
    const priorLocalCopies = localCopies
    policy = { ...verified, ui_revision: 'different-user-or-policy' }
    await beforeRevocation.click()
    assert.equal(localCopies, priorLocalCopies)
    assert.equal(await placement(event, 'return'), null)
    assert.equal(win.isDestroyed(), true)
    assert.equal(revoked.isDestroyed(), true)
    assert.equal(erpNextWindow.isDestroyed(), true)
    assert.equal(canvas.webContents.isDestroyed(), true)
  } finally {
    if (!win.isDestroyed()) win.destroy()
    policy = verified
  }

  // Hold the native response until the shell announces the next scene.
  // The previous generation's removal is a separate message and may arrive later.
  for (const [id, from, to, shared = false] of [
    ['products/business-main', 'products', 'agent-center'],
    ['agent-center/business-main', 'agent-center', 'products'],
    ['agent-center/native-chat', 'agent-center', 'products'],
    ['products/native-chat', 'products', 'agent-center'],
    ['products/native-chat', 'customers', 'agent-center'],
    ['products/native-chat', 'products', 'customers', true],
    ['products/native-chat', 'customers', 'products', true],
  ]) {
    await t.test('late panel ' + id + ' moving from ' + from + ' to ' + to, async t => {
      const gate = Promise.withResolvers()
      const tick = () => new Promise(resolve => setImmediate(resolve))
      const role = id.endsWith('/native-chat')
      policy = { ...verified, workbench: { ...verified.workbench,
        personal: [...verified.workbench.personal, 'customers'] } }
      t.after(() => {
        gate.resolve()
        policy = verified
        mountGate = undefined
      })
      const shell = await openWorkbench()
      t.after(() => shell.destroy())
      const { ipc, mainFrame: senderFrame } = shell.webContents
      const active = scene => ipc.emit('enterprise-dsh:active-local-scene', { senderFrame }, scene)
      const ready = []
      shell.webContents.on('enterprise-dsh:panel-ready', (key, generation) => ready.push([key, generation]))
      if (role) mountGate = gate
      else {
        const loadPage = Contents.prototype.loadURL
        t.mock.method(Contents.prototype, 'loadURL', async function (url) {
          await gate.promise
          return loadPage.call(this, url)
        })
      }
      active(from)
      ipc.emit('enterprise-dsh:place', { senderFrame }, [id, [10, 10, 540, 360], 1, false])
      await tick()
      const [view] = shell.views
      const sender = view.webContents
      const call = (name, ...args) => sender.ipc.handlers.get('dsh-desktop:native-surface-' + name)(
        { sender, senderFrame: sender.mainFrame }, ...args)
      const mounted = role ? call('mounted', await call('descriptor')) : undefined
      await tick()
      assert.equal(view.visible, false)
      active(to)
      gate.resolve()
      await mounted
      await tick()
      assert.deepEqual([view.visible, ready], [shared, []])
      assert.equal(sender.isDestroyed(), false)
      if (!shared) {
        active(from)
        ipc.emit('enterprise-dsh:place', { senderFrame }, [id, [10, 10, 540, 360], 2, false])
        ipc.emit('enterprise-dsh:remove', { senderFrame }, id, 'scene-change', 1)
        await tick()
        assert.equal(view.visible, true)
        assert.deepEqual(ready, role ? [] : [[id, 2]])
      }
    })
  }

  await t.test('Workflow Center receives its clipped viewport before load and stays hidden until verified', async t => {
    const shell = await openWorkbench()
    t.after(() => shell.destroy())
    const { ipc, mainFrame } = shell.webContents
    const id = 'agent-center/native-chat'
    const place = rect => ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, [id, rect, 1, false])
    ipc.emit('enterprise-dsh:active-local-scene', { senderFrame: mainFrame }, 'agent-center')
    place([780.5, 82.25, 1220, 800])
    await new Promise(resolve => setImmediate(resolve))
    const [view] = shell.views
    const guest = view.webContents
    const event = { sender: guest, senderFrame: guest.mainFrame }
    const call = (name, ...args) => guest.ipc.handlers.get('dsh-desktop:native-surface-' + name)(event, ...args)
    const descriptor = await call('descriptor')
    assert.equal(descriptor.roleId, 'center')
    assert.deepEqual(view.initialBounds, { x: 781, y: 83, width: 419, height: 717 })
    assert.equal(view.visible, false)
    assert.deepEqual(await call('descriptor', 'layout'), { embedded: true, boundsReady: true, width: 419, height: 717 })
    place(null)
    await call('mounted', descriptor)
    assert.equal(view.visible, false)
    assert.equal((await call('descriptor', 'layout')).boundsReady, false)
    place([800, 100, 1190, 780])
    assert.deepEqual(view.bounds, { x: 800, y: 100, width: 390, height: 680 })
    assert.equal(view.visible, true)
    assert.deepEqual(shell.views, [view])
    assert.ok(!guest.focused)
  })

  for (const assistant of [true, false]) {
    const label = assistant ? 'assistant' : 'workflow canvas'
    await t.test('secondary ' + label + ' moves the same view without stealing focus', async t => {
      let available = true
      const secondary = {
        options(width, height) {
          if (!available) throw new Error('Display disconnected')
          return { x: 2048, y: 0, width: Math.min(960, width), height: Math.min(720, height) }
        },
        show(child) { child.inactive = true },
      }
      const owner = await openWorkbench(secondary)
      t.after(() => { if (!owner.isDestroyed()) owner.destroy() })
      const { ipc, mainFrame } = owner.webContents
      const event = { senderFrame: mainFrame }
      const id = assistant ? 'center/native-chat' : 'agent-center/business-main'
      const place = assistant
        ? action => ipc.handlers.get('enterprise-dsh:assistant-placement')(event, id, action)
        : action => ipc.handlers.get('enterprise-dsh:workflow-placement')(event, action)
      ipc.emit('enterprise-dsh:active-local-scene', event, id.split('/')[0])
      ipc.emit('enterprise-dsh:place', event, [id, [0, 0, 600, 600]])
      await new Promise(resolve => setImmediate(resolve))
      const [view] = owner.views
      if (assistant) {
        const role = view.webContents
        const mounted = { sender: role, senderFrame: role.mainFrame }
        const descriptor = await role.ipc.handlers.get('dsh-desktop:native-surface-descriptor')(mounted)
        await role.ipc.handlers.get('dsh-desktop:native-surface-mounted')(mounted, descriptor)
      }
      assert.equal(await place('open'), assistant ? 'popped-out' : true)
      const popup = windows.at(-1)
      assert.equal(popup.options.x, 2048)
      assert.equal(popup.options.width, 960)
      assert.ok(popup.inactive && !popup.options.center && !popup.shown && !popup.focused)
      assert.equal(popup.views[0], view)
      popup.minimized = true
      assert.equal(await place('open'), assistant ? 'popped-out' : true)
      assert.ok(popup.minimized && !popup.focused)
      assert.equal(await place('return'), assistant ? 'docked' : false)
      await new Promise(resolve => setImmediate(resolve))
      assert.ok(!owner.focused && !owner.shown && owner.views.includes(view))
      available = false
      assert.equal(await place('open'), null)
      assert.ok(owner.views.includes(view))
      assert.equal(windows.at(-1), popup)
    })
  }

  for (const scene of ['center', 'agent-center']) {
    await t.test(scene + ' defers the remote listing until its local companion is switched', async t => {
      const owner = await openWorkbench(undefined, {})
      t.after(() => owner.destroy())
      const { ipc, mainFrame } = owner.webContents
      const event = { senderFrame: mainFrame }
      const place = rect => ipc.emit('enterprise-dsh:place', event, [scene + '/files', rect, 1, false])
      ipc.emit('enterprise-dsh:active-local-scene', event, scene)
      ipc.emit('enterprise-dsh:place', event, [scene + '/preview', null, 2, false])
      place(null)
      await new Promise(resolve => setImmediate(resolve))
      assert.equal(owner.views.length, 0, 'local mode must not preload the remote listing')

      const rect = [0, 0, 480, 360]
      place(rect)
      place(rect)
      await new Promise(resolve => setImmediate(resolve))
      assert.equal(owner.views.length, 1)
      const [listing] = owner.views
      assert.equal(listing.webContents.getURL(), 'https://example.test/enterprise/workbench/panes/files/')
      place(null)
      assert.equal(listing.visible, false)
      place(rect)
      assert.equal(listing.visible, true)
      assert.deepEqual(owner.views, [listing])
      const url = 'https://example.test/enterprise/deliveries/workflow-1/version-1/preview'
      listing.webContents.openHandler({ url })
      await new Promise(resolve => setImmediate(resolve))
      assert.equal(owner.views[1].webContents.getURL(), url, 'the hidden receiver must accept previews')
    })
  }

  for (const plan of ['runs/auxiliary', 'agent-center/business-plan']) {
    await t.test('canonical plan return never offers an unavailable canvas in ' + plan, async t => {
      const owner = await openWorkbench()
      t.after(() => owner.destroy())
      const { ipc, mainFrame } = owner.webContents
      const event = { senderFrame: mainFrame }
      const canvas = 'agent-center/business-main', rect = [0, 0, 640, 410]
      ipc.emit('enterprise-dsh:active-local-scene', event, plan.split('/')[0])
      ipc.emit('enterprise-dsh:place', event, [plan, rect, 3])
      await new Promise(resolve => setImmediate(resolve))
      const guest = owner.views[0].webContents
      const url = 'https://example.test/enterprise/workbench/panes/workflow-canvas/'
      const page = guest.getURL()
      assert.equal(page, 'https://example.test/enterprise/workbench/panes/workflow-plan/')
      const link = { href: url, className: 'button secondary small', textContent: '返回工作流画布', dataset: {},
        removeAttribute(name) { delete this[name] } }
      const row = { style: {}, querySelector: () => link }
      link.parentElement = row
      const document = { querySelector: s => s.endsWith('a:only-child') ? link : row,
        querySelectorAll: () => link.href ? [link] : [] }
      let index = 0
      function sync() {
        for (const script of guest.scripts.slice(index)) {
          if (script.includes('workflow-page-navigation')) runInNewContext(script, { document, location: { href: guest.getURL() } })
        }
        index = guest.scripts.length
      }
      sync()
      if (link.href) {
        if (plan === 'runs/auxiliary') {
          let denied = false
          guest.emit('will-navigate', { preventDefault() { denied = true } }, url)
          assert.equal(denied, false)
          assert.equal(link.target, undefined)
          assert.equal(guest.ipc.handlers.has('enterprise-dsh:workflow-start'), false)
        } else {
          assert.equal(link.target, 'tradeloom-workflow-canvas')
          assert.equal(guest.openHandler({ url, frameName: link.target, referrer: { url: page } }).action, 'deny')
          assert.equal(owner.views.length, 1)
        }
      }
      assert.equal(link.href, undefined)
      assert.match(link.textContent, /「工作流」/)
      if (plan === 'runs/auxiliary') return
      ipc.emit('enterprise-dsh:place', event, [canvas, rect, 4])
      sync()
      assert.equal(link.href, url)
      assert.equal(link.target, 'tradeloom-workflow-canvas')
      assert.equal(link.textContent, '返回工作流画布')
      assert.equal(link.className, 'button secondary small')
      ipc.emit('enterprise-dsh:place', event, [canvas, null, 4, true])
      sync()
      assert.equal(row.style.display, 'none')
      ipc.emit('enterprise-dsh:remove', event, canvas, 'discard', 4)
      sync()
      assert.equal(link.href, undefined)
      assert.equal(row.style.display, '')
      assert.match(link.textContent, /本场景面板/)
      link.href = url + '?other'
      link.textContent = '其他操作'
      await guest.loadURL(page + '?batches=2')
      sync()
      assert.equal(link.href, url + '?other')
      assert.equal(link.textContent, '其他操作')
    })
  }
  await t.test('workflow plan hides its sole return only for an available docked canvas tab', async t => {
    const owner = await openWorkbench()
    t.after(() => owner.destroy())
    const { ipc, mainFrame } = owner.webContents
    const event = { senderFrame: mainFrame }
    const canvas = 'agent-center/business-main', plan = 'agent-center/business-plan'
    const rect = [0, 0, 660, 410]
    const place = (...args) => ipc.emit('enterprise-dsh:place', event, args)
    const scene = id => ipc.emit('enterprise-dsh:active-local-scene', event, id)
    const toggle = action => ipc.handlers.get('enterprise-dsh:workflow-placement')(event, action)
    scene('agent-center')
    place(plan, rect, 3)
    await new Promise(resolve => setImmediate(resolve))
    const guest = owner.views[0].webContents
    const planUrl = guest.getURL()
    const canvasUrl = 'https://example.test/enterprise/workbench/panes/workflow-canvas/'
    const updates = () => guest.scripts.filter(script => script.includes('业务计划导航'))
    function display(href = canvasUrl, page = guest.getURL()) {
      const row = { style: { display: '' }, querySelector(selector) {
        assert.equal(selector, ':scope > a:only-child')
        return href && { href }
      } }
      runInNewContext(updates().at(-1), { location: { href: page }, document: { querySelector(selector) {
        assert.equal(selector, '.agent-center-page > nav.workflow-page-navigation[aria-label="业务计划导航"]')
        return row
      } } })
      return row.style.display
    }
    place(canvas, null, undefined, true)
    assert.equal(updates().length, 0)
    place(canvas, null, 4, true)
    assert.equal(updates().length, 1)
    assert.equal(display(), 'none')
    assert.equal(display(null), '')
    assert.equal(display(canvasUrl + '?other'), '')
    assert.equal(display(canvasUrl, 'https://example.test/enterprise/portable-canvas/'), '')
    place(plan, [5, 5, 580, 390], 3)
    place(canvas, null, 4, true)
    place(canvas, null, 2, false)
    assert.equal(updates().length, 1)
    place(canvas, null, 4, false)
    assert.equal(display(), '')
    place(canvas, rect, 4)
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(await toggle('open'), true)
    place(canvas, null, 4, true)
    assert.equal(display(), '')
    assert.equal(await toggle('return'), false)
    assert.equal(display(), 'none')
    ipc.emit('enterprise-dsh:remove', event, canvas, 'discard', 4)
    assert.equal(display(), '')
    place(canvas, null, 5, true)
    assert.equal(display(), 'none')
    await guest.loadURL(planUrl + '?batches=7')
    assert.equal(display(), 'none')
    scene('center')
    assert.equal(display(), '')
    scene('agent-center')
    assert.equal(display(), 'none')
    const count = updates().length
    await guest.loadURL('https://example.test/enterprise/portable-canvas/')
    assert.ok(guest.scripts.some(script => script.includes('tradeloom-workflow-canvas') && script.includes('/portable-canvas/')))
    place(canvas, null, 5, false)
    place(canvas, null, 5, true)
    assert.equal(updates().length, count)
  })
  await t.test('workflow returns once to a committed owner choice using a new authorized GET', async t => {
    const id = 'agent-center/business-main'
    const root = 'https://example.test/enterprise/workbench/panes/workflow-canvas/'
    const query = '?canvas=11111111-1111-4111-8111-111111111111'
    const other = '?canvas=22222222-2222-4222-8222-222222222222'
    const run = async scenario => {
      let owns = true, generation = 0
      const authority = scenario === 'no-authority' ? undefined : { ownsSession: () => owns }
      const owner = await openWorkbench(undefined, undefined, authority)
      const { ipc, mainFrame } = owner.webContents
      const event = { senderFrame: mainFrame }
      const enter = async () => {
        ipc.emit('enterprise-dsh:active-local-scene', event, 'agent-center')
        ipc.emit('enterprise-dsh:place', event, [id, [0, 0, 680, 500], ++generation])
        await new Promise(resolve => setImmediate(resolve))
        return owner.views[0]?.webContents
      }
      const leave = reason => {
        ipc.emit('enterprise-dsh:remove', event, id, reason, generation)
        ipc.emit('enterprise-dsh:active-local-scene', event, 'center')
        assert.equal(owner.views.length, 0)
      }
      try {
        const first = await enter()
        assert.equal(first.getURL(), root)
        first.isLoadingMainFrame = () => false
        if (scenario !== 'auto') {
          first.ipc.emit('enterprise-dsh:workflow-tab-choice', {
            sender: scenario === 'other-guest' ? owner.webContents : first,
            senderFrame: scenario === 'subframe' ? { url: root } : first.mainFrame,
          }, scenario === 'malformed' ? query + '&node=1' : query)
        }
        first.emit('did-start-navigation', { isMainFrame: true })
        if (scenario === 'redirect') first.emit('will-redirect', { preventDefault() {} }, root + query)
        if (scenario === 'superseded') first.emit('did-start-navigation', { isMainFrame: true })
        await first.loadURL(root + (scenario === 'other' ? other : query))
        first.emit('did-navigate', {}, first.getURL(), scenario === 'failure' ? 404 : 200)
        if (scenario === 'history') first.emit('did-navigate-in-page', {}, first.getURL(), true)
        if (scenario === 'failed-load') first.emit('did-fail-load', {}, -2, 'failed', first.getURL(), true)
        leave(scenario === 'discard' ? 'discard' : 'scene-change')
        assert.ok(first.isDestroyed())
        if (scenario === 'lost-session') owns = false
        if (scenario === 'revoked') policy = { ...verified, ui_revision: 'changed' }
        const auth = t.mock.method(session, 'fetch')
        const second = await enter()
        assert.ok(auth.mock.callCount() > 0)
        auth.mock.restore()
        if (scenario === 'revoked') return assert.equal(second, undefined)
        assert.notEqual(second, first)
        assert.equal(second.getURL(), root + (scenario === 'chosen' ? query : ''), scenario)
        if (scenario === 'chosen') {
          leave('scene-change')
          assert.ok(second.isDestroyed())
          assert.equal((await enter()).getURL(), root, 'consumed once')
        }
      } finally {
        policy = verified
        if (!owner.isDestroyed()) owner.destroy()
      }
    }
    for (const scenario of ['chosen', 'auto', 'other-guest', 'subframe', 'malformed', 'redirect', 'superseded',
      'other', 'failure', 'history', 'failed-load', 'discard', 'no-authority', 'lost-session', 'revoked']) {
      await run(scenario)
    }
  })

  await t.test('workflow preserves a confirmed selection over repeated returns without extending its lease', async t => {
    const id = 'agent-center/business-main'
    const root = 'https://example.test/enterprise/workbench/panes/workflow-canvas/'
    const query = '?canvas=11111111-1111-4111-8111-111111111111'
    let now = Date.now(), generation = 0, status = 200, redirect = false, owns = true
    const clock = t.mock.method(Date, 'now', () => now)
    const owner = await openWorkbench(undefined, undefined, { ownsSession: () => owns })
    const { ipc, mainFrame } = owner.webContents
    const event = { senderFrame: mainFrame }
    const loads = []
    const original = Contents.prototype.loadURL
    const navigate = t.mock.method(Contents.prototype, 'loadURL', async function (url) {
      if (!url.startsWith(root)) return original.call(this, url)
      loads.push(url)
      this.isLoadingMainFrame = () => false
      this.emit('did-start-navigation', { isMainFrame: true })
      if (redirect) this.emit('will-redirect', { preventDefault() {} }, url)
      this.mainFrame.url = url
      this.emit('did-navigate', {}, url, status)
      this.emit('dom-ready')
    })
    const enter = async () => {
      ipc.emit('enterprise-dsh:active-local-scene', event, 'agent-center')
      ipc.emit('enterprise-dsh:place', event, [id, [0, 0, 680, 500], ++generation])
      await new Promise(resolve => setImmediate(resolve))
      return owner.views[0]?.webContents
    }
    const leave = () => {
      ipc.emit('enterprise-dsh:remove', event, id, 'scene-change', generation)
      ipc.emit('enterprise-dsh:active-local-scene', event, 'center')
      assert.equal(owner.views.length, 0)
    }
    const choose = async view => {
      view.ipc.emit('enterprise-dsh:workflow-tab-choice', {
        sender: view, senderFrame: view.mainFrame,
      }, query)
      await view.loadURL(root + query)
      leave()
      assert.ok(view.isDestroyed())
    }
    try {
      await choose(await enter())
      for (const elapsed of [15000, 40000, 64000]) {
        now += elapsed
        const auth = t.mock.method(session, 'fetch')
        const active = await enter()
        assert.ok(auth.mock.callCount() > 0)
        auth.mock.restore()
        assert.equal(active.getURL(), root + query, 'the chosen workflow was replaced by the newest')
        leave()
        assert.ok(active.isDestroyed())
      }
      assert.deepEqual(loads, [root, ...Array(4).fill(root + query)])
      now += 1001
      const expired = await enter()
      assert.equal(expired.getURL(), root, 'return must not refresh the original two minutes')
      await choose(expired)
      status = 404
      const start = loads.length
      assert.equal(await enter(), undefined)
      assert.deepEqual(loads.slice(start), [root + query], 'deleted canvas must not fall back silently')
      status = 200
      leave()
      await choose(await enter())
      redirect = true
      await enter()
      redirect = false
      leave()
      const fresh = await enter()
      assert.equal(fresh.getURL(), root, 'a redirect must not renew a previous choice')
      await choose(fresh)
      await enter()
      leave()
      owns = false
      assert.equal((await enter()).getURL(), root)
      leave()
      owns = true
      assert.equal((await enter()).getURL(), root)
    } finally {
      clock.mock.restore()
      navigate.mock.restore()
      if (!owner.isDestroyed()) owner.destroy()
    }
  })

  await t.test('workflow reuses only the authorized root document, never a detail or explicit close', async t => {
    const owner = await openWorkbench()
    const { ipc, mainFrame } = owner.webContents
    const event = { senderFrame: mainFrame }
    const id = 'agent-center/business-main'
    const ready = []
    owner.webContents.on('enterprise-dsh:panel-ready', (key, n) => { if (key === id) ready.push(n) })
    let generation = 0
    const enter = async () => {
      ipc.emit('enterprise-dsh:active-local-scene', event, 'agent-center')
      ipc.emit('enterprise-dsh:place', event, [id, [0, 0, 680, 500], ++generation])
      await new Promise(resolve => setImmediate(resolve))
      return owner.views[0]?.webContents
    }
    const leave = (reason = 'scene-change') => {
      ipc.emit('enterprise-dsh:remove', event, id, reason, generation)
      ipc.emit('enterprise-dsh:active-local-scene', event, 'center')
      assert.equal(owner.views.length, 0)
    }
    t.after(() => { if (!owner.isDestroyed()) owner.destroy() })
    const first = await enter()
    assert.deepEqual(ready, [1])
    leave()
    assert.ok(!first.isDestroyed())
    const reply = Promise.withResolvers()
    const auth = t.mock.method(session, 'fetch', () => reply.promise)
    assert.equal(await enter(), undefined, 'wait for new policy before showing the canvas')
    assert.equal(auth.mock.callCount(), 1)
    auth.mock.restore()
    reply.resolve({ ok: true, json: async () => verified })
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(owner.views[0].webContents, first)
    assert.deepEqual(ready, [1, 2])
    for (let i = 0; i < 4; ++i) {
      leave()
      assert.equal(await enter(), first)
    }
    await first.loadURL(first.getURL() + '?canvas=11111111-1111-4111-8111-111111111111')
    leave()
    assert.ok(first.isDestroyed())
    const second = await enter()
    assert.notEqual(second, first)
    leave('discard')
    assert.ok(second.isDestroyed())
    const third = await enter()
    leave()
    const revoke = t.mock.method(session, 'fetch', async () => ({ ok: true,
      json: async () => ({ ...verified, ui_revision: 'changed' }) }))
    assert.equal(await enter(), undefined)
    revoke.mock.restore()
    assert.ok(!ready.includes(generation), 'no ready notification on revocation')
    assert.ok(owner.isDestroyed() || third.isDestroyed())
  })

  await t.test('returning to Sources requests the same read-only worksheet under fresh authority', async t => {
    const owner = await openWorkbench()
    const { ipc, mainFrame } = owner.webContents
    const event = { senderFrame: mainFrame }
    const id = 'user-profile/business-main'
    const root = 'https://example.test/enterprise/workbench/panes/sources/'
    const book = root + '00000000-0000-0000-0000-000000000001/'
    let generation = 0
    const enter = async () => {
      ipc.emit('enterprise-dsh:active-local-scene', event, 'user-profile')
      ipc.emit('enterprise-dsh:place', event, [id, [0, 0, 600, 600], ++generation])
      await new Promise(resolve => setImmediate(resolve))
      return owner.views[0]?.webContents
    }
    const leave = (reason = 'scene-change') => {
      ipc.emit('enterprise-dsh:remove', event, id, reason, generation)
      ipc.emit('enterprise-dsh:active-local-scene', event, 'center')
    }
    t.after(() => {
      policy = verified
      if (!owner.isDestroyed()) owner.destroy()
    })
    const url = book + '?sheet=2&row_start=7&col_start=6'
    let view = await enter()
    for (const href of [book, url]) {
      await view.loadURL(href)
      leave()
      assert.ok(view.isDestroyed(), 'old workbook contents must not be reused')
      view = await enter()
      assert.equal(view.getURL(), href)
    }
    for (const invalid of ['?sheet=0', '?sheet=123', '?sheet=1&sheet=2', '?row_start=1048577',
      '?col_start=16385', '?export=print', '?export=xlsx', '?pictures=1', '?tab=fields', '?token=ignored']) {
      await view.loadURL(book + invalid)
      leave()
      view = await enter()
      assert.equal(view.getURL(), root, invalid)
    }
    for (const other of [book.replace('example.test', 'different.test'),
      book.replace('example.test', 'user@example.test'), book + 'download/']) {
      await view.loadURL(other)
      leave()
      view = await enter()
      assert.equal(view.getURL(), root)
    }
    await view.loadURL(url)
    leave('discard')
    view = await enter()
    assert.equal(view.getURL(), root, 'explicit close must clear the location')
    await view.loadURL(url)
    const schedule = globalThis.setTimeout
    let expire
    const timer = t.mock.method(globalThis, 'setTimeout', (fn, ms, ...args) => {
      if (ms === 120000) {
        expire = fn
        return { unref() {} }
      }
      return schedule(fn, ms, ...args)
    })
    leave()
    timer.mock.restore()
    assert.equal(typeof expire, 'function')
    expire()
    view = await enter()
    assert.equal(view.getURL(), root, 'expired location is not restored')
    await view.loadURL(url)
    leave()
    const sibling = await openWorkbench()
    try {
      const other = sibling.webContents
      const otherEvent = { senderFrame: other.mainFrame }
      other.ipc.emit('enterprise-dsh:active-local-scene', otherEvent, 'user-profile')
      other.ipc.emit('enterprise-dsh:place', otherEvent, [id, [0, 0, 600, 600], 1])
      await new Promise(resolve => setImmediate(resolve))
      assert.equal(sibling.views[0].webContents.getURL(), root, 'a second window must start at its own list')
    } finally { sibling.destroy() }
    const loadURL = Contents.prototype.loadURL
    const attempts = []
    const load = t.mock.method(Contents.prototype, 'loadURL', async function (target) {
      attempts.push(target)
      this.emit('did-navigate', {}, target, target === url ? 404 : 200)
      return loadURL.call(this, target)
    })
    view = await enter()
    load.mock.restore()
    assert.deepEqual(attempts, [url, root], 'missing source returns to the list once')
    assert.equal(view.getURL(), root)
    await view.loadURL(url)
    leave()
    policy = { ...verified, ui_revision: 'changed' }
    await enter()
    assert.equal(owner.isDestroyed(), true, 'changed authority must close before displaying the old selection')
  })

  await t.test('workflow editor measures again before inactive show and restores the manually moved rectangle', async t => {
    const seen = []
    matchingWorkArea = { x: 2560, y: 0, width: 1920, height: 1080 }
    const owner = await openWorkbench({
      options: () => ({ x: 2600, y: 40, width: 1200, height: 800 }),
      show(win) { win.inactive = true },
      showWithin(win, rect) { seen.push(rect); win.inactive = true },
    })
    t.after(() => { if (!owner.isDestroyed()) owner.destroy() })
    owner.bounds = owner.options
    const { ipc, mainFrame } = owner.webContents
    const event = { senderFrame: mainFrame }
    const place = rect => ipc.emit('enterprise-dsh:place', event, ['agent-center/business-main', rect])
    ipc.emit('enterprise-dsh:active-local-scene', event, 'agent-center')
    place([20, 20, 820, 520])
    await new Promise(resolve => setImmediate(resolve))
    const view = owner.views[0], canvas = view.webContents
    view.getBounds = () => view.bounds
    view.getVisible = () => view.visible
    const source = canvas.getURL() + '?canvas=11111111-1111-4111-8111-111111111111'
    await canvas.loadURL(source)
    const url = source + '&node=0&revision=1'
    const request = { url, frameName: '_blank', referrer: { url: source } }
    view.visible = false
    assert.equal(canvas.openHandler(request).action, 'deny')
    view.visible = true
    const result = canvas.openHandler(request)
    assert.equal(result.action, 'allow')
    const options = result.overrideBrowserWindowOptions
    assert.equal(options.modal, false)
    assert.equal(options.parent, owner)
    assert.equal(options.webPreferences.session, session)
    assert.deepEqual([options.x, options.y, options.width, options.height], [2835, 175, 370, 270])
    const editor = new Window(options)
    const moved = { x: 3000, y: 100, width: 350, height: 260 }
    editor.getBounds = () => moved
    editor.isVisible = () => editor.inactive
    editor.hide = () => { editor.inactive = false }
    canvas.executeJavaScript = async code => code.includes('dataset.editUrl')
    editor.webContents.executeJavaScript = async code => code.includes('window.opener')
    canvas.emit('did-create-window', editor, { url })
    place([40, 80, 680, 540])
    await editor.webContents.loadURL(url)
    editor.webContents.emit('did-finish-load')
    await new Promise(resolve => setImmediate(resolve))
    assert.deepEqual(seen, [{ x: 2775, y: 215, width: 370, height: 270 }])
    place([40, 80, 720, 580])
    assert.equal(seen.length, 1)
    place(null)
    assert.equal(editor.inactive, false)
    place([40, 80, 720, 580])
    assert.deepEqual(seen[1], moved)
    assert.ok(editor.inactive && !editor.shown && !editor.focused)
    editor.destroy()
    assert.equal(canvas.openHandler(request).action, 'allow')
    const blocked = new Window(options)
    blocked.webContents.executeJavaScript = async () => true
    canvas.emit('did-create-window', blocked, { url })
    await blocked.webContents.loadURL(url)
    policy = { ...verified, ui_revision: 'changed' }
    try {
      blocked.webContents.emit('did-finish-load')
      await new Promise(resolve => setImmediate(resolve))
      assert.ok(owner.isDestroyed() && blocked.isDestroyed())
      assert.equal(seen.length, 2)
      assert.ok(!blocked.shown && !blocked.inactive)
    } finally { policy = verified }
  })

  await t.test('ERP status and node editor use the inactive surface when requested', async t => {
    const owner = await openWorkbench({
      options: () => ({ x: 2048, y: 0, width: 1200, height: 800 }),
      show(child) { child.inactive = true },
    })
    t.after(() => { if (!owner.isDestroyed()) owner.destroy() })
    const { ipc, mainFrame } = owner.webContents
    const event = { senderFrame: mainFrame }
    matchingWorkArea = { x: 2048, y: 0, width: 1920, height: 1080 }
    owner.bounds = { x: 2048, y: 0, width: 1200, height: 800 }
    const status = ipc.handlers.get('enterprise-dsh:open-erpnext-status')
    assert.equal(await status(event), true)
    const erp = windows.at(-1)
    assert.ok(erp.inactive && !erp.shown && !erp.focused)
    erp.minimized = true
    assert.equal(await status(event), true)
    assert.ok(erp.minimized && !erp.focused)
    erp.destroy()

    ipc.emit('enterprise-dsh:active-local-scene', event, 'agent-center')
    ipc.emit('enterprise-dsh:place', event, ['agent-center/business-main', [0, 0, 600, 600]])
    await new Promise(resolve => setImmediate(resolve))
    const canvas = owner.views[0].webContents
    const source = canvas.getURL() + '?canvas=11111111-1111-4111-8111-111111111111'
    await canvas.loadURL(source)
    const url = source + '&node=0&revision=1'
    assert.equal(canvas.openHandler({ url, frameName: '_blank', referrer: { url: source } }).action, 'allow')
    const editor = new Window({})
    editor.isVisible = () => editor.inactive
    editor.hide = () => { editor.inactive = false }
    canvas.executeJavaScript = async code => code.includes('dataset.editUrl')
    editor.webContents.executeJavaScript = async code => code.includes('window.opener')
    canvas.emit('did-create-window', editor, { url })
    await editor.webContents.loadURL(url)
    editor.webContents.emit('did-finish-load')
    await new Promise(resolve => setImmediate(resolve))
    assert.ok(editor.inactive && !editor.shown && !editor.focused)
    ipc.emit('enterprise-dsh:place', event, ['agent-center/business-main', null])
    assert.equal(editor.inactive, false)
    ipc.emit('enterprise-dsh:place', event, ['agent-center/business-main', [0, 0, 600, 600]])
    assert.equal(editor.inactive, true)
  })

  const personalFiles = await openEnterpriseWorkbench({
    BrowserWindow: Window, WebContentsView: View, origin: 'https://example.test', session, mode: 'personal',
    localFilePlatform: {},
  })
  try {
    const { ipc, mainFrame } = personalFiles.webContents
    const event = { senderFrame: mainFrame }
    const request = ipc.handlers.get('enterprise-dsh:local-files')
    await assert.rejects(request(event, 'products', { operation: 'current' }), /素材目录不可用/)
    ipc.emit('enterprise-dsh:active-local-scene', event, 'products')
    ipc.emit('enterprise-dsh:place', event, ['products/business-main', [0, 0, 600, 700]])
    for (let i = 0; i < 20 && !personalFiles.views.some(view =>
      view.webContents.getURL().startsWith('https://example.test/enterprise/workbench/panes/products/'));
    i++) await new Promise(resolve => setImmediate(resolve))
    const productWithoutAssistant = personalFiles.views.find(view =>
      view.webContents.getURL().startsWith('https://example.test/enterprise/workbench/panes/products/'))
    assert.ok(productWithoutAssistant)
    assert.equal(productWithoutAssistant.options.webPreferences.preload, path.resolve(__dirname, '../enterprise-dsh/draft-preload.cjs'),
      'owner inbox handoff preload requires an actual native assistant binding')
    assert.equal(productWithoutAssistant.webContents.ipc.handlers.has('enterprise-dsh:sitemap-deliveries-list'), false)
    assert.equal(await request(event, 'products', { operation: 'current' }), null)
    ipc.emit('enterprise-dsh:active-local-scene', event, 'agent-center')
    await assert.rejects(request(event, 'products', { operation: 'current' }), /素材目录不可用/)
  } finally {
    personalFiles.destroy()
  }

  const orderId = 'e2911d86-7ff4-41a2-81e4-94df0d4d6145'
  for (const [scene, canQuote] of [['trade-tasks', false], ['trade-operations', true],
    ['trade-shipping', true], ['trade-operations', false], ['erpnext', true]]) {
    const role = scene === 'trade-tasks' ? 'member' : 'owner'
    const personal = role === 'owner' ? ['trade-operations'] : ['trade-tasks']
    if (canQuote) personal.push('quotations')
    policy = { ...verified, role, capabilities: { business_data: role === 'owner', erpnext_status: scene === 'erpnext' }, workbench: { personal } }
    const desktop = await openEnterpriseWorkbench({
      BrowserWindow: Window, WebContentsView: View, origin: 'https://example.test', session, mode: 'personal',
    })
    try {
      const { ipc, mainFrame } = desktop.webContents
      const event = { senderFrame: mainFrame }
      assert.equal(await ipc.handlers.get('enterprise-dsh:detach')(event, 'erpnext'), false)
      ipc.emit('enterprise-dsh:active-local-scene', event, scene)
      ipc.emit('enterprise-dsh:place', event, [scene + '/business-main', [0, 0, 600, 600]])
      await new Promise(resolve => setImmediate(resolve))
      const [panel] = desktop.views
      assert.equal(panel.options.webPreferences.preload, path.resolve(__dirname, '../enterprise-dsh/draft-preload.cjs'))
      assert.equal(panel.webContents.backgroundThrottling, false, 'visible guest must produce frames even when Windows reports it occluded')
      desktop.isMinimized = () => true
      desktop.emit('minimize')
      assert.equal(panel.webContents.backgroundThrottling, true, 'no foreground rendering while minimized')
      desktop.isMinimized = () => false
      desktop.emit('restore')
      assert.equal(panel.webContents.backgroundThrottling, false)
      assert.equal(panel.options.webPreferences.contextIsolation, true)
      assert.equal(panel.options.webPreferences.nodeIntegration, false)
      const pane = '/enterprise/workbench/panes/' + (scene === 'erpnext' ? 'trade-operations' : scene) + '/'
      assert.equal(panel.webContents.getURL(), 'https://example.test' + pane + (scene === 'erpnext' ? '?workspace=erp' : ''))
      for (const [target, allowed] of [
        [pane + '?order=12&tab=items&copy=1', true],
        [pane, true],
        ['/enterprise/workbench/panes/erpnext-status/', scene === 'erpnext'],
        ['/enterprise/workbench/panes/erpnext-status/?workspace=erp', false],
        ['/enterprise/workbench/panes/trade-shipping/?order=' + orderId + '&tab=items&copy=1', role === 'owner'],
        ['/enterprise/workbench/panes/trade-operations/?order=' + orderId, role === 'owner'],
        ['/enterprise/workbench/panes/trade-tasks/?order=' + orderId, role === 'member'],
        ['/enterprise/workbench/panes/orders/?order_key=1', role === 'owner'],
        ['/enterprise/business/quotation-drafts/?draft=' + orderId, canQuote],
        ['/enterprise/console/', false], ['https://other.test/enterprise/workbench/panes/' + scene + '/', false],
      ]) {
        for (const action of ['will-navigate', 'will-redirect', 'will-frame-navigate']) {
          let prevented = false
          panel.webContents.emit(action, { url: new URL(target, 'https://example.test').href, preventDefault() { prevented = true } })
          assert.equal(prevented, !allowed, role + ' ' + action + ' ' + target)
        }
      }
      const guest = panel.webContents
      const destination = new URL(pane + '?order=' + orderId + '&tab=design', guest.getURL()).href
      const eventData = { url: destination, isMainFrame: true, preventDefault() { assert.fail('valid redirect blocked') } }
      guest.emit('did-start-navigation', eventData)
      guest.emit('will-redirect', eventData, destination, false, true)
      const originalBounds = panel.bounds
      panel.visible = false
      panel.bounds = null
      let paints = 0
      guest.invalidate = () => { paints++ }
      await guest.loadURL(destination)
      guest.emit('did-finish-load')
      assert.equal(paints, 1)
      assert.equal(panel.visible, true)
      assert.deepEqual(panel.bounds, originalBounds)
      ipc.emit('enterprise-dsh:place', event, [scene + '/business-main', null])
      guest.emit('did-finish-load')
      assert.equal(panel.visible, false)
      assert.equal(guest.backgroundThrottling, true, 'hidden tabs use normal throttling')
      assert.equal(paints, 1)
      guest.emit('did-fail-load', {}, -3, '', destination, true)
      guest.emit('did-fail-load', {}, -101, '', destination, false)
      assert.equal(guest.isDestroyed(), false)
      ipc.emit('enterprise-dsh:place', event, [scene + '/business-main', [0, 0, 600, 600]])
      if (scene === 'trade-operations' || scene === 'erpnext') {
        guest.ipc.emit('tradeloom:document-edited', { senderFrame: guest.mainFrame })
        const id = scene + '/business-main'
        ipc.emit('enterprise-dsh:remove', event, id, 'scene-change')
        assert.equal(guest.isDestroyed(), false)
        assert.equal(panel.visible, false)
        ipc.emit('enterprise-dsh:active-local-scene', event, 'trade-shipping')
        ipc.emit('enterprise-dsh:active-local-scene', event, scene)
        ipc.emit('enterprise-dsh:place', event, [id, [0, 0, 600, 600], 4])
        await new Promise(resolve => setImmediate(resolve))
        assert.equal(desktop.views[0], panel, 'edited form must retain the actual guest and its file inputs')
        assert.equal(panel.visible, true)
        assert.equal(guest.backgroundThrottling, false, 'resumed draft paints without reloading')
      }
      let failed
      desktop.webContents.once('enterprise-dsh:panel-unavailable', id => { failed = id })
      guest.emit('did-fail-load', {}, -101, '', destination, true)
      assert.equal(guest.isDestroyed(), true)
      assert.equal(failed, scene + '/business-main')
    } finally { desktop.destroy() }
  }

  for (const [status, query] of [[403, '?workspace=erp'], [204, '?workspace=erp'], [200, ''], [200, '?workspace=other']]) {
    const base = 'https://example.test/enterprise/workbench/panes/trade-operations/'
    const id = 'erpnext/business-main'
    const loads = []
    const original = Contents.prototype.loadURL
    const mocked = t.mock.method(Contents.prototype, 'loadURL', async function (url) {
      if (!url.startsWith(base)) return original.call(this, url)
      loads.push(url)
      this.mainFrame.url = base + query
      this.emit('did-navigate', {}, this.mainFrame.url, status)
      this.emit('dom-ready')
    })
    policy = { ...verified, workbench: { personal: ['trade-operations'] } }
    const desktop = await openEnterpriseWorkbench({
      BrowserWindow: Window, WebContentsView: View, origin: 'https://example.test', session, mode: 'personal',
    })
    try {
      const { ipc, mainFrame } = desktop.webContents
      const failures = []
      desktop.webContents.on('enterprise-dsh:panel-unavailable', key => failures.push(key))
      ipc.emit('enterprise-dsh:active-local-scene', { senderFrame: mainFrame }, 'erpnext')
      ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, [id, [0, 0, 600, 600]])
      await new Promise(resolve => setImmediate(resolve))
      assert.deepEqual(loads, [base + '?workspace=erp'])
      assert.deepEqual(failures, [id])
      assert.equal(desktop.views.length, 0)
    } finally { mocked.mock.restore(); desktop.destroy() }
  }

  policy = { ...verified, workbench: { personal: ['records', 'trade-operations', 'customers', 'quotations'] } }
  const ownerHome = await openEnterpriseWorkbench({
    BrowserWindow: Window, WebContentsView: View, origin: 'https://example.test', session, mode: 'personal',
  })
  try {
    const { ipc, mainFrame } = ownerHome.webContents
    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['center/business-main', [0, 0, 600, 600]])
    await new Promise(resolve => setImmediate(resolve))
    const [home] = ownerHome.views
    for (const route of ['workbench/panes/trade-operations/', 'workbench/panes/trade-operations/?directory=suppliers',
      'workbench/panes/trade-operations/?directory=buyers', 'workbench/panes/trade-shipping/?order=' + orderId,
      'business/quotation-sourcing/', 'business/quotation-drafts/', 'workbench/panes/customers/', 'business/prospecting/']) {
      home.webContents.emit('will-navigate', { url: 'https://example.test/enterprise/' + route,
        preventDefault() { assert.fail(route) } })
    }
  } finally { ownerHome.destroy() }

  policy = { ...verified, workbench: { ...verified.workbench, personal: ['records'] } }
  policy = { ...policy, role: 'registrar' }
  const limited = await openEnterpriseWorkbench({
    BrowserWindow: Window, WebContentsView: View, origin: 'https://example.test', session, mode: 'personal',
    localFilePlatform: {},
  })
  try {
    assert.equal(limited.webContents.ipc.handlers.has('enterprise-dsh:local-files'), false)
  } finally { limited.destroy() }
  policy = { ...policy, role: verified.role }
  const overviewOnly = await openEnterpriseWorkbench({
    BrowserWindow: Window, WebContentsView: View, origin: 'https://example.test', session, mode: 'personal',
  })
  try {
    const { ipc, mainFrame } = overviewOnly.webContents
    const bounds = [0, 0, 600, 600]
    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['center/business-main', bounds])
    ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, ['center/preview', bounds])
    await new Promise(resolve => setImmediate(resolve))
    const [overview] = overviewOnly.views
    await overview.webContents.loadURL('https://example.test/enterprise/workbench/panes/files/')
    assert.deepEqual(overview.webContents.openHandler({
      url: 'https://example.test/enterprise/deliveries/workflow-1/version-1/preview',
    }), { action: 'deny' })
    await new Promise(resolve => setImmediate(resolve))
    assert.deepEqual(overviewOnly.views, [overview])
  } finally {
    overviewOnly.destroy()
    policy = verified
  }

  const server = await openEnterpriseWorkbench({
    BrowserWindow: Window, WebContentsView: View, origin: 'https://example.test', session, mode: 'server',
    openPersonalConnection,
  })
  try {
    const { ipc, mainFrame } = server.webContents
    const serverScenes = ipc.handlers.get('enterprise-dsh:scenes')({ senderFrame: mainFrame }).scenes
    assert.doesNotThrow(() => {
      ipc.emit('enterprise-dsh:active-local-scene', { senderFrame: mainFrame }, serverScenes[0].id)
    })
    assert.equal(ipc.handlers.has('enterprise-dsh:local-files'), false)
    assert.equal(ipc.handlers.get('enterprise-dsh:scenes')({ senderFrame: mainFrame }).workflowPopout, false)
    assert.equal(ipc.handlers.get('enterprise-dsh:scenes')({ senderFrame: mainFrame }).erpnextStatus, false)
    assert.equal(await ipc.handlers.get('enterprise-dsh:open-erpnext-status')({ senderFrame: mainFrame }), false)
    assert.equal(await ipc.handlers.get('enterprise-dsh:workflow-placement')({ senderFrame: mainFrame }, 'open'), null)
    assert.equal(ipc.handlers.get('enterprise-dsh:personal-connection')({ senderFrame: mainFrame }), false)
    ipc.emit('enterprise-dsh:theme', { senderFrame: mainFrame }, light)
    for (const id of ['console', 'login-security', 'credentials']) {
      ipc.emit('enterprise-dsh:place', { senderFrame: mainFrame }, [id, [0, 0, 600, 600]])
    }
    await new Promise(resolve => setImmediate(resolve))
    const [overview, security, credentials] = server.views.map(view => view.webContents)
    assert.match(overview.scripts.at(-1), /dataset\.colorScheme = "light"/)
    assert.match(security.scripts.at(-1), /dataset\.colorScheme = "light"/)
    const sheets = new Map()
    let nextSheet = 0
    credentials.insertCSS = async css => { sheets.set(++nextSheet, css); return nextSheet }
    credentials.removeInsertedCSS = async key => { sheets.delete(key) }
    ipc.emit('enterprise-dsh:theme', { senderFrame: mainFrame }, dark)
    await new Promise(resolve => setImmediate(resolve))
    assert.match([...sheets.values()][0], /color-scheme:dark;--bg:#[0-9a-f]{6}/i)
    ipc.emit('enterprise-dsh:theme', { senderFrame: mainFrame }, light)
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(sheets.size, 1)
    assert.match([...sheets.values()][0], /color-scheme:light;/)
    await credentials.loadURL('https://other.test/enterprise/console/panes/credentials/')
    ipc.emit('enterprise-dsh:theme', { senderFrame: mainFrame }, dark)
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(nextSheet, 2)
    await overview.loadURL(security.getURL())
    assert.match(overview.scripts.at(-1), /dataset\.colorScheme = "dark"/)
    assert.deepEqual(credentials.scripts, [])
  } finally {
    server.destroy()
  }
})


test('owner Product handoff mounts its restricted preload and records an exact assistant queue receipt', async t => {
  const Module = require('node:module')
  const originalLoad = Module._load
  let dialogResponse = 0
  let cancelOnDialog = false
  let activeProductGuest
  const dialogs = []
  Module._load = function(request, parent, isMain) {
    if (request === 'electron') return {
      screen: {}, Menu: { buildFromTemplate: items => ({ popup() { return items } }) },
      dialog: { async showMessageBox(window, options) {
        dialogs.push({ window, options, signalAbortedAtShow: options.signal.aborted })
        if (cancelOnDialog) {
          const url = 'https://enterprise.fixture.test/enterprise/workbench/panes/products/?q=sku#owner-market-trials'
          activeProductGuest.mainFrame.url = url
          activeProductGuest.emit('did-navigate-in-page', {}, url, true, true)
        }
        return { response: dialogResponse }
      } },
      app: { getPath: () => tmpdir(), getVersion: () => 'test' },
    }
    return originalLoad.call(this, request, parent, isMain)
  }
  t.after(() => { Module._load = originalLoad })
  const { openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs')

  const origin = 'https://enterprise.fixture.test'
  const taskId = 'a'.repeat(32)
  const attemptId = 'b'.repeat(32)
  const counts = { added: 2, removed: 1, modified: 3, total: 12, sitemaps: 2 }
  const calls = [], forwards = []
  let status = 'ready'
  const item = () => ({ task_id: taskId, event_revision: 8, counts, delivery_status: status,
    accepted_at: '2026-12-12T00:00:00Z' })
  const session = { async fetch(url, options = {}) {
    calls.push({ url, options })
    if (url === origin + '/enterprise/capabilities/?ui=1') return Response.json(verified)
    if (url === origin + '/enterprise/workbench/assistant/sitemap-deliveries/') {
      return Response.json({ csrf_token: 'fixture-csrf-token', items: [item()] })
    }
    if (url.endsWith('/claim/')) {
      status = 'sending'
      return Response.json({ task_id: taskId, attempt_id: attemptId, event_revision: 8,
        counts, delivery_status: 'sending' })
    }
    if (url.endsWith('/receipt/')) {
      const body = JSON.parse(options.body)
      status = body.status
      return Response.json({ task_id: taskId, delivery_status: status })
    }
    throw new Error('unexpected Product handoff request')
  } }
  const partitions = []
  const makePartition = () => {
    const partition = new EventEmitter()
    partition.closeAllConnections = async () => { disconnected++ }
    partition.protocol = { handle() {}, unhandle() {} }
    partition.webRequest = { onBeforeRequest() {}, onBeforeSendHeaders() {} }
    partition.setPermissionRequestHandler = () => {}
    partition.setPermissionCheckHandler = () => {}
    partitions.push(partition)
    return partition
  }
  class Contents extends EventEmitter {
    constructor() {
      super()
      this.mainFrame = { url: '', frames: [] }
      this.sent = []
      this.ipc = Object.assign(new EventEmitter(), {
        handlers: new Map(),
        handle: (name, handler) => this.ipc.handlers.set(name, handler),
      })
    }
    setWindowOpenHandler() {}
    getURL() { return this.mainFrame.url }
    isDestroyed() { return this.closed === true }
    send(name, ...args) { this.sent.push({ name, args }) }
    close() { this.closed = true; this.emit('destroyed') }
    async executeJavaScript() { return true }
    async loadURL(url) {
      this.mainFrame.url = url
      if (url === 'dsh-app://app/') {
        const event = { sender: this, senderFrame: this.mainFrame }
        const descriptor = await this.ipc.handlers.get('dsh-desktop:native-surface-descriptor')(event)
        await this.ipc.handlers.get('dsh-desktop:native-surface-mounted')(event, descriptor)
      }
      this.emit('dom-ready')
      if (new URL(url).pathname === '/enterprise/workbench/panes/products/') {
        const nonce = `document-nonce-${this.sent.length + 1}`
        this.ipc.emit('enterprise-dsh:sitemap-delivery-preload-ready',
          { sender: this, senderFrame: this.mainFrame }, nonce)
      }
    }
  }
  class Window extends EventEmitter {
    constructor() {
      super()
      this.webContents = new Contents()
      this.views = []
      this.contentView = {
        addChildView: view => this.views.push(view),
        removeChildView: view => { const index = this.views.indexOf(view); if (index >= 0) this.views.splice(index, 1) },
      }
    }
    async loadFile(file, options = {}) {
      const url = pathToFileURL(file)
      if (options.query) url.search = new URLSearchParams(options.query)
      this.webContents.mainFrame.url = url.href
    }
    isDestroyed() { return this.closed === true }
    isMinimized() { return false }
    isVisible() { return true }
    getContentBounds() { return { width: 1200, height: 800 } }
    show() {}
    destroy() { this.closed = true; this.emit('closed') }
  }
  class View {
    constructor(options) { this.options = options; this.webContents = new Contents() }
    setBounds() {}
    setVisible() {}
  }
  let assistantOpens = 0, disconnected = 0, invalidations = 0, bindingValid = true
  const win = await openEnterpriseWorkbench({
    BrowserWindow: Window, WebContentsView: View, origin, mode: 'personal', session,
    nativeAssistant: { async open({ signal }) {
      assistantOpens++
      const transport = {
        invalidateGrants() { invalidations++ },
        signal,
        async issueSceneMemoryOriginGrant(event, request) {
          assert.equal(event.sender.getURL(), 'dsh-app://app/')
          assert.equal(request.endpoint, 'session/prompt')
          return { token: 'fixture-origin-grant' }
        },
        async forward(request) {
          const body = JSON.parse(Buffer.from(await request.arrayBuffer()).toString('utf8'))
          forwards.push(body)
          return Response.json({ type: 'server-response', rpcId: body.rpcId,
            result: { ok: true, value: { accepted: true } } })
        },
        webSocketHeaders: () => ({ requestHeaders: {} }),
        boot: () => ({ streamBaseUrl: 'http://127.0.0.1:12345', injections: [] }),
      }
      return { sessionId: 'owner-product-session', bindingRevision: '4', transport,
        isCurrent: () => !signal.aborted,
        verifyWorkflowBinding: async current => bindingValid && current(),
        frontendRoot: __dirname, preloadPath: path.join(__dirname, 'fixture-preload.cjs') }
    } },
    sessionFromPartition: makePartition,
  })
  t.after(() => { if (!win.isDestroyed()) win.destroy() })
  const local = { senderFrame: win.webContents.mainFrame }
  const sceneState = win.webContents.ipc.handlers.get('enterprise-dsh:scenes')({ senderFrame: local.senderFrame })
  assert.ok(sceneState.assistantSeats.some(seat => seat.id === 'products/native-chat'
    && seat.fixed === true && seat.roleId === 'product'))
  win.webContents.ipc.emit('enterprise-dsh:active-local-scene', local, 'products')
  win.webContents.ipc.emit('enterprise-dsh:place', local, ['products/business-main', [0, 0, 600, 700]])
  win.webContents.ipc.emit('enterprise-dsh:place', local, ['products/native-chat', [610, 0, 1200, 700]])
  for (let i = 0; i < 20 && assistantOpens === 0; i++) await new Promise(resolve => setImmediate(resolve))
  for (let i = 0; i < 20 && win.views.length < 2; i++) await new Promise(resolve => setImmediate(resolve))
  const productView = win.views.find(view => view.webContents.getURL().startsWith(origin + '/enterprise/workbench/panes/products/'))
  const productGuest = productView?.webContents
  activeProductGuest = productGuest
  const assistantGuest = win.views.find(view => view.webContents.getURL() === 'dsh-app://app/')?.webContents
  assert.ok(productGuest)
  assert.ok(assistantGuest, 'mounted views: ' + win.views.map(view => view.webContents.getURL()).join(', '))
  assert.equal(assistantOpens, 1)
  assert.equal(productView.options.webPreferences.sandbox, true)
  assert.equal(productView.options.webPreferences.contextIsolation, true)
  assert.equal(productView.options.webPreferences.nodeIntegration, false)
  assert.equal(productView.options.webPreferences.preload,
    path.join(path.dirname(require.resolve('../enterprise-dsh/host.cjs')), 'sitemap-delivery-preload.cjs'))
  assert.ok(productView.options.webPreferences.additionalArguments.includes('--tradeloom-sitemap-delivery'))
  const hostReady = () => productGuest.sent.filter(message =>
    message.name === 'enterprise-dsh:sitemap-delivery-host-ready')
  assert.equal(hostReady().length, 1, 'initial Product document is signalled after ready view allocation')

  const firstNonce = hostReady()[0].args[0]
  const reloadedProductUrl = origin + '/enterprise/workbench/panes/products/?q=sku#owner-market-trials'
  productGuest.emit('did-start-navigation', { isMainFrame: true })
  productGuest.mainFrame.url = reloadedProductUrl
  productGuest.emit('dom-ready')
  productGuest.ipc.emit('enterprise-dsh:sitemap-delivery-preload-ready',
    { sender: productGuest, senderFrame: productGuest.mainFrame }, 'reload-document')
  assert.equal(hostReady().length, 2, 'ordinary Product reload receives one fresh readiness signal')
  assert.notEqual(hostReady()[1].args[0], firstNonce)
  productGuest.mainFrame.url = reloadedProductUrl + '&view=grid'
  productGuest.emit('did-navigate-in-page', {}, productGuest.mainFrame.url, true, true)
  assert.equal(hostReady().length, 2, 'hash/filter navigation does not repeat the inbox readiness handshake')

  const event = { sender: productGuest, senderFrame: productGuest.mainFrame }
  const list = productGuest.ipc.handlers.get('enterprise-dsh:sitemap-deliveries-list')
  const send = productGuest.ipc.handlers.get('enterprise-dsh:sitemap-delivery-send')
  assert.deepEqual(await list(event), { status: 'ok', items: [item()] })
  assert.deepEqual(await send(event, taskId), { status: 'cancelled' })
  assert.equal(calls.some(call => call.url.endsWith('/claim/')), false)
  assert.equal(forwards.length, 0)

  dialogResponse = 1
  cancelOnDialog = true
  assert.deepEqual(await send(event, taskId), { status: 'cancelled' }, 'navigation during native preview cancels before claim')
  assert.equal(calls.some(call => call.url.endsWith('/claim/')), false)
  cancelOnDialog = false
  const filteredProductURL = 'https://enterprise.fixture.test/enterprise/workbench/panes/products/?q=sku#owner-market-trials'
  productGuest.mainFrame.url = filteredProductURL
  productGuest.emit('did-navigate-in-page', {}, filteredProductURL, true, true)

  dialogResponse = 1
  assert.deepEqual(await send(event, taskId), { status: 'queued', receiptSaved: true })
  assert.equal(dialogs.length, 3)
  assert.equal(dialogs[2].signalAbortedAtShow, false)
  assert.match(dialogs[2].options.detail, /新增 2，移除 1，修改 3，合计 12，站点地图 2/)
  assert.deepEqual(calls.filter(call => call.url.endsWith('/claim/')).map(call => call.options.body), ['{}'])
  const claim = calls.find(call => call.url.endsWith('/claim/'))
  const receipt = calls.find(call => call.url.endsWith('/receipt/'))
  for (const call of [claim, receipt]) {
    assert.equal(call.options.headers.Origin, origin)
    assert.equal(call.options.headers.Referer, filteredProductURL)
    assert.equal(call.options.headers['x-csrftoken'], 'fixture-csrf-token')
    assert.equal(call.options.credentials, 'include')
    assert.equal(call.options.redirect, 'error')
    assert.equal(call.options.cache, 'no-store')
  }
  assert.equal(forwards.length, 1)
  assert.equal(forwards[0].rpcId, 'sitemap-' + attemptId)
  assert.equal(forwards[0].payload.args.request.sessionId, 'owner-product-session')
  const prompt = forwards[0].payload.args.request.content[0].text
  assert.match(prompt, /草拟审核建议/)
  assert.match(prompt, /不要写入业务数据/)
  assert.doesNotMatch(prompt, /[a-f0-9]{32}|https?:\/\//)
  assert.deepEqual(await send(event, taskId), { status: 'denied' }, 'queued delivery cannot be sent twice')
  assert.equal(forwards.length, 1)

  const emit = (name, ...args) => win.webContents.ipc.emit('enterprise-dsh:' + name, local, ...args)
  const settle = async () => { await new Promise(resolve => setImmediate(resolve)) }
  function leave() {
    emit('active-local-scene', 'center')
    emit('remove', 'products/native-chat', 'scene-change')
    assert.ok(!win.views.some(view => view.webContents === assistantGuest))
  }
  function enter(generation) {
    emit('active-local-scene', 'products')
    emit('place', ['products/native-chat', [610, 0, 1200, 700], generation])
  }
  leave()
  assert.equal(invalidations, 1)
  assert.equal(disconnected, 1)
  const descriptor = assistantGuest.ipc.handlers.get('dsh-desktop:native-surface-descriptor')
  await assert.rejects(descriptor({ sender: assistantGuest, senderFrame: assistantGuest.mainFrame }))
  enter(2)
  enter(3)
  await settle()
  assert.equal(assistantOpens, 1)
  assert.equal(win.views.filter(view => view.webContents === assistantGuest).length, 1)
  leave()
  bindingValid = false
  enter(4)
  await settle()
  assert.equal(assistantGuest.isDestroyed(), true)
  assert.ok(!win.views.some(view => view.webContents === assistantGuest))
})

test('enterprise surfaces yield to shell overlays and resume with current bounds', () => {
  function element(classes, left = 0, right = 300) {
    return { classList: new Set(classes), display: 'block', zIndex: '0', hidden: false,
      getBoundingClientRect: () => ({ left, right, top: 0, bottom: 200, width: right - left, height: 200 }) }
  }
  const panel = element([])
  const content = element([])
  const sibling = element(['panel-expanded'], 300, 600)
  const menu = element([], 250, 450)
  const modal = element([])
  modal.hidden = true
  const state = { drag: false, menus: [], toolbar: [], expanded: [] }
  const context = {
    window: {}, getComputedStyle: node => node,
    document: {
      body: element([]),
      getElementById: id => id === 'modal-mask' ? modal : null,
      querySelector: selector => selector === '#grid .panel.dragging' && state.drag === 'panel'
        || selector === '#grid .pi-tab-dragging' && state.drag === 'tab',
      querySelectorAll: selector => selector.includes('.pi-menu') ? state.menus
        : selector.includes('.titlebar-overflow-menu') ? state.toolbar : state.expanded,
    },
  }
  for (const node of [panel, sibling, context.document.body]) node.classList.contains = node.classList.has
  runInNewContext(readFileSync(require.resolve('../enterprise-dsh/panel-renderers.js'), 'utf8'), context)
  const bounds = () => JSON.stringify(context.enterpriseSurfaceBounds(panel, content))
  assert.equal(bounds(), '[0,0,300,200]')
  // Moving either grip must never blank native content under the stationary shell.
  for (const type of ['panel', 'tab']) {
    state.drag = type
    assert.equal(bounds(), '[0,0,300,200]')
  }
  state.drag = false
  state.menus = [menu]
  assert.equal(bounds(), 'null')
  state.menus = [sibling]
  assert.equal(bounds(), '[0,0,300,200]')
  state.menus = []
  const toolbar = element([], 303, 515)
  state.toolbar = [toolbar]
  context.document.body.classList.add('titlebar-overflow-open')
  assert.equal(bounds(), '[0,0,300,200]', 'uncovered panel should not disappear')
  state.toolbar = [menu]
  assert.equal(bounds(), 'null')
  context.document.body.classList.delete('titlebar-overflow-open')
  assert.equal(bounds(), 'null', 'mobile link also uses an overflow dialog')
  menu.hidden = true
  assert.equal(bounds(), '[0,0,300,200]')
  menu.hidden = false
  state.toolbar = []
  modal.hidden = false
  assert.equal(bounds(), 'null')
  modal.hidden = true
  state.expanded = [sibling]
  assert.equal(bounds(), '[0,0,300,200]')
  const below = element(['panel-expanded'])
  below.classList.contains = below.classList.has
  below.getBoundingClientRect = () => ({ left: 20, right: 240, top: 200, bottom: 480 })
  state.expanded = [below]
  assert.equal(bounds(), '[0,0,300,200]', 'vertical siblings must not blank each other')
  state.expanded = [sibling]
  sibling.classList.add('pi-maximized')
  assert.equal(bounds(), 'null')
  state.expanded = [panel]
  assert.equal(bounds(), '[0,0,300,200]')
  panel.classList.add('pi-tab-inactive')
  assert.equal(bounds(), 'null')
})

test('Server pairs account and membership directories with scoped permission panels', () => {
  const server = grants => projectWorkbench({ ...verified, workbench: { server: grants } }, 'server')
  const paired = server(['accounts', 'permissions', 'groups'])
  assert.deepEqual(paired.scenes.map(scene => scene.panels.map(p => p.surfaceId)),
    [['accounts', 'permissions'], ['members', 'groups']])
  for (const scene of paired.scenes) {
    assert.equal(scene.panels[0].col + scene.panels[0].w, scene.panels[1].col)
    assert.equal(scene.panels[1].col + scene.panels[1].w, scene.cols + 1)
    assert.ok(scene.panels.every(p => paired.routes.has(p.surfaceId)))
  }
  assert.equal(server(['accounts', 'permissions']).routes.has('members'), false)
  assert.equal(server(['groups']).routes.has('accounts'), false)
  assert.equal(server(['groups']).routes.has('members'), false)
})

test('component groups respect scene layout, explicit splits and permission changes', t => {
  const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
  const destination = mkdtempSync(path.join(tmpdir(), 'tl-component-tabs-'))
  t.after(() => rmSync(destination, { recursive: true, force: true }))
  stageRenderer(destination)
  const storage = new Map()
  const scope = { addEventListener() {}, localStorage: { getItem: key => storage.get(key) ?? null } }
  runInNewContext(readFileSync(path.join(destination, 'replica-ui/panel-tabs.js'), 'utf8'),
    { window: scope, document: scope })
  const api = scope.sourcePanelTabs
  const scene = { sceneId: 'products', geometry: ['products-main', 'files', 'preview'].map(id => ({ id })) }
  assert.equal(api.groups(scene).length, 1)
  assert.equal(api.groups({ ...scene, sceneId: 'accounts' }).length, 3)
  storage.set('uiPanelSplitTree:v2', JSON.stringify({ scenes: { products: {} } }))
  assert.equal(api.groups(scene).length, 3)
  storage.clear()
  const separate = api.normalize(undefined, scene.geometry.map(item => item.id))
  storage.set(api.storageKey, JSON.stringify(api.nextStore(scene, separate)))
  assert.equal(api.groups(scene).length, 3)
  storage.clear()
  const grouped = api.groups(scene)
  grouped[0].active = 'preview'
  storage.set(api.storageKey, JSON.stringify(api.nextStore(scene, grouped)))
  const restricted = { ...scene, geometry: scene.geometry.slice(0, 2) }
  assert.equal(api.groups(restricted)[0].active, 'products-main')
  assert.equal(api.groups(scene)[0].active, 'preview')
  const reopen = () => {
    const fresh = { addEventListener() {}, localStorage: scope.localStorage }
    runInNewContext(readFileSync(path.join(destination, 'replica-ui/panel-tabs.js'), 'utf8'),
      { window: fresh, document: fresh })
    return fresh.sourcePanelTabs.groups(scene)
  }
  assert.equal(reopen()[0].active, 'preview')
  storage.set(api.storageKey, JSON.stringify(api.nextStore(scene, separate)))
  assert.equal(reopen().length, 3)
  for (const damaged of [null, [], { bad: true }, [null], [grouped[0], grouped[0]],
    [{ slot: 'retired', active: 'retired', tabs: ['retired'] }]]) {
    const raw = JSON.stringify({ products: damaged, center: [{ active: 'other' }] })
    storage.set(api.storageKey, raw)
    assert.equal(reopen().length, 1, 'invalid groups should recover the product default')
    assert.equal(storage.get(api.storageKey), raw)
  }
  storage.set('uiPanelSplitTree:v2', JSON.stringify({ scenes: { products: {} } }))
  assert.equal(reopen().length, 3, 'explicit splits take precedence during recovery')
})

test('center resize only repaints the fixed owner seat and the paired ERP view', t => {
  const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
  const root = mkdtempSync(path.join(tmpdir(), 'tl-center-resize-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  stageRenderer(root)
  const read = name => readFileSync(path.join(root, 'replica-ui', name), 'utf8')
  const scope = { addEventListener() {} }
  runInNewContext(read('panel-tabs.js'), { window: scope, document: scope })
  const rendered = []
  scope.sourcePanelTabs.render = info => rendered.push(info.sceneId)
  const source = read('panel-interactions.js')
  const update = runInNewContext(source.slice(source.indexOf('function updateClosedProjectionHandles('),
    source.indexOf('function visiblePanelsIn(')) + '; updateClosedProjectionHandles', {
    window: scope, closedPanelProjectionFor: () => null, applyClosedPanelReflow() {},
  })
  const seat = { id: 'center/native-chat', fixed: true, roleId: 'center' }
  const panel = (fixedAssistant, panelId = 'center-chat') => ({ dataset: { panelId }, __meta: { fixedAssistant } })
  for (const panels of [[], [panel()], [panel({ ...seat, fixed: false })],
    [panel({ ...seat, roleId: 'product' })], [panel({ ...seat, id: 'products/native-chat' })],
    [panel(seat, 'overview')]]) update({}, { sceneId: 'center', panels })
  update({}, { sceneId: 'erpnext', panels: [panel()] })
  assert.deepEqual(rendered, [])
  update({}, { sceneId: 'center', panels: [panel(seat)] })
  update({}, { sceneId: 'erpnext', panels: [panel(), panel()] })
  assert.deepEqual(rendered, ['center', 'erpnext'])
})

test('enterprise navigation projects only granted documents, with scrollable tabs and legible default tabs', t => {
  const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
  const root = mkdtempSync(path.join(tmpdir(), 'tl-business-nav-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  stageRenderer(root)
  const read = name => readFileSync(path.join(root, 'replica-ui', name), 'utf8')
  const renderer = read('renderer.js')
  const source = renderer.slice(renderer.indexOf('const visibleConfiguredScenes'), renderer.indexOf('function applyTrustedSceneConfiguration'))
  const begin = renderer.indexOf("    if (config.mode === 'personal') {")
  const render = renderer.slice(begin, renderer.indexOf("    document.getElementById('brand-tip')", begin))
  const permissions = ['records', 'quotations', 'trade-operations', 'trade-tasks', 'products', 'customers', 'workflows', 'orders', 'deliveries']
  function desktop(role, personal = permissions, storage = {}, capabilities = verified.capabilities) {
    const projection = projectWorkbench({ ...verified, role, capabilities, workbench: { personal } }, 'personal')
    const scope = { addEventListener() {}, localStorage: { getItem: key => storage[key] ?? null } }
    const context = { window: scope, document: scope, data: {}, config: {
      ...projection, routes: [...projection.routes.keys()], assistantSeats: [...projection.assistantSeats.values()],
      localFileScenes: role === 'owner' ? projection.scenes.map(item => item.id) : [], businessFilePanels: [],
    } }
    runInNewContext(read('scenes-data.js'), context)
    context.configurationTemplates = scope.__SCENES__.scenes
    runInNewContext(source + render, context)
    runInNewContext(read('panel-tabs.js'), context)
    const scene = id => context.data.scenes.find(scene => scene.id === id)
    const groups = (id, width = 1200) => JSON.parse(JSON.stringify(scope.sourcePanelTabs.groups({
      sceneId: id, geometry: scene(id).panels,
      panels: id !== 'erpnext' ? undefined : scene(id).panels.map(panel => ({ dataset: { panelId: panel.id }, __meta: panel,
        closest: () => ({ clientWidth: width }) })),
    })))
    return { scene, groups, projection, data: context.data }
  }
  const statusOnly = desktop('owner', ['records'])
  assert.equal(statusOnly.scene('erpnext').name, 'ERP 库存与采购')
  assert.equal(statusOnly.projection.routes.get('erpnext/business-main'), '/enterprise/workbench/panes/erpnext-status/')
  const owner = desktop('owner')
  const { routes, assistantSeats } = owner.projection
  assert.equal(owner.data.scenes.filter(scene => scene.id === 'erpnext').length, 1)
  assert.ok(owner.data.scenes.findIndex(scene => scene.id === 'erpnext') < owner.data.scenes.findIndex(scene => scene.id === 'trade-operations'))
  const full = desktop('owner', permissions, {}, { ...verified.capabilities,
    owner_tools: true, local_workbench: true, business_data: true, order_followup: true })
  const erp = full.scene('erpnext')
  assert.equal(erp.panels.length, 2)
  assert.equal(erp.panels[0].w, 3)
  assert.equal(erp.panels[1].w, 1)
  assert.equal(erp.panels[1].surfaceId, 'center/native-chat')
  assert.ok(!full.projection.assistantSeats.has('erpnext/native-chat'))
  assert.deepEqual(full.groups('erpnext', 1040).map(group => group.tabs), [['business-main'], ['erp-center']])
  assert.deepEqual(full.groups('erpnext', 1039).map(group => group.tabs), [['business-main', 'erp-center']])
  assert.equal(full.groups('erpnext', 1040).length, 2, 'narrow display did not overwrite the wide layout')
  const savedERP = [{ slot: 'business-main', tabs: ['business-main', 'erp-center'], active: 'erp-center' }]
  const stacked = desktop('owner', permissions, { 'uiScenePanelTabs:v1': JSON.stringify({ erpnext: savedERP }) },
    { ...verified.capabilities, owner_tools: true, local_workbench: true, business_data: true, order_followup: true })
  assert.deepEqual(stacked.groups('erpnext', 1400), savedERP)
  assert.equal(desktop('owner', permissions, {}, {}).scene('erpnext'), undefined)
  assert.ok(desktop('owner', permissions, {}, {}).scene('trade-operations'))
  for (const [scene, label, path] of [
    ['erpnext', 'ERP 工作台', 'trade-operations'],
    ['trade-operations', '生产与采购', 'trade-operations'],
    ['trade-shipping', '出货与收款', 'trade-shipping'],
  ]) {
    const item = owner.scene(scene)
    assert.equal(item.name, label)
    assert.equal(item.panels.length, 1)
    assert.equal(item.panels[0].enterpriseType, 'enterprise-surface')
    assert.equal(item.panels[0].w, item.cols)
    assert.equal(item.panels[0].h, item.rows)
    assert.equal(routes.get(scene + '/business-main'), '/enterprise/workbench/panes/' + path + '/')
  }
  assert.ok([...assistantSeats.values()].every(seat => !['trade-operations', 'trade-shipping', 'quotations', 'erpnext'].includes(seat.sceneId)))
  assert.equal(owner.scene('trade-tasks'), undefined)
  assert.equal(owner.scene('order-production').name, '订单跟进')
  assert.equal(owner.scene('customers').panels.find(item => item.hostPanelId === 'native-chat').title, '共享商品助手')
  assert.deepEqual(owner.groups('quotations')[0].tabs, ['business-main', 'sourcing', 'drafts'])
  assert.deepEqual(owner.groups('agent-center')[0].tabs.slice(0, 3), ['workflow-main', 'workflow-plan', 'workflow-runs'])
  const rail = [
    { slot: 'workflow-main', active: 'workflow-main', tabs: ['workflow-main', 'workflow-plan', 'workflow-runs'] },
    { slot: 'files', active: 'files', tabs: ['files', 'preview'] },
    { slot: 'workflow-chat', active: 'workflow-chat', tabs: ['workflow-chat'] },
  ]
  const workflow = [rail[0], { slot: 'files', active: 'files', tabs: ['files'] },
    { slot: 'preview', active: 'preview', tabs: ['preview'] }, rail[2]]
  assert.deepEqual(owner.groups('agent-center'), workflow)
  const old = [{ ...rail[0], tabs: [...rail[0].tabs, ...rail[1].tabs] }, rail[2]]
  const reopen = (groups, extra = {}) => desktop('owner', permissions, {
    'uiScenePanelTabs:v1': JSON.stringify({ 'agent-center': groups }), ...extra,
  }).groups('agent-center')
  assert.deepEqual(reopen(old), workflow)
  assert.deepEqual(reopen(rail), workflow)
  const custom = [{ ...old[0], active: 'preview' }, old[1]]
  assert.deepEqual(reopen(custom), custom)
  const reordered = [{ ...old[0], tabs: [...old[0].tabs].reverse() }, old[1]]
  assert.deepEqual(reopen(reordered), reordered)
  for (const key of ['uiPanelSplitTree:v2', 'uiClosedPanels:v1', 'uiGridTrackWeights:v1', 'uiSceneLayoutPresets:v1']) {
    assert.deepEqual(reopen(old, { [key]: JSON.stringify({ scenes: { 'agent-center': {} } }) }), old)
    assert.deepEqual(reopen(rail, { [key]: JSON.stringify({ scenes: { 'agent-center': {} } }) }), rail)
  }
  const selected = [rail[0], { ...rail[1], active: 'preview' }, rail[2]]
  assert.deepEqual(reopen(selected), selected)
  // First render persists the four groups once, so later resize preferences cannot undo it.
  const renderWorkflow = (initial, blocked = false, reset = false) => {
    const key = 'uiScenePanelTabs:v1'
    const saved = { products: ['untouched'] }
    if (initial) saved['agent-center'] = initial
    const store = { [key]: JSON.stringify(saved) }
    const scope = { addEventListener() {}, localStorage: {
      getItem: name => store[name] ?? null,
      setItem(name, value) { if (blocked) throw Error('read-only'); store[name] = value },
    } }
    runInNewContext(read('panel-tabs.js'), { window: scope, document: scope })
    if (reset) {
      const code = read('panel-interactions.js')
      const presets = 'uiSceneLayoutPresets:v1'
      store[presets] = '{"agent-center":{"saved":true}}'
      const write = runInNewContext(code.slice(code.indexOf('function writeActiveLayoutPreset('),
        code.indexOf('function runLayoutPreset(')) + '; writeActiveLayoutPreset', {
        window: scope, localStorage: scope.localStorage, closedPanelStore: () => ({}), defaultClosedPanelIds: () => [],
        readTrackPreferences: () => ({ scenes: {} }), readSplitTrees: () => ({ scenes: {} }),
        TRACK_STORAGE_KEY: 'uiGridTrackWeights:v1', SPLIT_TREE_STORAGE_KEY: 'uiPanelSplitTree:v2',
        CLOSED_PANELS_STORAGE_KEY: 'uiClosedPanels:v1',
      })
      assert.equal(write({ sceneId: 'agent-center' }, { closedPanelIds: [] }, true), true)
      assert.equal(JSON.parse(store[presets])['agent-center'].saved, true)
    }
    const geometry = owner.scene('agent-center').panels
    for (const missing of ['files', 'preview', 'workflow-chat']) {
      const reduced = geometry.filter(panel => panel.id !== missing)
      const groups = scope.sourcePanelTabs.groups({ sceneId: 'agent-center', geometry: reduced })
      assert.deepEqual(Array.from(groups.flatMap(group => group.tabs)).sort(), Array.from(reduced, panel => panel.id).sort())
    }
    const panels = geometry.map(({ id }) => ({ dataset: { panelId: id }, querySelector: () => null,
      setAttribute() {}, classList: { contains: () => false, toggle() {} } }))
    const active = scope.sourcePanelTabs.render({ sceneId: 'agent-center', geometry, panels })
    assert.deepEqual(JSON.parse(store[key]).products, saved.products)
    return { active: [...active.values()], saved: JSON.parse(store[key])['agent-center'] }
  }
  for (const prior of [undefined, old, rail]) {
    const first = renderWorkflow(prior)
    assert.deepEqual(first.active, ['workflow-main', 'files', 'preview', 'workflow-chat'])
    assert.deepEqual(first.saved, workflow)
    assert.deepEqual(reopen(first.saved, { 'uiPanelSplitTree:v2': '{"scenes":{"agent-center":{}}}' }), workflow)
  }
  assert.deepEqual(renderWorkflow(old, true).saved, old)
  assert.deepEqual(renderWorkflow(custom).saved, custom)
  assert.deepEqual(renderWorkflow(selected).active, ['workflow-main', 'preview', 'workflow-chat'])
  assert.deepEqual(renderWorkflow(selected, false, true).saved, workflow)
  const planSelected = [{ ...workflow[0], active: 'workflow-plan' }, ...workflow.slice(1)]
  assert.deepEqual(renderWorkflow(planSelected).active, ['workflow-plan', 'files', 'preview', 'workflow-chat'])
  const five = [{ ...old[0], tabs: old[0].tabs.filter(id => id !== 'workflow-runs') }, old[1]]
  assert.deepEqual(reopen(five), five)
  const interactions = read('panel-interactions.js')
  const tree = runInNewContext(interactions.slice(interactions.indexOf('function defaultSceneTree('),
    interactions.indexOf('function activePanelSlots(')) + '; defaultSceneTree',
    { window: { sourcePanelTabs: { groups: () => planSelected } }, defaultClosedPanelIds: () => [] })
  const split = tree({ sceneId: 'agent-center' }, new Set(workflow.map(group => group.slot)))
  const rects = runInNewContext(interactions.slice(interactions.indexOf('function treeRects('),
    interactions.indexOf('function gridContentBounds(')) + '; treeRects')
  const positions = rects(split, { left: 0, top: 0, width: 1208, height: 808, right: 1208, bottom: 808 }, { x: 8, y: 8 })
  assert.deepEqual([...positions].map(([id, r]) => [id, r.left, r.top, r.width, r.height]), [
    ['workflow-main', 0, 0, 900, 520], ['files', 908, 0, 300, 520],
    ['preview', 0, 528, 600, 280], ['workflow-chat', 608, 528, 600, 280],
  ])
  const narrow = rects(split, { left: 0, top: 0, width: 808, height: 508, right: 808, bottom: 508 }, { x: 8, y: 8 })
  assert.equal(narrow.get('workflow-main').width, 600)
  assert.equal(narrow.get('files').width, 200)
  assert.equal(narrow.get('preview').width, 400)
  assert.equal(narrow.get('workflow-chat').top, 333)
  assert.equal(tree({ sceneId: 'agent-center' }, new Set(['workflow-main', 'workflow-chat'])), null)
  assert.equal(owner.groups('products')[1].active, 'product-chat')
  assert.equal(owner.groups('center').length, 1)
  assert.ok(owner.groups('center')[0].tabs.includes('center-chat'))
  assert.ok(!owner.scene('agent-center').panels.some(panel => panel.closedByDefault))
  const saved = desktop('owner', permissions, { 'uiClosedPanels:v1': JSON.stringify({ 'agent-center': ['workflow-plan'] }) })
  assert.ok(!saved.scene('agent-center').panels.some(panel => panel.id === 'workflow-runs'))
  assert.equal(saved.scene('agent-center').panels.find(panel => panel.id === 'workflow-plan').h, 3)
  assert.ok(saved.scene('runs'))
  const member = desktop('member')
  assert.equal(member.scene('quotations').panels.length, 1)
  assert.equal(member.projection.routes.get('quotations/business-main'), '/enterprise/business/quotations/')
  assert.equal(member.scene('trade-tasks').name, '工序待办')
  assert.ok(!member.scene('trade-operations') && !member.scene('erpnext') && !member.scene('trade-shipping'))
  assert.equal(member.projection.assistantSeats.size, 0)
  assert.equal(desktop('registrar').scene('center').name, '工厂登记')
  assert.ok(!desktop('member', ['records']).scene('trade-tasks'))
  assert.ok(!projectWorkbench(verified, 'personal', false, false).routes.has('erpnext/business-main'))
  const server = projectWorkbench({ ...verified, workbench: { server: ['connections', 'operations'] } }, 'server')
  assert.deepEqual([...server.routes], [['connections', '/enterprise/console/panes/connections/'], ['operations', '/enterprise/console/panes/operations/']])
  const tabs = [83.3, 105, 103, 88].map(scrollWidth => ({
    style: { setProperty(key, value) { this[key] = value } },
    querySelector: selector => selector === '.tab-label' ? { scrollWidth } : { offsetWidth:16 },
  }))
  const measure = runInNewContext(renderer.slice(renderer.indexOf('function measureTabWidths(nav)'),
    renderer.indexOf('function initScenarioTabBar(opts)')) + ';measureTabWidths', { tabListOf: () => tabs })
  for (const clientWidth of [180, 400]) {
    measure({ clientWidth, classList: { contains: () => false } })
    assert.ok(tabs.every(tab => !tab.hidden && tab.style['--tab-cw'] === '33px'))
    assert.deepEqual(tabs.map(tab => tab.style['--label-w']), ['86px', '107px', '105px', '90px'])
  }
  const scrollStrip = runInNewContext(renderer.slice(renderer.indexOf('    const scrollStrip = event =>'),
    renderer.indexOf("    nav.addEventListener('wheel', scrollStrip")) + ';scrollStrip')
  const strip = { scrollWidth:400, clientWidth:180, scrollLeft:0 }
  let handled = 0
  const event = { target:{ closest:() => strip }, deltaY:2, deltaMode:1, preventDefault() { handled++ } }
  scrollStrip(event)
  scrollStrip({ ...event, ctrlKey:true })
  strip.clientWidth = 400
  scrollStrip(event)
  assert.equal(handled, 1)
  assert.equal(strip.scrollLeft, 32)
  assert.doesNotMatch(renderer, /enterprise-all-scenes/)
})

test('generated workbench keeps the dragged panel in place and animates only the selected tab marker', t => {
  const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
  const root = mkdtempSync(path.join(tmpdir(), 'tl-panel-motion-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  stageRenderer(root)
  const read = name => readFileSync(path.join(root, 'replica-ui', name), 'utf8')
  const renderer = read('renderer.js')
  const snap = renderer.slice(renderer.indexOf('function findSnapTarget('), renderer.indexOf('function swapGeom('))
  const panel = left => ({ getBoundingClientRect: () => ({ left, right: left + 100, top: 0, bottom: 80,
    width: 100, height: 80 }), classList: { contains: () => false } })
  const a = panel(0), b = panel(110)
  const find = runInNewContext(snap + '\nfindSnapTarget', { grid: { querySelectorAll: () => [a, b] } })
  assert.equal(find(85, 30, a), null)
  assert.equal(find(111, 30, a).directionKey, 'left')
  assert.equal(find(150, 30, a).insert, false)

  let reduced = false
  let marker, animation
  const scope = { addEventListener() {}, localStorage: { getItem: () => 'on' } }
  const document = {
    addEventListener() {}, documentElement: { classList: { contains: () => reduced } },
    createElement: () => ({ style: {}, setAttribute() {}, remove() { marker = null },
      animate(frames, options) { animation = { frames, options }; return animation } }),
  }
  runInNewContext(read('panel-tabs.js'), { window: scope, document })
  const bar = { ...panel(100), scrollLeft: 0, append(span) { marker = span } }
  const target = { querySelectorAll: () => [],
    querySelector: selector => selector === '.pi-component-tabs' ? bar : panel(190) }
  const before = { left: 100, width: 75 }
  scope.enterprisePanelMotion.switchTab(before, target)
  assert.equal(marker.style.left, '90px')
  assert.equal(animation.options.id, 'tl-tab-slide')
  assert.equal(animation.frames[0].transform, 'translateX(-90px) scaleX(0.75)')
  animation.onfinish()
  assert.equal(marker, null)
  reduced = true
  scope.enterprisePanelMotion.switchTab(before, target)
  assert.equal(marker, null)

  scope.enterpriseWorkbench = {}
  scope.localStorage.getItem = () => 'off'
  document.body = { classList: { contains: name => name === 'solo' } }
  reduced = false
  scope.enterprisePanelMotion.switchTab(before, target)
  assert.equal(marker.style.left, '90px', 'parent re-enabled motion despite stale child storage')
  animation.onfinish()
  document.body.classList.contains = () => false
  scope.enterprisePanelMotion.switchTab(before, target)
  assert.equal(marker?.style.left, '90px', 'a failed preference write must not disable only the main marker')
  animation.onfinish()
  reduced = true
  scope.enterprisePanelMotion.switchTab(before, target)
  assert.equal(marker, null)
})

test('appearance dialog reports applied scale and motion when preference storage cannot save', t => {
  const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
  const root = mkdtempSync(path.join(tmpdir(), 'tl-appearance-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  stageRenderer(root)
  const source = readFileSync(path.join(root, 'replica-ui/renderer.js'), 'utf8')
  const section = (a, b) => source.slice(source.indexOf(a), source.indexOf(b))
  const controls = new Map()
  function make() {
    return { options: [], append(...children) { this.options.push(...children) },
      setAttribute(key, value) { if (key === 'aria-label') controls.set(value, this) },
      addEventListener(key, callback) { this[key] = callback } }
  }
  const classes = new Set()
  const window = { enterpriseWorkbench: { setPanelMotion() {} }, addEventListener() {} }
  const open = runInNewContext(section('const UI_SCALE_KEY =', 'function publishEnterprisePaneTheme(')
    + section('function applyUiScale(value) {', 'function enterpriseConnectionLabel(')
    + section('function showAppearanceSettings(', 'async function showSettings(')
    + section('function initUiPreferences() {', 'const THEME_KEY =')
    + '\ninitUiPreferences(); showAppearanceSettings', {
    window, make, el: make, openModal: (_, build) => build(make()),
    document: { body: { classList: { contains: () => false } }, documentElement: {
      dataset: { theme: 'light' }, style: { setProperty() {} },
      classList: { contains: k => classes.has(k), toggle: (k, on) => on ? classes.add(k) : classes.delete(k) },
    } },
    currentThemeMode: () => 'light', publishEnterprisePaneTheme() {}, requestAnimationFrame() {},
    localStorage: { getItem: k => k === 'uiPreviewScale' ? '0.9' : 'off',
      setItem() { throw new Error('QuotaExceededError') } },
  })
  const state = () => [controls.get('界面大小').value, controls.get('启用界面动效').checked]
  open()
  assert.deepEqual(state(), ['0.9', false])
  for (const [label, prop, value] of [['界面大小', 'value', '1.1'], ['启用界面动效', 'checked', true]]) {
    const control = controls.get(label)
    control[prop] = value
    control.change()
  }
  assert.equal(classes.has('reduce-motion'), false)
  controls.clear()
  open()
  assert.deepEqual(state(), ['1.1', true])
})

test('appearance keyboard focus stays inside the dialog and returns to its opener', t => {
  const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
  const root = mkdtempSync(path.join(tmpdir(), 'tl-appearance-keys-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  stageRenderer(root)
  const source = readFileSync(path.join(root, 'replica-ui/renderer.js'), 'utf8')
  const document = {}
  const button = () => ({ tabIndex: 0, isConnected: true, getClientRects: () => [{}],
    focus() { document.activeElement = this } })
  const opener = button(), close = button(), scale = button(), reset = button()
  const dialog = {
    contains: node => [close, scale, reset].includes(node),
    querySelectorAll: () => [close, scale, reset],
    setAttribute(k, v) { this[k] = v }, removeAttribute(k) { delete this[k] },
    addEventListener(k, fn) { this[k] = fn },
    removeEventListener(k, fn) { assert.equal(this[k], fn); delete this[k] },
  }
  const mask = { style: {} }
  let appearance = true
  const body = { replaceChildren() {}, closest: () => dialog,
    querySelector: key => appearance && key.includes('界面大小') ? scale : null }
  const nodes = { '#modal-mask': mask, '#modal-body': body, '#modal-title': {}, '#btn-tools': opener }
  const code = source.slice(source.indexOf('let toolModalBack = null'), source.indexOf('function modalRows('))
  const { openModal } = runInNewContext(code + '\nensureModalHeader = () => {}; ({openModal})', {
    $: key => nodes[key], document, window: { enterpriseWorkbench: {} },
  })
  opener.focus()
  openModal('界面大小与动效', () => {})
  assert.equal(document.activeElement, scale)
  assert.equal(dialog['aria-modal'], 'true')
  const key = (key, shiftKey = false) => {
    let blocked = false
    dialog.keydown({ key, shiftKey, preventDefault() { blocked = true }, stopPropagation() {} })
    return blocked
  }
  assert.equal(key('ArrowDown'), false)
  reset.focus()
  assert.equal(key('Tab'), true)
  assert.equal(document.activeElement, close)
  assert.equal(key('Tab', true), true)
  assert.equal(document.activeElement, reset)
  assert.equal(key('Escape'), true)
  assert.equal(mask.style.display, 'none')
  assert.equal(document.activeElement, opener)
  assert.equal(dialog.keydown, undefined)
  openModal('界面大小与动效', () => {})
  appearance = false
  openModal('其他工具', () => {})
  assert.equal(dialog.keydown, undefined)
  assert.equal(dialog['aria-modal'], undefined)
})

test('role model picker permits only the empty catalog and current session selection', async () => {
  const { createRoleGrantTransport } = require('../enterprise-dsh/native-host-origin-grant.cjs')
  const seat = { scope:'role', guestId:1, generation:1, sceneId:'products',
    panelId:'native-chat', sessionId:'current', bindingRevision:'1' }
  const sent = []
  const transport = createRoleGrantTransport({
    connected:true,
    send({ requestId, request }) {
      sent.push(request.endpoint)
      transport.accept({ requestId, grant: { token:String(requestId).repeat(43),
        hostEpoch:'test', expiresAt:Date.now() + 10000 } })
    },
  }, new AbortController().signal, () => seat)
  const issue = (method, args, extra = {}) => transport.issue({}, {
    endpoint:method, httpMethod:'POST', bodyBytes:Buffer.from(JSON.stringify({
      type:'client-request', method, rpcId:'test', payload:{ args, ...extra },
    })),
  })
  await issue('session/modelCatalog', {})
  await issue('session/selectModel', { request:{ sessionId:'current', provider:'sample', model:'test' } })
  await assert.rejects(issue('session/modelCatalog', { request:{} }), /unavailable/)
  await assert.rejects(issue('session/modelCatalog', {}, { extra:true }), /unavailable/)
  await assert.rejects(issue('session/selectModel', { request:{ sessionId:'other' } }), /unavailable/)
  await assert.rejects(issue('session/unknown', { request:{ sessionId:'current' } }), /unavailable/)
  assert.deepEqual(sent, ['session/modelCatalog', 'session/selectModel'])
})
