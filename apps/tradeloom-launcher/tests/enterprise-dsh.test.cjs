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

test('staged Server scene tabs have distinct icons when collapsed', t => {
  const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
  const { runInNewContext } = require('node:vm')
  const destination = mkdtempSync(path.join(tmpdir(), 'tl-enterprise-scene-icons-'))
  t.after(() => rmSync(destination, { recursive: true, force: true }))
  stageRenderer(destination)
  const source = readFileSync(path.join(destination, 'replica-ui/renderer.js'), 'utf8')
  const style = readFileSync(path.join(destination, 'replica-ui/style.css'), 'utf8')
  // The server shell must not mask the shared collapse animation on wide displays.
  assert.match(style, /\.tab\.tab-collapsed\s*\{\s*width:var\(--tab-cw,33px\)/)
  assert.match(style, /\.tab\s*\{[^}]*transition:[^}]*width \.24s/)
  assert.match(style, /\.tab\.tab-collapsed \.tab-label\s*\{[^}]*opacity:0/)
  assert.doesNotMatch(style, /\.enterprise-server[^{}]*\.tab-collapsed/)
  assert.match(source, /nav\.addEventListener\('mouseover',[^}]*applyTabCollapse\(nav, t\)/)
  assert.match(source, /nav\.addEventListener\('mouseout',[^}]*applyTabCollapse\(nav\)/)
  const entryHtml = readFileSync(path.join(destination, 'source-entry.html'), 'utf8')
  // local-files-ui.css loads last. A fixed-width override here used to undo
  // the animation even though every check against style.css passed.
  const finalCss = readFileSync(path.join(destination, 'replica-ui/local-files-ui.css'), 'utf8')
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

test('native business pane hides only its matching mounted pending copy', () => {
  const source = readFileSync(path.join(__dirname, '../enterprise-dsh/panel-renderers.js'), 'utf8')
  assert.match(source, /let nextEnterpriseSurfaceGeneration = 0/)
  assert.match(source, /enterprise\.placePanel\(panel\.surfaceId, bounds, generation, tabbed\)/)
  assert.match(source, /enterprise\.onPanelReady\(\(id, readyGeneration\) => \{\s*if \(id === panel\.surfaceId && readyGeneration === generation && content\.isConnected\) status\.hidden = true/)
  assert.match(source, /enterprise\.onPanelUnavailable\(\(id, failedGeneration\) => \{\s*if \(id !== panel\.surfaceId \|\| failedGeneration !== generation\) return\s*unavailable = true\s*status\.hidden = false/)
  assert.match(source, /const suppressPendingCopy = !panel\.assistantPopout && !panel\.workflowPopout\s*&& panel\.type !== 'canvas' && panel\.hostPanelId !== 'preview'/)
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
    apply(scale)
    assert.deepEqual(keys.map(key => properties.get('--ui-' + key)), expected.map(value => value + 'px'))
    assert.equal(saved.get('existing-scale-key'), String(scale))
    assert.deepEqual(uploadedThemes.at(-1), ['light', scale, 'system'])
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
    setStatus: (...status) => statuses.push(status),
    openModal(title, render) { modal = { title, body: element() }; render(modal.body) },
    closeModal() { modal = undefined },
    document: { getElementById: id => controls[id] || { textContent: modal?.title } },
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
  Object.assign(context, { ResizeObserver: class { observe() {} }, openEnterpriseConnection() {} })
  controls['enterprise-publication-entry'] = element()
  runInNewContext(segment('function initSidebarOverlay() {', "  const sidebar = document.getElementById('ui-sidebar')") + '} initSidebarOverlay()', context)
  const opening = sidebar.listeners.click()
  assert.equal(progress.hidden, false)
  assert.match(progress.textContent, /DSH 工作区/)
  assert.equal(back.disabled, true)
  await sidebar.listeners.click()
  assert.equal(calls.filter(x => x === 'sidebar').length, 1)
  toggle.reject(new Error('denied'))
  await opening
  assert.equal(progress.hidden, true)
  assert.equal(sidebar.disabled, false)
  assert.equal(back.disabled, false)
  assert.equal(statuses.at(-1)[1], true)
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

test('staged DSH tools expose Local Owner mode switches only when the authenticated edition flag is present', t => {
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
  place('groups')
  await tick()
  const groupsView = win.views.find(view => view !== consoleView)
  assert.ok(groupsView)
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
  assert.equal(groupsView.webContents.getURL(), 'https://example.test/enterprise/console/panes/permissions/?user=4')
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
    constructor() { super(); windows.push(this) }
    async loadFile(file, { query }) {
      const url = pathToFileURL(file)
      if (query) url.search = new URLSearchParams(query)
      this.webContents.mainFrame.url = url.href
    }
    destroy() { this.closed = true; this.emit('closed') }
    isDestroyed() { return this.closed === true }
    getContentBounds() { return { width: 1200, height: 800 } }
    show() {}
    focus() {}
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
      async function open(themePreferencePath, policy = verified) {
        const win = await openEnterpriseWorkbench({
          BrowserWindow: Window, WebContentsView: AccountView, origin: 'https://example.test', mode, nativeAccount,
          themePreferencePath,
          session: { fetch: async () => {
            policyReads++
            return { ok: true, json: async () => policy }
          } }, sessionFromPartition,
        })
        t.after(() => { if (!win.isDestroyed()) win.destroy() })
        return win
      }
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
      const child = windows.at(-1).webContents
      assert.equal(await child.invoke('enterprise-dsh:set-account-theme', 'light'), false)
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
    show() {}
  }
  class View {
    webContents = new Contents()
    constructor(options) { this.options = options }
    setVisible(visible) { this.visible = visible }
    setBounds(bounds) { this.bounds = bounds }
  }
  let policy = verified
  const session = { fetch: async () => ({ ok: true, json: async () => policy }) }
  let connectionOpens = 0
  const openPersonalConnection = () => { connectionOpens++; return true }
  const win = await openEnterpriseWorkbench({
    BrowserWindow: Window, WebContentsView: View, origin: 'https://example.test', session, mode: 'personal',
    openPersonalConnection,
    nativeAssistant: { async open({ signal }) {
      return { sessionId: 'role-session', bindingRevision: '1', transport: { signal },
        isCurrent: () => !signal.aborted, frontendRoot: __dirname, preloadPath: path.join(__dirname, 'fixture-preload.cjs') }
    } },
    sessionFromPartition: () => Object.assign(new EventEmitter(), {
      protocol: { handle() {}, unhandle() {} },
      webRequest: { onBeforeRequest() {}, onBeforeSendHeaders() {} },
      setPermissionRequestHandler() {}, setPermissionCheckHandler() {},
    }),
  })
  try {
    const { ipc, mainFrame } = win.webContents
    assert.doesNotThrow(() => ipc.emit('enterprise-dsh:active-local-scene', { senderFrame: mainFrame }, 'products'))
    assert.equal(ipc.handlers.has('enterprise-dsh:local-files'), false)
    ipc.emit('enterprise-dsh:theme', { senderFrame: mainFrame }, light)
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
    for (const pathname of ['/enterprise/business/quotation-drafts/from-trial/0123456789abcdef0123456789abcdef/',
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
    assert.deepEqual(files.openHandler({ url: previewUrl }), { action: 'deny' })
    await new Promise(resolve => setImmediate(resolve))
    const preview = win.views[2]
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
    detachedIpc.emit('enterprise-dsh:active-local-scene', detachedFrame, 'center')
    detachedIpc.emit('enterprise-dsh:place', detachedFrame, [chatSeat, rect])
    await new Promise(resolve => setImmediate(resolve))
    const chat = detachedOverview.views.at(-1)
    const role = chat.webContents
    const roleEvent = { sender: role, senderFrame: role.mainFrame }
    const roleCall = (channel, ...args) => role.ipc.handlers.get(channel)(roleEvent, ...args)
    const descriptor = await roleCall('dsh-desktop:native-surface-descriptor')
    assert.equal(descriptor.kind, 'role')
    await roleCall('dsh-desktop:native-surface-mounted', descriptor)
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
    assert.equal(productWithoutAssistant.options.webPreferences.preload, undefined,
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
    ['trade-shipping', true], ['trade-operations', false]]) {
    const role = scene === 'trade-tasks' ? 'member' : 'owner'
    const personal = role === 'owner' ? ['trade-operations'] : ['trade-tasks']
    if (canQuote) personal.push('quotations')
    policy = { ...verified, role, capabilities: { business_data: role === 'owner' }, workbench: { personal } }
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
      assert.equal(panel.options.webPreferences.preload, undefined)
      assert.equal(panel.webContents.getURL(), 'https://example.test/enterprise/workbench/panes/' + scene + '/')
      for (const [target, allowed] of [
        ['/enterprise/workbench/panes/' + scene + '/?order=12&tab=items&copy=1', true],
        ['/enterprise/workbench/panes/' + scene + '/', true],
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
      const destination = guest.getURL() + '?order=' + orderId + '&tab=design'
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
      assert.equal(paints, 1)
      guest.emit('did-fail-load', {}, -3, '', destination, true)
      guest.emit('did-fail-load', {}, -101, '', destination, false)
      assert.equal(guest.isDestroyed(), false)
      ipc.emit('enterprise-dsh:place', event, [scene + '/business-main', [0, 0, 600, 600]])
      let failed
      desktop.webContents.once('enterprise-dsh:panel-unavailable', id => { failed = id })
      guest.emit('did-fail-load', {}, -101, '', destination, true)
      assert.equal(guest.isDestroyed(), true)
      assert.equal(failed, scene + '/business-main')
    } finally { desktop.destroy() }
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
    ipc.emit('enterprise-dsh:theme', { senderFrame: mainFrame }, dark)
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
  const state = { drag: false, menus: [], expanded: [] }
  const context = {
    window: {}, getComputedStyle: node => node,
    document: {
      body: element([]),
      getElementById: id => id === 'modal-mask' ? modal : null,
      querySelector: selector => selector === '#grid .panel.dragging' && state.drag === 'panel'
        || selector === '#grid .pi-tab-dragging' && state.drag === 'tab',
      querySelectorAll: selector => selector === 'body > .theme-menu, .pi-menu' ? state.menus : state.expanded,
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
  modal.hidden = false
  assert.equal(bounds(), 'null')
  modal.hidden = true
  state.expanded = [sibling]
  assert.equal(bounds(), '[0,0,300,200]')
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
  function desktop(role, personal = permissions, storage = {}) {
    const projection = projectWorkbench({ ...verified, role, workbench: { personal } }, 'personal')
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
    const groups = id => JSON.parse(JSON.stringify(scope.sourcePanelTabs.groups({ sceneId: id, geometry: scene(id).panels })))
    return { scene, groups, projection, data: context.data }
  }
  const owner = desktop('owner')
  const { routes, assistantSeats } = owner.projection
  for (const [scene, label, path] of [
    ['erpnext', 'ERP 库存与采购', 'erpnext-status'],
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
  assert.equal(owner.groups('agent-center')[1].active, 'workflow-chat')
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
