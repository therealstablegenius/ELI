import {spawnSync} from 'node:child_process'
import {randomBytes} from 'node:crypto'
import {createInterface} from 'node:readline/promises'
import {stdin, stdout} from 'node:process'
import {Writable} from 'node:stream'
import {existsSync} from 'node:fs'
import {pathToFileURL} from 'node:url'
import {customerId, epoch, events, list, mintBeta, restoreKey, stripe} from './worker.mjs'

// Default ELI Studio prices in US cents. Setup prompts can override these.
export const amounts = {month:1999, year:19900, lifetime:49900}
const bindings = {month:'ELI_STRIPE_PRICE', year:'ELI_STRIPE_PRICE_YEAR', lifetime:'ELI_STRIPE_PRICE_LIFETIME'}
const wrangler = 'node_modules/wrangler/bin/wrangler.js'
const productId = /^prod_[A-Za-z0-9]+$/
const priceId = /^price_[A-Za-z0-9]+$/

class SetupError extends Error {}

function exec(args, secret) {
  const {ELI_LICENSE_SECRET, ...childEnv} = process.env
  const options = secret === undefined ? {stdio:'inherit'} : {
    input:secret, stdio:['pipe','ignore','ignore'],
    env:{...childEnv, WRANGLER_LOG:'error', WRANGLER_LOG_SANITIZE:'true', WRANGLER_SEND_METRICS:'false'}
  }
  const result = spawnSync(process.execPath, [wrangler,...args], options)
  if (result.status !== 0) throw new SetupError('Wrangler could not complete ' + args.join(' ') + '. Check the Cloudflare account, permissions and Worker name.')
}

function put(name, value) {
  if (!value) throw new SetupError('Missing ' + name)
  exec(['secret','put',name], value)
  console.log('Saved ' + name)
}

function secretNames() {
  const {ELI_LICENSE_SECRET, ...childEnv} = process.env
  const result = spawnSync(process.execPath, [wrangler,'secret','list','--format','json'], {encoding:'utf8',env:childEnv})
  if (result.status !== 0) throw new SetupError('Could not check Worker secret names. Confirm this Worker is deployed.')
  try {
    const entries = JSON.parse(result.stdout)
    if (Array.isArray(entries) && entries.every(entry => typeof entry?.name === 'string' && entry.name))
      return entries.map(entry => entry.name)
  } catch {}
  throw new SetupError('Could not verify the Worker’s existing secret names. No secrets were changed.')
}

async function license() {
  const names = secretNames()
  if (names.includes('ELI_LICENSE_SECRET')) return
  console.log('Without a separate license secret, rotating the Stripe key signs everyone out and invalidates restore keys.')
  if (names.includes('ELI_STRIPE_KEY') && await ask('Adding one now also signs existing buyers out. Type ADD to proceed: ') !== 'ADD')
    throw new SetupError('Stopped without adding a license secret.')
  let value = await hidden('Paste a unique random license secret (at least 32 characters), or Enter to generate one')
  if (!value) {
    value = randomBytes(32).toString('hex')
    stdout.write('ELI_LICENSE_SECRET (shown once): ' + value + '\nSave this in your password manager for buyer support.\n')
    if (await ask('Type SAVED after backing it up: ') !== 'SAVED') throw new SetupError('Stopped before storing the secret.')
  }
  if (value.length < 32 || /^(sk|rk)_(test|live)_/.test(value)) throw new SetupError('Use a separate random secret, not a Stripe key.')
  put('ELI_LICENSE_SECRET',value)
}

// No command-line keys, echo, terminal history, files or subprocess arguments.
async function hidden(label) {
  if (!stdin.isTTY || !stdout.isTTY) throw new SetupError('Run interactively in a terminal.')
  const quiet = new Writable({write(chunk, enc, done) { done() }})
  const ui = createInterface({input:stdin, output:quiet, terminal:true, historySize:0})
  stdout.write(label + ' (hidden): ')
  try { return (await ui.question('')).trim() }
  finally { ui.close(); stdout.write('\n') }
}
async function ask(prompt) {
  const ui = createInterface({input:stdin, output:stdout, historySize:0})
  try { return (await ui.question(prompt)).trim() }
  finally { ui.close() }
}

async function getKey() {
  const key = await hidden('Paste your Stripe secret or restricted key')
  if (!/^(sk|rk)_(test|live)_[a-zA-Z0-9_]+$/.test(key)) throw new SetupError('Expected a Stripe secret or restricted key.')
  if (key.includes('_live_') && await ask('This is LIVE Stripe. Type LIVE to continue: ') !== 'LIVE')
    throw new SetupError('Stopped before using live mode.')
  return key
}

export async function products(api, prices) {
  const found = {}, ids = {}
  let product
  for (const plan of Object.keys(bindings)) {
    const lookup = 'eli_studio_' + plan
    const query = new URLSearchParams({'lookup_keys[]':lookup})
    const [p] = (await api('prices?' + query)).data
    if (!p) continue
    if (!priceId.test(p.id) || !productId.test(p.product) || (product && product !== p.product)
        || !p.active || p.currency !== 'usd' || p.unit_amount !== prices[plan]
        || (p.recurring?.interval ?? 'lifetime') !== plan || (p.recurring?.interval_count ?? 1) !== 1)
      throw new SetupError('The existing ' + lookup + ' price does not match. Check its amount and product in Stripe. No existing price was changed.')
    product = p.product
    found[plan] = p.id
  }
  if (product) {
    const p = await api('products/' + product)
    if (!p.active || p.name !== 'ELI Studio') throw new SetupError('Check the ELI Studio product name and status in Stripe.')
  } else {
    for await (const p of list(api, 'products', {active:true}, productId)) {
      if (p.name === 'ELI Studio') { product = p.id; break }
    }
    if (!product) product = (await api('products', {name:'ELI Studio'}, {retryKey:'eli-studio-product-v1'})).id
  }
  if (!productId.test(product)) throw new SetupError('Unexpected product ID.')
  for (const [plan, binding] of Object.entries(bindings)) {
    const lookup = 'eli_studio_' + plan
    const params = {product, currency:'usd', unit_amount:prices[plan], lookup_key:lookup}
    if (plan !== 'lifetime') params['recurring[interval]'] = plan
    const id = found[plan] || (await api('prices', params, {retryKey:lookup + '-' + product + '-' + prices[plan]})).id
    if (!priceId.test(id)) throw new SetupError('Unexpected price ID.')
    ids[binding] = id
  }
  return ids
}

export function webhookURL(input) {
  let url
  try { url = new URL(input) } catch { throw new SetupError('Enter a full HTTPS address.') }
  if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash ||
      !['/', '/api/webhook'].includes(url.pathname)) throw new SetupError('Enter the HTTPS site address without extra paths or parameters.')
  return url.origin + '/api/webhook'
}

export async function register(api, url) {
  for await (const endpoint of list(api,'webhook_endpoints',{},/^we_[A-Za-z0-9]+$/)) {
    if (endpoint.url === url) return null
  }
  const params = {url}
  events.forEach((event,index) => { params['enabled_events[' + index + ']'] = event })
  const endpoint = await api('webhook_endpoints', params)
  if (!endpoint.secret?.startsWith('whsec_')) throw new SetupError('Missing webhook signing secret.')
  return endpoint.secret
}

export async function matches(api, target) {
  const customers = []
  if (customerId.test(target)) {
    const c = await api('customers/' + target, null, {optional:true})
    if (c && !c.deleted && c.id === target) customers.push(c)
  } else if (/^[^\s@]+@[^\s@]+$/.test(target)) {
    for await (const c of list(api,'customers',{email:target}, customerId)) {
      if (!customerId.test(c.id) || c.deleted || c.email !== target) continue
      const states = []
      for await (const s of list(api,'subscriptions',{customer:c.id, status:'all'}, /^sub_[A-Za-z0-9]+$/))
        states.push(s.status)
      customers.push({...c, states})
    }
  } else throw new SetupError('Use node setup.mjs key followed by the Stripe customer ID or email.')
  return customers
}

export async function revoke(api,c) {
  if (!customerId.test(c.id)) throw new SetupError('Invalid customer ID')
  const version = String(Number(epoch(c)) + 1)
  await api('customers/' + c.id, {'metadata[eli_key_epoch]':version})
}

async function support(target, command) {
  if (command === 'revoke' && !customerId.test(target)) throw new SetupError('Revoke requires a customer ID.')
  const key = await getKey()
  const api = (...args) => stripe(key,...args)
  const customers = await matches(api, target)
  if (!customers.length) throw new SetupError('No matching customer. Check the spelling and Stripe mode.')
  let id = target
  if (!customerId.test(target)) {
    for (const c of customers) console.log(c.id, c.metadata?.eli_lifetime === '1' ? 'lifetime' : '', 'Subscriptions:', c.states.join(', ') || 'none')
    id = await ask('After verifying the buyer, paste their customer ID: ')
    if (!customers.some(c => c.id === id)) throw new SetupError('Customer not in the list.')
  }
  const c = customers.find(c => c.id === id)
  console.log('Customer:', c.id, 'livemode:', c.livemode)
  if (command === 'revoke') {
    if (await ask('Invalidate this customer’s restore key and sign out all devices? Type REVOKE: ') === 'REVOKE') {
      await revoke(api,c)
      console.log('Access keys revoked. Billing is unchanged.')
    }
    return
  }
  const custom = await hidden('ELI_LICENSE_SECRET from your password manager, or Enter only for legacy fallback')
  console.log('Private restore key, share only with the verified buyer:', await restoreKey({ELI_STRIPE_KEY:key, ELI_LICENSE_SECRET:custom}, id, epoch(c)))
}

async function setupProducts() {
  const key = await getKey()
  const api = (...args) => stripe(key,...args)
  const prices = {}
  for (const [plan, cents] of Object.entries(amounts)) {
    const answer = await ask(plan + ' price in US cents [' + cents + ']: ')
    if (answer && !/^[1-9]\d{1,7}$/.test(answer)) throw new SetupError('Use whole cents from 50 to 99999999.')
    prices[plan] = answer ? Number(answer) : cents
    if (prices[plan] < 50) throw new SetupError('Use at least 50 cents.')
  }
  const trial = await ask('Monthly/yearly trial days per customer (payment method required), 0 to disable [0]: ') || '0'
  if (!/^\d{1,3}$/.test(trial) || Number(trial) > 730) throw new SetupError('Trial days must be 0 to 730.')
  const site = await ask('Your ELI HTTPS site for Stripe webhooks, or Enter to keep existing webhook (required for checkout): ')
  const url = site && webhookURL(site)
  console.log('US cents:', prices, 'Trial days:',trial, 'Webhook:', url || 'unchanged')
  if (await ask('Create or reuse Stripe prices and connect eli-v53-studio? Type CONNECT: ') !== 'CONNECT') return
  await license()
  const ids = await products(api, prices)
  for (const [name, value] of Object.entries(ids)) console.log(name + ': ' + value)
  for (const [name, value] of Object.entries(ids)) put(name, value)
  put('ELI_TRIAL_DAYS',trial)
  put('ELI_STRIPE_KEY', key)
  if (url) {
    const secret = await register(api, url)
    if (secret) put('ELI_STRIPE_WEBHOOK', secret)
    else console.log('Endpoint already exists. Verify ELI_STRIPE_WEBHOOK in Cloudflare matches that endpoint in this Stripe mode.')
  }
}

async function beta(args) {
  const flags = {count:'1', days:'14', host:'https://eliworkstation.com'}
  let install = false, rotate = false
  while (args.length) {
    const name = args.shift()
    if (name === '--install') { install = true; continue }
    if (name === '--rotate-secret') { rotate = true; continue }
    if (!['--count','--days','--host'].includes(name) || !args.length)
      throw new SetupError('Use beta [--count N] [--days D] [--host https://your-site] [--install]. Never pass secrets as arguments.')
    flags[name.slice(2)] = args.shift()
  }
  if (!/^[1-9]\d{0,3}$/.test(flags.count) || Number(flags.count) > 1000 ||
      !/^[1-9]\d{0,3}$/.test(flags.days) || Number(flags.days) > 3650)
    throw new SetupError('Use 1 to 1000 codes and 1 to 3650 days.')
  if (rotate && !install) throw new SetupError('--rotate-secret requires --install. No secrets were changed.')
  const host = new URL(webhookURL(flags.host)).origin
  if (install && secretNames().includes('ELI_LICENSE_SECRET')) {
    if (!rotate) throw new SetupError('ELI_LICENSE_SECRET already exists. No secrets were changed. Set ELI_BETA to 1 and omit --install to issue codes. Only use --install --rotate-secret to deliberately replace the signing secret.')
    console.error('WARNING: REPLACING ELI_LICENSE_SECRET. A different value signs everyone out, invalidates paid restore keys and beta codes, and removes browser access to beta projects.')
  }
  let secret = process.env.ELI_LICENSE_SECRET
  if (!secret && stdin.isTTY) secret = await hidden('Paste the ELI_LICENSE_SECRET from your password manager')
  if (!secret && !stdin.isTTY) {
    secret = ''
    stdin.setEncoding('utf8')
    for await (const chunk of stdin) {
      secret += chunk
      if (secret.length > 4096) throw new SetupError('Expected a single license secret on standard input.')
    }
  }
  secret = secret?.trim()
  if (!secret || secret.length < 32 || /[\r\n]/.test(secret) || /^(sk|rk)_(test|live)_/.test(secret))
    throw new SetupError('Provide the Worker’s single random license secret (at least 32 characters), not a Stripe key.')
  if (install) {
    put('ELI_LICENSE_SECRET',secret)
    put('ELI_BETA','1')
  }
  for (let i = 0; i < Number(flags.count); i++) {
    const {id,code,expires} = await mintBeta(secret,Number(flags.days))
    console.log('ID:',id,'Expires:',new Date(expires*1000).toISOString(),'Code:',code,'Link:',host+'/?beta='+code)
  }
}

async function main([command, target, ...extra]) {
  if (command === 'beta') return beta(target === undefined ? [] : [target,...extra])
  const isSupport = ['key','revoke'].includes(command)
  if (extra.length || (!isSupport && target) || ![undefined,'billing','key','revoke','products','cloud'].includes(command))
    throw new SetupError('Use setup.mjs [billing|products|cloud|key <customer ID or email>|revoke <customer ID>]. Never pass secrets as arguments.')
  if (isSupport) return support(target || await ask('Customer ID or email: '), command)
  if (command === 'cloud' && !existsSync(new URL('./cloud.mjs',import.meta.url)))
    throw new SetupError('Cloud project setup is not included in this copy. Get the complete release containing cloud.mjs, then run node setup.mjs cloud again.')
  if (!existsSync('public/index.html')) throw new SetupError('Extract the entire Cloudflare package or run npm run build first.')
  const config = ['--config','wrangler.production.jsonc']
  exec(['deploy','--dry-run',...config])
  if (!process.env.CLOUDFLARE_API_TOKEN) exec(['login'])
  exec(['whoami'])
  if (command === 'cloud') return (await import('./cloud.mjs')).setupCloud({ask,exec,SetupError})
  if (command === 'products') return setupProducts()
  if (command === 'billing') {
    if (await ask('Connect Stripe to the deployed Worker? Type CONNECT to proceed: ') === 'CONNECT') {
      const price = await ask('Recurring monthly Stripe price ID: ')
      if (!priceId.test(price)) throw new SetupError('Expected a Stripe price ID.')
      const key = await getKey()
      await license()
      put('ELI_STRIPE_PRICE', price)
      put('ELI_STRIPE_KEY', key)
      return
    }
  } else if (await ask('Publish eli-v53-studio to eliworkstation.com with the private eli-projects bucket on this account? Type DEPLOY to proceed: ') === 'DEPLOY') {
    exec(['r2','bucket','info','eli-projects'])
    exec(['deploy',...config])
    return
  }
  console.log('No changes made.')
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main(process.argv.slice(2)).catch(err => {
    console.error(err instanceof SetupError ? err.message : 'Setup stopped. Check network, Stripe key permissions and Stripe request logs, then retry.')
    process.exitCode = 1
  })
}
