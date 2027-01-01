const { appendFileSync, copyFileSync, cpSync, mkdirSync, readFileSync, writeFileSync } = require('node:fs')
const path = require('node:path')
const { paletteKeys } = require('./panel-theme.cjs')
const { customerSceneTemplate, sceneTitleOverrides } = require('./projection.cjs')

const original = path.join(__dirname, '../stage5-source06/asar/renderer/source-shell')

// Stage 6.17 source-entry shell scale presets. Keep the renderer's existing
// preference key and slot order when substituting these at staging time.
const stage617ShellScales = {
  0.9: ['12px', '12px', '10.5px', '36px', '45px', '36px', '30px', '4px', '4px', '26px', '18px', '243px'],
  1: ['13px', '13px', '11.5px', '38px', '48px', '40px', '34px', '5px', '5px', '28px', '20px', '270px'],
  1.1: ['14px', '14px', '12.5px', '42px', '54px', '44px', '38px', '6px', '6px', '31px', '22px', '297px'],
}

function replace(source, search, replacement) {
  if (!source.includes(search)) throw new Error('Enterprise renderer source changed: ' + search)
  return source.replace(search, replacement)
}

function replaceBetween(source, start, end, replacement) {
  const startAt = source.indexOf(start)
  const endAt = startAt < 0 ? -1 : source.indexOf(end, startAt + start.length)
  if (startAt < 0 || endAt < 0) throw new Error('Enterprise renderer source changed: ' + start + ' … ' + end)
  return source.slice(0, startAt) + replacement + source.slice(endAt)
}

function stageRenderer(destination, brand = 'workbench') {
  if (brand !== 'workbench' && brand !== 'server') throw new Error('Invalid workbench brand')
  mkdirSync(destination, { recursive: true })
  cpSync(path.join(original, 'replica-ui'), path.join(destination, 'replica-ui'), { recursive: true })
  // Both the temporary development workbench and release packages use this step.
  const mark = path.join(__dirname, '../branding', brand + '.svg')
  for (const asset of ['tradeloom-mark.svg', 'assets/tradeloom-mark.svg']) {
    copyFileSync(mark, path.join(destination, 'replica-ui', asset))
  }
  copyFileSync(path.join(__dirname, 'panel-renderers.js'), path.join(destination, 'replica-ui/panel-renderers.js'))
  copyFileSync(path.join(__dirname, 'assistant-tabs.js'), path.join(destination, 'replica-ui/assistant-tabs.js'))
  for (const asset of ['local-files-ui.js', 'local-files-ui.css', 'shell-navigation.js', 'shell-navigation.css']) {
    copyFileSync(path.join(__dirname, asset), path.join(destination, 'replica-ui', asset))
  }
  // Publish the same opaque colors to the workspace and the authenticated business
  // panes through publishEnterprisePaneTheme. Never rewrite the SDK's original palette.
  const nightColors = {
    bg: '#04070f', titlebar: '#080d1d', scenebar: '#080f20', 'bg-panel': '#060a16',
    'panel-header': '#0d1730', card: '#0a1122', input: '#101931', chat: '#090f20',
    text: '#e9efff', 'text-2': '#c4d0ed', 'text-dim': '#9aa7c8', 'text-mute': '#8594b9',
    border: '#263758', line: '#1a2845', accent: '#586ad7', 'accent-ink': '#ffffff',
    cyan: '#63d8ff', green: '#75dfa8', ok: '#75dfa8', amber: '#ffd166', warn: '#f1b763',
  }
  const defaults = Object.entries(nightColors).map(([key, value]) => '  --tl-palette-dark-' + key + ':' + value + ';')
  appendFileSync(path.join(destination, 'replica-ui/palette-tokens.css'), '\n:root {\n' + defaults.join('\n') + '\n}\n')
  let entry = readFileSync(path.join(original, 'source-entry.html'), 'utf8')
  entry = replace(entry, '<html lang="zh-CN">', '<html lang="zh-CN" data-theme="dark">')
  entry = replaceBetween(entry, '<span class="brand-tip-line brand-tip-title">', '\n        </span>',
    '<span class="brand-tip-line brand-tip-title">织贸工作台 · 企业工作区</span>')
  entry = replace(entry, '</head>', '<link rel="stylesheet" href="replica-ui/local-files-ui.css">\n<link rel="stylesheet" href="replica-ui/shell-navigation.css">\n</head>')
  entry = replace(entry, '</body>', '  <script src="replica-ui/shell-navigation.js"></script>\n</body>')
  entry = replace(entry, '<script src="replica-ui/renderer.js">', `<script src="replica-ui/panel-renderers.js"></script>
  <script src="replica-ui/assistant-tabs.js"></script>
  <script src="replica-ui/local-files-ui.js"></script>
  <script src="replica-ui/renderer.js">`)
  entry = replace(entry, '<div class="titlebar-drag">', '<div class="titlebar-drag"><span id="enterprise-dsh-progress" role="status" aria-live="polite" hidden></span><button class="tb-btn" id="enterprise-return-workbench" type="button" hidden>返回工作台</button><button class="tb-btn" id="enterprise-publication-entry" type="button" hidden>公网发布</button>')
  entry = replace(entry, '<span id="enterprise-dsh-progress"', '<span id="enterprise-workflow-leave" role="alert" hidden></span><span id="enterprise-dsh-progress"')
  // Keep the native buttons and IPC. The existing resize handler publishes data-maximized.
  const caption = (shape, name = '') =>
    `<svg class="${name}" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.1" aria-hidden="true" focusable="false">${shape}</svg>`
  const maximize = caption('<rect x="1.5" y="1.5" width="9" height="9" rx="1.3"/>', 'caption-maximize')
  const restore = caption('<path d="M3.5 2.5v-.4a1 1 0 0 1 1-1h5.4a1 1 0 0 1 1 1v5.4a1 1 0 0 1-1 1h-.4"/><rect x="1.1" y="3.5" width="7.4" height="7.4" rx="1.2"/>', 'caption-restore')
  entry = replace(entry, 'title="最小化">─</button>', 'title="最小化" aria-label="最小化">' + caption('<path d="M1 6.5h10"/>') + '</button>')
  entry = replace(entry, 'title="最大化">□</button>', 'title="最大化" aria-label="最大化">' + maximize + restore + '</button>')
  entry = replace(entry, 'title="关闭">✕</button>', 'title="关闭" aria-label="关闭">' + caption('<path d="m1.5 1.5 9 9m0-9-9 9"/>') + '</button>')
  writeFileSync(path.join(destination, 'source-entry.html'), entry)
  const styleFile = path.join(destination, 'replica-ui/style.css')
  let style = readFileSync(styleFile, 'utf8')
  const [, , , titlebar, titlebarLeading, scenebar, , , , panelHeader, control] = stage617ShellScales[1]
  style = replace(style, '--ui-titlebar-height:36px; --ui-titlebar-leading:46px; --ui-scenebar-height:32px;',
    `--ui-titlebar-height:${titlebar}; --ui-titlebar-leading:${titlebarLeading}; --ui-scenebar-height:${scenebar};`)
  style = replace(style, '--ui-panel-header-height:25px; --ui-control-size:18px;',
    `--ui-panel-header-height:${panelHeader}; --ui-control-size:${control};`)
  style = replaceBetween(style, '.panel.dragging{', '.drop-ghost{',
    readFileSync(path.join(__dirname, 'panel-motion.css'), 'utf8') + '\n')
  // Use the same in-app motion setting as vertical expansion and tab switching.
  style = replaceBetween(style, '.panel-expand svg{', '@container (max-width:180px)', `
.panel-expand svg{display:block;width:16px;height:16px;color:var(--text-dim);transition:transform .16s ease}
.panel-expand:hover svg,.panel-expand:focus-visible svg,.panel-expand[aria-pressed="true"] svg{color:var(--text)}
.panel-expand[aria-pressed="true"] svg{transform:rotate(180deg)}
.panel-expand:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
html.reduce-motion .panel-expand svg{transition:none}
@media(prefers-reduced-motion:reduce){.panel-expand svg{transition:none}}
`)
  writeFileSync(styleFile, style)
  appendFileSync(styleFile, `
@media (prefers-reduced-motion: reduce) {
  #scenario-tabs .tab:not(.tab-dragging), #scenario-tabs .tab-label, #scenario-tabs .tab-detach { transition:none!important; }
}
#modal-mask .modal[aria-modal="true"] :is(.settings-select,.settings-check input):focus { outline:2px solid var(--accent); outline-offset:2px; }
#modal-mask .modal:has(> #modal-body > .enterprise-app-menus) { width:min(376px,92vw); }
#modal-body:has(> .enterprise-app-menus) { min-height:0; }
#modal-body > .enterprise-app-menus { display:flex; flex-wrap:wrap; gap:10px; }
#modal-body > .enterprise-app-menus > button,
#modal-body > .enterprise-app-menus + button {
  min-width:0; min-height:36px; font-size:var(--ui-font-size,13px); overflow-wrap:anywhere;
}
#modal-body > .enterprise-app-menus > button { flex:1 1 10em; }
#modal-body > .enterprise-app-menus:has(+ button) { padding-bottom:12px; margin-bottom:12px; border-bottom:1px solid var(--line); }
#modal-body > .enterprise-app-menus + button { display:block; width:100%; }
#modal-body > .enterprise-app-menus > button:focus-visible,
#modal-body > .enterprise-app-menus + button:focus-visible { outline:2px solid var(--accent); outline-offset:2px; }
/* Keep the buttons in place as the message changes. Use only the remaining drag area. */
#enterprise-workflow-leave:not([hidden]) { order:1; flex:none; color:var(--text); }
#enterprise-dsh-progress:not([hidden]) {
  order:1; flex:1 1 0; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
  color:var(--text);
}
#enterprise-dsh-progress:not([hidden]):not(.failed)::before {
  content:''; display:inline-block; vertical-align:middle; margin-right:7px; width:12px; height:12px;
  border:2px solid var(--accent); border-right-color:transparent; border-radius:50%;
}
html:not(.reduce-motion) #enterprise-dsh-progress:not([hidden])::before { animation:enterprise-dsh-spin .85s linear infinite; }
@keyframes enterprise-dsh-spin { to { transform:rotate(1turn); } }
#enterprise-return-workbench[hidden], #enterprise-publication-entry[hidden], body.enterprise-account-visible #ui-sidebar-toggle,
body.enterprise-account-visible .titlebar-drag .brand, body.enterprise-account-visible .titlebar-ai,
body.enterprise-account-visible #titlebar-action-controls > :not(#btn-theme),
body.enterprise-account-visible #btn-toolbar-overflow {
  display:none;
}
.enterprise-backup { display:grid; gap:6px; padding:10px 12px; border-bottom:1px solid var(--border); }
.enterprise-backup p { margin:0; overflow-wrap:anywhere; }
.enterprise-backup .tb-btn { width:max-content; padding:0 10px; }
.enterprise-backup-content { flex:1; min-height:0; }
#enterprise-return-workbench, #enterprise-publication-entry { -webkit-app-region:no-drag; width:auto; padding:0 10px; white-space:nowrap; }
`)

  const interactionsFile = path.join(destination, 'replica-ui/panel-interactions.js')
  let interactions = readFileSync(interactionsFile, 'utf8')
  interactions = replace(interactions, 'const openChooser = window.businessBridge?.openAssistantTabChooser',
    'const openChooser = window.enterpriseWorkbench ? window.enterpriseAssistantTabs.open : window.businessBridge?.openAssistantTabChooser')
  interactions = replace(interactions, "if (panel?.classList.contains('panel-chat')) entries.unshift", `if (panel?.classList.contains('panel-chat')
        && (!window.enterpriseWorkbench || window.enterpriseAssistantTabs.has(panel))) entries.unshift`)
  interactions = replace(interactions, "  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true })\n  else start()\n})()", `  window.sourcePanelLayoutValidation = Object.freeze({ validSplitTree, treeTopology, isValidLayoutPreset })
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true })
  else start()
})()`)
  // Same trigger, including its SVG. Do not dismiss on pointerdown and
  // accidentally reopen on the click that follows.
  interactions = replace(interactions, 'event.target !== menu.button', '!menu.button?.contains(event.target)')
  interactions = replace(interactions, '    closeMenu(element)', `    closeMenu(element)
    anchor?.setAttribute?.('aria-expanded', 'true')`)
  interactions = replace(interactions, 'const ownerPanel = menu?.panel', 'const ownerPanel = menu?.panel, trigger = menu?.button')
  interactions = replace(interactions, 'void openChooser(ownerPanel)', 'void openChooser(ownerPanel, trigger)')
  const menuState = 'menu = { element, button: anchor, panel, anchor }'
  if (interactions.split(menuState).length !== 3) throw new Error('Enterprise panel menu hooks changed')
  interactions = interactions.replaceAll(menuState,
    'menu = { element, button: anchor, panel, anchor, previous: document.activeElement }')
  interactions = replaceBetween(interactions, '  function onMenuKey(event) {', '  function restoreEntries(', `  function onMenuKey(event) {
    if (!menu) return
    const { element, button, previous } = menu
    if (event.key === 'Escape' || event.key === 'Tab') {
      // Tab should continue from the trigger in normal document order.
      if (event.key === 'Escape') event.preventDefault()
      closeMenu()
      const target = button?.tabIndex >= 0 ? button : previous
      target?.focus?.({ preventScroll: true })
      return
    }
    if (!element.contains(document.activeElement) || event.altKey || event.ctrlKey || event.metaKey) return
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return
    const items = [...element.querySelectorAll('button:not(:disabled)')]
    if (!items.length) return
    event.preventDefault()
    const index = items.indexOf(document.activeElement)
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1
      : (index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length
    items[next].focus()
  }

`)
  interactions = replace(interactions, "    element.querySelector('button')?.focus()", `    element.tabIndex = -1
    const firstAction = element.querySelector('button:not(:disabled)') || element
    firstAction.focus()`)
  interactions = replace(interactions, `    if (panel?.querySelector('.tl-workflow-directory[data-directory-view="files"]')) {`,
    `    const localDirectory = panel?.querySelector('.tl-workflow-directory[data-directory-view="files"] [data-list-view="files"]')
    if (localDirectory && !localDirectory.closest('[hidden]')) {
      const directoryToken = localDirectory.directoryToken`)
  for (const label of ['重新读取目录', '关闭目录']) {
    interactions = replace(interactions, "{ label: '" + label + "', explanation:",
      "{ label: '" + label + "', directoryToken, disabled: localDirectory.directoryBusy, explanation:")
  }
  interactions = replace(interactions, "detail: { action: label === '重新读取目录'",
    "detail: { directoryToken: entry.directoryToken, action: label === '重新读取目录'")
  const tabsFile = path.join(destination, 'replica-ui/panel-tabs.js')
  let tabs = readFileSync(tabsFile, 'utf8').replaceAll('\r\n', '\n')
  tabs = replace(tabs, 'function groups(info) {', 'function storedGroups(info) {')
  tabs = replace(tabs, "    window.dispatchEvent(new CustomEvent('scene-panel-tabs-changed'))",
    "    clearTemporaryTabs(info)\n    window.dispatchEvent(new CustomEvent('scene-panel-tabs-changed'))")
  // Recover damaged or wholly retired groups like a new scene. Keep valid
  // explicit splits and let the reconciler handle partial permission changes.
  tabs = replace(tabs, 'return normalize(saved, ids) ?? reconcile(saved, ids) ?? normalize(undefined, ids)', `if (Array.isArray(saved) && saved.some(group =>
      Array.isArray(group?.tabs) && group.tabs.some(id => ids.includes(id)))) {
      const restored = normalize(saved, ids) ?? reconcile(saved, ids)
      if (restored) return restored
    }
    return initialTabs(info, ids)`)
  tabs = replace(tabs, 'if (!value || value.every(group => group.tabs.length === 1 && group.tabs[0] === group.slot))', 'if (!value)')
  tabs = replace(tabs, 'const layout = groups(info)\n    const active = visible(info, layout)', `const layout = groups(info)
    const previous = store()[info.sceneId]
    const wide = compactErpLayouts.get(layout) || layout
    if (wide.length < info.panels.length && (previous === undefined ||
        (wide.length === 4 && workflowDefaults(info, previous) !== previous))) {
      try { window.localStorage.setItem(storageKey, JSON.stringify(nextStore(info, wide))) } catch {}
    }
    const active = visible(info, layout)`)
  tabs = replace(tabs, "header.insertBefore(bar, header.querySelector('.workflow-header-actions')", "header.insertBefore(bar, header.querySelector('.panel-identity') || header.querySelector('.pi-tab-add') || header.querySelector('.workflow-header-actions')")
  tabs = replace(tabs, "button.textContent = byId.get(tabId).querySelector('.panel-title')?.textContent || tabId", `button.textContent = labelOf(byId.get(tabId))
          button.tabIndex = tabId === selected ? 0 : -1
          button.title = button.textContent + ' · 拖到其他面板标题栏合并，左右拖动排序'`)
  tabs = replace(tabs, '        }))\n      }\n    }\n    return active', `        }))
        if (id === selected) requestAnimationFrame(() => showSelected(panel, false))
      }
    }
    return active`)
  tabs = replace(tabs, "const bar = hit?.closest('.pi-component-tabs')", `const bar = hit?.closest('.pi-component-tabs') ||
      (!hit?.closest('button, input, .panel-controls') && hit?.closest('.panel-header'))`)
  tabs = replace(tabs, 'drag.moved = true', `if (!drag.moved) {
      const panel = drag.button.closest('.panel')
      panel.classList.add('pi-tab-dragging')
      drag.feedback = window.enterprisePanelMotion.startDrag(panel, drag.button)
      drag.moved = true
    }
    drag.feedback.move(event.clientX, event.clientY)`)
  tabs = replace(tabs, 'drag = { info, layout, source, id, button,', 'drag = { info, layout, source, id, panel, component, button,')
  tabs = replace(tabs, 'if (drag?.moved) suppressClick', "drag?.feedback?.remove()\n    drag?.panel.classList.remove('pi-tab-dragging')\n    if (drag?.moved) suppressClick")
  tabs = replace(tabs, 'const target = state.moved && dropTarget(', 'const target = state.moved && dragStillCurrent(state) && dropTarget(')
  tabs = replaceBetween(tabs, "    if (!panel || button.getAttribute('aria-selected')", '  window.sourcePanelTabs =', `    if (panel && button.getAttribute('aria-selected') !== 'true') activate(panel, button.dataset.componentTab, true)
  })

` + readFileSync(path.join(__dirname, 'component-tabs.js'), 'utf8') + '\n')
  tabs = replace(tabs, '    drag?.preview?.remove()', `    drag?.edge?.removeAttribute('data-drop-edge')
    drag?.preview?.remove()`)
  tabs = replaceBetween(tabs, "    drag.target?.panel?.classList.remove('snap-target')", '    if (drag.target?.rect)', `    const next = dropTarget(drag, event.clientX, event.clientY)
    if (next?.panel !== drag.target?.panel || next?.index !== drag.target?.index) {
      drag.target?.panel?.classList.remove('snap-target')
      drag.edge?.removeAttribute('data-drop-edge')
      next?.panel?.classList.add('snap-target')
      // The saved order includes closed components, the tab strip does not.
      const buttons = next?.panel ? [...next.panel.querySelectorAll('[data-component-tab]')] : []
      const following = buttons.find(button => next.group.tabs.indexOf(button.dataset.componentTab) >= next.index)
      drag.edge = following || buttons.at(-1)
      if (drag.edge) drag.edge.dataset.dropEdge = following ? 'before' : 'after'
    }
    drag.target = next
`)
  tabs = replace(tabs, '    if (drag.target?.rect) {', `    if (drag.target?.rect && window.enterpriseWorkbench) {
      if (drag.previewSlot !== drag.target.slot) {
        drag.preview?.remove()
        drag.preview = window.enterprisePanelMotion.showSplit(drag.button, drag.target.rect)
      }
      drag.previewSlot = drag.target.slot
      return
    }
    drag.previewSlot = undefined
    if (drag.target?.rect) {`)
  tabs = replace(tabs, '    if (!drag.moved && Math.hypot', `    if ((event.pointerType === 'mouse' && !(event.buttons & 1)) || !drag.button.isConnected) return cancel()
    if (!drag.moved && Math.hypot`)
  tabs += '\n' + readFileSync(path.join(__dirname, 'panel-motion.js'), 'utf8')
  writeFileSync(tabsFile, replace(tabs, 'window.sourcePanelTabs = { storageKey', 'window.sourcePanelTabs = { activate, entries, clearTemporaryTabs, ownerCenter, storageKey'))

  interactions = interactions.replaceAll('\r\n', '\n')
  // Only ERP and an owner center with the fixed chat seat have a responsive split.
  // Ordinary center tabs were already rendered by applyClosedPanels during mount.
  const projectionHook = '  function updateClosedProjectionHandles(grid, info) {'
  interactions = replace(interactions, projectionHook, projectionHook +
    "\n    if ((info.sceneId === 'erpnext' && info.panels.length === 2) || window.sourcePanelTabs?.ownerCenter?.(info)) window.sourcePanelTabs?.render(info)")
  // Use the existing projected tree, leaving the original four-panel grid available for ungrouping.
  const centerGuard = "    if (info.sceneId === 'center' && defaultClosedPanelIds(info).includes('center-chat')"
  interactions = replace(interactions, centerGuard, `    if (info.sceneId === 'center' && visible.size === 2 && visible.has('overview') && visible.has('center-chat')) {
      const layout = window.sourcePanelTabs?.groups(info)
      if (layout?.length === 2 && layout[0].slot === 'overview' && layout[1].slot === 'center-chat'
          && layout[1].tabs.join(',') === 'center-chat') {
        return split('x', 3, .75, leaf('overview'), leaf('center-chat'))
      }
    }
` + centerGuard)
  const workflowTreeGuard = "    if (info.sceneId !== 'agent-center' || !defaultClosedPanelIds(info).includes('workflow-plan')"
  interactions = replace(interactions, workflowTreeGuard, `    if (info.sceneId === 'agent-center' && visible.size === 4) {
      const layout = window.sourcePanelTabs?.groups(info)
      const slots = ['workflow-main', 'files', 'preview', 'workflow-chat']
      if (layout?.length === slots.length && slots.every((slot, i) => visible.has(slot) && layout[i].slot === slot &&
          layout[i].tabs.join(',') === (i === 0 ? 'workflow-main,workflow-plan,workflow-runs' : slot))) {
        return split('y', 3, .65,
          split('x', 3, .75, leaf('workflow-main'), leaf('files')),
          split('x', 2, .5, leaf('preview'), leaf('workflow-chat')))
      }
    }
    if (info.sceneId === 'agent-center' && visible.size === 3 &&
        visible.has('workflow-main') && visible.has('files') && visible.has('workflow-chat')) {
      const layout = window.sourcePanelTabs?.groups(info)
      if (layout?.length === 3 && layout[0].slot === 'workflow-main' && layout[1].slot === 'files'
          && layout[2].slot === 'workflow-chat' && layout[0].tabs.join(',') === 'workflow-main,workflow-plan,workflow-runs'
          && layout[1].tabs.join(',') === 'files,preview' && layout[2].tabs.join(',') === 'workflow-chat') {
        return split('x', 3, .75, leaf('workflow-main'), split('y', 2, .5, leaf('files'), leaf('workflow-chat')))
      }
    }
` + workflowTreeGuard)
  interactions = replace(interactions, '    resizeTrees.delete(sceneId)\n    closedPanelProjection = undefined',
    '    window.sourcePanelTabs?.clearTemporaryTabs(info)\n    resizeTrees.delete(sceneId)\n    closedPanelProjection = undefined')
  interactions = replace(interactions, '已关闭面板 ${panelId}；右键点击场景栏或面板标题即可恢复。',
    '已关闭「${panel.querySelector(".panel-title")?.textContent || panelId}」。点击面板上的 ＋ 可恢复。')
  interactions = replace(interactions, '已恢复面板 ${panelId}。', '已恢复「${target.querySelector(".panel-title")?.textContent || panelId}」。')
  interactions = replace(interactions, '    if (presetAction) {', '    if (entry.componentAction) { entry.componentAction(); return }\n    if (presetAction) {')
  // A tab stack occupies a single slot. Keep the full tree intact for later
  // ungrouping and persist the visible tree in the same format as preset Apply.
  interactions = replace(interactions, '  function arrangeSceneGroup(sceneId, panelId, axis) {', `  function arrangeProjectedGroup(info, state, panelId, axis) {
    const slots = activePanelSlots(info)
    if (slots.size < 2) { announce('当前场景没有可调整的组件组。'); return false }
    const anchor = panelId ? [...slots].find(([, active]) => active === panelId)?.[0] : undefined
    if (panelId && !anchor) { announce('当前组件已不在场景中，请重试。'); return false }
    const projection = window.sourcePanelLayoutEngine.orientGroup(state.tree, anchor, axis)
    if (!validSplitTree(projection, [...slots.keys()])) { announce('当前组件组无法调整排列。'); return false }
    const store = readSplitTrees()
    const sceneId = info.sceneId
    const live = resizeTrees.get(sceneId)
    const tree = JSON.stringify(live?.geometry) === JSON.stringify(info.geometry)
      && validSplitTree(live?.tree, info.geometry.map(item => item.id)) ? live.tree : savedTree(info)?.tree ?? null
    store.scenes[sceneId] = { fromPreset: true, tree, topology: tree ? treeTopology(tree) : null,
      geometry: info.geometry, projection, legacyWorkflowV1: store.scenes[sceneId]?.legacyWorkflowV1 }
    try { localStorage.setItem(SPLIT_TREE_STORAGE_KEY, JSON.stringify(store)) }
    catch { announce('布局保存失败，已保留当前排列。'); return false }
    state.tree = projection
    updateResizeHandles()
    announce(axis === 'x' ? '已切换为左右排列。' : '已切换为上下排列。')
    return true
  }

  function arrangeSceneGroup(sceneId, panelId, axis) {`)
  interactions = replace(interactions, '    const state = treeFor(info)\n    if (!state?.tree || treeLeafIds(state.tree).length < 2)',
    `    const projection = closedPanelProjectionFor(info)
    if (projection) return arrangeProjectedGroup(info, projection, panelId, axis)
    const state = treeFor(info)
    if (!state?.tree || treeLeafIds(state.tree).length < 2)`)
  interactions = replace(interactions, '      if (!panel) entries.push(...layoutPresetEntries(info).map(entry => ({ ...entry, sceneId: sceneKey })))',
    `      if (!panel || (!options.tabsOnly && panel.closest?.('#grid') === panelGrid)) {
        entries.push(...layoutPresetEntries(info).map(entry => ({
          ...entry, sceneId: sceneKey, label: panel ? '场景布局 · ' + entry.label : entry.label,
        })))
      }`)
  interactions = replace(interactions, '    for (const entry of entries) {\n      const { label }', `    if (options.tabsOnly) {
      element.setAttribute('aria-label', '本场景面板')
      entries.splice(0, entries.length, { label: '本场景面板', disabled: true },
        ...window.sourcePanelTabs.entries(panel), ...entries.filter(entry => entry.label === '添加助手'),
        ...entries.filter(entry => entry.restorePanelId))
      if (entries.length === 1) entries.push({ label: '请先还原面板再合并标签', disabled: true })
    }
    for (const entry of entries) {
      const { label }`)
  interactions = replace(interactions, '    controls.append(fullButton, moreButton, closeButton)', `    if (panel.closest('#grid')?.querySelectorAll(':scope > .panel').length > 1) {
      const add = document.createElement('button')
      add.type = 'button'
      add.className = 'icon-control pi-tab-add'
      add.title = '本场景面板 · 切换、恢复或拆分标签'
      add.setAttribute('aria-label', add.title)
      add.setAttribute('aria-haspopup', 'menu')
      add.setAttribute('aria-expanded', 'false')
      add.append(createReplicaIcon('M3 4h18v16H3zM14 4v16M14 12h7'))
      add.addEventListener('click', event => {
        event.preventDefault(); event.stopPropagation()
        if (menu?.button === add) closeMenu()
        else openMenu(add, panel, { tabsOnly: true })
      })
      controls.before(add)
    }
    controls.append(fullButton, moreButton, closeButton)`)
  interactions = replace(interactions, 'recordClosedPanel(sceneKey, panelId, false)\n    applyClosedPanels(grid)', `recordClosedPanel(sceneKey, panelId, false)
    applyClosedPanels(grid)
    window.sourcePanelTabs?.activate?.(target)`)
  interactions = replace(interactions, 'slotRects: releasedSlotRects', `slotRects: releasedSlotRects,
      switchMaximized(from, target, change) {
        const state = states.get(from)
        if (!state || state.pending || from.classList.contains('panel-anim')) return false
        finishRestore(from, state)
        const changed = change()
        const panel = changed ? target : from
        void maximize(panel, panel.querySelector('.pi-fullscreen'))
        return changed
      }`)
  interactions = replace(interactions, 'slotRects: releasedSlotRects,', 'slotRects: releasedSlotRects, previewInsertion,')
  interactions = replace(interactions, '  function insertPanelSlot(event) {', `  function previewInsertion(source, target, { axis, side }) {
    const grid = source.closest('#grid')
    const info = grid && sceneGridInfo(grid)
    if (!info) return
    const sourceId = source.dataset.panelId, targetId = target.dataset.panelId
    const full = treeFor(info)?.tree
    if (!full || !insertTreeLeaf(full, targetId, sourceId, axis, side)) return
    const tree = closedPanelProjectionFor(info)?.tree || full
    const next = insertTreeLeaf(tree, targetId, sourceId, axis, side)
    if (!next) return
    return treeRects(next, gridContentBounds(grid), {
      x: sceneGridGap(grid, 'x'), y: sceneGridGap(grid, 'y'),
    }).get(sourceId)
  }

  function insertPanelSlot(event) {`)
  writeFileSync(interactionsFile, interactions)

  const file = path.join(destination, 'replica-ui/renderer.js')
  let source = readFileSync(file, 'utf8').replaceAll('\r\n', '\n')
  // The chevron belongs beside the component title. Vertical expansion
  // preserves the column, while the separate fullscreen action fills both axes.
  source = replaceBetween(source, 'function createPanelExpandIcon()', 'function refreshPanel(', `function createPanelExpandIcon() {
  return createReplicaIcon('M5 12.5 10 7.5 15 12.5', '0 0 20 20')
}

function setPanelExpandControl(button, expanded) {
  if (!button) return
  button.dataset.extended = expanded ? 'true' : 'false'
  button.setAttribute('aria-pressed', String(Boolean(expanded)))
  button.setAttribute('aria-label', '展开面板高度')
  button.title = expanded ? '还原面板高度' : '展开面板高度'
}

`)
  // Use the grid's inner edges for vertical extension only. Keep the original
  // slot for restoration and avoid a layout read between the two positions.
  source = replace(source, '  setExpansionRect(st.wrap, column, extent)', `  setExpansionRect(st.wrap, column, extent)
  st.wrap.style.top = 'calc(' + extent.top + 'px + var(--ui-grid-padding,5px))'
  st.wrap.style.height = 'calc(' + extent.height + 'px - 2 * var(--ui-grid-padding,5px))'`)
  source = replace(source, "  'user-profile': 'M13 6.5a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM3.5 17c.7-3.1 3.1-4.8 6.5-4.8s5.8 1.7 6.5 4.8',",
    "  'user-profile': 'M3 3h6l2 2h6v12H3zM6 11l2.5 2.5L14 8',")
  source = replace(source, "  products: 'm10 2.5 7 4v7l-7 4-7-4v-7l7-4ZM3 6.5l7 4 7-4M10 10.5v7',", `  products: 'm10 2.5 7 4v7l-7 4-7-4v-7l7-4ZM3 6.5l7 4 7-4M10 10.5v7',
  'order-production': 'M4 3h12v14H4zM7 7h6M7 10h3M7 13l1.5 1.5L13 10',
  quotations: 'M3 2.5h14v15H3zM6 6h8M6 9.5h4M6 13h8',
  'trade-operations': 'M2 17V8l5-3v4l5-4v4l3-2V3h2v14zM6 13h1m3 0h1m3 0h1',
  'trade-shipping': 'M2 5h10v9H7m-4 0H2V5m10 3h3l3 4v2h-2m-4 0h1M7 15a2 2 0 1 1-4 0 2 2 0 0 1 4 0Zm10 0a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z',
  'trade-tasks': 'M3 4l2 2 3-4M3 10l2 2 3-4M3 16l2 2 3-4M11 5h6M11 11h6M11 17h6',
  connections: 'M8 12l4-4M7 7L5 9a4 4 0 1 0 6 6l2-2M13 13l2-2a4 4 0 1 0-6-6L7 7',
  operations: 'M3 8h4l9-4v12l-9-4H3zM6 12l1 5h3l-1-4M7 8v4',
  customers: 'M13 6.5a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM3.5 17c.7-3.1 3.1-4.8 6.5-4.8s5.8 1.7 6.5 4.8',`)
  // The enterprise status page is a guest surface, not the legacy local ERP widget.
  source = replace(source, "  } else if (meta.type === 'erpnext-status') {",
    "  } else if (meta.type === 'erpnext-status' && meta.enterpriseType !== 'enterprise-surface') {")
  // The listeners delegate from nav itself and survive a catalog refresh.
  source = replace(source, "  nav.removeAttribute('data-tabbar')", '')
  // A captured pointer can still generate a click after Escape or window blur.
  // Consume that release only. A fresh press or a keyboard click is independent.
  source = replace(source, 'let drag = null, suppressClick = false, suppressTimer = null',
    'let drag = null, draggedPointer = null, clickPoint = null')
  source = replace(source, '  const onMove = e => {', `  const nearClick = e => clickPoint && e.pointerId === clickPoint.id
    && Math.abs(e.clientX - clickPoint.x) < 5 && Math.abs(e.clientY - clickPoint.y) < 5
  const onMove = e => {
    if (!nearClick(e)) clickPoint = null`)
  source = replace(source, '  const onDown = e => {', `  const onDown = e => {
    if (e.button === 0) draggedPointer = null`)
  source = replaceBetween(source, '    suppressClick = true', '    drag = null\n    t.style.transition',
    '    draggedPointer = drag.id\n')
  source = replace(source, '    if (!suppressClick) return', `    // An outgoing label can fold a different scene or detach control
    // under the stationary pointer between clicks of one multi-click.
    if (e.detail > 1 && nearClick(e)) { e.stopPropagation(); e.preventDefault(); return }
    clickPoint = e.detail ? { id: e.pointerId, x: e.clientX, y: e.clientY } : null
    if (draggedPointer == null || e.detail === 0
        || (e.pointerId != null && e.pointerId !== draggedPointer)) return
    draggedPointer = null`)
  // Only pointerup commits a scene reorder. During drag just the placeholder moves.
  source = replace(source, "  nav.addEventListener('pointercancel', onUp)", `  const cancelSceneDrag = event => {
    if (!drag || (event.pointerId != null && event.pointerId !== drag.id)) return
    const { tab, ph, id } = drag
    drag = null
    if (tab.hasPointerCapture?.(id)) tab.releasePointerCapture(id)
    draggedPointer = id
    if (!ph) return
    ph.remove()
    tab.classList.remove('tab-dragging')
    for (const key of ['position', 'width', 'height', 'left', 'top']) tab.style.removeProperty(key)
    nav.classList.remove('tabs-dragging')
    measureTabWidths(nav)
    applyTabCollapse(nav, nav.querySelector('.tab:hover'))
  }
  nav.addEventListener('pointercancel', cancelSceneDrag)
  nav.addEventListener('lostpointercapture', cancelSceneDrag)
  window.addEventListener('blur', cancelSceneDrag)
  window.addEventListener('pagehide', cancelSceneDrag)
  document.addEventListener('visibilitychange', e => { if (document.hidden) cancelSceneDrag(e) })
  window.addEventListener('keydown', e => { if (e.key === 'Escape') cancelSceneDrag(e) })`)
  source = replace(source, "    window.addEventListener('blur', cancel)", `    window.addEventListener('blur', cancel)
    window.addEventListener('keydown', onEscape)`)
  source = replace(source, "    window.removeEventListener('blur', cancel)", `    window.removeEventListener('blur', cancel)
    window.removeEventListener('keydown', onEscape)`)
  source = replace(source, '  const onLostPointerCapture = e => {', `  const onEscape = e => { if (e.key === 'Escape') cancel() }
  const onLostPointerCapture = e => {`)
  source = replace(source, "    if (!d || Math.abs(d) < 0.5) return",
    "    if (!d || Math.abs(d) < 0.5) { t.style.transition = ''; return }")
  source = replace(source, 'const open = t === keepOpen ||', "const open = t === keepOpen || t.matches(':focus-visible') ||")
  source = replace(source, '  // 悬停丝滑展开', `  nav.addEventListener('focusin', event => {
    const tab = event.target.closest('.tab')
    if (tab?.matches(':focus-visible')) {
      applyTabCollapse(nav, tab)
      nav.revealSceneTab()
    }
  })
  nav.addEventListener('focusout', event => {
    if (!nav.contains(event.relatedTarget)) applyTabCollapse(nav)
  })
  // 悬停丝滑展开`)
  source = replace(source, '      measureTabWidths(nav); applyTabCollapse(nav)\n    }',
    "      measureTabWidths(nav); applyTabCollapse(nav, nav.querySelector('.tab:hover'))\n    }")
  // Keep every authorized scene reachable, including when labels expand.
  source = replaceBetween(source, 'function measureTabWidths(nav) {', 'function initScenarioTabBar(opts)', `function measureTabWidths(nav) {
  if (!nav.clientWidth || nav.classList.contains('tabs-dragging')) return
  const sizes = tabListOf(nav).map(tab => {
    const label = tab.querySelector?.('.tab-label')
    if (!label) return null
    const width = Math.ceil(label.scrollWidth) + 2
    const folded = Math.max(33, Math.ceil(tab.querySelector('.tab-ico').offsetWidth) + 16)
    return { tab, width, folded, open: folded + 6 + width + (tab.querySelector('.tab-detach') ? 22 : 0) }
  })
  for (const size of sizes) {
    if (!size) continue
    const { tab, width, folded, open } = size
    tab.style.setProperty('--tab-w', open + 'px')
    tab.style.setProperty('--tab-cw', folded + 'px')
    tab.style.setProperty('--label-w', width + 'px')
  }
}

`)
  source = replace(source, '  initScenarioTabBar({ nav, persist: saveOrder })', `  if (!nav.enterpriseSceneObserver) {
    // A pre-expanded label or reduced motion may have no width transition.
    nav.revealSceneTab = () => {
      if (nav.scrollWidth <= nav.clientWidth) return
      const tab = nav.querySelector('.tab:focus-visible') || nav.querySelector('.tab.active')
      tab?.scrollIntoView({ block:'nearest', inline:'nearest' })
    }
    nav.enterpriseSceneObserver = new ResizeObserver(() => {
      measureTabWidths(nav)
      nav.revealSceneTab()
    })
    nav.enterpriseSceneObserver.observe(nav)
    document.fonts?.ready.then(() => measureTabWidths(nav))
    nav.addEventListener('transitionend', event => {
      if (event.propertyName === 'width' && event.target.matches('.tab.active, .tab:focus-visible')) nav.revealSceneTab()
    })
    // Use the same overflow behavior for scenes and component tabs.
    const scrollStrip = event => {
      const strip = event.target.closest?.('#scenario-tabs, .pi-component-tabs')
      if (!strip || event.ctrlKey || event.shiftKey || !event.deltaY || event.deltaX
          || strip.scrollWidth <= strip.clientWidth) return
      const step = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? strip.clientWidth : 1
      strip.scrollLeft += event.deltaY * step
      event.preventDefault()
    }
    nav.addEventListener('wheel', scrollStrip, { passive:false })
    document.getElementById('grid')?.addEventListener('wheel', scrollStrip, { passive:false })
  }
  initScenarioTabBar({ nav, persist: saveOrder })`)
  source = replace(source, '    tab.append(detach)', "    if (scene.id !== 'erpnext') tab.append(detach)")
  source = replace(source, '  updateSidebarScene(scene)', `  updateSidebarScene(scene)
  measureTabWidths(nav)
  nav.revealSceneTab()`)
  // Only an explicit, successfully committed tab choice changes the startup scene.
  source = replace(source, 'let requestedSceneId = null', `let requestedSceneId = null
let mountedSceneId = null
let workflowLeaveVersion = 0
let workflowLeaveNoticeTimer
let tabChoiceVersion = 0`)
  source = replace(source, 'function loadScenario(id) {', 'function loadScenario(id, fromTab = false) {')
  source = replace(source, '  sceneRequestVersion++', `  sceneRequestVersion++
  if (fromTab) tabChoiceVersion = sceneRequestVersion`)
  source = replace(source, '      persistActiveScene(scene.id)\n      loadScenario(scene.id)', `      const pending = sceneHandledVersion < sceneRequestVersion
      if ((pending ? requestedSceneId : mountedSceneId) === scene.id) return
      loadScenario(scene.id, true)`)
  // Keep the mounted scene intact until the current editor has allowed this departure.
  source = replace(source, '      const commitVersion = sceneRequestVersion', `      if (mountedSceneId && requestedSceneId !== mountedSceneId && window.enterpriseWorkbench
          && (enterpriseWorkbenchMemory || mountedSceneId === 'agent-center')) {
        workflowLeaveVersion = sceneRequestVersion
        const notice = $('#enterprise-workflow-leave')
        if (notice) {
          clearTimeout(workflowLeaveNoticeTimer)
          notice.hidden = true
          notice.textContent = ''
        }
        let memoryCheck = enterpriseWorkbenchMemory
        let decision
        try {
          decision = memoryCheck ? await window.enterpriseWorkbench.prepareMemoryLeave(workflowLeaveVersion) : 'ok'
          if (decision === 'ok' && workflowLeaveVersion === sceneRequestVersion && mountedSceneId === 'agent-center') {
            memoryCheck = false
            try {
              decision = await window.enterpriseWorkbench.prepareWorkflowLeave()
            } finally {
              // Even Stay, a stale destination or a failed node dialog can outlive memory authority.
              if (enterpriseWorkbenchMemory) {
                const checked = await window.enterpriseWorkbench.prepareMemoryLeave(workflowLeaveVersion, true)
                if (decision === 'ok') {
                  memoryCheck = true
                  decision = checked
                }
              }
            }
          }
        } catch { decision = 'unavailable' }
        if ((decision === 'ok' || decision === 'superseded') && workflowLeaveVersion !== sceneRequestVersion) {
          sceneHandledVersion = workflowLeaveVersion
          continue
        }
        if (decision !== 'ok') {
          sceneHandledVersion = sceneRequestVersion
          if (decision !== 'cancel') {
            const message = memoryCheck
              ? (decision === 'pending' ? '请等待工作台记忆读写完成后重试。' : '无法核对工作台记忆草稿，请重试。')
              : (decision === 'pending' ? '请在节点保存后重试。' : '无法核对节点修改，请重试。')
            if (notice?.isConnected) {
              notice.textContent = message
              notice.hidden = false
              workflowLeaveNoticeTimer = setTimeout(() => {
                notice.hidden = true
                notice.textContent = ''
              }, 3500)
            } else setStatus(message, true)
          }
          break
        }
      }
      const commitVersion = sceneRequestVersion`)
  // Mark a commit attempt as handled before creating the panels. A thrown
  // renderer must not cause the finally block to retry in a busy loop.
  source = replace(source, '      if (scene) commitScenario(scene)\n      sceneHandledVersion = commitVersion',
    `      sceneHandledVersion = commitVersion
      try {
        // Returning to the mounted tab during preparation needs no remount
        // unless the native bridge already hid a surface.
        const fromTab = commitVersion === tabChoiceVersion
        if (scene && (!fromTab || scene.id !== mountedSceneId || bridge?.isDesktop?.())) {
          mountedSceneId = null
          if (commitScenario(scene)) {
            mountedSceneId = scene.id
            if (fromTab) persistActiveScene(scene.id)
          }
        }
      } catch {
        clearScene('discard')
        setStatus('场景打开失败，请重新点击场景名称。', true)
        if (initialSceneCommit) {
          initialSceneCommit.reject({ firstPaintStage: 'scene' })
          initialSceneCommit = undefined
        }
      }`)
  source = replace(source, 'function clearScene() {', 'function clearScene(reason) {')
  source = replace(source, 'cleanup?.() } catch { /* ignore */ }', 'cleanup?.(reason) } catch { /* ignore */ }')
  source = replace(source, `  currentTab = scene.id
  clearScene()`, `  const sceneChanged = currentTab !== scene.id
  currentTab = scene.id
  clearScene(window.enterpriseWorkbench && sceneChanged ? 'scene-change' : 'discard')`)
  source = replace(source, `  const presets = {
    0.9: ['12px', '12px', '10.5px', '34px', '43px', '30px', '28px', '4px', '4px', '24px', '17px', '243px'],
    1: ['13px', '13px', '11.5px', '36px', '46px', '32px', '31px', '4px', '4px', '25px', '18px', '270px'],
    1.1: ['14px', '14px', '12.5px', '38px', '50px', '34px', '34px', '5px', '5px', '27px', '19px', '297px'],
  }`, '  const presets = ' + JSON.stringify(stage617ShellScales, null, 2))
  source = replace(source, 'function openWebAiWindow(provider, previewUrl) {', `function openWebAiWindow(provider, previewUrl) {
  if (window.enterpriseWorkbench) {
    const unavailable = () => setStatus('网页 AI 窗口暂不可用。', true)
    void window.enterpriseWorkbench.openProvider(provider).then(opened => {
      if (!opened) unavailable()
    }, unavailable)
    return
  }`)
  source = source.replaceAll('rendererRegistry[meta.type]', '(window.enterprisePanelRenderers?.[meta.enterpriseType] || rendererRegistry[meta.type])')
  source = replace(source, 'function currentThemeMode() {', `let enterpriseAccountTheme, enterpriseAccountThemeManaged = false, enterpriseAccountThemeOwner = false
function applyAccountTitleTheme(open, snapshot) {
  const style = document.getElementById('titlebar')?.style
  if (!style) return
  for (const [key, token] of Object.entries({ titlebar: 'header', border: 'border', text: 'text', 'text-dim': 'muted' })) {
    if (open && snapshot?.palette) style.setProperty('--' + key, snapshot.palette[token])
    else style.removeProperty('--' + key)
  }
}
function currentThemeMode() {
  if (enterpriseAccountTheme) return enterpriseAccountTheme.preference
  // Until Account publishes its snapshot, match its system default.
  // Never turn an initial presentation fallback into a saved preference.
  if (enterpriseAccountThemeManaged) return 'system'`)
  source = replace(source, "  const onSys = () => { if (!native && currentThemeMode() === 'system') applyTheme('system') }", `
  const onSys = () => {
    if (!native && !enterpriseAccountTheme?.colorScheme && currentThemeMode() === 'system') applyTheme('system')
  }`)
  source = replace(source, '    if (native) {\n      if (themeWritePending) return', `    if (enterpriseAccountThemeManaged || native) {
      if (themeWritePending || (enterpriseAccountThemeManaged && !enterpriseAccountThemeOwner)) return`)
  source = replace(source, "          const ok = await window.businessBridge.setThemePreference(next)\n          setStatus(ok === true ? '主题已保存。' : '主题切换未完成。', ok !== true)", `
          const ok = await (enterpriseAccountThemeManaged
            ? window.enterpriseWorkbench.setAccountTheme(next)
            : window.businessBridge.setThemePreference(next))
          const queued = ok === 'queued'
          setStatus(queued ? '打开原生工作区后应用主题偏好。'
            : ok === true ? '主题已保存。' : '主题切换未完成。', !queued && ok !== true)`)
  source = replace(source, '  } else applyTheme(preference)\n}', `  } else applyTheme(preference)
  if (enterpriseAccountThemeManaged) {
    if (!enterpriseAccountThemeOwner) btn.disabled = true
    let received = false
    const applyAccountTheme = snapshot => {
      if (!snapshot) return
      received = true
      enterpriseAccountTheme = snapshot
      applyAccountTitleTheme(document.body.classList.contains('enterprise-account-visible'), snapshot)
      applyTheme(snapshot.preference, snapshot.colorScheme)
    }
    if (enterpriseAccountTheme) applyAccountTheme(enterpriseAccountTheme)
    received = false
    const off = window.enterpriseWorkbench.onAccountTheme(applyAccountTheme)
    window.addEventListener('unload', off, { once: true })
    void window.enterpriseWorkbench.getAccountTheme().then(snapshot => {
      if (!received) applyAccountTheme(snapshot)
    }).catch(() => {})
  }
}`)
  source = replace(source, '  document.documentElement.dataset.theme = resolved', `  document.documentElement.dataset.theme = resolved
  publishEnterprisePaneTheme(resolved, readUiScale(), mode)`)
  // Storage can be read-only. Reopening the dialog and changing theme must
  // use the scale already applied to this window, not a stale saved value.
  source = replace(source, 'function readUiScale() {', `let enterpriseAppliedScale
function readUiScale() {
  if (window.enterpriseWorkbench && enterpriseAppliedScale !== undefined) return enterpriseAppliedScale`)
  source = replace(source, 'function applyUiScale(value) {', `function publishEnterprisePaneTheme(colorScheme, scale, preference) {
  if (!window.enterpriseWorkbench || !['light', 'dark'].includes(colorScheme)) return
  const style = getComputedStyle(document.documentElement)
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = 1
  const pixel = canvas.getContext('2d', { willReadFrequently: true })
  if (!pixel) return
  const palette = {}
  for (const key of ${JSON.stringify(paletteKeys)}) {
    const value = style.getPropertyValue('--tl-workbench-' + colorScheme + '-' + key).trim()
    if (!CSS.supports('color', value)) return
    pixel.clearRect(0, 0, 1, 1)
    pixel.fillStyle = value
    pixel.fillRect(0, 0, 1, 1)
    const [red, green, blue, alpha] = pixel.getImageData(0, 0, 1, 1).data
    if (alpha !== 255) return
    palette[key] = '#' + [red, green, blue].map(channel => channel.toString(16).padStart(2, '0')).join('')
  }
  window.enterpriseWorkbench.setPanelTheme({ colorScheme, palette, scale, preference })
}

function applyUiScale(value) {`)
  source = replace(source, '  try { localStorage.setItem(UI_SCALE_KEY, String(scale)) } catch { /* preview preference is optional */ }', `
  if (window.enterpriseWorkbench) enterpriseAppliedScale = scale
  if (!window.enterpriseWorkbench || !document.body.classList.contains('solo')) {
    publishEnterprisePaneTheme(document.documentElement.dataset.theme, scale, currentThemeMode())
    try { localStorage.setItem(UI_SCALE_KEY, String(scale)) } catch { /* preference is optional */ }
  }`)
  source = replace(source, "  try { localStorage.setItem(UI_MOTION_KEY,", `  if (window.enterpriseWorkbench) {
    if (document.body.classList.contains('solo')) return
    window.enterpriseWorkbench.setPanelMotion(enabled)
  }
  try { localStorage.setItem(UI_MOTION_KEY,`)
  source = replace(source, `    let motionEnabled = true
    try { motionEnabled = localStorage.getItem(UI_MOTION_KEY) !== 'off' } catch { /* default on */ }
    motion.checked = motionEnabled`, `    if (window.enterpriseWorkbench) {
      motion.checked = !document.documentElement.classList.contains('reduce-motion')
    } else {
      try { motion.checked = localStorage.getItem(UI_MOTION_KEY) !== 'off' } catch { motion.checked = true }
    }`)
  source = replace(source, '  applyUiMotion(motionEnabled)', `  applyUiMotion(motionEnabled)
  if (window.enterpriseWorkbench && document.body.classList.contains('solo')) {
    const off = window.enterpriseWorkbench.onPanelAppearance(({ scale, motion }) => {
      if (scale !== undefined) applyUiScale(scale)
      if (typeof motion === 'boolean') applyUiMotion(motion)
    })
    window.addEventListener('unload', off, { once: true })
  }`)
  source = replace(source, '  currentTab = scene.id', `  currentTab = scene.id
  window.enterpriseWorkbench?.activateLocalScene(scene.id)`)
  source = replace(source, "    for (const item of [...overflowed()].reverse()) restoreAction(item)\n    for (const separator", `
    for (const item of [...overflowed()].reverse()) restoreAction(item)
    if (document.body.classList.contains('enterprise-account-visible')) {
      trigger.hidden = true
      actionGroup.dataset.overflowing = 'false'
      return
    }
    for (const separator`)
  source = replace(source, "  window.addEventListener('resize', () => { if (opened) closeMenu(); syncOverflow() })", `
  window.addEventListener('enterprise-account-presentation', syncOverflow)
  window.addEventListener('resize', () => { if (opened) closeMenu(); syncOverflow() })`)
  // loadFile can finish while the renderer is still awaiting the scene list.
  // Only present readiness. Never defer or replay a click into a different account.
  source = replace(source, 'async function boot() {', `let finishSidebarStartup
async function boot() {`)
  source = replace(source, '  await ensureBusinessBridge()', `  if (window.enterpriseWorkbench && !window.businessBridge?.isDesktop?.()
      && new URLSearchParams(location.search).get('solo') !== '1') {
    const toggle = document.getElementById('ui-sidebar-toggle')
    const progress = document.getElementById('enterprise-dsh-progress')
    toggle.disabled = true
    toggle.setAttribute('aria-busy', 'true')
    progress.textContent = '正在准备侧栏…'
    progress.hidden = false
    finishSidebarStartup = failed => {
      finishSidebarStartup = undefined
      toggle.disabled = failed
      toggle.removeAttribute('aria-busy')
      progress.hidden = !failed
      progress.textContent = failed ? '工作台初始化失败，侧栏暂不可用。' : ''
      if (failed) progress.classList.add('failed')
    }
  }
  await ensureBusinessBridge()`)
  source = replace(source, '  initSidebarOverlay()', `  initSidebarOverlay()
  finishSidebarStartup?.(false)`)
  source = replace(source, 'boot().catch(async error=>{', `boot().catch(async error=>{
  finishSidebarStartup?.(true)`)
  source = replace(source, 'function initSidebarOverlay() {', `let enterpriseNativeAccount = false
let enterprisePersonalConnection = false
let enterpriseServerConnection = false
let enterpriseErpNextStatus = false
let enterprisePluginNavigation = false
let enterpriseWorkbenchMemory = false
let enterpriseApplicationMenus = false
let enterpriseOwnerQuit = false
let enterpriseLocalOwnerEdition = false
let enterpriseLocalOwnerServer = false
let enterpriseSourceEditor
function initSidebarOverlay() {
  const publicationEntry = document.getElementById('enterprise-publication-entry')
  publicationEntry?.addEventListener('click', openEnterpriseConnection)
  if (enterpriseNativeAccount) {
    const bridge = window.enterpriseWorkbench
    const toggle = document.getElementById('ui-sidebar-toggle')
    const back = document.getElementById('enterprise-return-workbench')
    const label = '打开原生侧栏'
    const titleBar = document.getElementById('titlebar')
    const placeTitle = () => bridge.placeAccountTitle(titleBar.getBoundingClientRect().bottom)
    new ResizeObserver(placeTitle).observe(titleBar)
    placeTitle()
    toggle.setAttribute('aria-label', label)
    toggle.title = label
    const focusSidebar = () => {
      if (toggle.disabled || document.hidden || document.hasFocus?.() === false) return
      if (document.body && document.activeElement === document.body) toggle.focus()
    }
    bridge.onAccountState(open => {
      document.body.classList.toggle('enterprise-account-visible', open)
      applyAccountTitleTheme(open, enterpriseAccountTheme)
      window.dispatchEvent(new Event('enterprise-account-presentation'))
      toggle.setAttribute('aria-expanded', String(open))
      back.hidden = !open
      if (!open) focusSidebar()
    })
    const switchAccount = async event => {
      cancelPrepare()
      clearTimeout(idlePrepare)
      const returning = !back.hidden
      const message = returning ? '正在返回工作台…' : '正在打开 DSH 工作区…'
      const done = beginNativeWorkspace(message)
      if (!done) return
      setStatus(message, false)
      let opened = false
      try { opened = await bridge.toggleAccount() }
      catch { /* Keep a visible retry message in the desktop title bar. */ }
      finally { done(opened ? '' : 'DSH 工作区未打开，请重试。') }
      // The account-state event can arrive while both controls are still disabled.
      if (back.hidden && (returning || (!opened && event?.detail === 0))) focusSidebar()
      setStatus(opened ? '企业工作区' : '原生工作区暂不可用。', !opened)
    }
    // Only the local owner can prepare in idle time. The main process checks
    // available memory, foreground work, edition and current authorization.
    const idlePrepare = enterpriseLocalOwnerEdition && !enterpriseLocalOwnerServer
      ? setTimeout(() => {
          if (!document.hidden) bridge.prepareAccount?.(true)
        }, 2200) : undefined
    let prepareTimer
    const cancelPrepare = () => clearTimeout(prepareTimer)
    toggle.addEventListener('pointerenter', () => {
      cancelPrepare()
      prepareTimer = setTimeout(() => bridge.prepareAccount?.(), 280)
    })
    toggle.addEventListener('pointerleave', cancelPrepare)
    toggle.addEventListener('click', switchAccount)
    back.addEventListener('click', switchAccount)
    return
  }`)
  source = replace(source, 'function openDetachedScene(id) {', `function openDetachedScene(id) {
  if (window.enterpriseWorkbench) {
    void window.enterpriseWorkbench.detachScene(id).then(opened => {
      if (!opened) setStatus('此场景暂时无法在独立窗口打开。', true)
    })
    return
  }`)
  source = replace(source, 'const native = () => window.businessBridge?.isDesktop?.() === true\n  const winAction = action => window.businessBridge?.windowAction?.(action)', `const native = () => Boolean(window.enterpriseWorkbench) || window.businessBridge?.isDesktop?.() === true
  const winAction = action => (window.enterpriseWorkbench || window.businessBridge)?.windowAction?.(action)`)
  // The tools list is replaced when opening appearance. Keep keyboard focus
  // on its controls and return it to the right launcher when the list is gone.
  source = replace(source, 'function openModal(title, bodyBuilder) {', `let releaseAppearanceFocus
function openModal(title, bodyBuilder) {
  const opener = document.activeElement
  const returning = Boolean(releaseAppearanceFocus)
  releaseAppearanceFocus?.()`)
  source = replace(source, "  $('#modal-mask').style.display = 'flex'\n}\nfunction closeModal() {", `  $('#modal-mask').style.display = 'flex'
  if (returning && title === '工作台工具') {
    body.querySelector('[aria-label="打开界面大小与动效"]')?.focus({ preventScroll: true })
  }
  const scale = body.querySelector('select[aria-label="界面大小"]')
  if (!window.enterpriseWorkbench || !scale) return
  const dialog = body.closest('.modal')
  dialog.setAttribute('role', 'dialog')
  dialog.setAttribute('aria-modal', 'true')
  dialog.setAttribute('aria-labelledby', 'modal-title')
  const onKey = event => {
    if (event.defaultPrevented || event.isComposing) return
    if (event.key === 'Escape') {
      event.preventDefault()
      event.stopPropagation()
      closeModal()
    } else if (event.key === 'Tab') {
      const controls = [...dialog.querySelectorAll('button,select,input')]
        .filter(node => !node.disabled && node.tabIndex >= 0 && node.getClientRects().length)
      const first = controls[0], last = controls.at(-1)
      if (document.activeElement === (event.shiftKey ? first : last)) {
        event.preventDefault()
        const next = event.shiftKey ? last : first
        next?.focus()
      }
    }
  }
  dialog.addEventListener('keydown', onKey)
  releaseAppearanceFocus = (restore = false) => {
    releaseAppearanceFocus = undefined
    dialog.removeEventListener('keydown', onKey)
    for (const attr of ['role', 'aria-modal', 'aria-labelledby']) dialog.removeAttribute(attr)
    if (restore) {
      const target = opener?.isConnected && opener !== document.body && !dialog.contains(opener)
        ? opener : $('#btn-tools')
      target?.focus({ preventScroll: true })
    }
  }
  scale.focus({ preventScroll: true })
}
function closeModal() {
  releaseAppearanceFocus?.(true)`)
  source = replace(source, 'function showAppearanceSettings() {', `function enterpriseConnectionLabel() {
  return enterpriseServerConnection ? '公网发布' : '服务器与账号'
}

function openEnterpriseConnection() {
  closeModal()
  if (enterpriseServerConnection) setStatus('正在核对管理员权限和本机服务状态…')
  const unavailable = () => setStatus(enterpriseServerConnection ? '暂时无法确认权限或服务状态，未打开公网发布。请稍后重试。' : '暂时无法打开服务器与账号。', true)
  const openConnection = enterpriseServerConnection
    ? window.enterpriseWorkbench.openServerConnection : window.enterpriseWorkbench.openPersonalConnection
  void openConnection().then(opened => {
    if (!opened) unavailable()
    else if (enterpriseServerConnection) setStatus('已打开公网发布与个人端连接。')
  }, unavailable)
}

function showLocalOwnerProvider() {
  openModal('DeepSeek API Key', body => {
    const form = make('form', 'tl-owner-provider')
    const label = make('label', '', 'API 密钥（选填）')
    label.htmlFor = 'tl-owner-key'
    const key = make('input')
    Object.assign(key, { type: 'password', autocomplete: 'off', spellcheck: false, id: label.htmlFor,
      required: true, maxLength: 1024, placeholder: '输入 DeepSeek API Key' })
    const scope = make('p', '', '供本企业当前老板账号使用，密钥仅在当前 Windows 账号下加密保存。')
    scope.id = 'tl-owner-scope'
    const restart = make('p', '', enterpriseApplicationMenus && enterpriseOwnerQuit
      ? '更改后先保存工作，再从「工作台工具」→「应用 / 编辑」选择「退出织贸…」。重新打开后生效。仅收至托盘不会生效。'
      : '更改后请先保存工作，彻底退出织贸再打开，新设置才会生效。')
    restart.id = 'tl-owner-restart'
    key.setAttribute('aria-describedby', scope.id + ' ' + restart.id)
    const status = make('span')
    status.setAttribute('role', 'status')
    const save = make('button', '', '保存密钥')
    save.type = 'submit'
    const remove = make('button', '', '移除密钥')
    remove.type = 'button'
    form.append(scope, el('div', 'tl-key-heading', label, status), key, restart,
      el('div', 'tl-key-actions', remove, save))
    body.append(form)
    async function update(operation, value) {
      key.disabled = save.disabled = remove.disabled = true
      status.textContent = operation === 'describe' ? '正在检查…' : operation === 'set' ? '正在保存…' : '正在移除…'
      const result = await window.enterpriseWorkbench.localOwnerProvider(operation, value).catch(() => null)
      if (!form.isConnected) return
      if (!result) { status.textContent = '本机密钥设置暂不可用，请重新打开设置。'; return }
      key.disabled = save.disabled = false
      remove.disabled = !result.configured
      key.placeholder = result.configured ? '输入新密钥可替换' : '输入 DeepSeek API Key'
      status.textContent = result.configured ? '本机已保存' : operation === 'unset' ? '已移除' : '本机未保存'
    }
    form.addEventListener('submit', event => {
      event.preventDefault()
      const value = key.value.trim()
      key.value = ''
      if (value && !save.disabled) void update('set', value)
    })
    remove.addEventListener('click', () => { key.value = ''; void update('unset') })
    void update('describe')
  })
}

function switchLocalOwnerEdition() {
  const target = enterpriseLocalOwnerServer ? 'personal' : 'server'
  const label = target === 'personal' ? '老板工作台' : '服务器管理'
  closeModal()
  void window.enterpriseWorkbench.switchLocalOwnerEdition(target).then(opened => {
    if (!opened) setStatus('暂时无法切换到' + label + '，请确认本机老板账号仍有管理权限。', true)
  }, () => setStatus('暂时无法切换到' + label + '。', true))
}

function showAppearanceSettings(includeConnection = false, notice = '') {`)
  source = replace(source, `el('div', 'modal-note', native
        ? '缩放由桌面宿主应用到窗口与原生面板；动效仅控制此界面。'
        : '设置仅保存在本地 UI 预览中，不修改系统显示设置或业务偏好。')`,
    "el('div', 'modal-note', '调整工作台的文字和组件大小，不会改变 Windows 的显示设置。')")
  source = replace(source, "  openModal('界面大小与动效', body => {", `  openModal(includeConnection ? '设置' : '界面大小与动效', body => {
    if (notice) body.append(el('div', 'modal-note', notice))
    if (includeConnection) {
      const connection = make('button', 'preview-action-open', enterpriseConnectionLabel())
      connection.type = 'button'
      connection.addEventListener('click', openEnterpriseConnection)
      body.append(connection)
    }`)
  source = replace(source, "    ['界面大小与动效', '调整字号、组件尺寸与界面动效。', showAppearanceSettings],", `    ['界面大小与动效', '调整字号、组件尺寸与界面动效。', showAppearanceSettings],
    ...((enterprisePersonalConnection || enterpriseServerConnection) ? [
      [enterpriseConnectionLabel(), enterpriseServerConnection ? '配置公网发布方式并管理个人端公司连接。' : '管理服务器连接和登录账号。', openEnterpriseConnection],
    ] : []),
    ...(enterpriseLocalOwnerEdition && !enterpriseLocalOwnerServer ? [
      ['DeepSeek API Key', '为当前老板账号保存或移除本机模型密钥。', showLocalOwnerProvider],
    ] : []),
    ...(enterpriseLocalOwnerEdition ? [
      [enterpriseLocalOwnerServer ? '老板工作台' : '服务器管理', '在同一已验证的本机老板会话中切换工作台。', switchLocalOwnerEdition],
    ] : []),
    ...(enterpriseWorkbenchMemory ? [
      ['工作台记忆', '查看当前场景交接、项目记忆和共享事项。', openEnterpriseMemory],
    ] : []),
    ...(enterprisePluginNavigation ? [
      ['DSH 插件管理', '打开当前账号原生工作区中的插件列表。', openEnterprisePluginManager],
    ] : []),
    ...(enterpriseApplicationMenus ? [
      ['应用 / 编辑', '打开桌面应用和编辑菜单。', showAppsEditor],
    ] : []),
    ...(enterpriseErpNextStatus ? [
      ['ERPNext 服务', '在独立窗口检查连接、查看库存单据和管理采购草稿。', openEnterpriseErpNextStatus],
    ] : []),`)
  source = replace(source, 'function showAppsEditor() {', `function showAppsEditor() {
  if (enterpriseApplicationMenus) {
    openModal('应用 / 编辑', body => {
      const actions = make('div', 'enterprise-app-menus')
      body.append(actions)
      for (const [label, name] of [['应用', 'application'], ['编辑', 'edit']]) {
        const button = make('button', 'preview-action-open', '打开' + label + '菜单')
        button.type = 'button'
        button.addEventListener('click', async () => {
          const rect = button.getBoundingClientRect()
          const editor = name === 'edit' && enterpriseSourceEditor?.getClientRects().length
            ? enterpriseSourceEditor : undefined
          closeModal()
          editor?.focus({ preventScroll: true })
          try {
            if (await window.enterpriseWorkbench.openApplicationMenu(name, rect.left, rect.bottom, Boolean(editor))) return
          } catch { /* Report unavailable. */ }
          setStatus(label + '菜单暂不可用。', true)
        })
        actions.append(button)
      }
      if (enterpriseLocalOwnerEdition && enterpriseOwnerQuit) {
        const exit = make('button', 'preview-action-open', '退出织贸…')
        exit.type = 'button'
        exit.setAttribute('aria-haspopup', 'dialog')
        exit.addEventListener('click', async () => {
          if (exit.disabled || !exit.isConnected) return
          const rect = exit.getBoundingClientRect()
          exit.disabled = true
          try {
            if (await window.enterpriseWorkbench.openApplicationMenu('quit', rect.left, rect.top, false)) return
          } catch { /* Report unavailable. */ }
          finally {
            exit.disabled = false
            if (exit.isConnected && document.activeElement === document.body) exit.focus({ preventScroll: true })
          }
          if (exit.isConnected) setStatus('退出请求暂不可用，请稍后重试。', true)
        })
        body.append(exit)
      }
    })
    return
  }`)
  source = replace(source, 'function showERPNextService() {', `let nativeWorkspacePending = false
let nativeNoticeTimer
function beginNativeWorkspace(message) {
  if (nativeWorkspacePending) return null
  nativeWorkspacePending = true
  const progress = document.getElementById('enterprise-dsh-progress')
  const buttons = ['ui-sidebar-toggle', 'enterprise-return-workbench'].map(id => document.getElementById(id))
  window.clearTimeout?.(nativeNoticeTimer)
  progress.classList?.remove('failed')
  progress.textContent = message
  progress.hidden = false
  const slow = window.setTimeout?.(() => { progress.textContent = '正在准备首次会话，其他业务面板仍可使用。' }, 2500)
  for (const button of buttons) {
    button.disabled = true
    button.setAttribute('aria-busy', 'true')
  }
  return (error = '') => {
    window.clearTimeout?.(slow)
    nativeWorkspacePending = false
    progress.hidden = !error
    progress.textContent = error
    if (error) {
      progress.classList?.add('failed')
      nativeNoticeTimer = window.setTimeout?.(() => {
        progress.hidden = true
        progress.textContent = ''
      }, 8500)
    }
    for (const button of buttons) {
      button.disabled = false
      button.removeAttribute('aria-busy')
    }
  }
}

function openEnterpriseMemory() {
  closeModal()
  const unavailable = () => setStatus('工作台记忆暂不可用。', true)
  void window.enterpriseWorkbench.openMemory().then(opened => {
    if (!opened) unavailable()
  }, unavailable)
}

async function openEnterprisePluginManager() {
  const done = beginNativeWorkspace('正在打开 DSH 插件管理…')
  if (!done) return
  closeModal()
  let opened = false
  try {
    opened = await window.enterpriseWorkbench.openPluginManager()
    if (opened) return
  } catch { /* Show the same retry message without transport details. */ }
  finally { done(opened ? '' : 'DSH 插件管理未打开，请重试。') }
  setStatus('DSH 插件管理暂不可用。', true)
}

function openEnterpriseErpNextStatus() {
  closeModal()
  const unavailable = () => setStatus('ERPNext 状态窗口暂不可用。', true)
  void window.enterpriseWorkbench.openErpNextStatus().then(opened => {
    if (!opened) unavailable()
  }, unavailable)
}

function showERPNextService() {`)
  source = replace(source, 'function showSettings() {', `async function showSettings() {
  if (window.enterpriseWorkbench) {
    const includeConnection = enterprisePersonalConnection || enterpriseServerConnection
    const localBusiness = enterpriseLocalOwnerEdition && !enterpriseLocalOwnerServer
    if (!(enterpriseNativeAccount && (enterprisePersonalConnection || localBusiness))) return showAppearanceSettings(includeConnection)
    const done = beginNativeWorkspace('正在打开 DSH 设置…')
    if (!done) return
    try {
      if (await window.enterpriseWorkbench.openAccountSettings()) return
    } catch { /* Fall back to local workbench settings. */ }
    finally { done() }
    showAppearanceSettings(includeConnection, 'DSH 原生设置暂不可用。')
    return
  }`)
  source = replaceBetween(source, 'function mergeLegacyLayout(payload) {', 'function importLegacyLayout(fromLauncher = false) {', `function mergeLegacyLayout(payload) {
  const closedKey = 'uiClosedPanels:v1', tracksKey = 'uiGridTrackWeights:v1'
  const splitKey = 'uiPanelSplitTree:v2', presetsKey = 'uiSceneLayoutPresets:v1', tabsKey = 'uiScenePanelTabs:v1'
  const basicKeys = [closedKey, tracksKey].sort().join('|')
  const fullKeys = [closedKey, tracksKey, splitKey, presetsKey, tabsKey].sort().join('|')
  const keys = payload && typeof payload === 'object' && !Array.isArray(payload) ? Object.keys(payload).sort().join('|') : ''
  const hasLayoutPayload = keys === fullKeys
  const sceneData = data
  const record = value => Boolean(value) && typeof value === 'object' && !Array.isArray(value)
  const weights = (value, max) => Array.isArray(value) && value.length > 0 && value.length <= max
    && value.every(weight => Number.isFinite(weight) && weight > 0 && weight <= 100)
  if (!record(payload) || (keys !== basicKeys && !hasLayoutPayload) || !record(payload[closedKey])
      || payload[tracksKey]?.version !== 1 || !record(payload[tracksKey]?.scenes) || !Array.isArray(sceneData?.scenes)) return { ok: false, reason: 'invalid' }
  if (hasLayoutPayload && (payload[splitKey]?.version !== 2 || !record(payload[splitKey].scenes)
      || !record(payload[presetsKey]) || !record(payload[tabsKey]))) return { ok: false, reason: 'invalid' }
  const scenes = new Map()
  for (const scene of sceneData.scenes) {
    if (!scene || typeof scene.id !== 'string' || !Array.isArray(scene.panels)
        || !Number.isInteger(scene.cols) || !Number.isInteger(scene.rows)) return { ok: false, reason: 'invalid' }
    const panels = new Map()
    for (const panel of scene.panels) {
      if (!panel || typeof panel.id !== 'string' || panels.has(panel.id)) return { ok: false, reason: 'invalid' }
      panels.set(panel.id, panel)
    }
    scenes.set(scene.id, { ...scene, panelMap: panels })
  }
  const closedRaw = localStorage.getItem(closedKey), tracksRaw = localStorage.getItem(tracksKey)
  const splitRaw = localStorage.getItem(splitKey), presetsRaw = localStorage.getItem(presetsKey), tabsRaw = localStorage.getItem(tabsKey)
  let currentClosed = Object.create(null), currentTracks = { version: 1, scenes: Object.create(null) }
  let currentSplits = Object.create(null), currentPresets = Object.create(null), currentTabs = Object.create(null)
  try {
    if (closedRaw !== null) {
      const parsed = JSON.parse(closedRaw)
      if (!record(parsed) || Object.values(parsed).some(value => !Array.isArray(value) || value.some(id => typeof id !== 'string'))) return { ok: false, reason: 'invalid' }
      currentClosed = Object.assign(Object.create(null), parsed)
    }
    if (tracksRaw !== null) {
      const parsed = JSON.parse(tracksRaw)
      if (parsed?.version !== 1 || !record(parsed.scenes)) return { ok: false, reason: 'invalid' }
      currentTracks = Object.assign(Object.create(null), parsed)
      currentTracks.scenes = Object.assign(Object.create(null), parsed.scenes)
      for (const [sceneId, value] of Object.entries(currentTracks.scenes)) {
        const scene = scenes.get(sceneId)
        if (!record(value) || (scene && (!weights(value.columns, scene.cols) || !weights(value.rows, scene.rows)))) return { ok: false, reason: 'invalid' }
      }
    }
    if (splitRaw !== null) {
      const parsed = JSON.parse(splitRaw)
      if (parsed?.version !== 2 || !record(parsed.scenes)) return { ok: false, reason: 'invalid' }
      currentSplits = Object.assign(Object.create(null), parsed.scenes)
    }
    if (presetsRaw !== null) {
      const parsed = JSON.parse(presetsRaw)
      if (!record(parsed)) return { ok: false, reason: 'invalid' }
      currentPresets = Object.assign(Object.create(null), parsed)
    }
    if (tabsRaw !== null) {
      const parsed = JSON.parse(tabsRaw)
      if (!record(parsed)) return { ok: false, reason: 'invalid' }
      currentTabs = Object.assign(Object.create(null), parsed)
    }
  } catch { return { ok: false, reason: 'invalid' } }
  const nextClosed = Object.assign(Object.create(null), currentClosed)
  const nextTracks = Object.assign(Object.create(null), currentTracks)
  nextTracks.scenes = Object.assign(Object.create(null), currentTracks.scenes)
  const nextSplits = Object.assign(Object.create(null), currentSplits)
  const nextPresets = Object.assign(Object.create(null), currentPresets)
  const nextTabs = Object.assign(Object.create(null), currentTabs)
  let closedScenes = 0, gridScenes = 0, splitScenes = 0, presetScenes = 0, tabScenes = 0
  const validation = window.sourcePanelLayoutValidation
  const geometryValid = (scene, geometry) => Array.isArray(geometry) && geometry.length === scene.panels.length
    && new Set(geometry.map(item => item?.id)).size === geometry.length
    && scene.panels.every(panel => geometry.some(item => item?.id === panel.id
      && ['col', 'row', 'w', 'h'].every(key => Number.isSafeInteger(item[key]) && item[key] > 0)
      && item.col + item.w - 1 <= scene.cols && item.row + item.h - 1 <= scene.rows))
  const cleanTree = node => node?.kind === 'leaf' ? { kind: 'leaf', id: node.id } : ({
    kind: 'split', axis: node.axis, boundary: node.boundary, ratio: node.ratio, path: node.path,
    first: cleanTree(node.first), second: cleanTree(node.second),
  })
  const cleanGroups = groups => groups.map(group => ({ slot: group.slot, tabs: [...group.tabs], active: group.active }))
  const visibleSlotsFor = (sceneId, scene) => {
    const ids = [...scene.panelMap.keys()]
    const sourceGroups = payload[tabsKey][sceneId]
    const groups = window.sourcePanelTabs?.normalize(sourceGroups, ids)
      ? sourceGroups : ids.map(id => ({ slot: id, tabs: [id], active: id }))
    const sourceClosed = payload[closedKey][sceneId]
    const closed = Array.isArray(sourceClosed) ? sourceClosed.filter(id => typeof id === 'string' && scene.panelMap.has(id)) : []
    const visible = new Set()
    for (const group of groups) {
      const available = group.tabs.filter(id => !closed.includes(id))
      const active = available.includes(group.active) ? group.active : available[0]
      if (active) visible.add(group.slot)
    }
    return [...visible]
  }
  for (const [sceneId, imported] of Object.entries(payload[closedKey])) {
    const scene = scenes.get(sceneId)
    if (!scene || !Array.isArray(imported) || Object.prototype.hasOwnProperty.call(currentSplits, sceneId)
        || Object.prototype.hasOwnProperty.call(currentClosed, sceneId)) continue
    const panels = [...new Set(imported.filter(id => typeof id === 'string' && scene.panelMap.has(id)))]
    if (imported.length > 0 && panels.length === 0) continue
    nextClosed[sceneId] = panels
    closedScenes++
  }
  for (const [sceneId, imported] of Object.entries(payload[tracksKey].scenes)) {
    const scene = scenes.get(sceneId)
    if (!scene || !record(imported) || Object.prototype.hasOwnProperty.call(currentSplits, sceneId)
        || Object.prototype.hasOwnProperty.call(currentTracks.scenes, sceneId)
        || !weights(imported.columns, scene.cols) || !weights(imported.rows, scene.rows)) continue
    nextTracks.scenes[sceneId] = { columns: [...imported.columns], rows: [...imported.rows] }
    gridScenes++
  }
  if (hasLayoutPayload) {
    for (const [sceneId, imported] of Object.entries(payload[splitKey].scenes)) {
      const scene = scenes.get(sceneId), ids = scene && [...scene.panelMap.keys()]
      if (!scene || !record(imported) || Object.prototype.hasOwnProperty.call(currentSplits, sceneId)
          || Object.prototype.hasOwnProperty.call(currentTracks.scenes, sceneId)
          || Object.prototype.hasOwnProperty.call(currentClosed, sceneId)
          || Object.prototype.hasOwnProperty.call(currentTabs, sceneId)
          || !geometryValid(scene, imported.geometry)) continue
      const visible = visibleSlotsFor(sceneId, scene)
      const projectionValid = imported.projection === undefined || validation?.validSplitTree(imported.projection, visible)
      const fullTree = validation?.validSplitTree(imported.tree, ids)
        && typeof imported.topology === 'string' && imported.topology === validation.treeTopology(imported.tree)
        && projectionValid
      const presetProjection = imported.fromPreset === true && imported.tree === null && imported.topology === null && projectionValid
      if (!fullTree && !presetProjection) continue
      nextSplits[sceneId] = { tree: imported.tree && cleanTree(imported.tree), topology: imported.topology,
        geometry: imported.geometry.map(({ id, col, row, w, h }) => ({ id, col, row, w, h })),
        ...(imported.fromPreset === true ? { fromPreset: true } : {}),
        ...(imported.configurationGeometryUpdated === true ? { configurationGeometryUpdated: true } : {}),
        ...(imported.projection ? { projection: cleanTree(imported.projection) } : {}) }
      splitScenes++
    }
    for (const [sceneId, imported] of Object.entries(payload[presetsKey])) {
      const scene = scenes.get(sceneId), ids = scene && [...scene.panelMap.keys()]
      if (!scene || !record(imported) || Object.prototype.hasOwnProperty.call(currentPresets, sceneId)) continue
      const preset = { geometry: imported.geometry, tracks: imported.tracks, closedPanelIds: imported.closedPanelIds, tree: imported.tree }
      if (imported.groups !== undefined) preset.groups = imported.groups
      if (imported.projection !== undefined) preset.projection = imported.projection
      const info = { panels: ids.map(id => ({ dataset: { panelId: id } })), columns: scene.cols, rows: scene.rows }
      if (!validation?.isValidLayoutPreset(info, preset)) continue
      nextPresets[sceneId] = { geometry: preset.geometry.map(({ id, col, row, w, h }) => ({ id, col, row, w, h })),
        tracks: { columns: [...preset.tracks.columns], rows: [...preset.tracks.rows] },
        closedPanelIds: [...preset.closedPanelIds], tree: preset.tree && cleanTree(preset.tree),
        ...(preset.groups ? { groups: cleanGroups(preset.groups) } : {}),
        ...(preset.projection ? { projection: cleanTree(preset.projection) } : {}) }
      presetScenes++
    }
    for (const [sceneId, imported] of Object.entries(payload[tabsKey])) {
      const scene = scenes.get(sceneId), ids = scene && [...scene.panelMap.keys()]
      if (!scene || !Array.isArray(imported) || Object.prototype.hasOwnProperty.call(currentTabs, sceneId)
          || Object.prototype.hasOwnProperty.call(currentSplits, sceneId)
          || Object.prototype.hasOwnProperty.call(currentTracks.scenes, sceneId)
          || Object.prototype.hasOwnProperty.call(currentClosed, sceneId)
          || !window.sourcePanelTabs?.normalize(imported, ids)) continue
      nextTabs[sceneId] = cleanGroups(imported)
      tabScenes++
    }
  }
  if (closedScenes + gridScenes + splitScenes + presetScenes + tabScenes === 0) {
    return { ok: true, closedScenes: 0, gridScenes: 0, splitScenes: 0, presetScenes: 0, tabScenes: 0 }
  }
  const writes = []
  if (closedScenes) writes.push([closedKey, closedRaw, JSON.stringify(nextClosed)])
  if (gridScenes) writes.push([tracksKey, tracksRaw, JSON.stringify(nextTracks)])
  if (splitScenes) writes.push([splitKey, splitRaw, JSON.stringify({ version: 2, scenes: nextSplits })])
  if (presetScenes) writes.push([presetsKey, presetsRaw, JSON.stringify(nextPresets)])
  if (tabScenes) writes.push([tabsKey, tabsRaw, JSON.stringify(nextTabs)])
  const written = []
  try {
    for (const [key, previous, next] of writes) {
      written.push([key, previous])
      localStorage.setItem(key, next)
    }
  } catch {
    for (const [key, previous] of written.reverse()) {
      try { if (previous === null) localStorage.removeItem(key); else localStorage.setItem(key, previous) } catch {}
    }
    return { ok: false, reason: 'storage' }
  }
  return { ok: true, closedScenes, gridScenes, splitScenes, presetScenes, tabScenes }
}

`)
  source = replace(source, "if (!merged.closedScenes && !merged.gridScenes) { body.replaceChildren(el('div', 'modal-note', '没有可导入的旧版布局；现有偏好保持不变。')); return }",
    "if (!merged.closedScenes && !merged.gridScenes && !merged.splitScenes && !merged.presetScenes && !merged.tabScenes) { body.replaceChildren(el('div', 'modal-note', '没有可导入的旧版布局；现有偏好保持不变。')); return }")
  source = replace(source, "body.replaceChildren(el('div', 'modal-note', '已导入旧版布局（关闭面板 ' + merged.closedScenes + ' 个场景，网格大小 ' + merged.gridScenes\n      + ' 个场景）。关闭并重新打开工作台后应用；当前布局和草稿未刷新。'))",
    "body.replaceChildren(el('div', 'modal-note', '已导入旧版布局（关闭面板 ' + merged.closedScenes + ' 个场景，网格大小 ' + merged.gridScenes\n      + ' 个场景，分栏 ' + merged.splitScenes + ' 个场景，预设 ' + merged.presetScenes + ' 个场景，组件页签 ' + merged.tabScenes\n      + ' 个场景）。关闭并重新打开工作台后应用；当前布局和草稿未刷新。'))")
  source = replace(source, "  if (typeof window.app?.sourceConfig === 'function') {", `  if (window.enterpriseWorkbench) {
    const config = await window.enterpriseWorkbench.scenes()
    if (config.mode === 'server') document.body.classList.add('enterprise-server')
    enterpriseNativeAccount = config.nativeAccount === true
    enterpriseAccountThemeManaged = config.accountTheme === true
    enterpriseAccountThemeOwner = config.accountThemeOwner === true
    enterpriseAccountTheme = config.initialAccountTheme
    enterprisePersonalConnection = config.personalConnection === true
    enterpriseServerConnection = config.serverConnection === true
    const publicationEntry = document.getElementById('enterprise-publication-entry')
    if (publicationEntry) publicationEntry.hidden = !enterpriseServerConnection
    enterpriseErpNextStatus = config.erpnextStatus === true
    enterprisePluginNavigation = config.pluginNavigation === true
    enterpriseWorkbenchMemory = config.workbenchMemory === true
    enterpriseApplicationMenus = config.applicationMenus === true
    enterpriseOwnerQuit = config.ownerQuit === true
    enterpriseLocalOwnerEdition = config.localOwnerEdition === true
    enterpriseLocalOwnerServer = enterpriseLocalOwnerEdition && config.mode === 'server'
    if (enterpriseApplicationMenus) {
      function trackLocalEditFocus(event) {
        const target = event.target
        if (target.closest?.('#btn-tools, #btn-toolbar-overflow')) return
        if (target.closest?.('#modal-mask')
            && ['工作台工具', '应用 / 编辑'].includes(document.getElementById('modal-title')?.textContent)) return
        enterpriseSourceEditor = target.closest?.('.panel-content')
          ? target.closest('input,textarea,[contenteditable]:not([contenteditable="false"])') : undefined
        window.enterpriseWorkbench.resetNativeEditTarget()
      }
      document.addEventListener('pointerdown', trackLocalEditFocus, true)
      document.addEventListener('focusin', trackLocalEditFocus, true)
      window.addEventListener('blur', () => { enterpriseSourceEditor = undefined })
      window.addEventListener('unload', window.enterpriseWorkbench.onNativeEditFocus(() => {
        enterpriseSourceEditor = undefined
      }), { once: true })
    }
    if (config.mode === 'personal') {
      const routes = new Set(config.routes)
      const localFileScenes = new Set(config.localFileScenes)
      const assistantSeats = config.assistantSeats || []
      const profile = config.scenes.find(scene => scene.id === 'user-profile')
      if (profile && !configurationTemplates.some(scene => scene.id === profile.id)) {
        configurationTemplates.push({
          id: profile.id, name: profile.label, cols: 4, rows: 4,
          panels: profile.panels.filter(panel => !panel.optional).map(panel => ({
            ...panel,
            hostPanelId: panel.id,
            type: panel.type === 'native-chat' ? 'chat' : 'doc',
          })),
        })
      }
      for (const scene of config.scenes) {
        if (!['quotations', 'trade-operations', 'trade-shipping', 'trade-tasks'].includes(scene.id)) continue
        configurationTemplates.push({ id: scene.id, name: scene.label, cols: scene.cols, rows: scene.rows,
          panels: scene.panels.map(panel => ({ ...panel, type: 'doc', hostPanelId: panel.id })) })
      }
      const workflow = configurationTemplates.find(scene => scene.id === 'agent-center')
      if (workflow && routes.has('agent-center/workflow-runs')) {
        const source = config.scenes.find(scene => scene.id === 'agent-center')
        const history = source?.panels.find(panel => panel.id === 'workflow-runs')
        // A five-panel layout may contain saved split trees and presets. Keep
        // its original geometry; the separate Runs scene remains available.
        const hasLegacyLayout = () => {
          try {
            const stored = key => JSON.parse(window.localStorage?.getItem(key) || '{}')
            const tabs = stored('uiScenePanelTabs:v1')['agent-center']
            if (Array.isArray(tabs)) return !tabs.some(group => group.tabs?.includes('workflow-runs'))
            return ['uiPanelSplitTree:v2', 'uiGridTrackWeights:v1', 'uiClosedPanels:v1', 'uiSceneLayoutPresets:v1']
              .some(key => { const value = stored(key); return Boolean((value.scenes || value)['agent-center']) })
          } catch { return true }
        }
        if (history && !hasLegacyLayout()) workflow.panels.push({ ...history, type: 'doc', hostPanelId: history.id })
      }
      const customers = config.scenes.find(scene => scene.id === 'customers')
      if (customers && !configurationTemplates.some(scene => scene.id === customers.id)) {
        configurationTemplates.push((${customerSceneTemplate.toString()})(customers))
      }
      data.scenes = visibleConfiguredScenes(config).map(projectTrustedScene).map(scene => ({
        ...scene,
        panels: scene.panels.filter(panel => !config.registrar || panel.type !== 'chat').map(panel => {
          // The records-only overview fills the column vacated by the assistant.
          if (config.registrar && scene.id === 'center' && panel.hostPanelId === 'business-main') {
            panel = { ...panel, h: scene.rows }
          }
          if (config.registrar && scene.id === 'center' && panel.hostPanelId === 'preview') {
            panel = { ...panel, col: scene.cols }
          }
          const surfaceId = scene.id + '/' + panel.hostPanelId
          const fixedAssistant = assistantSeats.find(seat => seat.fixed && seat.id === surfaceId)
          if (fixedAssistant) return { ...panel, surfaceId, fixedAssistant, enterpriseType: 'enterprise-assistant-tabs',
            optionalAssistants: assistantSeats.filter(seat => !seat.fixed && seat.sceneId === scene.id) }
          if (localFileScenes.has(scene.id) && ['files', 'preview'].includes(panel.hostPanelId)) {
            const enterpriseFileRoute = routes.has(surfaceId) && (panel.hostPanelId === 'preview' ? '交付预览'
              : config.businessFilePanels.includes(surfaceId) ? '业务资料' : '工作簿')
            return { ...panel, surfaceId, enterpriseFileRoute, enterpriseType: 'enterprise-local-files',
              localFilesUntouched: config.untouchedLocalFileScenes?.includes(scene.id) === true }
          }
          return { ...panel, surfaceId,
            workflowPopout: config.workflowPopout && surfaceId === 'agent-center/business-main',
            enterpriseType: routes.has(surfaceId) ? 'enterprise-surface' : 'enterprise-unavailable' }
        }),
      }))
    } else {
      data.scenes = config.scenes.map(scene => scene.id !== 'database' || !config.databaseBackup ? scene : ({
        ...scene, panels: scene.panels.map(panel => panel.surfaceId === 'database' ? { ...panel, databaseBackup: true } : panel),
      }))
    }
    // Keep host ids and routes intact. A missing capability should not leave an
    // empty tile or a disabled action taking up a permanent part of the grid.
    const businessTitles = {
      center: config.registrar ? '工厂登记' : '待办与批次',
      'user-profile': '已上传原件与核对结果', products: config.owner ? '商品与选品' : '产品资料库', customers: config.owner ? '客户与跟进' : '客户名录',
      'order-production': '订单跟进', deliverables: '交付版本', runs: '任务运行记录',
    }
    const names = (${sceneTitleOverrides.toString()})(config.registrar)
    data.scenes = data.scenes.map(scene => {
      const kept = scene.panels.filter(panel => panel.enterpriseType !== 'enterprise-unavailable')
      const panels = kept.map((panel, i) => {
        let title = panel.title
        if (panel.hostPanelId === 'business-main') title = businessTitles[scene.id] || title
        if (panel.hostPanelId === 'auxiliary' && scene.id === 'runs') title = '业务计划'
        if (panel.hostPanelId === 'reference' && scene.id === 'runs') title = '来源与交付核验'
        if (panel.enterpriseType === 'enterprise-local-files') title = panel.hostPanelId === 'files' ? '本机文件' : '本机预览'
        if (scene.id === 'customers' && panel.hostPanelId === 'native-chat') {
          title = '共享商品助手'
          panel = { ...panel, fixedAssistant: { ...panel.fixedAssistant, label: title } }
        }
        if (panel.id === 'workflow-plan' && !kept.some(item => item.id === 'workflow-runs')) panel = { ...panel, h: 3 }
        if (panel.id === 'workflow-plan' || panel.id === 'center-chat') panel = { ...panel, closedByDefault: false }
        if (kept.length === scene.panels.length) return { ...panel, title }
        if (kept.length === 1) return { ...panel, title, col: 1, row: 1, w: scene.cols, h: scene.rows }
        const side = kept.length - 1
        const offset = n => Math.floor(n * scene.rows / side)
        if (i === 0) return { ...panel, title, col: 1, row: 1, w: scene.cols - 1, h: scene.rows }
        return { ...panel, title, col: scene.cols, row: 1 + offset(i - 1), w: 1, h: offset(i) - offset(i - 1) }
      })
      if (scene.id === 'erpnext' && config.mode === 'personal' && config.owner && config.erpnextStatus
          && panels.length === 1 && panels[0].surfaceId === 'erpnext/business-main') {
        const seat = config.erpnextCenter && config.assistantSeats?.find(item =>
          item.id === 'center/native-chat' && item.fixed && item.roleId === 'center')
        if (seat) {
          // Only show the existing conversation. Do not add a role chooser or a mail view.
          panels[0] = { ...panels[0], w: 3 }
          panels.push({ id: 'erp-center', title: '共享中心助手', type: 'chat', roleId: seat.roleId,
            surfaceId: seat.id, enterpriseType: 'enterprise-surface', assistantPopout: true,
            col: 4, row: 1, w: 1, h: 4 })
        } else {
          panels[0] = { ...panels[0], title: panels[0].title + ' · 中心助手不可用' }
        }
      }
      return { ...scene, name: names[scene.id] || scene.name, panels }
    }).filter(scene => scene.panels.length)
    document.getElementById('brand-tip').textContent = '织贸工作台 · 企业工作区'
    document.querySelector('.ui-sidebar-note').textContent = '当前场景由企业账户权限提供'
    document.querySelector('.ui-sidebar-foot').textContent = ''
    for (const button of document.querySelectorAll('[data-sidebar-action]:not([data-sidebar-action="settings"])')) { button.disabled = true; button.hidden = true }
  } else if (typeof window.app?.sourceConfig === 'function') {`)
  source = replace(source, "  } else {\n    setStatus('界面预览 · 不连接业务服务', false)", "  } else if (window.enterpriseWorkbench) {\n    setStatus('企业工作区', false)\n  } else {\n    setStatus('界面预览 · 不连接业务服务', false)")
  // Legacy .dragging means the native pane is physically moving, so the
  // bridge hides its guests. A header preview leaves all view bounds intact.
  source = replace(source, '    if (!pending || e.pointerId !== pending.pointerId) return', `    if (!pending || e.pointerId !== pending.pointerId) return
    if (e.pointerType === 'mouse' && !(e.buttons & 1)) return cancel()`)
  source = replace(source, "panel.classList.add('dragging')", "panel.classList.add('tl-panel-lift')")
  source = replace(source, "panel.classList.remove('dragging')", "panel.classList.remove('tl-panel-lift')")
  // Keep web contents in their original slots while dragging. Translating
  // the HTML alone would separate the header from its native child view.
  source = replaceBetween(source, '    dropHint.element.remove()', '  const cancel = () => end({ pointerId: pending?.pointerId }', `    dropHint.element.remove()
    dropHint.preview.remove()
    dropHint.panel.classList.remove('snap-target')
    dropHint = null
  }
  const applyPoint = point => {
    if (!panel.isConnected || !dragging || !point) return
    pending.feedback?.move(point.x, point.y)
    const target = findSnapTarget(point.x, point.y, panel)
    const key = target ? [target.panel.dataset.panelId, target.insert && target.directionKey].join('/') : ''
    if ((dropHint?.key || '') === key) return
    clearDropHint()
    const hint = target && window.enterprisePanelMotion.showDrop(panel, target)
    if (hint) dropHint = { key, ...hint }
  }
`)
  source = replaceBetween(source, '    const rect = panel.getBoundingClientRect()\n    const layoutWidth = panel.offsetWidth', '    try { handle.setPointerCapture', `    pending = { pointerId: e.pointerId, x: e.clientX, y: e.clientY }
`)
  source = replace(source, "      panel.style.zIndex = '10000'\n      panel.style.transition = 'none'",
    '      pending.feedback = window.enterprisePanelMotion.startDrag(panel)')
  source = replace(source, 'function findSnapTarget(x, y, self) {', `function findSnapTarget(x, y, self) {
  const origin = self.getBoundingClientRect()
  if (x >= origin.left && x < origin.right && y >= origin.top && y < origin.bottom) return null`)
  source = replace(source, '    restoreStyle(state)\n', '    state.feedback?.remove()\n')
  writeFileSync(file, source)
}

module.exports = { stageRenderer }
if (require.main === module) stageRenderer(process.argv[2], process.argv[3])
