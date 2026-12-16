// Loaded only by Disk > Cloud in the hosted edition. The active transfer outlives
// the dialog, not a reload. Only the local project and its acknowledged base persist.
(() => {
  'use strict'
  function channel(api) {
  let view, job, badgeTimer
  const hex = buffer => Array.from(new Uint8Array(buffer), n => n.toString(16).padStart(2,'0')).join('')
  const size = n => n >= 2**30 ? (n / 2**30).toFixed(2)+' GiB' : (n / 2**20).toFixed(2)+' MiB'
  const detail = p => 'Revision '+p.revision+' · '+size(p.size)+' · '+new Date(p.updated).toLocaleString()
  function node(tag, text, cls) {
    const el = document.createElement(tag)
    if (text != null) el.textContent = text
    if (cls) el.className = cls
    return el
  }
  function button(text, action, cls) {
    const el = node('button',text,cls)
    el.onclick = async () => {
      el.disabled = true
      try { await action() }
      catch (e) { notify(e.message) }
      finally { el.disabled = el===view?.save && !!job }
    }
    return el
  }
  function notify(text) {
    if (view) view.status.textContent = text
    else job?.host.say(text)
  }
  async function request(path='', options={}) {
    const response = await fetch(api+path,{cache:'no-store',...options})
    if (!response.ok) throw Error((await response.json()).error || 'Cloud request failed')
    return response
  }

  // Reuse the host's exact WAV encoder. Pass channels, never AudioBuffers (which
  // cannot be structured-cloned). WAV conversion, base64, JSON and hash run off UI.
  async function pack() {
    self.onmessage = async ({data}) => {
      try {
        data.samples = data.samples.map(({channels,sampleRate}) => encode({
          length:channels[0].length, numberOfChannels:channels.length, sampleRate,
          getChannelData:i=>channels[i]
        }))
        const blob = new Blob([JSON.stringify(data)],{type:'application/json'})
        const hash = hex(await crypto.subtle.digest('SHA-256',await blob.arrayBuffer()))
        self.postMessage({data,blob,hash})
      } catch (e) { self.postMessage({error:e.message}) }
    }
  }
  function prepare(state,{wav,encode,clamp},signal) {
    const js = ['const clamp=',clamp.toString(),';const hex=',hex.toString(),';',
      wav.toString(),';',encode.toString(),';(',pack.toString(),')()']
    const url = URL.createObjectURL(new Blob(js,{type:'text/javascript'}))
    return new Promise((resolve,reject) => {
      const worker = new Worker(url)
      const stop = () => { worker.terminate(); reject(signal.reason) }
      signal.addEventListener('abort',stop,{once:true})
      const done = (fn,value) => {
        worker.terminate()
        signal.removeEventListener('abort',stop)
        fn(value)
      }
      worker.onerror = () => done(reject,Error('Could not prepare portable audio'))
      worker.onmessage = ({data}) => data.error ? done(reject,Error(data.error)) : done(resolve,data)
      try {
        const transfer = []
        state.samples = state.samples.map(b => ({
          sampleRate:b.sampleRate,
          channels:Array.from({length:Math.min(2,b.numberOfChannels)},(_,i) => {
            const samples = b.getChannelData(i).slice()
            transfer.push(samples.buffer)
            return samples
          })
        }))
        worker.postMessage(state,transfer)
      } catch (e) { done(reject,e) }
    }).finally(()=>URL.revokeObjectURL(url))
  }
  // This reports the transfer, not a continuously synced edit state. A completed
  // transfer says nothing about newer local changes or a subsequently opened beat.
  function badge(task,text,tone='',temporary=false) {
    if (job!==task) return
    clearTimeout(badgeTimer)
    task.host.cloudStatus?.(text,tone)
    if (temporary) badgeTimer=setTimeout(()=>task.host.cloudStatus?.(null),8000)
  }
  function progress(task,message,percent,label=message,tone='') {
    task.message = message
    task.percent = percent
    task.label = label
    task.tone = tone
    badge(task,label,tone)
    if (view && task===job) {
      view.status.textContent = message
      if (percent == null) view.progress.removeAttribute('value')
      else view.progress.value = percent
    }
  }
  function put(task) {
    const {file,id,title,base,controller:{signal}} = task
    return new Promise((resolve,reject) => {
      const xhr = new XMLHttpRequest()
      xhr.open('PUT',api+'/'+id)
      xhr.timeout = 180000
      for (const [key,value] of Object.entries({
        'Content-Type':'application/json','If-Match':'"'+base+'"',
        'X-Project-Title':title,'X-Schema-Version':'1','X-SHA256':file.hash,'X-Op-Id':task.op
      })) xhr.setRequestHeader(key,value)
      xhr.responseType = 'json'
      xhr.upload.onprogress = e => {
        const pct = Math.round(e.loaded/file.blob.size*100)
        progress(task,pct===100?'Verifying upload…':'Uploading '+pct+'%',pct)
      }
      const abort = () => xhr.abort()
      signal.addEventListener('abort',abort,{once:true})
      xhr.onloadend = () => signal.removeEventListener('abort',abort)
      xhr.onabort = () => reject(signal.reason)
      xhr.onload = xhr.onerror = xhr.ontimeout = () => resolve({status:xhr.status,data:xhr.response})
      xhr.send(file.blob)
    })
  }
  function backoff(ms,signal) {
    return new Promise(resolve => {
      const wake = () => {
        clearTimeout(timer)
        window.removeEventListener('online',wake)
        signal.removeEventListener('abort',wake)
        resolve()
      }
      const timer = setTimeout(wake,ms)
      window.addEventListener('online',wake)
      signal.addEventListener('abort',wake)
    })
  }
  async function upload(task) {
    const {host,controller:{signal}} = task
    task.op = crypto.randomUUID()
    task.conflict = null
    showTransfer()
    try {
      if (!task.file) {
        progress(task,'Preparing audio and saving in this browser…',null,'Preparing local copy…')
        const file = task.file = await host.exportPortable((state,tools)=>prepare(state,tools,signal))
        task.id = file.base?.id || crypto.randomUUID()
        task.title = file.base?.title || file.title.trim() || 'Session'
        task.base = file.base?.revision || 0
      }
      if (task.file.blob.size > task.max) throw Error('Saved locally. Cloud limit: '+size(task.max)+' per project.')
      for (let attempt=0;;attempt++) {
        signal.throwIfAborted()
        if (!host.entitled() || !host.customer()) throw Error('Saved locally. Sign in to Studio to upload.')
        progress(task,'Saved locally. Uploading…',0)
        const {status,data} = navigator.onLine ? await put(task) : {status:0}
        if (status===409 && data?.head) {
          task.conflict = data.head
          badge(task,'Conflict · Disk → Cloud','warn')
          showTransfer()
          if (view) refresh(view).catch(()=>{})
          else host.say('Cloud conflict • open Disk → Cloud to choose')
          return
        }
        if (status===200 && data?.id===task.id && data.revision===task.base+1) {
          await task.file.commit({id:data.id,revision:data.revision,title:data.title})
          finish('Saved to cloud · Revision '+data.revision,'Uploaded revision '+data.revision)
          return
        }
        if ((status && status!==429 && status<500) || status===501 || attempt>=5)
          throw Error('Saved locally. '+(data?.error || 'Cloud unavailable. Retry when connected.'))
        const seconds = Math.ceil((0.75 + Math.random()*0.5)*2**attempt)
        progress(task,'Saved locally. Connection interrupted. Retrying in '+seconds+' s…',null,
          'Local copy saved · Retrying…','warn')
        await backoff(seconds*1000,signal)
      }
    } catch (e) {
      if (signal.aborted) finish('Cloud save cancelled.','Cancelled','off')
      else finish(e.message,'Save not confirmed · Disk → Cloud','bad')
    }
  }
  function finish(message,label,tone) {
    badge(job,label,tone,true)
    notify(message)
    job = null
    showTransfer()
    if (view) refresh(view).catch(()=>{})
  }
  function showTransfer() {
    if (!view) return
    const {transfer,save,progress:bar} = view
    transfer.replaceChildren()
    save.disabled = !!job
    if (!job || !view.host.customer()) return
    const task = job
    const cancel = button('Cancel',()=>task.conflict ? finish('Kept your local save.','Local copy kept','off') : task.controller.abort())
    if (!task.conflict) {
      transfer.append(bar,cancel)
      progress(task,task.message || 'Preparing…',task.percent,task.label,task.tone)
      return
    }
    const rev = task.conflict.revision
    notify(rev ? 'Cloud changed to revision '+rev+'. Your local save is safe.' : 'This cloud project was deleted.')
    transfer.append(button('Keep both (save mine as a copy)',()=>{
      task.id = crypto.randomUUID()
      task.title = task.title.slice(0,55)+' copy'
      task.base = 0
      return upload(task)
    },'on'))
    if (rev) transfer.append(button('Load cloud version',async()=>{
      for (const b of transfer.children) b.disabled = true
      try {
        await open(task.id,null,false,true)
        finish('Cloud version opened. Your local save is still available.','Opened cloud version')
      } finally { for (const b of transfer.children) b.disabled = false }
    }),button('Overwrite cloud',()=>{ task.base=rev; return upload(task) }))
    transfer.append(cancel)
  }
  async function open(id,rev,download=false,resolving=false) {
    const panel = view
    if (!download && job && !resolving) throw Error('Finish or cancel your cloud save first.')
    if (!download && !resolving && !confirm('Open this project instead of the current beat? Save any local edits first.')) return
    const response = await request('/'+id+(rev?'?rev='+rev:''))
    const bytes = await response.arrayBuffer()
    const hash = hex(await crypto.subtle.digest('SHA-256',bytes))
    if (hash!==response.headers.get('X-SHA256')) throw Error('Download verification failed. Try again.')
    if (view!==panel) throw Error('Cloud panel closed')
    const title = response.headers.get('X-Project-Title')
    const revision = Number(response.headers.get('X-Revision'))
    if (download) return panel.host.download(bytes,title+' r'+revision+'.pulse')
    await panel.host.importPortable(bytes,rev ? title.slice(0,49)+' r'+rev+' copy' : title.slice(0,60),
      rev ? null : {id,revision,title})
    notify(rev ? 'Opened as a local copy. Save to cloud to create a new project.' : 'Opened '+title+' · Revision '+revision)
  }
  function projectRow(panel,p) {
    const row = node('div',null,'cloudProject'), actions = node('div',null,'row'), history = node('div')
    row.append(node('h3',p.title),node('p',detail(p)),actions,history)
    actions.append(button('Open',()=>open(p.id)),button('Download',()=>open(p.id,null,true)),
      button('Revisions',async()=>{
        if (history.childElementCount) return history.replaceChildren()
        const data = await (await request('/'+p.id+'/revisions')).json()
        for (const r of data.revisions) {
          const line = node('div',null,'row')
          line.append(node('p',detail(r)),button('Restore as copy',()=>open(p.id,r.revision)),
            button('Download',()=>open(p.id,r.revision,true)))
          history.append(line)
        }
      }),button('Delete',async()=>{
        if (job) throw Error('Finish or cancel your save first.')
        if (!confirm('Delete '+p.title+' and all cloud revisions? Your browser saves will stay.')) return
        await request('/'+p.id,{method:'DELETE',headers:{'If-Match':'"'+p.revision+'"'}})
        notify('Deleted '+p.title+' from the cloud.')
        await refresh(panel)
      },'danger'))
    return row
  }
  async function refresh(panel) {
    if (!panel.host.customer()) return
    const sequence = ++panel.sequence
    const {projects,quota,maxSize} = await (await request()).json()
    if (view!==panel || sequence!==panel.sequence) return
    panel.max = maxSize
    const meter = node('progress')
    meter.max = quota.limit
    meter.value = quota.used
    meter.setAttribute('aria-label','Cloud storage used')
    panel.storage.replaceChildren(node('p',size(quota.used)+' of '+size(quota.limit)+' used, including revisions'),meter)
    panel.list.replaceChildren(...projects.sort((a,b)=>b.updated.localeCompare(a.updated)).map(p=>projectRow(panel,p)))
    if (!projects.length) panel.list.append(node('p','No projects in the cloud yet.'))
  }
  function mount(dialog,host) {
    if (!host.cloud()) return
    dialog.className = 'eliCloud'
    dialog.addEventListener('keydown',e=>e.stopPropagation())
    dialog.setAttribute('aria-label','Cloud projects')
    const panel = view = {host,sequence:0,storage:node('div'),status:node('output'),list:node('div'),
      transfer:node('div',null,'row'),progress:node('progress'),max:50*1024**2}
    panel.progress.max = 100
    panel.progress.setAttribute('aria-label','Upload progress')
    panel.status.setAttribute('role','status')
    const style = node('style',`
      .eliCloud{width:min(620px,94vw);max-height:88dvh;background:#101f25;color:#f4f2e9;border:1px solid #50656b;
        border-radius:10px;padding:20px;box-shadow:0 16px 48px #0007;overflow:auto;overflow-wrap:anywhere}
      .eliCloud::backdrop{background:#090c10ac}
      .eliCloud h2,.eliCloud h3{margin:0;letter-spacing:-.025em}
      .eliCloud h2{margin-right:auto;font-size:23px}
      .eliCloud p{margin:8px 0 12px;color:#bed0d4;line-height:1.5}
      .eliCloud progress{width:100%;height:10px;accent-color:#91dfce}
      .eliCloud output:not(:empty){display:block;margin:12px 0;color:#91dfce}
      .eliCloud .row{gap:8px}
      .eliCloud button:not(.on){background:#233943;color:white;border-color:#47616a}
      .eliCloud button.danger{color:#ffa8a2;margin-left:auto}
      .eliCloud button:disabled{opacity:.55;cursor:wait}
      .eliCloud .cloudProject{margin-top:16px;padding-top:16px;border-top:1px solid #364b51}
      .eliCloud .cloudProject div+div .row{margin-top:10px;font-size:12px}
      .eliCloud .cloudProject .row p{margin-right:auto}
    `)
    const heading = node('div',null,'row'), actions = node('div',null,'row')
    heading.append(node('h2',host.library?'My free projects':'Cloud projects'),button('Close',()=>dialog.close()))
    panel.save = button('Save to cloud',()=>{
      if (job) return
      job = {host,max:panel.max,controller:new AbortController()}
      return upload(job)
    },'on')
    if (host.entitled() && host.customer()) actions.append(panel.save)
    else actions.append(button('Upgrade',()=>{ dialog.close(); host.openPlans() },'on'))
    if (host.customer()) actions.append(button('Refresh',()=>refresh(panel)))
    dialog.replaceChildren(style,heading,node('p','Save beats with audio and open earlier versions on another device. Video originals stay on this device.'))
    if (host.library) dialog.append(node('p','5 projects · 12 MiB per revision · 3 revisions per project · 60 MiB total'))
    if (!host.entitled()) dialog.append(node('p',host.customer()
      ? 'Studio saves are paused. Open supported projects, download any revision or delete cloud copies. Editing 64 tracks requires Studio.'
      : 'Studio adds cloud storage and version history. Local saves and portable copies stay free.'))
    dialog.append(actions,panel.status,panel.transfer,panel.storage,panel.list)
    panel.status.textContent = 'Local first · Cloud saves are manual'
    showTransfer()
    refresh(panel).catch(e=>{if (view===panel && !job) notify(e.message)})
  }
  return {mount,unmount(){ view=null }}
  }
  window.ELICloud = channel('/api/projects')
  let current
  window.ELILibraryCloud = id => {
    if (!/^[a-f0-9]{16}$/.test(id)) throw Error('Open your library first.')
    if (current?.id !== id) current = {id, client:channel('/api/library/'+id+'/projects')}
    return current.client
  }
})()
