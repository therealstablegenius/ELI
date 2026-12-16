// Generates wrangler.domain.jsonc targeting only the apex eliworkstation.com custom domain.
// Pass --check to validate the generated config and run a Wrangler dry run.
import { execFileSync } from 'node:child_process'
import { existsSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from './build.mjs'

export const APEX_DOMAIN = 'eliworkstation.com'

export function stripJsonc(text) {
  let out = ''
  let i = 0
  let inString = false

  while (i < text.length) {
    const ch = text[i]
    const next = text[i + 1]

    if (inString) {
      out += ch
      if (ch === '\\' && i + 1 < text.length) {
        out += next
        i += 2
        continue
      }
      if (ch === '"') inString = false
      i += 1
      continue
    }

    if (ch === '"') {
      inString = true
      out += ch
      i += 1
      continue
    }

    if (ch === '/' && next === '/') {
      i += 2
      while (i < text.length && text[i] !== '\n' && text[i] !== '\r') i += 1
      continue
    }

    if (ch === '/' && next === '*') {
      i += 2
      while (i < text.length && !(text[i] === '*' && text[i + 1] === '/')) {
        if (text[i] === '\n') out += '\n'
        i += 1
      }
      if (i >= text.length) throw new Error('Unterminated block comment in JSONC')
      i += 2
      continue
    }

    out += ch
    i += 1
  }

  // Strip trailing commas before ] or } outside strings.
  let cleaned = ''
  i = 0
  inString = false
  while (i < out.length) {
    const ch = out[i]
    if (inString) {
      cleaned += ch
      if (ch === '\\' && i + 1 < out.length) {
        cleaned += out[i + 1]
        i += 2
        continue
      }
      if (ch === '"') inString = false
      i += 1
      continue
    }
    if (ch === '"') {
      inString = true
      cleaned += ch
      i += 1
      continue
    }
    if (ch === ',') {
      let j = i + 1
      while (j < out.length && /\s/.test(out[j])) j += 1
      if (out[j] === '}' || out[j] === ']') {
        i += 1
        continue
      }
    }
    cleaned += ch
    i += 1
  }

  return cleaned
}

export function parseJsonc(text) {
  const parsed = JSON.parse(stripJsonc(text))
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error('wrangler.jsonc must parse to a JSON object')
  }
  return parsed
}

export function buildDomainConfig(baseConfig) {
  const cfg = structuredClone(baseConfig)
  delete cfg.route
  cfg.routes = [{ pattern: APEX_DOMAIN, custom_domain: true }]
  return cfg
}

export function assertApexOnly(cfg) {
  if ('route' in cfg) {
    throw new Error('wrangler.domain.jsonc must not define a legacy route field')
  }
  if (!Array.isArray(cfg.routes) || cfg.routes.length !== 1) {
    throw new Error(`Expected exactly 1 route in wrangler.domain.jsonc, found ${cfg.routes?.length ?? 0}`)
  }
  const [route] = cfg.routes
  if (!route || route.pattern !== APEX_DOMAIN || route.custom_domain !== true) {
    throw new Error(`wrangler.domain.jsonc must target only apex ${APEX_DOMAIN} as custom_domain: true`)
  }
  const extraKeys = Object.keys(route).filter((k) => k !== 'pattern' && k !== 'custom_domain')
  if (extraKeys.length > 0) {
    throw new Error(`Unexpected keys in custom domain route: ${extraKeys.join(', ')}`)
  }
}

export function writeDomainConfig(baseDir) {
  const srcPath = join(baseDir, 'wrangler.jsonc')
  const outPath = join(baseDir, 'wrangler.domain.jsonc')
  const baseCfg = parseJsonc(readFileSync(srcPath, 'utf8'))
  const domainCfg = buildDomainConfig(baseCfg)
  assertApexOnly(domainCfg)
  writeFileSync(outPath, JSON.stringify(domainCfg, null, 2) + '\n')
  return { outPath, domainCfg }
}

export function checkDomainConfig(baseDir) {
  const outPath = join(baseDir, 'wrangler.domain.jsonc')
  const existed = existsSync(outPath)
  const previous = existed ? readFileSync(outPath, 'utf8') : null

  try {
    if (!existsSync(join(baseDir, 'public', 'index.html'))) {
      build(baseDir)
    }
    const { domainCfg } = writeDomainConfig(baseDir)
    const reread = parseJsonc(readFileSync(outPath, 'utf8'))
    assertApexOnly(reread)

    const wranglerBin = join(
      baseDir,
      'node_modules',
      '.bin',
      process.platform === 'win32' ? 'wrangler.cmd' : 'wrangler',
    )
    if (!existsSync(wranglerBin)) {
      throw new Error(`Local wrangler binary not found at ${wranglerBin}. Run npm ci first.`)
    }

    execFileSync(wranglerBin, ['deploy', '--config', 'wrangler.domain.jsonc', '--dry-run'], {
      cwd: baseDir,
      stdio: 'pipe',
      encoding: 'utf8',
    })

    console.log(`Verified wrangler.domain.jsonc dry-run (apex custom domain: ${domainCfg.routes[0].pattern})`)
  } finally {
    if (existed && previous !== null) {
      writeFileSync(outPath, previous)
    } else if (!existed && existsSync(outPath)) {
      rmSync(outPath, { force: true })
    }
  }
}

const isMain = process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)
if (isMain) {
  const here = dirname(fileURLToPath(import.meta.url))
  if (process.argv.includes('--check')) {
    checkDomainConfig(here)
  } else {
    const { outPath } = writeDomainConfig(here)
    console.log(`Wrote ${outPath}`)
  }
}
