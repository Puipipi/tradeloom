const editor = document.querySelector('.workbench-node-editor')
const form = editor.querySelector('form')
const message = form.querySelector('[data-editor-message]')
const remove = form.querySelector('[data-remove-node]')
const submit = form.querySelector('[type=submit]')
const index = Number(editor.dataset.node)
const revision = editor.dataset.revision
const owner = window.opener
const canRemove = !remove.disabled
let pending = false

function status(text) {
  message.textContent = text
  message.hidden = !text
}

function apply(change) {
  if (pending || !owner || owner.closed) return
  pending = true
  remove.disabled = submit.disabled = true
  status('')
  owner.postMessage({
    type: 'workflow-node-change', index, revision, change, title: form.elements.node_title.value,
    description: form.elements.description.value,
  }, location.origin)
}

form.addEventListener('submit', event => {
  event.preventDefault()
  if (!submit.disabled) apply('rename')
})
remove.addEventListener('click', () => apply('remove-node'))
form.querySelector('[data-node-cancel]').addEventListener('click', () => window.close())
window.addEventListener('keydown', event => {
  if (event.key === 'Escape' && !event.isComposing) window.close()
})
window.addEventListener('message', event => {
  if (!pending || event.origin !== location.origin || event.source !== owner) return
  const data = event.data
  if (data?.type !== 'workflow-node-result' || data.index !== index || data.revision !== revision) return
  if (data.saved === true) {
    window.close()
    return
  }
  pending = submit.disabled = false
  remove.disabled = !canRemove
  status(typeof data.error === 'string' && data.error || '未能保存画布。')
})
if (!owner) {
  form.elements.node_title.disabled = form.elements.description.disabled = remove.disabled = submit.disabled = true
  status('请从工作流画布打开节点设置。')
} else if (!submit.disabled) {
  form.elements.node_title.focus()
  form.elements.node_title.select()
}
