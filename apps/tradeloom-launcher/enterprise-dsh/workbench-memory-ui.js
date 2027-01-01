const bridge = window.workbenchMemory
const content = document.querySelector('#content')
const status = document.querySelector('#status')
const reload = document.querySelector('#reload')
const tabs = document.querySelector('#tabs')
let snapshot
let selectedTab = 'overview'
let reviewedProject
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
  document.querySelector('#scene').textContent = (shared
    ? '当前账号 · 各场景共用'
    : '当前账号 · 当前场景「' + snapshot.scene.title + '」')
    + (drafts.size ? ' · ' + drafts.size + ' 份草稿未保存，关闭窗口后丢失' : '')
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
    return detail([entry.title, entry.updatedAt].filter(Boolean).join(' · '),
      actions(...controls), node('pre', markdown))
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
    past.push(detail((item.version ? '原版本 ' + item.version + ' · 账号 ' + item.account : '旧记录 · 归属未知') +
      ' · ' + (item.updatedAt || '时间未知'), node('pre', lines(item))))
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
    return editableDetail(caption, { type: 'save-project', id: project.id }, () => [
      ...(snapshot.scene.projectReviewEnabled ? reviewProject(project) : []),
      editor('save-project', projectFields, project, 8192, { id: project.id }).form,
      actions(copy('复制上次读取的项目 Markdown', project.markdown, '已复制上次读取的项目，不含草稿。')), node('pre', project.markdown),
    ], reviewedProject === project.id)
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
      return row
    })))
  content.append(panel('任务', editor('add-task', [['text', '新增任务']]).form, ...tasks.map((task, index) => {
    const row = node('div')
    row.className = 'entry'
    const complete = Boolean(task.completed ?? task.completedAt)
    const title = node('p', task.text || '未记录任务内容')
    row.append(title, complete ? completedTaskRecord(task, index + 1, title)
      : button('标为完成', () => { void save({ type: 'complete-task', id: task.id }) }))
    return row
  })))
}

function renderIndex() {
  content.append(panel('新增文档条目', editor('save-index', indexFields).form))
  const labels = snapshot.shared.index.map(entry =>
    entry.status ? entry.title + ' · 手填状态「' + entry.status + '」' : entry.title)
  const counts = new Map()
  for (const label of labels) counts.set(label, (counts.get(label) ?? 0) + 1)
  const entries = snapshot.shared.index.map((entry, i) => {
    // Positions distinguish identical captions. Only the saved ID addresses an edit.
    const label = labels[i]
    const caption = counts.get(label) > 1 ? '第 ' + (i + 1) + ' 条（请核对位置） · ' + label : label
    return editableDetail(caption, { type: 'save-index', id: entry.id }, () => [
      editor('save-index', indexFields, entry, undefined, { id: entry.id }).form,
    ])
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

const pages = {
  overview: ['记忆概览', renderOverview],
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
  showScene()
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
  return pages[selectedTab][1]()
}

reload.addEventListener('click', () => {
  if (copying || busy || retired) return
  if (drafts.size && !window.confirm('重新读取会放弃此窗口中所有未保存的草稿。确定继续？')) return
  void request(bridge.read, '已读取最新记忆。')
})
void request(bridge.read, '')
