const assert = require('node:assert/strict')
const { EventEmitter, getEventListeners } = require('node:events')
const { test } = require('node:test')
const { tick, showMailNotification } = require('../enterprise-dsh/dot.cjs')

function fixture(notify) {
  const controller = new AbortController()
  const acks = []
  let claims = 0
  const options = {
    base: 'https://example.test', revision: 'synthetic', signal: controller.signal, notify,
    authorize: async () => true,
    dispatch() { assert.fail('A mail alert cannot dispatch a prompt') },
    session: { async fetch(url, init) {
      if (!init.body) return Response.json({ enabled: true, token: 'e'.repeat(64) })
      const data = new URLSearchParams(init.body)
      if (data.get('action') === 'claim') {
        claims++
        return Response.json({ job: { kind: 'mail', role: 'center', id: 'a'.repeat(32), text: 'Synthetic' } })
      }
      acks.push(data.get('status'))
      return Response.json({ ok: true, more: true })
    } },
  }
  return { options, acks, controller, claims: () => claims }
}

test('a pending notification must not count as successful when its result is false', async () => {
  const f = fixture(async () => false)
  await tick(f.options)
  assert.deepEqual(f.acks, ['not_sent'])
  assert.equal(f.claims(), 1)
})

test('the first platform event determines the single receipt and releases its listeners', async () => {
  for (const result of ['show', 'failed']) {
    const toast = new EventEmitter()
    const requested = Promise.withResolvers()
    toast.show = () => requested.resolve()
    const f = fixture(() => showMailNotification(toast, f.controller.signal))
    const delivery = tick(f.options)
    await requested.promise
    assert.deepEqual(f.acks, [])
    toast.emit(result)
    toast.emit(result === 'show' ? 'failed' : 'show')
    await delivery
    assert.deepEqual(f.acks, [result === 'show' ? 'notified' : 'not_sent'])
    assert.equal(f.claims(), result === 'show' ? 2 : 1)
    assert.deepEqual(toast.eventNames(), [])
    assert.equal(getEventListeners(f.controller.signal, 'abort').length, 0)
  }
})

test('a silent platform times out as uncertain and cannot advance the batch', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const toast = new EventEmitter()
  const requested = Promise.withResolvers()
  toast.show = () => requested.resolve()
  const f = fixture(() => showMailNotification(toast, f.controller.signal))
  const delivery = tick(f.options)
  await requested.promise
  t.mock.timers.tick(10000)
  await delivery
  toast.emit('show')
  assert.deepEqual(f.acks, ['unconfirmed'])
  assert.equal(f.claims(), 1)
  assert.deepEqual(toast.eventNames(), [])
  assert.equal(getEventListeners(f.controller.signal, 'abort').length, 0)
})

test('synchronous failure, revocation before or during show, and lost permission never imply success', async () => {
  for (const mode of ['throw', 'abort', 'before', 'revoked']) {
    const toast = new EventEmitter()
    let calls = 0
    const f = fixture(() => showMailNotification(toast, f.controller.signal))
    toast.show = () => {
      calls++
      if (mode === 'throw') throw new Error('unavailable')
      if (mode === 'abort') f.controller.abort()
      else toast.emit('show')
    }
    if (mode === 'before') {
      f.controller.abort()
      await showMailNotification(toast, f.controller.signal)
    }
    if (mode === 'revoked') f.options.authorize = async () => !calls
    await tick(f.options)
    assert.equal(calls, mode === 'before' ? 0 : 1)
    assert.deepEqual(f.acks, mode === 'throw' ? ['not_sent'] : [])
    assert.deepEqual(toast.eventNames(), [])
    assert.equal(getEventListeners(f.controller.signal, 'abort').length, 0)
  }
})
