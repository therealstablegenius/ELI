// Pure-Node packager producing dist/ELI-Cloudflare.zip and dist/ELI-Full-Source.zip
// with SHA-256 MANIFEST.txt files. Requires no external zip binary or npm packages.
import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { existsSync, mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs'
import { dirname, join, posix, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { deflateRawSync } from 'node:zlib'
import { build, WORKER_ONLY_ASSETS } from './build.mjs'

const CRC_TABLE = new Uint32Array(256)
for (let i = 0; i < 256; i++) {
  let c = i
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
  CRC_TABLE[i] = c >>> 0
}

function crc32(buf) {
  let c = 0xffffffff
  for (let i = 0; i < buf.length; i++) c = CRC_TABLE[(c ^ buf[i]) & 0xff] ^ (c >>> 8)
  return (c ^ 0xffffffff) >>> 0
}

// Deterministic DOS timestamp: 2026-01-01 00:00:00
const DOS_TIME = 0x0000
const DOS_DATE = ((2026 - 1980) << 9) | (1 << 5) | 1

export function createZipBuffer(entries) {
  const sorted = [...entries].sort((a, b) => a.name.localeCompare(b.name))
  const localParts = []
  const centralParts = []
  let offset = 0

  for (const entry of sorted) {
    const nameBuf = Buffer.from(entry.name, 'utf8')
    const data = entry.data
    const crc = crc32(data)
    const deflated = deflateRawSync(data, { level: 9 })
    const useDeflate = deflated.length < data.length
    const method = useDeflate ? 8 : 0
    const body = useDeflate ? deflated : data
    const unixMode = (entry.mode ?? 0o644) & 0o777
    const extAttrs = ((0o100000 | unixMode) << 16) >>> 0

    const local = Buffer.alloc(30)
    local.writeUInt32LE(0x04034b50, 0) // Local file header signature
    local.writeUInt16LE(20, 4) // Version needed to extract (2.0)
    local.writeUInt16LE(0x0800, 6) // General purpose bit flag (UTF-8)
    local.writeUInt16LE(method, 8)
    local.writeUInt16LE(DOS_TIME, 10)
    local.writeUInt16LE(DOS_DATE, 12)
    local.writeUInt32LE(crc, 14)
    local.writeUInt32LE(body.length, 18)
    local.writeUInt32LE(data.length, 22)
    local.writeUInt16LE(nameBuf.length, 26)
    local.writeUInt16LE(0, 28) // Extra field length

    localParts.push(local, nameBuf, body)

    const central = Buffer.alloc(46)
    central.writeUInt32LE(0x02014b50, 0) // Central file header signature
    central.writeUInt16LE((3 << 8) | 20, 4) // Version made by: Unix, 2.0
    central.writeUInt16LE(20, 6) // Version needed to extract
    central.writeUInt16LE(0x0800, 8) // UTF-8 flag
    central.writeUInt16LE(method, 10)
    central.writeUInt16LE(DOS_TIME, 12)
    central.writeUInt16LE(DOS_DATE, 14)
    central.writeUInt32LE(crc, 16)
    central.writeUInt32LE(body.length, 20)
    central.writeUInt32LE(data.length, 24)
    central.writeUInt16LE(nameBuf.length, 28)
    central.writeUInt16LE(0, 30) // Extra field length
    central.writeUInt16LE(0, 32) // File comment length
    central.writeUInt16LE(0, 34) // Disk number start
    central.writeUInt16LE(0, 36) // Internal file attributes
    central.writeUInt32LE(extAttrs, 38) // External file attributes
    central.writeUInt32LE(offset, 42) // Relative offset of local header

    centralParts.push(central, nameBuf)
    offset += local.length + nameBuf.length + body.length
  }

  const centralDirSize = centralParts.reduce((sum, b) => sum + b.length, 0)
  const eocd = Buffer.alloc(22)
  eocd.writeUInt32LE(0x06054b50, 0) // End of central dir signature
  eocd.writeUInt16LE(0, 4) // Number of this disk
  eocd.writeUInt16LE(0, 6) // Disk where central directory starts
  eocd.writeUInt16LE(sorted.length, 8) // Entries on this disk
  eocd.writeUInt16LE(sorted.length, 10) // Total entries
  eocd.writeUInt32LE(centralDirSize, 12)
  eocd.writeUInt32LE(offset, 16)
  eocd.writeUInt16LE(0, 20) // Comment length

  return Buffer.concat([...localParts, ...centralParts, eocd])
}

function sha256(buf) {
  return createHash('sha256').update(buf).digest('hex')
}

function walkFiles(dir, prefix = '') {
  const out = []
  const items = readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))
  for (const item of items) {
    const full = join(dir, item.name)
    const rel = prefix ? posix.join(prefix, item.name) : item.name
    if (item.isDirectory()) {
      out.push(...walkFiles(full, rel))
    } else if (item.isFile()) {
      const st = statSync(full)
      out.push({ name: rel, data: readFileSync(full), mode: st.mode })
    }
  }
  return out
}

function gitLsFiles(repoRoot, pathspec = []) {
  const raw = execFileSync('git', ['ls-files', '-z', '--', ...pathspec], {
    cwd: repoRoot,
    encoding: 'utf8',
  })
  return raw.split('\0').filter(Boolean).sort()
}

function gitCommit(repoRoot) {
  return execFileSync('git', ['rev-parse', 'HEAD'], {
    cwd: repoRoot,
    encoding: 'utf8',
  }).trim()
}

function buildManifest(archiveName, commit, entries) {
  const sorted = [...entries].sort((a, b) => a.name.localeCompare(b.name))
  const lines = [
    '# ELI Release Manifest',
    `archive: ${archiveName}`,
    `commit: ${commit}`,
    `files: ${sorted.length}`,
    '',
    ...sorted.map((e) => `${sha256(e.data)}  ${e.name}`),
    '',
  ]
  return Buffer.from(lines.join('\n'), 'utf8')
}

export function packageReleases(baseDir) {
  const repoRoot = resolve(baseDir, '..')
  const distDir = join(repoRoot, 'dist')
  mkdirSync(distDir, { recursive: true })

  // Ensure cloudflare/public/ is freshly built with content-hashed assets and _headers.
  build(baseDir)

  const commit = gitCommit(repoRoot)

  // 1. dist/ELI-Cloudflare.zip (cloudflare/ tracked files + built public/, no node_modules/.wrangler)
  const cfTracked = gitLsFiles(repoRoot, ['cloudflare'])
  const cfEntries = []
  const excludedCfRe = /^(?:node_modules\/|\.wrangler\/|public\/|wrangler\.domain\.jsonc$|\.env|\.dev\.vars)/
  for (const repoRel of cfTracked) {
    const rel = repoRel.slice('cloudflare/'.length)
    if (!rel || excludedCfRe.test(rel)) continue
    const full = join(repoRoot, ...repoRel.split('/'))
    const st = statSync(full)
    cfEntries.push({ name: rel, data: readFileSync(full), mode: st.mode })
  }
  const publicEntries = walkFiles(join(baseDir, 'public'), 'public')
  const workerOnlyEntries = []
  for (const destName of WORKER_ONLY_ASSETS.values()) {
    const full = join(baseDir, destName)
    if (existsSync(full)) {
      const st = statSync(full)
      workerOnlyEntries.push({ name: destName, data: readFileSync(full), mode: st.mode })
    }
  }
  const allCfEntries = [...cfEntries, ...workerOnlyEntries, ...publicEntries]
  allCfEntries.push({
    name: 'MANIFEST.txt',
    data: buildManifest('ELI-Cloudflare.zip', commit, allCfEntries),
    mode: 0o644,
  })
  const cfZipPath = join(distDir, 'ELI-Cloudflare.zip')
  writeFileSync(cfZipPath, createZipBuffer(allCfEntries))

  // 2. dist/ELI-Full-Source.zip (tracked files only, from git ls-files)
  const trackedAll = gitLsFiles(repoRoot)
  const srcEntries = trackedAll.map((repoRel) => {
    const full = join(repoRoot, ...repoRel.split('/'))
    const st = statSync(full)
    return { name: repoRel, data: readFileSync(full), mode: st.mode }
  })
  srcEntries.push({
    name: 'MANIFEST.txt',
    data: buildManifest('ELI-Full-Source.zip', commit, srcEntries),
    mode: 0o644,
  })
  const srcZipPath = join(distDir, 'ELI-Full-Source.zip')
  writeFileSync(srcZipPath, createZipBuffer(srcEntries))

  console.log(`Packaged ${cfZipPath} (${allCfEntries.length} files)`)
  console.log(`Packaged ${srcZipPath} (${srcEntries.length} files)`)
  return { cfZipPath, srcZipPath, commit }
}

const isMain = process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)
if (isMain) {
  packageReleases(dirname(fileURLToPath(import.meta.url)))
}
