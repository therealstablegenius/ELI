"""Exercise the actual static build, Worker and private bucket using local workerd only."""
import os
import contextlib
import socket
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
CF = ROOT / 'cloudflare'


@contextlib.contextmanager
def local_server():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = str(sock.getsockname()[1])
    origin = 'http://127.0.0.1:' + port
    with tempfile.TemporaryDirectory() as state, tempfile.TemporaryFile() as log:
        proc = subprocess.Popen([
            'node', 'node_modules/wrangler/bin/wrangler.js', 'dev', '--local',
            '--config', 'wrangler.production.jsonc', '--ip', '127.0.0.1',
            '--port', port, '--inspector-port', '0', '--persist-to', state
        ], cwd=CF, stdout=log, stderr=subprocess.STDOUT, env={
            **os.environ, 'CLOUDFLARE_CF_FETCH_ENABLED':'false','WRANGLER_SEND_METRICS':'false'
        })
        try:
            for _ in range(160):
                try:
                    with urllib.request.urlopen(origin + '/api/library', timeout=1) as r:
                        if r.status == 200:
                            break
                except (OSError, ValueError):
                    if proc.poll() is not None:
                        raise RuntimeError('Local Worker exited during startup')
                    time.sleep(.15)
            else:
                raise RuntimeError('Local Worker did not start')
            yield origin
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def check(url, browser):
    errors = []
    def create(width, height):
        p = browser.new_page(viewport={'width':width,'height':height}, has_touch=True)
        p.on('pageerror', lambda e: errors.append(str(e)))
        p.on('dialog',lambda d: d.accept())
        p.goto(url)
        expect(p.locator('#sleeve')).to_be_visible()
        expect(p.locator('.pricing')).to_contain_text('$7.99')
        expect(p.locator('.pricing')).to_contain_text('Founder lifetime')
        expect(p.locator('#wakeBtn')).to_be_visible()
        expect(p.locator('#demoBtn')).to_be_visible()
        p.evaluate('switchTo(0)')
        expect(p.locator('#panel')).to_contain_text('Timing correct')
        q=p.evaluate('timingCorrect=8;quant=100;patterns[pattern][0][1]=100;quantizePattern();patterns[pattern][0][0]+patterns[pattern][0][2]')
        assert q>0, q
        p.evaluate('switchTo(14)')
        expect(p.locator('#panel')).to_contain_text('User manual')
        p.evaluate('switchTo(15)')
        expect(p.locator('#panel')).to_contain_text('Amazon Transcribe')
        expect(p.locator('#panel')).to_contain_text('Cognito')
        p.evaluate('savePlace()')
        place=p.evaluate("JSON.parse(localStorage.eliPlace)")
        assert place['page']==15, place
        p.reload()
        p.wait_for_timeout(800)
        expect(p.locator('#panel')).to_contain_text('Amazon Transcribe')
        assert p.locator('.jacket img').evaluate('x=>x.complete && x.naturalWidth>0')
        assert p.evaluate('document.documentElement.scrollWidth<=innerWidth')
        return p

    a = create(1440, 900)
    if os.environ.get('ELI_SHOTS'):
        a.screenshot(path='/tmp/eli-home.png')
    a.locator('#plansLink').click()
    expect(a.locator('#locker')).to_contain_text('64 tracks')
    a.locator('#dismiss').click()
    a.locator('#enterStudio').click()
    expect(a.locator('#pads button')).to_have_count(16)
    a.locator('#p3').tap()
    assert a.evaluate('selected===3 && ctx.state==="running"')
    a.locator('#play').click()
    a.wait_for_function('running && engine !== null',timeout=5000)
    a.locator('#stopBtn').click()
    assert a.evaluate('running === false')
    a.locator('button[onclick="nudge(1)"]').click()
    assert a.evaluate('bpm')==95
    if os.environ.get('ELI_SHOTS'):
        a.screenshot(path='/tmp/eli-studio.png')
    # No user-account UI anywhere: no Projects/Sign in/Cloud entry points,
    # and no account wording on the cover or in the studio.
    for page in (a,):
        assert page.locator('#signLink, #projectLink, #cloudBtn').count() == 0
        body = page.locator('body').inner_text()
        for banned in ('Sign in', 'My projects', 'Create free library'):
            assert banned not in body, banned
    # iPhone Safari path: worklet is skipped, pads fire through Web Audio.
    iphone = browser.new_page(
        viewport={'width':390,'height':844}, has_touch=True, is_mobile=True,
        user_agent='Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) '
                   'AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 '
                   'Mobile/15E148 Safari/604.1')
    iphone.on('pageerror', lambda e: errors.append(str(e)))
    iphone.goto(url)
    expect(iphone.locator('#sleeve')).to_be_visible()
    assert iphone.locator('#signLink, #projectLink, #cloudBtn').count() == 0
    iphone.locator('#enterStudio').tap()
    expect(iphone.locator('#pads button')).to_have_count(16)
    iphone.locator('#p0').tap()
    iphone.wait_for_function('ctx && ctx.state === "running"', timeout=5000)
    assert iphone.evaluate('isIOS === true && !engine && voices.size >= 0')
    iphone.locator('#play').tap()
    iphone.wait_for_function('running === true', timeout=5000)
    iphone.wait_for_timeout(700)
    assert iphone.evaluate('pos > 0 || voices.size > 0')
    iphone.locator('#stopBtn').tap()
    assert iphone.evaluate('running === false')
    # Vocal effects section + phone-mic optimization on the Vocals tab.
    iphone.locator('#tabs button').nth(8).tap()
    body = iphone.locator('body').inner_text()
    for label in ('Vocal effects', 'Booth', 'Plate', 'Echo', 'Doubler',
                  'Reverb %', 'Compression %', 'Mic level %', 'Auto-level on'):
        assert label in body, label
    fx = iphone.evaluate('''async () => {
      vocalPreset('Plate');
      const c = new OfflineAudioContext(2, 48000, 48000);
      const src = c.createBufferSource();
      const buf = c.createBuffer(1, 4800, 48000);
      buf.getChannelData(0).fill(0.4);
      src.buffer = buf;
      src.connect(vocalChain(c, c.destination));
      src.start();
      const out = await c.startRendering();
      let peak = 0, tail = 0;
      const d = out.getChannelData(0);
      for (let i = 0; i < d.length; i++) {
        peak = Math.max(peak, Math.abs(d[i]));
        if (i > 24000) tail = Math.max(tail, Math.abs(d[i]));
      }
      const quiet = [new Float32Array([0.1, -0.1])];
      const level = autoLevelChannels(quiet);
      const cc = captureConstraints({channelCount: {ideal: 1}});
      return {peak, tail, scaled: quiet[0][0], levelScale: level.scale,
              fx: {...vocalFx}, cc: cc.audio};
    }''')
    assert fx['peak'] > 0.1 and fx['tail'] > 0.001, fx  # reverb tail renders
    assert abs(fx['scaled'] - 0.89) < 0.01 and fx['levelScale'] > 1, fx
    assert fx['cc']['echoCancellation'] is False
    assert fx['cc']['autoGainControl'] is False
    assert fx['cc']['sampleRate'] == {'ideal': 48000}
    # MPC3000 transport + metronome + MV-8800 project system.
    for label in ('RTZ', 'Stop', 'Play Start', 'Rec', 'Overdub', 'Click', 'Count-in'):
        assert label in iphone.locator('#transport').inner_text(), label
    iphone.evaluate('toggleClick()')
    assert iphone.evaluate('clickOn === true')
    assert 'lit' in (iphone.locator('#clickBtn').get_attribute('class') or '')
    iphone.evaluate('locateBar(1); returnToZero()')
    assert iphone.evaluate('pos === 0')
    iphone.locator('#tabs button').nth(7).tap()
    body = iphone.locator('body').inner_text()
    for label in ('New project', 'Clear demo', 'Demo song', 'Save as', 'Saved projects'):
        assert label in body, label
    iphone.evaluate('window.confirm = () => true')
    iphone.evaluate('clearDemo()')
    assert iphone.evaluate('patterns.flat(2).every(v => v === 0)')
    iphone.evaluate('loadDemo()')
    iphone.wait_for_function('patterns.flat(2).some(v => v > 0)', timeout=5000)
    # One-tap stop demo / start producing, and video ingest.
    iphone.locator('#tabs button').first.tap()
    assert 'Stop demo' in iphone.locator('body').inner_text()
    iphone.evaluate('startProduction()')
    assert iphone.evaluate('demoActive === false && patterns.flat(2).every(v => v === 0) && running === false')
    ingest = iphone.evaluate('''async () => {
      const canvas = document.createElement('canvas');
      canvas.width = 64; canvas.height = 64;
      const g = canvas.getContext('2d');
      const rec = new MediaRecorder(canvas.captureStream(10), {mimeType: 'video/webm'});
      const chunks = [];
      rec.ondataavailable = (e) => chunks.push(e.data);
      const done = new Promise((r) => rec.onstop = r);
      rec.start();
      for (let i = 0; i < 5; i++) {
        g.fillStyle = i % 2 ? 'red' : 'blue';
        g.fillRect(0, 0, 64, 64);
        await new Promise((r) => setTimeout(r, 120));
      }
      rec.stop();
      await done;
      const file = new File(chunks, 'clip.webm', {type: 'video/webm'});
      switchTo(9);
      await ingestFootage([file]);
      return {clips: clips.length, duration: clips[0]?.duration,
              key: clips[0]?.key, screen: !!document.querySelector('#screen')?.src};
    }''')
    assert ingest['clips'] == 1 and ingest['duration'] > 0 and ingest['screen'], ingest
    b = create(390, 844)
    if os.environ.get('ELI_SHOTS'):
        b.screenshot(path='/tmp/eli-phone.png',full_page=True)
    assert b.locator('#signLink, #projectLink, #cloudBtn').count() == 0
    assert b.request.delete(url+'/api/library',headers={'Origin':'https://other.invalid'}).status==403
    assert b.request.post(url+'/api/checkout',headers={'Origin':url},data={'plan':'month'}).status==503
    assert not errors,errors
    print('Local Worker passed: cover, touch, audio engine, no account UI, iPhone audio fallback, closed checkout.')

def check_capture_controls(url, browser):
    # Synthetic inputs only. Changing tabs before Home must bring back the controls.
    for tab, start, end, active in [
        (1, "record()", "record()", "recorder?.state === 'recording'"),
        (8, "vocal()", "vrec?.stop()", "vrec?.state === 'recording'"),
        (10, "cam()", "endFeed()", "camStream?.active"),
    ]:
        p = browser.new_page()
        try:
            p.goto(url)
            p.locator('#enterStudio').click()
            p.locator('#tabs button').nth(tab).click()
            p.evaluate("() => " + start)
            assert p.evaluate(active)
            p.locator('#tabs button').first.click()
            p.locator('#coverBtn').click()
            expect(p.locator('#sleeve')).to_be_hidden()
            stop = p.locator(f'button[onclick="{end}"]')
            expect(stop).to_be_focused()
            stop.click()
            if tab != 10:
                expect(p.locator('#msg')).to_contain_text('Take loaded' if tab == 1 else 'Vocal take')
            assert not p.evaluate(active)
            assert not p.evaluate("[...studioInputs.values()].some(s => s.active)")
            p.locator('#coverBtn').click()
            expect(p.locator('#sleeve')).to_be_visible()
        finally:
            p.close()
    print('Home keeps active microphone and camera controls visible until capture ends.')


if __name__ == '__main__':
    with local_server() as address, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ['CHROME'],args=[
            '--no-sandbox', '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'
        ])
        try:
            check(address,browser)
            check_capture_controls(address,browser)
        finally:
            browser.close()
