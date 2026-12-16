# The iPhone audio-session shim: playback before sound, play-and-record while a mic is open.
import os, sys
from pathlib import Path
from playwright.sync_api import sync_playwright
html = Path(sys.argv[1]).resolve().as_uri()
FAKE = """(()=>{const log=[];let type='auto';Object.defineProperty(navigator,'audioSession',{value:{get type(){return type},set type(v){type=v;log.push(v)}},configurable:true});window.__sess=log;
const mk=()=>{const t={stopped:false,stop(){this.stopped=true}};return {getAudioTracks:()=>[t],getTracks:()=>[t]}};
Object.defineProperty(navigator,'mediaDevices',{value:{getUserMedia:async c=>{window.__seenAtOpen=type;if(c&&c.fail)throw Error('denied');return mk()},enumerateDevices:async()=>[]},configurable:true})})()"""
with sync_playwright() as p:
    b = p.chromium.launch(executable_path=os.environ["CHROME"])
    pg = b.new_page(); pg.add_init_script(FAKE); pg.goto(html); pg.wait_for_timeout(600)
    assert pg.evaluate("__sess.length") == 0, "nothing is set before a gesture"
    pg.get_by_text("Snare", exact=True).first.click(); pg.wait_for_timeout(300)
    assert pg.evaluate("navigator.audioSession.type") == "playback", "pad hit declares playback"
    r = pg.evaluate("""(async()=>{const s=await navigator.mediaDevices.getUserMedia({audio:true});const during=navigator.audioSession.type;const at=window.__seenAtOpen;
      const s2=await navigator.mediaDevices.getUserMedia({audio:true});s.getTracks().forEach(t=>t.stop());const one=navigator.audioSession.type;audio();const stillRec=navigator.audioSession.type;
      s2.getAudioTracks().forEach(t=>{t.stop();t.stop()});const after=navigator.audioSession.type;
      let failed;try{await navigator.mediaDevices.getUserMedia({audio:true,fail:true})}catch{failed=navigator.audioSession.type}
      const v=await navigator.mediaDevices.getUserMedia({video:true,audio:false});return {at,during,one,stillRec,after,failed,video:navigator.audioSession.type}})()""")
    assert r == {"at": "play-and-record", "during": "play-and-record", "one": "play-and-record", "stillRec": "play-and-record", "after": "playback", "failed": "playback", "video": "playback"}, r
    b.close()
# without the API nothing is wrapped
with sync_playwright() as p:
    b = p.chromium.launch(executable_path=os.environ["CHROME"])
    pg = b.new_page(); pg.add_init_script("window.__gum=navigator.mediaDevices&&navigator.mediaDevices.getUserMedia"); pg.goto(html); pg.wait_for_timeout(400)
    assert pg.evaluate("!navigator.audioSession && (!navigator.mediaDevices || navigator.mediaDevices.getUserMedia===window.__gum)"), "no wrap without audioSession"
    pg.get_by_text("Snare", exact=True).first.click(); pg.wait_for_timeout(300)
    assert pg.evaluate("ctx.state") == "running"
    b.close()
print("PASS audio session: playback on first sound, play-and-record while any mic is open, restored after, untouched without the API")
