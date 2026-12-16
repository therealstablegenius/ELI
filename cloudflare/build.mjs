import {cpSync,mkdirSync,readFileSync,writeFileSync,existsSync} from 'node:fs'
if(existsSync('../ELI.html')){
 mkdirSync('public',{recursive:true})
 cpSync('../assets','public/assets',{recursive:true})
 writeFileSync('public/index.html',readFileSync('../ELI.html','utf8').replace('<meta charset=utf-8>','<meta charset=utf-8><meta name=eli-cloud content=1>'))
}
