const { createHash, randomUUID } = require('node:crypto')
const { createReadStream, promises } = process.versions.electron ? require('original-fs') : require('node:fs')
const { cp, link, lstat, mkdir, readFile, readdir, realpath, rename, rm, writeFile } = promises
const path = require('node:path')

const carrierSha256 = '5ba8ca7a2d25862749b4028165c23c7c851b85fea548e652d1f78a0b4c370efe'
const releaseDigests = Object.freeze({
  legacy: {
    archive: 'f9b2202a5bd5a2af39cbcb61f53ff26d8dbf2567ddb2e3f4f63d971708228863',
    shell: '1149863287a190b6963afdce266658caaeedb635bb6ffd69a9aeeea0ba1127b9',
  },
  'stage6.17': {
    archive: 'be177b4abd809da77a0f0b50ae3d37da19cf966525ab026aef1fcf2e8c6cfd15',
    shell: '117a6748ab08ea0d2714187dac9b9d39c3f8ad2967903fdd316294f3d901c60b',
  },
})
const bundles = ['@deepseek-ai/dsh-base', '@deepseek-ai/dsh-web-app', '@tradeloom/dsh-business-shell']
const profileBundleFiles = ['package.json', 'cordis.patch.yml', 'index.mjs']
const homeMarker = 'tradeloom-dsh-apphome-v1\n'
const profiles = new Set()

async function verifyFile(file, expected, signal) {
  if (!(await lstat(file)).isFile() || await realpath(file) !== file) {
    throw new Error('Invalid native DSH runtime asset')
  }
  const hash = createHash('sha256')
  for await (const chunk of createReadStream(file, { signal, highWaterMark: 512 * 1024 })) hash.update(chunk)
  if (hash.digest('hex') !== expected) throw new Error('Incompatible native DSH runtime asset')
}

async function verifyDirectory(directory) {
  if (!path.isAbsolute(directory) || await realpath(directory) !== directory
      || !(await lstat(directory)).isDirectory()) {
    throw new Error('Invalid native DSH directory')
  }
}

function contains(parent, child) {
  const relative = path.relative(parent, child)
  return relative === '' || (!path.isAbsolute(relative) && relative !== '..'
    && !relative.startsWith('..' + path.sep))
}

async function ensureDirectory(directory) {
  try { await mkdir(directory) } catch (error) {
    if (error.code !== 'EEXIST') throw error
  }
  await verifyDirectory(directory)
  return directory
}

async function verifyBusinessShell(packageRoot, shellPin, signal) {
  const inventory = []

  async function append(directory, prefix) {
    await verifyDirectory(directory)
    for (const entry of await readdir(directory, { withFileTypes: true })) {
      signal.throwIfAborted()
      const filename = path.join(directory, entry.name)
      const relative = prefix + entry.name
      if (entry.isDirectory()) {
        await append(filename, relative + '/')
      } else {
        if (!entry.isFile() || await realpath(filename) !== filename) {
          throw new Error('Invalid native DSH business-shell asset')
        }
        const bytes = await readFile(filename, { signal })
        const sha = createHash('sha256').update(bytes).digest('hex')
        inventory.push({ relative, record: relative + '\0' + bytes.length + '\0' + sha + '\n' })
      }
    }
  }

  await append(packageRoot, '')
  const canonical = inventory.sort((a, b) => a.relative.localeCompare(b.relative, 'en'))
    .map(item => item.record).join('')
  if (createHash('sha256').update(canonical).digest('hex') !== shellPin) {
    throw new Error('Incompatible native DSH business-shell assets')
  }
}

async function readOrdinaryFile(filename) {
  if (!(await lstat(filename)).isFile() || await realpath(filename) !== filename) {
    throw new Error('Invalid native DSH profile file')
  }
  return readFile(filename, 'utf8')
}

async function seedFile(filename, content) {
  const pending = filename + '.' + randomUUID() + '.tmp'
  await writeFile(pending, content, { flag: 'wx' })
  try {
    await link(pending, filename)
  } catch (error) {
    if (error.code !== 'EEXIST') throw error
  } finally {
    await rm(pending, { force: true })
  }
}

async function seedProfile({ resources, home, project, shellPin, signal }) {
  const manifest = path.join(project, 'package.json')
  const current = await readOrdinaryFile(manifest).catch(error => {
    if (error.code !== 'ENOENT') throw error
    return null
  })
  const declaration = current === null ? undefined : JSON.parse(current).dsh?.profile?.bundles
  if (current !== null && !bundles.every((bundle, index) => bundle === declaration?.[index])) {
    throw new Error('Existing native DSH profile is missing the approved business-shell bundle order')
  }

  const modules = path.join(project, 'node_modules')
  const scope = path.join(modules, '@tradeloom')
  const destination = path.join(scope, 'dsh-business-shell')
  if (current === null) {
    await ensureDirectory(modules)
    await ensureDirectory(scope)
    const source = path.join(resources, 'tradeloom', 'business-shell')
    await verifyBusinessShell(source, shellPin, signal)
    const pending = path.join(scope, '.business-shell-' + randomUUID())
    try {
      await cp(source, pending, { recursive: true, errorOnExist: true, force: false })
      await verifyBusinessShell(pending, shellPin, signal)
      signal.throwIfAborted()
      await rename(pending, destination).catch(async error => {
        // Retry after an interruption can leave the already verified package in place.
        if (!['EEXIST', 'ENOTEMPTY', 'EPERM'].includes(error.code)) throw error
        await verifyBusinessShell(destination, shellPin, signal)
      })
    } finally {
      await rm(pending, { recursive: true, force: true })
    }
  }
  const marker = path.join(home, '.tradeloom-owned')
  if (current === null) {
    signal.throwIfAborted()
    await seedFile(marker, homeMarker)
    if (await readOrdinaryFile(marker) !== homeMarker) throw new Error('Invalid native DSH home ownership marker')
    await verifyBusinessShell(destination, shellPin, signal)
    await seedFile(manifest, JSON.stringify({
      name: 'dsh-profile-desktop', private: true, dependencies: {},
      dsh: { profile: { bundles } },
    }, null, 2) + '\n')
  } else {
    if (await readOrdinaryFile(marker) !== homeMarker) throw new Error('Invalid native DSH home ownership marker')
    await verifyBusinessShell(destination, shellPin, signal)
  }
}

async function installProfileBundle(project, signal, bundleDirectory) {
  const bundleName = '@tradeloom/dsh-' + bundleDirectory
  const manifest = path.join(project, 'package.json')
  const current = await readOrdinaryFile(manifest)
  const declaration = JSON.parse(current)
  const active = declaration.dsh.profile.bundles
  const nameCount = active.filter(name => name === bundleName).length
  if (nameCount > 1) throw new Error('Duplicate native DSH profile bundle')

  const scope = path.join(project, 'node_modules', '@tradeloom')
  const destination = path.join(scope, 'dsh-' + bundleDirectory)
  const source = path.join(__dirname, bundleDirectory)
  const contents = await Promise.all(profileBundleFiles.map(file => readFile(path.join(source, file), { signal })))
  async function verifyBundle() {
    await verifyDirectory(destination)
    const files = await readdir(destination)
    if (files.length !== profileBundleFiles.length || !profileBundleFiles.every(file => files.includes(file))) {
      throw new Error('Unexpected native DSH profile bundle contents')
    }
    for (const [index, file] of profileBundleFiles.entries()) {
      const filename = path.join(destination, file)
      if (!(await lstat(filename)).isFile() || await realpath(filename) !== filename
        || !(await readFile(filename, { signal })).equals(contents[index])) {
        throw new Error('Unexpected native DSH profile bundle contents')
      }
    }
  }

  const existing = await lstat(destination).catch(error => {
    if (error.code !== 'ENOENT') throw error
    return null
  })
  if (!existing) {
    if (nameCount) throw new Error('Existing native DSH profile declaration has no bundle')
    const pending = path.join(scope, '.' + bundleDirectory + '-' + randomUUID())
    await mkdir(pending)
    try {
      for (const [index, file] of profileBundleFiles.entries()) {
        await writeFile(path.join(pending, file), contents[index], { flag: 'wx', signal })
      }
      signal.throwIfAborted()
      await rename(pending, destination).catch(async error => {
        if (!['EEXIST', 'ENOTEMPTY', 'EPERM'].includes(error.code)) throw error
        await verifyBundle()
      })
    } finally {
      await rm(pending, { recursive: true, force: true })
    }
  }
  await verifyBundle()
  if (nameCount) return

  active.push(bundleName)
  const pending = manifest + '.' + randomUUID() + '.tmp'
  try {
    await writeFile(pending, JSON.stringify(declaration, null, 2) + '\n', { flag: 'wx', signal })
    if (await readOrdinaryFile(manifest) !== current) {
      throw new Error('Native DSH profile changed while installing its bundle')
    }
    signal.throwIfAborted()
    await rename(pending, manifest)
  } finally {
    await rm(pending, { force: true })
  }
}

/**
 * runtime.root is the explicitly approved, immutable original desktop distribution.
 * The main-process verifier binds its unpacked assets and runtime payload to a trusted
 * release manifest, including executable sidecars and libraries.
 * profileRoot is a pre-provisioned Enterprise-owned data directory.
 */
async function prepareNativeHost(runtime, profileRoot, signal, { account = false, roleMemory = false, stockTools = false } = {}) {
  const { root, carrier, verifyCompanionAssets, release = 'legacy' } = runtime
  if (!Object.hasOwn(releaseDigests, release)) throw new Error('Unapproved native DSH release')
  const digests = releaseDigests[release]
  if (typeof verifyCompanionAssets !== 'function') throw new Error('Native DSH asset verifier required')
  await verifyDirectory(root)
  await verifyDirectory(profileRoot)
  if (contains(root, profileRoot) || contains(profileRoot, root)) {
    throw new Error('Native DSH runtime and profile roots must be separate')
  }

  if (path.dirname(carrier) !== root) throw new Error('Native DSH carrier must be in its approved runtime root')
  const resources = path.join(root, 'resources')
  const archive = path.join(resources, 'app.asar')
  const unpacked = path.join(resources, 'app.asar.unpacked', 'dsh')
  const primaryRuntime = path.join(resources, 'runtime', 'primary-runtime')
  await verifyDirectory(unpacked)
  await verifyDirectory(primaryRuntime)
  await verifyFile(carrier, carrierSha256, signal)
  await verifyFile(archive, digests.archive, signal)
  if (await verifyCompanionAssets({ root, unpacked, primaryRuntime, signal }) !== true) {
    throw new Error('Native DSH companion assets failed verification')
  }

  signal.throwIfAborted()
  const home = await ensureDirectory(path.join(profileRoot, 'native-dsh-host'))
  if (profiles.has(home)) throw new Error('Native DSH profile is already in use')
  profiles.add(home)
  try {
    const profilesRoot = await ensureDirectory(path.join(home, 'profiles'))
    const project = await ensureDirectory(path.join(profilesRoot, 'desktop'))
    const temp = await ensureDirectory(path.join(home, 'Temp'))
    const roaming = await ensureDirectory(path.join(home, 'Roaming'))
    const local = await ensureDirectory(path.join(home, 'Local'))
    await seedProfile({ resources, home, project, shellPin: digests.shell, signal })
    const accountMemory = account === true && release === 'stage6.17'
    let sceneMemory = false
    const accountStock = account && stockTools
    if (accountMemory) await installProfileBundle(project, signal, 'account-memory-prompt')
    if (accountStock) await installProfileBundle(project, signal, 'stock-tools')
    if (!account && roleMemory === true && release === 'legacy') {
      try {
        await installProfileBundle(project, signal, 'scene-handoff-prompt')
        sceneMemory = true
      } catch (error) {
        signal.throwIfAborted()
        const manifest = JSON.parse(await readOrdinaryFile(path.join(project, 'package.json')))
        // An undeclared optional bundle cannot affect base startup. Preserve the
        // integrity check when the profile already declares the failing bundle.
        if (manifest.dsh.profile.bundles.includes('@tradeloom/dsh-scene-handoff-prompt')) throw error
      }
    }
    signal.throwIfAborted()

    const dsh = path.join(archive, 'dsh')
    const entry = path.join(dsh, 'node_modules', '@deepseek-ai', 'dsh-desktop-host', 'lib', 'index.js')
    return {
      carrier, argv: ['--expose-internals', entry, dsh, project, primaryRuntime],
      project, home, temp, roaming, local, accountMemory, sceneMemory, accountStock,
      releaseProfile: () => profiles.delete(home),
    }
  } catch (error) {
    profiles.delete(home)
    throw error
  }
}

module.exports = { prepareNativeHost }
