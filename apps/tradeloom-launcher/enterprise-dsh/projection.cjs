const { existsSync } = require('node:fs')
const path = require('node:path')

const installedCatalog = path.join(__dirname, 'scenes.json')
const liveCatalog = path.join(__dirname, '../../../packages/tradeloom-shell/scenes.json')
const personalCatalog = require(existsSync(installedCatalog) ? installedCatalog : liveCatalog)
const originalPaneRoutes = Object.freeze({
  overview: '/enterprise/workbench/panes/overview/',
  products: '/enterprise/workbench/panes/products/',
  customers: '/enterprise/workbench/panes/customers/',
  orders: '/enterprise/workbench/panes/orders/',
  files: '/enterprise/workbench/panes/files/',
  sources: '/enterprise/workbench/panes/sources/',
  deliverables: '/enterprise/workbench/panes/deliverables/',
  workflowCanvas: '/enterprise/workbench/panes/workflow-canvas/',
  workflowPlan: '/enterprise/workbench/panes/workflow-plan/',
  runs: '/enterprise/workbench/panes/runs/',
  runReference: '/enterprise/workbench/panes/run-reference/',
  members: '/enterprise/console/panes/members/',
  permissions: '/enterprise/console/panes/permissions/',
  accounts: '/enterprise/console/panes/accounts/',
  groups: '/enterprise/console/panes/groups/',
  database: '/enterprise/console/panes/database/',
  credentials: '/enterprise/console/panes/credentials/',
  assistant: '/enterprise/console/panes/assistant/',
})
const PERSONAL = {
  center: { main: originalPaneRoutes.overview, keys: ['records', 'customers', 'quotations'] },
  'user-profile': { main: originalPaneRoutes.sources, keys: ['workflows'] },
  products: { main: originalPaneRoutes.products, keys: ['products'] },
  customers: { main: originalPaneRoutes.customers, keys: ['customers'] },
  'order-production': { main: originalPaneRoutes.orders, keys: ['orders'] },
  'agent-center': { main: originalPaneRoutes.workflowCanvas, keys: ['workflows'] },
  deliverables: { main: originalPaneRoutes.deliverables, keys: ['deliveries'] },
  runs: { main: originalPaneRoutes.runs, keys: ['workflows'] },
}

const customerScene = Object.freeze({
  id: 'customers', label: '客户', roleId: 'product', cols: 4, rows: 4,
  panels: Object.freeze([Object.freeze({
    id: 'business-main', title: '客户', type: 'business-iframe', path: originalPaneRoutes.customers,
    col: 1, row: 1, w: 4, h: 4,
  })]),
})

// PR #27's four-panel customer scene. Limited users keep a full-size
// read-only directory and never receive a seat or file routes by inference.
function customerLayout(keys, withAssistant) {
  const files = keys.includes('deliveries')
  if (!withAssistant && !files) return customerScene
  const width = files ? 3 : 4
  return { ...customerScene, panels: [
    { ...customerScene.panels[0], w: width, h: withAssistant ? 3 : 4 },
    ...(files ? [
      { id: 'files', title: '素材管理', type: 'files', col: 4, row: 1, w: 1, h: 2 },
      { id: 'preview', title: '预览', type: 'preview', col: 4, row: 3, w: 1, h: 2 },
    ] : []),
    ...(withAssistant ? [{ id: 'native-chat', title: '商品助手', type: 'native-chat',
      col: 1, row: 4, w: width, h: 1 }] : []),
  ] }
}

function customerSceneTemplate(scene) {
  return {
    id: scene.id, name: scene.label, cols: scene.cols, rows: scene.rows,
    panels: scene.panels.filter(panel => panel.optional !== true).map(panel => ({
      id: ({ 'business-main': 'customers-main', 'native-chat': 'customers-chat' })[panel.id] || panel.id, title: panel.title,
      type: panel.type === 'native-chat' ? 'chat' : ['files', 'preview'].includes(panel.type) ? panel.type : 'doc', path: panel.path || '/customers',
      hostPanelId: panel.id, col: panel.col, row: panel.row, w: panel.w, h: panel.h,
    })),
  }
}
const SERVER = {
  console: ['服务总览', '/enterprise/console/panes/overview/'],
  permissions: ['应用权限', originalPaneRoutes.permissions],
  accounts: ['账号与权限', originalPaneRoutes.accounts],
  groups: ['用户组与成员', originalPaneRoutes.groups],
  database: ['数据库', originalPaneRoutes.database],
  credentials: ['敏感信息', originalPaneRoutes.credentials],
  'login-security': ['登录安全', '/enterprise/console/login-security/'],
  'server-operations': ['服务端助手', originalPaneRoutes.assistant],
}


function projectWorkbench(policy, mode, localOwner = false) {
  const authenticated = localOwner
    ? policy?.role === 'owner' && policy.authentication?.windows_local_owner === true
    : policy?.authentication?.email_verified === true
  if (!['personal', 'server'].includes(mode) || typeof policy?.ui_revision !== 'string'
      || !policy.ui_revision || policy.configuration_conflict !== false
      || !authenticated) return null
  const allowed = policy.workbench?.[mode]
  const registrar = policy.role === 'registrar'
  if (!Array.isArray(allowed) || (registrar && mode === 'server')) return null
  const routes = new Map()
  let scenes
  if (mode === 'personal') {
    const keys = registrar ? allowed.filter(key => key === 'records') : allowed
    const productAssistantAllowed = policy.role === 'owner' && keys.includes('products')
    scenes = personalCatalog.scenes.filter(scene => PERSONAL[scene.id]?.keys.some(key => keys.includes(key)))
      .map(scene => scene.id === 'customers' && !productAssistantAllowed
        ? { ...scene, panels: scene.panels.filter(panel => panel.type !== 'native-chat') }
        : scene)
    if (keys.includes('customers') && !scenes.some(scene => scene.id === customerScene.id)) {
      const orderIndex = scenes.findIndex(scene => scene.id === 'order-production')
      scenes.splice(orderIndex < 0 ? scenes.length : orderIndex + 1, 0, customerLayout(policy.role === 'owner' ? keys : [], productAssistantAllowed))
    }
    for (const scene of scenes) {
      const id = scene.id
      routes.set(id + '/business-main', PERSONAL[id].main)
      if (scene.panels.some(panel => panel.id === 'files')) {
        if (policy.role === 'owner' && keys.includes('deliveries')) routes.set(id + '/files', originalPaneRoutes.files)
        else if (keys.includes('workflows')) routes.set(id + '/files', '/enterprise/workbooks/')
      }
      if (keys.includes('deliveries') && scene.panels.some(panel => panel.id === 'preview')) {
        routes.set(id + '/preview', null)
      }
      if (id === 'agent-center') routes.set(id + '/business-plan', originalPaneRoutes.workflowPlan)
      if (id === 'runs') {
        routes.set(id + '/auxiliary', originalPaneRoutes.workflowPlan)
        routes.set(id + '/reference', originalPaneRoutes.runReference)
      }
    }
  } else {
    const ids = Object.keys(SERVER).filter(id => id !== 'server-operations' && allowed.includes(id))
    if (ids.length && Array.isArray(policy.workbench?.agents) && policy.workbench.agents.includes('server-operations')) {
      ids.push('server-operations')
    }
    const paired = ids.includes('accounts') && ids.includes('permissions')
    const pane = (id, title, col, w) => ({
      id, surfaceId: id, title, type: 'doc', enterpriseType: 'enterprise-surface', col, row: 1, w, h: 4,
    })
    scenes = ids.filter(id => !paired || id !== 'permissions').map(id => {
      const [name, route] = SERVER[id]
      routes.set(id, route)
      if (paired && id === 'accounts') {
        routes.set('permissions', originalPaneRoutes.permissions)
        return { id, name, cols: 5, rows: 4, panels: [
          pane('accounts', '账号列表', 1, 2), pane('permissions', '账号生效权限', 3, 3),
        ] }
      }
      if (paired && id === 'groups') {
        routes.set('members', originalPaneRoutes.members)
        return { id, name, cols: 5, rows: 4, panels: [
          pane('members', '用户组与成员', 1, 2), pane('groups', '权限详情', 3, 3),
        ] }
      }
      return { id, name, cols: 4, rows: 4, panels: [pane(id, name, 1, 4)] }
    })
  }
  const assistantSeats = new Map()
  if (mode === 'personal' && policy.role === 'owner') {
    const fixedRoles = new Map()
    for (const scene of scenes) {
      const panel = scene.panels.find(panel => panel.id === 'native-chat' && panel.type === 'native-chat' && !panel.optional)
      if (panel && scene.roleId && !fixedRoles.has(scene.roleId)) {
        fixedRoles.set(scene.roleId, { sceneId: scene.id, panelId: panel.id, label: panel.title })
      }
    }
    for (const scene of scenes) {
      if (scene.id === 'customers' && !scene.panels.some(panel => panel.id === 'native-chat' && panel.type === 'native-chat')) continue
      const seatedRoles = new Set()
      for (const panel of scene.panels) {
        const roleId = panel.optional ? panel.roleId : scene.roleId
        if (panel.type !== 'native-chat' || (!panel.optional && panel.id !== 'native-chat')
            || !fixedRoles.has(roleId) || (panel.optional && roleId === scene.roleId)) continue
        const id = scene.id + '/' + panel.id
        assistantSeats.set(id, { id, sceneId: scene.id, panelId: panel.id, roleId,
          label: panel.title, fixed: !panel.optional,
          ...(scene.id === 'customers' && !panel.optional && roleId === 'product'
            ? { nativeTarget: { sceneId: 'products', panelId: 'native-chat' } } : {}) })
        seatedRoles.add(roleId)
      }
      for (const [roleId, target] of fixedRoles) {
        if (roleId === scene.roleId || seatedRoles.has(roleId)) continue
        const panelId = 'assistant-' + roleId
        if (scene.panels.some(panel => panel.id === panelId)) continue
        const id = scene.id + '/' + panelId
        assistantSeats.set(id, { id, sceneId: scene.id, panelId, roleId, label: target.label, fixed: false,
          nativeTarget: { sceneId: target.sceneId, panelId: target.panelId } })
      }
    }
  }
  const owner = policy.role === 'owner'
  const erpnextStatus = mode === 'personal' && owner && policy.capabilities?.erpnext_status === true
  return scenes.length ? { mode, revision: policy.ui_revision, scenes, routes, assistantSeats, owner, registrar, erpnextStatus } : null
}

module.exports = { projectWorkbench, originalPaneRoutes, customerSceneTemplate }
