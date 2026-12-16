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
    a.locator('#play').click()
    a.locator('button[onclick="nudge(1)"]').click()
    assert a.evaluate('bpm')==95
    if os.environ.get('ELI_SHOTS'):
        a.screenshot(path='/tmp/eli-studio.png')
    a.locator('#cloudBtn').click()
    a.get_by_text('Create free library',exact=True).click()
    expect(a.locator('#newKey')).to_be_visible()
    key = a.locator('#newKey').input_value()
    assert key.startswith('ELI-L1-') and key not in a.url
    assert not a.evaluate('document.cookie.includes("eli-library")')
    a.get_by_text('Open my projects',exact=True).click()
    expect(a.locator('.eliCloud')).to_contain_text('No projects in the cloud yet.')
    a.get_by_text('Save to cloud',exact=True).click()
    expect(a.locator('.eliCloud output')).to_contain_text('Saved to cloud · Revision 1',timeout=15000)
    expect(a.locator('.cloudProject')).to_have_count(1)
    path = a.evaluate("async()=>'/api/library/'+(await (await fetch('/api/library')).json()).library+'/projects'")
    b = create(390, 844)
    if os.environ.get('ELI_SHOTS'):
        b.screenshot(path='/tmp/eli-phone.png',full_page=True)
    assert b.evaluate('async path=>(await fetch(path)).status',path) == 401
    b.locator('#signLink').click()
    b.locator('#libraryKey').fill(key)
    b.locator('#locker').get_by_text('Sign in',exact=True).click()
    b.get_by_text('Open my projects',exact=True).click()
    b.locator('.cloudProject').get_by_text('Open',exact=True).click()
    expect(b.locator('.eliCloud output')).to_contain_text('Revision 1',timeout=12000)
    assert b.evaluate('bpm') == 95
    b.get_by_text('Save to cloud',exact=True).click()
    expect(b.locator('.eliCloud output')).to_contain_text('Saved to cloud · Revision 2',timeout=15000)
    b.locator('.cloudProject').get_by_text('Revisions',exact=True).click()
    expect(b.get_by_text('Restore as copy',exact=True)).to_have_count(2)
    b.locator('.eliCloud').get_by_text('Close',exact=True).click()
    b.locator('#coverBtn').click()
    b.locator('#projectLink').click()
    b.get_by_text('Sign out of library',exact=True).click()
    expect(b.locator('#libraryKey')).to_be_visible()
    assert b.evaluate('async path=>(await fetch(path)).status',path)==401
    b.get_by_text('Create free library',exact=True).click()
    expect(b.locator('#newKey')).to_be_visible()
    assert b.evaluate("async()=>(await (await fetch('/api/library')).json()).signedIn")
    assert b.evaluate('async path=>(await fetch(path)).status',path)==403
    assert b.request.delete(url+'/api/library',headers={'Origin':'https://other.invalid'}).status==403
    assert b.request.post(url+'/api/checkout',headers={'Origin':url},data={'plan':'month'}).status==503
    assert not errors,errors
    print('Local Worker passed: cover, touch, audio engine, free library, cross-device recall, revisions, sign-out, tenant isolation, closed checkout.')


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
