const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { test } = require('node:test')
const vm = require('node:vm')
const source = fs.readFileSync(path.resolve(__dirname, '../../static/workbench/orders.js'), 'utf8')

async function lookup(status, error, { localUrl, imported = true } = {}) {
  const element = tag => ({
    tag, children: [], dataset: {}, classList: { add() {} }, addEventListener() {},
    replaceChildren() { this.children = [] }, append(...items) { this.children.push(...items) },
  })
  const elements = Object.fromEntries(['#order-followup-form', '#order-key', '#order-followup-status', '#order-followup-results']
    .map(id => [id, element(id)]))
  elements['#order-followup-form'].dataset.apiUrl = '/enterprise/business/api/orders'
  const order = { order_key: 'A-22', match_status: 'missing', inquiries: [],
    candidates: [{ candidate_type: 'commercial_source', relation: 'exact_match', review_status: 'needs_confirmation' }],
    erpnext: { status, records: status === 'matched' ? [
      { doctype: 'Sales Order', name: 'A-22', url: '/fixture/A-22' },
      { doctype: 'Purchase Order', name: 'A-22', url: '/fixture/po/A-22' },
      { doctype: 'Sales Order', name: 'A-23', url: '/fixture/A-23' },
    ] : [] } }
  for (const key of ['requirements', 'purchase_plans', 'material_receipts', 'production_handoff', 'shipment_payments']) {
    order[key] = { status: 'missing', records: [] }
  }
  for (const candidate_type of ['product_identity', 'production_instruction', 'labor_analysis', 'material_master',
    'production_instruction_line', 'purchase_plan_line', 'stock_receipt_line', 'shipment_payment_line']) {
    order.candidates.push({ candidate_type, relation: 'suggested', review_status: 'confirmed' })
  }
  order.candidates.push({ candidate_type: 'commercial_source', relation: 'rejected', review_status: 'unconfirmed' })
  order.requirements = { status: 'needs_confirmation', records: ['passed', 'blocked', 'needs_confirmation']
    .map((state, revision) => ({ revision, status: 'draft', pmc_material_check: { state } })) }
  if (!imported) order.candidates = []
  else order.match_status = 'exact_match'
  let requested
  vm.runInNewContext(source, {
    document: { querySelector: id => elements[id], createElement: element },
    location: { search: '?order_key=A-22' }, history: { replaceState() {} }, URLSearchParams,
    fetch: async url => {
      requested = url
      return { ok: !error, json: async () => error ? { error_code: error } : { ok: true, order, local_order_url: localUrl } }
    },
  })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(requested, '/enterprise/business/api/orders?order_key=A-22')
  const flat = e => [e, ...e.children.flatMap(flat)]
  const nodes = flat(elements['#order-followup-results'])
  return { text: nodes.map(x => x.textContent).join(' '), links: nodes.filter(x => x.tag === 'a'),
    feedback: elements['#order-followup-status'].textContent }
}

test('only a missing import exposes a separate existing local order, without replacing ERPNext', async () => {
  const localUrl = '/enterprise/workbench/panes/trade-operations/?order=0ea16b06-35cd-421e-9041-76f16758a861'
  const local = await lookup('not_configured', null, { imported: false, localUrl })
  assert.match(local.text, /导入来源：未匹配/)
  assert.match(local.text, /ERPNext · 未配置/)
  assert.doesNotMatch(local.text, /来源匹配：缺失|编号精确匹配|新建/)
  assert.deepEqual(local.links.map(a => [a.textContent, a.href]), [['打开本机订单 A-22', localUrl]])
  const external = await lookup('matched', null, { imported: false, localUrl })
  assert.deepEqual(external.links.map(a => a.href), [localUrl, '/fixture/A-22', '/fixture/po/A-22'])
  assert.match(external.text, /ERPNext · 已匹配外部单据/)
  const both = await lookup('not_configured', null, { localUrl })
  assert.match(both.text, /来源匹配：编号精确匹配/)
  assert.equal(both.links.length, 0)
  const neither = await lookup('not_configured', null, { imported: false })
  assert.match(neither.text, /没有精确匹配的来源候选/)
  assert.equal(neither.links.length, 0)
})

test('a slower local result cannot replace the latest submitted order', async () => {
  let submit
  const input = { value: 'A' }
  const form = { dataset: {}, addEventListener(name, handler) { submit = handler } }
  const status = {}
  const results = { replaceChildren() {} }
  const elements = { '#order-key': input, '#order-followup-form': form,
    '#order-followup-status': status, '#order-followup-results': results }
  const replies = []
  vm.runInNewContext(source, {
    document: { querySelector: id => elements[id] }, location: { search: '' }, URLSearchParams,
    fetch: () => new Promise(resolve => replies.push(resolve)),
  })
  for (const key of ['A', 'B']) {
    input.value = key
    submit({ preventDefault() {} })
  }
  replies[1]({ ok: false, json: async () => ({ error_code: 'permission_denied' }) })
  await new Promise(resolve => setImmediate(resolve))
  replies[0]({ ok: true, json: async () => ({ ok: true, order: { order_key: 'A' }, local_order_url: '/order/A' }) })
  await new Promise(resolve => setImmediate(resolve))
  assert.match(status.textContent, /没有查看订单的权限/)
})

test('order lookup explains all ERP states and keeps only exact document links', async () => {
  for (const [status, heading] of Object.entries({ not_configured: '未配置', invalid_configuration: '配置有误',
    unavailable: '暂时无法读取', no_exact_record: '未找到匹配的销售订单', matched: '已匹配外部单据', unknown_state: '状态未知' })) {
    const { text, links } = await lookup(status)
    assert.ok(text.includes('ERPNext · ' + heading))
    assert.ok(text.includes('商业来源 · 编号精确匹配'))
    assert.ok(text.includes('不按同名关联采购单'))
    assert.match(text, /已否决 · 未确认/)
    assert.match(text, /出货与回款明细 · 候选待确认 · 已有确认记录/)
    assert.doesNotMatch(text, /其他来源/)
    if (status !== 'unknown_state') assert.doesNotMatch(text, /状态未知/)
    assert.doesNotMatch(text, /_|Sales Order|Purchase Order|Delivery Note/)
    if (status === 'matched') {
      assert.deepEqual(links.map(link => [link.textContent, link.href]), [
        ['销售订单 · A-22', '/fixture/A-22'], ['采购订单 · A-22', '/fixture/po/A-22'],
      ])
    } else assert.equal(links.length, 0)
    if (['not_configured', 'invalid_configuration', 'unavailable'].includes(status)) assert.match(text, /本地查询/)
  }
})

test('portal authentication or request failures do not expose error codes', async () => {
  for (const [error, message] of [['enterprise_session_required', '重新登录'], ['permission_denied', '没有查看订单的权限'],
    ['invalid_arguments', '订单编号'], ['unexpected_internal_code', '稍后重试']]) {
    const { feedback, text } = await lookup(null, error)
    assert.ok(feedback.includes(message))
    assert.equal(text, '')
  }
})
