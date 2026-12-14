(() => {
  const openChoosers = new WeakMap()
  const sceneTabs = new Map()

  function render(panel, content) {
    const viewport = content.parentElement
    const header = viewport.querySelector('.panel-header')
    const title = header.querySelector('.panel-title')
    const tabRow = el('div', 'business-assistant-tab-row')
    const tabBar = el('div', 'business-assistant-tabs')
    tabBar.setAttribute('role', 'tablist')
    tabBar.setAttribute('aria-label', '助手标签')
    tabRow.append(tabBar)
    title.after(tabRow)
    if (title.textContent.trim() === panel.fixedAssistant.label) {
      tabRow.dataset.assistantTitleDuplicate = 'true'
      title.setAttribute('aria-hidden', 'true')
    }
    function syncComponentTab() {
      const components = header.querySelector('.pi-component-tabs')
      if (components?.children.length === 1 && components.textContent.trim() === panel.fixedAssistant.label) {
        tabRow.dataset.assistantComponentDuplicate = 'true'
        components.setAttribute('aria-hidden', 'true')
      } else if (tabRow.dataset.assistantComponentDuplicate) {
        delete tabRow.dataset.assistantComponentDuplicate
        components?.removeAttribute('aria-hidden')
      }
    }
    const componentObserver = new MutationObserver(syncComponentTab)
    componentObserver.observe(header, { childList: true, subtree: true })
    syncComponentTab()

    const fixed = panel.fixedAssistant
    let tabs = sceneTabs.get(fixed.id)
    if (!tabs) {
      tabs = { active: fixed, extras: new Map() }
      sceneTabs.set(fixed.id, tabs)
    }
    const { extras } = tabs
    let active = tabs.active
    let cleanupSurface, chooser

    function select(seat, focus = false) {
      const changed = active !== seat
      active = seat
      tabs.active = seat
      if (changed || !cleanupSurface) {
        cleanupSurface?.()
        cleanupSurface = window.enterprisePanelRenderers['enterprise-surface']({ ...panel, surfaceId: seat.sharedSurfaceId ?? seat.id, assistantPopout: true }, content)
      }
      renderBar()
      if (focus) tabBar.querySelector('[aria-selected="true"]')?.focus()
    }

    function buttonFor(seat) {
      const button = el('button', '', seat.label)
      button.type = 'button'
      button.title = seat.label
      button.setAttribute('role', 'tab')
      button.setAttribute('aria-selected', String(seat === active))
      button.dataset.assistantTabRole = seat.roleId
      button.addEventListener('click', event => {
        event.stopPropagation()
        select(seat, true)
      })
      return button
    }

    function closableTab(seat, className) {
      const item = el('div', className)
      const close = el('button', 'business-assistant-tab-close', '×')
      close.type = 'button'
      close.title = `关闭${seat.label}`
      close.setAttribute('aria-label', close.title)
      close.addEventListener('click', event => {
        event.stopPropagation()
        window.enterpriseWorkbench.closeAssistantTab(seat.id)
        extras.delete(seat.id)
        select(active === seat ? extras.values().next().value ?? fixed : active, true)
      })
      item.append(buttonFor(seat), close)
      return item
    }

    function renderBar() {
      const first = buttonFor(fixed)
      first.dataset.assistantFixed = 'true'
      const scroll = el('div', 'business-assistant-tabs-scroll')
      scroll.setAttribute('aria-label', '其他已添加助手')
      for (const seat of extras.values()) {
        if (seat !== active) scroll.append(closableTab(seat, 'business-assistant-tab'))
      }
      tabBar.replaceChildren(first)
      if (active !== fixed) tabBar.append(closableTab(active, 'business-assistant-tab-current'))
      tabBar.append(scroll)
    }

    function dismissChooser() {
      if (!chooser) return
      window.sourcePanelInteractions.dismissMenu(chooser)
      chooser = undefined
    }

    openChoosers.set(viewport, () => {
      dismissChooser()
      chooser = el('div', 'pi-menu business-assistant-menu')
      chooser.setAttribute('role', 'menu')
      chooser.setAttribute('aria-label', '添加助手')
      chooser.setAttribute('popover', 'manual')
      const choices = panel.optionalAssistants.filter(seat => !extras.has(seat.id))
      for (const seat of choices) {
        const item = el('button', 'pi-menu-item', seat.label)
        item.type = 'button'
        item.setAttribute('role', 'menuitem')
        item.addEventListener('click', () => {
          dismissChooser()
          extras.set(seat.id, seat)
          select(seat, true)
        })
        chooser.append(item)
      }
      if (!choices.length) {
        chooser.tabIndex = -1
        chooser.append(el('div', 'pi-menu-item source-assistant-empty', '没有其他可用助手'))
      }
      document.body.append(chooser)
      chooser.showPopover?.()
      const anchor = tabBar.getBoundingClientRect()
      chooser.style.top = `${Math.max(8, Math.min(anchor.bottom + 5, window.innerHeight - chooser.offsetHeight - 8))}px`
      chooser.style.left = `${Math.max(8, Math.min(anchor.left, window.innerWidth - chooser.offsetWidth - 8))}px`
      window.sourcePanelInteractions.adoptMenu(chooser, tabRow, viewport)
      ;(chooser.querySelector('button') || chooser).focus()
    })

    select(active)
    const dispose = reason => {
      openChoosers.delete(viewport)
      dismissChooser()
      cleanupSurface?.(reason)
      componentObserver.disconnect()
      tabRow.remove()
      title.removeAttribute('aria-hidden')
      if (tabRow.dataset.assistantComponentDuplicate) header.querySelector('.pi-component-tabs')?.removeAttribute('aria-hidden')
    }
    dispose.refresh = () => cleanupSurface?.refresh?.()
    return dispose
  }

  window.enterprisePanelRenderers['enterprise-assistant-tabs'] = render
  window.enterpriseAssistantTabs = {
    has: panel => openChoosers.has(panel),
    open: panel => openChoosers.get(panel)?.(),
  }
})()
