import { billing, configured, entitlement } from './billing.mjs'
import { validProject } from './validate.mjs'

const headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff','Vary':'Cookie'}
const reply=(data,status=200)=>Response.json(data,{status,headers})
const fail=(status,error)=>reply({error},status)
const capacity=12*1024*1024
const plans={free:{tracks:16,slots:5},studio:{tracks:64,slots:100}}
const conflict=()=>fail(409,'A newer copy exists. Download this beat or save it as a new project, then refresh.')
const missing=()=>fail(404,'Project not found.')
const columns='id,name,revision,tracks,bytes,updated'
const forget=async(bucket,key)=>{try{await bucket.delete(key)}catch{console.warn('Project object cleanup pending')}}
async function readBody(req) {
  const reader=req.body?.getReader()
  if(!reader)return null
  const chunks=[]
  let size=0
  for(;;) {
    const {value,done}=await reader.read()
    if(done)break
    if((size+=value.length)>capacity){await reader.cancel();return null}
    chunks.push(value)
  }
  return new Blob(chunks,{type:'application/json'})
}
async function run(req,env,user,links) {
  const url=new URL(req.url), method=req.method
  const path=url.pathname.replace(/^\/api\/eli\/?/,'')
  const write=method!=='GET'
  if(write && (req.headers.get('origin')!==url.origin || req.headers.get('X-ELI-Client')!=='studio'))
    return fail(403,'Only the ELI studio can change projects.')
  if(!user?.userId || !user.email) {
    if(!write && path==='session')return reply({...links,signedIn:false,plan:'free',...plans.free,capacity,ready:configured(env)})
    return fail(401,'Sign in to access cloud projects.')
  }
  const db=env.DB, storage=env.BUCKET, owner=user.userId
  if(!db || !storage)return fail(503,'Cloud storage is offline. Use Save in browser or Download.')
  const query=(sql,...args)=>db.prepare(sql).bind(...args)
  let account=await query('SELECT * FROM eli_accounts WHERE owner=?',owner).first()
  if(!account) {
    await query('INSERT OR IGNORE INTO eli_accounts(owner,joined) VALUES (?,?)',owner,Date.now()).run()
    account=await query('SELECT * FROM eli_accounts WHERE owner=?',owner).first()
  }
  if(method==='POST' && ['checkout','portal'].includes(path)){
    try {
      const out=await billing(env,account,user.email,path==='portal',url.origin)
      return out.error?fail(409,out.error):reply(out)
    } catch{return fail(503,'Billing is unavailable. Your work is safe.')}
  }
  if(!write && path==='session'){
    let sub
    try { sub=await entitlement(env,account,url.searchParams.get('refresh')==='1') }
    catch { sub={plan:'free',offline:true} }
    const projects=await query('SELECT '+columns+' FROM eli_projects WHERE owner=? ORDER BY updated DESC',owner).all()
    return reply({...links,signedIn:true,email:user.email,plan:sub.plan,...plans[sub.plan],capacity,
      ready:configured(env)&&!sub.offline,customer:!!account.stripe,billingOffline:!!sub.offline,projects:projects.results})
  }
  const match=/^projects(?:\/([0-9a-f-]{36}))?$/.exec(path)
  if(!match)return missing()
  const id=match[1]||crypto.randomUUID()
  const old=match[1]?await query('SELECT * FROM eli_projects WHERE id=? AND owner=?',id,owner).first():null
  if(match[1] && !old)return missing()
  if(!write && old) {
    const b=await storage.get(old.location)
    if(!b)return fail(503,'The media is temporarily unavailable. Please refresh.')
    return new Response(b.body,{headers:{...headers,'Content-Type':'application/json',
      'X-ELI-Revision':String(old.revision),'X-ELI-Name':old.name}})
  }
  if(old && req.headers.get('If-Match')!=='"'+old.revision+'"')return conflict()
  if(method==='DELETE' && old) {
    const gone=await query('DELETE FROM eli_projects WHERE owner=? AND id=? AND revision=? RETURNING location',owner,id,old.revision).first()
    if(!gone)return conflict()
    await forget(storage,gone.location)
    return reply({deleted:true})
  }
  if(method!==(old?'PUT':'POST'))return fail(405,'Unsupported action.')
  const name=req.headers.get('X-ELI-Name')?.trim()
  if(!name || !/^[A-Za-z0-9 _-]{1,60}$/.test(name))return fail(422,'Use 1–60 letters, numbers, spaces, underscores or dashes.')
  if(req.headers.get('content-type')?.split(';')[0]!=='application/json')return fail(415,'Expected ELI project data.')
  let sub
  try {sub=await entitlement(env,account)} catch {return fail(503,'Could not check subscription. Try again or download your beat.')}
  const {tracks,slots}=plans[sub.plan]
  if(!old && (await query('SELECT count(*) AS n FROM eli_projects WHERE owner=?',owner).first()).n>=slots)
    return fail(409,'All cloud slots are in use. Update an existing project or free up a slot.')
  if(old && old.tracks>tracks)return fail(403,'Download your Studio backup before making a new 16-track project.')
  const tooBig=()=>fail(413,'This project exceeds the 12 MiB cloud limit. Download a local copy.')
  if(Number(req.headers.get('content-length'))>capacity)return tooBig()
  const blob=await readBody(req)
  if(!blob)return tooBig()
  let project
  try{project=JSON.parse(await blob.text())}catch{return fail(400,'Invalid project JSON.')}
  if(project?.mixer?.limit>tracks || project?.banks?.length>tracks || project?.lanes?.length>tracks)
    return fail(403,'This project requires Studio.')
  if(!validProject(project))return fail(422,'Invalid ELI project. Check your tracks and sample data.')
  const count=project.mixer.limit
  const location='projects/'+id+'/'+crypto.randomUUID()
  const updated=Date.now()
  await storage.put(location,blob)
  const row=old?
    await query('UPDATE eli_projects SET name=?, location=?, bytes=?, tracks=?, updated=?, revision=revision+1 WHERE owner=? AND id=? AND revision=? RETURNING '+columns,
      name,location,blob.size,count,updated,owner,id,old.revision).first():
    await query('INSERT INTO eli_projects (id,owner,name,revision,location,bytes,tracks,updated) SELECT ?,?,?,1,?,?,?,? WHERE (SELECT COUNT(*) FROM eli_projects WHERE owner=?)<? RETURNING '+columns,
      id,owner,name,location,blob.size,count,updated,owner,slots).first()
  if(!row){
    await forget(storage,location)
    return old?conflict():fail(409,'All cloud slots are in use. Refresh your project list.')
  }
  if(old)await forget(storage,old.location)
  return reply(row,old?200:201)
}
export async function serve(req,env,user,links={}) {
  try{return await run(req,env,user,links)}
  catch(err){console.error('ELI workspace error',err.name);return fail(503,'Workspace unavailable. Save a local copy and try again.')}
}
