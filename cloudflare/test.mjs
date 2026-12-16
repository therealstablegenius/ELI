// No network or Wrangler commands. Both the Worker and setup use this Stripe fixture.
import assert from 'node:assert/strict'
import {createHmac} from 'node:crypto'
import worker, {restoreKey, stripe} from './worker.mjs'
import {amounts, products, register, webhookURL, matches} from './setup.mjs'

const origin = 'https://studio.test'
const env = {ASSETS:{fetch:() => new Response('static')}}
const id = 'cus_AbC0zDEF9', email = 'buyer+test@example.org'
const buyer = {id, email, metadata:{}}, other = {id:'cus_other', email}
const customers = [buyer, other]
const sub = (status='active', price='price_month') => ({
  status, items:{data:[{price:{id:price}}]}, current_period_end:23456, cancel_at_period_end:true
})
let subs = [], others = [], outage = false, session, checkout
let created = 0, updates = 0, requests = 0, pricesRead = 0
const priceList = [], endpoints = [], unexpected = []
const api = (...args) => stripe('test', ...args)
const page = data => Response.json({data, has_more:false})

global.fetch = async (url, options) => {
  requests++
  const u = new URL(url), path = u.pathname.slice(4), q = u.searchParams, form = options.body
  if (u.origin !== 'https://api.stripe.com' || options.headers.Authorization !== 'Bearer test'
      || !options.headers['Stripe-Version'] || options.redirect !== 'error') unexpected.push('Request configuration')
  if (outage) return Response.json({error:'Private Stripe failure detail'}, {status:500})
  if (path === 'prices' && !form) return page(priceList.filter(p => p.lookup_key === q.get('lookup_keys[]')))
  if (path === 'products' && !form) return page([])
  if (path === 'products' && form?.get('name') === 'ELI Studio') {
    created++
    return Response.json({id:'prod_eli'})
  }
  if (path === 'products/prod_eli') return Response.json({id:'prod_eli', active:true, name:'ELI Studio'})
  if (path === 'prices' && form) {
    const interval = form.get('recurring[interval]')
    const price = {...Object.fromEntries(form), id:'price_' + (interval || 'lifetime'),
      active:true, recurring:interval && {interval}, unit_amount:Number(form.get('unit_amount'))}
    priceList.push(price)
    return Response.json(price)
  }
  if (path.startsWith('prices/')) {
    pricesRead++
    return Response.json(priceList.find(p => p.id === path.slice(7)))
  }
  if (path === 'webhook_endpoints' && form) {
    endpoints.push({url:form.get('url')})
    return Response.json({secret:'whsec_fixture'})
  }
  if (path === 'webhook_endpoints') return page(endpoints)
  if (path === 'customers') return page(customers.filter(c => c.email === q.get('email')))
  if (path === 'customers/' + id) {
    if (form) {
      updates++
      if (form.size !== 1 || form.get('metadata[eli_lifetime]') !== '1') unexpected.push('Invalid customer write')
      buyer.metadata.eli_lifetime = '1'
    }
    return Response.json(buyer)
  }
  if (path === 'customers/cus_gone') return Response.json({}, {status:404})
  if (path === 'subscriptions' && q.get('status') === 'all') {
    if (q.get('customer') === id) return page(subs)
    if (q.get('customer') === other.id) return page(others)
  }
  if (path === 'checkout/sessions' && form) {
    checkout = Object.fromEntries(form)
    if (!options.headers['Idempotency-Key']) unexpected.push('Missing idempotency key')
    session = {
      id:'cs_test_abc', status:'complete', customer:id, mode:checkout.mode, payment_status:'paid',
      client_reference_id:checkout.client_reference_id, metadata:{eli_version:checkout['metadata[eli_version]']},
      line_items:{data:[{price:{id:checkout['line_items[0][price]']}}]}
    }
    return Response.json({url:'https://checkout.stripe.com/test'})
  }
  if (path === 'checkout/sessions/cs_test_abc' && q.get('expand[]') === 'line_items') return Response.json(session)
  if (path === 'billing_portal/sessions' && form.get('customer') === id && form.get('return_url') === origin + '/')
    return Response.json({url:'https://billing.stripe.com/test'})
  unexpected.push(path)
  return Response.json({}, {status:500})
}

const send = async (path, status=200, cookie='', data, headers={}) => {
  const method = /^(plan|return\?)/.test(path) ? 'GET' : 'POST'
  const req = new Request(origin + '/api/' + path, {method, headers:{Origin:origin, Cookie:cookie, ...headers},
    body:typeof data === 'string' ? data : JSON.stringify(data)})
  const response = await worker.fetch(req, env)
  assert.equal(response.status, status, path + ' returned ' + response.status + ', expected ' + status)
  assert.equal(response.headers.get('Cache-Control'), 'no-store')
  assert.equal(response.headers.get('Access-Control-Allow-Origin'), null)
  if (status !== 303) assert.equal(response.headers.get('X-Content-Type-Options'), 'nosniff')
  return response
}
const get = async (...args) => (await send(...args)).json()
const cookieOf = r => r.headers.getSetCookie()[0].split(';')[0]
const back = 'return?session_id=cs_test_abc'

assert.equal(await (await worker.fetch(new Request(origin), env)).text(), 'static')
assert.deepEqual(await get('plan'), {tracks:16, ready:false})
for (const path of ['checkout','portal','key','restore','signout','webhook',back])
  assert.deepEqual(await get(path,503), {error:'Billing disabled'})
assert.equal(requests,0)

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
assert.equal((await get('plan')).plans.length,1)
Object.assign(env,ids,{ELI_TRIAL_DAYS:'7'})
const free = await get('plan')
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
await send('webhook',404)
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
assert.match(token,/^__Host-eli=v1\.cus_AbC0zDEF9\.[a-f0-9]{64}$/)
const plan = (cookie=token) => get('plan',200,cookie)
assert.equal((await plan(token+'a')).customer,false)
subs = [sub('trialing')]
assert.deepEqual(await plan(), {...free, trial_days:0, customer:true, active:true, tracks:64,
  plan:'month', trialing:true, renews:23456, cancel_at_period_end:true})
await send('checkout',409,token)
const legacy = '__Host-eli=cs_test_abc'
assert.equal((await plan(legacy)).customer,false)
session.metadata = {}
assert.equal((await plan(legacy)).tracks,64)
assert.equal((await get('portal',200,token)).url,'https://billing.stripe.com/test')
assert.equal(pricesRead,3)
console.log('Checkout, price cache, origin checks, trial, nonce, signed and legacy cookies passed')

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
subs = [sub('canceled')]
assert.equal((await plan()).tracks,16)
assert.equal((await plan()).duplicate,false)
assert.equal((await get('key',200,token)).key,key)
await send('checkout',200,token,{plan:'year'})
assert.equal(checkout.customer,id)
assert.equal(checkout['line_items[0][price]'],'price_year')
assert.equal(checkout['subscription_data[trial_period_days]'],undefined)
assert.equal(checkout.mode,'subscription')
console.log('Restore, signout, portal, duplicates, support lookup, past due, cancellation and returning checkout passed')

await send('checkout',200,token,{plan:'lifetime'})
assert.equal(checkout.customer,id)
assert.equal(checkout.customer_creation,undefined)
const lifetimeStart = cookieOf(await send('checkout',200,'',{plan:'lifetime'}))
assert.equal(checkout.customer_creation,'always')
assert.equal(checkout.mode,'payment')
assert.equal(checkout.allow_promotion_codes,'true')
assert.equal(checkout['subscription_data[trial_period_days]'],undefined)
session.payment_status = 'unpaid'
await send(back,403,lifetimeStart)
assert.equal(updates,0)
session.payment_status = 'paid'
await send(back,303,lifetimeStart)
assert.equal(updates,1)
assert.equal((await plan()).plan,'lifetime')
assert.equal((await plan()).tracks,64)
await send('checkout',409,token)
buyer.metadata = {}
env.ELI_STRIPE_WEBHOOK = 'whsec_fixture'
const hook = async (status, type='checkout.session.completed', age=0, invalid=false) => {
  const payload = JSON.stringify({type,data:{object:session}})
  const t = Math.floor(Date.now()/1000)-age
  const mac = createHmac('sha256',env.ELI_STRIPE_WEBHOOK).update(t+'.'+payload).digest('hex')
  return get('webhook',status,'',payload,{Origin:'','Stripe-Signature':'t='+t+',v1=old,v1='+(invalid?'wrong':mac)})
}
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
outage = true
for (const route of ['plan','checkout','portal','key']) {
  assert.deepEqual(await get(route,503,token),{error:'Subscription verification unavailable'})
}
env.ELI_STRIPE_PRICE = 'price_new'
await send('plan',503)
assert.deepEqual(unexpected,[])
console.log('Lifetime payment, signed webhook, stale or bad signatures and sanitized outage responses passed')
