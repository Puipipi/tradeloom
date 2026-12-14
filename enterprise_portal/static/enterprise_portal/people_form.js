'use strict'
for (const section of document.querySelectorAll('.people-choices')) {
  const search = section.querySelector('input[type=search]')
  const choices = [...section.querySelectorAll('.people-list label')]
  const count = section.querySelector('[data-selected]')
  function updateCount() {
    count.textContent = '已选 ' + section.querySelectorAll('input:checked').length + ' / ' + choices.length
  }
  section.addEventListener('change', updateCount)
  updateCount()
  search.parentElement.hidden = choices.length < 8
  search.addEventListener('input', () => {
    const query = search.value.trim().toLowerCase()
    for (const choice of choices) choice.hidden = !choice.textContent.toLowerCase().includes(query)
    section.querySelector('[data-no-match]').hidden = choices.some(choice => !choice.hidden)
  })
}
