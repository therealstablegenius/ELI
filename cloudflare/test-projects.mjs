import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {mkdtempSync, rmSync, writeFileSync, readFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {handleProjects} from './projects.mjs'
import {setupCloud} from './cloud.mjs'

const digest = bytes => createHash('sha256').update(bytes).digest('hex')
class Bucket {
  objects = new Map()
  lists = 0
  async put(key, value, {onlyIf, sha256}={}) {
    const bytes = Buffer.from(await new Response(value).arrayBuffer())
    const etag = digest(bytes)
    if (key.endsWith('/heads.json')) {
      if (this.beforeCAS) await this.beforeCAS()
      if (this.crash) throw Error('Simulated crash')
      const old = this.objects.get(key)
      if (onlyIf instanceof Headers) {
        assert.equal(onlyIf.get('If-None-Match'), '*')
        if (old) return null
      } else if (old.etag !== onlyIf.etagMatches) return null
    } else {
      assert.ok(value instanceof ReadableStream)
      if (etag !== sha256) throw Error('SHA-256 mismatch')
    }
    this.objects.set(key,{bytes, etag})
    if (this.ambiguous && onlyIf) throw Error('CAS response lost')
    return {etag, size:bytes.length}
  }
  async get(key, {range}={}) {
    const item = this.objects.get(key)
    if (!item) return null
    const bytes = range ? item.bytes.subarray(0, range.length) : item.bytes
    return {etag:item.etag, body:bytes, json:()=>JSON.parse(bytes), text:()=>bytes.toString()}
  }
  async list({prefix,limit}) {
    this.lists++
    assert.match(prefix, /^u\/(cus_\w+|beta_[0-9A-F]{10}_[0-9A-F]{32})\/p\/$/)
    const objects = [...this.objects.keys()].filter(k=>k.startsWith(prefix)).slice(0,limit).map(key=>({key,uploaded:new Date(0)}))
    return {objects,truncated:false}
  }
  async delete(keys) { for (const k of keys) this.objects.delete(k) }
}
const owner = {customer:'cus_one', active:true}, other = {customer:'cus_two', active:true}
const lapsed = {...owner, active:false}
const body = JSON.stringify({version:1,samples:[]})
const bucket = new Bucket(), env = {PROJECTS:bucket, ELI_CLOUD_KEEP:2}
async function call(method, path, status, {user=owner, data=body, base=0, config=env, headers={}}={}) {
  const url = new URL('https://eli.test/api/projects'+path)
  const req = new Request(url, {method, headers:{
    'If-Match':'"'+base+'"', 'Content-Length':String(Buffer.byteLength(data)), 'Content-Type':'application/json',
    'X-SHA256':digest(data), 'X-Project-Title':'Beat', 'X-Schema-Version':'1', ...headers
  }, body:method==='PUT'?data:undefined})
  const res = await handleProjects(req,config,url,user,{json:(d,status,headers)=>Response.json(d,{status,headers})})
  assert.equal(res.headers.get('Cache-Control'),'private, no-store')
  if (status) assert.equal(res.status,status,method+' '+path+': '+await res.clone().text())
  return res
}
const result = async (...args) => (await call(...args)).json()
for (const [method,path] of [['GET',''],['GET','/a'],['GET','/a/revisions'],['PUT','/a'],['DELETE','/a']]) {
  assert.equal((await result(method,path,501,{config:{}})).error,'Cloud projects are not enabled')
  await call(method,path,401,{user:null})
}
for (const path of ['/x%2Fy','/x%5Cy','/%2e%2e%2fother','/a/other','/a/','/'+ 'a'.repeat(65),'X','/a.b'])
  await call('PUT',path,404)
await call('PUT','/a',401,{user:{customer:'cus_a/../b',active:true}})
await call('POST','/a',405)
await call('DELETE','',405)
await call('PUT','/a',403,{user:lapsed})
await call('PUT','/a',403,{user:{...other,active:false}})
for (const [status,headers] of [
  [411,{'Content-Length':''}], [400,{'Content-Length':'2'}], [413,{'Content-Length':String(51*1024**2)}],
  [415,{'Content-Type':'text/plain'}], [415,{'Content-Encoding':'gzip'}],
  [400,{'X-SHA256':'bad'}], [400,{'X-SHA256':'0'.repeat(64)}],
  [400,{'X-Project-Title':'<script>'}], [400,{'X-Schema-Version':'2'}], [400,{'If-Match':'*'}]
]) await call('PUT','/a',status,{headers})
await call('PUT','/a',400,{data:'{"version":2}'})
assert.equal(bucket.objects.size,0)
const first = await result('PUT','/a',200)
assert.equal(first.revision,1)
assert.equal(first.schema_version,1)
assert.deepEqual((await result('GET','',200,{user:lapsed})).projects,[first])
assert.equal((await result('GET','',200,{user:other})).projects.length,0)
for (const path of ['/a','/a?rev=1','/a/revisions','/a?customer=cus_one'])
  await call('GET',path,404,{user:other})
await call('DELETE','/a',404,{user:other})
await call('GET','/a?rev=-1',400)
await call('GET','/a?rev=2',404)
await call('PUT','/a',409,{base:999})
const clash = await result('PUT','/a',409)
assert.equal(clash.error,'conflict')
assert.equal(clash.head.revision,1)
const second = await result('PUT','/a',200,{base:clash.head.revision,data:'{"version":1,"bpm":88}'})
assert.equal(second.revision,2)
assert.equal(await (await call('GET','/a?rev=1',200,{user:lapsed})).text(),body)
assert.deepEqual((await result('GET','/a/revisions',200,{user:lapsed})).revisions,[second,first].map(({id,...v})=>v))
await call('DELETE','/a',409,{base:1,user:lapsed})
await call('PUT','/b',413,{config:{...env,ELI_CLOUD_COUNT:1}})
await call('PUT','/b',413,{config:{...env,ELI_CLOUD_QUOTA_MB:1},data:body.padEnd(1024**2)})

// Both immutable payloads must exist before either writer can publish.
async function race(path, base) {
  let release, n=0
  const barrier = new Promise(resolve=>{release=resolve})
  bucket.beforeCAS = async () => { if (++n===2) release(); await barrier }
  const writes = [90,110].map(bpm=>JSON.stringify({version:1,bpm}))
  const responses = await Promise.all(writes.map(data=>call('PUT',path,null,{base,data})))
  delete bucket.beforeCAS
  assert.deepEqual(responses.map(r=>r.status).sort(),[200,409])
  const winner = responses.findIndex(r=>r.ok)
  assert.equal(await (await call('GET',path,200)).text(),writes[winner])
  assert.equal((await responses[1-winner].json()).head.revision,base+1)
}
await race('/a',2)
await call('GET','/a?rev=1',404)
assert.equal(bucket.objects.size,3)
assert.equal(bucket.lists,1)
const info = await result('GET','',200)
assert.equal(info.quota.used,second.size+info.projects[0].size)
await call('DELETE','/a',200,{user:lapsed,base:3})
assert.equal(bucket.objects.size,1)
await call('GET','/a',404)
bucket.objects.clear()
bucket.crash=true
await call('PUT','/crash',503)
assert.equal(bucket.objects.size,1)
await call('GET','/crash',404)
bucket.crash=false
await race('/new',0)
assert.equal(bucket.objects.size,2)
bucket.ambiguous=true
const retry = {base:1,headers:{'X-Op-Id':'retry-123'}}
const lost = await result('PUT','/new',503,retry)
assert.equal(lost.project_id,'new')
assert.equal(lost.revision,1)
assert.equal(lost.op_id,'retry-123')
bucket.ambiguous=false
assert.equal((await result('PUT','/new',200,retry)).revision,2)
await call('PUT','/new',409,{...retry,data:'{"version":1,"bpm":91}'})
assert.equal(bucket.objects.size,3)
assert.equal(await (await call('GET','/new',200)).text(),body)
const invitation = 'beta_123ABCDEF0', claim = 'A'.repeat(32)
const beta = {customer:invitation+'_'+claim,plan:'beta',active:true,expires:Math.floor(Date.now()/1000)+3600}
const expired = {...beta,active:false,expires:1}
for (const customer of [invitation, 'beta_123abcdef0_'+claim, 'beta_123ABCDEF_'+claim, 'beta_123ABCDEF00_'+claim,
    invitation+'_'+claim.toLowerCase(), beta.customer.slice(0,-1), beta.customer+'F', beta.customer+'/'])
  await call('GET','',401,{user:{...beta,customer}})
await call('PUT','/beta-song',200,{user:beta})
await call('GET','/beta-song',404,{user:{...owner,customer:'cus_123ABCDEF0'}})
await call('GET','/beta-song',404,{user:{...beta,customer:'beta_123ABCDEF1_'+claim}})
// Redeeming the same invitation twice must not share reads, writes, quota or deletion.
const peer = {...beta,customer:invitation+'_'+'B'.repeat(32)}
const empty = await result('GET','',200,{user:peer})
assert.deepEqual(empty.projects,[])
assert.equal(empty.quota.used,0)
await call('GET','/beta-song',404,{user:peer})
await call('GET','/beta-song/revisions',404,{user:peer})
await call('DELETE','/beta-song',404,{user:peer,base:1})
await call('PUT','/beta-song',409,{user:peer,base:1})
const peerData = '{"version":1,"bpm":95}'
await call('PUT','/beta-song',200,{user:peer,data:peerData})
assert.equal((await result('GET','',200,{user:expired})).projects.length,1)
assert.equal(await (await call('GET','/beta-song?rev=1',200,{user:expired})).text(),body)
await call('GET','/beta-song/revisions',200,{user:expired})
await call('PUT','/beta-song',403,{user:expired,base:1})
await call('PUT','/beta-song',403,{user:{...expired,active:true},base:1})
await call('DELETE','/beta-song',200,{user:expired,base:1})
await call('GET','/beta-song',404,{user:beta})
assert.equal(await (await call('GET','/beta-song',200,{user:peer})).text(),peerData)
console.log('Cloud routes, tenancy, quota, checksums, retention, recovery and concurrent writes passed')

const cwd = process.cwd(), tmp = mkdtempSync(join(tmpdir(),'eli-cloud-'))
try {
  process.chdir(tmp)
  writeFileSync('wrangler.jsonc','{}')
  const calls=[], answers=['','CREATE']
  const opts = {ask:()=>answers.shift(),exec:args=>calls.push(args),SetupError:Error}
  await setupCloud(opts)
  assert.deepEqual(calls,[['r2','bucket','create','eli-v53-studio-projects'],['deploy','--dry-run','--config','wrangler.cloud.jsonc']])
  assert.equal(JSON.parse(readFileSync('wrangler.cloud.jsonc')).r2_buckets[0].binding,'PROJECTS')
  assert.equal(readFileSync('wrangler.jsonc','utf8'),'{}')
  await assert.rejects(setupCloud(opts),/Review/)
} finally { process.chdir(cwd); rmSync(tmp,{recursive:true}) }
