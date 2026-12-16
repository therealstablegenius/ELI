// Only loaded in the hosted edition. No user-account UI anywhere: audio and
// projects live on this device, and Plans is the only cover dialog.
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
  const button=(name,run,cls='outline')=>{
    const b=text('button',name,cls)
    b.onclick=()=>run()
    return b
  }
  function deskView(tab){
    dialog.close()
    home.hidden=true
    desk.hidden=false
    // This tap is the user gesture iPhone Safari needs to unlock audio.
    unlockAudio()
    if(tab!==undefined)switchTo(tab)
    else {init();render()}
    window.scrollTo(0,0)
  }
  el('enterStudio').onclick=()=>deskView()
  home.querySelectorAll('.startFree').forEach(b=>b.onclick=()=>deskView())
  home.querySelectorAll('.planOpen').forEach(b=>b.onclick=()=>el('plansLink').click())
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
  dialog.onclose=()=>{view.replaceChildren();status.textContent=''}
  el('plansLink').onclick=async()=>{
    await studioReady
    if(studioPlan){dialog.close();openPlans();return}
    label.textContent='Choose your studio'
    status.textContent=''
    view.replaceChildren()
    if(!dialog.open)dialog.showModal()
    for(const [name,detail] of [
      ['Free · $0 forever · 16 tracks','Play 16 pads per track, sample, record vocals with effects, mix, edit video and export. Save in this browser or download a portable copy from Project. No account.'],
      ['Studio · $7.99/month or $59/year · 64 tracks','Everything in Free, plus 64 tracks, per-track mixer controls, the Studio sound pack and plugins, and 64-track project save and export. Founder lifetime is $149 once — Studio forever, no renewals. Checkout opens soon; beta access is free while it does.']]){
      const plan=text('div','','plan')
      plan.append(text('h3',name),text('p',detail))
      view.append(plan)
    }
    view.append(button('Start free',()=>deskView(),'honey'))
  }
})()
