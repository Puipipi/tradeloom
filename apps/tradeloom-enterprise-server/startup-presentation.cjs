'use strict'

// Coordinates from the Windows driver are physical desktop pixels. Electron
// BrowserWindow bounds and display work areas use device-independent pixels.
function startupPresentation(argv, getScreen, { pinServer = false } = {}) {
  const prefix = '--tradeloom-cua-secondary-inactive='
  const switches = argv.filter(value => value.startsWith(prefix))
  if (!switches.length) return null
  const match = /^(-?\d+),(-?\d+)$/.exec(switches[0].slice(prefix.length))
  if (switches.length !== 1 || !match) throw new Error('Invalid secondary display request')
  const [x, y] = match.slice(1).map(Number)
  if (![x, y].every(value => Number.isSafeInteger(value) && Math.abs(value) <= 2147483647))
    throw new Error('Invalid secondary display coordinates')
  let interactive = false
  let displayId, serverDisplay
  let sizeTolerance = 1
  function bounds(width, height, minWidth, minHeight, inset = 0, preferred) {
    const screen = getScreen()
    const point = screen.screenToDipPoint({x, y})
    const display = screen.getDisplayNearestPoint(point)
    const area = display.workArea
    if (display.id === screen.getPrimaryDisplay().id || displayId !== undefined && displayId !== display.id ||
        point.x < area.x || point.y < area.y || point.x >= area.x + area.width ||
        point.y >= area.y + area.height || area.width < minWidth || area.height < minHeight)
      throw new Error('Requested secondary work area is unavailable')
    if (pinServer) {
      const signature = JSON.stringify([display.id, display.scaleFactor, display.rotation, point.x, point.y,
        area.x, area.y, area.width, area.height])
      if (serverDisplay !== undefined && serverDisplay !== signature)
        throw new Error('Secondary display changed')
      serverDisplay = signature
      const scale = display.scaleFactor
      sizeTolerance = Number.isFinite(scale) && scale > 1 && !Number.isInteger(scale) ? 2 : 1
    }
    displayId = display.id
    // Windows may report the resize border outside Electron's DIP bounds.
    width = Math.min(width, Math.max(minWidth ?? 0, area.width - 2 * inset))
    height = Math.min(height, Math.max(minHeight ?? 0, area.height - 2 * inset))
    if (preferred) {
      // Pane bounds are already in screen DIPs. Keep the editor on this pane
      // while leaving room for Windows resize borders where space permits.
      const fit = (value, start, space) => {
        const gap = Math.min(inset, Math.floor(space / 2))
        return Math.max(start + gap, Math.min(value, start + space - gap))
      }
      return {
        width, height,
        x: fit(preferred.x, area.x, area.width - width),
        y: fit(preferred.y, area.y, area.height - height),
      }
    }
    return {width, height, x:area.x + Math.floor((area.width-width)/2),
      y:area.y + Math.floor((area.height-height)/2)}
  }
  function insideWorkArea(win, rect) {
    const [minWidth, minHeight] = win.getMinimumSize()
    if (rect.width < Math.max(minWidth, 1) || rect.height < Math.max(minHeight, 1)) return false
    const safe = bounds(rect.width, rect.height, minWidth, minHeight, 0, rect)
    return ['x', 'y', 'width', 'height'].every(key => Number.isSafeInteger(rect[key]) && rect[key] === safe[key])
  }
  function isPlaced(win) {
    try { return !win.isDestroyed() && win.isVisible() && insideWorkArea(win, win.getBounds()) }
    catch { return false }
  }
  function showInactive(win, inset = 0) {
    if (!win.isVisible()) {
      const {width, height} = win.getBounds()
      const [minWidth, minHeight] = win.getMinimumSize()
      const target = bounds(width, height, minWidth, minHeight, inset)
      win.setBounds(target)
      if (pinServer) {
        const rect = win.getBounds()
        const checked = bounds(width, height, minWidth, minHeight, inset)
        // At fractional DPI, rounding both edges can change the size by two DIPs.
        if (!insideWorkArea(win, rect) ||
            ['x', 'y'].some(key => Math.abs(rect[key] - checked[key]) > 1) ||
            ['width', 'height'].some(key => Math.abs(rect[key] - checked[key]) > sizeTolerance))
          throw new Error('Secondary bounds not applied')
      }
    } else if (pinServer && !isPlaced(win)) throw new Error('Secondary unavailable')
    win.showInactive()
    if (pinServer && !isPlaced(win)) throw new Error('Secondary window not visible in work area')
  }
  const secondarySurface = {
    showWithin(win, rect) {
      if (!rect || ![rect.x, rect.y, rect.width, rect.height].every(Number.isSafeInteger)
          || rect.width <= 0 || rect.height <= 0) throw new Error('Invalid secondary window bounds')
      const [minWidth, minHeight] = win.getMinimumSize()
      const target = bounds(Math.max(minWidth, rect.width), Math.max(minHeight, rect.height),
        minWidth, minHeight, 8, rect)
      if (!win.isVisible()) win.setBounds(target)
      win.showInactive()
    },
    options(width, height, minWidth, minHeight) {
      return bounds(width, height, minWidth, minHeight, 8)
    },
    show(win) { showInactive(win, 8) },
  }
  return {
    secondarySurface, isPlaced,
    options(width, height, minWidth, minHeight) {
      if (pinServer) return bounds(width, height, minWidth, minHeight, 8)
      return interactive ? {} : bounds(width, height, minWidth, minHeight)
    },
    show(win, focus = false) {
      if (interactive && !pinServer) {
        win.show()
        if (focus) win.focus()
        return
      }
      showInactive(win, pinServer ? 8 : 0)
    },
    get inactive() { return !interactive },
    setInteractive(value) { interactive = value },
  }
}
module.exports = {startupPresentation}
