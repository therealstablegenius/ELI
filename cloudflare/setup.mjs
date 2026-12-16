import {spawnSync} from 'node:child_process'
import {createInterface} from 'node:readline/promises'
import {stdin,stdout} from 'node:process'
import {existsSync} from 'node:fs'
const exec=(args,optional=false)=>{
 const r=spawnSync(process.execPath,['node_modules/wrangler/bin/wrangler.js',...args],{stdio:'inherit'})
 if(r.status!==0&&!optional)process.exit(r.status||1)
 return r.status===0
}
if(!existsSync('public/index.html'))throw Error('Extract the entire Cloudflare package first.')
exec(['deploy','--dry-run'])
if(!process.env.CLOUDFLARE_API_TOKEN)exec(['login'])
exec(['whoami'])
const billing=process.argv[2]==='billing'
const ui=createInterface({input:stdin,output:stdout})
const reply=await ui.question(billing?'Connect Stripe to the deployed Worker? Type CONNECT to proceed. ':'Publish or update eli-v53-studio on the account above? Type DEPLOY to proceed. ')
ui.close()
if(billing&&reply==='CONNECT'){
 exec(['secret','put','ELI_STRIPE_PRICE'])
 exec(['secret','put','ELI_STRIPE_KEY'])
}else if(!billing&&reply==='DEPLOY')exec(['deploy'])
else console.log('No changes made.')
