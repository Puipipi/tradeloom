const bridge = window.workbenchMemory
const content = document.querySelector('#content')
const status = document.querySelector('#status')
const reload = document.querySelector('#reload')
const tabs = document.querySelector('#tabs')
let snapshot
let selectedTab = 'overview'
let reviewedProject
let disposeMap
let graphVisit
let sourceRows = new WeakMap()
let boundSceneId
let retired = false
let busy = false
// Scoped to this window and its verified scene. Never save unsubmitted text
// in local storage or transfer it to another account.
const drafts = new Map()
let draftVersion = 0
let observedForLeave = false

function draftChanged() {
  draftVersion++
  if (observedForLeave) {
    observedForLeave = false
    bridge.invalidateLeave()
  }
}

// Never send field values or draft keys to the shell. Include off-tab drafts.
function memoryLeaveState() {
  if (retired) return 'cancel'
  if (busy) return 'pending'
  observedForLeave = true
  return drafts.size ? draftVersion : 'clean'
}

function draftKey({ type, id }) {
  return type + ':' + (id ?? '')
}

function showScene() {
  const shared = ['rules', 'shared', 'index'].includes(selectedTab)
  const caption = (shared
    ? '当前账号 · 各场景共用'
    : '当前账号 · 当前场景「' + snapshot.scene.title + '」')
    + (drafts.size ? ' · ' + drafts.size + ' 份草稿未保存，关闭窗口后丢失' : '')
  const scene = document.querySelector('#scene')
  if (scene.textContent !== caption) scene.textContent = caption
}

const customerHandoffHint = '客户页和商品页共用助手时，它在主窗口的客户页不会自动读取交接。'
  + '客户页单独添加的助手有权限时，才可能在新对话第一轮读取。'

const handoffSourceHint = '复制到交接的项目信息不会自动更新，使用前请核对原始资料。'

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
  ['title', '文档标题', 'input'], ['reference', '文档位置或链接', 'input'], ['status', '状态（手动填写）', 'input'],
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

let stale = false
let feedbackVersion = 0
let copying = false
function message(text) {
  feedbackVersion++
  if (stale === 'unreadable') {
    status.textContent = text + '读取失败，仍显示上次内容。请复制草稿后重新读取。'
    return
  }
  const warning = stale ? '记忆已在别处更新。请先保留草稿，再点重新读取。' : ''
  status.textContent = stale && text === '草稿已复制，未保存。'
    ? text + '记忆已在别处更新。请保留副本，再点重新读取。'
    : text + warning
}

function setBusy(state) {
  if (state) draftChanged()
  busy = state
  reload.disabled = state || copying
  tabs.inert = state
  content.inert = state
}

function clearView() {
  disposeMap?.()
  disposeMap = undefined
  graphVisit = undefined
  sourceRows = new WeakMap()
  stale = false
  snapshot = undefined
  drafts.clear()
  selectedTab = 'overview'
  reviewedProject = undefined
  document.querySelector('#scene').textContent = ''
  tabs.replaceChildren()
  content.replaceChildren()
}

window.addEventListener('pagehide', () => {
  retired = true
  clearView()
  message('')
}, { once: true })

async function request(send, success, onSuccess, operation, priorEntry) {
  if (busy || retired) return
  const tab = selectedTab
  const recovery = !operation && snapshot && drafts.size ? { snapshot, drafts: new Map(drafts) } : null
  setBusy(true)
  if (operation && copying) message('正在保存…')
  if (!operation) {
    clearView()
    message('正在读取工作台记忆…')
  }
  try {
    const result = await send()
    if (retired) return
    if (!result || result.code === 'MEMORY_FORBIDDEN') {
      clearView()
      message('无法确认当前账号或场景，请重新打开工作台记忆。')
      return
    }
    if (result.ok !== true || !result.snapshot) {
      if (!operation) {
        // The host rechecks the same owner and scene before returning this specific error.
        if (recovery && result.code === 'MEMORY_UNREADABLE') {
          snapshot = recovery.snapshot
          for (const [key, values] of recovery.drafts) drafts.set(key, values)
          selectedTab = tab
          stale = 'unreadable'
          render()
          message('')
          return
        }
        message('暂时无法读取记忆，请重新读取。')
        return
      }
      const code = result?.code
      if (code === 'MEMORY_INVALID' && operation === 'propose-project') {
        message('请填写项目名称和依据，修改内容后再提交。相同的待审建议无需重复提交。')
        return
      }
      if (code === 'MEMORY_LIMIT' && ['save-project', 'propose-project'].includes(operation)) {
        message('项目记忆未保存。请检查项目名称是否超过 256 字节，或缩短正文。生成的 Markdown 含分节标题和引用标记，总计最多 8 KB。')
        return
      }
      if (code === 'MEMORY_STORAGE_LIMIT') {
        message('记忆文件将超过 16 MB，本次未保存。原记录已保留，请先复制草稿，再精简已有内容。')
        return
      }
      if (code === 'MEMORY_STALE') {
        stale = true
        refreshHandoffTitle()
      }
      message(code === 'MEMORY_STALE' ? '' : '操作未完成。请检查内容长度、当前场景和账号状态后重试。')
      return
    }
    // The child is bound to one scene. Only the host can verify its account.
    const scene = result.snapshot.scene
    if (typeof scene?.id !== 'string' || !scene.id.trim() || typeof scene.title !== 'string'
      || (boundSceneId !== undefined && scene.id !== boundSceneId)) {
      clearView()
      message('无法确认当前场景，请重新打开工作台记忆。')
      return
    }
    boundSceneId = scene.id
    selectedTab = tab
    stale = false
    graphVisit = undefined
    snapshot = result.snapshot
    onSuccess?.()
    document.documentElement.dataset.scheme = result.colorScheme || 'dark'
    render()
    message(success)
    if (priorEntry) offerReferenceReview(priorEntry)
  } catch {
    if (retired) return
    clearView()
    message('工作台记忆暂不可用，请检查账号和场景后重新读取。')
  } finally {
    if (!retired) setBusy(false)
  }
}

function save(command) {
  if (stale === 'unreadable') return message('')
  const priorEntry = command.type === 'save-index' && command.id
    ? snapshot.shared.index.find(entry => entry.id === command.id) : undefined
  if (command.type === 'propose-project' || command.type === 'review-project') {
    const propose = command.type === 'propose-project'
    const success = propose ? '建议已提交，当前项目内容未变。'
      : command.decision === 'approve' ? '已采纳建议并更新项目，原版本可回查。' : '已驳回建议，项目内容未变。'
    return request(() => bridge.update(snapshot.revision, command), success, () => {
      if (propose) drafts.delete(draftKey({ type: 'save-project', id: command.id }))
      reviewedProject = command.id
    }, command.type)
  }
  const success = command.type === 'save-handoff' && snapshot?.scene.id === 'customers'
    ? '客户交接已保存到当前账号。这里无法查看助手是否已读。' : '已保存。'
  return request(() => bridge.update(snapshot.revision, command), success,
    () => drafts.delete(draftKey(command)), command.type, priorEntry)
}

function editor(type, fields, current = {}, limit, extras = {}) {
  const form = node('form')
  if (type === 'save-handoff') form.className = 'handoff-editor'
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
  const key = draftKey({ type, ...extras })
  const submit = node('button', drafts.has(key) ? '保存修改' : '保存')
  submit.type = 'submit'
  const valuesNow = () => Object.fromEntries(Object.entries(inputs).map(([name, input]) => [name, input.value]))
  // Capture only this form, at click time. A draft can exceed the storage limit.
  const copyDraft = copy('复制草稿', () => fields.map(([name, label]) =>
    label + '\n' + inputs[name].value).join('\n\n'), '草稿已复制，未保存。')
  copyDraft.hidden = !drafts.has(key)
  const remember = () => {
    draftChanged()
    message('')
    const values = valuesNow()
    const wasDraft = drafts.has(key)
    if (Object.keys(values).some(name => values[name] !== (current[name] ?? ''))) drafts.set(key, values)
    else drafts.delete(key)
    if (drafts.has(key)) form.dataset.draft = 'true'
    else delete form.dataset.draft
    copyDraft.hidden = !drafts.has(key)
    submit.textContent = drafts.has(key) ? '保存修改' : '保存'
    if (handoff && wasDraft !== drafts.has(key)) refreshHandoffTitle()
    showScene()
  }
  fill(drafts.get(key) ?? current)
  if (drafts.has(key)) form.dataset.draft = 'true'
  for (const input of Object.values(inputs)) input.addEventListener('input', remember)
  const handoff = type === 'save-handoff'
  const rules = type === 'set-rules'
  const encoder = new TextEncoder()
  const rulesBytes = () => encoder.encode(inputs.text.value.trim()).length
  let refreshCount
  if (handoff) {
    form.prepend(node('small', handoffSourceHint))
    if (snapshot.scene.id === 'customers') {
      const hint = node('small', customerHandoffHint)
      hint.id = 'customer-handoff-scope'
      form.prepend(hint)
      submit.setAttribute('aria-describedby', hint.id)
    }
    const count = node('small')
    refreshCount = () => {
      const joined = Object.values(inputs).map(input => input.value.trim()).filter(Boolean).join('\n')
      count.textContent = encoder.encode(joined).length + ' / 2048 字节，' + (joined ? joined.split('\n').length : 0) + ' / 10 行。对外报价、合同和付款请交负责人确认。'
    }
    form.append(count)
  } else if (rules && limit) {
    const count = node('small')
    refreshCount = () => {
      count.textContent = rulesBytes() + ' / ' + limit + ' 字节（UTF-8），最多 10 行。'
    }
    form.append(count)
  } else if (type === 'save-project') {
    form.append(node('small', '项目名称最多 256 字节。生成的 Markdown 含分节标题和引用标记，合计最多 8 KB（UTF-8）。'))
  } else if (limit) {
    form.append(node('small', '文本合计上限 ' + limit / 1024 + ' KB（UTF-8）。'))
  }
  if (refreshCount) {
    for (const input of Object.values(inputs)) input.addEventListener('input', refreshCount)
    refreshCount()
  }
  const review = type === 'save-project' ? current.review : undefined
  const row = actions(submit, copyDraft)
  if (review) {
    const source = snapshot
    form.append(node('small', '保存会直接更新本项目。若要先审核，请填写证据后点“提交待审建议”。'))
    row.append(button('提交待审建议', () => {
      if (retired || busy || source !== snapshot) return
      if (stale) return message('')
      const values = valuesNow()
      if (!values.title.trim() || !values.evidence.trim() || !drafts.has(key)) {
        message('请修改项目内容，并填写项目名称和证据。')
        return
      }
      void save({ type: 'propose-project', id: current.id, baseVersion: review.version, ...values })
    }))
  }
  form.append(row)
  form.addEventListener('submit', event => {
    event.preventDefault()
    const values = valuesNow()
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
    if (review?.proposals.some(item => item.status === 'pending') &&
        !window.confirm('直接保存会使本项目的待审建议过期，确定保存？')) return
    void save({ type, ...extras, ...values })
  })
  function load(values) {
    if (copying) return false
    if (drafts.has(key) && !window.confirm('用归档替换未保存的交接草稿？')) return false
    fill(values)
    remember()
    refreshCount?.()
    return true
  }
  return { form, load, inputs }
}

function copy(label, source, success = '已复制 Markdown。') {
  const control = button(label, async () => {
    if (retired || busy || copying || !source || !control.isConnected) return
    copying = true
    reload.disabled = true
    control.disabled = true
    message('正在复制，请稍候。')
    const version = feedbackVersion
    const current = () => version === feedbackVersion && control.isConnected && !retired && !busy
    try {
      await navigator.clipboard.writeText(typeof source === 'function' ? source() : source)
      if (current()) message(success)
    } catch {
      if (current()) message('复制失败，可以选中文本后复制。')
    } finally {
      copying = false
      if (!retired) {
        reload.disabled = busy
        if (control.isConnected) control.disabled = false
      }
    }
  })
  control.disabled = !source
  return control
}

function detail(title, ...children) {
  const container = node('details')
  container.className = 'entry'
  container.append(node('summary', title), ...children)
  return container
}

function handoffTitle() {
  if (selectedTab === 'handoff' && drafts.has(draftKey({ type: 'save-handoff' }))) return '交接草稿（未保存）'
  return stale ? '上次读取的交接' : '当前交接'
}

function refreshHandoffTitle() {
  if (selectedTab !== 'handoff') return
  const heading = content.querySelector('h2')
  if (heading) heading.textContent = handoffTitle()
}

// The index has stable row IDs, but a handoff is plain text. Locate words
// for manual review without inferring a file link, expiry or approval.
function reviewButton(match) {
  const action = button(match ? '定位交接原文' : '核对交接引用', () => {
    if (busy || retired || copying || !action.isConnected) return
    selectedTab = 'handoff'
    const inputs = render()
    const field = match && inputs[match.key]
    if (field && field.value === match.text) {
      field.focus()
      field.setSelectionRange(match.start, match.end)
      message('已选中首处相同文字。请核对引用，修改后再保存。')
    } else {
      Object.values(inputs).find(input => input.value.trim())?.focus()
      message('交接中的文档引用不会自动更新。请核对后手动修改并保存。')
    }
  })
  return action
}

function offerReferenceReview(prior) {
  const saved = snapshot.shared.index.find(entry => entry.id === prior.id)
  if (!saved || indexFields.every(([key]) => (saved[key] ?? '') === (prior[key] ?? ''))) return
  const reference = prior.reference
  if (typeof reference !== 'string' || !reference.trim()) return
  const draft = drafts.get(draftKey({ type: 'save-handoff' }))
  const match = referenceMatch(draft ?? snapshot.scene.handoff, reference)
  if (match) {
    message('索引已保存。本场景的' + (draft ? '交接草稿' : '交接') + '里也有与原文档位置相同的文字。')
    status.append(reviewButton(match))
  } else if (draft && saved.reference !== reference && referenceMatch(snapshot.scene.handoff, reference)) {
    // The saved text still matches. There is no matching selection in the open draft.
    message('索引已保存，交接草稿未保存。上次保存的交接里仍有与原位置相同的文字。')
  }
}

function referenceMatch(handoff, reference) {
  // A.md#L1 must not select part of A.md#L10 or a longer path.
  const boundary = char => !char || /[\s，。；：、！？“”‘’「」【】（）《》"'()[\]<>]/u.test(char)
  for (const [key] of handoffFields) {
    const text = handoff?.[key]
    if (typeof text !== 'string') continue
    for (let start = text.indexOf(reference); start >= 0; start = text.indexOf(reference, start + 1)) {
      const end = start + reference.length
      if (!boundary(text[start - 1]) || !boundary(text[end])) continue
      return { key, text, start, end }
    }
  }
}

function renderOverview() {
  const { scene, rules } = snapshot
  const present = value => typeof value === 'string' && value.trim()
  const handoff = panel(handoffTitle())
  const account = panel('全局规则')
  handoff.querySelector('h2').append(node('small', '仅当前场景'))
  account.querySelector('h2').append(node('small', '当前账号 · 跨场景'))
  if (scene.id === 'customers') handoff.append(node('p', customerHandoffHint))
  const fields = node('dl')
  for (const [key, label] of handoffFields) {
    const value = scene.handoff?.[key]
    if (present(value)) fields.append(node('dt', label), node('dd', value))
  }
  if (fields.childElementCount) {
    handoff.append(fields, node('p', handoffSourceHint))
    if (present(scene.handoffTitle) && scene.handoffTitle !== scene.title) {
      handoff.append(node('p', '保存时的场景名称 · ' + scene.handoffTitle))
    }
    const time = present(scene.updatedAt) && Date.parse(scene.updatedAt)
    handoff.append(node('p', Number.isFinite(time)
      ? '保存于 ' + new Date(time).toISOString().slice(0, 16).replace('T', ' ') + ' UTC'
      : '未记录保存时间'))
    if (snapshot.shared?.index?.length) handoff.append(actions(reviewButton()))
  } else {
    handoff.append(node('p', stale ? '上次读取时没有交接内容。' : '当前场景还没有交接内容。'))
  }
  account.append(present(rules) ? node('pre', rules) : node('p', '当前账号尚未设置全局规则。'))
  const overview = node('div')
  overview.className = 'memory-overview'
  overview.append(handoff, account, node('p', '共用助手的场景也分别保存交接。这里仅显示已保存的内容，无法确认助手是否读取。'))
  content.append(overview)
}

// Saved snapshots keep their original current heading. Relabel only the
// generated archive heading for display and copy, never a quoted user line.
function archiveMarkdown(entry) {
  const { markdown, title, handoff } = entry
  if (!handoff || typeof handoff !== 'object' || Array.isArray(handoff)
    || typeof title !== 'string' || typeof markdown !== 'string') return markdown
  const prefix = '# ' + title + ' · 场景私有记忆\n\n## §〇 '
  const heading = prefix + '当前交接'
  return markdown.startsWith(heading + '\n\n### 1) 上次交接\n')
    ? prefix + '交接归档' + markdown.slice(heading.length) : markdown
}

function renderHandoff() {
  const scene = snapshot.scene
  const draft = editor('save-handoff', handoffFields, scene.handoff)
  const history = (scene.archive ?? []).map(entry => {
    const markdown = archiveMarkdown(entry)
    const controls = [copy('复制归档 Markdown', markdown)]
    if (entry.handoff) controls.push(button('载入上方交接草稿', () => {
      if (!draft.load(entry.handoff)) return
      draft.form.scrollIntoView({ block: 'start' })
      message(drafts.has(draftKey({ type: 'save-handoff' }))
        ? '已从归档载入草稿。点击保存后才会替换当前交接。'
        : '归档与上次读取的交接内容相同，没有未保存的交接修改。')
    }))
    return trackSource(entry, detail([entry.title, entry.updatedAt].filter(Boolean).join(' · '),
      actions(...controls), node('pre', markdown)))
  })
  content.append(panel(handoffTitle(), draft.form, actions(
    copy('复制上次读取的交接 Markdown', scene.markdown, '已复制上次读取的交接，不含草稿。'))),
    panel('交接归档', ...(history.length ? history : [node('p', '暂无归档。')])))
  return draft.inputs
}

// Keep the summary available, but defer the form and listeners until first use.
// Reopen drafts immediately so switching tabs cannot hide an unsaved edit.
function editableDetail(title, command, build, reopen = false) {
  const container = detail(title)
  let mounted = false
  const mount = () => {
    if (!container.open || mounted) return
    container.append(...build())
    mounted = true
    container.removeEventListener('toggle', mount)
  }
  container.addEventListener('toggle', mount)
  if (reopen || drafts.has(draftKey(command))) {
    container.open = true
    mount()
  }
  return container
}

function reviewProject(project) {
  const review = project.review
  if (!review) return [node('small', '旧记录未标明归属。用当前账号直接保存新版后可提交建议，旧记录会保留。')]
  const source = snapshot
  const lines = values => projectFields.map(([key, name]) => name + '：' + (values[key] || '（空）')).join('\n')
  const notes = [node('p', (stale ? '上次读取版本 ' : '当前版本 ') + review.version + ' · 本项目归属账号标记 ' + review.account),
    node('small', '仅当前账号可提交和审核。采纳才会更新项目，交接内容不会自动更改。')]
  const decide = (item, decision) => {
    if (retired || busy || source !== snapshot) return
    if (stale) return message('')
    const approve = decision === 'approve'
    if (approve && drafts.has(draftKey({ type: 'save-project', id: project.id }))) {
      message('本项目仍有未提交的修改。请先保留草稿并核对当前版本。')
      return
    }
    if (!window.confirm((approve ? '采纳建议并更新项目？其他待审建议将过期。' : '驳回建议并保留原文？')
        + '\n' + project.title + ' · ' + project.id.slice(0, 8) + ' · 版本 ' + item.baseVersion)) return
    void save({ type: 'review-project', id: project.id, proposalId: item.id, decision })
  }
  const states = { pending: '待审核', approved: '已采纳', rejected: '已驳回', outdated: '已过期' }
  const past = []
  for (const item of [...review.proposals].reverse()) {
    const entry = detail(states[item.status] + ' · 基于版本 ' + item.baseVersion + ' · ' + item.submittedAt,
      node('p', '建议 ' + item.id.slice(0, 8) + ' · 提交账号 ' + item.submittedBy))
    trackSource(item, entry)
    if (item.status === 'pending') {
      const changed = projectFields.filter(([key]) => item.values[key] !== project[key])
      for (const [key, label] of changed) {
        entry.append(node('h3', label), node('pre', '原文：' + (project[key] || '（空）') +
          '\n建议：' + (item.values[key] || '（空）')))
      }
      if (item.values.evidence === project.evidence) entry.append(node('p', '依据：' + item.values.evidence))
      entry.append(actions(button('采纳并更新项目', () => decide(item, 'approve')),
        button('驳回建议', () => decide(item, 'reject'))))
      notes.push(entry)
    } else {
      entry.append(node('pre', lines(item.values)))
      entry.append(node('p', item.status === 'outdated' ? '依据版本已变更 · ' + item.outdatedAt
        : '审核账号 ' + item.decidedBy + ' · ' + item.decidedAt +
          (item.publishedVersion ? ' · 生效版本 ' + item.publishedVersion : ' · 未改动项目')))
      past.push(entry)
    }
  }
  for (const item of [...review.history].reverse()) {
    past.push(trackSource(item, detail((item.version ? '原版本 ' + item.version + ' · 账号 ' + item.account : '旧记录 · 归属未知') +
      ' · ' + (item.updatedAt || '时间未知'), node('pre', lines(item)))))
  }
  // The index has its own decision history. A decision on project text
  // never counts as confirmation that its index was shared.
  for (const item of [...(review.shares ?? [])].reverse()) {
    const state = item.status === 'approved' ? '已确认共享' : states[item.status] || '状态未知'
    const entry = detail('文档索引 · ' + state + ' · 基于版本 ' + item.baseVersion,
      node('p', '提交时间 ' + (stamp(item.submittedAt) || '未知')),
      node('pre', indexFields.map(([key, name]) => name + '：' + (item.values[key] || '（空）')).join('\n')),
      node('small', item.status === 'approved'
        ? '共享确认于 ' + (stamp(item.decidedAt) || '未知') + '。此处为审核时的字段，现有索引可能不同。'
        : '此条建议没有发布索引。'))
    past.push(trackSource(item, entry))
  }
  if (past.length) notes.push(detail('审核记录和旧版本', ...past))
  return notes
}

function renderProjects() {
  content.append(panel('新建项目记忆', editor('save-project', projectFields, undefined, 8192).form))
  const projects = snapshot.scene.projects.map(project => {
    const pending = project.review?.proposals.filter(item => item.status === 'pending').length
    const caption = [project.title, snapshot.scene.projectReviewEnabled && project.id.slice(0, 8),
      project.status, pending && pending + ' 条待审', project.updatedAt].filter(Boolean).join(' · ')
    return trackSource(project, editableDetail(caption, { type: 'save-project', id: project.id }, () => [
      ...(snapshot.scene.projectReviewEnabled ? reviewProject(project) : []),
      editor('save-project', projectFields, project, 8192, { id: project.id }).form,
      actions(copy('复制上次读取的项目 Markdown', project.markdown, '已复制上次读取的项目，不含草稿。')), node('pre', project.markdown),
    ], reviewedProject === project.id))
  })
  reviewedProject = undefined
  content.append(panel('项目记忆', ...(projects.length ? projects : [node('p', '暂无项目记忆。')])))
}

// The completion flag belongs to the shared task. Its reply requirement is unknown.
// Position labels distinguish repeated titles without exposing record IDs.
function completedTaskRecord(task, position, title) {
  title.id = 'shared-task-' + position
  const record = node('details')
  const summary = node('summary', '已完成 · 第 ' + position + ' 条记录')
  summary.setAttribute('aria-describedby', title.id)
  const stamp = node('small', '更新时间未知')
  const updated = typeof task.updatedAt === 'string' && Date.parse(task.updatedAt)
  if (Number.isFinite(updated) && new Date(updated).toISOString() === task.updatedAt) {
    const time = node('time', task.updatedAt.slice(0, 19).replace('T', ' ') + ' UTC')
    time.setAttribute('datetime', task.updatedAt)
    stamp.textContent = '更新于 '
    stamp.append(time)
  }
  record.append(summary, node('p', '这是当前账号的共享任务。这里未提供来源场景、当时的收件内容和回执要求。'), stamp)
  return record
}

function renderShared() {
  const { notices, tasks } = snapshot.shared
  content.append(panel('公告', editor('add-notice', [['text', '新增公告']]).form,
    ...notices.map(notice => {
      const row = node('div')
      row.className = 'entry'
      row.append(node('p', notice.text))
      if (notice.updatedAt) row.append(node('small', notice.updatedAt))
      return trackSource(notice, row)
    })))
  content.append(panel('任务', editor('add-task', [['text', '新增任务']]).form, ...tasks.map((task, index) => {
    const row = node('div')
    row.className = 'entry'
    const complete = Boolean(task.completed ?? task.completedAt)
    const title = node('p', task.text || '未记录任务内容')
    row.append(title, complete ? completedTaskRecord(task, index + 1, title)
      : button('标为完成', () => { void save({ type: 'complete-task', id: task.id }) }))
    return trackSource(task, row)
  })))
}

function renderIndex() {
  content.append(panel('新增文档条目', editor('save-index', indexFields).form))
  const locked = new Set(snapshot.readOnlyIndexIds ?? [])
  const labels = snapshot.shared.index.map(entry =>
    entry.status ? entry.title + ' · 手填状态「' + entry.status + '」' : entry.title)
  const counts = new Map()
  for (const label of labels) counts.set(label, (counts.get(label) ?? 0) + 1)
  const entries = snapshot.shared.index.map((entry, i) => {
    // Positions distinguish identical captions. Only the saved ID addresses an edit.
    const label = labels[i]
    const caption = counts.get(label) > 1 ? '第 ' + (i + 1) + ' 条（请核对位置） · ' + label : label
    if (locked.has(entry.id)) {
      return trackSource(entry, detail(caption + ' · 只读',
        node('small', '该索引经项目确认后共享。更改需由原项目归属方重新确认。'),
        node('pre', indexFields.map(([key, name]) => name + '：' + (entry[key] || '（空）')).join('\n'))))
    }
    return trackSource(entry, editableDetail(caption, { type: 'save-index', id: entry.id }, () => [
      editor('save-index', indexFields, entry, undefined, { id: entry.id }).form,
    ]))
  })
  content.append(panel('文档索引', node('small', '重新读取不会检查文件。文件变动后，请手动更新条目。'),
    ...(entries.length ? entries : [node('p', '暂无文档条目。')])))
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

// Use snapshot object identity, never a title, text match or a file path, to
// reach an editor. The weak index is rebuilt for every render.
function trackSource(record, row) {
  sourceRows.set(record, row)
  return row
}

function openMemorySource(source, entry) {
  if (source !== snapshot || retired || busy || copying) return
  selectedTab = entry.page
  reviewedProject = entry.project?.id
  const fields = render()
  let row = sourceRows.get(entry.row)
  if (!entry.row) row = fields?.previous ?? content.querySelector('input, textarea')
  if (!row) return message('无法定位这条记录，请重新核对来源。')
  for (let parent = row; parent && parent !== content; parent = parent.parentElement) {
    if (parent.tagName === 'DETAILS') parent.open = true
  }
  const target = row.tagName === 'DETAILS' ? row.firstElementChild : row
  if (!target.matches('input, textarea, summary')) target.tabIndex = -1
  target.focus({ preventScroll: true })
  row.scrollIntoView?.({ block: 'center' })
  message(drafts.size ? '已定位原记录。编辑区会保留尚未保存的草稿，请核对后再保存。' : '已定位原记录。')
}

function stamp(value) {
  const time = typeof value === 'string' && Date.parse(value)
  return Number.isFinite(time) ? new Date(time).toISOString().slice(0, 16).replace('T', ' ') + ' UTC' : ''
}

function sceneRecords({ scene }) {
  const entries = []
  if (scene.updatedAt || handoffFields.some(([key]) => scene.handoff?.[key]?.trim())) {
    entries.push({ kind: '交接', title: '当前交接', page: 'handoff', time: scene.updatedAt,
      origin: '本场景已保存的交接。没有助手已读或送达凭证。', values: scene.handoff, fields: handoffFields,
      revision: scene.handoffRevision,
      key: 'handoff', tone: 'cyan' })
  }
  for (const [i, row] of (scene.archive ?? []).entries()) {
    entries.push({ kind: '归档', title: '交接归档 ' + (i + 1), page: 'handoff', row, time: row.updatedAt,
      origin: '本场景的历史交接' + (row.sourceRevision ? ' · 原修订 ' + row.sourceRevision : ' · 原修订未知'),
      values: row.handoff || { markdown: archiveMarkdown(row) },
      fields: row.handoff ? handoffFields : [['markdown', '归档原文']],
      key: 'archive:' + (row.id ?? i), revision: row.sourceRevision, tone: 'purple' })
  }
  for (const [i, row] of (scene.projects ?? []).entries()) {
    const review = scene.projectReviewEnabled && row.review
    const version = review?.version ? '版本 ' + review.version : '旧记录 · 归属未知'
    entries.push({ kind: '项目', title: row.title, page: 'projects', row, project: row, time: row.updatedAt,
      origin: [version, row.status && '手填状态「' + row.status + '」', row.evidence && '原记录附有证据'].filter(Boolean).join(' · '),
      values: row, fields: projectFields, key: 'project:' + row.id, revision: review?.version, tone: 'blue', position: i + 1 })
  }
  return entries
}

function memoryNetwork(data) {
  // Hubs express storage scope only. They are not persons, permissions,
  // invitations or evidence of cross-scene delivery.
  const local = { title: data.scene.title, kind: '当前场景', tone: 'cyan', links: [], origin: '只列本场景已保存的记录。' }
  const shared = { title: '当前账号', kind: '账号共享', tone: 'purple', links: [], origin: '各场景共用，不能据此确认收件或执行。' }
  const records = []
  function connect(a, b, outward, inward, pending = false) {
    a.links.push({ to: b, label: outward, pending })
    b.links.push({ to: a, label: inward, pending })
  }
  function add(parent, entry, outgoing, incoming, pending) {
    entry.scope = parent === shared ? '账号共享' : '当前场景'
    entry.links = []
    records.push(entry)
    connect(parent, entry, outgoing, incoming, pending)
  }
  const publications = new Map()
  for (const entry of sceneRecords(data)) {
    add(local, entry, '保存了' + entry.kind, '归属场景')
    const review = data.scene.projectReviewEnabled && entry.project?.review
    if (!review) continue
    const decisions = { pending: '待审核', approved: '已采纳', rejected: '已驳回', outdated: '已过期' }
    for (const [i, row] of (review.proposals ?? []).entries()) {
      const pending = row.status === 'pending'
      const status = decisions[row.status] || '状态未知'
      const base = '基于版本 ' + row.baseVersion
      add(entry, { row, project: entry.row, page: 'projects', kind: pending ? '待审建议' : '审核记录',
        title: status + ' · 建议 ' + (i + 1), tone: pending ? 'gold' : row.status === 'approved' ? 'green' : 'pink',
        origin: [entry.title, base, status, row.publishedVersion && '生效版本 ' + row.publishedVersion].filter(Boolean).join(' · '),
        time: row.decidedAt || row.outdatedAt || row.submittedAt }, status + '的建议', '对应项目', pending)
    }
    for (const [i, row] of (review.history ?? []).entries()) {
      add(entry, { row, project: entry.row, page: 'projects', kind: '项目旧版', tone: 'purple',
        title: row.title || '历史记录 ' + (i + 1), time: row.updatedAt,
        origin: entry.title + ' · ' + (row.version ? '原版本 ' + row.version : '旧记录 · 归属未知') }, '保留旧版', '所属项目')
    }
    for (const [i, row] of (review.shares ?? []).entries()) {
      const pending = row.status === 'pending'
      const approved = row.status === 'approved'
      const state = approved ? '已确认共享' : decisions[row.status] || '状态未知'
      add(entry, { row, project: entry.row, page: 'projects', kind: '索引审核',
        title: state + ' · 索引建议 ' + (i + 1), tone: pending ? 'gold' : approved ? 'green' : 'purple',
        origin: entry.title + ' · 基于版本 ' + row.baseVersion + ' · ' + state +
          (approved ? '，请核对当前索引。' : '，此建议未发布。'),
        time: row.decidedAt || row.outdatedAt || row.submittedAt }, '索引建议 · ' + state, '依据项目', pending)
    }
    // Only the latest independently approved publication can identify the
    // index. A project edit, proposal, title or matching words cannot.
    const share = review.shares?.findLast(item => item.status === 'approved')
    if (share?.indexId && Number.isSafeInteger(share.decidedRevision) &&
        review.currentIndexRevision === share.decidedRevision) {
      publications.set(share.indexId, publications.has(share.indexId) ? null : { entry, share })
    }
  }
  if (data.rules?.trim()) {
    add(shared, { title: '全局规则', kind: '规则', page: 'rules', tone: 'gold',
      origin: '当前账号保存的规则，无法确认每次对话是否读取。' }, '保存规则', '适用账号')
  }
  const indexRows = data.shared?.index ?? []
  const locked = new Set(data.readOnlyIndexIds ?? [])
  const indexCounts = new Map()
  for (const row of indexRows) indexCounts.set(row.id, (indexCounts.get(row.id) || 0) + 1)
  for (const [i, row] of indexRows.entries()) {
    const doc = { row, page: 'index', kind: '文档', tone: 'green', title: row.title, position: i + 1,
      time: row.updatedAt, origin: (locked.has(row.id) ? '项目确认共享 · 只读' : '文档索引') + ' · ' +
        (row.status ? '手填状态「' + row.status + '」' : '未填状态') + ' · 未检查文件' }
    add(shared, doc, '收录索引', '所属索引范围')
    const publication = publications.get(row.id)
    if (!publication || indexCounts.get(row.id) !== 1) continue
    const { entry, share } = publication
    if (share.decidedAt && row.updatedAt === share.decidedAt &&
        indexFields.every(([key]) => typeof row[key] === 'string' && row[key] === share.values?.[key])) {
      const label = '版本 ' + share.baseVersion + ' 已确认共享索引 · 修订 ' + share.decidedRevision
      connect(entry, doc, label, '来自项目 · ' + label)
    }
  }
  for (const [key, kind, tone] of [['notices', '公告', 'blue'], ['tasks', '任务', 'pink']]) {
    for (const [i, row] of (data.shared?.[key] ?? []).entries()) {
      const done = Boolean(row.completed ?? row.completedAt)
      // The graph labels a record. Leave the rest of the message, including
      // all subsequent lines, in its explicitly opened original.
      const title = Array.from(row.text?.trim().split('\n', 1)[0] || kind + ' ' + (i + 1))
      add(shared, { row, kind, page: 'shared', title: title.slice(0, 64).join('') + (title.length > 64 ? '…' : ''), tone, position: i + 1,
        time: row.updatedAt, origin: key === 'tasks' ? (done ? '标记已完成' : '尚未完成') + ' · 无回执信息'
          : '当前账号共享公告 · 无送达信息' }, '保存了' + kind, '共享范围')
    }
  }
  return { records, hubs: [local, shared].filter(hub => hub.links.length) }
}

// Space at most eight direct neighbours around the selected record. Page
// the rest; drawing thousands of unreadable labels would hide real records.
function memoryOrbit(svg, choose) {
  const ns = 'http://www.w3.org/2000/svg'
  function shape(name, attrs, text) {
    const item = document.createElementNS(ns, name)
    for (const [key, value] of Object.entries(attrs)) item.setAttribute(key, value)
    if (text !== undefined) item.textContent = text
    return item
  }
  let width, height, scale = 1, x = 0, y = 0, drag, active, links
  const zoom = node('output')
  zoom.setAttribute('aria-label', '当前缩放')
  function view() {
    x = Math.max(-width * scale / 2, Math.min(x, width * scale / 2))
    y = Math.max(-height * scale / 2, Math.min(y, height * scale / 2))
    svg.setAttribute('viewBox', [-(width / 2 + x) / scale, -(height / 2 + y) / scale, width / scale, height / scale].join(' '))
    zoom.textContent = Math.round(scale * 100) + '%'
  }
  function reset() {
    scale = 1
    x = y = 0
    view()
  }
  function magnify(factor, cx = 0, cy = 0) {
    const next = Math.max(.7, Math.min(3, scale * factor))
    x = cx - (cx - x) * next / scale
    y = cy - (cy - y) * next / scale
    scale = next
    view()
  }
  function tool(label, title, fn) {
    const ctl = button(label, fn)
    ctl.setAttribute('aria-label', title)
    ctl.title = title
    return ctl
  }
  const tools = actions(tool('−', '缩小', () => magnify(.8)), zoom, tool('＋', '放大', () => magnify(1.25)),
    tool('复位', '恢复图谱位置与缩放', reset))
  tools.className = 'orbit-tools'
  svg.addEventListener('wheel', event => {
    if (!svg.contains(document.activeElement) && !event.ctrlKey && !event.metaKey) return
    event.preventDefault()
    const box = svg.getBoundingClientRect()
    magnify(event.deltaY < 0 ? 1.12 : 1 / 1.12, event.clientX - box.left - width / 2, event.clientY - box.top - height / 2)
  }, { passive: false })
  svg.addEventListener('pointerdown', event => {
    if (event.button !== 0 || event.target.closest('[role="button"]')) return
    drag = { id: event.pointerId, x: event.clientX - x, y: event.clientY - y }
    svg.focus({ preventScroll: true })
    svg.setPointerCapture(event.pointerId)
  })
  svg.addEventListener('pointermove', event => {
    if (drag?.id !== event.pointerId) return
    x = event.clientX - drag.x
    y = event.clientY - drag.y
    view()
  })
  for (const name of ['pointerup', 'pointercancel', 'lostpointercapture']) {
    svg.addEventListener(name, () => { drag = undefined })
  }
  svg.addEventListener('keydown', event => {
    if (event.ctrlKey || event.altKey || event.metaKey) return
    const moves = { ArrowLeft: [-32, 0], ArrowRight: [32, 0], ArrowUp: [0, -32], ArrowDown: [0, 32] }
    const move = moves[event.key]
    if (move) {
      x += move[0]
      y += move[1]
      view()
    } else if (event.key === 'Home' || event.key === '0') reset()
    else if (['+', '=', '-'].includes(event.key)) magnify(event.key === '-' ? .8 : 1.25)
    else return
    event.preventDefault()
  })
  function draw() {
    if (!active) return
    width = Math.max(300, svg.clientWidth || 480)
    height = Math.max(244, svg.clientHeight || 380)
    const w = Math.min(172, Math.floor((width - 42) / 3))
    const dx = (width - w) / 2 - 10
    const dy = (height - 54) / 2 - 12
    const slots = [[0, -dy], [dx, 0], [0, dy], [-dx, 0],
      [dx * .93, -dy * .82], [dx * .93, dy * .82], [-dx * .93, dy * .82], [-dx * .93, -dy * .82]]
    const orders = [[], [1], [3, 1], [0, 5, 6], [0, 1, 2, 3], [0, 1, 5, 6, 3],
      [7, 4, 1, 5, 6, 3], [7, 0, 4, 1, 5, 6, 3], [7, 0, 4, 1, 5, 2, 6, 3]]
    const points = orders[links.length].map(index => slots[index])
    const group = shape('g', { class: 'orbit-plane' })
    for (const [i, link] of links.entries()) {
      const [toX, toY] = points[i]
      const edge = shape('path', { class: 'orbit-edge' + (link.pending ? ' pending' : ''), 'data-tone': link.to.tone,
        d: 'M0 0 Q' + (toX / 2 - toY * .13) + ' ' + (toY / 2 + toX * .09) + ' ' + toX + ' ' + toY })
      edge.append(shape('title', {}, link.label))
      group.append(edge)
    }
    function vertex(item, link, [vx, vy]) {
      const caption = [link?.label, item.kind, item.title].filter(Boolean).join(' · ')
      const g = shape('g', { class: 'orbit-vertex' + (link ? '' : ' selected'), 'data-tone': item.tone,
        transform: 'translate(' + vx + ' ' + vy + ')', role: link ? 'button' : 'img', 'aria-label': caption })
      if (link) {
        g.setAttribute('tabindex', '0')
        g.addEventListener('click', () => choose(item, true))
        g.addEventListener('keydown', event => {
          if (event.key !== 'Enter' && event.key !== ' ') return
          event.preventDefault()
          choose(item, true)
        })
      }
      const glyphs = Array.from(item.title.trim().replace(/\s+/gu, ' '))
      const length = Math.max(3, Math.floor((w - 14) / 13))
      const short = glyphs.length > length ? glyphs.slice(0, length - 1).join('') + '…' : glyphs.join('')
      g.append(shape('title', {}, caption),
        shape('rect', { x: -w / 2, y: -25, width: w, height: 50, rx: 12 }),
        shape('circle', { cx: -w / 2 + 12, cy: -10, r: 3 }),
        shape('text', { x: 3, y: -6, class: 'orbit-kind' }, item.kind),
        shape('text', { x: 0, y: 13 }, short))
      group.append(g)
    }
    for (const [i, link] of links.entries()) vertex(link.to, link, points[i])
    vertex(active, null, [0, 0])
    svg.replaceChildren(group)
    reset()
  }
  const observer = typeof ResizeObserver === 'function' && new ResizeObserver(() => {
    if (svg.clientWidth && (width !== Math.max(300, svg.clientWidth) || height !== Math.max(244, svg.clientHeight))) draw()
  })
  if (observer) observer.observe(svg)
  return {
    tools, stop: () => { if (observer) observer.disconnect() },
    update(item, connections) {
      active = item
      links = connections
      draw()
    },
  }
}

function renderGraph() {
  const source = snapshot
  const { records, hubs } = memoryNetwork(source)
  if (!records.length) {
    const empty = panel('还没有已保存的记忆', node('p', '可以先记录当前场景的进展，或建立项目记忆。保存后才能看到关联。'),
      actions(button('写场景交接', () => openMemorySource(source, { page: 'handoff' })),
        button('新建项目记忆', () => openMemorySource(source, { page: 'projects' }))))
    empty.className = 'memory-empty'
    content.append(empty)
    return
  }

  const container = node('div')
  container.className = 'memory-network'
  const scope = node('div')
  scope.className = 'orbit-scopes'
  scope.setAttribute('role', 'group')
  scope.setAttribute('aria-label', '清除筛选并转到记忆范围')
  const search = node('input')
  search.type = 'search'
  search.placeholder = '查标题、类型或状态'
  search.setAttribute('aria-label', '查找已保存的记忆')
  search.autocomplete = 'off'
  const type = node('select')
  type.setAttribute('aria-label', '按记忆类型筛选')
  for (const kind of ['', ...new Set(records.map(item => item.kind))]) {
    const option = node('option', kind || '全部类型')
    option.value = kind
    type.append(option)
  }
  const matches = node('div')
  matches.className = 'orbit-matches'
  const toolbar = node('div')
  toolbar.className = 'orbit-filter'
  toolbar.append(scope, search, type)
  const stage = node('div')
  stage.className = 'orbit-stage'
  const graph = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  graph.setAttribute('role', 'group')
  graph.setAttribute('aria-label', '记忆关系图，方向键平移，加减键缩放，Home 复位。按 Tab 选择邻居，回车展开。')
  graph.setAttribute('tabindex', '0')
  const sidebar = node('aside')
  sidebar.className = 'orbit-inspector'
  sidebar.setAttribute('aria-label', '所选记忆的来源和关联')
  const all = [...hubs, ...records]
  let current = hubs[0], page = 0, found = [], matchIndex = 0
  const prior = graphVisit
  const count = node('span')
  count.setAttribute('role', 'status')
  const board = node('div')
  board.className = 'orbit-layout'
  const orbit = memoryOrbit(graph, choose)
  disposeMap = orbit.stop
  const mapHeader = node('div')
  mapHeader.className = 'orbit-title'
  mapHeader.append(node('strong', '关系图'), count, orbit.tools)
  const help = node('small', '选择节点查看来源。拖动空白处平移，聚焦后滚轮缩放。虚线表示待审，实线表示已存关系。')
  help.className = 'orbit-caption'
  stage.append(mapHeader, graph, help)
  board.append(stage, sidebar)
  container.append(toolbar, matches, board)
  content.append(container)

  const scopeButtons = hubs.map(hub => {
    const ctl = button(hub.kind + ' ' + hub.links.length, () => {
      search.value = type.value = ''
      query()
      choose(hub)
    })
    ctl.title = '返回' + hub.kind + '，清除筛选。数字为该范围下的直接关联数。'
    scope.append(ctl)
    return ctl
  })
  function choose(item, focus = false) {
    if (!item || source !== snapshot || retired || busy || !container.isConnected) return
    current = item
    page = 0
    display()
    if (focus) graph.focus({ preventScroll: true })
  }
  function display() {
    // Only positions in the current immutable snapshot survive a tab change.
    // Discard these on reload, successful writes and owner/scene retirement.
    graphVisit = { index: all.indexOf(current), page, query: search.value, type: type.value, matchIndex }
    const edgeCount = current.links.length
    const links = current.links.slice(page * 8, page * 8 + 8)
    const pages = Math.ceil(edgeCount / 8)
    count.textContent = '共 ' + records.length + ' 条 · 直连 ' + edgeCount
    scopeButtons.forEach((ctl, i) => ctl.setAttribute('aria-pressed', String(hubs[i] === current)))
    sidebar.replaceChildren()
    const meta = node('small', [current.scope, current.kind, current.position && '第 ' + current.position + ' 条'].filter(Boolean).join(' · '))
    meta.className = 'orbit-meta'
    meta.dataset.tone = current.tone
    const title = node('h2', current.title)
    title.tabIndex = -1
    const origin = node('p', current.origin)
    sidebar.append(meta, title, origin)
    if (stamp(current.time)) sidebar.append(node('small', '记录于 ' + stamp(current.time)))
    if (current.revision) sidebar.append(node('small', current.kind === '项目'
      ? '项目版本 ' + current.revision : '来源修订 ' + current.revision))
    if (current.page) {
      const item = current
      const open = button(current.kind === '待审建议' ? '查看原文并审核' : '打开原记录', () => {
        if (open.isConnected && item === current) openMemorySource(source, item)
      })
      open.className = 'memory-primary'
      sidebar.append(open)
    }
    const header = node('div')
    header.className = 'orbit-related'
    header.append(node('strong', '直接关联'))
    if (pages > 1) {
      const prev = button('上页', () => changePage(-1))
      const next = button('下页', () => changePage(1))
      prev.disabled = !page
      next.disabled = page + 1 >= pages
      header.append(prev, node('small', (page + 1) + ' / ' + pages), next)
    }
    sidebar.append(header)
    for (const { to, label } of links) {
      const link = button('', () => {
        choose(to)
        sidebar.querySelector('h2')?.focus()
      })
      link.className = 'orbit-neighbor'
      link.dataset.tone = to.tone
      link.append(node('small', label + (to.position ? ' · 第 ' + to.position + ' 条' : '')), node('span', to.title))
      sidebar.append(link)
    }
    sidebar.scrollTop = 0
    orbit.update(current, links)
    function changePage(by) {
      page += by
      display()
      sidebar.querySelector('.orbit-related button:not(:disabled)')?.focus()
    }
  }
  const resultCount = node('span')
  resultCount.setAttribute('role', 'status')
  const resultLabel = button('', () => choose(found[matchIndex], true))
  const prev = button('上一条', () => jump(-1))
  const next = button('下一条', () => jump(1))
  const clear = button('清除', () => {
    search.value = type.value = ''
    query()
    choose(hubs[0])
    search.focus()
  })
  matches.append(resultCount, resultLabel, prev, next, clear)
  function jump(by) {
    matchIndex = found.length ? (matchIndex + by + found.length) % found.length : 0
    const item = found[matchIndex]
    resultLabel.hidden = !item
    resultCount.textContent = item ? (matchIndex + 1) + ' / ' + found.length : '未找到符合条件的记录'
    resultLabel.textContent = item ? item.kind + ' · ' + item.title : ''
    prev.hidden = next.hidden = found.length < 2
    board.hidden = !item
    if (item) choose(item)
    else graphVisit = { query: search.value, type: type.value, matchIndex: 0 }
  }
  function query() {
    const key = search.value.trim().toLowerCase()
    matches.hidden = !key && !type.value
    board.hidden = false
    if (matches.hidden) {
      found = []
      matchIndex = 0
      if (graphVisit) Object.assign(graphVisit, { query: '', type: '', matchIndex: 0 })
      return
    }
    found = records.filter(row => (!type.value || row.kind === type.value)
      && [row.title, row.kind, row.origin].some(field => field.toLowerCase().includes(key)))
    matchIndex = 0
    jump(0)
  }
  search.addEventListener('input', query)
  type.addEventListener('change', query)
  search.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.isComposing && found.length && !matches.hidden) jump(event.shiftKey ? -1 : 1)
  })
  if (prior) {
    search.value = prior.query
    type.value = prior.type
  }
  query()
  if (prior && !matches.hidden && found.length) jump(prior.matchIndex)
  if (prior && all[prior.index]) {
    current = all[prior.index]
    page = prior.page
  }
  if (board.hidden) return
  display()
}

// A retrospective remains in the existing in-window draft set until the
// owner explicitly moves it to the ordinary new-project editor. Nothing here
// invokes update, publishes an index entry, or reuses another scene's notes.
function renderRetrospective() {
  const source = snapshot
  const key = draftKey({ type: 'scene-retrospective' })
  const projectKey = draftKey({ type: 'save-project' })
  const prior = drafts.get(key)
  const selected = [...(prior?.selected ?? [])]
  const records = sceneRecords(source).filter(item => item.fields.some(([field]) => item.values?.[field]?.trim()))
  const byKey = new Map(records.map(item => [item.key, item]))
  const view = node('div')
  view.className = 'retro'
  const evidence = panel('选取依据', node('p', '仅取当前场景已保存的交接、归档和项目字段。核对原文后逐条加入。'))
  const listing = node('div')
  listing.className = 'retro-list'
  const editor = panel('复盘草稿', node('p', '先写下自己的判断。转入项目后仍是草稿，核对后点保存才会写入本场景。'))
  view.append(evidence, editor)
  content.append(view)
  const fields = {}
  for (const [name, label] of [['title', '复盘标题'], ['finding', '发现与判断'], ['lesson', '可复用经验'], ['next', '下一步']]) {
    const field = node('label', label)
    const input = node(name === 'title' ? 'input' : 'textarea')
    input.autocomplete = 'off'
    if (name !== 'title') input.rows = 3
    input.value = prior?.[name] ?? ''
    input.addEventListener('input', remember)
    fields[name] = input
    field.append(input)
    editor.append(field)
  }
  const active = () => !retired && !busy && snapshot === source && view.isConnected
  const values = () => Object.fromEntries(Object.entries(fields).map(([name, field]) => [name, field.value]))
  const isCurrent = quote => {
    const record = byKey.get(quote.key)
    return record && record.time === quote.time && record.revision === quote.revision && record.values?.[quote.field] === quote.text
      && record.title === quote.title
  }
  function remember() {
    if (!active()) return
    const notes = values()
    if (selected.length || Object.values(notes).some(Boolean)) drafts.set(key, { ...notes, selected: [...selected] })
    else drafts.delete(key)
    draftChanged()
    showScene()
    message('')
  }
  function excerpts() {
    return selected.map(item => item.citation + (isCurrent(item) ? '' : '（来源已变，请重新核对）') + '\n'
      + item.text.replace(/^/gm, '> ')).join('\n\n')
  }
  function showSelection() {
    listing.replaceChildren(node('h3', '已选依据 · ' + selected.length))
    selected.forEach((item, i) => {
      const row = detail(item.citation, node('pre', item.text))
      if (!isCurrent(item)) {
        row.open = true
        row.append(node('p', '来源已变，请移除并重新选取。原摘录仍可复制。'))
      }
      const remove = button('移除依据', () => {
        if (!active()) return
        selected.splice(i, 1)
        remember()
        showSelection()
        listing.querySelector('h3').focus()
      })
      const controls = actions(remove)
      if (byKey.has(item.key)) controls.append(button('核对原记录', () => openMemorySource(source, byKey.get(item.key))))
      row.append(controls)
      listing.append(row)
    })
    listing.querySelector('h3').tabIndex = -1
  }
  if (records.length) {
    const picker = node('select')
    picker.setAttribute('aria-label', '选择复盘来源')
    const part = node('select')
    part.setAttribute('aria-label', '选择原文字段')
    const preview = node('pre')
    preview.className = 'retro-excerpt'
    for (const [i, item] of records.entries()) {
      const label = [item.kind, item.position && '第 ' + item.position + ' 条', item.title, stamp(item.time)].filter(Boolean).join(' · ')
      const option = node('option', label)
      option.value = String(i)
      picker.append(option)
    }
    const picked = () => records[Number(picker.value)]
    const showText = () => { preview.textContent = picked().values[part.value] }
    const showFields = () => {
      part.replaceChildren()
      for (const [field, label] of picked().fields) {
        if (!picked().values[field]?.trim()) continue
        const option = node('option', label)
        option.value = field
        part.append(option)
      }
      showText()
    }
    picker.addEventListener('change', showFields)
    part.addEventListener('change', showText)
    showFields()
    const add = button('加入依据', () => {
      if (!active()) return
      const item = picked()
      const field = part.value
      if (selected.some(q => q.key === item.key && q.field === field)) return message('已选过该字段。如原文有变化，请先移除旧摘录。')
      const label = part.selectedOptions[0].textContent
      const citation = [item.kind, item.position && '第 ' + item.position + ' 条', item.title,
        item.project?.review?.version && '版本 ' + item.project.review.version,
        stamp(item.time) || '时间未知', label].filter(Boolean).join(' · ')
      selected.push({ key: item.key, title: item.title, time: item.time, revision: item.revision, field, citation, text: item.values[field] })
      remember()
      showSelection()
      message('已加入原文，仅保留在当前复盘草稿。')
    })
    evidence.append(picker, part, preview, actions(add, button('打开原记录', () => openMemorySource(source, picked()))))
  } else {
    evidence.append(node('p', '这里还没有可选的已保存字段。可先写复盘笔记，或到场景交接、项目记忆保存原始依据。'))
  }
  evidence.append(listing)
  showSelection()
  const transfer = button('转为项目草稿', () => {
    if (!active() || copying) return
    if (stale) return message('')
    if (drafts.has(projectKey)) return message('已有未保存的新建项目草稿。请先核对并处理该草稿，再转入复盘。')
    if (!selected.length || !selected.every(isCurrent)) return message('请先选取至少一条有效依据，并重新核对已变更的来源。')
    const notes = values()
    for (const [name, value] of Object.entries(notes)) {
      if (!value.trim()) {
        fields[name].focus()
        return message('请填写标题、发现、可复用经验和下一步后再转入项目。')
      }
    }
    const project = {
      title: notes.title, status: '', summary: '复盘发现\n' + notes.finding + '\n\n可复用经验\n' + notes.lesson,
      evidence: excerpts(), next: notes.next, risks: '', artifacts: '',
    }
    // Include headings and quoting exactly as the existing store formats a
    // project. Reject here while the retrospective remains fully editable.
    const body = ['# ' + project.title.trim(), ...['状态', '摘要', '依据', '下一步', '风险', '产物'].map((name, i) => {
      const value = project[projectFields[i + 1][0]].trim() || '（无）'
      return '## ' + name + '\n' + value.replace(/^/gm, '> ')
    })].join('\n\n')
    if (new TextEncoder().encode(project.title.trim()).length > 256 || new TextEncoder().encode(body).length > 8192) {
      return message('摘录或笔记过长。请精简内容，或先复制复盘草稿。标题上限 256 字节，含格式的项目上限 8 KB。')
    }
    drafts.set(projectKey, project)
    drafts.delete(key)
    draftChanged()
    openMemorySource(source, { page: 'projects' })
    message('已转入新建项目草稿，请核对原文及项目范围。点击保存才会写入本场景。')
  })
  transfer.className = 'memory-primary'
  const copyNotes = copy('复制复盘草稿', () => {
    const notes = values()
    return ['# ' + notes.title, '## 依据\n' + excerpts(), '## 发现与判断\n' + notes.finding,
      '## 可复用经验\n' + notes.lesson, '## 下一步\n' + notes.next].join('\n\n')
  }, '复盘草稿已复制，未保存。')
  const clear = button('放弃复盘草稿', () => {
    if (!active() || !drafts.has(key) || !window.confirm('放弃本次复盘的已选依据和未保存笔记？原记录不会改变。')) return
    drafts.delete(key)
    draftChanged()
    render()
    message('已放弃复盘草稿。')
  })
  editor.append(actions(transfer, copyNotes, clear))
}

const pages = {
  overview: ['记忆概览', renderOverview],
  graph: ['记忆神经元', renderGraph],
  retrospective: ['场景复盘', renderRetrospective],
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
  disposeMap?.()
  disposeMap = undefined
  sourceRows = new WeakMap()
  showScene()
  tabs.replaceChildren()
  for (const [id, [label]] of Object.entries(pages)) {
    const control = button(label, () => {
      if (selectedTab === id) return
      selectedTab = id
      render()
      tabs.querySelector?.('[aria-current]')?.focus?.()
      message('')
    })
    if (id === selectedTab) control.setAttribute('aria-current', 'true')
    if (id === 'graph' || id === 'retrospective') control.setAttribute('data-view', id)
    tabs.append(control)
  }
  content.replaceChildren()
  content.className = 'memory-' + selectedTab + '-page'
  content.scrollTop = 0
  return pages[selectedTab][1]()
}

reload.addEventListener('click', () => {
  if (copying || busy || retired) return
  if (drafts.size && !window.confirm('重新读取会放弃此窗口中所有未保存的草稿。确定继续？')) return
  void request(bridge.read, '已读取最新记忆。')
})
void request(bridge.read, '')
