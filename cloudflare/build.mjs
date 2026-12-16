// Builds public/ from ../ELI.html and ../assets with content-hashed assets,
// window.__ELI_ASSETS__ / window.eliAsset manifest injection, and _headers.
// Paid assets/plugins/studio.json is excluded from public/ and copied to ./studio-pack.json
// next to worker.mjs for entitled Worker responses.
import { createHash } from 'node:crypto'
import { existsSync, mkdirSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { dirname, extname, join, posix, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const HASHED_ASSET_RE = /^assets\/.+\.[0-9a-f]{8}(?:\.[^./]+)?$/
const ASSET_REF_RE = /assets\/[A-Za-z0-9_][A-Za-z0-9_./-]*[A-Za-z0-9_]/g
const DYNAMIC_ASSET_RE = /assets\/(?:[^"'`\s)]+['"]\s*\+|[^"'`\s)]*\$\{)/
const LEGACY_SKIN_RE = /'url\("assets\/panel'\s*\+\s*([A-Za-z_$][\w$]*)\s*\+\s*'\.webp"\)'/g
const ALLOWED_ASSET_EXTS = new Set(['.js', '.mjs', '.css', '.json', '.bin', '.webp', '.png', '.jpg', '.jpeg', '.svg', '.avif', '.woff2', '.txt'])
const FORBIDDEN_FILE_RE = /(?:^|\/)(?:\.[^/]+|.*\.map|.*\.sqlite.*|.*\.db(?:-wal|-shm|-journal)?|.*\.pem|.*\.key|studio(?:-pack)?\.json)$/i

// Paid/private assets that must never be exposed in public/ but are copied next to worker.mjs.
export const WORKER_ONLY_ASSETS = new Map([
  ['plugins/studio.json', 'studio-pack.json'],
])

export function buildHeaders() {
  return [
    '# Cloudflare Workers static assets response headers',
    '# Docs: https://developers.cloudflare.com/workers/static-assets/headers/',
    '',
    '/*',
    '  Strict-Transport-Security: max-age=31536000',
    '  X-Content-Type-Options: nosniff',
    '  Referrer-Policy: strict-origin-when-cross-origin',
    '  X-Frame-Options: DENY',
    '  Permissions-Policy: microphone=(self), camera=(self), midi=(self), fullscreen=(self), display-capture=(), geolocation=(), payment=(), usb=()',
    "  Content-Security-Policy: default-src 'self'; script-src 'self' 'unsafe-inline' blob:; worker-src 'self' blob:; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob: data:; connect-src 'self' blob: data: https://*.amazonaws.com; font-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
    '',
    '/',
    '  Cache-Control: no-cache',
    '',
    '/index.html',
    '  Cache-Control: no-cache',
    '',
    '/video.html',
    '  Cache-Control: no-cache',
    '',
    '/assets/*',
    '  Cache-Control: public, max-age=31536000, immutable',
    '',
  ].join('\n')
}

function walkSorted(dir, relPrefix = '') {
  const results = []
  const entries = readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))
  for (const entry of entries) {
    const full = join(dir, entry.name)
    const rel = relPrefix ? posix.join(relPrefix, entry.name) : entry.name
    if (entry.isDirectory()) {
      results.push(...walkSorted(full, rel))
    } else if (entry.isFile()) {
      results.push({ full, rel })
    }
  }
  return results
}

function hashRelPath(rel, buf) {
  const hash = createHash('sha256').update(buf).digest('hex').slice(0, 8)
  const dir = posix.dirname(rel)
  const base = posix.basename(rel)
  const ext = extname(base)
  const stem = ext ? base.slice(0, -ext.length) : base
  const hashedBase = ext ? `${stem}.${hash}${ext}` : `${base}.${hash}`
  return dir === '.' ? hashedBase : posix.join(dir, hashedBase)
}

function buildAssetManifestScript(manifestObj) {
  const json = JSON.stringify(manifestObj).replace(/</g, '\\u003c')
  return `<script>window.__ELI_ASSETS__=${json};</script>`
}

export function validatePublic(outDir) {
  const indexPath = join(outDir, 'index.html')
  const headersPath = join(outDir, '_headers')
  if (!existsSync(indexPath)) throw new Error(`Missing built HTML: ${indexPath}`)
  if (!existsSync(headersPath)) throw new Error(`Missing static headers file: ${headersPath}`)

  const html = readFileSync(indexPath, 'utf8')
  if (!html.includes('<meta name=eli-cloud content=1>')) {
    throw new Error('public/index.html is missing the eli-cloud meta tag.')
  }
  if (!html.includes('window.__ELI_ASSETS__=')) {
    throw new Error('public/index.html is missing the window.__ELI_ASSETS__ manifest.')
  }
  const dynMatch = html.match(DYNAMIC_ASSET_RE)
  if (dynMatch) {
    throw new Error(`public/index.html still contains an unrewritten dynamic assets/ expression (${dynMatch[0]}); use eliAsset() instead.`)
  }

  const refs = html.match(ASSET_REF_RE) || []
  if (refs.length === 0) {
    throw new Error('public/index.html contains no rewritten assets/ references.')
  }
  for (const ref of refs) {
    if (!HASHED_ASSET_RE.test(ref)) {
      throw new Error(`Un-hashed asset reference remains in public/index.html: ${ref}`)
    }
    const target = join(outDir, ...ref.split('/'))
    if (!existsSync(target) || !statSync(target).isFile()) {
      throw new Error(`Asset referenced in public/index.html does not exist: ${ref}`)
    }
  }

  const videoPath = join(outDir, 'video.html')
  if (existsSync(videoPath)) {
    const video = readFileSync(videoPath, 'utf8')
    if (/https?:\/\/fonts\.(googleapis|gstatic)\.com/.test(video)) {
      throw new Error('public/video.html loads third-party fonts; serve them from assets/fonts.')
    }
    for (const ref of video.match(ASSET_REF_RE) || []) {
      const target = join(outDir, ...ref.split('/'))
      if (!HASHED_ASSET_RE.test(ref) || !existsSync(target) || !statSync(target).isFile()) {
        throw new Error(`Asset referenced in public/video.html is missing or un-hashed: ${ref}`)
      }
    }
  }

  const allPublicFiles = walkSorted(outDir)
  for (const { rel } of allPublicFiles) {
    if (FORBIDDEN_FILE_RE.test(rel)) {
      throw new Error(`Forbidden file found in public/: ${rel}`)
    }
    if (/studio(?:-pack)?(?:\.[0-9a-f]{8})?\.json$/i.test(rel)) {
      throw new Error(`Paid studio pack leaked into public/: ${rel}`)
    }
  }
}

export function build(baseDir) {
  const src = join(baseDir, '..', 'ELI.html')
  const assetsSrc = join(baseDir, '..', 'assets')
  const out = join(baseDir, 'public')

  if (existsSync(src)) {
    const rawHtml = readFileSync(src, 'utf8')
    const tag = '<meta charset=utf-8>'
    if (!rawHtml.includes(tag)) {
      throw new Error('ELI.html is missing ' + tag + '; the cloud marker cannot be added.')
    }
    if (!existsSync(assetsSrc)) {
      throw new Error('Missing assets directory: ' + assetsSrc)
    }

    const sourceAssets = walkSorted(assetsSrc)
    if (sourceAssets.length === 0) {
      throw new Error('No files found in assets directory: ' + assetsSrc)
    }

    const assetMap = new Map()
    const manifestObj = {}
    const emittedSet = new Set()
    const writes = []
    const workerCopied = []

    for (const { full, rel } of sourceAssets) {
      // Paid/private Worker-only assets go next to worker.mjs, never into public/.
      if (WORKER_ONLY_ASSETS.has(rel)) {
        const destName = WORKER_ONLY_ASSETS.get(rel)
        const destPath = join(baseDir, destName)
        writeFileSync(destPath, readFileSync(full))
        workerCopied.push(destName)
        continue
      }

      const ext = extname(rel).toLowerCase()
      if (FORBIDDEN_FILE_RE.test(rel) || !ALLOWED_ASSET_EXTS.has(ext)) {
        throw new Error(`Refusing to copy disallowed file from assets/: ${rel}`)
      }
      const buf = readFileSync(full)
      const hashedRel = hashRelPath(rel, buf)
      const origUrl = `assets/${rel}`
      const hashedUrl = `assets/${hashedRel}`
      assetMap.set(origUrl, hashedUrl)
      manifestObj[rel] = hashedUrl
      emittedSet.add(hashedUrl)
      writes.push({ hashedRel, buf })
    }

    let html = rawHtml
    if (rawHtml.includes('<main>') && assetMap.has('assets/launcher.js')) {
      const sleeve = readFileSync(join(baseDir,'sleeve.html'),'utf8')
      html = html.replace('<main>',
        '<link rel="stylesheet" href="assets/landing.css"><link rel="icon" href="assets/eli.svg">'+
        '<meta name="description" content="Play 16 pads, sample, sequence, record vocals and cut video in ELI V53 Studio.">'+
        '<meta property="og:title" content="ELI V53 Studio • Howard Rice Media">'+
        '<meta property="og:image" content="https://eliworkstation.com/assets/eli-cover.webp">'+
        '<body>'+sleeve+'<main hidden>')
        .replace('</header>', '<button id="coverBtn">Home</button></header>')
        .replace('</html>', '<script src="assets/launcher.js"></script></body></html>')
    }
    let rewrittenCount = 0

    // Support legacy dynamic panel skin pattern prior to static ASSETS map migration.
    html = html.replace(LEGACY_SKIN_RE, (_match, varName) => {
      const panels = [0, 1, 2, 3].map((n) => {
        const key = `assets/panel${n}.webp`
        const hashed = assetMap.get(key)
        if (!hashed) throw new Error(`Missing panel asset referenced by skin(): ${key}`)
        return `'${hashed}'`
      })
      rewrittenCount += panels.length
      return `'url("'+[${panels.join(',')}][${varName}]+'")'`
    })

    const dynMatch = html.match(DYNAMIC_ASSET_RE)
    if (dynMatch) {
      throw new Error(`ELI.html contains an unsupported dynamic assets/ expression (${dynMatch[0]}) that cannot be hashed; use eliAsset() instead.`)
    }

    html = html.replace(ASSET_REF_RE, (match) => {
      if (emittedSet.has(match)) return match
      const hashed = assetMap.get(match)
      if (!hashed) {
        throw new Error(`Unresolved asset reference in ELI.html: ${match}`)
      }
      rewrittenCount += 1
      return hashed
    })

    const usesHelper = html.includes('eliAsset(') || html.includes('__ELI_ASSETS__')
    if (rewrittenCount === 0 && !usesHelper) {
      throw new Error('No assets/ references were found or rewritten in ELI.html.')
    }

    const cloudMeta = '<meta name=eli-cloud content=1>'
    const manifestScript = buildAssetManifestScript(manifestObj)
    html = html.replace(tag, tag + cloudMeta + manifestScript)

    rmSync(out, { recursive: true, force: true })
    mkdirSync(join(out, 'assets'), { recursive: true })

    for (const { hashedRel, buf } of writes) {
      const dest = join(out, 'assets', ...hashedRel.split('/'))
      mkdirSync(dirname(dest), { recursive: true })
      writeFileSync(dest, buf)
    }

    writeFileSync(join(out, 'index.html'), html)
    const videoSrc = join(baseDir, '..', 'video.html')
    if (existsSync(videoSrc)) {
      // The Video Console uses the same content-hashed assets (its self-hosted font).
      const video = readFileSync(videoSrc, 'utf8').replace(ASSET_REF_RE, (match) => {
        const hashed = assetMap.get(match)
        if (!hashed) throw new Error(`Unresolved asset reference in video.html: ${match}`)
        return hashed
      })
      writeFileSync(join(out, 'video.html'), video)
    }
    writeFileSync(join(out, '_headers'), buildHeaders())

    validatePublic(out)
    const workerNote = workerCopied.length ? `, Worker-only: ${workerCopied.join(', ')}` : ''
    console.log(`Built public/ from ELI.html (${writes.length} hashed assets${workerNote})`)
    return { mode: 'built', assetMap, manifestObj, workerCopied, out }
  }

  if (existsSync(join(out, 'index.html'))) {
    validatePublic(out)
    console.log('Using packaged public/')
    return { mode: 'packaged', out }
  }

  console.error('No ELI.html next to this folder and no public/index.html. Run from a full checkout or the complete ZIP.')
  process.exit(1)
}

const isMain = process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)
if (isMain) {
  build(dirname(fileURLToPath(import.meta.url)))
}
