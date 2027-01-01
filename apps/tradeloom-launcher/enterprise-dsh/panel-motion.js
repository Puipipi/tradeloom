// Native child views are composited above HTML. Keep their content and bounds
// stable until pointerup. The destination also appears in the unobscured header.
;(() => {
  function motionEnabled() {
    if (document.documentElement.classList.contains('reduce-motion')) return false
    // A detached scene follows its parent. Both use the applied class above,
    // including when storage still holds an old value after a failed write.
    if (window.enterpriseWorkbench) return true
    try {
      const setting = window.localStorage.getItem('uiPreviewMotion')
      if (setting) return setting === 'on'
    } catch { /* use system preference */ }
    return !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  }

  function tabRect(panel) {
    return panel?.querySelector('.pi-component-tabs [aria-selected="true"]')?.getBoundingClientRect()
  }

  function switchTab(before, target) {
    target.querySelectorAll('.tl-tab-line').forEach(line => line.remove())
    const bar = target.querySelector('.pi-component-tabs')
    const after = tabRect(target)
    if (!before?.width || !after?.width || !bar || !motionEnabled()
      || (before.left === after.left && before.width === after.width)) return
    const line = document.createElement('span')
    if (!line.animate) return
    line.className = 'tl-tab-line'
    line.setAttribute('aria-hidden', 'true')
    const box = bar.getBoundingClientRect()
    line.style.left = (after.left - box.left + bar.scrollLeft) + 'px'
    line.style.width = after.width + 'px'
    bar.append(line)
    const animation = line.animate([
      { transform: 'translateX(' + (before.left - after.left) + 'px) scaleX(' + before.width / after.width + ')' },
      { transform: 'none' },
    ], { duration: 175, easing: 'cubic-bezier(.2,.75,.2,1)', id: 'tl-tab-slide' })
    animation.onfinish = animation.oncancel = () => line.remove()
  }

  // Keep live native surfaces anchored. The desktop host floats a temporary
  // image above its native panes. The shell alone uses a lightweight label.
  function startDrag(panel, button) {
    const chip = document.createElement('div')
    chip.className = 'tl-drag-chip'
    chip.setAttribute('aria-hidden', 'true')
    chip.textContent = (button || panel.querySelector('.pi-component-tabs [aria-selected=true]') ||
      panel.querySelector('.panel-title'))?.textContent?.trim() || '移动面板'
    const native = Boolean(window.enterpriseWorkbench)
    const rail = panel.querySelector('.panel-header')
    if (native) {
      chip.classList.add('tl-drag-in-header')
      rail.append(chip)
    } else document.body.append(chip)
    const float = window.enterpriseWorkbench?.dragPreview
    const edges = element => {
      if (!element) return null
      const {left,top,right,bottom} = element.getBoundingClientRect()
      return [left,top,right,bottom]
    }
    const selected = !button || button.getAttribute('aria-selected') === 'true'
    const titleRect = edges(button || rail)
    const bodyRect = selected ? edges(panel.querySelector('.panel-content')) : null
    const local = !!panel.querySelector('.tl-workflow-directory:not([hidden])')
    let first = true
    if (float) chip.style.display = 'none'
    const size = chip.getBoundingClientRect()
    const bounds = panel.getBoundingClientRect()
    const header = panel.querySelector('.panel-header')
    const marker = document.createElement('span')
    marker.className = 'tl-drag-marker'
    marker.setAttribute('aria-hidden', 'true')
    header?.append(marker)
    return {
      move(x, y) {
        if (float) {
          if (first) float([x,y],titleRect,bodyRect,local)
          else float([x,y])
          first = false
        }
        const left = Math.max(4, Math.min(x + 13, window.innerWidth - size.width - 5))
        const top = Math.max(4, Math.min(y + 16, window.innerHeight - size.height - 5))
        const dx = Math.max(0, Math.min(x - bounds.left, bounds.width - size.width - 5))
        chip.style.transform = native ? 'translateX(' + dx + 'px)'
          : 'translate3d(' + left + 'px,' + top + 'px,0)'
        marker.style.transform = 'translateX(' + Math.max(0, Math.min(x - bounds.left - 21, bounds.width - 42)) + 'px)'
      },
      remove() { float?.(null); marker.remove(); chip.remove() },
    }
  }


  // A native view covers everything below its title bar, including HTML
  // overlays. Draw a scaled plan in the header without changing hit testing.
  function destinationHint(header, region, rect, label) {
    const hint = document.createElement('span')
    hint.className = 'panel-drop-hint'
    hint.setAttribute('role', 'status')
    const map = document.createElement('span')
    map.className = 'tl-drop-map'
    map.setAttribute('aria-hidden', 'true')
    const tile = document.createElement('span')
    Object.assign(tile.style, { left: 100 * (rect.left - region.left) / region.width + '%',
      top: 100 * (rect.top - region.top) / region.height + '%',
      width: 100 * rect.width / region.width + '%', height: 100 * rect.height / region.height + '%' })
    map.append(tile)
    hint.append(map, label)
    header.append(hint)
    return hint
  }

  function showSplit(button, rect) {
    const header = button.closest('.panel-header')
    const grid = header.closest('#grid').getBoundingClientRect()
    const side = (start, size, extent, first, last) =>
      size > extent * .82 ? '' : start + size / 2 < extent / 2 ? first : last
    const x = side(rect.left - grid.left, rect.width, grid.width, '左', '右')
    const y = side(rect.top - grid.top, rect.height, grid.height, '上', '下')
    const position = x && y ? x + y + '角' : (x || y) ? (x || y) + '侧' : ''
    return destinationHint(header, grid, rect, '松开将「' + button.textContent.trim() + '」移到' + (position || '独立面板'))
  }

  function showDrop(source, target) {
    const panel = target.panel
    const grid = panel.closest('#grid')
    const header = panel.querySelector('.panel-header')
    if (!header || !grid) return
    const slots = window.sourcePanelTabs
    const insert = target.insert && slots.previewInsertion?.(slots.slotPanel(source), slots.slotPanel(panel), target)
    const rect = insert || panel.getBoundingClientRect()
    const region = grid.getBoundingClientRect()
    const preview = document.createElement('div')
    preview.className = 'tl-drop-preview'
    preview.setAttribute('aria-hidden', 'true')
    Object.assign(preview.style, { left: rect.left + 'px', top: rect.top + 'px',
      width: rect.width + 'px', height: rect.height + 'px' })
    if (!window.enterpriseWorkbench) document.body.append(preview)
    const element = destinationHint(header, region, rect, insert ? target.direction + '插入' : '交换位置')
    panel.classList.add('snap-target')
    return { element, panel, preview }
  }

  window.enterprisePanelMotion = { tabRect, switchTab, showDrop, showSplit, startDrag }
})()
