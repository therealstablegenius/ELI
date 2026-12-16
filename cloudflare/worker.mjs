import { serve } from './service.mjs'
// Independent Cloudflare deployment. The public studio needs no cookies.
// Protect /account using an Access application for this exact hostname.
const redirect=(to,cookie)=>new Response(null,{status:303,headers:{
  'Cache-Control':'private, no-store','Location':to,'Set-Cookie':cookie
}})
const policy='; HttpOnly; Secure; SameSite=Lax; Path=/api/eli/'
function bytes(encoded){
  const s=encoded.replace(/-/g,'+').replace(/_/g,'/')
  return Uint8Array.from(atob(s),c=>c.charCodeAt(0))
}
const jsonPart=s=>JSON.parse(new TextDecoder().decode(bytes(s)))
let certs
export async function verifyAccess(jwt,env){
  if(!jwt || jwt.length>8000 || !/^[a-z0-9][a-z0-9-]{0,62}$/.test(env.ELI_ACCESS_TEAM||'') || !env.ELI_ACCESS_AUD)return null
  const issuer='https://'+env.ELI_ACCESS_TEAM+'.cloudflareaccess.com'
  try{
    const parts=jwt.split('.')
    if(parts.length!==3)return null
    const [h,p,s]=parts,head=jsonPart(h),payload=jsonPart(p),now=Date.now()/1000
    if(head.alg!=='RS256'||typeof head.kid!=='string'||payload.iss!==issuer||
        ![payload.aud].flat().includes(env.ELI_ACCESS_AUD)||!Number.isFinite(payload.exp)||
        now>=payload.exp || (payload.nbf!==undefined && (!Number.isFinite(payload.nbf)||payload.nbf>now))||
        !payload.sub || typeof payload.sub!=='string'|| typeof payload.email!=='string' || !payload.email)return null
    if(!certs || certs.issuer!==issuer || certs.until<=now){
      const response=await fetch(issuer+'/cdn-cgi/access/certs',{redirect:'error',signal:AbortSignal.timeout(5000)})
      if(!response.ok)return null
      certs={issuer,keys:(await response.json()).keys,until:now+300}
    }
    const key=certs.keys.find(k=>k.kid===head.kid && k.kty==='RSA')
    if(!key)return null
    const rsa='RSASSA-PKCS1-v1_5'
    const pub=await crypto.subtle.importKey('jwk',key,{name:rsa,hash:'SHA-256'},false,['verify'])
    if(!await crypto.subtle.verify(rsa,pub,bytes(s),new TextEncoder().encode(h+'.'+p)))return null
    return {userId:issuer+'|'+payload.sub,email:payload.email}
  }catch{return null}
}
export default {
  async fetch(req,env){
    const {pathname}=new URL(req.url)
    const enabled=!!(env.ELI_ACCESS_AUD && env.ELI_ACCESS_TEAM && env.DB && env.BUCKET)
    if(pathname==='/account'){
      const jwt=req.headers.get('Cf-Access-Jwt-Assertion')
      const user=enabled && await verifyAccess(jwt,env)
      if(!user)return new Response('Please check your Cloudflare Access configuration for /account.',{status:401})
      return redirect('/?workspace=1','__Secure-eli='+jwt+policy)
    }
    if(pathname==='/logout')return redirect('/cdn-cgi/access/logout','__Secure-eli=; Max-Age=0'+policy)
    if(!pathname.startsWith('/api/eli/'))return env.ASSETS.fetch(req)
    const token=req.headers.get('Cookie')?.match(/(?:^|;\s*)__Secure-eli=([^;]+)/)?.[1]
    const user=enabled?await verifyAccess(token,env):null
    return serve(req,env,user,{login:enabled?'/account':null,logout:'/logout',provider:'Cloudflare Access'})
  }
}
