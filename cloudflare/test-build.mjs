// Fast, offline tests for build.mjs and domain.mjs.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { cpSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, posix } from 'node:path'
import { fileURLToPath } from 'node:url'
import { build, validatePublic } from './build.mjs'
import { assertApexOnly, buildDomainConfig, parseJsonc } from './domain.mjs'

const here = dirname(fileURLToPath(import.meta.url))
const repoRoot = join(here, '..')
const hasFullSource = existsSync(join(repoRoot, 'ELI.html')) && existsSync(join(repoRoot, 'assets'))

function seedAssets(destAssets) {
  if (hasFullSource) {
    cpSync(join(repoRoot, 'assets'), destAssets, { recursive: true })
    return
  }
  mkdirSync(destAssets, { recursive: true })
  writeFileSync(join(destAssets, 'fflate.js'), '/* synthetic fflate */\n')
  writeFileSync(join(destAssets, 'fflate-LICENSE.txt'), 'MIT License\n')
  for (let i = 0; i < 4; i++) {
    writeFileSync(join(destAssets, `panel${i}.webp`), `RIFFpanel${i}`)
  }
}

function seedEliHtml(destHtml) {
  if (hasFullSource) {
    cpSync(join(repoRoot, 'ELI.html'), destHtml)
    cpSync(join(here,'sleeve.html'),join(dirname(destHtml),'cloudflare','sleeve.html'))
    return
  }
  writeFileSync(
    destHtml,
    `<!doctype html><meta charset=utf-8><script src="assets/fflate.js"></script><script>function skin(i){document.body.style.setProperty('--skin','url("assets/panel'+i+'.webp")');}</script>`,
  )
}

function snapshotDir(dir, relPrefix = '') {
  const map = new Map()
  const entries = readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))
  for (const entry of entries) {
    const full = join(dir, entry.name)
    const rel = relPrefix ? posix.join(relPrefix, entry.name) : entry.name
    if (entry.isDirectory()) {
      for (const [k, v] of snapshotDir(full, rel)) map.set(k, v)
    } else if (entry.isFile()) {
      const digest = createHash('sha256').update(readFileSync(full)).digest('hex')
      map.set(rel, digest)
    }
  }
  return map
}

function parseHeaderBlocks(text) {
  const blocks = new Map()
  let current = null
  for (const rawLine of text.split(/\r?\n/)) {
    assert.ok(rawLine.length <= 2000, `_headers line exceeds 2000 char limit: ${rawLine.slice(0, 60)}`)
    const trimmed = rawLine.trim()
    if (!trimmed || trimmed.startsWith('#')) continue
    if (!/^\s/.test(rawLine)) {
      current = trimmed
      if (!blocks.has(current)) blocks.set(current, new Map())
    } else {
      assert.ok(current, `Header line outside URL block: ${rawLine}`)
      const sep = trimmed.indexOf(':')
      assert.ok(sep > 0, `Invalid header line: ${rawLine}`)
      const name = trimmed.slice(0, sep).trim()
      const value = trimmed.slice(sep + 1).trim()
      blocks.get(current).set(name, value)
    }
  }
  return blocks
}

const tmpRoot = mkdtempSync(join(tmpdir(), 'eli-build-test-'))
try {
  // 0. If running inside a standalone packaged Cloudflare ZIP (no ../ELI.html), validate packaged public/.
  if (!hasFullSource) {
    validatePublic(join(here, 'public'))
  }

  // 1. Copy ELI.html and assets/ into a temp workspace and run build twice.
  const work1 = join(tmpRoot, 'run1')
  const cf1 = join(work1, 'cloudflare')
  mkdirSync(cf1, { recursive: true })
  seedEliHtml(join(work1, 'ELI.html'))
  seedAssets(join(work1, 'assets'))

  const res1 = build(cf1)
  assert.equal(res1.mode, 'built')

  const pub1 = join(cf1, 'public')
  const html1 = readFileSync(join(pub1, 'index.html'), 'utf8')
  assert.ok(html1.includes('<meta name=eli-cloud content=1>'), 'Missing eli-cloud meta tag')

  // Verify injected window.__ELI_ASSETS__ map parses cleanly and every value exists in public/.
  const mapMatch = html1.match(/<meta name=eli-cloud content=1><script>window\.__ELI_ASSETS__=(\{[^<]+\});<\/script>/)
  assert.ok(mapMatch, 'Missing injected window.__ELI_ASSETS__ map right after eli-cloud meta')
  const injectedMap = JSON.parse(mapMatch[1])
  assert.ok(Object.keys(injectedMap).length >= 5, 'Expected at least 5 entries in window.__ELI_ASSETS__')
  for (const [key, val] of Object.entries(injectedMap)) {
    assert.ok(!key.startsWith('assets/'), `Manifest key should be relative to assets/: ${key}`)
    assert.match(val, /^assets\/.+\.[0-9a-f]{8}\.[a-z0-9]+$/i, `Manifest value not hashed: ${key} -> ${val}`)
    assert.ok(existsSync(join(pub1, ...val.split('/'))), `Manifest target missing on disk: ${val}`)
  }

  // Every asset reference in index.html must be hashed and exist in public/.
  const refs = html1.match(/assets\/[A-Za-z0-9_][A-Za-z0-9_./-]*[A-Za-z0-9_]/g) || []
  assert.ok(refs.length >= 5, `Expected at least 5 rewritten asset refs, found ${refs.length}`)
  for (const ref of refs) {
    assert.match(ref, /^assets\/.+\.[0-9a-f]{8}\.[a-z0-9]+$/i, `Asset ref is not content-hashed: ${ref}`)
    assert.ok(existsSync(join(pub1, ...ref.split('/'))), `Missing hashed asset on disk: ${ref}`)
  }

  // fflate license file must still be shipped.
  const assetFiles = readdirSync(join(pub1, 'assets'))
  assert.ok(
    assetFiles.some((f) => /^fflate-LICENSE\.[0-9a-f]{8}\.txt$/.test(f)),
    `fflate license file not shipped in public/assets/: ${assetFiles.join(', ')}`,
  )

  // Verify _headers rules.
  const headersText = readFileSync(join(pub1, '_headers'), 'utf8')
  const blocks = parseHeaderBlocks(headersText)
  assert.ok(blocks.has('/*'), '_headers missing /* block')
  assert.ok(blocks.has('/'), '_headers missing / block')
  assert.ok(blocks.has('/index.html'), '_headers missing /index.html block')
  assert.ok(blocks.has('/assets/*'), '_headers missing /assets/* block')

  const globalHdrs = blocks.get('/*')
  assert.equal(globalHdrs.get('Strict-Transport-Security'), 'max-age=31536000')
  assert.equal(globalHdrs.get('X-Content-Type-Options'), 'nosniff')
  assert.ok(globalHdrs.get('Referrer-Policy'), 'Missing Referrer-Policy')
  assert.equal(globalHdrs.get('X-Frame-Options'), 'DENY')
  assert.equal(globalHdrs.has('Cache-Control'), false, '/* must not set Cache-Control (would join onto /assets/*)')

  const pp = globalHdrs.get('Permissions-Policy') || ''
  for (const needed of ['microphone=(self)', 'camera=(self)', 'midi=(self)', 'fullscreen=(self)', 'display-capture=()']) {
    assert.ok(pp.includes(needed), `Permissions-Policy missing ${needed}: ${pp}`)
  }

  const csp = globalHdrs.get('Content-Security-Policy') || ''
  assert.ok(csp, 'Missing enforced Content-Security-Policy header')
  for (const directive of ["default-src 'self'", "script-src 'self' 'unsafe-inline' blob:", "worker-src 'self' blob:", "style-src 'self' 'unsafe-inline'", "base-uri 'none'", "frame-ancestors 'none'"]) {
    assert.ok(csp.includes(directive), `CSP missing ${directive}: ${csp}`)
  }

  assert.equal(blocks.get('/').get('Cache-Control'), 'no-cache')
  assert.equal(blocks.get('/index.html').get('Cache-Control'), 'no-cache')
  assert.equal(blocks.get('/assets/*').get('Cache-Control'), 'public, max-age=31536000, immutable')

  // No source maps, secrets, or .env files in public/.
  const snap1 = snapshotDir(pub1)
  for (const rel of snap1.keys()) {
    assert.doesNotMatch(rel, /\.map$/i, `Source map leaked into public/: ${rel}`)
    assert.doesNotMatch(rel, /(?:^|\/)\.env/i, `.env file leaked into public/: ${rel}`)
    assert.doesNotMatch(rel, /(?:^|\/)\.dev\.vars/i, `.dev.vars file leaked into public/: ${rel}`)
    assert.doesNotMatch(rel, /\.(?:key|pem|sqlite|db)$/i, `Secret/db file leaked into public/: ${rel}`)
  }

  // 2. Determinism check: second run into a fresh temp copy gives identical output.
  const work2 = join(tmpRoot, 'run2')
  const cf2 = join(work2, 'cloudflare')
  mkdirSync(cf2, { recursive: true })
  seedEliHtml(join(work2, 'ELI.html'))
  seedAssets(join(work2, 'assets'))
  build(cf2)
  const snap2 = snapshotDir(join(cf2, 'public'))
  assert.deepEqual([...snap1.entries()], [...snap2.entries()], 'Build output is not deterministic across runs')

  // 3. Packaged fallback mode (no ../ELI.html) still validates hashed public/.
  rmSync(join(work1, 'ELI.html'))
  const packagedRes = build(cf1)
  assert.equal(packagedRes.mode, 'packaged')

  // 4. Studio UI lazy-loaded ASSETS object + eliAsset() fallback in ELI.html works cleanly.
  const workLazy = join(tmpRoot, 'lazy')
  const cfLazy = join(workLazy, 'cloudflare')
  mkdirSync(cfLazy, { recursive: true })
  seedAssets(join(workLazy, 'assets'))
  writeFileSync(
    join(workLazy, 'ELI.html'),
    "<!doctype html><meta charset=utf-8><script>// Lazy scripts under assets/. Locally assets/<name>.\nfunction eliAsset(n){let p='assets/'+String(n).replace(/^assets\\//,''),m=window.__ELI_ASSETS__;return (m&&(m[p]||m[p.slice(7)]))||p}const ASSETS={fflate:'assets/fflate.js',panels:['assets/panel0.webp','assets/panel1.webp','assets/panel2.webp','assets/panel3.webp']};</script>",
  )
  build(cfLazy)
  const lazyHtml = readFileSync(join(cfLazy, 'public', 'index.html'), 'utf8')
  const lazyRefs = lazyHtml.match(/assets\/[A-Za-z0-9_][A-Za-z0-9_./-]*[A-Za-z0-9_]/g) || []
  assert.ok(lazyRefs.length >= 11, `Expected manifest + 5 rewritten ASSETS refs, got ${lazyRefs.length}`)
  const assetsObjPart = lazyHtml.slice(lazyHtml.indexOf('const ASSETS='))
  const assetsObjRefs = assetsObjPart.match(/assets\/[A-Za-z0-9_./-]+/g) || []
  assert.equal(assetsObjRefs.length, 5)
  for (const ref of lazyRefs) {
    assert.match(ref, /^assets\/.+\.[0-9a-f]{8}\.[a-z0-9]+$/i)
    assert.ok(existsSync(join(cfLazy, 'public', ...ref.split('/'))))
  }

  // 5. Loud failures: missing asset, unsupported dynamic expression, forbidden file.
  const workBadRef = join(tmpRoot, 'bad-ref')
  const cfBadRef = join(workBadRef, 'cloudflare')
  mkdirSync(cfBadRef, { recursive: true })
  seedAssets(join(workBadRef, 'assets'))
  writeFileSync(join(workBadRef, 'ELI.html'), '<!doctype html><meta charset=utf-8><script src="assets/nope.js"></script>')
  assert.throws(() => build(cfBadRef), /Unresolved asset reference/)

  const workBadDyn = join(tmpRoot, 'bad-dyn')
  const cfBadDyn = join(workBadDyn, 'cloudflare')
  mkdirSync(cfBadDyn, { recursive: true })
  seedAssets(join(workBadDyn, 'assets'))
  writeFileSync(join(workBadDyn, 'ELI.html'), "<!doctype html><meta charset=utf-8><script>const p='assets/img'+n+'.png'</script>")
  assert.throws(() => build(cfBadDyn), /use eliAsset\(\)/)
  writeFileSync(join(workBadDyn, 'ELI.html'), "<!doctype html><meta charset=utf-8><script>const p=`assets/${n}.js`</script>")
  assert.throws(() => build(cfBadDyn), /use eliAsset\(\)/)

  const workBadFile = join(tmpRoot, 'bad-file')
  const cfBadFile = join(workBadFile, 'cloudflare')
  mkdirSync(cfBadFile, { recursive: true })
  seedEliHtml(join(workBadFile, 'ELI.html'))
  seedAssets(join(workBadFile, 'assets'))
  writeFileSync(join(workBadFile, 'assets', '.env'), 'SECRET=1\n')
  assert.throws(() => build(cfBadFile), /disallowed file/i)

  // 6. Lazy modules (plugins.js, plugins/*.json, plugins/preview/*.bin, cloud.js) + paid studio.json Worker-only isolation.
  const workPaid = join(tmpRoot, 'paid-pack')
  const cfPaid = join(workPaid, 'cloudflare')
  mkdirSync(join(workPaid, 'assets', 'plugins', 'preview'), { recursive: true })
  mkdirSync(cfPaid, { recursive: true })
  seedAssets(join(workPaid, 'assets'))
  writeFileSync(join(workPaid, 'assets', 'plugins.js'), 'export const load = () => window.eliAsset("plugins/catalog.json")\n')
  writeFileSync(join(workPaid, 'assets', 'cloud.js'), 'export const workerUrl = import.meta.url\n')
  writeFileSync(join(workPaid, 'assets', 'plugins', 'catalog.json'), JSON.stringify({ packs: ['free', 'studio'] }))
  writeFileSync(join(workPaid, 'assets', 'plugins', 'free.json'), JSON.stringify({ id: 'free', items: [1] }))
  writeFileSync(join(workPaid, 'assets', 'plugins', 'preview', 'kick.bin'), Buffer.from([0x52, 0x49, 0x46, 0x46, 0x01, 0x02]))
  const paidMarker = 'PAID_STUDIO_PACK_SENTINEL_9f2a'
  const studioJsonContent = JSON.stringify({ id: 'studio', marker: paidMarker })
  writeFileSync(join(workPaid, 'assets', 'plugins', 'studio.json'), studioJsonContent)
  writeFileSync(
    join(workPaid, 'ELI.html'),
    "<!doctype html><meta charset=utf-8><script>const p=window.eliAsset('plugins.js');const c=import('./assets/cloud.js');</script>",
  )

  const paidRes = build(cfPaid)
  assert.equal(paidRes.mode, 'built')
  assert.deepEqual(paidRes.workerCopied, ['studio-pack.json'])
  assert.ok(paidRes.manifestObj['plugins.js'].startsWith('assets/plugins.'), 'plugins.js missing from manifest')
  assert.ok(paidRes.manifestObj['plugins/catalog.json'].startsWith('assets/plugins/catalog.'), 'catalog.json missing from manifest')
  assert.ok(paidRes.manifestObj['plugins/free.json'].startsWith('assets/plugins/free.'), 'free.json missing from manifest')
  assert.ok(paidRes.manifestObj['plugins/preview/kick.bin'].startsWith('assets/plugins/preview/kick.'), 'preview .bin missing from manifest')
  assert.ok(paidRes.manifestObj['cloud.js'].startsWith('assets/cloud.'), 'cloud.js missing from manifest')
  assert.equal('plugins/studio.json' in paidRes.manifestObj, false, 'paid studio.json must not appear in __ELI_ASSETS__')

  const paidPubSnap = snapshotDir(join(cfPaid, 'public'))
  for (const rel of paidPubSnap.keys()) {
    assert.doesNotMatch(rel, /studio/i, `Paid studio pack leaked into public/: ${rel}`)
  }
  const paidHtml = readFileSync(join(cfPaid, 'public', 'index.html'), 'utf8')
  assert.equal(paidHtml.includes(paidMarker), false, 'Paid studio marker leaked into public/index.html')
  assert.ok(paidHtml.includes('<meta name=eli-cloud content=1><script>window.__ELI_ASSETS__='), 'Missing __ELI_ASSETS__ manifest injection right after eli-cloud meta')
  assert.equal(paidHtml.includes('window.eliAsset='), false, 'build.mjs must not redefine eliAsset (defined in ELI.html)')

  // Verify studio-pack.json is copied next to worker.mjs and bundled by Wrangler dry run.
  const copiedPackPath = join(cfPaid, 'studio-pack.json')
  assert.ok(existsSync(copiedPackPath), 'studio-pack.json was not copied next to worker.mjs')
  assert.equal(readFileSync(copiedPackPath, 'utf8'), studioJsonContent)

  writeFileSync(
    join(cfPaid, 'pack.mjs'),
    "import pack from './studio-pack.json' with { type: 'json' };\nexport const getPaidPack = () => pack;\n",
  )
  writeFileSync(
    join(cfPaid, 'worker.mjs'),
    "import { getPaidPack } from './pack.mjs';\nexport default { fetch(req, env) { return new URL(req.url).pathname === '/api/pack' ? Response.json(getPaidPack()) : env.ASSETS.fetch(req); } };\n",
  )
  cpSync(join(here, 'wrangler.jsonc'), join(cfPaid, 'wrangler.jsonc'))

  const wranglerBin = join(here, 'node_modules', '.bin', process.platform === 'win32' ? 'wrangler.cmd' : 'wrangler')
  if (existsSync(wranglerBin)) {
    const bundleOut = join(tmpRoot, 'worker-bundle')
    execFileSync(wranglerBin, ['deploy', '--dry-run', '--outdir', bundleOut], {
      cwd: cfPaid,
      stdio: 'pipe',
      encoding: 'utf8',
    })
    const bundledFiles = readdirSync(bundleOut)
    const workerBundle = bundledFiles.find((f) => f.endsWith('.js') || f.endsWith('.mjs'))
    assert.ok(workerBundle, `Expected bundled worker script in ${bundleOut}`)
    const workerCode = readFileSync(join(bundleOut, workerBundle), 'utf8')
    assert.ok(workerCode.includes(paidMarker), 'Paid studio-pack.json was not bundled into the Worker dry-run output')
  }

  // Referencing paid studio.json from ELI.html must fail loudly.
  writeFileSync(
    join(workPaid, 'ELI.html'),
    "<!doctype html><meta charset=utf-8><script>fetch('assets/plugins/studio.json')</script>",
  )
  assert.throws(() => build(cfPaid), /Unresolved asset reference/)

  // 7. domain.mjs JSONC comment/trailing-comma parsing & apex-only assertion.
  const sampleJsonc = `{
    // single-line comment with "quotes"
    "name": "eli-v53-studio",
    /* multi-line comment
       with https://example.com and * stars */
    "url": "https://example.com/*keep*/",
    "route": "legacy.example.com/*",
    "assets": { "directory": "./public", },
  }`
  const parsed = parseJsonc(sampleJsonc)
  assert.equal(parsed.url, 'https://example.com/*keep*/')
  const domainCfg = buildDomainConfig(parsed)
  assertApexOnly(domainCfg)
  assert.deepEqual(domainCfg.routes, [{ pattern: 'eliworkstation.com', custom_domain: true }])
  assert.equal('route' in domainCfg, false)

  console.log('Build, headers, determinism, failure-mode and domain config tests passed')
} finally {
  rmSync(tmpRoot, { recursive: true, force: true })
}
