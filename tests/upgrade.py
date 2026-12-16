import os,tempfile,zipfile,wave,struct,math
from playwright.sync_api import sync_playwright
from pathlib import Path
with tempfile.TemporaryDirectory() as tmp,sync_playwright() as pw:
 b=pw.chromium.launch(executable_path=os.environ['CHROME'],args=['--no-sandbox'])
 t=b.new_page(viewport={'width':1024,'height':600});errors=[];t.on("pageerror",lambda e:errors.append(str(e)))
 t.goto("http://127.0.0.1:8753/");t.click("#p0");t.wait_for_timeout(250)
 t.evaluate("switchTo(11);upgrade();choose(63);matrixStep(63,3);switchTo(0);start()")
 t.wait_for_timeout(700)
 assert t.evaluate("limit===64 && bank===63 && lanes[63][0][0][3] && engine && currentStep>0")
 t.evaluate("stop();switchTo(5);learn=0;receive({data:[153,71,96]});receive({data:[185,7,65]})")
 assert t.evaluate("notes[0]===71 && strips[63].volume===77")
 with t.expect_download() as dl:t.evaluate('midiExport()')
 data=dl.value.path().read_bytes()
 assert data[:4]==b'MThd' and data.count(b'MTrk')==65
 with wave.open(tmp+'/Voice.wav','wb') as w:
  w.setparams((1,2,44100,0,'NONE',''));w.writeframes(b''.join(struct.pack('<h',int(25000*math.sin(i/10))) for i in range(9000)))
 with zipfile.ZipFile(tmp+'/Kit.zip','w',8) as z:z.write(tmp+'/Voice.wav','Voice.wav')
 t.evaluate("switchTo(4);file('kit')");t.locator('#picker').set_input_files(tmp+'/Kit.zip')
 t.wait_for_function("pads[0].name==='Voice'")
 t.evaluate('kitMemory(true)');t.evaluate('replaceKit(1);kitMemory(false)');assert t.evaluate("pads[0].name==='Voice'")
 t.evaluate('save()');t.evaluate('disk("load")');assert t.evaluate("revision===1 && limit===64 && bank===63 && notes[0]===71")
 t.evaluate('switchTo(12)');t.wait_for_function("document.querySelector('#readings').textContent.includes('Project drive free')")
 t.evaluate("switchTo(0);choose(0);hit(0)");t.wait_for_timeout(300);t.screenshot(path='/tmp/upgrade.png')
 assert not errors,errors
 print("PASS 64-track recall, kit ZIP and memory, CC, MIDI learn, 65 MIDI chunks, hardware")
