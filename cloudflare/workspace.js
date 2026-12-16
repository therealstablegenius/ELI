// Hosted ELI only. Cloud writes are always initiated explicitly.
;(() => {
  const el=id=>document.getElementById(id)
  const home=el('sleeve'), desk=document.querySelector('main'), dialog=el('locker')
  const view=el('bodyContent'), title=el('lockerTitle'), status=el('notice'), who=el('who')
  let account, active=null, busy=false, inStudio=false, screen='projects', seq=0
  const note=message=>{ status.textContent=message }
  const info=(tag,value,cls='')=>{const n=document.createElement(tag);n.className=cls;n.textContent=value;return n}
  const block=cls=>info('div','',cls)
  const button=(label,fn,cls='outline')=>{
    const b=info('button',label,cls)
    b.onclick=()=>{if(!busy)fn()}
    return b
  }
  function anchor(label,url,cls='outline'){
    const a=info('a',label,cls)
    a.href=url;a.target='_top'
    a.onclick=e=>{if(busy || inStudio && !confirm('Leaving ELI reloads the studio. Have you saved your work?'))e.preventDefault()}
    return a
  }
  const signIn=()=>anchor('Sign in with '+account.provider,account.login,'honey')
  function showDesk(tab) {
    dialog.close()
    home.hidden=true;desk.hidden=false;inStudio=true
    if(tab!==undefined)switchTo(tab)
    else {init();render()}
    window.scrollTo(0,0)
  }
  el('enterStudio').onclick=()=>showDesk()
  el('coverBtn').onclick=()=>{
    stop();desk.hidden=true;home.hidden=false;inStudio=false;window.scrollTo(0,0)
  }
  home.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>showDesk(Number(b.dataset.tab)))
  window.addEventListener('eli-open',()=>{active=null})
  function wait(value){
    busy=value
    dialog.querySelectorAll('button').forEach(b=>b.disabled=value)
  }
  async function task(message,fn){
    if(busy)return
    wait(true);note(message)
    try {await fn()} catch(e){note(e.message || 'Please try again.')}finally{wait(false)}
  }
  async function apiCall(path,method='GET',data,extra={}){
    const res=await fetch('/api/eli/'+path,{method,credentials:'same-origin',cache:'no-store',
      headers:{'X-ELI-Client':'studio',...extra},body:data,signal:AbortSignal.timeout(60000)})
    if(!res.ok) {
      const detail=await res.json().catch(()=>({}))
      throw Error(detail.error || 'Workspace unavailable. Save a local copy and try again.')
    }
    return res
  }
  function identify(data){
    if(!data.signedIn || account?.email!==data.email)active=null
    account=data
    allow64=data.tracks===64
    el('signLink').textContent=data.signedIn?'My account':'Sign in ↗'
    el('cloudBtn').textContent=allow64?'Studio cloud':'Cloud'
  }
  async function refresh(force=false){
    const id=++seq
    const data=await (await apiCall('session'+(force?'?refresh=1':''))).json()
    if(id===seq)identify(data)
  }
  function show(page='projects',fresh=false){
    screen=page
    if(!dialog.open)dialog.showModal()
    dialog.scrollTop=0
    if(!account || fresh){
      title.textContent='Your workspace'
      view.replaceChildren();who.textContent='';note('Checking your account…')
      refresh(fresh).then(()=>{if(dialog.open)paint()}).catch(()=>{
        view.replaceChildren(button('Try again',()=>show(screen,true)),button('Open studio',()=>showDesk(),'honey'))
        note('Cloud unavailable. The instrument still works on this device.')
      })
    }else paint()
  }
  function paint(){
    note('');view.replaceChildren()
    const a=account
    title.textContent=screen==='plans'?'Choose a plan':screen==='account'?'My account':'My projects'
    who.textContent=a.signedIn?a.email+'  ·  '+(a.plan==='studio'?'Studio':'Free')+'  ·  '+a.tracks+' tracks':'ELI is free to play on this device.'
    if(screen==='plans'){
      for(const [name,detail] of [['Free','16 tracks, all 16 pads, sample chopping, vocals and video. Sign in to store up to 5 projects.'],['Studio','Expand the sequencer to 64 tracks and keep up to 100 projects in your cloud workspace.']]){
        const plan=block('plan')
        plan.append(info('h3',name),info('p',detail))
        if(name==='Free')plan.append(button(inStudio?'Back to studio':'Open studio',()=>showDesk(),'honey'))
        else if(a.plan==='studio')plan.append(button('Enable 64 tracks',()=>{showDesk(11);upgrade()},'honey'))
        else if(!a.ready)plan.append(info('small',a.billingOffline?'Billing is temporarily unavailable.':'Subscriptions are not open yet. You can start on Free.'))
        else if(!a.signedIn && a.login)plan.append(signIn())
        else if(a.signedIn)plan.append(button('Review subscription on Stripe ↗',()=>pay('checkout'),'honey'))
        view.append(plan)
      }
      view.append(info('p','Cloud saves include audio and edit points, up to 12 MiB per project. Keep original video files on your device.'))
    }else if(!a.signedIn){
      view.append(info('p','Sign in to save up to five cloud projects for free and reopen them on another device. You choose which sessions to upload.'))
      if(a.login)view.append(signIn())
      else view.append(info('p','Account sign-in is disabled on this server.'))
      view.append(info('p','Have a beat in progress? Use Disk → Portable copy before leaving the studio. Local saves stay in this browser.'))
    }else if(screen==='account'){
      view.append(info('p',a.projects.length+' of '+a.slots+' cloud projects in use. Your account follows you across devices on this site. Browser saves are shared by people using the same browser profile.'))
      if(a.billingOffline)view.append(info('p','Unable to verify your plan. Try Refresh before editing Studio projects.'))
    }else{
      const actions=block('ctas')
      if(inStudio){
        const label=info('label','Project name')
        label.htmlFor='cloudName'
        const name=info('input','');name.id='cloudName';name.maxLength=60;name.value=active?.name || projectName
        view.append(label,name)
        if(active)actions.append(button('Update revision '+active.revision,()=>saveCloud(name.value,true),'honey'))
        actions.append(button(active?'Save as new':'Save to cloud',()=>saveCloud(name.value,false),active?'outline':'honey'))
        actions.append(button('Download local copy',()=>disk('portable'),''))
        view.append(actions,info('p','Up to 12 MiB per project. Includes samples, vocals and video edit points. Video files stay on this device.'))
      }else{
        view.append(button('Open studio',()=>showDesk(),'honey'))
      }
      view.append(info('p',a.projects.length+' of '+a.slots+' projects saved'))
      if(!a.projects.length)view.append(info('p','To save your first beat, open the studio and choose Cloud → Save to cloud.'))
      a.projects.forEach(p=>{
        const line=block('cloudrow'),details=block(''),tools=block('ctas')
        details.append(info('b',p.name),info('small','Rev '+p.revision+' · '+p.tracks+' tracks · '+new Date(p.updated).toLocaleString()))
        if(p.tracks<=a.tracks)tools.append(button('Open',()=>read(p),'honey'))
        else details.append(info('small','Studio project · download available'))
        tools.append(button('Download',()=>read(p,true)),button('Delete',()=>remove(p),'danger'))
        line.append(details,tools);view.append(line)
      })
    }
    const links=block('ctas')
    if(a.signedIn && screen!=='projects')links.append(button('Projects',()=>show('projects',true)))
    if(screen!=='plans')links.append(button('Plans',()=>show('plans')))
    if(a.signedIn && a.customer && a.ready)links.append(button('Manage billing ↗',()=>pay('portal')))
    if(a.signedIn)links.append(button('Refresh',()=>show(screen,true),''),anchor('Sign out',a.logout,''))
    else if(screen==='plans')links.append(button('My projects',()=>show('projects'),''))
    view.append(links)
  }
  function saveCloud(input,update){
    const name=input.trim()
    if(!/^[A-Za-z0-9 _-]{1,60}$/.test(name))return note('Use 1–60 letters, numbers, spaces, underscores or dashes.')
    const old=update?active:null
    if(update && !old)return note('Please save as a new project.')
    task('Saving audio and patterns…',async()=>{
      const data=new Blob([JSON.stringify(snapshot())],{type:'application/json'})
      if(data.size>account.capacity)throw Error('Over 12 MiB. Download a local copy to keep this project.')
      const headers={'X-ELI-Name':name,'Content-Type':'application/json'}
      if(old)headers['If-Match']='"'+old.revision+'"'
      const row=await (await apiCall('projects'+(old?'/'+old.id:''),old?'PUT':'POST',data,headers)).json()
      active=row
      account.projects=[row,...account.projects.filter(p=>p.id!==row.id)]
      paint();note('Saved '+row.name+' · revision '+row.revision);say('Cloud save complete • '+row.name)
      dialog.scrollTop=0
    })
  }
  function read(row,backup=false){
    if(!backup && pads.length && !confirm('Open '+row.name+' and replace the current session? Download unsaved work first.'))return
    if(!backup)init()
    task(backup?'Downloading…':'Opening project…',async()=>{
      const r=await apiCall('projects/'+row.id)
      if(backup){download(await r.blob(),row.name+'.pulse');note('Download ready.');return}
      const state=await r.json()
      await openProject(state)
      active={...row,revision:+r.headers.get('X-ELI-Revision'),name:r.headers.get('X-ELI-Name')}
      projectName=active.name
      showDesk(0);say('Opened '+active.name+' • '+(clips.length?'Original videos must be available locally.':'Revision '+active.revision))
    })
  }
  function remove(row){
    if(!confirm('Delete the cloud copy of “'+row.name+'”? This cannot be undone.'))return
    task('Removing project…',async()=>{
      await apiCall('projects/'+row.id,'DELETE',undefined,{'If-Match':'"'+row.revision+'"'})
      if(active?.id===row.id)active=null
      account.projects=account.projects.filter(p=>p.id!==row.id);paint();note('Cloud copy deleted.')
    })
  }
  function pay(action){
    if(inStudio && !confirm('Stripe will open in this tab. Have you saved your project?'))return
    task('Opening Stripe…',async()=>{
      const r=await (await apiCall(action,'POST')).json()
      const u=new URL(r.url)
      if(!['https://checkout.stripe.com','https://billing.stripe.com'].includes(u.origin))throw Error('Unexpected billing destination.')
      location.assign(u.href)
    })
  }
  dialog.oncancel=e=>{if(busy)e.preventDefault()}
  el('dismiss').onclick=()=>dialog.close()
  el('signLink').onclick=()=>show('account')
  el('cloudBtn').onclick=el('projectLink').onclick=()=>show('projects',true)
  el('plansLink').onclick=window.eliPlans=()=>show('plans')
  const callback=new URLSearchParams(location.search).has('workspace')
  if(callback){window.history.replaceState({},'','/');show('projects',true)}
  else refresh().catch(()=>{})
})()
