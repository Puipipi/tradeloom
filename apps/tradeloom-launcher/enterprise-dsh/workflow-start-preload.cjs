const { ipcRenderer } = require('electron')

function installProjectFolder(canvas, status) {
  const menu = canvas.querySelector('[data-project-folder-menu]')
  const group = canvas.querySelector('[data-project-folder-group]')
  const card = canvas.querySelector('[data-project-folder-card]')
  const open = group?.querySelector('[data-project-folder-open]')
  const change = group?.querySelector('[data-project-folder-change]')
  const name = card?.querySelector('[data-project-folder-name]')
  const pick = menu?.querySelector('[data-project-folder-pick]')
  const id = canvas.dataset.canvasId
  if (!menu || !pick || !name || !open || !change || !id) return
  const route = '/enterprise/workbench/panes/workflow-canvas/'
  const selected = route + '?canvas=' + id
  // The server may render the most recent saved workflow at the bare route.
  // Give that document the same stable local identity as selecting its tab.
  if (location.pathname + location.search + location.hash === route) window.history.replaceState(null, '', selected)
  if (location.pathname + location.search + location.hash !== selected) return
  let pending = false
  menu.hidden = false
  async function request(operation, event) {
    if ((event && !event.isTrusted) || pending) return
    if (canvas.getAttribute('aria-busy') === 'true') {
      if (event) {
        status.textContent = '请等待画布保存后重试。'
        status.hidden = false
      }
      return
    }
    pending = true
    pick.disabled = card.disabled = open.disabled = change.disabled = true
    const revision = canvas.dataset.revision
    let result
    try { result = await ipcRenderer.invoke('enterprise-dsh:workflow-project-folder', operation, { id, revision }) } catch {}
    pending = false
    pick.disabled = card.disabled = open.disabled = change.disabled = false
    if (!canvas.isConnected || canvas.dataset.revision !== revision) return
    if (typeof result?.name === 'string') {
      name.textContent = result.name
      card.setAttribute('aria-label', '打开项目文件夹 ' + result.name)
      group.hidden = false
    }
    if (operation === 'read') return result?.status ?? 'denied'
    if (result?.status === 'cancelled') return
    status.textContent = result?.status === 'selected' ? '已关联项目文件夹。'
      : result?.status === 'opened' ? '已在素材栏打开项目文件夹。'
        : operation === 'open' ? '无法打开项目文件夹。请重新选择并授权同一文件夹。'
          : '无法关联项目文件夹。请确认当前画布已保存并重试。'
    status.hidden = false
  }
  pick.addEventListener('click', event => {
    if (event.isTrusted) menu.open = false
    void request('pick', event)
  })
  card.addEventListener('dblclick', event => void request('open', event))
  card.addEventListener('click', event => { if (event.detail === 0) void request('open', event) })
  open.addEventListener('click', event => void request('open', event))
  change.addEventListener('click', event => void request('pick', event))
  void (async () => {
    for (const delay of [0, 120, 400, 1000]) {
      if (delay) await new Promise(resolve => setTimeout(resolve, delay))
      if (!canvas.isConnected || location.pathname + location.search + location.hash !== selected) return
      if (await request('read') !== 'denied') return
    }
  })()
}

if (process.isMainFrame && location.pathname === '/enterprise/workbench/panes/workflow-canvas/') {
  window.addEventListener('DOMContentLoaded', () => {
    const canvas = document.querySelector('main.tl-wf')
    const button = canvas?.querySelector('button[data-workflow-start]')
    const status = canvas?.querySelector('[data-node-message]')
    if (!button || !status) return
    if (process.argv.includes('--tradeloom-workflow-project-folder')) installProjectFolder(canvas, status)
    if (process.argv.includes('--tradeloom-workflow-folder-only')) return

    const label = button.textContent
    const messages = {
      sent: '已将工单发送给本场景的内置助手。',
      copied: '未确认工单已发送。工单已复制，可在助手会话中粘贴。',
      manual: '未确认工单已发送。请手动复制工单。',
      stale: '工作流已更新。请刷新画布后重试。',
      denied: '无法开始工作流，请检查当前工作区和登录状态。',
      cancelled: '',
    }

    let manual
    let pending = false
    button.hidden = false
    button.addEventListener('click', async event => {
      if (!event.isTrusted || pending) return
      if (canvas.getAttribute('aria-busy') === 'true') {
        status.textContent = '请等待画布保存后重试。'
        status.hidden = false
        return
      }
      pending = true
      button.disabled = true
      button.textContent = '处理中…'
      manual?.remove()
      const selection = canvas.dataset.canvasId
        ? { id: canvas.dataset.canvasId, revision: canvas.dataset.revision } : null
      let result
      try { result = await ipcRenderer.invoke('enterprise-dsh:workflow-start', selection) } catch {}
      status.textContent = messages[result?.status] ?? messages.denied
      status.hidden = !status.textContent
      if (result?.status === 'manual') {
        manual = document.createElement('textarea')
        manual.setAttribute('aria-label', '待复制的工作流工单')
        manual.readOnly = true
        manual.value = result.text
        status.after(manual)
        manual.focus()
        manual.select()
      }
      pending = false
      button.disabled = false
      button.textContent = label
    })
  }, { once: true })
}

if (process.isMainFrame && location.protocol === 'file:' && location.pathname.endsWith('/workflow-start-preview.html')) {
  window.addEventListener('DOMContentLoaded', async () => {
    const send = document.querySelector('[data-send]')
    function complete(accepted) {
      return event => {
        if (event.isTrusted) ipcRenderer.send('enterprise-dsh:workflow-preview-choice', accepted)
      }
    }
    document.querySelector('[data-cancel]').addEventListener('click', complete(false))
    document.addEventListener('keydown', event => { if (event.key === 'Escape') complete(false)(event) })
    send.addEventListener('click', complete(true))
    try {
      const text = await ipcRenderer.invoke('enterprise-dsh:workflow-preview-text')
      if (typeof text !== 'string' || !text) return
      document.querySelector('textarea').value = text
      send.disabled = false
    } catch {}
  }, { once: true })
}
