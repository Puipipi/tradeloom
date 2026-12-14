'use strict'

document.addEventListener('click', event => {
  const row = event.target.closest('.person')?.closest('li')
  if (!row || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
  const current = document.querySelector('[data-current-account]')
  if (current) {
    current.textContent = row.querySelector('strong').textContent
    const user = new URL(row.querySelector('.person').href).searchParams.get('user')
    document.querySelector('.directory-filter input[name=user]').value = user
    for (const link of document.querySelectorAll('a[href*="page="]')) {
      const url = new URL(link.href)
      url.searchParams.set('user', user)
      link.href = url.href
    }
  }
  for (const item of row.parentElement.children) item.classList.toggle('selected', item === row)
})
