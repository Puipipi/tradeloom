import assert from 'node:assert/strict'
import { registerBusinessTools } from '../business-tools.js'
import { checkCommercialProxy } from './fixtures/commercial-proxy.mjs'
import { ROLE_PRESETS } from '../roles.js'

// The Django test starts an isolated loopback server. The engine authority
// remains a private LAN origin, just like an ordinary packaged session.
const webServer = {protocol:'http:', host:'192.168.100.9', port:3088, getOrigin:() => 'http://192.168.100.9:3088'}
function session(role) {
  const tools = new Map()
  const preset = ROLE_PRESETS[role]
  registerBusinessTools({webServer, tools:{register(definition) {tools.set(definition.name, definition); return () => {} }}}, {preset})
  return async (name, args, otherRole) => {
    const tool = tools.get(name)
    assert.ok(tool, name)
    const result = await tool.execute(args,{agent:{session:{header:{agentPreset:otherRole ?? preset}}}})
    if (otherRole) { assert.equal(result.error_code, 'role_not_authorized'); return }
    assert.equal(result.ok,true,JSON.stringify(result))
    return JSON.parse(result.data)
  }
}
if (['erp','erp-update'].includes(process.argv[2])) {
  const update = process.argv[2] === 'erp-update'
  const center = session('center')
  const handoff = await center('tradeloom_quote_erp_handoff',{quote_id:process.argv[3],revision:Number(process.argv[4]),quantity:update ? 10000 : 3000,company:'Example Company',item_code:'BOW'})
  const body = {idempotency_key:handoff.idempotency_key,payload:handoff.payload}
  const tool = update ? 'tradeloom_erpnext_update_quotation_draft' : 'tradeloom_erpnext_create_quotation_draft'
  if (update) Object.assign(body,{target_operation_id:process.argv[5],expected_modified:process.argv[6]})
  const first = await center(tool,body)
  const replay = await center(tool,body)
  assert.equal(first.operation_id,replay.operation_id)
  assert.equal(first.status,'succeeded')
  console.log(JSON.stringify(first))
  process.exit(0)
}
const market = session('market')
const quote = session('quote')
const compared = await market('tradeloom_market_compare',{country:'US',skus:['BOW'],cohort:'Ribbon shops',mode:'retailer'})
const trial = await market('tradeloom_market_detail',{id:compared.id})
assert.equal(trial.analysis.selected,'BOW')
assert.equal(trial.analysis.products[0].trend_pct,20)
assert.ok(trial.analysis.products[0].margin > 0)
const handoff = await market('tradeloom_market_discover',{id:trial.id,sku:'BOW'})
assert.ok(handoff.search_key)
const again = await market('tradeloom_market_discover',{id:trial.id,sku:'BOW'})
assert.equal(again.search_id,handoff.search_id)
await checkCommercialProxy(handoff.search_key)
const created = await quote('tradeloom_quote_create',{customer_id:process.argv[2],inquiry:'Red bow, 3000 and 10000 pieces',product:'BOW',unit:'pc',quantities:[3000,10000],mode:'stock',specification:'25 mm red',market_trial_id:trial.id,market_sku:'BOW'})
const history = await quote('tradeloom_quote_history',{})
assert.ok(history.quotes.some(q => q.quote_id === created.quote_id))
const detail = await quote('tradeloom_quote_detail',{quote_id:created.quote_id})
assert.equal(detail.product,'BOW')
assert.deepEqual(detail.quantities,['3000','10000'])
await quote('tradeloom_quote_detail',{quote_id:created.quote_id},ROLE_PRESETS.market)
const reply = await quote('tradeloom_quote_reply',{quote_id:created.quote_id,expected_revision:1,reason:'Written quote',supplier:'Synthetic supplier',source:'Supplier letter 7',unit:'pc',currency:'CNY',mode:'stock',unit_price:'12',min_quantity:'0',moq_per_color:'0',sample_fee:'0',freight:'0',tax_basis:'included',lead_time:'7 days',sample_terms:'Waived'})
const priced = await quote('tradeloom_quote_price',{quote_id:created.quote_id,expected_revision:reply.revision,reason:'Approved policy',rule_id:'synthetic',valid_until:process.argv[3],quantities:[3000,10000],reply_ids:[reply.replies[0].id,reply.replies[0].id]})
const buyer = await quote('tradeloom_quote_customer_draft',{quote_id:created.quote_id})
assert.equal(buyer.tiers.length,2)
assert.equal(buyer.tiers[0].unit_price,'15.0000')
assert.ok(!JSON.stringify(buyer).includes('Synthetic supplier'))
console.log(JSON.stringify({revision:priced.revision,trial:trial.id,quote:created.quote_id,search:handoff.search_key}))
