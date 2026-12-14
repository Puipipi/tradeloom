(() => {
  'use strict'
  for (const trigger of document.querySelectorAll('[data-ledger-dialog]')) {
    const dialog = document.getElementById(trigger.dataset.ledgerDialog)
    const form = dialog.querySelector('form')
    const text = form.elements.csv_text
    trigger.addEventListener('click', () => dialog.showModal())
    dialog.querySelector('[data-cancel-transfer]').addEventListener('click', () => dialog.close())
    form.addEventListener('input', () => text.setCustomValidity(''))
    form.addEventListener('submit', event => {
      if (Boolean(text.value.trim()) === Boolean(form.elements.sku_csv.files.length)) {
        event.preventDefault()
        text.setCustomValidity('请粘贴 CSV 或选择文件，两种方式只选一种。')
        text.reportValidity()
      }
    })
  }
  // The desktop pane URL stays fixed. Export every matching page within the owner's current filters.
  const exportLink = document.getElementById('sku-export')
  const exportBase = exportLink.href
  exportLink.addEventListener('click', () => {
    const target = new URL(exportBase)
    for (const [key, id] of [['ledger_q', 'sku-q'], ['ledger_series', 'sku-series'],
                              ['ledger_state', 'sku-state'], ['period_month', 'sku-period-month']]) {
      const value = document.getElementById(id)?.value
      if (value) target.searchParams.set(key, value)
    }
    const market = document.getElementById('sku-fxbar')?.dataset.selectedMarket
    if (market) target.searchParams.set('period_market', market)
    exportLink.href = target.href
  })
})()
