// A personal library has a portable, generated access key. Only its digest is
// used as the storage prefix. A library never grants access to a paid plan.
import {handleProjects} from './projects.mjs'
const enc=new TextEncoder()
const hex=b=>Array.from(new Uint8Array(b),x=>x.toString(16).padStart(2,'0')).join('')
const hash=async text=>hex(await crypto.subtle.digest('SHA-256',enc.encode(text)))
const cookieName='__Host-eli-library'
const cookie=value=>cookieName+'='+value+'; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age='+(value?2592000:0)
const headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'}
const json=(data,status=200,extra={})=>Response.json(data,{status,headers:{...headers,...extra}})
const fail=(code,error)=>json({error},code)
const matches=x=>/^ELI-L1-[a-f0-9]{64}$/.test(x)
async function issue(){
  const secret=hex(crypto.getRandomValues(new Uint8Array(28)))
  return 'ELI-L1-'+secret+(await hash('ELI-L1-'+secret)).slice(0,8)
}
async function principal(k){
  if(!matches(k)||(await hash(k.slice(0,-8))).slice(0,8)!==k.slice(-8))return null
  return hash('eli-personal-library-v1|'+k)
}
export async function personal(req,env,url,read){
  const path=url.pathname.slice('/api/library'.length)
  const method=req.method
  if(method!=='GET' && req.headers.get('origin')!==url.origin)return fail(403,'Wrong origin')
  if(env.LIBRARY_WRITES && (method==='POST'||method==='PUT')){
    const key=req.headers.get('CF-Connecting-IP')||'local'
    if(!(await env.LIBRARY_WRITES.limit({key})).success)return fail(429,'Try again in a minute.')
  }
  if(!path && method==='DELETE')return json({signedIn:false},200,{'Set-Cookie':cookie('')})
  const id=await principal(read(cookieName))
  if(!path && method==='GET')return json({enabled:!!env.PROJECTS,signedIn:!!id,library:id?.slice(0,16),slots:5})
  if(!env.PROJECTS)return fail(503,'Cloud storage is unavailable. Save locally.')
  if(method==='POST' && !path){
    if(req.headers.get('Content-Type')!=='application/json' || !req.headers.has('content-length') || !(Number(req.headers.get('content-length'))<=256))
      return fail(400,'Invalid request')
    const d=await req.json().catch(()=>null)
    const create=d?.action==='create'
    if(!create && d?.action!=='restore')return fail(400,'Choose Create or Restore')
    if(id)return fail(409,'Sign out of the current library first.')
    const key=create?await issue():String(d.key||'').trim()
    const owner=await principal(key)
    if(!owner)return fail(403,'Check the library key and try again.')
    return json({signedIn:true,enabled:true,library:owner.slice(0,16),slots:5,...(create?{key}:{})},200,{'Set-Cookie':cookie(key)})
  }
  if(!id)return fail(401,'Open your library first.')
  const parts=/^\/([a-f0-9]{16})\/projects(\/.*)?$/.exec(path)
  if(!parts || parts[1]!==id.slice(0,16))return fail(403,'This library changed. Reopen your project.')
  const route=new URL(url)
  route.pathname='/api/projects'+(parts[2]||'')
  return handleProjects(req,env,route,{customer:'free_'+id,personal:true,active:true},{json})
}
