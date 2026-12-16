// Only the static workstation and its UI assets are publicly served.
// Browser-scoped licensing. Check subscription state with Stripe on each launch.
const json=(data,status=200,headers={})=>Response.json(data,{status,headers:{'Cache-Control':'no-store',...headers}})
const cookie=(k,v,age)=>k+'='+v+'; Max-Age='+age+'; Path=/; HttpOnly; Secure; SameSite=Lax'
export default {async fetch(req,env){
 const url=new URL(req.url),path=url.pathname
 if(!path.startsWith('/api/'))return env.ASSETS.fetch(req)
 const configured=!!(env.ELI_STRIPE_KEY&&env.ELI_STRIPE_PRICE)
 if(!configured)return path==='/api/plan'?json({tracks:16,ready:false}):json({error:'Billing disabled'},503)
 if(req.method==='POST'&&req.headers.get('Origin')!==url.origin)return json({},403)
 const read=k=>(req.headers.get('Cookie')||'').split(';').map(v=>v.trim()).find(v=>v.startsWith(k+'='))?.slice(k.length+1)
 async function stripe(route,params){
   const result=await fetch('https://api.stripe.com/v1/'+route,{method:params?'POST':'GET',headers:{Authorization:'Bearer '+env.ELI_STRIPE_KEY},body:params?new URLSearchParams(params):undefined})
   if(!result.ok)throw Error('Stripe unavailable')
   return result.json()
 }
 async function account(id){
  if(!/^cs_(test|live)_[A-Za-z0-9]+$/.test(id||''))return null
  const session=await stripe('checkout/sessions/'+id+'?expand[]=subscription')
  const sub=session.subscription
  if(session.status!=='complete'||session.mode!=='subscription'||!sub?.items?.data?.some(i=>i.price.id===env.ELI_STRIPE_PRICE))return null
  return {customer:session.customer,active:['trialing','active'].includes(sub.status),nonce:session.client_reference_id}
 }
 try{
  const id=read('__Host-eli')
  if(path==='/api/return'&&req.method==='GET'){
   const key=url.searchParams.get('session_id'),a=await account(key)
   if(!a?.nonce||a.nonce!==read('__Host-eli-start'))return json({error:'Use the original checkout browser'},403)
   return new Response(null,{status:303,headers:{Location:'/', 'Set-Cookie':cookie('__Host-eli',key,31536000),'Referrer-Policy':'no-referrer','Cache-Control':'no-store'}})
  }
  const a=await account(id)
  if(path==='/api/plan')return json({tracks:a?.active?64:16,ready:true,customer:!!a})
  if(req.method!=='POST')return json({},405)
  if(path==='/api/portal'&&a)return json({url:(await stripe('billing_portal/sessions',{customer:a.customer,return_url:url.origin+'/'})).url})
  if(path==='/api/checkout'&&!a?.active){
   const nonce=crypto.randomUUID()
   const session=await stripe('checkout/sessions',{mode:'subscription','line_items[0][price]':env.ELI_STRIPE_PRICE,'line_items[0][quantity]':'1',client_reference_id:nonce,success_url:url.origin+'/api/return?session_id={CHECKOUT_SESSION_ID}',cancel_url:url.origin+'/',...(a?{customer:a.customer}:{})})
   return json({url:session.url},200,{'Set-Cookie':cookie('__Host-eli-start',nonce,86400)})
  }
  return json({},404)
 }catch{return json({error:'Subscription verification unavailable'},503)}
}}
