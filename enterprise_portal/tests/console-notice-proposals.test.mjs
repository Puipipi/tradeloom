import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

const script = readFileSync(new URL('../static/enterprise_portal/console.js', import.meta.url), 'utf8')
const tick = () => new Promise(resolve => setImmediate(resolve))
const first = { revision: 1, text: '合成原公告' }
const next = { revision: 2, text: '合成并行更新' }

function node() {
  const handlers = {}
  return {
    hidden: false, disabled: false, value: '', textContent: '',
    addEventListener(name, fn) { handlers[name] = fn },
    dispatch(name) { if (!this.disabled) return handlers[name]({ preventDefault() {} }) },
    scrollIntoView() {}, append() {}, replaceChildren() {}, focus() {},
  }
}

async function fixture() {
  const ids = ('website website-form notice-text clear-notice refresh-notice notice-meta website-notice ' +
    'previous-notice previous-notice-text withdraw-proposal withdraw-text withdraw-revision cancel-withdraw-proposal ' +
    'notice-feedback message-form assistant-message assistant-chat').split(' ')
  const nodes = Object.fromEntries(ids.map(id => [id, node()]))
  const form = nodes['website-form'], input = nodes['notice-text'], message = nodes['message-form']
  const pending = nodes['withdraw-proposal'], cancel = nodes['cancel-withdraw-proposal'], clear = nodes['clear-notice']
  const send = node(), writes = [], prompts = []
  const state = { notice: first, accept: true }
  pending.hidden = true
  form.elements = { text: input }
  form.querySelector = () => ({ value: 'synthetic' })
  form.querySelectorAll = () => [clear, node()] // The proposal cancel button sits outside this form.
  message.elements = { message: nodes['assistant-message'], consent: { checked: false } }
  message.dataset = { canDraft: 'true' }
  message.querySelector = () => send
  runInNewContext(script, {
    document: { getElementById: id => nodes[id] ?? null, createElement: node },
    window: { confirm(text) { prompts.push(text); return state.accept } },
    async fetch(url, options) {
      if (url.endsWith('/assistant/')) {
        const { message } = JSON.parse(options.body)
        const proposal = message === '撤下公告'
          ? { action: 'prepare_website_notice_withdrawal', notice: state.notice }
          : { action: 'prepare_website_notice', notice: state.notice, text: message.slice(5) }
        if (state.delay) await state.delay
        if (message === '撤下公告' && !proposal.notice.text) {
          return Response.json({ effect: 'read', result: {}, proposal: null, notice: proposal.notice })
        }
        return Response.json({ effect: 'proposal', result: {}, proposal })
      }
      assert.equal(url, '/api/enterprise/operations/website/')
      if (!options.body) return Response.json({ notice: state.notice, can_write: true })
      writes.push(JSON.parse(options.body))
      return new Promise(resolve => { state.reply = (status, notice) => {
        state.notice = notice
        resolve(Response.json({ notice, can_write: true }, { status }))
      } })
    },
  })
  await tick()
  assert.equal(input.value, first.text)
  return { state, nodes, form, input, pending, cancel, clear, writes, prompts,
    ask(text) { message.elements.message.value = text; return message.dispatch('submit') } }
}

test('rejecting replacement, publication or withdrawal leaves the edit local', async () => {
  const f = await fixture()
  await f.ask('替换公告 草稿一')
  f.state.accept = false
  await f.ask('替换公告 草稿二')
  assert.equal(f.input.value, '草稿一')
  f.form.dispatch('submit')
  await f.ask('撤下公告')
  f.clear.dispatch('click')
  assert.equal(f.pending.hidden, false)
  f.cancel.dispatch('click')
  assert.equal(f.pending.hidden, true)
  assert.equal(f.input.value, '草稿一')
  assert.equal(f.prompts.length, 3)
  assert.deepEqual(f.writes, [])
})

test('an approved withdrawal cannot be reported cancelled during the pending write', async () => {
  const f = await fixture()
  await f.ask('撤下公告')
  const done = f.clear.dispatch('click')
  f.cancel.dispatch('click')
  assert.deepEqual(f.writes, [{ text: '', revision: 1 }])
  assert.doesNotMatch(f.nodes['notice-feedback'].textContent, /已取消/)
  assert.equal(f.cancel.disabled, true)
  f.state.reply(200, { text: '', revision: 2 })
  await done
  assert.equal(f.cancel.disabled, false)
  assert.equal(f.pending.hidden, true)
  assert.match(f.nodes['notice-feedback'].textContent, /公告已撤下/)
})

test('a late conflict cannot retarget a withdrawal superseded by an assistant edit', async () => {
  const f = await fixture()
  await f.ask('撤下公告')
  const done = f.clear.dispatch('click')
  f.state.notice = next
  await f.ask('替换公告 待核对')
  assert.equal(f.pending.hidden, true)
  f.state.reply(409, next)
  await done
  assert.equal(f.input.value, '待核对')
  assert.equal(f.nodes['website-notice'].textContent, next.text)
  assert.equal(f.pending.hidden, true)
  assert.equal(f.clear.textContent, '撤下公告')
  assert.deepEqual(f.writes, [{ text: '', revision: 1 }])
  f.form.dispatch('submit')
  assert.match(f.prompts.at(-1), /待核对/)
  assert.deepEqual(f.writes[1], { text: '待核对', revision: 2 })
  f.state.reply(200, { text: '待核对', revision: 3 })
  await tick()
})

for (const message of ['撤下公告', '替换公告 上一版草稿']) {
  test('a late response for an empty notice preserves newer published text: ' + message, async () => {
    const f = await fixture()
    let release
    f.state.notice = { revision: 2, text: '' }
    f.state.delay = new Promise(resolve => { release = resolve })
    const reply = f.ask(message)
    f.state.notice = { ...next, revision: 3 }
    await f.nodes['refresh-notice'].dispatch('click')
    release()
    await reply
    assert.equal(f.nodes['website-notice'].textContent, next.text)
    assert.equal(f.input.value, next.text)
    assert.match(f.nodes['notice-feedback'].textContent, /已更新/)
    assert.deepEqual(f.writes, [])
  })
}

test('an older assistant response cannot arm a withdrawal after a newer notice was read', async () => {
  const f = await fixture()
  let release
  f.state.delay = new Promise(resolve => { release = resolve })
  const reply = f.ask('撤下公告')
  f.state.notice = next
  await f.nodes['refresh-notice'].dispatch('click')
  release()
  await reply
  assert.equal(f.nodes['website-notice'].textContent, next.text)
  assert.equal(f.pending.hidden, true)
  assert.match(f.nodes['notice-feedback'].textContent, /已更新/)
  assert.deepEqual(f.writes, [])
})

test('a delayed publication receipt preserves a newer withdrawal for the published revision', async () => {
  const f = await fixture()
  await f.ask('替换公告 ' + next.text)
  f.form.dispatch('submit')
  f.state.notice = next // The write committed, but its response is still pending.
  await f.ask('撤下公告')
  assert.equal(f.pending.hidden, false)
  f.state.reply(200, next)
  await tick()
  assert.equal(f.pending.hidden, false)
  assert.equal(f.nodes['withdraw-text'].textContent, next.text)
  assert.equal(f.cancel.disabled, false)
  f.cancel.dispatch('click')
  assert.equal(f.pending.hidden, true)
  assert.deepEqual(f.writes, [{ text: next.text, revision: 1 }])
})

test('ordinary conflict shows the new full text and requires a separate approval', async () => {
  const f = await fixture()
  await f.ask('撤下公告')
  const done = f.clear.dispatch('click')
  f.state.reply(409, next)
  await done
  assert.equal(f.pending.hidden, false)
  assert.equal(f.nodes['withdraw-text'].textContent, next.text)
  f.state.accept = false
  await f.clear.dispatch('click')
  assert.match(f.prompts.at(-1), /版本 2.*\n合成并行更新/)
  assert.deepEqual(f.writes, [{ text: '', revision: 1 }])
  f.state.accept = true
  const approved = f.clear.dispatch('click')
  assert.deepEqual(f.writes[1], { text: '', revision: 2 })
  f.state.reply(200, { text: '', revision: 3 })
  await approved
  assert.equal(f.pending.hidden, true)
})

for (const clear of [false, true]) {
  test('a newer refresh supersedes a delayed ' + (clear ? 'withdrawal' : 'publication') + ' receipt', async () => {
    const f = await fixture()
    if (clear) f.clear.dispatch('click')
    else {
      f.input.value = '提交的公告'
      f.input.dispatch('input')
      f.form.dispatch('submit')
    }
    assert.deepEqual(f.writes, [{text:clear ? '' : '提交的公告', revision:1}])
    const committed = { revision:2, text:f.writes[0].text }
    const latest = { revision:3, text:'另一窗口新公告' }
    f.state.notice = latest
    await f.nodes['refresh-notice'].dispatch('click')
    assert.equal(f.nodes['website-notice'].textContent, latest.text)
    f.input.value = '新草稿'
    f.input.dispatch('input')
    f.state.reply(200, committed)
    await tick()
    assert.equal(f.nodes['website-notice'].textContent, latest.text)
    assert.match(f.nodes['notice-meta'].textContent, /版本：3/)
    assert.equal(f.input.value, '新草稿')
    assert.equal(f.writes.length, 1)
    const feedback = f.nodes['notice-feedback'].textContent
    assert.match(feedback, /版本 2.*当前.*版本 3/)
    assert.match(feedback, /草稿.*保留/)
    assert.doesNotMatch(feedback, /^公告已(发布|撤下)。/)
    assert.equal(f.clear.disabled, false)
  })
}
