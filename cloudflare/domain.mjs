import {readFileSync,writeFileSync} from 'node:fs'
const cfg=JSON.parse(readFileSync('wrangler.jsonc'))
cfg.routes=[{pattern:'eliworkstation.com',custom_domain:true}]
writeFileSync('wrangler.domain.jsonc',JSON.stringify(cfg,null,2))
