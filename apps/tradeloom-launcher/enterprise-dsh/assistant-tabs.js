(() => {
  const openChoosers = new WeakMap()
  const sceneTabs = new Map()

  // Only the strip should scroll. Moving focus must never scroll a native
  // guest's ancestors, select a seat, or cause the host to rebind a view.
  function reveal(rail, item) {
    if (!rail || !item || !(rail.scrollWidth > rail.clientWidth)) return
    const box = rail.getBoundingClientRect()
    const rect = item.getBoundingClientRect()
    if (rect.left < box.left) rail.scrollLeft += rect.left - box.left
    else if (rect.right > box.right) rail.scrollLeft += rect.right - box.right
  }

  function scrollSeats(event) {
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey
      || event.deltaX || !event.deltaY) return
    const strip = event.currentTarget
    const extras = strip.querySelector('.business-assistant-tabs-scroll')
    const rail = extras?.scrollWidth > extras?.clientWidth ? extras : strip
    if (rail.scrollWidth <= rail.clientWidth) return
    const step = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? rail.clientWidth : 1
    const before = rail.scrollLeft
    rail.scrollLeft += event.deltaY * step
    if (rail.scrollLeft !== before) event.preventDefault()
  }

  // The guest owns the activity status. Explain where to check a read without inferring its outcome.
  function describeRead(button, role) {
    const hint = role === 'user-profile' ? '展开「工具调用」查看「输出」，确认是否读到单元格。'
      : role === 'order-production' ? '展开「工具调用」查看「输出」，确认是否查到订单。只读查询不会修改订单。' : ''
    if (!hint || button.getAttribute('aria-description') !== null) return
    const title = button.title
    const described = title + ' · ' + hint
    button.title = described
    button.setAttribute('aria-description', hint)
    return () => {
      if (button.title === described) button.title = title
      if (button.getAttribute('aria-description') === hint) button.removeAttribute('aria-description')
    }
  }

  function render(panel, content) {
    const viewport = content.parentElement
    const header = viewport.querySelector('.panel-header')
    const title = header.querySelector('.panel-title')
    const tabRow = el('div', 'business-assistant-tab-row')
    const tabBar = el('div', 'business-assistant-tabs')
    tabBar.setAttribute('role', 'tablist')
    tabBar.setAttribute('aria-label', '助手标签')
    tabBar.addEventListener('wheel', scrollSeats, { passive: false })
    tabBar.addEventListener('focusin', event => {
      reveal(event.target.closest('.business-assistant-tabs-scroll'), event.target)
      reveal(tabBar, event.target)
    })
    // The active seat is pinned beside the fixed one. Navigate the displayed
    // order and leave activation to native Enter / Space or a pointer click.
    tabBar.addEventListener('keydown', event => {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey
        || event.shiftKey || event.target.getAttribute('role') !== 'tab') return
      const buttons = Array.from(tabBar.querySelectorAll('[role="tab"]'))
      const index = buttons.indexOf(event.target)
      if (index < 0) return
      const target = { ArrowLeft: index - 1, ArrowRight: (index + 1) % buttons.length, Home: 0, End: -1 }[event.key]
      if (!Number.isInteger(target)) return
      event.preventDefault()
      event.stopPropagation()
      buttons.at(target).focus({ preventScroll: true })
    })
    tabRow.append(tabBar)
    title.after(tabRow)
    if (title.textContent.trim() === panel.fixedAssistant.label) {
      tabRow.dataset.assistantTitleDuplicate = 'true'
      title.setAttribute('aria-hidden', 'true')
    }
    let describedTab, restoreDescription
    function syncComponentTab() {
      const components = header.querySelector('.pi-component-tabs')
      // A grouped panel can hide its separate assistant strip. Describe only its selected fixed seat.
      // The moving selection underline is not a second component. Counting it
      // would briefly expose two titles and change native guest placement.
      const items = Array.from(components?.children || []).filter(item => item.className !== 'tl-tab-line')
      const current = components && viewport.dataset.panelId && tabBar.querySelector('[aria-selected="true"]')?.dataset.assistantFixed
        ? items.find(item => item.dataset.componentTab === viewport.dataset.panelId
          && item.getAttribute('aria-selected') === 'true') : undefined
      if (current !== describedTab) {
        restoreDescription?.()
        describedTab = current
        restoreDescription = current && describeRead(current, panel.fixedAssistant.roleId)
      }
      if (items.length === 1 && components.textContent.trim() === panel.fixedAssistant.label) {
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
      // A different tab hides the fixed assistant. Let the host suspend it
      // and recheck the binding on return, just as it does between scenes.
      const park = changed && active.id === fixed.id && !fixed.sharedSurfaceId
        ? cleanupSurface?.placedGeneration?.() : undefined
      active = seat
      tabs.active = seat
      if (changed || !cleanupSurface) {
        if (park) tabs.parkedGeneration = park
        cleanupSurface?.(park ? 'scene-change' : undefined)
        cleanupSurface = window.enterprisePanelRenderers['enterprise-surface']({ ...panel, surfaceId: seat.sharedSurfaceId ?? seat.id, assistantPopout: true }, content)
      }
      renderBar()
      if (focus) tabBar.querySelector('[aria-selected="true"]')?.focus({ preventScroll: true })
    }

    function buttonFor(seat) {
      const button = el('button', '', seat.label)
      button.type = 'button'
      button.title = seat.label
      describeRead(button, seat.roleId)
      button.setAttribute('role', 'tab')
      button.setAttribute('aria-selected', String(seat === active))
      button.tabIndex = seat === active ? 0 : -1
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

    openChoosers.set(viewport, trigger => {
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
      // Component tabs hide the fixed assistant strip until a second seat opens.
      // Anchor to the visible panel control, including when the strip has no box.
      const anchorButton = trigger?.getBoundingClientRect?.().width && header.contains(trigger)
        ? trigger : header.querySelector('.pi-tab-add') || header.querySelector('.pi-more')
      const buttonRect = anchorButton?.getBoundingClientRect()
      const strip = tabBar.getBoundingClientRect()
      const anchor = buttonRect?.width ? buttonRect : strip.width ? strip : header.getBoundingClientRect()
      chooser.style.top = `${Math.max(8, Math.min(anchor.bottom + 5, window.innerHeight - chooser.offsetHeight - 8))}px`
      chooser.style.left = `${Math.max(8, Math.min(anchor.left, window.innerWidth - chooser.offsetWidth - 8))}px`
      window.sourcePanelInteractions.adoptMenu(chooser, buttonRect?.width ? anchorButton : tabRow, viewport)
      ;(chooser.querySelector('button') || chooser).focus()
    })

    select(active)
    const dispose = reason => {
      openChoosers.delete(viewport)
      dismissChooser()
      cleanupSurface?.(reason)
      if (reason !== 'scene-change' && tabs.parkedGeneration) {
        window.enterpriseWorkbench.removePanel(fixed.id, 'discard', tabs.parkedGeneration)
        delete tabs.parkedGeneration
      }
      componentObserver.disconnect()
      restoreDescription?.()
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
    open: (panel, trigger) => openChoosers.get(panel)?.(trigger),
  }
})()
