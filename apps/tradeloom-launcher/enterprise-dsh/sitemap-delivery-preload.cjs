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

const statuses = {
  ready: '待交付', sending: '等待本地工作台确认', queued: '已加入助手队列',
  unconfirmed: '发送结果未确认', not_sent: '确认未发送，可重新尝试',
}
let loadedItems = false
let readyNonce
let hostReady = false
let rootElement
let statusElement
let initialRequested = false

function render(root, status, items) {
  const list = root.querySelector('[data-sitemap-delivery-list]')
  const count = root.querySelector('[data-sitemap-delivery-count]')
  if (!list || !count || !Array.isArray(items)) return
  list.replaceChildren()
  count.textContent = String(items.length)
  for (const item of items) {
    const row = document.createElement('li')
    const summary = document.createElement('span')
    summary.textContent = `${statuses[item.delivery_status]} · 版本 ${item.event_revision} · 新增 ${item.counts.added}，移除 ${item.counts.removed}，修改 ${item.counts.modified}，合计 ${item.counts.total}`
    row.append(summary)
    if (item.delivery_status === 'ready' || item.delivery_status === 'not_sent') {
      const button = document.createElement('button')
      button.className = 'button secondary'
      button.type = 'button'
      button.textContent = item.delivery_status === 'not_sent' ? '重新确认并发送' : '查看并发送'
      button.addEventListener('click', async event => {
        if (!event.isTrusted || button.disabled) return
        button.disabled = true
        status.textContent = '正在核对交付状态…'
        status.hidden = false
        let result
        try { result = await ipcRenderer.invoke('enterprise-dsh:sitemap-delivery-send', item.task_id) } catch {}
        status.textContent = result?.status === 'queued' ? '已加入商品助手队列，人工复核仍待处理。'
          : result?.status === 'not_sent' ? '确认未发送，可在状态更新后重新尝试。'
            : result?.status === 'unconfirmed' ? '发送结果未确认，请查看状态后再决定。'
              : result?.status === 'assistant_unavailable' ? '请先打开商品助手并等它就绪，再重试。'
              : result?.status === 'cancelled' ? '已取消，未发起交付。'
                : '状态已变化或当前场景不再可用，请刷新页面后查看。'
        if (result?.receiptSaved === false) status.textContent += ' 服务器回执未保存，稍后刷新核对。'
        status.hidden = false
        await refresh(root, status)
      })
      row.append(button)
    }
    list.append(row)
  }
  loadedItems = true
  root.hidden = items.length === 0
}

async function refresh(root, status) {
  try {
    const result = await ipcRenderer.invoke('enterprise-dsh:sitemap-deliveries-list')
    if (result?.status === 'ok') render(root, status, result.items)
    else if (!loadedItems) root.hidden = true
  } catch { if (!loadedItems) root.hidden = true }
}

function requestInitial() {
  if (!hostReady || !rootElement || !statusElement || initialRequested) return
  initialRequested = true
  void refresh(rootElement, statusElement)
}

if (process.isMainFrame && process.argv.includes('--tradeloom-sitemap-delivery')
    && ['http:', 'https:'].includes(location.protocol)
    && location.pathname === '/enterprise/workbench/panes/products/') {
  readyNonce = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`
  ipcRenderer.on('enterprise-dsh:sitemap-delivery-host-ready', (_event, nonce) => {
    if (nonce !== readyNonce || hostReady) return
    hostReady = true
    requestInitial()
  })
  window.addEventListener('DOMContentLoaded', () => {
    rootElement = document.querySelector('[data-owner-sitemap-deliveries]')
    statusElement = rootElement?.parentElement?.querySelector('[data-sitemap-delivery-status]')
    if (!rootElement || !statusElement) return
    ipcRenderer.send('enterprise-dsh:sitemap-delivery-preload-ready', readyNonce)
    requestInitial()
  }, { once: true })
}
