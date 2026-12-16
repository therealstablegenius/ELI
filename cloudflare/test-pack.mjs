// node test-pack.mjs (after node build.mjs): GET /api/pack handler, entitled / not entitled / anonymous / wrong method.
import assert from 'node:assert/strict'
import {existsSync, readFileSync} from 'node:fs'
import {handlePack} from './pack.mjs'

const json = (data, status=200, headers={}) => Response.json(data, {status, headers:{'Cache-Control':'no-store', ...headers}})
const url = new URL('https://eli.example/api/pack')
const call = (account, method='GET') => handlePack(new Request(url, {method}), {}, url, account, {json})
const built = existsSync(new URL('./studio-pack.json', import.meta.url))

for (const account of [{customer:'cus_1', active:true, plan:'month'}, {customer:'cus_2', active:true, plan:'lifetime'},
                       {customer:'beta_0123456789', active:true, plan:'beta'}]) {
  const r = await call(account)
  assert.equal(r.headers.get('Cache-Control'), 'private, no-store')
  if (!built) { assert.equal(r.status, 503); continue }
  assert.equal(r.status, 200, account.plan)
  const body = await r.json(), src = JSON.parse(readFileSync(new URL(existsSync(new URL('../assets/plugins/studio.json',import.meta.url))?'../assets/plugins/studio.json':'./studio-pack.json', import.meta.url)))
  assert.deepEqual(body, src)
  assert.equal(Object.keys(body.plugins).length, 90)
}
for (const account of [{customer:'cus_3', active:false, plan:null}, {customer:'beta_abcdefabcd', active:false, plan:'beta'}, null, undefined]) {
  const r = await call(account)
  assert.equal(r.status, 403)
  assert.equal(r.headers.get('Cache-Control'), 'private, no-store')
  const body = await r.json()
  assert.equal(body.upgrade, true)
  assert.ok(body.error && !('plugins' in body))
}
for (const method of ['POST', 'PUT', 'DELETE', 'HEAD']) {
  const r = await call({customer:'cus_1', active:true, plan:'month'}, method)
  assert.equal(r.status, 405, method)
  assert.equal(r.headers.get('Allow'), 'GET')
}
console.log('PASS pack: entitled 200 (month, lifetime, beta)' + (built ? '' : ' [503: run node build.mjs first]') + ', inactive/anonymous 403 upgrade, non-GET 405')
