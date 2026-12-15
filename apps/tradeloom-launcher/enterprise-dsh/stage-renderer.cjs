const { appendFileSync, copyFileSync, cpSync, mkdirSync, readFileSync, writeFileSync } = require('node:fs')
const path = require('node:path')
const { paletteKeys } = require('./panel-theme.cjs')
const { customerSceneTemplate } = require('./projection.cjs')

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

function stageRenderer(destination) {
  mkdirSync(destination, { recursive: true })
  cpSync(path.join(original, 'replica-ui'), path.join(destination, 'replica-ui'), { recursive: true })
  copyFileSync(path.join(__dirname, 'panel-renderers.js'), path.join(destination, 'replica-ui/panel-renderers.js'))
  copyFileSync(path.join(__dirname, 'assistant-tabs.js'), path.join(destination, 'replica-ui/assistant-tabs.js'))
  for (const asset of ['local-files-ui.js', 'local-files-ui.css']) {
    copyFileSync(path.join(__dirname, asset), path.join(destination, 'replica-ui', asset))
  }
  let entry = readFileSync(path.join(original, 'source-entry.html'), 'utf8')
  entry = replace(entry, '</head>', '<link rel="stylesheet" href="replica-ui/local-files-ui.css"></head>')
  entry = replace(entry, '<script src="replica-ui/renderer.js">', `<script src="replica-ui/panel-renderers.js"></script>
  <script src="replica-ui/assistant-tabs.js"></script>
  <script src="replica-ui/local-files-ui.js"></script>
  <script src="replica-ui/renderer.js">`)
  entry = replace(entry, '<div class="titlebar-drag">', '<div class="titlebar-drag"><span id="enterprise-dsh-progress" role="status" aria-live="polite" hidden></span><button class="tb-btn" id="enterprise-return-workbench" type="button" hidden>返回工作台</button><button class="tb-btn" id="enterprise-publication-entry" type="button" hidden>公网发布</button>')
  entry = replace(entry, '<nav id="scenario-tabs"></nav>', `<nav id="scenario-tabs"></nav>
      <select id="enterprise-all-scenes" aria-label="全部场景" title="全部场景" hidden></select>
      <button type="button" id="enterprise-owner-management" hidden>服务器管理 · 人员管理</button>`)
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
  style = replace(style, '@media(prefers-reduced-motion:reduce){.panel-expand svg g{transition:none}}', '')
  writeFileSync(styleFile, style)
  appendFileSync(styleFile, `
#enterprise-dsh-progress:not([hidden]) { display:inline-flex; flex:none; align-items:center; gap:7px; color:var(--accent-ink); }
#enterprise-dsh-progress:not([hidden])::before { content:''; width:12px; height:12px; border:2px solid var(--accent); border-right-color:transparent; border-radius:50%; }
html:not(.reduce-motion) #enterprise-dsh-progress:not([hidden])::before { animation:enterprise-dsh-spin .85s linear infinite; }
@keyframes enterprise-dsh-spin { to { transform:rotate(1turn); } }
#enterprise-dsh-progress:not([hidden]) ~ .brand { display:none; }
#enterprise-all-scenes { width:8em; }
#enterprise-owner-management { white-space:nowrap; }
#enterprise-owner-management, #enterprise-all-scenes { flex:none; color:var(--text); background:var(--bg);
  font:inherit; border:1px solid var(--border); border-radius:6px; padding:4px 6px; cursor:pointer; }
#enterprise-owner-management[hidden], #enterprise-all-scenes[hidden], #enterprise-return-workbench[hidden], #enterprise-publication-entry[hidden], body.enterprise-account-visible #ui-sidebar-toggle,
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
  const tabsFile = path.join(destination, 'replica-ui/panel-tabs.js')
  let tabs = readFileSync(tabsFile, 'utf8').replaceAll('\r\n', '\n')
  tabs = replace(tabs, 'const saved = store()[info.sceneId]', `const saved = store()[info.sceneId]
    if (saved === undefined) return initialTabs(info, ids)`)
  tabs = replace(tabs, 'if (!value || value.every(group => group.tabs.length === 1 && group.tabs[0] === group.slot))', 'if (!value)')
  tabs = replace(tabs, 'const layout = groups(info)\n    const active = visible(info, layout)', `const layout = groups(info)
    if (layout.length < info.panels.length && store()[info.sceneId] === undefined) {
      try { window.localStorage.setItem(storageKey, JSON.stringify(nextStore(info, layout))) } catch {}
    }
    const active = visible(info, layout)`)
  tabs = replace(tabs, "header.insertBefore(bar, header.querySelector('.workflow-header-actions')", "header.insertBefore(bar, header.querySelector('.pi-tab-add') || header.querySelector('.workflow-header-actions')")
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
  tabs = replace(tabs, 'if (drag?.moved) suppressClick', "drag?.feedback?.remove()\n    drag?.button.closest('.panel')?.classList.remove('pi-tab-dragging')\n    if (drag?.moved) suppressClick")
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
      const buttons = next?.panel?.querySelectorAll('[data-component-tab]')
      drag.edge = buttons?.[next.index] || buttons?.[buttons.length - 1]
      if (drag.edge) drag.edge.dataset.dropEdge = buttons[next.index] ? 'before' : 'after'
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
  writeFileSync(tabsFile, replace(tabs, 'window.sourcePanelTabs = { storageKey', 'window.sourcePanelTabs = { activate, entries, storageKey'))

  interactions = interactions.replaceAll('\r\n', '\n')
  interactions = replace(interactions, '已关闭面板 ${panelId}；右键点击场景栏或面板标题即可恢复。',
    '已关闭「${panel.querySelector(".panel-title")?.textContent || panelId}」。点击面板上的 ＋ 可恢复。')
  interactions = replace(interactions, '已恢复面板 ${panelId}。', '已恢复「${target.querySelector(".panel-title")?.textContent || panelId}」。')
  interactions = replace(interactions, '    if (presetAction) {', '    if (entry.componentAction) { entry.componentAction(); return }\n    if (presetAction) {')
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
      add.append(createReplicaIcon('M5 12h14M12 5v14'))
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
  source = replace(source, "    window.addEventListener('blur', cancel)", `    window.addEventListener('blur', cancel)
    window.addEventListener('keydown', onEscape)`)
  source = replace(source, "    window.removeEventListener('blur', cancel)", `    window.removeEventListener('blur', cancel)
    window.removeEventListener('keydown', onEscape)`)
  source = replace(source, '  const onLostPointerCapture = e => {', `  const onEscape = e => { if (e.key === 'Escape') cancel() }
  const onLostPointerCapture = e => {`)
  source = replace(source, "    if (!d || Math.abs(d) < 0.5) return",
    "    if (!d || Math.abs(d) < 0.5) { t.style.transition = ''; return }")
  source = replace(source, '  // 悬停丝滑展开', `  nav.addEventListener('focusin', event => {
    const tab = event.target.closest('.tab')
    if (tab?.matches(':focus-visible')) applyTabCollapse(nav, tab)
  })
  nav.addEventListener('focusout', event => {
    if (!nav.contains(event.relatedTarget)) applyTabCollapse(nav)
  })
  // 悬停丝滑展开`)
  // Show only whole tabs. The chooser retains the full authorized list, including
  // overflow, while tabListOf still preserves the complete saved drag order.
  source = replaceBetween(source, 'function measureTabWidths(nav) {', 'function initScenarioTabBar(opts)', `function measureTabWidths(nav) {
  if (!nav.clientWidth || nav.classList.contains('tabs-dragging')) return
  const tabs = tabListOf(nav)
  if (!tabs.length) return
  // Measure intrinsic text, never the current animation frame. Keep the selected
  // scene and enough room for one hover without changing the overflow set.
  const gap = parseFloat(getComputedStyle(nav).columnGap) || 0
  const active = tabs.findIndex(tab => tab.classList.contains('active'))
  const widths = tabs.map(tab => {
    const label = tab.querySelector?.('.tab-label')
    if (!label) return null
    return { label, detach: !!tab.querySelector('.tab-detach') }
  })
  for (const tab of tabs) tab.hidden = false
  const sizes = widths.map((part, i) => {
    if (!part) {
      const width = Math.ceil(tabs[i].getBoundingClientRect().width)
      return { open: width, folded: width }
    }
    const width = Math.ceil(part.label.scrollWidth) + 2
    const folded = Math.max(33, Math.ceil(tabs[i].querySelector('.tab-ico').offsetWidth) + 16)
    return { width, folded, open: folded + 6 + width + (part.detach ? 22 : 0) }
  })
  let space = nav.clientWidth + gap - (active < 0 ? 0 : sizes[active].open + gap)
  let reserve = 0
  for (const [i, tab] of tabs.entries()) {
    const size = sizes[i]
    if (widths[i]) {
      tab.style.setProperty('--tab-w', size.open + 'px')
      tab.style.setProperty('--tab-cw', size.folded + 'px')
      tab.style.setProperty('--label-w', size.width + 'px')
    }
    if (i === active) continue
    const extra = Math.max(reserve, size.open - size.folded)
    tab.hidden = size.folded + gap + extra > space
    if (!tab.hidden) { space -= size.folded + gap; reserve = extra }
  }
}



`)
  source = replace(source, '  initScenarioTabBar({ nav, persist: saveOrder })', `  if (!nav.enterpriseSceneObserver) {
    nav.enterpriseSceneObserver = new ResizeObserver(() => measureTabWidths(nav))
    nav.enterpriseSceneObserver.observe(nav)
    document.fonts?.ready.then(() => measureTabWidths(nav))
  }
  initScenarioTabBar({ nav, persist: saveOrder })`)
  source = source.replaceAll('tabListOf(nav).filter(x => x !== drag.tab)', 'tabListOf(nav).filter(x => !x.hidden && x !== drag.tab)')
  source = replace(source, '    tab.append(detach)', "    if (scene.id !== 'erpnext') tab.append(detach)")
  source = replace(source, '  initScenarioTabBar({ nav, persist: saveOrder })', `  const chooser = document.getElementById('enterprise-all-scenes')
  if (chooser && window.enterpriseWorkbench && !isSoloWindow() && sorted.length > 1) {
    const prompt = new Option('全部场景', '')
    prompt.disabled = true
    chooser.replaceChildren(prompt, ...sorted.map(scene => new Option(scene.name, scene.id)))
    chooser.selectedIndex = 0
    chooser.hidden = false
    chooser.onchange = () => {
      const scene = byId.get(chooser.value)
      chooser.selectedIndex = 0
      if (scene) {
        persistActiveScene(scene.id)
        loadScenario(scene.id)
      }
    }
  } else if (chooser) chooser.hidden = true
  initScenarioTabBar({ nav, persist: saveOrder })`)
  source = replace(source, '  updateSidebarScene(scene)', `  updateSidebarScene(scene)
  measureTabWidths(nav)`)
  // Mark a commit attempt as handled before creating the panels. A thrown
  // renderer must not cause the finally block to retry in a busy loop.
  source = replace(source, '      if (scene) commitScenario(scene)\n      sceneHandledVersion = commitVersion',
    `      sceneHandledVersion = commitVersion
      try {
        if (scene) commitScenario(scene)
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
function currentThemeMode() {
  if (enterpriseAccountTheme) return enterpriseAccountTheme.preference`)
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
      const style = document.documentElement.style
      for (const [key, token] of Object.entries({ titlebar: 'header', border: 'border', text: 'text', 'text-dim': 'muted' })) {
        if (snapshot.palette) style.setProperty('--' + key, snapshot.palette[token])
        else style.removeProperty('--' + key)
      }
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
  source = replace(source, '  try { localStorage.setItem(UI_SCALE_KEY, String(scale)) }', `
  publishEnterprisePaneTheme(document.documentElement.dataset.theme, scale, currentThemeMode())
  try { localStorage.setItem(UI_SCALE_KEY, String(scale)) }`)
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
  source = replace(source, 'function initSidebarOverlay() {', `let enterpriseNativeAccount = false
let enterprisePersonalConnection = false
let enterpriseServerConnection = false
let enterpriseErpNextStatus = false
let enterprisePluginNavigation = false
let enterpriseWorkbenchMemory = false
let enterpriseApplicationMenus = false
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
    bridge.onAccountState(open => {
      document.body.classList.toggle('enterprise-account-visible', open)
      window.dispatchEvent(new Event('enterprise-account-presentation'))
      toggle.setAttribute('aria-expanded', String(open))
      back.hidden = !open
      if (!open) toggle.focus()
    })
    const switchAccount = async () => {
      const message = back.hidden ? '正在打开 DSH 工作区…' : '正在返回工作台…'
      const done = beginNativeWorkspace(message)
      if (!done) return
      setStatus(message, false)
      try {
        if (!await bridge.toggleAccount()) setStatus('原生工作区暂不可用。', true)
        else setStatus('企业工作区', false)
      } catch { setStatus('原生工作区暂不可用。', true) }
      finally { done() }
    }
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
    const form = make('form')
    const key = make('input')
    Object.assign(key, { type: 'password', autocomplete: 'off', spellcheck: false,
      required: true, maxLength: 1024, placeholder: '输入 DeepSeek API Key' })
    key.setAttribute('aria-label', 'DeepSeek API Key')
    const status = el('div', 'modal-note', '正在检查本机配置…')
    status.setAttribute('role', 'status')
    const save = make('button', 'preview-action-open', '保存')
    save.type = 'submit'
    const remove = make('button', 'preview-action-open', '移除')
    remove.type = 'button'
    form.append(key, save, remove)
    body.append(el('div', 'modal-note', '选填。密钥仅在当前 Windows 账号下加密保存。'), form, status)
    async function update(operation, value) {
      key.disabled = save.disabled = remove.disabled = true
      const result = await window.enterpriseWorkbench.localOwnerProvider(operation, value).catch(() => null)
      if (!form.isConnected) return
      if (!result) { status.textContent = '本机密钥设置暂不可用，请重新打开设置。'; return }
      key.disabled = save.disabled = false
      remove.disabled = !result.configured
      key.placeholder = result.configured ? '输入新密钥可替换' : '输入 DeepSeek API Key'
      status.textContent = operation === 'describe' ? (result.configured ? '已在本机保存。' : '本机尚未保存。')
        : (result.configured ? '已保存。重开工作台后生效。' : '已移除。重开工作台后生效。')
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
        body.append(button)
      }
    })
    return
  }`)
  source = replace(source, 'function showERPNextService() {', `let nativeWorkspacePending = false
function beginNativeWorkspace(message) {
  if (nativeWorkspacePending) return null
  nativeWorkspacePending = true
  const progress = document.getElementById('enterprise-dsh-progress')
  const buttons = ['ui-sidebar-toggle', 'enterprise-return-workbench'].map(id => document.getElementById(id))
  progress.textContent = message
  progress.hidden = false
  for (const button of buttons) {
    button.disabled = true
    button.setAttribute('aria-busy', 'true')
  }
  return () => {
    nativeWorkspacePending = false
    progress.hidden = true
    progress.textContent = ''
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
  try {
    if (await window.enterpriseWorkbench.openPluginManager()) return
  } catch { /* Show the same retry message without transport details. */ }
  finally { done() }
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
    enterpriseLocalOwnerEdition = config.localOwnerEdition === true
    enterpriseLocalOwnerServer = enterpriseLocalOwnerEdition && config.mode === 'server'
    const ownerManagement = document.getElementById('enterprise-owner-management')
    if (ownerManagement && enterpriseLocalOwnerEdition && !isSoloWindow()) {
      ownerManagement.hidden = false
      ownerManagement.textContent = enterpriseLocalOwnerServer ? '返回老板工作台' : '服务器管理 · 人员管理'
      ownerManagement.title = enterpriseLocalOwnerServer ? '返回老板工作台' : '进入服务器管理，在“账号与权限”中管理员工'
      ownerManagement.onclick = switchLocalOwnerEdition
    }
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
            return { ...panel, surfaceId, enterpriseFileRoute, enterpriseType: 'enterprise-local-files' }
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
    const names = { 'user-profile': '资料导入与核对', deliverables: '交付管理', 'agent-center': '工作流',
      'order-production': '订单跟进', ...(config.registrar ? { center: '工厂登记' } : {}) }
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
if (require.main === module) stageRenderer(process.argv[2])
