(() => {
  const button = document.getElementById('print-shop-card')
  const card = document.getElementById('shop-card')
  const status = document.querySelector('[role="status"]')
  const image = card.querySelector('img')
  let generation = 0
  function expired() {
    card.hidden = true
    button.disabled = true
    status.textContent = '日期、权限、样图或生产状态已变化，请返回任务板重新核对。'
  }
  async function check(print) {
    const id = ++generation
    button.disabled = true
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), 12000)
    try {
      if (image) await image.decode()
      if (id !== generation) return
      const result = await fetch(location.pathname + location.search, {
        credentials: 'same-origin', mode: 'same-origin', cache: 'no-store',
        redirect: 'manual', signal: controller.signal
      })
      if (id !== generation) return
      if (!result.ok || !card.dataset.marker || result.headers.get('X-Shop-Card') !== card.dataset.marker) {
        expired()
        return
      }
      card.hidden = false
      button.disabled = false
      status.textContent = '已核对当前任务版本。换版或撤回后请收回旧纸单。'
      if (print) window.print()
    } catch {
      if (id !== generation) return
      card.hidden = true
      button.disabled = false
      status.textContent = '任务或样图未能核对，请重试或返回任务板。'
    } finally {
      clearTimeout(timer)
    }
  }
  button.addEventListener('click', () => check(true))
  window.addEventListener('pagehide', () => { generation++; card.hidden = true })
  window.addEventListener('pageshow', event => { if (event.persisted) check(false) })
})()
