import {existsSync, readFileSync, writeFileSync} from 'node:fs'

// Invoked after the regular setup dry run and Cloudflare account check.
export async function setupCloud({ask, exec, SetupError}) {
  const output = 'wrangler.cloud.jsonc'
  if (existsSync(output)) throw new SetupError('Review or move ' + output + ' before regenerating it.')
  const domain = existsSync('wrangler.domain.jsonc') &&
    await ask('Include the custom domain from wrangler.domain.jsonc? Type DOMAIN or Enter for workers.dev: ') === 'DOMAIN'
  const cfg = JSON.parse(readFileSync(domain ? 'wrangler.domain.jsonc' : 'wrangler.jsonc', 'utf8'))
  const name = await ask('Private R2 bucket for this Worker [eli-v53-studio-projects]: ') || 'eli-v53-studio-projects'
  if (!/^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/.test(name)) throw new SetupError('Invalid R2 bucket name.')
  if (cfg.r2_buckets?.some(b => b.binding === 'PROJECTS')) throw new SetupError('PROJECTS already configured.')
  const answer = await ask('R2 storage and requests can cost money. Type CREATE to create ' + name +
    ', REUSE for an existing private ELI bucket, or Enter to cancel: ')
  if (answer === 'CREATE') exec(['r2','bucket','create',name])
  else if (answer === 'REUSE') exec(['r2','bucket','info',name])
  else return console.log('No changes made.')
  cfg.r2_buckets = [...(cfg.r2_buckets || []), {binding:'PROJECTS', bucket_name:name}]
  writeFileSync(output, JSON.stringify(cfg,null,2) + '\n', {flag:'wx'})
  exec(['deploy','--dry-run','--config',output])
  console.log('Not deployed. Review ' + output + ' and use npx wrangler deploy --config ' + output + ' for future releases.')
}
