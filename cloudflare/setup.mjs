import {spawnSync} from 'node:child_process'
import {createInterface} from 'node:readline/promises'
import {stdin,stdout} from 'node:process'
import {existsSync} from 'node:fs'
const exec=args=>{
  const r=spawnSync(process.execPath,['node_modules/wrangler/bin/wrangler.js',...args],{stdio:'inherit'})
  if(r.status!==0)process.exit(r.status||1)
}
if(!existsSync('public/index.html'))throw Error('Extract the complete ELI package and run node build.mjs.')
const choice=process.argv[2]||'deploy'
const tasks={
  deploy:['DEPLOY','Publish eli-v53-studio, provision or reuse D1 and R2, and apply its database migration'],
  access:['ACCESS','Set the team slug and application audience for your Cloudflare Access policy on /account'],
  billing:['CONNECT','Connect Stripe to this Worker using a recurring price and matching secret key']
}
if(!Object.hasOwn(tasks,choice))throw Error('Choose deploy, access or billing.')
exec(['deploy','--dry-run'])
if(!process.env.CLOUDFLARE_API_TOKEN)exec(['login'])
exec(['whoami'])
const [word,description]=tasks[choice]
const ui=createInterface({input:stdin,output:stdout})
const reply=await ui.question(description+' on the account above? Type '+word+' to continue. ')
ui.close()
if(reply!==word){console.log('No changes made.');process.exit(0)}
if(choice==='deploy'){
  exec(['deploy'])
  exec(['d1','migrations','apply','DB','--remote'])
  console.log('Test guest mode. Follow START-HERE.md to enable sign-in on the production domain.')
}else{
  const secrets=choice==='access'?['ELI_ACCESS_TEAM','ELI_ACCESS_AUD']:['ELI_STRIPE_PRICE','ELI_STRIPE_KEY']
  for(const key of secrets)exec(['secret','put',key])
}
