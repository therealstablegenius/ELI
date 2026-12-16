import {validProject} from './validate.mjs'
// One conditional catalog per customer commits heads and quota together. A snapshot
// is immutable, with a unique name even when two writers propose the same revision.
const MiB = 1024 ** 2
const privateHeaders = {'Cache-Control':'private, no-store', 'X-Content-Type-Options':'nosniff'}
const setting = (value, fallback, max) => {
  const n = Number(value)
  return Number.isSafeInteger(n) && n > 0 ? Math.min(n, max) : fallback
}
const summary = ({key, sha256, op_id, ...meta}) => meta
const usage = projects => projects.reduce((total, p) =>
  total + p.versions.reduce((n, v) => n + v.size, 0), 0)

export async function handleProjects(req, env, url, account, {json}) {
  let context = {}
  const reply = (body, status=200) => json(status>=400 ? {...context,...body} : body, status, privateHeaders)
  const fail = (status, error) => reply({error}, status)
  const bucket = env.PROJECTS
  if (!bucket) return fail(501, 'Cloud projects are not enabled')
  // Only the Worker can resolve identity. A beta invitation may be shared;
  // require the complete per-claim tenant, never just the invitation ID.
  const beta = /^beta_[0-9A-F]{10}_[0-9A-F]{32}$/.test(account?.customer)
  const personal = account?.personal === true && /^free_[a-f0-9]{64}$/.test(account.customer)
  if (!beta && !personal && !/^cus_[A-Za-z0-9]{1,128}$/.test(account?.customer)) return fail(401, 'Sign in to Studio')
  const route = /^\/api\/projects(?:\/([a-zA-Z0-9_-]{1,64})(\/revisions)?)?$/.exec(url.pathname)
  if (!route) return fail(404, 'Unknown project route')
  const [, id, history] = route
  const op = req.headers.get('X-Op-Id')
  if (id) context = {project_id:id, revision:null}
  if (op != null && !/^[a-zA-Z0-9_-]{1,64}$/.test(op)) return fail(400,'Invalid op_id')
  if (op) context.op_id = op
  const read = req.method === 'GET', save = req.method === 'PUT'
  if (!read && (!id || history || (!save && req.method !== 'DELETE'))) return fail(405, 'Method not allowed')
  if (save && (!account.active || (beta && !(account.expires > Date.now()/1000))))
    return fail(403, 'Studio is required to save to the cloud')
  const root = 'u/' + account.customer + '/p/'
  const index = root + 'heads.json'
  const keep = personal ? 3 : setting(env.ELI_CLOUD_KEEP, 10, 25)
  const limit = personal ? 60 * MiB : setting(env.ELI_CLOUD_QUOTA_MB, 2048, 65536) * MiB
  const cap = personal ? 12 * MiB : setting(env.ELI_CLOUD_MAX_MB, 50, 50) * MiB
  const count = personal ? 5 : setting(env.ELI_CLOUD_COUNT, 100, 100)
  const headers = req.headers
  const conflict = v => reply({error:'conflict', head:v ? summary(v) : {revision:0, updated:null, size:0}}, 409)
  // A later sweep handles interrupted requests or cleanup failures. Never remove
  // an object on an ambiguous catalog write error: the CAS might have committed.
  const discard = async keys => {
    if (keys.length) try { await bucket.delete(keys) } catch { /* retry on sweep */ }
  }
  try {
    const record = await bucket.get(index)
    const catalog = record ? await record.json() : {projects:[]}
    const {projects} = catalog
    const project = projects.find(p => p.id === id)
    const versions = project?.versions || []
    const head = versions[0]
    context.revision = head?.revision || 0
    if (!id) return reply({
      projects:projects.map(p => ({id:p.id, ...summary(p.versions[0])})),
      quota:{used:usage(projects), limit}, maxSize:cap
    })
    if (!head && !save) return fail(404, 'Project not found')
    if (history) return reply({revisions:versions.map(summary)})
    if (read) {
      const rev = url.searchParams.get('rev')
      if (rev !== null && !/^[1-9]\d*$/.test(rev)) return fail(400, 'Invalid revision')
      const v = rev === null ? head : versions.find(x => x.revision === Number(rev))
      if (!v) return fail(404, 'Revision not found')
      const snapshot = await bucket.get(v.key)
      if (!snapshot) return fail(503, 'Snapshot unavailable; refresh projects')
      return new Response(snapshot.body, {headers:{
        ...privateHeaders, 'Content-Type':'application/json', 'Content-Length':String(v.size),
        'Content-Disposition':'attachment; filename="' + id + '.pulse"',
        'X-SHA256':v.sha256, 'X-Schema-Version':String(v.schema_version),
        'X-Project-Title':v.title, 'X-Revision':String(v.revision)
      }})
    }

    const match = /^"(0|[1-9]\d*)"$/.exec(headers.get('If-Match'))
    if (!match || !Number.isSafeInteger(Number(match[1]))) return fail(400, 'Expected If-Match: "base revision"')
    const base = head?.revision || 0
    const repeated = save && op && versions.find(v=>v.op_id===op)
    if (!repeated && +match[1] !== base) return conflict(head)
    let next
    const dropped = save ? versions.slice(keep - 1) : versions
    if (save) {
      if (!project && projects.length >= count) return fail(413, 'Cloud project count limit reached')
      if (headers.get('Content-Type')?.split(';')[0].trim().toLowerCase() !== 'application/json' ||
          headers.has('Content-Encoding')) return fail(415, 'Expected uncompressed application/json')
      const length = headers.get('Content-Length')
      if (!/^[1-9]\d*$/.test(length) || !req.body) return fail(411, 'Exact Content-Length required')
      const size = Number(length)
      if (size > cap) return fail(413, 'Project too large')
      if (!repeated && usage(projects) + size - dropped.reduce((n,v) => n + v.size, 0) > limit)
        return fail(413, 'Cloud storage full')
      const title = headers.get('X-Project-Title') || id
      if (!/^[a-zA-Z0-9 _-]{1,64}$/.test(title)) return fail(400, 'Invalid project title')
      const sha256 = headers.get('X-SHA256')
      if (!/^[a-f0-9]{64}$/.test(sha256)) return fail(400, 'Expected lowercase SHA-256 hex')
      if (headers.get('X-Schema-Version') !== '1') return fail(400, 'Unsupported schema_version; expected 1')
      if (repeated && (repeated.revision!==+match[1]+1 || repeated.sha256!==sha256 ||
          repeated.size!==size || repeated.title!==title)) return conflict(head)
      const key = root + id + '/' + crypto.randomUUID()
      let stored
      try {
        // Free uploads are small and validated before any persistent write.
        // Studio uploads stream directly. R2 verifies both payloads by digest.
        let content = req.body
        if (personal) {
          content = await req.arrayBuffer()
          if (content.byteLength !== size) return fail(400, 'Incorrect Content-Length')
          let project
          try { project = JSON.parse(new TextDecoder().decode(content)) }
          catch { return fail(422,'Invalid project file') }
          if (project?.mixer?.limit === 64 || project?.banks?.length > 16)
            return fail(403,'Save this 64-track project in your Studio library.')
          if (!validProject(project)) return fail(422,'Check the project and its audio before uploading.')
        }
        stored = await bucket.put(key, content, {sha256})
      } catch (error) {
        if (/checksum|digest|hash|sha-?256|length|10037/i.test(error.message)) return fail(400, 'Invalid upload checksum or length')
        throw error
      }
      if (stored.size !== size) {
        await discard([key])
        return fail(400, 'Incorrect Content-Length')
      }
      if (repeated) {
        await discard([key])
        return reply({id,...summary(repeated)})
      }
      // Portable v1 writes "version" first. Inspect only its prefix; media and
      // detailed project invariants are validated by openProject on import.
      const prefix = await bucket.get(key, {range:{offset:0, length:Math.min(size, 128)}})
      if (!/^\s*\{\s*"version"\s*:\s*1\s*[,}]/.test(await prefix.text())) {
        await discard([key])
        return fail(400, 'Expected a version 1 portable project')
      }
      next = {key, title, revision:base+1, size, sha256, op_id:op, schema_version:1, updated:new Date().toISOString()}
      if (!project) projects.push({id, versions:[next]})
      else project.versions = [next, ...versions.slice(0, keep - 1)]
    } else projects.splice(projects.indexOf(project), 1)

    // Bounded periodic sweep, never used for quota. List BEFORE the CAS; after a
    // successful CAS no other writer who staged one of these keys can commit it.
    // A nonce also prevents catalog ABA after deleting and recreating a project.
    const garbage = dropped.map(v => v.key)
    if (!catalog.sweep || Date.now() >= catalog.sweep) {
      const page = await bucket.list({prefix:root, limit:256, cursor:catalog.cursor})
      const live = new Set([index, ...projects.flatMap(p => p.versions.map(v => v.key))])
      for (const item of page.objects) {
        if (!live.has(item.key) && item.uploaded < Date.now() - 600000) garbage.push(item.key)
      }
      catalog.cursor = page.truncated ? page.cursor : undefined
      catalog.sweep = Date.now() + (page.truncated ? 60000 : 3600000)
    }
    catalog.nonce = crypto.randomUUID()
    const onlyIf = record ? {etagMatches:record.etag} : new Headers({'If-None-Match':'*'})
    if (!await bucket.put(index, JSON.stringify(catalog), {onlyIf})) {
      if (next) await discard([next.key])
      const fresh = await bucket.get(index)
      const current = (await fresh.json()).projects.find(p => p.id === id)?.versions[0]
      context.revision = current?.revision || 0
      if (op && next && current?.op_id===op && current.revision===next.revision &&
          current.title===next.title && current.sha256===next.sha256) return reply({id,...summary(current)})
      if ((current?.revision || 0) !== base || current?.key !== head?.key) return conflict(current)
      return fail(503, 'Another project just changed; retry')
    }
    await discard([...new Set(garbage)])
    return reply(next ? {id, ...summary(next)} : {deleted:true})
  } catch {
    return fail(503, 'Cloud storage unavailable; retry')
  }
}
