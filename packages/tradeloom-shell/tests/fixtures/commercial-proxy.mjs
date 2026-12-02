import { createServer } from 'node:http'
import { createBusinessProxyHandler } from '../../proxy.js'
import assert from 'node:assert/strict'

export async function checkCommercialProxy(search) {
  const handler = createBusinessProxyHandler({connection:{requestRejection: req => req.headers.cookie?.includes('staff=synthetic') ? undefined : 403}}, 'business')
  const server = createServer(handler)
  await new Promise(resolve => server.listen(0,'127.0.0.1',resolve))
  try {
    const url = 'http://127.0.0.1:' + server.address().port + '/business'
    const headers = {cookie:'staff=synthetic','x-tradeloom-commercial-ui':'spoof','x-tradeloom-native-bridge':'spoof'}
    assert.equal((await fetch(url + '/quotes/')).status,403)
    for (const path of ['/quotes/','/market-assistant/ledger/','/market-assistant/','/customers/discover?search=' + search]) {
      const response = await fetch(url + path,{headers})
      assert.equal(response.status,200,path)
      assert.ok((await response.text()).includes('<form'),path)
    }
  } finally { await new Promise(resolve => server.close(resolve)) }
}
