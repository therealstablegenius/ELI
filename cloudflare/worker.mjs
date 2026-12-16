// All durable billing state lives in Stripe. Only public plan details are cached.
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
async function identity(env, id) {
  return 'v1.' + id + '.' + await hmac(await signingKey(env), 'cookie:v1:' + id)
}

export async function stripe(key, route, params, {optional = false, retryKey} = {}) {
  const headers = {Authorization:'Bearer ' + key, 'Stripe-Version':'2024-06-20'}
  if (retryKey) headers['Idempotency-Key'] = retryKey
  const response = await fetch('https://api.stripe.com/v1/' + route, {
    method:params ? 'POST' : 'GET', headers, redirect:'error',
    body:params ? new URLSearchParams(params) : undefined
  })
  if (optional && response.status === 404) return null
  if (!response.ok) throw Error('Stripe request failed (' + response.status + ')')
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
  return Promise.all(plans(env).map(async ({id, interval, price}) => {
    if (!priceId.test(price)) throw Error('Invalid price')
    const key = [account, id, price].join(':')
    const hit = cache.get(key)
    if (hit && hit.until > Date.now()) return hit.value
    const p = await api('prices/' + price)
    if (p.id !== price || !Number.isSafeInteger(p.unit_amount) || !p.currency ||
        (p.recurring?.interval ?? null) !== interval || (p.recurring?.interval_count ?? 1) !== 1)
      throw Error('Unexpected price')
    const value = {id, amount:p.unit_amount, currency:p.currency, interval}
    cache.set(key, {value, until:Date.now() + 600000})
    return value
  }))
}

async function customer(api, id) {
  if (!customerId.test(id)) return null
  const c = await api('customers/' + id, null, {optional:true})
  return c && !c.deleted && c.id === id ? c : null
}

async function session(api, env, id) {
  if (!sessionId.test(id)) return null
  const s = await api('checkout/sessions/' + id + '?expand[]=line_items', null, {optional:true})
  if (s?.status !== 'complete' || !customerId.test(s.customer)) return null
  const plan = plans(env).find(p => s.line_items?.data?.some(item => item.price?.id === p.price))
  if (!plan || s.mode !== (plan.interval ? 'subscription' : 'payment')) return null
  return s
}

async function current(api, env, token) {
  if (sessionId.test(token)) {
    const old = await session(api, env, token)
    // New sessions are never bearer tokens, even if a redirect URL is shared.
    if (old?.mode !== 'subscription' || old.metadata?.eli_version) return null
    return customer(api, old.customer)
  }
  const id = token?.split('.')[1]
  if (!customerId.test(id) || !equal(token, await identity(env, id))) return null
  return customer(api, id)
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
  let first = null, count = 0, history = false, pastDue = false
  if (customerId.test(id)) {
    for await (const sub of list(api, 'subscriptions', {customer:id, status:'all'}, /^sub_[A-Za-z0-9]+$/)) {
      history = true
      if (!['active', 'trialing', 'past_due'].includes(sub.status)) continue
      const plan = plans(env).find(p => p.interval && sub.items.data.some(item => item.price?.id === p.price))
      if (!plan) continue
      if (sub.status === 'past_due') { pastDue = true; continue }
      first ??= {plan:plan.id, renews:sub.current_period_end ?? null,
        trialing:sub.status === 'trialing', cancel_at_period_end:!!sub.cancel_at_period_end}
      if (++count > 1) break
    }
  }
  return {first, count, history, pastDue}
}

async function duplicate(api, env, c, count) {
  if (count > 1) return true
  if (c?.email) {
    // Same email can flag duplicates, never grant access or disclose other IDs.
    for await (const other of list(api, 'customers', {email:c.email}, customerId)) {
      if (other.id === c.id || other.deleted || other.email !== c.email) continue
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

async function status(api, env, c) {
  const [prices, subs] = await Promise.all([catalog(env, api), subscriptions(api, env, c?.id)])
  const active = lifetime(c) || !!subs.first
  return {
    ready:true, customer:!!c, active, tracks:active ? 64 : 16,
    plan:null, renews:null, trialing:false, cancel_at_period_end:false,
    ...(lifetime(c) ? {plan:'lifetime'} : subs.first),
    duplicate:await duplicate(api, env, c, subs.count), past_due:subs.pastDue,
    trial_days:subs.history ? 0 : trialDays(env), plans:prices
  }
}

const json = (data, status=200, headers={}) => Response.json(data, {
  status, headers:{'Cache-Control':'no-store', 'X-Content-Type-Options':'nosniff', ...headers}
})
const cookie = (k,v,age) => k + '=' + v + '; Max-Age=' + age + '; Path=/; HttpOnly; Secure; SameSite=Lax'
const signIn = async (env,id) => cookie('__Host-eli', await identity(env,id), 31536000)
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

async function checkout(req, api, env, token, origin) {
  const data = await body(req)
  const plan = data && plans(env).find(p => p.id === (data.plan === undefined ? 'month' : data.plan))
  if (!plan || !priceId.test(plan.price)) return error('Unknown plan', 400)
  const c = await current(api, env, token)
  if (lifetime(c)) return error('Already subscribed', 409)
  const subs = await subscriptions(api, env, c?.id)
  if (subs.first) return error('Already subscribed', 409)
  const nonce = crypto.randomUUID()
  const params = {
    mode:plan.interval ? 'subscription' : 'payment', allow_promotion_codes:true,
    'line_items[0][price]':plan.price, 'line_items[0][quantity]':1,
    'metadata[eli_version]':'1', client_reference_id:nonce,
    success_url:origin + '/api/return?session_id={CHECKOUT_SESSION_ID}', cancel_url:origin + '/'
  }
  if (c) params.customer = c.id
  else if (!plan.interval) params.customer_creation = 'always'
  if (plan.interval && !subs.history && trialDays(env))
    params['subscription_data[trial_period_days]'] = trialDays(env)
  const s = await api('checkout/sessions', params, {retryKey:'eli-checkout-' + nonce})
  if (!s.url) throw Error('No checkout URL')
  return json({url:s.url}, 200, {'Set-Cookie':cookie('__Host-eli-start', nonce, 86400)})
}

async function complete(api, env, url, start) {
  const s = start && await session(api, env, url.searchParams.get('session_id'))
  if (!s || !equal(s.client_reference_id, start)) return error('Use the original checkout browser', 403)
  if (s.mode === 'payment') {
    if (s.payment_status !== 'paid') return error('Payment not completed', 403)
    await api('customers/' + s.customer, {'metadata[eli_lifetime]':'1'})
  }
  const headers = new Headers({Location:'/?studio=welcome', 'Referrer-Policy':'no-referrer', 'Cache-Control':'no-store'})
  headers.append('Set-Cookie', await signIn(env, s.customer))
  headers.append('Set-Cookie', cookie('__Host-eli-start', '', 0))
  return new Response(null, {status:303, headers})
}

// RFC 4648 Base32, no padding. Preserve case-sensitive ID bytes on paper.
const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'
function encodeId(suffix) {
  let bits = 0, value = 0, result = ''
  for (const byte of bytes(suffix)) {
    value = (value << 8) | byte
    bits += 8
    while (bits >= 5) result += alphabet[(value >>> (bits -= 5)) & 31]
  }
  return bits ? result + alphabet[(value << (5 - bits)) & 31] : result
}

export async function restoreKey(env, id) {
  if (!customerId.test(id)) throw Error('Invalid customer ID')
  const mac = await hmac(await signingKey(env), 'restore:' + id)
  return 'ELI-' + encodeId(id.slice(4)) + '-' + mac.slice(0,26).toUpperCase()
}

async function restoredId(env, key) {
  if (typeof key !== 'string' || key.length > 512) return null
  const normalized = key.replace(/\s/g, '').toUpperCase()
  const match = /^ELI-([A-Z2-7]{2,205})-[A-F0-9]{26}$/.exec(normalized)
  if (!match) return null
  let bits = 0, value = 0, id = 'cus_'
  for (const ch of match[1]) {
    value = (value << 5) | alphabet.indexOf(ch)
    bits += 5
    if (bits >= 8) id += String.fromCharCode((value >>> (bits -= 8)) & 255)
  }
  if (!customerId.test(id) || !equal(normalized, await restoreKey(env, id))) return null
  return id
}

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
  if (['checkout.session.completed', 'checkout.session.async_payment_succeeded'].includes(event?.type)
      && event.data?.object?.mode === 'payment' && event.data.object.payment_status === 'paid') {
    const s = await session(api, env, event.data.object.id)
    if (s?.mode === 'payment' && s.payment_status === 'paid')
      await api('customers/' + s.customer, {'metadata[eli_lifetime]':'1'})
  }
  return json({received:true})
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url), path = url.pathname
    if (!path.startsWith('/api/')) return env.ASSETS.fetch(req)
    if (!env.ELI_STRIPE_KEY || !env.ELI_STRIPE_PRICE)
      return path === '/api/plan' ? json({tracks:16, ready:false}) : error('Billing disabled', 503)
    const post = req.method === 'POST'
    if (post && path !== '/api/webhook' && req.headers.get('Origin') !== url.origin) return json({},403)
    const read = name => (req.headers.get('Cookie') || '').split(';').map(v => v.trim())
      .find(v => v.startsWith(name + '='))?.slice(name.length + 1)
    const api = (route, params, options) => stripe(env.ELI_STRIPE_KEY, route, params, options)
    try {
      const token = read('__Host-eli')
      if (req.method === 'GET') {
        if (path === '/api/return') return await complete(api, env, url, read('__Host-eli-start'))
        if (path === '/api/plan') return json(await status(api, env, await current(api, env, token)))
      }
      if (!post || path === '/api/plan' || path === '/api/return') return json({},405)
      if (path === '/api/webhook') return await webhook(req, api, env)
      if (path === '/api/signout') return json({},200,{'Set-Cookie':cookie('__Host-eli','',0)})
      if (path === '/api/checkout') return await checkout(req, api, env, token, url.origin)
      if (path === '/api/restore') {
        const id = await restoredId(env, (await body(req))?.key)
        const c = await customer(api, id)
        if (!c) return error('That restore key was not recognised', 403)
        return json(await status(api, env, c), 200, {'Set-Cookie':await signIn(env,id)})
      }
      if (path === '/api/key' || path === '/api/portal') {
        const c = await current(api, env, token)
        if (!c) return json({},404)
        if (path === '/api/key') return json({key:await restoreKey(env,c.id)})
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
