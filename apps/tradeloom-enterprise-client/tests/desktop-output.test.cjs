'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')

const apps = path.resolve(__dirname, '../..')
const entries = [
  ['Personal', 'tradeloom-enterprise-client', 'electron'],
  ['Server and LocalOwner', 'tradeloom-enterprise-server', './main.cjs'],
]

function boot(folder, firstImport, type = 'browser', prepare = () => {}) {
  const root = path.join(apps, folder)
  const { main } = JSON.parse(fs.readFileSync(path.join(root, 'package.json'), 'utf8'))
  const desktop = Object.assign(new EventEmitter(), {
    type, platform: 'win32', stdout: new EventEmitter(), stderr: new EventEmitter(),
  })
  prepare(desktop)
  const stop = new Error('before application initialization')
  assert.throws(() => vm.runInNewContext(fs.readFileSync(path.join(root, main), 'utf8'), {
    process: desktop,
    require(name) {
      assert.equal(name, firstImport)
      throw stop
    },
  }, { filename: main }), error => error === stop)
  return desktop
}

for (const [label, folder, firstImport] of entries) {
  test(label + ' tolerates repeated output EPIPE before startup without hiding other errors', () => {
    const desktop = boot(folder, firstImport)
    const broken = Object.assign(new Error('closed launcher pipe'), { code: 'EPIPE', syscall: 'write' })
    const denied = Object.assign(new Error('access denied'), { code: 'EACCES' })
    for (const output of [desktop.stdout, desktop.stderr]) {
      output.emit('error', broken)
      output.emit('error', broken)
      assert.throws(() => output.emit('error', denied), error => error === denied)
      assert.throws(() => output.emit('error', new Error('EPIPE')), /^Error: EPIPE$/)
    }
    assert.deepEqual(desktop.eventNames(), [])
    assert.throws(() => desktop.emit('error', broken), error => error === broken)
  })

  test(label + ' preserves existing stream handlers and leaves non-browser processes alone', () => {
    const seen = []
    const desktop = boot(folder, firstImport, 'browser', proc => {
      proc.stdout.once('error', err => seen.push(err))
    })
    const fault = Object.assign(new Error('output failure'), { code: 'EIO' })
    desktop.stdout.emit('error', fault)
    assert.deepEqual(seen, [fault])
    assert.throws(() => desktop.stdout.emit('error', fault), error => error === fault)
    const other = boot(folder, firstImport, 'utility')
    for (const output of [other.stdout, other.stderr]) assert.equal(output.listenerCount('error'), 0)
  })
}
