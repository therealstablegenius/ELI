// No network or Wrangler commands. Both the Worker and setup use this Stripe fixture.
import assert from 'node:assert/strict'
import {createHmac} from 'node:crypto'
import {registerHooks} from 'node:module'
import {spawnSync} from 'node:child_process'
import {fileURLToPath} from 'node:url'
import worker, {mintBeta, restoreKey, stripe} from './worker.mjs'
import {amounts, products, register, webhookURL, matches, revoke} from './setup.mjs'

const origin = 'https://studio.test'
const env = {ASSETS:{fetch:() => new Response('static')}}
const id = 'cus_AbC0zDEF9', email = 'buyer+test@example.org'
const buyer = {id, email, metadata:{}, livemode:false}, other = {id:'cus_other', email, livemode:false}
const customers = [buyer, other]
const charge = {id:'ch_abc', amount:49900, amount_refunded:0, paid:true, disputed:false, refunded:false,
  customer:id, payment_intent:'pi_abc'}
const sub = (status='active', price='price_month') => ({
  id:'sub_abc', status, items:{data:[{price:{id:price}, current_period_end:23456}]}, cancel_at_period_end:true
})
let subs = [], others = [], outage = false, session, checkout, missing = false
let created = 0, updates = 0, requests = 0, pricesRead = 0
const priceList = [], endpoints = [], unexpected = []
const api = (...args) => stripe('test', ...args)
const page = data => Response.json({data, has_more:false})

global.fetch = async (url, options) => {
  try { return await mock(url,options) }
  catch (error) { unexpected.push(error.message); console.error(error); throw error }
}
async function mock(url,options) {
  requests++
  const u = new URL(url), path = u.pathname.slice(4), q = u.searchParams, form = options.body
  assert.equal(u.origin,'https://api.stripe.com')
  assert.equal(options.headers.Authorization,'Bearer test')
  assert.equal(options.headers['Stripe-Version'],'2026-11-18.endive')
  assert.equal(options.redirect,'error')
  assert.match(u.pathname,/^\/v1\//)
  assert.equal(options.method,form ? 'POST' : 'GET')
  const query = entries => assert.deepEqual([...q],Object.entries(entries))
  const params = entries => { query({}); assert.deepEqual([...form].sort(),Object.entries(entries).sort()) }
  if (!['prices','products','customers','subscriptions','checkout/sessions','webhook_endpoints'].includes(path)
      && !path.startsWith('checkout/sessions/')) query({})
  if (outage) return Response.json({error:'Private Stripe failure detail'}, {status:500})
  if (path === 'prices' && !form) {
    const lookup = q.get('lookup_keys[]')
    assert.match(lookup,/^eli_studio_(month|year|lifetime)$/)
    query({'lookup_keys[]':lookup})
    return page(priceList.filter(p => p.lookup_key === lookup))
  }
  if (path === 'products' && !form) { query({active:'true',limit:'100'}); return page([]) }
  if (path === 'products' && form) {
    params({name:'ELI Studio'})
    created++
    return Response.json({id:'prod_eli'})
  }
  if (path === 'products/prod_eli' && !form) return Response.json({id:'prod_eli', active:true, name:'ELI Studio'})
  if (path === 'prices' && form) {
    const interval = form.get('recurring[interval]')
    const alias = interval || 'lifetime'
    params({product:'prod_eli',currency:'usd',unit_amount:String(amounts[alias]),lookup_key:'eli_studio_'+alias,
      ...(interval ? {'recurring[interval]':interval} : {})})
    const price = {...Object.fromEntries(form), id:'price_' + alias,
      active:true, recurring:interval && {interval}, unit_amount:Number(form.get('unit_amount'))}
    priceList.push(price)
    return Response.json(price)
  }
  if (path.startsWith('prices/') && !form) {
    pricesRead++
    if (path === 'prices/price_bad') return Response.json({error:{code:'resource_missing'}},{status:404})
    const price = priceList.find(p => p.id === path.slice(7))
    assert.ok(price)
    return Response.json(price)
  }
  if (path === 'webhook_endpoints' && form) {
    params({url:origin+'/api/webhook','enabled_events[0]':'checkout.session.completed',
      'enabled_events[1]':'checkout.session.async_payment_succeeded',
      'enabled_events[2]':'charge.refunded','enabled_events[3]':'charge.dispute.created'})
    endpoints.push({url:form.get('url')})
    return Response.json({secret:'whsec_fixture'})
  }
  if (path === 'webhook_endpoints') { query({limit:'100'}); return page(endpoints) }
  if (path === 'customers' && !form) { query({email,limit:'100'}); return page(customers.filter(c => c.email === q.get('email'))) }
  if (path === 'customers/' + id) {
    if (missing) return Response.json({error:{code:'resource_missing'}},{status:400})
    if (form?.has('metadata[eli_key_epoch]')) {
      params({'metadata[eli_key_epoch]':'1'})
      buyer.metadata.eli_key_epoch = '1'
    } else if (form) {
      updates++
      const active = form.get('metadata[eli_lifetime]') === '1'
      params({'metadata[eli_lifetime]':active?'1':'','metadata[eli_lifetime_payment]':active?'pi_abc':''})
      buyer.metadata.eli_lifetime = active ? '1' : ''
      buyer.metadata.eli_lifetime_payment = active ? 'pi_abc' : ''
    }
    return Response.json(buyer)
  }
  if (path === 'customers/cus_gone' && !form) return Response.json({}, {status:404})
  if (path === 'subscriptions' && !form) {
    query({customer:q.get('customer'),status:'all',limit:'100'})
    if (q.get('customer') === id) return page(subs)
    if (q.get('customer') === other.id) return page(others)
  }
  if (path === 'subscriptions/sub_abc' && form) {
    params({cancel_at_period_end:'true'})
    subs[0].cancel_at_period_end = true
    return Response.json(subs[0])
  }
  if (path === 'charges/ch_abc' && !form) return Response.json(charge)
  if (path === 'checkout/sessions' && !form) { query({payment_intent:'pi_abc'}); return page([session]) }
  if (path === 'checkout/sessions' && form) {
    checkout = Object.fromEntries(form)
    assert.equal(options.headers['Idempotency-Key'],'eli-checkout-'+checkout.client_reference_id)
    const payment = checkout.mode === 'payment'
    const known = checkout.customer === id
    params({mode:payment?'payment':'subscription', allow_promotion_codes:'true',
      'line_items[0][price]':payment?'price_lifetime':known?'price_year':'price_month',
      'line_items[0][quantity]':'1',client_reference_id:checkout.client_reference_id,
      success_url:origin+'/api/return?session_id={CHECKOUT_SESSION_ID}', cancel_url:origin+'/',
      ...(known ? {customer:id} : payment ? {customer_creation:'always'} : {'subscription_data[trial_period_days]':'7'}),
      ...(!known && !payment ? {payment_method_collection:'always'} : {}),
      integration_identifier:'eli_studio_bzkthqxw'})
    session = {
      id:'cs_test_abc', status:'complete', customer:id, mode:checkout.mode, payment_status:'paid',
      client_reference_id:checkout.client_reference_id, payment_intent:payment ? {id:'pi_abc',latest_charge:charge} : null,
      line_items:{data:[{price:{id:checkout['line_items[0][price]']}}]}
    }
    return Response.json({url:'https://checkout.stripe.com/test'})
  }
  if (path === 'checkout/sessions/cs_test_abc' && !form) {
    assert.deepEqual([...q],[['expand[]','line_items'],['expand[]','payment_intent.latest_charge']])
    return Response.json(session)
  }
  if (path === 'billing_portal/sessions' && form) {
    params({customer:id,return_url:origin+'/'})
    return Response.json({url:'https://billing.stripe.com/test'})
  }
  assert.fail('Unexpected Stripe route: '+path)
}

const send = async (path, status=200, cookie='', data, headers={}) => {
  const method = /^(plan|return\?)/.test(path) ? 'GET' : 'POST'
  const req = new Request(origin + '/api/' + path, {method, headers:{Origin:origin, Cookie:cookie, ...headers},
    body:typeof data === 'string' ? data : JSON.stringify(data)})
  const response = await worker.fetch(req, env)
  assert.equal(response.status, status, path + ' returned ' + response.status + ', expected ' + status)
  assert.equal(response.headers.get('Cache-Control'), 'no-store')
  assert.equal(response.headers.get('Access-Control-Allow-Origin'), null)
  assert.equal(response.headers.get('X-Content-Type-Options'), 'nosniff')
  assert.equal(response.headers.get('X-Frame-Options'), 'DENY')
  assert.equal(response.headers.get('Content-Security-Policy'), "default-src 'none'; frame-ancestors 'none'")
  assert.equal(response.headers.get('Strict-Transport-Security'), 'max-age=31536000')
  return response
}
const get = async (...args) => (await send(...args)).json()
const cookieOf = r => r.headers.getSetCookie()[0].split(';')[0]
const back = 'return?session_id=cs_test_abc'

// Isolate dispatch tests from the optional implementations and their bindings.
const hooks = registerHooks({
  resolve(name, context, next) {
    if (!['./pack.mjs','./projects.mjs'].includes(name)) return next(name,context)
    const handler = name === './pack.mjs' ? 'handlePack' : 'handleProjects'
    const source = 'export function '+handler+'(req, env, url, account, {json}) {' +
      'return json({handler:"'+handler+'",account,method:req.method,path:url.pathname}) }'
    return {shortCircuit:true,url:'data:text/javascript,'+encodeURIComponent(source)}
  }
})
const dispatcher = (await import('./worker.mjs?dispatch-test')).default
hooks.deregister()
async function dispatch(path,method,cookie,expected,requestOrigin=origin) {
  const request = new Request(origin + path,{method,headers:{Cookie:cookie,Origin:requestOrigin}})
  const r = await dispatcher.fetch(request,env)
  assert.equal(r.status,expected)
  assert.equal(r.headers.get('Cache-Control'),'no-store')
  return r.json()
}
await dispatch('/api/projects','DELETE','',503)
await dispatch('/api/pack','GET','',503)

assert.equal(await (await worker.fetch(new Request(origin), env)).text(), 'static')
assert.deepEqual(await get('plan'), {tracks:16, ready:false})
for (const path of ['checkout','portal','key','restore','signout','webhook',back])
  assert.deepEqual(await get(path,503), {error:'Billing disabled'})
assert.equal(requests,0)

// Exercise the real beta CLI with a local fake Wrangler. Never run a deployment.
const licenseSecret = 'beta-fixture-'.repeat(4)
const runBeta = (viaEnv,install=false,existing=false,rotate=false) => {
  const stub = [
    "import child from 'node:child_process'; import {syncBuiltinESMExports} from 'node:module'",
    "import {pathToFileURL} from 'node:url'; import assert from 'node:assert/strict'",
    "const expected = process.env.ELI_LICENSE_SECRET",
    "child.spawnSync = (_, args, options) => {",
    "assert.equal(options.env.ELI_LICENSE_SECRET,undefined)",
    "if (args[2] === 'list') {",
    "assert.deepEqual(args.slice(1),['secret','list','--format','json'])",
    "return {status:0,stdout:JSON.stringify(" + (existing ? "[{name:'ELI_LICENSE_SECRET'}]" : "[]") + ")} }",
    "assert.deepEqual(args.slice(1,3), ['secret','put'])",
    "console.log('Mock put:',args[3])",
    "assert.equal(options.input,args[3]==='ELI_LICENSE_SECRET'?expected:'1')",
    "return {status:0} }",
    "syncBuiltinESMExports(); await import(pathToFileURL(process.argv[1]).href)"
  ].join('\n')
  const result = spawnSync(process.execPath, ['--input-type=module','-e',stub,
    fileURLToPath(new URL('./setup.mjs',import.meta.url)), 'beta','--host',origin,'--count','2','--days','3',
    ...(install ? ['--install'] : []), ...(rotate ? ['--rotate-secret'] : [])], {
    env:viaEnv ? {ELI_LICENSE_SECRET:licenseSecret} : {}, input:viaEnv ? '' : licenseSecret+'\n', encoding:'utf8'
  })
  assert.equal((result.stdout+result.stderr).includes(licenseSecret),false)
  if (existing && !rotate) {
    assert.equal(result.status,1)
    assert.match(result.stderr,/ELI_LICENSE_SECRET already exists/)
    assert.equal(result.stdout,'')
    return
  }
  assert.equal(result.status,0,result.stderr)
  if (existing && rotate) assert.match(result.stderr,/WARNING: REPLACING ELI_LICENSE_SECRET/)
  assert.equal(result.stdout.includes('Saved ELI_LICENSE_SECRET'),install)
  assert.equal(result.stdout.includes('Saved ELI_BETA'),install)
  const lines = result.stdout.split('\n').filter(line => line.startsWith('ID:'))
  assert.equal(lines.length,2)
  for (const line of lines) {
    const [,id,,date,,code,,url] = line.split(' ')
    assert.match(id,/^[A-F0-9]{10}$/)
    assert.ok(Date.parse(date) >= Date.now() + 3*86400000 - 1000)
    assert.match(code,/^ELIB-[A-Z2-7]{12}-[A-F0-9]{24}$/)
    assert.equal(url,origin+'/?beta='+code)
  }
}
runBeta(false)
runBeta(true,true)
runBeta(true,true,true)
runBeta(true,true,true,true)
const beta = await mintBeta(licenseSecret,7)
const betaBody = {code:beta.code}
await send('beta',404,'',betaBody)
Object.assign(env,{ELI_BETA:'1',ELI_LICENSE_SECRET:licenseSecret})
assert.deepEqual((await get('plan')).beta,{enabled:true})
await send('beta',403,'',betaBody,{Origin:'https://elsewhere.test'})
await send('beta',403,'',{code:beta.code.slice(0,-1)+(beta.code.endsWith('A')?'B':'A')})
await send('beta',403,'',{code:(await mintBeta(licenseSecret+'x',7)).code})
const redeemed = await send('beta',200,'',{code:beta.code.toLowerCase().replaceAll('-',' ')})
const betaStatus = await redeemed.json()
assert.deepEqual([betaStatus.ready,betaStatus.active,betaStatus.plan,betaStatus.tracks,betaStatus.expires],
  [false,true,'beta',64,beta.expires])
const [access,reader] = redeemed.headers.getSetCookie().map(v=>v.split(';')[0])
const betaCookie = access+'; '+reader
const tenant = (await dispatch('/api/projects','GET',betaCookie,200)).account.customer
assert.match(tenant,new RegExp('^beta_'+beta.id+'_[0-9A-F]{32}$'))
for (const prior of [betaCookie,access,reader]) {
  const reopened = await send('beta',200,prior,betaBody)
  assert.equal((await reopened.json()).expires,beta.expires)
  assert.deepEqual(reopened.headers.getSetCookie().map(v=>v.split(';')[0]),[access,reader])
}
const otherInvite = await mintBeta(licenseSecret,5)
const switched = cookieOf(await send('beta',200,betaCookie,{code:otherInvite.code}))
assert.match((await dispatch('/api/projects','GET',switched,200)).account.customer,
  new RegExp('^beta_'+otherInvite.id+'_[0-9A-F]{32}$'))
const untrusted = cookieOf(await send('beta',200,access+'x',betaBody))
assert.notEqual((await dispatch('/api/projects','GET',untrusted,200)).account.customer,tenant)
const second = cookieOf(await send('beta',200,'',betaBody))
const secondTenant = (await dispatch('/api/projects','GET',second,200)).account.customer
assert.notEqual(secondTenant,tenant)
assert.equal((await dispatch('/api/projects','GET',access.replace(tenant.slice(5),secondTenant.slice(5)),200)).account,null)
assert.deepEqual(await get('plan',200,betaCookie),betaStatus)
assert.equal((await get('plan',200,access+'x')).active,false)
assert.equal((await get('plan',200,reader)).active,false)
for (const path of ['/api/projects','/api/pack']) {
  assert.deepEqual((await dispatch(path,'GET',betaCookie,200)).account,
    {customer:tenant,active:true,plan:'beta',beta:true,expires:beta.expires})
}
env.ELI_BETA_REVOKED = 'ABCDEF1234, '+beta.id.toLowerCase()
await send('beta',403,'',betaBody)
assert.equal((await dispatch('/api/projects','GET',betaCookie,200)).account,null)
assert.equal((await dispatch('/api/projects','GET',second,200)).account,null)
delete env.ELI_BETA_REVOKED
env.ELI_BETA_UNTIL = '2020-01-01'
await send('beta',403,'',betaBody)
assert.equal((await get('plan',200,betaCookie)).active,false)
delete env.ELI_BETA_UNTIL
const clock = Date.now
try {
  Date.now = () => beta.expires*1000
  await send('beta',403,'',betaBody)
  await send('beta',403,betaCookie,betaBody)
  await send('beta',403,reader,betaBody)
  assert.equal((await get('plan',200,betaCookie)).tracks,16)
  assert.deepEqual((await dispatch('/api/projects','GET',reader,200)).account,
    {customer:tenant,active:false,plan:'beta',beta:true,expires:beta.expires})
} finally { Date.now = clock }
const betaLogout = await send('signout',200,betaCookie)
for (const name of ['__Host-eli','__Host-eli-beta','__Host-eli-beta-read'])
  assert.ok(betaLogout.headers.getSetCookie().some(value=>value.startsWith(name+'=; Max-Age=0')))
Object.assign(env,{ELI_STRIPE_KEY:'test',ELI_STRIPE_PRICE:'price_month'})
assert.equal((await get('beta',200,'',betaBody)).ready,true)
assert.equal((await get('plan',200,betaCookie)).tracks,64)
await dispatch('/api/projects','GET',betaCookie,200)
await dispatch('/api/pack','GET',betaCookie,200)
assert.equal(requests,0)
for (const field of ['ELI_BETA','ELI_LICENSE_SECRET','ELI_STRIPE_KEY','ELI_STRIPE_PRICE']) delete env[field]
console.log('Beta CLI, signed links, expiry, revocation, signout and extension dispatch without Stripe passed')


// Provisioning can resume after setup; it never creates duplicates or replaces prices.
const ids = await products(api, amounts)
assert.deepEqual(ids, {ELI_STRIPE_PRICE:'price_month', ELI_STRIPE_PRICE_YEAR:'price_year', ELI_STRIPE_PRICE_LIFETIME:'price_lifetime'})
assert.deepEqual(await products(api, amounts), ids)
assert.equal(created,1)
assert.deepEqual(priceList.map(p => p.lookup_key), ['eli_studio_month','eli_studio_year','eli_studio_lifetime'])
await assert.rejects(products(api,{...amounts, year:amounts.year+100}), /does not match/)
assert.throws(() => webhookURL('http://studio.test'))
assert.throws(() => webhookURL(origin + '/not-eli'))
const endpoint = webhookURL(origin)
assert.equal(endpoint, origin + '/api/webhook')
assert.equal(await register(api, endpoint), 'whsec_fixture')
assert.equal(await register(api, endpoint), null)
assert.equal(endpoints.length,1)
await assert.rejects(matches(api,'cus_ab/other'))
assert.equal((await matches(api,id))[0].id,id)
console.log('Static assets, free mode, setup, price reuse and optional webhook registration passed')

Object.assign(env,{ELI_STRIPE_PRICE:ids.ELI_STRIPE_PRICE, ELI_STRIPE_KEY:'test'})
await send('checkout',400,'',{plan:'year'})
await send('checkout',400,'',{plan:'lifetime'})
assert.equal((await get('plan')).plans.length,0)
await send('checkout',503,'',{plan:'month'})
Object.assign(env,ids,{ELI_TRIAL_DAYS:'7'})
assert.equal((await get('plan')).plans.length,0)
await send('checkout',503,'',{plan:'lifetime'})
await send('webhook',404)
env.ELI_STRIPE_WEBHOOK = 'whsec_fixture'
assert.equal((await get('plan')).plans.length,2)
await send('checkout',400,'',{plan:'lifetime'})
env.ELI_FOUNDER_OPEN = '1'
env.ELI_TERMS_URL = 'http://example.org'
assert.equal((await get('plan')).terms_url,null)
assert.equal((await get('plan')).support_email,null)
env.ELI_TERMS_URL = 'https://example.org/terms'
env.ELI_SUPPORT_EMAIL = 'help@example.org'
const free = await get('plan')
assert.equal(free.terms_url,env.ELI_TERMS_URL)
assert.equal(free.support_email,env.ELI_SUPPORT_EMAIL)
assert.equal(free.ready,true)
assert.equal(free.customer,false)
assert.equal(free.active,false)
assert.equal(free.tracks,16)
assert.equal(free.trial_days,7)
assert.deepEqual(free.plans, Object.entries(amounts).map(([id, amount]) => ({
  id, amount, currency:'usd', interval:id === 'lifetime' ? null : id
})))
assert.equal(pricesRead,3)
for (const route of ['checkout','portal','key','restore','signout']) {
  await send(route,403,'',undefined,{Origin:'https://elsewhere.test'})
  await send(route,403,'',undefined,{Origin:''})
}
await send('key',404)
await send('portal',404)
await send('checkout',400,'',{plan:'unknown'})
await send('checkout',400,'','invalid JSON')
await send('checkout',400,'',' '.repeat(4097))
await send('missing',404)
assert.equal((await worker.fetch(new Request(origin+'/api/checkout'),env)).status,405)

const start = cookieOf(await send('checkout'))
assert.equal(checkout.mode,'subscription')
assert.equal(checkout['line_items[0][price]'],ids.ELI_STRIPE_PRICE)
assert.equal(checkout.allow_promotion_codes,'true')
assert.equal(checkout['subscription_data[trial_period_days]'],'7')
assert.equal(checkout.success_url,origin+'/api/return?session_id={CHECKOUT_SESSION_ID}')
assert.equal(checkout.cancel_url,origin+'/')
await send(back,403)
await send(back,403,start + 'x')
const reference = session.client_reference_id
session.client_reference_id = 'another-checkout'
await send(back,403,start)
session.client_reference_id = reference
await send('return?session_id=cs_test_abc%2Fother',403,start)
session.status = 'open'
await send(back,403,start)
session.status = 'complete'
session.line_items.data[0].price.id = 'price_unrelated'
await send(back,403,start)
session.line_items.data[0].price.id = 'price_month'
const returned = await send(back,303,start)
assert.equal(returned.headers.get('Location'),'/?studio=welcome')
assert.match(returned.headers.getSetCookie()[1], /__Host-eli-start=; Max-Age=0/)
assert.match(returned.headers.getSetCookie()[0], /Max-Age=31536000; Path=\/; HttpOnly; Secure; SameSite=Lax/)
const token = cookieOf(returned)
assert.match(token,/^__Host-eli=v1\.cus_AbC0zDEF9\.0\.[a-f0-9]{64}$/)
const plan = (cookie=token) => get('plan',200,cookie)
const before = requests
assert.equal((await plan(token+'a')).customer,false)
assert.equal((await plan('__Host-eli=cs_test_abc')).customer,false)
await send('restore',403,'',{key:'ELI-ABC-'+'0'.repeat(26)})
assert.equal(requests,before)
subs = [sub('trialing')]
for (const [path,method,handler] of [['/api/pack','GET','handlePack'],['/api/projects','PUT','handleProjects'],
    ['/api/projects/abc','DELETE','handleProjects']]) {
  assert.deepEqual(await dispatch(path,method,token,200),{path,method,handler,account:{customer:id,active:true,plan:'month'}})
  assert.equal((await dispatch(path,method,'',200)).account,null)
  if (method !== 'GET') await dispatch(path,method,token,403,'https://elsewhere.test')
}
outage = true
await dispatch('/api/projects/abc','DELETE',token,503)
await dispatch('/api/pack','GET',token,503)
outage = false
console.log('Pack and projects routing, account shape, origin and outage checks passed')
assert.deepEqual(await plan(), {...free, trial_days:0, customer:true, active:true, tracks:64,
  plan:'month', trialing:true, renews:23456, cancel_at_period_end:true})
await send('checkout',409,token)
assert.equal((await get('portal',200,token)).url,'https://billing.stripe.com/test')
assert.equal(pricesRead,3)
env.ELI_STRIPE_PRICE_YEAR = 'price_bad'
assert.equal((await plan()).tracks,64)
assert.equal((await plan()).plans.length,2)
await send('checkout',400,'',{plan:'year'})
env.ELI_STRIPE_PRICE_YEAR = 'price_year'
// Mint against a matching signing key and confirm the paid account takes priority.
Object.assign(env,{ELI_BETA:'1',ELI_LICENSE_SECRET:licenseSecret})
const paidCookie = cookieOf(await send('restore',200,'',{key:await restoreKey(env,id)}))
assert.equal((await get('beta',200,paidCookie,betaBody)).plan,'month')
const both = paidCookie+'; '+betaCookie
assert.equal((await plan(both)).plan,'month')
assert.equal((await dispatch('/api/projects','GET',both,200)).account.customer,id)
delete env.ELI_LICENSE_SECRET
delete env.ELI_BETA
console.log('Checkout, price cache, origin checks, trial, nonce, signed cookies and legacy rejection passed')

const {key} = await get('key',200,token)
assert.match(key,/^ELI-[A-Z2-7]+-[A-F0-9]{26}$/)
assert.equal(key,await restoreKey(env,id))
assert.notEqual(key,await restoreKey({...env,ELI_LICENSE_SECRET:'separate'},id))
for (const value of [key, '  '+key.toLowerCase().replace('-', '- ')+'  ']) {
  const response = await send('restore',200,'',{key:value})
  assert.equal(cookieOf(response),token)
  assert.deepEqual(await response.json(),await plan())
}
for (const value of ['wrong',null,key.slice(0,-1)+(key.endsWith('A')?'B':'A'),await restoreKey(env,'cus_gone')])
  assert.deepEqual(await get('restore',403,'',{key:value}),{error:'That restore key was not recognised'})
buyer.deleted = true
await send('restore',403,'',{key})
await send('key',404,token)
assert.equal((await plan()).tracks,16)
delete buyer.deleted
missing = true
const stale = await send('plan',200,token)
assert.equal((await stale.json()).customer,false)
assert.match(stale.headers.get('Set-Cookie'),/Max-Age=0/)
missing = false
const logout = await send('signout',200,token)
assert.deepEqual(await logout.json(),{})
assert.match(logout.headers.get('Set-Cookie'),/^__Host-eli=; Max-Age=0/)
subs = [sub(),sub('active','price_year')]
assert.equal((await plan()).duplicate,true)
subs = [sub('active','price_year')]
others = [sub()]
assert.equal((await plan()).duplicate,true)
assert.equal((await plan()).plan,'year')
assert.deepEqual((await matches(api,email)).map(c => c.states),[['active'],['active']])
subs = [sub('past_due'),sub('active','price_unrelated')]
assert.equal((await plan()).past_due,true)
assert.equal((await plan()).tracks,16)
for (const state of ['active','trialing','incomplete','past_due','unpaid','paused']) {
  subs = [sub(state)]
  assert.deepEqual(await get('checkout',409,token),{error:'Already subscribed',portal:true})
}
subs = [sub('canceled')]
assert.deepEqual((await dispatch('/api/projects','GET',token,200)).account,{customer:id,active:false,plan:null})
assert.equal((await plan()).tracks,16)
assert.equal((await plan()).duplicate,false)
assert.equal((await get('key',200,token)).key,key)
await send('checkout',200,token,{plan:'year'})
assert.equal(checkout.customer,id)
assert.equal(checkout['line_items[0][price]'],'price_year')
assert.equal(checkout['subscription_data[trial_period_days]'],undefined)
assert.equal(checkout.mode,'subscription')
console.log('Restore, signout, portal, duplicates, support lookup, past due, cancellation and returning checkout passed')

subs = [{...sub(),cancel_at_period_end:false}]
const hook = async (status, type='checkout.session.completed', age=0, invalid=false) => {
  const object = type === 'charge.refunded' ? charge : type === 'charge.dispute.created' ? {charge:charge.id} : session
  const payload = JSON.stringify({type,data:{object}})
  const t = Math.floor(Date.now()/1000)-age
  const mac = createHmac('sha256',env.ELI_STRIPE_WEBHOOK).update(t+'.'+payload).digest('hex')
  return get('webhook',status,'',payload,{Origin:'','Stripe-Signature':'t='+t+',v1=old,v1='+(invalid?'wrong':mac)})
}
const upgrade = cookieOf(await send('checkout',200,token,{plan:'lifetime'}))
assert.equal(checkout.customer,id)
assert.equal(checkout.customer_creation,undefined)
await send(back,303,upgrade)
assert.equal(subs[0].cancel_at_period_end,false)
await hook(200)
assert.equal(subs[0].cancel_at_period_end,true)
assert.equal((await plan()).plan,'lifetime')
buyer.metadata = {}
updates = 0
subs = []
const lifetimeStart = cookieOf(await send('checkout',200,'',{plan:'lifetime'}))
assert.equal(checkout.customer_creation,'always')
assert.equal(checkout.mode,'payment')
assert.equal(checkout.allow_promotion_codes,'true')
assert.equal(checkout['subscription_data[trial_period_days]'],undefined)
session.payment_status = 'unpaid'
await send(back,403,lifetimeStart)
assert.equal(updates,0)
session.payment_status = 'paid'
session.line_items.data[0].price.id = 'price_wrong'
await send(back,403,lifetimeStart)
session.line_items.data[0].price.id = 'price_lifetime'
await send(back,303,lifetimeStart)
assert.equal(updates,0)
assert.equal((await plan()).tracks,16)
await hook(200)
assert.equal(updates,1)
assert.deepEqual((await dispatch('/api/pack','GET',token,200)).account,{customer:id,active:true,plan:'lifetime'})
assert.equal((await plan()).plan,'lifetime')
assert.equal((await plan()).tracks,64)
await send('checkout',409,token)
buyer.metadata = {}
env.ELI_STRIPE_WEBHOOK = 'whsec_fixture'
await send('webhook',400)
await hook(400,undefined,0,true)
await hook(400,undefined,301)
await hook(400,undefined,-301)
await hook(200,'something.else')
session.payment_status = 'unpaid'
await hook(200)
session.payment_status = 'paid'
session.line_items.data[0].price.id = 'price_notStudio'
await hook(200)
assert.equal(updates,1)
session.line_items.data[0].price.id = 'price_lifetime'
assert.deepEqual(await hook(200),{received:true})
assert.equal(updates,2)
assert.equal((await plan()).tracks,64)
await hook(200,'checkout.session.async_payment_succeeded')
assert.equal(updates,3)
charge.amount_refunded = 100
await hook(200,'charge.refunded')
assert.equal(updates,3)
charge.amount_refunded = charge.amount
session.line_items.data[0].price.id = 'price_notStudio'
await hook(200,'charge.refunded')
assert.equal(updates,3)
session.line_items.data[0].price.id = 'price_lifetime'
await hook(200,'charge.refunded')
assert.equal((await plan()).tracks,16)
await hook(200)
assert.equal((await plan()).tracks,16)
charge.amount_refunded = 0
await hook(200)
assert.equal((await plan()).tracks,64)
charge.disputed = true
await hook(200,'charge.dispute.created')
assert.equal((await plan()).tracks,16)
await revoke(api,buyer)
assert.equal((await plan()).customer,false)
await send('restore',403,'',{key})
const replacement = await restoreKey(env,id,'1')
assert.notEqual(replacement,key)
assert.equal((await get('restore',200,'',{key:replacement})).customer,true)
console.log('Upgrade cancellation, partial/full refunds, dispute, unrelated product and key revocation passed')
outage = true
for (const route of ['plan','checkout','portal','key']) {
  assert.deepEqual(await get(route,503,token),{error:'Subscription verification unavailable'})
}
env.ELI_STRIPE_PRICE = 'price_new'
delete env.ELI_STRIPE_PRICE_YEAR
delete env.ELI_STRIPE_PRICE_LIFETIME
await send('plan',503)
assert.deepEqual(unexpected,[])
console.log('Lifetime payment, signed webhook, stale or bad signatures and sanitized outage responses passed')
