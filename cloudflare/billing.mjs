// Billing is optional. Only Stripe's server-side subscription list grants Studio.
export const configured = e => Boolean(e.ELI_STRIPE_KEY && /^price_[a-zA-Z0-9]+$/.test(e.ELI_STRIPE_PRICE))
async function stripe(env, path, fields, key) {
  const headers = {Authorization:'Bearer '+env.ELI_STRIPE_KEY}
  if (key) headers['Idempotency-Key']=key
  const r = await fetch('https://api.stripe.com/v1/'+path,{
    method: fields?'POST':'GET', headers,
    body:fields ? new URLSearchParams(fields) : undefined,
    signal:AbortSignal.timeout(6000)
  })
  if (!r.ok) throw Error('Billing service unavailable')
  return r.json()
}
export async function entitlement(env, account, refresh=false) {
  if (!configured(env) || !account.stripe) return {plan:'free'}
  if (!refresh && Date.now()-account.checked<60000) return {plan:account.plan}
  const checked=Date.now()
  const q=new URLSearchParams({customer:account.stripe,price:env.ELI_STRIPE_PRICE,status:'all',limit:'100'})
  const res=await stripe(env,'subscriptions?'+q)
  const entries=res.data.filter(s=>s.customer===account.stripe &&
    s.items.data.some(item=>item.price.id===env.ELI_STRIPE_PRICE))
  const plan=entries.some(s=>['active','trialing'].includes(s.status))?'studio':'free'
  const pending=entries.some(s=>!['canceled','incomplete_expired'].includes(s.status))
  await env.DB.prepare('UPDATE eli_accounts SET plan=?,checked=? WHERE owner=? AND stripe=? AND checked<=?')
    .bind(plan,checked,account.owner,account.stripe,checked).run()
  return {plan,pending}
}
async function token(value) {
  const h=new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(value)))
  return Array.from(h,b=>b.toString(16).padStart(2,'0')).join('')
}
export async function billing(env, account, email, portal, origin) {
  if (!configured(env)) return {error:'Subscriptions are not open yet.'}
  const home=origin+'/?workspace=1'
  if(portal) {
    if (!account.stripe) return {error:'No billing account.'}
    const s=await stripe(env,'billing_portal/sessions',{customer:account.stripe,return_url:home})
    return {url:s.url}
  }
  if(!account.stripe){
    const key=await token(origin+'|'+account.owner)
    const customer=await stripe(env,'customers',{email},'eli-customer-'+key)
    await env.DB.prepare('UPDATE eli_accounts SET stripe=? WHERE owner=? AND stripe IS NULL')
      .bind(customer.id,account.owner).run()
    account=await env.DB.prepare('SELECT * FROM eli_accounts WHERE owner=?').bind(account.owner).first()
  }
  const status=await entitlement(env,account,true)
  if(status.pending) return {error:'You already have a subscription or pending payment. Open Manage billing.'}
  // Stripe keeps open Checkout sessions for 24h. Reuse one across devices.
  const q=new URLSearchParams({customer:account.stripe,status:'open',limit:'100'})
  const open=await stripe(env,'checkout/sessions?'+q)
  const sku=env.ELI_STRIPE_PRICE
  const session=open.data.find(s=>s.mode==='subscription' && s.metadata?.eli_price===sku && s.url)
  if(session) return {url:session.url}
  const s=await stripe(env,'checkout/sessions',{
    mode:'subscription',customer:account.stripe,'line_items[0][price]':sku,
    'line_items[0][quantity]':'1','metadata[eli_price]':sku,success_url:home+'&billing=return',cancel_url:home
  },'eli-checkout-'+account.stripe+'-'+sku+'-'+Math.floor(Date.now()/60000))
  return {url:s.url}
}
