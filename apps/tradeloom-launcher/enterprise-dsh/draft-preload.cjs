const { ipcRenderer } = require('electron')

// Report only that the document has an edit. No field value leaves this guest.
const noteEdit = event => {
  if (!event.isTrusted || !event.target?.closest?.('input:not([type="password"]),textarea,select,[contenteditable="true"]')) return
  ipcRenderer.send('tradeloom:document-edited')
  document.removeEventListener('input', noteEdit, true)
  document.removeEventListener('change', noteEdit, true)
}
document.addEventListener('input', noteEdit, true)
document.addEventListener('change', noteEdit, true)

// Desktop theme injection removes a row and can reflow the overview grid.
// Reserve its space while the shortcuts would point at moving targets.
if (window.top === window && location.pathname === '/enterprise/workbench/panes/overview/') {
  let shortcuts
  const reveal = () => {
    observer.disconnect()
    shortcuts?.style.removeProperty('visibility')
    shortcuts = null
  }
  const prepare = () => {
    if (document.documentElement?.hasAttribute('data-tradeloom-desktop')) return reveal()
    if (shortcuts) return
    shortcuts = document.querySelector('.home-page .journey nav[aria-label="老板常用业务"]')
    if (shortcuts) shortcuts.style.visibility = 'hidden'
  }
  const observer = new MutationObserver(prepare)
  observer.observe(document, { childList: true, subtree: true, attributeFilter: ['data-tradeloom-desktop'] })
  prepare()
  // If the host cannot inject, leave the normal links usable after load.
  window.addEventListener('load', () => requestAnimationFrame(() => requestAnimationFrame(reveal)), { once: true })
}

// Navigating to #funds in a retained desktop view can leave its entire
// surface blank until a tab switch. Reveal the existing disclosure in place.
// Keep native link behavior for modified clicks and for ordinary web pages.
if (window.top === window && location.pathname === '/enterprise/workbench/panes/trade-operations/') {
  document.addEventListener('click', event => {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
        event.shiftKey || event.altKey || !event.target?.closest?.('a[href="#funds"]')) return
    const disclosure = document.getElementById('funds')?.closest('details')
    const summary = disclosure?.querySelector('summary')
    if (!summary) return
    event.preventDefault()
    disclosure.open = true
    summary.focus({ preventScroll: true })
    disclosure.scrollIntoView({ block: 'start', behavior: 'instant' })
  })
}
