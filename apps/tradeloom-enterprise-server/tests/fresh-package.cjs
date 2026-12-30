'use strict'
const fs = require('node:fs')
const path = require('node:path')

// Use real, read-only application files in the launch simulations. The simulated
// machine itself remains empty, including its server configuration and profile.
module.exports = function freshPackage(existsSync = () => false) {
  const root = path.resolve(__dirname, '../../..')
  const name = 'enterprise_portal/desktop-assets-v14.json'
  const marker = fs.readFileSync(path.join(root, name))
  const files = new Map([[name, marker]])
  for (const file of JSON.parse(marker).required) {
    files.set(file, fs.readFileSync(path.join(root, file)))
  }
  function find(file) {
    const full = file.split(path.sep).join('/')
    for (const [name, content] of files) {
      if (full.endsWith('/' + name)) return content
    }
  }
  return {
    existsSync,
    statSync(file) {
      const data = find(file)
      return data && { size: data.length, isFile: () => true }
    },
    readFileSync: find,
  }
}
