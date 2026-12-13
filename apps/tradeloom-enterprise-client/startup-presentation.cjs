'use strict'

// Coordinates from the Windows driver are physical desktop pixels. Electron
// BrowserWindow bounds and display work areas use device-independent pixels.
function startupPresentation(argv, getScreen) {
  const prefix = '--tradeloom-cua-secondary-inactive='
  const switches = argv.filter(value => value.startsWith(prefix))
  if (!switches.length) return null
  const match = /^(-?\d+),(-?\d+)$/.exec(switches[0].slice(prefix.length))
  if (switches.length !== 1 || !match) throw new Error('Invalid secondary display request')
  const [x, y] = match.slice(1).map(Number)
  if (![x, y].every(value => Number.isSafeInteger(value) && Math.abs(value) <= 2147483647))
    throw new Error('Invalid secondary display coordinates')
  let interactive = false
  let displayId
  function bounds(width, height, minWidth, minHeight) {
    const screen = getScreen()
    const point = screen.screenToDipPoint({x, y})
    const display = screen.getDisplayNearestPoint(point)
    const area = display.workArea
    if (display.id === screen.getPrimaryDisplay().id || displayId !== undefined && displayId !== display.id ||
        point.x < area.x || point.y < area.y || point.x >= area.x + area.width ||
        point.y >= area.y + area.height || area.width < minWidth || area.height < minHeight)
      throw new Error('Requested secondary work area is unavailable')
    displayId = display.id
    width = Math.min(width, area.width)
    height = Math.min(height, area.height)
    return {width, height, x:area.x + Math.floor((area.width-width)/2),
      y:area.y + Math.floor((area.height-height)/2)}
  }
  const secondarySurface = {
    options: bounds,
    show(win) {
      if (!win.isVisible()) {
        const {width, height} = win.getBounds()
        const [minWidth, minHeight] = win.getMinimumSize()
        win.setBounds(bounds(width, height, minWidth, minHeight))
      }
      win.showInactive()
    },
    get inactive() { return true },
  }
  return {
    secondarySurface,
    options(width, height, minWidth, minHeight) {
      return interactive ? {} : bounds(width, height, minWidth, minHeight)
    },
    show(win, focus = false) {
      if (interactive) {
        win.show()
        if (focus) win.focus()
        return
      }
      if (!win.isVisible()) {
        const {width, height} = win.getBounds()
        const [minWidth, minHeight] = win.getMinimumSize()
        win.setBounds(bounds(width, height, minWidth, minHeight))
      }
      win.showInactive()
    },
    get inactive() { return !interactive },
    setInteractive(value) { interactive = value },
  }
}
module.exports = {startupPresentation}
