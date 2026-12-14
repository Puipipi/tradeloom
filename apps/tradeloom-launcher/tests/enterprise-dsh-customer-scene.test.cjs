const { test } = require('node:test')
const assert = require('node:assert/strict')
const { mkdtempSync, readFileSync, rmSync } = require('node:fs')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { runInNewContext } = require('node:vm')
const { customerSceneTemplate, projectWorkbench } = require('../enterprise-dsh/projection.cjs')
const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')

const policy = (role, personal) => ({
  ui_revision: 'customer-scene-test',
  configuration_conflict: false,
  authentication: { email_verified: true },
  role,
  workbench: { personal },
})

test('customer renderer template follows authorized catalog panels without cloning legacy scene assets', () => {
  const future = customerSceneTemplate({
    id: 'customers', label: '客户', cols: 4, rows: 4,
    panels: [
      { id: 'business-main', title: '客户', type: 'business-iframe', path: '/enterprise/workbench/panes/customers/', col: 1, row: 1, w: 3, h: 3 },
      { id: 'files', title: '文件', type: 'business-iframe', path: '/enterprise/workbench/panes/files/', col: 4, row: 1, w: 1, h: 2 },
      { id: 'preview', title: '预览', type: 'business-iframe', path: '/enterprise/workbench/panes/customers/', col: 4, row: 3, w: 1, h: 2 },
      { id: 'native-chat', title: '商品助手', type: 'native-chat', col: 1, row: 4, w: 3, h: 1 },
      { id: 'assistant-center', title: '中心助手', type: 'native-chat', optional: true, col: 1, row: 3, w: 1, h: 1 },
    ],
  })
  assert.deepEqual(future.panels.map(({ hostPanelId, type, col, row, w, h }) =>
    [hostPanelId, type, col, row, w, h]), [
    ['business-main', 'doc', 1, 1, 3, 3], ['files', 'doc', 4, 1, 1, 2],
    ['preview', 'doc', 4, 3, 1, 2], ['native-chat', 'chat', 1, 4, 3, 1],
  ])
})

test('customer scene projects only the existing customer grant and keeps registrar scope closed', () => {
  const owner = projectWorkbench(policy('owner', ['customers']), 'personal')
  assert.deepEqual(owner.scenes.map(scene => scene.id), ['center', 'customers'])
  const customer = owner.scenes.find(scene => scene.id === 'customers')
  assert.equal(customer.label, '客户')
  assert.equal(customer.cols, 4)
  assert.equal(customer.rows, 4)
  assert.deepEqual(customer.panels.map(({ id, col, row, w, h }) => [id, col, row, w, h]),
    [['business-main', 1, 1, 4, 4]])
  assert.equal(owner.routes.get('customers/business-main'), '/enterprise/workbench/panes/customers/')
  assert.equal(owner.routes.has('customers/files'), false)
  assert.equal(owner.routes.has('customers/preview'), false)
  assert.deepEqual([...owner.assistantSeats.keys()].filter(id => id.startsWith('customers/')), [])

  const full = projectWorkbench(policy('owner', ['records', 'products', 'orders', 'customers', 'workflows', 'deliveries']), 'personal')
  assert.deepEqual(full.scenes.map(scene => scene.id),
    ['center', 'user-profile', 'products', 'order-production', 'customers', 'deliverables', 'agent-center', 'runs'])
  const customers = full.scenes.find(scene => scene.id === 'customers')
  assert.deepEqual(customers.panels.map(p => [p.id,p.col,p.row,p.w,p.h]), [
    ['business-main',1,1,3,3],['files',4,1,1,2],['preview',4,3,1,2],['native-chat',1,4,3,1],
  ])
  assert.equal(full.routes.get('customers/files'), '/enterprise/workbench/panes/files/')
  assert.equal(full.routes.get('customers/preview'), null)
  assert.equal(full.assistantSeats.get('customers/native-chat').nativeTarget.sceneId, 'products')
  assert.equal(full.scenes.find(scene => scene.id === 'center').label, '工作总览')
  assert.equal(full.scenes.find(scene => scene.id === 'deliverables').label, '资料与交付')
  assert.deepEqual(full.scenes.find(scene => scene.id === 'order-production').panels
    .filter(panel => !panel.optional).map(({ id, col, row, w, h }) => [id, col, row, w, h]),
  [['business-main', 1, 1, 3, 3], ['files', 4, 1, 1, 2], ['preview', 4, 3, 1, 2], ['native-chat', 1, 4, 3, 1]])

  const noGrant = projectWorkbench(policy('owner', ['records', 'products']), 'personal')
  assert.equal(noGrant.scenes.some(scene => scene.id === 'customers'), false)
  const delegatedView = projectWorkbench(policy('member', ['customers']), 'personal')
  assert.equal(delegatedView.scenes.some(scene => scene.id === 'customers'), true)
  assert.equal(delegatedView.owner, false)
  assert.equal(delegatedView.assistantSeats.size, 0)
  assert.equal(delegatedView.routes.get('customers/business-main'), '/enterprise/workbench/panes/customers/')
  const registrar = projectWorkbench(policy('registrar', ['records', 'customers']), 'personal')
  assert.deepEqual(registrar.scenes.map(scene => scene.id), ['center'])
  assert.equal([...registrar.routes].some(([id, route]) => id.startsWith('customers/') || route.includes('/customers/')), false)
  const server = projectWorkbench({ ...policy('owner', ['customers']), workbench: { server: ['console'] } }, 'server')
  assert.equal(server.scenes.some(scene => scene.id === 'customers'), false)
})

test('staged DSH renderer provides a real customer template and projects its authorized route', t => {
  const destination = mkdtempSync(path.join(tmpdir(), 'tradeloom-customer-scene-'))
  t.after(() => rmSync(destination, { recursive: true, force: true }))
  stageRenderer(destination)

  const renderer = readFileSync(path.join(destination, 'replica-ui', 'renderer.js'), 'utf8')
  const sceneData = readFileSync(path.join(destination, 'replica-ui', 'scenes-data.js'), 'utf8')
  assert.match(renderer, /customers: 'M13 6\.5a3 3 0 1 1-6 0/)
  assert.match(renderer, /configurationTemplates\.push\(\(function customerSceneTemplate\(scene\)/)

  const catalog = { window: {} }
  runInNewContext(sceneData, catalog)
  const projectionSource = renderer.slice(renderer.indexOf('const visibleConfiguredScenes'), renderer.indexOf('function applyTrustedSceneConfiguration'))
  const start = renderer.indexOf("      const customers = config.scenes.find(scene => scene.id === 'customers')")
  const end = renderer.indexOf('\n    } else {', start)
  assert.ok(start >= 0 && end > start)
  const stagedCustomerProjection = renderer.slice(start, end)
  const trusted = projectWorkbench(policy('owner', ['customers']), 'personal')
  const data = {}
  runInNewContext(projectionSource + stagedCustomerProjection, {
    configurationTemplates: catalog.window.__SCENES__.scenes,
    routes: new Set(trusted.routes.keys()),
    localFileScenes: new Set(),
    assistantSeats: [],
    config: { scenes: trusted.scenes, registrar: false, businessFilePanels: [], workflowPopout: false },
    data,
  })
  const scene = data.scenes.find(item => item.id === 'customers')
  assert.equal(scene.id, 'customers')
  assert.deepEqual(JSON.parse(JSON.stringify(scene.panels.map(({ hostPanelId, path, col, row, w, h }) =>
    [hostPanelId, path, col, row, w, h]))),
  [['business-main', '/enterprise/workbench/panes/customers/', 1, 1, 4, 4]])
})
