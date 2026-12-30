const assert = require('node:assert/strict')
const { test } = require('node:test')
const { tick } = require('../enterprise-dsh/dot.cjs')

function desktop(kind, role) {
  const calls = []
  const id = 'a'.repeat(32)
  const options = { base: 'https://example.test', revision: 'local', authorize: async () => true,
    signal: new AbortController().signal, notify: text => { calls.push(['notify', text]); return true },
    dispatch: async job => { calls.push(['prompt', job.role, job.text]); return 'queued' },
    session: { async fetch(url, init) {
      assert.equal(url, 'https://example.test/enterprise/workbench/assistant/dot/')
      assert.equal(init.redirect, 'error')
      assert.equal(init.headers['X-TradeLoom-Revision'], 'local')
      if (!init.body) return Response.json({ enabled: true, token: 'e'.repeat(64) })
      if (new URLSearchParams(init.body).get('action') === 'ack') {
        calls.push(['ack', new URLSearchParams(init.body).get('id'), new URLSearchParams(init.body).get('status')])
        return Response.json({ ok: true })
      }
      return Response.json({ job: { id, role, kind, text: '模拟测试' } })
    } } }
  return { options, calls, id }
}

test('daily goes only to selected role and mail never becomes a prompt', async () => {
  for (const role of ['center', 'product', 'delivery', 'user-profile', 'order-production']) {
    const { options, calls, id } = desktop('daily', role)
    await tick(options)
    assert.deepEqual(calls, [['prompt', role, '模拟测试'], ['ack', id, 'queued']])
  }
  const { options, calls, id } = desktop('mail', 'center')
  await tick(options)
  assert.deepEqual(calls, [['notify', '模拟测试'], ['ack', id, 'notified']])
})

test('invalid destination and revoked permission prevent dispatch', async () => {
  const unknown = desktop('daily', 'other')
  await tick(unknown.options)
  assert.deepEqual(unknown.calls, [])
  const revoked = desktop('daily', 'product')
  let checks = 0
  await tick({ ...revoked.options, authorize: async () => ++checks < 2 })
  assert.deepEqual(revoked.calls, [])
})

test('failed acknowledgement path never requeues an uncertain delivery', async () => {
  const { options, calls, id } = desktop('daily', 'center')
  await tick({ ...options, dispatch: async () => { throw new Error('lost receipt') } })
  assert.deepEqual(calls, [['ack', id, 'unconfirmed']])
})

function backlog({ ack = true, repeat = false } = {}) {
  const { options, calls } = desktop('daily', 'center')
  const original = options.session.fetch
  let count = 0
  options.session.fetch = async (url, init) => {
    if (!init.body) return original(url, init)
    const data = new URLSearchParams(init.body)
    if (data.get('action') === 'ack') {
      await original(url, init)
      return Response.json({ ok: ack, more: true })
    }
    count++
    const kind = count === 2 ? 'mail' : 'daily'
    return Response.json({ job: {
      id: (repeat ? 1 : count).toString(16).padStart(32, '0'), kind,
      role: count === 3 ? 'product' : 'center', text: '模拟任务' + count,
    } })
  }
  return { options, calls }
}

test('due tasks can follow a confirmed receipt in one bounded poll, one at a time', async () => {
  const { options, calls } = backlog()
  await tick(options)
  assert.deepEqual(calls.filter(c => c[0] !== 'ack'), [
    ['prompt', 'center', '模拟任务1'], ['notify', '模拟任务2'], ['prompt', 'product', '模拟任务3'],
    ['prompt', 'center', '模拟任务4'], ['prompt', 'center', '模拟任务5'],
  ])
  assert.deepEqual(calls.filter(c => c[0] === 'ack').map(c => c[2]),
    ['queued', 'notified', 'queued', 'queued', 'queued'])
  assert.equal(calls.every((c, i) => (c[0] === 'ack') === (i % 2 === 1)), true)
})

test('receipt loss, repeated ID, uncertain dispatch and revoked access each stop the current batch', async () => {
  for (const scenario of ['lost','repeat','uncertain','revoked']) {
    const { options, calls } = backlog({ ack: scenario !== 'lost', repeat: scenario === 'repeat' })
    if (scenario === 'uncertain') options.dispatch = async () => 'unconfirmed'
    if (scenario === 'revoked') options.authorize = async () => calls.length < 2
    await tick(options)
    assert.deepEqual(calls.map(c => c[0]), scenario === 'uncertain' ? ['ack'] : ['prompt', 'ack'], scenario)
  }
})
