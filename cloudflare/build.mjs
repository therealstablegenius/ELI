import {cpSync,mkdirSync,readFileSync,writeFileSync,existsSync,rmSync} from 'node:fs'
import {dirname} from 'node:path'
import {fileURLToPath} from 'node:url'
process.chdir(dirname(fileURLToPath(import.meta.url)))
const text=file=>readFileSync(file,'utf8')
if(existsSync('../ELI.html')){
  const source=text('../ELI.html')
  if(!source.includes('<meta charset=utf-8>') || !source.includes('<main>'))throw Error('Missing ELI.html studio markers.')
  rmSync('public',{recursive:true,force:true})
  mkdirSync('public',{recursive:true})
  cpSync('../assets','public/assets',{recursive:true})
  const head='<meta charset=utf-8><meta name=eli-saas content=1><meta name="theme-color" content="#100f0d">'+
    '<meta name=description content="Make beats, record vocals and edit video with ELI V53. Start free in your browser.">'+
    '<meta property="og:title" content="ELI V53 Workstation | Howard Rice Media">'+
    '<meta property="og:description" content="A beat studio, vocal booth and video editor in your browser.">'+
    '<meta property="og:type" content="website"><meta property="og:image" content="https://eliworkstation.com/assets/eli-cover.webp">'+
    '<meta property="og:image:width" content="1344"><meta property="og:image:height" content="756">'+
    '<meta name="twitter:card" content="summary_large_image"><link rel=icon href="/eli.svg">'+
    '<link rel=preload href="/assets/eli-cover.webp" as=image fetchpriority=high>'
  const studio=source.replace('<meta charset=utf-8>',head)
    .replace('<main>',()=>'<link rel=stylesheet href="/studio.css"><body>'+text('sleeve.html')+'<main hidden>')
    .replace('</header>','<button id=cloudBtn>Cloud</button><button id=coverBtn>Home</button></header>')
    .replace('</html>','<script src="/workspace.js"></script></body></html>')
  writeFileSync('public/index.html',studio)
  console.log('Built public/ from ELI.html and assets')
} else if(existsSync('public/index.html') && existsSync('public/assets/eli-cover.webp')){
  console.log('Using packaged public/')
} else throw Error('Use the complete ZIP or the source checkout with ELI.html.')
for(const f of ['studio.css','workspace.js','eli.svg'])cpSync(f,'public/'+f)
