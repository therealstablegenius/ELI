// GET /api/pack: Studio plugin definitions (assets/plugins/studio.json, copied to ./studio-pack.json by build.mjs).
// Only active accounts (any paid plan, lifetime, or an active beta) receive the pack; everyone else gets 403 + upgrade.
// The JSON is imported lazily so Node can import worker.mjs before a build has produced studio-pack.json.
let pack = null
const noStore = {'Cache-Control':'private, no-store'}

export async function handlePack(req, env, url, account, {json}) {
  if (req.method !== 'GET') return json({error:'Method not allowed'}, 405, {...noStore, Allow:'GET'})
  if (!account?.active) return json({error:'Studio plugins require an active ELI Studio plan', upgrade:true}, 403, noStore)
  try {
    pack ||= (await import('./studio-pack.json', {with:{type:'json'}})).default
  } catch {
    return json({error:'Studio plugins are not available on this deployment'}, 503, noStore)
  }
  return json(pack, 200, noStore)
}
