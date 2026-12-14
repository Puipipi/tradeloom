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
  else for await (const chunk of createReadStream(filename, { signal })) hash.update(chunk)
  if (hash.digest('hex') !== expected.sha256) incompatible(expected.path)
}

async function verifyTree(root, files, signal) {
  const expected = new Map(files.map(file => [file.path, file]))

  // Keep reads bounded. Always verify every byte on a new host launch.
  const batch = []
  async function flush() {
    const pending = batch.splice(0)
    await Promise.all(pending.map(({ filename, file }) => verifyFile(filename, file, signal)))
  }
  async function walk(directory, prefix) {
    for (const item of await readdir(directory, { withFileTypes: true })) {
      signal.throwIfAborted()
      const relative = prefix + item.name
      const filename = path.join(directory, item.name)
      if (await realpath(filename) !== filename) incompatible(relative)
      if (ordinaryDirectory(item)) {
        await walk(filename, relative + '/')
      } else if (item.isFile() && relative === manifestName) {
        continue
      } else {
        const file = expected.get(relative)
        if (!item.isFile() || !file) incompatible(relative)
        batch.push({ filename, file })
        if (batch.length === 8) await flush()
        expected.delete(relative)
      }
    }
  }

  await walk(root, '')
  await flush()
  if (expected.size !== 0) incompatible(expected.keys().next().value)
}

function createOriginalRuntime(directory, release = 'legacy') {
  if (!Object.hasOwn(manifestDigests, release)) incompatible('release')
  const manifestSha256 = manifestDigests[release]
  const root = path.resolve(directory)
  const carrier = path.join(root, carrierName)
  const resources = path.join(root, 'resources')

  async function verifyCompanionAssets({ root: requestedRoot, unpacked, primaryRuntime, signal }) {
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
    await verifyTree(root, files, signal)
    return true
  }

  return Object.freeze({ root, carrier, release, verifyCompanionAssets })
}

module.exports = { createOriginalRuntime }
