const bridge = window.workbenchMemory
const content = document.querySelector('#content')
const status = document.querySelector('#status')
const reload = document.querySelector('#reload')
const tabs = document.querySelector('#tabs')
let snapshot
let selectedTab = 'handoff'
let busy = false

const handoffFields = [
  ['previous', '上次进展'], ['activeProjects', '活跃项目'], ['changes', '本次变化'],
  ['next', '下一步'], ['blockers', '阻塞与风险'],
  ['responsible', '负责人', 'input'], ['deliverable', '交付物', 'input'],
  ['reviewer', '验收人', 'input'], ['approval', '待人工确认'],
]
const projectFields = [
  ['title', '项目名称', 'input'], ['status', '状态', 'input'], ['summary', '摘要'],
  ['evidence', '证据'], ['next', '下一步'], ['risks', '风险'], ['artifacts', '产物与链接'],
]
const indexFields = [
  ['title', '文档标题', 'input'], ['reference', '文档位置或链接', 'input'], ['status', '状态', 'input'],
]

function node(tag, text) {
  const element = document.createElement(tag)
  if (text !== undefined) element.textContent = text
  return element
}

function button(label, action) {
  const element = node('button', label)
  element.type = 'button'
  element.addEventListener('click', action)
  return element
}

function actions(...buttons) {
  const row = node('div')
  row.className = 'actions'
  row.append(...buttons)
  return row
}

function panel(title, ...children) {
  const section = node('section')
  section.append(node('h2', title), ...children)
  return section
}

function message(text) {
  status.textContent = text
}

function setBusy(state) {
  busy = state
  reload.disabled = state
  tabs.inert = state
  content.inert = state
}

async function request(send, success) {
  if (busy) return
  setBusy(true)
  try {
    const result = await send()
    if (!result?.ok || !result.snapshot) {
      const code = result?.code
      message(code === 'MEMORY_STALE'
        ? '记忆已在别处更新。请先保留草稿，再点重新读取。'
        : '操作未完成。请检查内容长度、当前场景和账号状态后重试。')
      return
    }
    snapshot = result.snapshot
    document.documentElement.dataset.scheme = result.colorScheme || 'dark'
    render()
    message(success)
  } catch {
    message('工作台记忆暂不可用。')
  } finally {
    setBusy(false)
  }
}

function save(command) {
  return request(() => bridge.update(snapshot.revision, command), '已保存。')
}

function editor(type, fields, current = {}, limit, extras = {}) {
  const form = node('form')
  const inputs = {}
  for (const [key, label, tag = 'textarea'] of fields) {
    const field = node('label', label)
    const input = node(tag)
    if (tag === 'textarea') input.rows = key === 'text' || key === 'summary' ? 4 : 2
    field.append(input)
    form.append(field)
    inputs[key] = input
  }
  const fill = (values = {}) => {
    for (const [key, input] of Object.entries(inputs)) input.value = values?.[key] ?? ''
  }
  fill(current)
  const submit = node('button', '保存')
  submit.type = 'submit'
  const handoff = type === 'save-handoff'
  const rules = type === 'set-rules'
  const encoder = new TextEncoder()
  const rulesBytes = () => encoder.encode(inputs.text.value.trim()).length
  if (handoff) {
    const count = node('small')
    const refresh = () => {
      const joined = Object.values(inputs).map(input => input.value.trim()).filter(Boolean).join('\n')
      count.textContent = encoder.encode(joined).length + ' / 2048 字节，' + (joined ? joined.split('\n').length : 0) + ' / 10 行。对外报价、合同和付款请交负责人确认。'
    }
    for (const input of Object.values(inputs)) input.addEventListener('input', refresh)
    refresh()
    form.append(count)
  } else if (rules && limit) {
    const count = node('small')
    const refresh = () => {
      count.textContent = rulesBytes() + ' / ' + limit + ' 字节（UTF-8），最多 10 行。'
    }
    inputs.text.addEventListener('input', refresh)
    refresh()
    form.append(count)
  } else if (limit) {
    form.append(node('small', '文本合计上限 ' + limit / 1024 + ' KB（UTF-8）。'))
  }
  form.append(actions(submit))
  form.addEventListener('submit', event => {
    event.preventDefault()
    const values = Object.fromEntries(Object.entries(inputs).map(([key, input]) => [key, input.value]))
    const text = Object.values(values)
    if (handoff) {
      const joined = text.map(value => value.replace(/\r\n?/g, '\n').trim()).filter(Boolean).join('\n')
      if (encoder.encode(joined).length > 2048 || joined.split('\n').length > 10) {
        message('交接正文超过 2 KB 或 10 行，请缩短后保存。')
        return
      }
    } else if (limit && (rules ? rulesBytes() : encoder.encode(text.join('')).length) > limit) {
      message('文本超过 ' + limit / 1024 + ' KB，请缩短后保存。')
      return
    }
    void save({ type, ...extras, ...values })
  })
  return { form, fill }
}

function copy(label, markdown) {
  const control = button(label, async () => {
    try {
      await navigator.clipboard.writeText(markdown)
      message('已复制 Markdown。')
    } catch {
      message('复制失败，可以选中文本后复制。')
    }
  })
  control.disabled = !markdown
  return control
}

function detail(title, ...children) {
  const container = node('details')
  container.className = 'entry'
  container.append(node('summary', title), ...children)
  return container
}

function renderHandoff() {
  const scene = snapshot.scene
  const draft = editor('save-handoff', handoffFields, scene.handoff)
  const history = (scene.archive ?? []).map(entry => {
    const controls = [copy('复制归档 Markdown', entry.markdown)]
    if (entry.handoff) controls.push(button('载入上方交接草稿', () => {
      draft.fill(entry.handoff)
      draft.form.scrollIntoView({ block: 'start' })
      message('已载入草稿。点击保存后才会替换当前交接。')
    }))
    return detail([entry.title, entry.updatedAt].filter(Boolean).join(' · '),
      actions(...controls), node('pre', entry.markdown))
  })
  content.append(panel('当前交接', draft.form, actions(copy('复制当前交接 Markdown', scene.markdown))),
    panel('交接归档', ...(history.length ? history : [node('p', '暂无归档。')])))
}

function renderProjects() {
  content.append(panel('新建项目记忆', editor('save-project', projectFields, undefined, 8192).form))
  const projects = snapshot.scene.projects.map(project =>
    detail([project.title, project.status, project.updatedAt].filter(Boolean).join(' · '),
      editor('save-project', projectFields, project, 8192, { id: project.id }).form,
      actions(copy('复制项目 Markdown', project.markdown)), node('pre', project.markdown)))
  content.append(panel('项目记忆', ...(projects.length ? projects : [node('p', '暂无项目记忆。')])))
}

function renderShared() {
  const { notices, tasks } = snapshot.shared
  content.append(panel('公告', editor('add-notice', [['text', '新增公告']]).form,
    ...notices.map(notice => {
      const row = node('div')
      row.className = 'entry'
      row.append(node('p', notice.text))
      if (notice.updatedAt) row.append(node('small', notice.updatedAt))
      return row
    })))
  content.append(panel('任务', editor('add-task', [['text', '新增任务']]).form, ...tasks.map(task => {
    const row = node('div')
    row.className = 'entry'
    const complete = Boolean(task.completed ?? task.completedAt)
    row.append(node('p', task.text), complete ? node('small', '已完成')
      : button('标为完成', () => { void save({ type: 'complete-task', id: task.id }) }))
    return row
  })))
}

function renderIndex() {
  content.append(panel('新增文档条目', editor('save-index', indexFields).form))
  const entries = snapshot.shared.index.map(entry =>
    detail([entry.title, entry.status].filter(Boolean).join(' · '),
      editor('save-index', indexFields, entry, undefined, { id: entry.id }).form))
  content.append(panel('文档索引', ...(entries.length ? entries : [node('p', '暂无文档条目。')])))
}

function renderHealth() {
  const labels = {
    revision: '版本', updatedAt: '最近更新时间', scenes: '场景数', projects: '项目数',
    archives: '归档数', notices: '公告数', tasks: '任务数', index: '文档数', status: '状态',
    handoffBytes: '交接字节数', handoffLimit: '交接字节上限', projectLimit: '项目字节上限',
    rulesLimit: '全局规则字节上限',
  }
  const report = node('dl')
  for (const [key, value] of Object.entries(snapshot.health ?? {})) {
    report.append(node('dt', labels[key] ?? key), node('dd', typeof value === 'object'
      ? JSON.stringify(value) : String(value)))
  }
  content.append(panel('记忆状态', report))
}

const pages = {
  handoff: ['场景交接', renderHandoff],
  projects: ['项目记忆', renderProjects],
  rules: ['全局规则', () => content.append(panel('全局规则',
    editor('set-rules', [['text', '当前账号的全局规则']], { text: snapshot.rules },
      snapshot.health?.rulesLimit).form))],
  shared: ['共享公告与任务', renderShared],
  index: ['文档索引', renderIndex],
  health: ['记忆状态', renderHealth],
}

function render() {
  document.querySelector('#scene').textContent = '当前场景 · ' + snapshot.scene.title
  tabs.replaceChildren()
  for (const [id, [label]] of Object.entries(pages)) {
    const control = button(label, () => {
      if (selectedTab === id) return
      selectedTab = id
      render()
      message('')
    })
    if (id === selectedTab) control.setAttribute('aria-current', 'true')
    tabs.append(control)
  }
  content.replaceChildren()
  pages[selectedTab][1]()
}

reload.addEventListener('click', () => { void request(bridge.read, '已读取最新记忆。') })
void request(bridge.read, '')
