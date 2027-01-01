'use strict'
const assert = require('node:assert/strict')
const fs = require('node:fs')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { runInNewContext } = require('node:vm')

const root = path.resolve(__dirname, '../../..')
const read = file => fs.readFileSync(path.join(root, file), 'utf8')
const server = read('apps/tradeloom-enterprise-server/main.cjs')
const home = 'enterprise_portal/templates/enterprise_portal/service_home.html'
const v11 = 'enterprise_portal/desktop-assets-v11.json'
const v12 = 'enterprise_portal/desktop-assets-v12.json'
const v13 = 'enterprise_portal/desktop-assets-v13.json'
const marker = 'enterprise_portal/desktop-assets-v14.json'
const desktop = '1.0.0'
const { updateFiles } = JSON.parse(read(marker))
const inventory = 'enterprise_portal/desktop-business-v1.txt'
const supplemental = read(inventory).trimEnd().split(/\r?\n/)
const fixtureIndex = 'enterprise_portal/trade_backplan.py\n'
function encodeMarker(fields) {
  const { required: base, updateFiles: extra } = fields
  const body = [base, extra].map(group => Array.isArray(group) ? group.join('\n') : '').join('\n\n')
  const businessIndex = require('node:crypto').createHash('sha256').update(body + '\n\n' + fixtureIndex).digest('hex')
  return JSON.stringify({ ...fields, businessIndex })
}
const required = [
  home,
  'enterprise_portal/portable_canvas.py',
  'enterprise_portal/templates/enterprise_portal/workbench_workflow_canvas.html',
  'enterprise_portal/static/enterprise_portal/workbench-workflow-canvas.css',
  'enterprise_portal/static/enterprise_portal/dsh-workflow.css',
  'enterprise_portal/static/enterprise_portal/workbench-workflow-canvas.js',
  'enterprise_portal/static/enterprise_portal/workbench-workflow-node-editor.js',
  'enterprise_portal/static/enterprise_portal/dsh-workflow-geometry.js',
  'enterprise_portal/management/commands/prepare_enterprise_startup.py',
  'enterprise_portal/workbooks.py',
  'workbench/intake/api.py',
  'workbench/intake/parser.py',
  'enterprise_portal/policy.py',
  'enterprise_portal/middleware.py',
  'enterprise_portal/customer_breaks.py',
  'enterprise_portal/templates/enterprise_portal/overview_display.html',
  'enterprise_portal/templates/enterprise_portal/trade_recall.html',
  'enterprise_portal/templates/enterprise_portal/trade.html',
  'enterprise_portal/templates/enterprise_portal/portal_access_denied.html',
  'enterprise_portal/static/enterprise_portal/overview_display.css',
  'workbench/templates/workbench/customer_snapshot.html',
  'enterprise_portal/migrations/0065_entry_submission.py',
  'enterprise_portal/models.py',
  'enterprise_portal/static/enterprise_portal/reply-duration.js',
  'enterprise_portal/static/enterprise_portal/registration-tabs.js',
  'enterprise_portal/static/enterprise_portal/trade-section-links.js',
  'enterprise_portal/static/enterprise_portal/catalog-images.js',
  'workbench/static/workbench/products-tabs.js',
  'enterprise_portal/templates/enterprise_portal/catalog_images.html',
  'workbench/templates/workbench/products.html',
  'workbench/templates/workbench/home.html',
  'enterprise_portal/trade_cash.py',
  'workbench/static/workbench/styles.css',
  'workbench/templates/workbench/intake_sources.html',
  'workbench/templates/workbench/enterprise_source_field_preview.html',
  'workbench/intake/mapping.py',
  'workbench/static/workbench/enterprise-source-fields.js',
  'enterprise_portal/trade_attributes.py',
  'enterprise_portal/trade_units.py',
  'enterprise_portal/trade_scorecard.py',
  'workbench/static/workbench/sku-ledger.js',
  'enterprise_portal/templates/enterprise_portal/directory.html',
  'enterprise_portal/market_trials.py',
  'workbench/templates/workbench/owner_market_trials.html',
  'enterprise_portal/delivery_versions.py',
  'workbench/templates/workbench/deliverable_versions.html',
  'enterprise_portal/business_workflows.py',
  'enterprise_portal/retail_pages.py',
  'enterprise_portal/trade_logic.py',
  'enterprise_portal/assistant_records.py',
  'enterprise_portal/templates/enterprise_portal/trade_parcel_report.html',
  'enterprise_portal/trade_buyer.py',
  'enterprise_portal/trade_visit.py',
  'enterprise_portal/trade_samples.py',
  'enterprise_portal/static/enterprise_portal/trade-row.js',
  'enterprise_portal/trade_style_report.py',
  'enterprise_portal/workbook_review.py',
  'enterprise_portal/trade_payment_check.py',
  'enterprise_portal/owner_sku_catalog.py',
  'enterprise_portal/owner_sku_transfer.py',
  'enterprise_portal/workbook_pictures.py',
  'enterprise_portal/templates/enterprise_portal/workbook_print.html',
  'enterprise_portal/trade_artwork.py',
  'enterprise_portal/trade_payables.py',
  'enterprise_portal/trade_recall.py',
  'enterprise_portal/trade_evidence.py',
  'enterprise_portal/trade_price_trial.py',
  'enterprise_portal/trade_wages.py',
  'enterprise_portal/trade_forms.py',
  'enterprise_portal/trade_bom.py',
  'enterprise_portal/company_profile.py',
  'enterprise_portal/purchase_draft.py',
  'enterprise_portal/trade_market_sample.py',
  'workbench/prospecting/routes.py',
  'enterprise_portal/static/enterprise_portal/console.js',
  'enterprise_portal/trade_contacts.py',
  'enterprise_portal/save_confirmation.py',
  'workbench/static/workbench/inquiry-transcript.js',
]

// Evaluate only the shipped predicate. Loading main.cjs would start Electron.
const start = server.indexOf('function packagedServiceState(')
const end = server.indexOf('async function start()', start)
assert.ok(start >= 0 && end > start)
const state = runInNewContext(server.slice(start, end) + '\npackagedServiceState', { fs, path, Buffer, require })

test('Server and LocalOwner retain v11 through v13 and agree on the v14 private backend', () => {
  const backend = read('scripts/ServerGuiBackend.ps1')
  const current = /const assets = path\.join\('enterprise_portal', '(desktop-assets-v\d+\.json)'\)/.exec(server)?.[1]
  assert.ok(current)
  assert.equal(/\$assetMarker = 'enterprise_portal\\([^']+)'/.exec(backend)?.[1], current)
  assert.equal(JSON.parse(read(v11)).desktop, '6.18.0-rc.60')
  assert.equal(JSON.parse(read(v12)).desktop, '6.18.0-rc.61')
  assert.equal('enterprise_portal/' + current, marker)
  const assets = JSON.parse(read(marker))
  assert.equal(assets.desktop, desktop)
  assert.ok(Array.isArray(assets.required))
  assert.ok(assets.required.includes('enterprise_portal/static/enterprise_portal/portal.css'))
  assert.ok(assets.required.includes('enterprise_portal/customer_operations.py'))
  assert.ok(assets.required.length <= 192)
  // Both the frozen v14 group and the digest-bound supplement are mandatory.
  const mandatory = [...assets.required, ...supplemental]
  for (const name of fs.readdirSync(path.join(root, 'enterprise_portal'))) {
    if (/^trade_[a-z0-9_]+[.]py$/.test(name))
      assert.ok(mandatory.includes('enterprise_portal/' + name), name)
  }
  for (const file of JSON.parse(read(v13)).required) assert.ok(assets.required.includes(file), file)
  for (const file of required) assert.ok(assets.required.includes(file), file)
  assert.equal(updateFiles.length, 84)
  assert.ok(updateFiles.includes('enterprise_portal/static/enterprise_portal/stock-entry-readonly.js'))
  const files = [...assets.required, ...updateFiles, ...supplemental]
  assert.equal(new Set(files).size, files.length)
  for (const file of files) {
    assert.equal(typeof file, 'string')
    assert.ok(!/[\\:\0]/.test(file) && file.split('/').every(p => p && p !== '.' && p !== '..'), file)
    const stat = fs.statSync(path.join(root, file))
    assert.ok(stat.isFile() && (stat.size > 0 || (supplemental.includes(file) && file.endsWith('/__init__.py'))), file)
  }
})

function write(root, file, contents) {
  const target = path.join(root, file)
  fs.mkdirSync(path.dirname(target), { recursive: true })
  fs.writeFileSync(target, contents)
}

function fixture(t) {
  const dir = fs.mkdtempSync(path.join(tmpdir(), 'tl-upgrade-marker-'))
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }))
  const pkg = path.join(dir, 'package')
  const data = path.join(dir, 'data')
  const app = path.join(data, 'app')
  // An updated package still carries the historical markers.
  for (const file of [v11, v12, v13]) write(pkg, file, read(file))
  for (const file of [...required, ...updateFiles]) write(pkg, file, 'content for ' + file + '\n')
  write(pkg, inventory, fixtureIndex)
  write(pkg, fixtureIndex.trim(), 'fixture\n')
  write(pkg, marker, encodeMarker({ desktop, updateFiles, required }) + '\n')
  const check = () => state(pkg, data)
  const configure = () => write(data, 'server-config.json', '{}')
  const install = () => {
    configure()
    fs.cpSync(pkg, app, { recursive: true })
    assert.equal(check(), 'current')
  }
  return { pkg, data, app, check, configure, install }
}

test('a full package is fresh before setup and an exact installed copy is current', t => {
  const { check, install } = fixture(t)
  assert.equal(check(), 'fresh')
  install()
})

test('v11, v12 and pre-migration v13 are not current, even with all the service files', t => {
  const { pkg, app, check, configure } = fixture(t)
  configure()
  assert.equal(check(), 'upgrade')
  for (const file of [...required, ...updateFiles]) write(app, file, fs.readFileSync(path.join(pkg, file)))
  for (const file of [inventory, fixtureIndex.trim()]) write(app, file, fs.readFileSync(path.join(pkg, file)))
  write(app, v11, read(v11))
  assert.equal(check(), 'upgrade')
  write(app, v12, read(v12))
  assert.equal(check(), 'upgrade')
  write(app, v13, read(v13))
  assert.equal(check(), 'upgrade')
  fs.unlinkSync(path.join(pkg, marker))
  assert.equal(check(), 'incomplete')
})

test('marker bytes must match even when both JSON documents have the same values and length', t => {
  const { app, check, install } = fixture(t)
  install()
  write(app, marker, encodeMarker({ desktop, updateFiles, required }) + ' ')
  assert.equal(check(), 'upgrade')
})

function checkFile(root, file, check, damaged, restored) {
  const target = path.join(root, file)
  const original = fs.readFileSync(target)
  fs.unlinkSync(target)
  assert.equal(check(), damaged, 'missing ' + file)
  fs.mkdirSync(target)
  assert.equal(check(), damaged, 'directory ' + file)
  fs.rmdirSync(target)
  fs.writeFileSync(target, '')
  assert.equal(check(), damaged, 'empty ' + file)
  fs.writeFileSync(target, original)
  assert.equal(check(), restored, 'restored ' + file)
}

for (const file of [...required, marker]) {
  test('missing, directory or empty package file never looks fresh: ' + file, t => {
    const { pkg, check } = fixture(t)
    checkFile(pkg, file, check, 'incomplete', 'fresh')
  })

  test('missing, directory or empty installed file requires upgrade: ' + file, t => {
    const { app, pkg, check, install } = fixture(t)
    install()
    checkFile(app, file, check, 'upgrade', 'current')
    fs.unlinkSync(path.join(pkg, file))
    assert.equal(check(), 'incomplete', 'incomplete package takes precedence over installed copy')
  })
}

test('same-version package detects a monitor-only change with unchanged v14 marker bytes', t => {
  const { pkg, app, check, install } = fixture(t)
  const monitor = 'enterprise_portal/owner_mailbox_monitor.py'
  const shipped = read(marker)
  write(pkg, marker, shipped)
  write(pkg, inventory, read(inventory))
  for (const file of [...JSON.parse(shipped).required, ...supplemental]) write(pkg, file, 'fixture\n')
  write(pkg, monitor, 'revision = 2\n')
  install()
  write(app, monitor, 'revision = 1\n')
  assert.equal(check(), 'upgrade')
  write(app, monitor, 'revision = 2\n')
  assert.equal(check(), 'current')
})

test('same-size edits to any installed required file trigger upgrade with the same marker', t => {
  const { app, check, install } = fixture(t)
  install()
  for (const file of required) {
    const original = fs.readFileSync(path.join(app, file))
    const changed = Buffer.from(original)
    changed[0] ^= 1
    write(app, file, changed)
    assert.equal(check(), 'upgrade', file)
    write(app, file, original)
    assert.equal(check(), 'current', file)
  }
})

test('invalid release manifests fail closed before checking installation state', t => {
  const { pkg, check } = fixture(t)
  for (const invalid of [
    encodeMarker({ desktop, required }),
    ...[null, updateFiles[0], [], updateFiles.slice(1), [...updateFiles, home],
      [home, ...updateFiles.slice(1)], [updateFiles[1], ...updateFiles.slice(1)],
      ['workbench/static/workbench/unlisted.js', ...updateFiles.slice(1)],
    ].map(revision => encodeMarker({ desktop, required, updateFiles: revision })),
    ...required.map(removed => encodeMarker({ desktop, updateFiles, required: required.filter(file => file !== removed) })),
    encodeMarker({ desktop, updateFiles, required: [...required, home] }),
    encodeMarker({ desktop, updateFiles, required: [...required, 'workbench/static/workbench/unlisted.js'] }),
    '{', 'null', encodeMarker({ updateFiles, desktop: '6.18.0-rc.60', required }),
    encodeMarker({ desktop, updateFiles }), encodeMarker({ desktop, updateFiles, required: required[0] }),
    encodeMarker({ desktop, updateFiles, required: [] }), encodeMarker({ desktop, updateFiles, required: [...required, null] }),
    encodeMarker({ desktop, updateFiles, required: [...required, 'enterprise_portal/../' + required[0]] }),
    encodeMarker({ desktop, updateFiles, required: [...required, required[0].replaceAll('/', '\\')] }),
  ]) {
    write(pkg, marker, invalid)
    assert.equal(check(), 'incomplete', invalid)
  }
})

test('package preflight runs before GUI installs and checks all listed files', t => {
  const { pkg, data, app, configure } = fixture(t)
  assert.equal(state(pkg), 'ready')
  const list = [...JSON.parse(read(marker)).required, ...updateFiles]
  write(pkg, marker, read(marker))
  assert.equal(state(pkg), 'incomplete')
  for (const file of [...list, inventory, ...supplemental]) write(pkg, file, fs.readFileSync(path.join(root, file)))
  assert.equal(state(pkg), 'ready')
  configure()
  fs.cpSync(pkg, app, { recursive: true })
  assert.equal(state(pkg, data), 'current')
  for (const file of list) {
    const saved = fs.readFileSync(path.join(app, file))
    const edited = Buffer.from(saved)
    edited[edited.length - 1] ^= 1
    write(app, file, edited)
    assert.equal(state(pkg, data), 'upgrade', file)
    write(app, file, saved)
  }
  assert.equal(state(pkg, data), 'current')
})

test('a release list cannot exceed 192 items, even if every listed file is present', t => {
  const { pkg, check } = fixture(t)
  const files = [...required]
  while (files.length < 193) {
    const name = 'enterprise_portal/extra-' + files.length + '.py'
    write(pkg, name, 'fixture')
    files.push(name)
  }
  write(pkg, marker, encodeMarker({desktop, updateFiles, required: files.slice(0, 192)}))
  assert.equal(check(), 'fresh')
  write(pkg, marker, encodeMarker({desktop, updateFiles, required: files}))
  assert.equal(check(), 'incomplete')
})

test('stock list left behind by a partial same-version update requires upgrade', t => {
  const { pkg, app, check, install } = fixture(t)
  const file = 'enterprise_portal/static/enterprise_portal/stock-entry-readonly.js'
  install()
  checkFile(app, file, check, 'upgrade', 'current')
  checkFile(pkg, file, check, 'incomplete', 'current')
})
