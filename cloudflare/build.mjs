// Builds public/ from ../ELI.html and ../assets. Runs automatically before check, preview and deploy.
import {cpSync,mkdirSync,readFileSync,writeFileSync,existsSync,rmSync} from 'node:fs'
import {dirname,join} from 'node:path'
import {fileURLToPath} from 'node:url'
const here=dirname(fileURLToPath(import.meta.url)),src=join(here,'..','ELI.html'),out=join(here,'public')
if(existsSync(src)){
 const html=readFileSync(src,'utf8'),tag='<meta charset=utf-8>'
 if(!html.includes(tag))throw Error('ELI.html is missing '+tag+'; the cloud marker cannot be added.')
 rmSync(out,{recursive:true,force:true})
 mkdirSync(out,{recursive:true})
 cpSync(join(here,'..','assets'),join(out,'assets'),{recursive:true})
 writeFileSync(join(out,'index.html'),html.replace(tag,tag+'<meta name=eli-cloud content=1>'))
 console.log('Built public/ from ELI.html')
}else if(existsSync(join(out,'index.html'))){
 console.log('Using packaged public/')
}else{
 console.error('No ELI.html next to this folder and no public/index.html. Run from a full checkout or the complete ZIP.')
 process.exit(1)
}
