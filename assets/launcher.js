// Only loaded in the hosted edition. Audio and local projects require no sign-in.
;(() => {
  const el=id=>document.getElementById(id)
  const home=el('sleeve'),desk=document.querySelector('main'),dialog=el('locker')
  const view=el('bodyContent'),label=el('lockerTitle'),status=el('notice')
  const text=(tag,value,cls='')=>{
    const node=document.createElement(tag)
    node.textContent=value
    node.className=cls
    return node
  }
  let busy=false, seq=0
  const button=(name,run,cls='outline')=>{
    const b=text('button',name,cls)
    b.onclick=async()=>{
      if(busy)return
      busy=true
      b.disabled=true
      status.textContent=''
      try {await run()}
      catch(e){status.textContent=e.message}
      finally{busy=false;b.disabled=false}
    }
    return b
  }
  const row=(...nodes)=>{const line=text('div','','ctas');line.append(...nodes);return line}
  function deskView(tab){
    dialog.close()
    home.hidden=true
    desk.hidden=false
    if(tab!==undefined)switchTo(tab)
    else {init();render()}
    window.scrollTo(0,0)
  }
  el('enterStudio').onclick=()=>deskView()
  el('coverBtn').onclick=()=>{
    // Never cover the recording controls or discard a take to show the launcher.
    const guide=(tab, action, message)=>{
      if(page!==tab)switchTo(tab)
      desk.querySelector('button[onclick="'+action+'"]')?.focus()
      say(message)
    }
    if(vrec?.state==='recording')return guide(8,'vrec?.stop()','Select End take in Vocals before going home.')
    if(recorder?.state==='recording')return guide(1,'record()','Select End take in Sample before going home.')
    if(pgRecorder?.state==='recording')return guide(10,'recordPG()','Select End PGM before going home.')
    if(camStream?.active)return guide(10,'endFeed()','Select Clear in Blueback to turn off the camera before going home.')
    if(pendingInputs.size || [...studioInputs.values()].some(stream=>stream.active))
      return say('Finish the device request or capture before going home.')
    stop()
    if(preview){preview.stop();preview=null}
    for(const media of desk.querySelectorAll('audio,video'))media.pause()
    desk.hidden=true
    home.hidden=false
    window.scrollTo(0,0)
    el('enterStudio').focus({preventScroll:true})
  }
  home.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>deskView(Number(b.dataset.tab)))
  el('dismiss').onclick=()=>dialog.close()
  dialog.onclose=()=>{seq++;view.replaceChildren();status.textContent=''}
  function modal(title){
    label.textContent=title
    status.textContent=''
    view.replaceChildren()
    if(!dialog.open)dialog.showModal()
    return ++seq
  }
  async function library(method='GET',data){
    const r=await fetch('/api/library',{method,credentials:'same-origin',cache:'no-store',
      headers:data?{'Content-Type':'application/json'}:{},body:data?JSON.stringify(data):undefined,
      signal:AbortSignal.timeout(12000)})
    const result=await r.json()
    if(!r.ok)throw Error(result.error||'Unable to open your library. Save locally and retry.')
    return result
  }
  const projects=id=>{deskView();return openCloud(id)}
  function paid(){dialog.close();openPlans()}
  function session(state){
    el('signLink').textContent=state.signedIn?'Account':'Sign in'
    label.textContent='My projects'
    view.replaceChildren()
    if(eliHost.customer()){
      view.append(text('h3','Studio library'),row(button('Studio projects',()=>projects(''),'honey'),button('Manage access',paid)))
    }else if(studioPlan){
      view.append(row(button('Restore Studio or enter a beta code',paid)))
    }
    if(!state.enabled){
      view.append(text('p','Cloud storage is unavailable. You can save in this browser or download a project from Disk.'),button('Open studio',()=>deskView(),'honey'))
      return
    }
    if(state.signedIn){
      view.append(text('p','Free library · '+state.library.slice(0,8)+' · up to 5 projects'),
        row(button('Open my projects',()=>projects(state.library),'honey'),
        button('Sign out of library',async()=>{await library('DELETE');session(await library())})),
        text('small','Keep your library key to sign in again. Local saves stay on this device.'))
      return
    }
    label.textContent=eliHost.customer()?'My projects':'Sign in to your library'
    const key=text('input','')
    key.type='password'
    key.autocomplete='off'
    key.placeholder='ELI-L1-…'
    key.spellcheck=false
    key.maxLength=90
    key.id='libraryKey'
    const prompt=text('label','Library key')
    prompt.htmlFor=key.id
    const restore=button('Sign in',async()=>{
      if(!key.value.trim())throw Error('Enter your saved library key.')
      const state=await library('POST',{action:'restore',key:key.value.trim()})
      session(state)
    },'honey')
    key.onkeydown=e=>{if(e.key==='Enter')restore.click()}
    view.append(text('p','Bring beats to another device with a free library. You choose when to upload. Video originals stay on this device.'),
      prompt,key,row(restore,button('Create free library',async()=>{
        const state=await library('POST',{action:'create'})
        label.textContent='Save your library key'
        const code=text('input','')
        code.value=state.key
        code.id='newKey'
        code.readOnly=true
        code.setAttribute('aria-label','New library key')
        code.onfocus=()=>code.select()
        el('signLink').textContent='Account'
        view.replaceChildren(text('p','This key gives full access to your free projects. Store it privately. It appears once and cannot be reset.'),code,
          row(button('Copy key',async()=>{
            code.select()
            try{await navigator.clipboard.writeText(code.value);status.textContent='Copied. Keep this key private.'}
            catch{status.textContent='Copy the selected key to your password manager.'}
          }),button('Download key',()=>download(new Blob([code.value+'\n'],{type:'text/plain'}),'ELI-library-key.txt')),
          button('Open my projects',()=>projects(state.library),'honey')))
      })),text('small','No subscription required. Your browser stays signed in for 30 days.'))
  }
  async function access(){
    const id=modal('My projects')
    status.textContent='Checking your library…'
    try{
      const [state]=await Promise.all([library(),studioReady])
      if(seq!==id)return
      status.textContent=''
      session(state)
    }catch{
      if(seq!==id)return
      status.textContent='Cloud access is unavailable. Local saves still work.'
      view.append(button('Open studio',()=>deskView(),'honey'))
      if(eliHost.customer())view.append(button('Studio projects',()=>projects('')))
    }
  }
  el('projectLink').onclick=el('signLink').onclick=access
  el('cloudBtn').onclick=window.eliLibrary=access
  el('plansLink').onclick=async()=>{
    await studioReady
    if(studioPlan)return paid()
    modal('Choose your studio')
    for(const [name,detail] of [
      ['Free · 16 tracks','Play 16 pads per track, sample, record vocals, mix, edit video and export. Save locally or use a free library where available.'],
      ['Studio · 64 tracks','Expand your sessions, use the Studio sound pack and keep more project versions. Checkout is currently closed.']]){
      const plan=text('div','','plan')
      plan.append(text('h3',name),text('p',detail))
      view.append(plan)
    }
    view.append(button('Start free',()=>deskView(),'honey'))
  }
})()
