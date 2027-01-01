'use strict'

// One-way status channel. Never render output lines, configuration or session data.
const { ipcRenderer } = require('electron')
const phases = {
  checking: '正在检查本机服务和配置…',
  'runtime-files': '正在准备本机运行文件…',
  'runtime-packages': '正在复制工作台所需的组件…',
  'runtime-database': '正在复制数据库运行文件…',
  postgresql: '正在启动本机数据库…',
  application: '正在检查业务数据和应用…',
  'business-data': '正在准备工作簿存储并检查业务数据表…',
  'pages-access': '正在准备工作台页面和用户组权限…',
  'web-service': '正在启动工作台服务…',
  workbench: '正在打开工作界面…',
  upgrade: '正在保留恢复副本并更新本机服务…',
}
window.addEventListener('DOMContentLoaded', () => {
  const root = document.documentElement
  const status = document.getElementById('startup-stage')
  const elapsed = document.getElementById('startup-elapsed')
  const stepTime = document.getElementById('startup-step-time')
  let phaseStarted = null
  const toggle = document.getElementById('startup-toggle')
  ipcRenderer.on('tl-server:splash-phase', (_, code) => {
    if (typeof code !== 'string' || !Object.hasOwn(phases, code)) return
    // A repeated backend status must not restart the visible step timer.
    if (root.dataset.phase === code) return
    phaseStarted = performance.now()
    stepTime.textContent = ''
    root.dataset.phase = code
    status.textContent = phases[code]
  })
  const preference = window.matchMedia('(prefers-reduced-motion: reduce)')
  function syncMotion() {
    root.classList.remove('startup-animate')
    toggle.hidden = !preference.matches
    toggle.textContent = '开启动画'
    toggle.setAttribute('aria-pressed', 'false')
  }
  syncMotion()
  preference.addEventListener('change', syncMotion)
  toggle.addEventListener('click', () => {
    const enabled = root.classList.toggle('startup-animate')
    toggle.setAttribute('aria-pressed', String(enabled))
    toggle.textContent = enabled ? '减少动画' : '开启动画'
  })
  // The compositor moves the indicator. Only the elapsed label needs a timer.
  const offset = Number(elapsed.dataset.offsetMs) || 0
  function tick() {
    const now = performance.now()
    elapsed.textContent = '已等待 ' + Math.floor((offset + now) / 1000) + ' 秒'
    // Start counting only once this window has actually received the phase.
    if (phaseStarted !== null && now - phaseStarted >= 5000) {
      stepTime.textContent = '本步已用 ' + Math.floor((now - phaseStarted) / 1000) + ' 秒'
    }
  }
  tick()
  setInterval(tick, 1000)
}, { once: true })
