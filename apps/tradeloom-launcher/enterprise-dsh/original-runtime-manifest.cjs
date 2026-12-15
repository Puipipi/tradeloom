const { createHash } = require('node:crypto')
const { createReadStream, promises } = process.versions.electron ? require('original-fs') : require('node:fs')
const { lstat, readFile, readdir, realpath } = promises
const path = require('node:path')

const manifestName = 'release-manifest.json'
const manifestDigests = Object.freeze({
  legacy: '1137b1a415ced7ee6b48e16942495892becd3f95087cb3b171cb2012cab4cc13',
  'stage6.17': '5f36f19021d4ba544b1abbb25b495cea223e4d32b6cdc62277b895b7cfcc280a',
})
const carrierName = '\u7ec7\u8d38\u52a9\u624b.exe'

function incompatible(detail) {
  throw new Error('Incompatible original DSH runtime: ' + detail)
}

function ordinaryDirectory(info) {
  return info.isDirectory() && !info.isSymbolicLink()
}

async function verifyFile(filename, expected, signal) {
  const file = await lstat(filename)
  if (!file.isFile() || file.size !== expected.bytes) incompatible(expected.path)
  const hash = createHash('sha256')
  if (file.size <= 256 * 1024) hash.update(await readFile(filename, { signal }))
  else for await (const chunk of createReadStream(filename, { signal, highWaterMark: 512 * 1024 })) hash.update(chunk)
  if (hash.digest('hex') !== expected.sha256) incompatible(expected.path)
}

async function verifyTree(root, files, signal) {
  const expected = new Map(files.map(file => [file.path, file]))

  // Keep reads bounded. Always verify every byte on a new host launch.
  // Resolve and read different files concurrently. A directory is always
  // checked before descending. Never cache a verdict across launches.
  const pending = [{ filename: root, relative: '' }]
  async function check({ filename, relative, file }) {
    signal.throwIfAborted()
    if (relative && await realpath(filename) !== filename) incompatible(relative)
    if (file) return verifyFile(filename, file, signal)
    if (relative === manifestName) return
    const prefix = relative ? relative + '/' : ''
    for (const item of await readdir(filename, { withFileTypes: true })) {
      const name = prefix + item.name
      const entry = { filename: path.join(filename, item.name), relative: name }
      if (name === manifestName) {
        if (!item.isFile()) incompatible(name)
      } else if (!ordinaryDirectory(item)) {
        entry.file = expected.get(name)
        if (!item.isFile() || !entry.file) incompatible(name)
        expected.delete(name)
      }
      pending.push(entry)
    }
  }

  // A single bounded queue overlaps directory discovery and file reads.
  // On error drain only in-flight checks, never leave background reads behind.
  await new Promise((resolve, reject) => {
    let active = 0, failure
    function pump() {
      while (!failure && pending.length && active < 12) {
        active++
        check(pending.pop()).catch(error => { failure ??= error }).finally(() => {
          active--
          pump()
        })
      }
      if (!active) failure ? reject(failure) : resolve()
    }
    pump()
  })
  signal.throwIfAborted()
  if (expected.size !== 0) incompatible(expected.keys().next().value)
}

const approved = new WeakSet()

function createOriginalRuntime(directory, release = 'legacy') {
  if (!Object.hasOwn(manifestDigests, release)) incompatible('release')
  const manifestSha256 = manifestDigests[release]
  const root = path.resolve(directory)
  const carrier = path.join(root, carrierName)
  const resources = path.join(root, 'resources')

  async function verifyCompanionAssets({ root: requestedRoot, unpacked, primaryRuntime, signal, requiredDigests }) {
    if (requestedRoot !== root
        || unpacked !== path.join(resources, 'app.asar.unpacked', 'dsh')
        || primaryRuntime !== path.join(resources, 'runtime', 'primary-runtime')) {
      incompatible('asset directory')
    }

    const manifestPath = path.join(root, manifestName)
    if (await realpath(root) !== root || !ordinaryDirectory(await lstat(root))
        || await realpath(manifestPath) !== manifestPath || !(await lstat(manifestPath)).isFile()) {
      incompatible(manifestName)
    }
    const raw = await readFile(manifestPath, { signal })
    if (createHash('sha256').update(raw).digest('hex') !== manifestSha256) incompatible(manifestName)

    const { files } = JSON.parse(raw)
    // The pinned manifest and the native host must agree before the complete tree is read.
    for (const [name, digest] of Object.entries(requiredDigests || {})) {
      if (files.find(entry => entry.path === name)?.sha256 !== digest) incompatible(name)
    }
    await verifyTree(root, files, signal)
    return true
  }

  const runtime = Object.freeze({ root, carrier, release, verifyCompanionAssets })
  approved.add(runtime)
  return runtime
}

module.exports = { createOriginalRuntime, verifiesReleaseFiles: runtime => approved.has(runtime) }
