'use strict'

const { spawn } = require('node:child_process')
const fs = require('node:fs')
const path = require('node:path')

function connectorCommand(dataRoot, action) {
  const system = process.env.SystemRoot
  if (!system || !path.isAbsolute(system)) return null
  const executable = path.join(system, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
  const script = [path.resolve(__dirname, '../../scripts/CloudflareConnector.ps1'),
    path.resolve(__dirname, '../../../scripts/CloudflareConnector.ps1')].find(file => fs.existsSync(file))
  if (!script) return null
  return [executable, ['-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'RemoteSigned',
    '-File', script, '-Action', action, '-DataRoot', dataRoot]]
}

function cloudflareConnector(dataRoot, action, payload) {
  const command = connectorCommand(dataRoot, action)
  if (!command) return Promise.resolve(false)
  return new Promise(resolve => {
    const child = spawn(...command, {
      shell: false, windowsHide: true, stdio: ['pipe', 'ignore', 'ignore'], signal: AbortSignal.timeout(15000),
    })
    child.on('error', () => resolve(false))
    child.on('close', code => resolve(code === 0))
    child.stdin.on('error', () => resolve(false))
    child.stdin.end(payload && JSON.stringify(payload) + '\n')
  })
}

function cloudflarePublishLock(dataRoot) {
  const command = connectorCommand(dataRoot, 'publish-lock')
  if (!command) return Promise.resolve(null)
  return new Promise(resolve => {
    const child = spawn(...command, { shell: false, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'] })
    const timer = setTimeout(() => {
      child.stdin.end()
      child.kill()
      resolve(null)
    }, 10000)
    child.on('error', () => { clearTimeout(timer); resolve(null) })
    child.on('close', () => { clearTimeout(timer); resolve(null) })
    child.stdin.on('error', () => {})
    let acquired = false
    let status = ''
    child.stdout.setEncoding('utf8').on('data', chunk => {
      status += chunk
      if (status === 'locked\r\n' || status === 'locked\n') {
        clearTimeout(timer)
        acquired = true
        resolve({
          held: () => acquired && child.exitCode === null && child.signalCode === null && child.stdin.writable,
          release: () => { acquired = false; child.stdin.end() },
        })
      } else if (status.length > 8) {
        child.stdin.end()
        child.kill()
      }
    })
  })
}

module.exports = { cloudflareConnector, cloudflarePublishLock }
