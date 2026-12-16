import { DatabaseSync } from 'node:sqlite'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import assert from 'node:assert/strict'
import worker,{verifyAccess} from './worker.mjs'
import { serve } from './service.mjs'
import { validProject } from './validate.mjs'
const html=readFileSync('public/index.html','utf8')
assert(html.includes('assets/eli-cover.webp') && html.includes('meta name=eli-saas'))
const extract=(from,to)=>html.slice(html.indexOf(from),html.indexOf(to,html.indexOf(from)))
// Run the shipping kit synthesizer, WAV encoder and project serializer with in-memory PCM.
const snapshot=runInNewContext(
  extract('const $ = (id)','let reversed =') + extract('function wav(b)','function download(') +
  extract('function encode(b)','async function api(') + extract('const trackDefaults=', 'const escapeLabel=') +
  'let bank=0,banks=[pads],lanes=[patterns],song=[0],songOn=false,sensitivity=15,gap=80,vocals=[],clips=[],beatGain=85,quant=100,raw=[];function boot(){};JSON.stringify(snapshot())',
  {btoa,document:{querySelector(){return true}},window:{AudioContext:class{
    state='running'
    createBuffer(numberOfChannels,length,sampleRate){const pcm=new Float32Array(length);return {numberOfChannels,length,sampleRate,getChannelData:()=>pcm}}
  }}})
const project=JSON.parse(snapshot)
assert(validProject(project))
assert.equal(project.samples.length,16)
assert.equal(validProject({...project,bpm:999}),false)
assert.equal(validProject({...project,samples:['not audio']}),false)
const db=new DatabaseSync(':memory:')
db.exec(readFileSync('migrations/0001_accounts.sql','utf8'))
const objects=new Map()
const env={
  DB:{prepare(sql){const st=db.prepare(sql);return {bind(...args){return {
    first:()=>st.get(...args),run:()=>st.run(...args),all:()=>({results:st.all(...args)})
  }}}}},
  BUCKET:{put:(k,b)=>objects.set(k,b),get:k=>objects.has(k)?{body:objects.get(k)}:null,delete:k=>objects.delete(k)}
}
const origin='https://studio.test', alice={userId:'alice',email:'a@example.test'},bob={userId:'bob',email:'b@example.test'}
function send(user,path='session',method='GET',body=undefined,headers={}){
  return serve(new Request(origin+'/api/eli/'+path,{method,body,headers:{
    Origin:origin,'x-eli-client':'studio','x-eli-name':'First loop','Content-Type':'application/json',...headers
  }}),env,user)
}
const session=async(user,force=false)=>(await send(user,'session'+(force?'?refresh=1':''))).json()
const match=n=>({'If-Match':'"'+n+'"'})
assert.equal((await session(null)).signedIn,false)
assert.equal((await send(null,'projects','POST',snapshot)).status,401)
assert.equal((await send(alice,'projects','POST',snapshot,{Origin:'https://elsewhere.test'})).status,403)
assert.equal((await send(alice,'projects','POST','{}')).status,422)
assert.equal((await send(alice,'projects','POST',snapshot,{'X-ELI-Name':'<invalid>'})).status,422)
assert.equal((await send(alice,'checkout','POST')).status,409)
assert.equal((await session(alice)).tracks,16)
const pro={...project,mixer:{...project.mixer,limit:64}}
const studio=JSON.stringify(pro)
assert.equal((await send(alice,'projects','POST',studio)).status,403)
const create=await send(alice,'projects','POST',snapshot)
assert.equal(create.status,201)
const first=await create.json()
const path='projects/'+first.id
assert.equal((await session(bob)).projects.length,0)
for(const method of ['GET','DELETE','PUT']) assert.equal((await send(bob,path,method,undefined,match(1))).status,404)
assert.equal(await (await send(alice,path)).text(),snapshot)
assert.equal((await send(alice,path,'PUT',snapshot,match(1))).status,200)
assert.equal((await send(alice,path,'PUT',snapshot,match(1))).status,409)
assert.equal((await send(alice,path,'DELETE',undefined,match(1))).status,409)
assert.equal((await session(alice)).projects[0].revision,2)
assert.equal(objects.size,1)
for(let x=1;x<5;x++)assert.equal((await send(alice,'projects','POST',snapshot)).status,201)
assert.equal((await send(alice,'projects','POST',snapshot)).status,409)
assert.equal((await send(alice,path,'DELETE',undefined,match(2))).status,200)
assert.equal((await send(alice,path)).status,404)
assert.equal(objects.size,4)
console.log('PASS real ELI kit, cloud save and reload, owner isolation, quota, stale revisions, validation and deletion.')
env.ELI_STRIPE_KEY='mock';env.ELI_STRIPE_PRICE='price_test'
let state='',customers=0,checkouts=0
global.fetch=async(url,opt)=>{
  const path=new URL(url).pathname
  if(path==='/v1/customers'){customers++;return Response.json({id:'cus_alice'})}
  if(path==='/v1/subscriptions')return Response.json({data:state?[{status:state,customer:'cus_alice',items:{data:[{price:{id:'price_test'}}]}}]:[]})
  if(path==='/v1/checkout/sessions' && opt.method==='GET')return Response.json({data:checkouts?[{mode:'subscription',metadata:{eli_price:'price_test'},url:'https://checkout.stripe.com/test'}]:[]})
  if(path==='/v1/checkout/sessions'){checkouts++;assert.equal(opt.body.get('customer'),'cus_alice');return Response.json({url:'https://checkout.stripe.com/test'})}
  if(path==='/v1/billing_portal/sessions')return Response.json({url:'https://billing.stripe.com/test'})
  throw Error(path)
}
for(let k=0;k<2;k++)assert.equal((await send(alice,'checkout','POST')).status,200)
assert.equal(customers,1);assert.equal(checkouts,1)
state='active'
assert.equal((await session(alice,true)).tracks,64)
assert.equal((await send(alice,'checkout','POST')).status,409)
assert.equal((await send(alice,'portal','POST')).status,200)
assert.equal((await session(bob)).tracks,16)
const paid=await send(alice,'projects','POST',studio)
assert.equal(paid.status,201)
const proPath='projects/'+(await paid.json()).id
state='canceled'
assert.equal((await session(alice,true)).tracks,16)
assert.equal((await send(alice,proPath,'PUT',studio,match(1))).status,403)
assert.equal(await (await send(alice,proPath)).text(),studio)
console.log('PASS simulated Stripe customer, duplicate checkout prevention, Studio unlock, downgrade and backup access.')
const rsa={name:'RSASSA-PKCS1-v1_5',hash:'SHA-256'}
const pair=await crypto.subtle.generateKey({...rsa,modulusLength:2048,publicExponent:new Uint8Array([1,0,1])},true,['sign','verify'])
const jwk=await crypto.subtle.exportKey('jwk',pair.publicKey)
env.ELI_ACCESS_TEAM='test';env.ELI_ACCESS_AUD='example'
global.fetch=async()=>Response.json({keys:[{...jwk,kid:'key'}]})
const b64=x=>Buffer.from(JSON.stringify(x)).toString('base64url')
const sign=async claims=>{
  const data=b64({kid:'key',alg:'RS256'})+'.'+b64({sub:'id',email:alice.email,iss:'https://test.cloudflareaccess.com',aud:['example'],exp:Date.now()/1000+60,...claims})
  return data+'.'+Buffer.from(await crypto.subtle.sign(rsa,pair.privateKey,Buffer.from(data))).toString('base64url')
}
const token=await sign({})
assert.equal((await verifyAccess(token,env)).email,alice.email)
for(const claims of [{exp:1},{aud:['different']},{iss:'https://other.test'}])assert.equal(await verifyAccess(await sign(claims),env),null)
assert.equal(await verifyAccess('bad.'+token,env),null)
const route=async(p,headers)=>worker.fetch(new Request(origin+p,{headers}),env)
assert.equal((await (await route('/api/eli/session',{'oai-authenticated-user-id':'alice','oai-authenticated-user-email':alice.email})).json()).signedIn,false)
const login=await route('/account',{'cf-access-jwt-assertion':token})
assert.equal(login.status,303)
assert.equal((await (await route('/api/eli/session',{cookie:login.headers.get('set-cookie').split(';')[0]})).json()).signedIn,true)
console.log('PASS independent Access token, issuer, signature, audience, expiry and sign-in tests.')
