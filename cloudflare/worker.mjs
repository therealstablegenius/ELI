// All durable billing state lives in Stripe. Only public plan details are cached.
import {handlePack} from './pack.mjs'
import {personal} from './workspaces.mjs'
import {handleProjects} from './projects.mjs'

const encoder = new TextEncoder()
const bytes = value => encoder.encode(value)
const hex = buffer => Array.from(new Uint8Array(buffer), n => n.toString(16).padStart(2, '0')).join('')
const digest = async text => hex(await crypto.subtle.digest('SHA-256', bytes(text)))
export const customerId = /^cus_[A-Za-z0-9]{1,128}$/
const sessionId = /^cs_(test|live)_[A-Za-z0-9]{1,200}$/
const priceId = /^price_[A-Za-z0-9]{1,128}$/
const cache = new Map()

async function hmac(secret, message) {
  const key = await crypto.subtle.importKey('raw', bytes(secret), {name:'HMAC', hash:'SHA-256'}, false, ['sign'])
  return hex(await crypto.subtle.sign('HMAC', key, bytes(message)))
}

// Only length is public. Use the Workers implementation where available.
function equal(a, b) {
  if (!a || !b || a.length !== b.length) return false
  const x = bytes(a), y = bytes(b)
  if (x.length !== y.length) return false
  if (crypto.subtle.timingSafeEqual) return crypto.subtle.timingSafeEqual(x, y)
  let diff = 0
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i]
  return diff === 0
}

const signingKey = env => env.ELI_LICENSE_SECRET || digest('eli:license:v1:' + env.ELI_STRIPE_KEY)
export function epoch(c) {
  const value = c.metadata?.eli_key_epoch || '0'
  if (!/^\d{1,15}$/.test(value)) throw Error('Invalid key epoch')
  return value
}
async function identity(env, id, version) {
  const token = 'v1.' + id + '.' + version
  return token + '.' + await hmac(await signingKey(env), 'cookie:' + token)
}

// Basil: subscriptions.items.data[].{price.id,current_period_end}, subscription.status,
// cancel_at_period_end, Checkout line_items.data[].price.id, payment_intent.latest_charge.
export async function stripe(key, route, params, {optional = false, retryKey} = {}) {
  const headers = {Authorization:'Bearer ' + key, 'Stripe-Version':'2026-11-18.endive'}
  if (retryKey) headers['Idempotency-Key'] = retryKey
  const response = await fetch('https://api.stripe.com/v1/' + route, {
    method:params ? 'POST' : 'GET', headers, redirect:'error',
    body:params ? new URLSearchParams(params) : undefined
  })
  if (optional && response.status === 404) return null
  if (!response.ok) {
    if (optional && (await response.json().catch(() => null))?.error?.code === 'resource_missing') return null
    throw Error('Stripe request failed (' + response.status + ')')
  }
  return response.json()
}

function plans(env) {
  return [
    {id:'month', interval:'month', price:env.ELI_STRIPE_PRICE},
    {id:'year', interval:'year', price:env.ELI_STRIPE_PRICE_YEAR},
    {id:'lifetime', interval:null, price:env.ELI_STRIPE_PRICE_LIFETIME}
  ].filter(p => p.price)
}

async function catalog(env, api) {
  const account = await digest(env.ELI_STRIPE_KEY)
  const results = await Promise.allSettled(plans(env).map(async ({id, interval, price}) => {
    if (!priceId.test(price) || !env.ELI_STRIPE_WEBHOOK || (!interval && env.ELI_FOUNDER_OPEN !== '1')) return null
    const key = [account, id, price].join(':')
    const hit = cache.get(key)
    if (hit && hit.until > Date.now()) return hit.value
    const p = await api('prices/' + price, null, {optional:true})
    if (!p?.active || p.id !== price || !Number.isSafeInteger(p.unit_amount) || !p.currency ||
        (p.recurring?.interval ?? null) !== interval || (p.recurring?.interval_count ?? 1) !== 1)
      return null
    const value = {id, amount:p.unit_amount, currency:p.currency, interval}
    cache.set(key, {value, until:Date.now() + 600000})
    return value
  }))
  const valid = results.flatMap(r => r.value ? [r.value] : [])
  if (!valid.length && results.some(r => r.status === 'rejected')) throw Error('Catalog unavailable')
  return valid
}

async function customer(api, id) {
  if (!customerId.test(id)) return null
  const c = await api('customers/' + id, null, {optional:true})
  return c && !c.deleted && c.id === id ? c : null
}

async function session(api, env, id) {
  if (!sessionId.test(id)) return null
  const s = await api('checkout/sessions/' + id + '?expand[]=line_items&expand[]=payment_intent.latest_charge', null, {optional:true})
  if (s?.status !== 'complete' || !customerId.test(s.customer)) return null
  const plan = plans(env).find(p => s.line_items?.data?.some(item => item.price?.id === p.price))
  if (!plan || s.mode !== (plan.interval ? 'subscription' : 'payment')) return null
  return s
}

async function current(api, env, token) {
  const [,id,version] = token?.split('.') || []
  if (!customerId.test(id) || !/^\d{1,15}$/.test(version) || !equal(token, await identity(env, id, version))) return null
  const c = await customer(api, id)
  return c && epoch(c) === version ? c : null
}

export async function* list(api, resource, params, pattern) {
  const query = new URLSearchParams({...params, limit:'100'})
  for (;;) {
    const page = await api(resource + '?' + query)
    yield* page.data
    if (!page.has_more) break
    const last = page.data.at(-1)?.id
    if (!pattern.test(last) || query.get('starting_after') === last) throw Error('Invalid cursor')
    query.set('starting_after', last)
  }
}

async function subscriptions(api, env, id) {
  let first = null, count = 0, history = false, pastDue = false, blocked = false
  const renewals = []
  if (customerId.test(id)) {
    for await (const sub of list(api, 'subscriptions', {customer:id, status:'all'}, /^sub_[A-Za-z0-9]+$/)) {
      history = true
      if (['canceled','incomplete_expired'].includes(sub.status)) continue
      const item = sub.items.data.find(i => plans(env).some(p => p.interval && p.price === i.price?.id))
      const plan = plans(env).find(p => p.interval && p.price === item?.price?.id)
      if (!plan) continue
      if (!sub.cancel_at_period_end) renewals.push(sub.id)
      if (!['active','trialing'].includes(sub.status)) {
        blocked = true
        if (sub.status === 'past_due') pastDue = true
        continue
      }
      first ??= {plan:plan.id, renews:item.current_period_end ?? null,
        trialing:sub.status === 'trialing', cancel_at_period_end:!!sub.cancel_at_period_end}
      count++
    }
  }
  return {first, count, history, pastDue, blocked, renewals}
}

async function duplicate(api, env, c, count) {
  if (count > 1) return true
  if (c?.email) {
    let checked = 0
    // Same email can flag duplicates, never grant access or disclose other IDs.
    for await (const other of list(api, 'customers', {email:c.email}, customerId)) {
      if (other.id === c.id || other.deleted || other.email !== c.email) continue
      if (++checked > 5) break
      count += (await subscriptions(api, env, other.id)).count
      if (count > 1) return true
    }
  }
  return false
}

function trialDays(env) {
  const n = Number(env.ELI_TRIAL_DAYS)
  return Number.isInteger(n) && n > 0 && n <= 730 ? n : 0
}
const lifetime = c => c?.metadata?.eli_lifetime === '1'

function termsURL(value) {
  try {
    const url = new URL(value)
    if (url.protocol === 'https:' && !url.username && !url.password) return url.href
  } catch {}
  return null
}

function contact(env) {
  return {
    terms_url:termsURL(env.ELI_TERMS_URL),
    support_email:/^[^\s@?&]+@[^\s@?&]+\.[^\s@?&]+$/.test(env.ELI_SUPPORT_EMAIL) ? env.ELI_SUPPORT_EMAIL : null
  }
}

async function status(api, env, c, verified) {
  const subs = verified ?? await subscriptions(api, env, c?.id)
  const active = lifetime(c) || !!subs.first
  const prices = await catalog(env, api).catch(err => {
    if (!active) throw err
    return []
  })
  return {
    ready:true, customer:!!c, active, tracks:active ? 64 : 16,
    ...contact(env), ...(betaEnabled(env) ? {beta:{enabled:true}} : {}),
    plan:null, renews:null, trialing:false, cancel_at_period_end:false,
    ...(lifetime(c) ? {plan:'lifetime'} : subs.first),
    duplicate:(lifetime(c) && !!subs.renewals.length) || await duplicate(api, env, c, subs.count).catch(() => false),
    past_due:subs.pastDue,
    trial_days:subs.history ? 0 : trialDays(env), plans:prices
  }
}

const apiHeaders = {
  'Cache-Control':'no-store', 'X-Content-Type-Options':'nosniff', 'X-Frame-Options':'DENY',
  'Content-Security-Policy':"default-src 'none'; frame-ancestors 'none'",
  'Strict-Transport-Security':'max-age=31536000', 'Referrer-Policy':'no-referrer'
}
const json = (data, status=200, headers={}) => Response.json(data, {status, headers:{...apiHeaders, ...headers}})
const cookie = (k,v,age) => k + '=' + v + '; Max-Age=' + age + '; Path=/; HttpOnly; Secure; SameSite=Lax'
const signIn = async (env,c) => cookie('__Host-eli', await identity(env,c.id,epoch(c)), 31536000)
const clear = {'Set-Cookie':cookie('__Host-eli','',0)}
const error = (message, code) => json({error:message}, code)

async function limitedText(req, limit) {
  if (!req.body) return ''
  const reader = req.body.getReader(), decoder = new TextDecoder()
  let text = ''
  for (;;) {
    const {done, value} = await reader.read()
    if (done) return text + decoder.decode()
    limit -= value.byteLength
    if (limit < 0) {
      await reader.cancel()
      return null
    }
    text += decoder.decode(value, {stream:true})
  }
}

async function body(req) {
  const text = await limitedText(req, 4096)
  if (text === null) return null
  if (!text.trim()) return {}
  try {
    const obj = JSON.parse(text)
    if (obj && typeof obj === 'object' && !Array.isArray(obj)) return obj
  } catch {}
  return null
}

async function checkout(req, api, env, c, origin) {
  const data = await body(req)
  const plan = data && plans(env).find(p => p.id === (data.plan === undefined ? 'month' : data.plan))
  if (!plan || !priceId.test(plan.price)) return error('Unknown plan', 400)
  if (!env.ELI_STRIPE_WEBHOOK) return error('Billing disabled',503)
  const conflict = () => json({error:'Already subscribed', portal:true},409)
  if (lifetime(c)) return conflict()
  const subs = await subscriptions(api, env, c?.id)
  if (subs.blocked || (subs.first && plan.interval)) return conflict()
  if (!(await catalog(env,api)).some(p => p.id === plan.id)) return error('Unknown plan',400)
  const nonce = crypto.randomUUID()
  const params = {
    mode:plan.interval ? 'subscription' : 'payment', allow_promotion_codes:true,
    'line_items[0][price]':plan.price, 'line_items[0][quantity]':1,
    client_reference_id:nonce, integration_identifier:'eli_studio_bzkthqxw',
    success_url:origin + '/api/return?session_id={CHECKOUT_SESSION_ID}', cancel_url:origin + '/'
  }
  if (c) params.customer = c.id
  else if (!plan.interval) params.customer_creation = 'always'
  if (plan.interval && !subs.history && trialDays(env)) {
    params.payment_method_collection = 'always'
    params['subscription_data[trial_period_days]'] = trialDays(env)
  }
  const s = await api('checkout/sessions', params, {retryKey:'eli-checkout-' + nonce})
  if (!s.url) throw Error('No checkout URL')
  const start = nonce + '.' + await hmac(await signingKey(env),'checkout:' + nonce)
  return json({url:s.url}, 200, {'Set-Cookie':cookie('__Host-eli-start', start, 86400)})
}

const paymentId = /^pi_[A-Za-z0-9]+$/

// Re-check the latest charge on every signed webhook delivery:
// a late completion must not undo an earlier refund or dispute.
async function grant(api, env, s) {
  const intent = s.payment_intent, charge = intent?.latest_charge
  if (s.mode !== 'payment' || s.payment_status !== 'paid' || !paymentId.test(intent?.id)
      || !charge?.paid || charge.disputed || charge.refunded || charge.amount_refunded === charge.amount) return false
  const {renewals} = await subscriptions(api,env,s.customer)
  for (const id of renewals) {
    if (!/^sub_[A-Za-z0-9]+$/.test(id)) throw Error('Invalid subscription')
    await api('subscriptions/' + id, {cancel_at_period_end:true})
  }
  await api('customers/' + s.customer, {'metadata[eli_lifetime]':'1', 'metadata[eli_lifetime_payment]':intent.id})
  return true
}

async function revokeLifetime(api, env, charge) {
  const pi = charge?.payment_intent
  if (!paymentId.test(pi) || !customerId.test(charge.customer)) return
  const sessions = await api('checkout/sessions?payment_intent=' + pi)
  for (const item of sessions.data) {
    const s = await session(api, env, item.id)
    if (s?.mode !== 'payment' || s.customer !== charge.customer || s.payment_intent?.id !== pi) continue
    const c = await customer(api, s.customer)
    if (!c || (c.metadata?.eli_lifetime_payment && c.metadata.eli_lifetime_payment !== pi)) continue
    await api('customers/' + c.id, {'metadata[eli_lifetime]':'', 'metadata[eli_lifetime_payment]':''})
    return
  }
}

async function complete(api, env, url, start) {
  const nonce = start?.split('.')[0]
  const valid = /^[a-f0-9-]{36}$/.test(nonce) && equal(start,nonce + '.' + await hmac(await signingKey(env),'checkout:' + nonce))
  const s = valid && await session(api, env, url.searchParams.get('session_id'))
  if (!s || !equal(s.client_reference_id, nonce)) return error('Use the original checkout browser', 403)
  const c = await customer(api,s.customer)
  if (!c) return json({error:'Customer unavailable'},403,clear)
  if (s.mode === 'payment' && s.payment_status !== 'paid') return error('Payment not completed',403)
  const headers = new Headers({...apiHeaders, Location:'/?studio=welcome'})
  headers.append('Set-Cookie', await signIn(env,c))
  headers.append('Set-Cookie', cookie('__Host-eli-start', '', 0))
  return new Response(null, {status:303, headers})
}

// RFC 4648 Base32, no padding. Preserve case-sensitive ID bytes on paper.
const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'
function base32(data) {
  let bits = 0, value = 0, result = ''
  for (const byte of data) {
    value = (value << 8) | byte
    bits += 8
    while (bits >= 5) result += alphabet[(value >>> (bits -= 5)) & 31]
  }
  return bits ? result + alphabet[(value << (5 - bits)) & 31] : result
}

export async function restoreKey(env, id, version='0') {
  if (!customerId.test(id) || !/^\d{1,15}$/.test(version)) throw Error('Invalid customer ID')
  const mac = await hmac(await signingKey(env), 'restore:' + id + ':' + version)
  return 'ELI-' + base32(bytes(id.slice(4) + ':' + version)) + '-' + mac.slice(0,26).toUpperCase()
}

function decode32(text) {
  let bits = 0, value = 0
  const data = []
  for (const ch of text) {
    value = (value << 5) | alphabet.indexOf(ch)
    bits += 5
    if (bits >= 8) data.push((value >>> (bits -= 8)) & 255)
  }
  return new Uint8Array(data)
}

async function restoredId(env, key) {
  if (typeof key !== 'string' || key.length > 512) return null
  const normalized = key.replace(/\s/g, '').toUpperCase()
  const match = /^ELI-([A-Z2-7]{2,231})-[A-F0-9]{26}$/.exec(normalized)
  if (!match) return null
  const id = 'cus_' + String.fromCharCode(...decode32(match[1]))
  const [customer,version] = id.split(':')
  if (!customerId.test(customer) || !/^\d{1,15}$/.test(version)
      || !equal(normalized, await restoreKey(env,customer,version))) return null
  return {id:customer,version}
}


// Seven payload bytes: 40 random bits of ID, then a 16-bit UTC day (exclusive).
const betaEnabled = env => env.ELI_BETA === '1' && !!env.ELI_LICENSE_SECRET
const betaAccess = '__Host-eli-beta'
const betaReader = '__Host-eli-beta-read'
const now = () => Math.floor(Date.now()/1000)
const betaMac = async (secret,payload) => (await hmac(secret,'eli-beta-v1:' + payload)).slice(0,24).toUpperCase()

export async function mintBeta(secret, days) {
  const payload = crypto.getRandomValues(new Uint8Array(7))
  const day = Math.ceil(now()/86400) + days
  if (!secret || !Number.isInteger(days) || days < 1 || day > 65535) throw Error('Invalid beta settings')
  new DataView(payload.buffer).setUint16(5,day)
  const data = base32(payload)
  return {
    id:hex(payload.slice(0,5)).toUpperCase(), expires:day * 86400,
    code:'ELIB-' + data + '-' + await betaMac(secret,data)
  }
}

function betaAccount(env,tenant,expiration,readOnly=false) {
  const blocked = (env.ELI_BETA_REVOKED || '').toUpperCase().split(',').map(v => v.trim())
  if (blocked.includes(tenant.split('_')[0])) return null
  let expires = expiration
  if (env.ELI_BETA_UNTIL) {
    const stop = Date.parse(env.ELI_BETA_UNTIL)
    expires = Number.isFinite(stop) ? Math.min(expires,Math.floor(stop/1000)) : 0
  }
  const active = !readOnly && betaEnabled(env) && now() < expires
  return {customer:'beta_' + tenant, plan:'beta', beta:true, active, expires}
}

async function redeem(env,code,read) {
  if (typeof code !== 'string' || code.length > 200) return null
  const match = /^ELIB([A-Z2-7]{12})([A-F0-9]{24})$/.exec(code.replace(/[-\s]/g,'').toUpperCase())
  if (!match || !equal(match[2],await betaMac(env.ELI_LICENSE_SECRET,match[1]))) return null
  const data = decode32(match[1])
  const id = hex(data.slice(0,5)).toUpperCase()
  // Preserve a matching signed browser's library, never its old expiry.
  // Other browsers get a fresh private space, even with the same invitation.
  const expires = (data[5]*256 + data[6])*86400
  const existing = await readBeta(env,read)
  if (existing?.customer.startsWith('beta_' + id + '_'))
    return betaAccount(env,existing.customer.slice(5),expires)
  const claim = hex(crypto.getRandomValues(new Uint8Array(16))).toUpperCase()
  return betaAccount(env,id + '_' + claim,expires)
}

// Access expires with the code. A differently signed reader cookie preserves
// the same tenant for downloads after expiry; it can never authorize writes.
async function betaToken(env,kind,tenant,expires) {
  const token = kind + '.' + tenant + '.' + expires
  return token + '.' + await hmac(env.ELI_LICENSE_SECRET,'eli-beta-session-v1:' + token)
}

async function readBeta(env,read) {
  if (!env.ELI_LICENSE_SECRET) return null
  for (const [name,kind] of [[betaAccess,'beta'],[betaReader,'reader']]) {
    const token = read(name)
    if (!token) continue
    const [,tenant,expires] = token.split('.')
    if (!/^[A-F0-9]{10}_[A-F0-9]{32}$/.test(tenant) || !/^\d{10}$/.test(expires)) continue
    if (!equal(token,await betaToken(env,kind,tenant,expires))) continue
    return betaAccount(env,tenant,Number(expires),kind === 'reader')
  }
  return null
}

function betaPlan(env,ready,account) {
  const active = !!account?.active
  return {
    ready, customer:false, active, tracks:active ? 64 : 16,
    plan:account?.plan ?? null, expires:account?.expires ?? null,
    beta:{enabled:betaEnabled(env)}, trial_days:0, plans:[],
    trialing:false, cancel_at_period_end:false, renews:null, duplicate:false, past_due:false,
    ...contact(env)
  }
}

async function betaSession(env,ready,account) {
  const response = json(betaPlan(env,ready,account))
  const {customer,expires} = account, tenant = customer.slice(5), age = expires - now()
  response.headers.append('Set-Cookie',cookie(betaAccess,await betaToken(env,'beta',tenant,expires),age))
  response.headers.append('Set-Cookie',cookie(betaReader,await betaToken(env,'reader',tenant,expires),age + 31536000))
  return response
}

function signout() {
  const response = json({},200,clear)
  for (const name of [betaAccess,betaReader,'__Host-eli-start']) response.headers.append('Set-Cookie',cookie(name,'',0))
  return response
}

export const events = ['checkout.session.completed','checkout.session.async_payment_succeeded','charge.refunded','charge.dispute.created']

async function webhook(req, api, env) {
  if (!env.ELI_STRIPE_WEBHOOK) return json({}, 404)
  const invalid = () => error('Invalid webhook', 400)
  const fields = (req.headers.get('Stripe-Signature') || '').split(',').map(x => x.trim())
  const t = fields.find(f => f.startsWith('t='))?.slice(2)
  if (!/^\d{10}$/.test(t) || Math.abs(Math.floor(Date.now()/1000) - Number(t)) > 300) return invalid()
  const raw = await limitedText(req, 1024 * 1024)
  if (raw === null) return invalid()
  const signature = await hmac(env.ELI_STRIPE_WEBHOOK, t + '.' + raw)
  if (!fields.some(f => f.startsWith('v1=') && equal(signature, f.slice(3)))) return invalid()
  let event
  try { event = JSON.parse(raw) } catch { return invalid() }
  const obj = event?.data?.object
  if (events.slice(0,2).includes(event?.type) && obj?.mode === 'payment' && obj.payment_status === 'paid') {
    const s = await session(api, env, obj.id)
    if (s) await grant(api,env,s)
  } else if (event?.type === 'charge.refunded' && obj?.amount > 0 && obj.amount_refunded === obj.amount) {
    await revokeLifetime(api,env,obj)
  } else if (event?.type === 'charge.dispute.created' && /^ch_[A-Za-z0-9]+$/.test(obj?.charge)) {
    const charge = await api('charges/' + obj.charge)
    await revokeLifetime(api,env,charge)
  }
  return json({received:true})
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url), path = url.pathname
    if (!path.startsWith('/api/')) {
      const res = await env.ASSETS.fetch(req)
      const types = {'.css':'text/css; charset=utf-8','.js':'text/javascript; charset=utf-8','.mjs':'text/javascript; charset=utf-8','.html':'text/html; charset=utf-8','.json':'application/json','.svg':'image/svg+xml','.png':'image/png','.jpg':'image/jpeg','.jpeg':'image/jpeg','.webp':'image/webp','.mp4':'video/mp4','.txt':'text/plain; charset=utf-8','.woff2':'font/woff2'}
      const ext = path.slice(path.lastIndexOf('.')).toLowerCase()
      if (types[ext] && res.headers.get('content-type') !== types[ext]) {
        const headers = new Headers(res.headers); headers.set('Content-Type', types[ext]); headers.delete('Content-Disposition')
        return new Response(res.body, {status: res.status, statusText: res.statusText, headers})
      }
      return res
    }
    const ready = !!(env.ELI_STRIPE_KEY && env.ELI_STRIPE_PRICE)
    const disabled = () => error('Billing disabled',503)
    const post = req.method === 'POST'
    if (!['GET','HEAD'].includes(req.method) && !(post && path === '/api/webhook')
        && req.headers.get('Origin') !== url.origin) return json({},403)
    const read = name => (req.headers.get('Cookie') || '').split(';').map(v => v.trim())
      .find(v => v.startsWith(name + '='))?.slice(name.length + 1)
    const api = (route, params, options) => stripe(env.ELI_STRIPE_KEY, route, params, options)
    try {
      if (path === '/api/library' || path.startsWith('/api/library/')) return await personal(req,env,url,read)
      const token = read('__Host-eli')
      if (post && path === '/api/signout')
        return ready || betaEnabled(env) || read(betaAccess) || read(betaReader) ? signout() : disabled()
      const claiming = path === '/api/beta'
      const extension = path === '/api/pack' || path.startsWith('/api/projects')
      if (claiming || extension || (path === '/api/plan' && req.method === 'GET')) {
        if (claiming && !betaEnabled(env)) return json({},404)
        if (claiming && !post) return json({},405)
        const beta = claiming ? await redeem(env,(await body(req))?.code,read) : await readBeta(env,read)
        if (claiming && !beta?.active) return error('This beta code is invalid, expired or revoked',403)
        if (!ready && !beta && !betaEnabled(env)) {
          return extension ? disabled() : json({tracks:16,ready:false})
        }
        // Never fetch Stripe for beta alone. A verified, paying customer wins
        // whenever both identities are present, including a beta-code claim.
        const c = ready && token ? await current(api,env,token) : null
        const subs = c && !lifetime(c) ? await subscriptions(api,env,c.id) : undefined
        const plan = lifetime(c) ? 'lifetime' : subs?.first?.plan ?? null
        const account = plan || !beta ? (c ? {customer:c.id,active:!!plan,plan} : null) : beta
        if (!extension) {
          if (claiming && !plan) return await betaSession(env,ready,beta)
          const data = account?.beta || !ready ? betaPlan(env,ready,beta) : await status(api,env,c,subs)
          return json(data,200,ready && token && !c ? clear : {})
        }
        const handler = path === '/api/pack' ? handlePack : handleProjects
        const response = await handler(req,env,url,account,{json})
        if (ready && token && !c) response.headers.append('Set-Cookie',clear['Set-Cookie'])
        return response
      }
      if (!ready) return disabled()
      if (req.method === 'GET') {
        if (path === '/api/return') return await complete(api, env, url, read('__Host-eli-start'))
      }
      if (!post || path === '/api/plan' || path === '/api/return') return json({},405)
      if (path === '/api/webhook') return await webhook(req, api, env)
      if (path === '/api/checkout') {
        const c = await current(api,env,token)
        const response = await checkout(req,api,env,c,url.origin)
        if (token && !c) response.headers.append('Set-Cookie',clear['Set-Cookie'])
        return response
      }
      if (path === '/api/restore') {
        const restored = await restoredId(env, (await body(req))?.key)
        const c = await customer(api, restored?.id)
        if (!c || epoch(c) !== restored.version) return error('That restore key was not recognised', 403)
        return json(await status(api, env, c), 200, {'Set-Cookie':await signIn(env,c)})
      }
      if (path === '/api/key' || path === '/api/portal') {
        const c = await current(api, env, token)
        if (!c) return json({},404,token ? clear : {})
        if (path === '/api/key') return json({key:await restoreKey(env,c.id,epoch(c))})
        const portal = await api('billing_portal/sessions', {customer:c.id, return_url:url.origin + '/'})
        if (!portal.url) throw Error('No portal URL')
        return json({url:portal.url})
      }
      return json({},404)
    } catch {
      return error('Subscription verification unavailable',503)
    }
  }
}
