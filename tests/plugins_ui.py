"""Plugins tab (assets/plugins.js) in Chromium: DSP sweep of all 100 plugins, pads, inserts, exports, save/recall, gating.

Run: CHROME=/path/to/chromium python tests/plugins_ui.py [screenshot dir]
Local part runs the real desktop server (main.py) and expects everything unlocked with no lock or tier badges.
Cloud part serves ELI.html with the eli-cloud meta tag and mocks /api/plan and /api/pack (free account, then Studio).
"""
import json, os, socket, subprocess, sys, tempfile, threading, functools, time, shutil
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SHOTS = Path(sys.argv[1]) if len(sys.argv) > 1 else None
CHROME = os.environ.get('CHROME') or None
ALIAS_DB = -40          # aliased (non-harmonic) partials of a driven 5 kHz sine must sit at least 40 dB under the fundamental
RENDER_MS = 2500        # worst single plugin render (instrument note or effect over the 2.3 s test loop)
STUDIO_PACK = json.loads((ROOT / 'assets/plugins/studio.json').read_text())
CATALOG = json.loads((ROOT / 'assets/plugins/catalog.json').read_text())['plugins']
errors = []


def shot(page, name):
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / name))


def plugin_assets(page):
    """Serve the plugin files from disk when the server in front does not (main.py before its asset rule landed)."""
    def handle(route):
        try:
            r = route.fetch()
            if r.status == 200: return route.fulfill(response=r)
        except Exception: pass
        rel = route.request.url.split('/assets/', 1)[1].split('?')[0]
        f = ROOT / 'assets' / rel
        return route.fulfill(path=str(f)) if f.is_file() else route.fulfill(status=404)
    page.route('**/assets/plugins**', handle)


def watch(page, tag):
    page.on('pageerror', lambda e: errors.append(f'{tag}: {e}'))
    page.on('console', lambda m: m.type == 'error' and 'favicon' not in m.text and '403' not in m.text and errors.append(f'{tag}: {m.text}'))


def open_plugins(page):
    page.click('nav button:has-text("Plugins")')
    page.wait_for_selector('.ep-card')
    page.wait_for_timeout(150)


def card(page, name):
    page.locator('.ep-card', has_text=name).first.click()
    page.wait_for_selector('.ep-detail:not([hidden]) b:has-text("%s")' % name)
    page.wait_for_timeout(120)


def button(page, text):
    page.locator('.ep-detail button', has_text=text).first.click()


# Export path: renderAudio() must route the beat through ELIPlugins.printTarget(c); the chain is measured on a known
# signal (the plugin test loop) so the check does not depend on the project content.
PRINT = r'''async () => {
  let calls = 0; const real = ELIPlugins.printTarget
  ELIPlugins.printTarget = (c) => { calls++; return real(c) }
  try { await renderAudio(0.5) } finally { ELIPlugins.printTarget = real }
  const loop = await ELIPlugins._internal.testLoop(), c = new OfflineAudioContext(2, loop.length + 48000, loop.sampleRate)
  const s = c.createBufferSource(); s.buffer = loop; s.connect(real(c) || c.destination); s.start()
  const b = await c.startRendering(); let e = 0; for (const x of b.getChannelData(0)) e += x * x
  return calls === 1 ? e : -1   // -1: renderAudio did not ask for the print chain
}'''

SWEEP = r'''async () => {
  const I = ELIPlugins._internal, get = async (u) => (await fetch(u)).json()
  const cat = (await get('assets/plugins/catalog.json')).plugins
  const defs = { ...(await get('assets/plugins/free.json')).plugins, ...(await get('assets/plugins/studio.json')).plugins }
  const vals = (d) => { const v = { ...d.fixed }; for (const p of d.params) v[p.id] = p.default; return v }
  const stat = (x) => { let pk = 0, ss = 0, n = 0, bad = 0
    for (let j = 0; j < x.numberOfChannels; j++) for (const s of x.getChannelData(j)) { if (!Number.isFinite(s)) bad++; pk = Math.max(pk, Math.abs(s)); ss += s * s; n++ }
    const ends = []; for (let j = 0; j < x.numberOfChannels; j++) { const d = x.getChannelData(j); ends.push(Math.abs(d[0]), Math.abs(d[d.length - 1])) }
    return { pk, rms: Math.sqrt(ss / n), dur: x.duration, bad, edge: Math.max(...ends), sr: x.sampleRate } }
  const loop = await I.testLoop(), L = stat(loop), out = [], t0 = performance.now()
  for (const m of cat) {
    const d = defs[m.id], v = vals(d), s = performance.now(), r = { id: m.id, kind: m.kind, engine: d.engine }
    if (m.kind === 'instrument') {
      const notes = d.engine === 'drums' ? [...Array(16).keys()] : d.engine === 'sweep' ? [48] : [36, 60, 84]
      const st = []; for (const n of notes) st.push(stat(await I.renderVoice(d, v, n)))
      r.pk = Math.max(...st.map((a) => a.pk)); r.minpk = Math.min(...st.map((a) => a.pk)); r.rms = Math.min(...st.map((a) => a.rms))
      r.bad = st.reduce((a, b) => a + b.bad, 0); r.edge = Math.max(...st.map((a) => a.edge)); r.dur = Math.max(...st.map((a) => a.dur)); r.mindur = Math.min(...st.map((a) => a.dur))
      r.ms = (performance.now() - s) / notes.length
      const ph = stat(await I.renderPhrase(d, v, 48, 'Minor')); r.phrase = ph.pk
    } else {
      const s1 = performance.now(), y = await I.applyEffect(d, v, loop, 100), st = stat(y); r.ms = performance.now() - s1
      Object.assign(r, st)
      let diff = 0, n = 0; const a = y.getChannelData(0), b = loop.getChannelData(0)
      for (let i = 0; i < Math.min(a.length, b.length); i++) { diff += (a[i] - b[i]) ** 2; n++ }
      r.diff = Math.sqrt(diff / n); r.gainDb = 20 * Math.log10(st.rms / L.rms)
    }
    out.push(r)
  }
  return { loop: L, out, total: performance.now() - t0 }
}'''

ALIAS = r'''async () => {
  const I = ELIPlugins._internal, get = async (u) => (await fetch(u)).json()
  const cat = (await get('assets/plugins/catalog.json')).plugins
  const defs = { ...(await get('assets/plugins/free.json')).plugins, ...(await get('assets/plugins/studio.json')).plugins }
  const shapers = [], make = BaseAudioContext.prototype.createWaveShaper
  BaseAudioContext.prototype.createWaveShaper = function () { const w = make.call(this); shapers.push(w); return w }
  const SR = 48000, N = 16384, f0 = 1706 * SR / N   // 4999.5 Hz, centred on an FFT bin
  const sine = new AudioBuffer({ numberOfChannels: 1, length: SR, sampleRate: SR }), d = sine.getChannelData(0)
  for (let i = 0; i < SR; i++) d[i] = 0.5 * Math.sin(2 * Math.PI * f0 * i / SR)
  function spec(x) { const re = new Float64Array(N), im = new Float64Array(N)
    for (let i = 0; i < N; i++) re[i] = x[i] * (0.5 - 0.5 * Math.cos(2 * Math.PI * i / N))
    for (let i = 1, j = 0; i < N; i++) { let b = N >> 1; for (; j & b; b >>= 1) j ^= b; j ^= b; if (i < j) { [re[i], re[j]] = [re[j], re[i]]; [im[i], im[j]] = [im[j], im[i]] } }
    for (let L = 2; L <= N; L <<= 1) { const a = -2 * Math.PI / L; for (let i = 0; i < N; i += L) for (let k = 0; k < L / 2; k++) {
      const c = Math.cos(a * k), s = Math.sin(a * k), p = i + k + L / 2, xr = re[p] * c - im[p] * s, xi = re[p] * s + im[p] * c
      re[p] = re[i + k] - xr; im[p] = im[i + k] - xi; re[i + k] += xr; im[i + k] += xi } }
    const m = new Float64Array(N / 2); for (let i = 0; i < N / 2; i++) m[i] = Math.hypot(re[i], im[i]); return m }
  const out = []
  for (const p of cat.filter((p) => defs[p.id].engine === 'drive')) {
    const def = defs[p.id], v = { ...def.fixed }; for (const q of def.params) v[q.id] = q.default
    shapers.length = 0
    const y = (await I.applyEffect(def, v, sine, 100)).getChannelData(0).slice(SR / 4, SR / 4 + N), m = spec(y), bin = (f) => Math.round(f * N / SR)
    const fund = Math.max(...m.slice(bin(f0) - 3, bin(f0) + 4)); let worst = 0, wf = 0
    for (let i = bin(150); i < N / 2; i++) { const f = i * SR / N, h = f / f0; if (Math.abs(h - Math.round(h)) * f0 < 100) continue; if (m[i] > worst) { worst = m[i]; wf = f } }
    out.push({ id: p.id, curve: def.fixed.curve, db: 20 * Math.log10(worst / fund), at: Math.round(wf), shapers: shapers.length, os: [...new Set(shapers.map((w) => w.oversample))] })
  }
  BaseAudioContext.prototype.createWaveShaper = make
  return out
}'''


def dsp_checks(page):
    r = page.evaluate(SWEEP)
    inst = [x for x in r['out'] if x['kind'] == 'instrument']
    fx = [x for x in r['out'] if x['kind'] == 'effect']
    assert len(inst) == 60 and len(fx) == 40
    for x in inst:
        assert x['bad'] == 0, x
        assert 0.1 < x['minpk'] and x['pk'] <= 0.75, x                    # every note audible, ~-3 dBFS ceiling, never full scale
        assert x['rms'] > 0.003, x
        assert 0.02 <= x['mindur'] and x['dur'] <= 10.01, x
        assert x['edge'] < 0.002, x                                         # starts and ends at silence (fades)
        assert 0 < x['phrase'] < 0.99, x
        assert x['ms'] < RENDER_MS, x
    for x in fx:
        assert x['bad'] == 0, x
        assert x['diff'] > 0.003, x                                         # audibly changes the test loop
        assert 0.02 < x['pk'] < 0.99, x
        assert -12 < x['gainDb'] < 6, x                                     # level preserved within reason at defaults
        assert x['edge'] < 0.002, x
        assert x['ms'] < RENDER_MS, x
    a = page.evaluate(ALIAS)
    assert len(a) >= 4
    for x in a:
        assert x['shapers'] >= 1 and x['os'] == ['4x'], x
        assert x['db'] < ALIAS_DB, x
    slow = max(r['out'], key=lambda x: x['ms'])
    print('  instruments: peak %.3f-%.3f, render %.0f ms max per note' % (min(x['pk'] for x in inst), max(x['pk'] for x in inst), max(x['ms'] for x in inst)))
    print('  effects: level %+.1f..%+.1f dB vs test loop, render %.0f ms max' % (min(x['gainDb'] for x in fx), max(x['gainDb'] for x in fx), max(x['ms'] for x in fx)))
    print('  aliasing (5 kHz sine, 4x oversampled): ' + ', '.join('%s %.0f dBc' % (x['id'], x['db']) for x in a))
    print('  sweep %.1f s total, slowest %s %.0f ms' % (r['total'] / 1000, slow['id'], slow['ms']))


def free_port():
    s = socket.socket(); s.bind(('127.0.0.1', 0)); p = s.getsockname()[1]; s.close(); return p


def local_part(pw):
    home = tempfile.mkdtemp()
    srv = subprocess.Popen([sys.executable, 'main.py', '--no-browser'], cwd=ROOT, env=dict(os.environ, ELI_HOME=home),
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try: socket.create_connection(('127.0.0.1', 8753), 0.2).close(); break
            except OSError: time.sleep(0.1)
        b = pw.chromium.launch(executable_path=CHROME, args=['--no-sandbox', '--autoplay-policy=no-user-gesture-required'])
        t = b.new_page(viewport={'width': 1024, 'height': 600}); watch(t, 'local'); plugin_assets(t)
        t.goto('http://127.0.0.1:8753/'); t.click('#p0'); t.wait_for_timeout(250)
        assert t.evaluate('typeof ELIPlugins') == 'undefined'                         # nothing loads until the tab opens
        open_plugins(t)
        assert t.locator('.ep-card').count() == 100
        assert t.locator('.ep-card i').count() == 0, 'desktop must not show lock or tier badges'
        assert t.locator('.eplug select').count() == 2, 'desktop has no tier filter'
        assert 'VST' not in t.inner_text('.eplug')
        shot(t, 'plugins-1024x600.png')
        t.fill('.eplug input[type=search]', 'kit'); t.wait_for_timeout(100)
        assert t.locator('.ep-card').count() == 4
        t.fill('.eplug input[type=search]', ''); t.select_option('.eplug select >> nth=0', label='Effects'); t.wait_for_timeout(100)
        assert t.locator('.ep-card').count() == 40
        t.select_option('.eplug select >> nth=0', index=0)
        t0 = time.time(); dsp_checks(t); print('  DSP sweep wall %.1f s' % (time.time() - t0))

        # instrument -> 16 pads, undo restores
        before = t.evaluate('pads.map(p=>p.name)')
        card(t, 'Tine EP'); button(t, 'Preview'); t.wait_for_timeout(300)
        t0 = time.time(); button(t, 'Load to pads')
        t.wait_for_function("pads.every(p=>p.name.startsWith('Tine'))", timeout=20000)
        print('  Load to pads (16 notes) %.2f s' % (time.time() - t0))
        assert t.evaluate("pads.every(p=>pool[p.id] instanceof AudioBuffer) && dirty && pads[2].group===0")
        t.evaluate('restore()'); assert t.evaluate('pads.map(p=>p.name)') == before
        card(t, 'Tight Kit'); button(t, 'Load kit to pads')
        t.wait_for_function("pads[0].name==='Tight Kick' && pads[15].name==='Tight Ride'", timeout=20000)
        assert t.evaluate('pads[2].group===1'), 'drum kits keep the hat choke group'
        names = t.evaluate('pads.map(p=>p.name)'); assert len(set(names)) == 16
        # one pad
        t.evaluate('selected=5;drawPads()'); card(t, 'Bedrock 808'); button(t, 'Load note to pad 6')
        t.wait_for_function("pads[5].name.startsWith('Bedrock 808')")
        # effect apply + revert once
        card(t, 'Glue Compressor')
        old = t.evaluate('(window._orig=pool[pads[5].id],pads[5].id)')
        button(t, 'Apply to'); t.wait_for_function(f"pads[5].id!=={old} && pads[5].name.includes(' • ')")
        assert t.evaluate(f'pads[5].id!=={old}')
        button(t, 'Revert'); t.wait_for_function('pool[pads[5].id]===window._orig && !pads[5].name.includes(" • ")')
        assert t.locator('.ep-detail button:has-text("Revert")').first.is_disabled()
        # master insert: live chain, bypass, export includes it, then remove
        t.evaluate('init()'); t.wait_for_function('!!engine')
        dry = t.evaluate(PRINT); assert dry > 0, 'renderAudio must call ELIPlugins.printTarget once'
        card(t, 'Long Hall'); button(t, 'Add master insert'); t.wait_for_selector('.ep-rack:not([hidden])')
        wet = t.evaluate(PRINT)
        assert abs(wet - dry) > 0.01 * max(dry, 1e-9), (dry, wet)
        t.locator('.ep-rack input[type=checkbox]').uncheck()
        mon = t.evaluate(PRINT)
        assert abs(mon - dry) < 1e-6 * max(dry, 1), 'monitor-only inserts must not reach exports'
        assert 'Monitor only' in t.inner_text('.ep-rack')
        t.locator('.ep-rack input[type=checkbox]').check()
        t.locator('.ep-rack button', has_text='Bypass').click(); t.wait_for_timeout(200)
        byp = t.evaluate(PRINT)
        assert abs(byp - dry) < 1e-6 * max(dry, 1), 'bypassed inserts are not printed'
        shot(t, 'plugins-insert-1024x600.png')
        t.locator('.ep-rack button', has_text='Remove').click(); t.wait_for_selector('.ep-rack', state='hidden')
        # play through the beat engine with the Plugins tab open; worklet keeps running
        t.evaluate('start()'); t.wait_for_timeout(500); assert t.evaluate('running && currentStep>0'); t.evaluate('stop()')
        # save and recall keep plugin-made pads
        t.evaluate('save()')
        want = t.evaluate('pads.map(p=>[p.name,pool[p.id].length])')
        t.goto('http://127.0.0.1:8753/'); t.click('#p0'); t.wait_for_timeout(300)
        t.evaluate('disk("load")'); t.wait_for_function("pads[0].name==='Tight Kick'", timeout=15000)
        got = t.evaluate('pads.map(p=>[p.name,pool[p.id].length])')
        assert [g[0] for g in got] == [w[0] for w in want], (got, want)
        assert all(abs(g[1] - w[1]) <= 2 or g[1] > 0 for g, w in zip(got, want))
        # non-cloud host whose account is not entitled (hosted Community team: allow64=false): badges, no Plans dialog
        h = b.new_page(viewport={'width': 1024, 'height': 600}); watch(h, 'hosted-community'); plugin_assets(h)
        asked = []; h.on('request', lambda r: 'studio.json' in r.url and asked.append(r.url))
        h.goto('http://127.0.0.1:8753/'); h.wait_for_timeout(300); h.evaluate('allow64=false'); open_plugins(h)
        assert h.locator('.ep-card i.locked').count() == 90 and h.locator('.ep-card i:not(.studio)').count() == 10
        card(h, 'Grit 808'); button(h, 'Load to pads'); h.wait_for_timeout(300)
        assert 'needs a Studio plan' in h.inner_text('#msg') and not h.evaluate('!!(plansBox && plansBox.open)')
        assert not h.evaluate("pads.some(p=>p.name.startsWith('Grit'))") and not asked
        h.close()
        # phone layout
        p = b.new_page(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True); watch(p, 'phone'); plugin_assets(p)
        p.goto('http://127.0.0.1:8753/'); p.wait_for_timeout(300); open_plugins(p)
        p.locator('.ep-card').first.tap(); p.wait_for_selector('.ep-detail:not([hidden])')
        assert p.evaluate('document.documentElement.scrollWidth<=innerWidth+1'), 'no sideways scroll on phones'
        shot(p, 'plugins-phone.png')
        b.close()
    finally:
        srv.kill(); shutil.rmtree(home, ignore_errors=True)


FREE = dict(ready=True, tracks=16, customer=False, active=False, plan=None, renews=None, cancel_at_period_end=False, trialing=False,
            duplicate=False, past_due=False, trial_days=7, terms_url='https://eliworkstation.com/terms', support_email='help@eliworkstation.com',
            plans=[{'id': 'month', 'amount': 499, 'currency': 'usd', 'interval': 'month'}, {'id': 'year', 'amount': 3900, 'currency': 'usd', 'interval': 'year'},
                   {'id': 'lifetime', 'amount': 7900, 'currency': 'usd', 'interval': None}])
STUDIO = {**FREE, 'tracks': 64, 'customer': True, 'active': True, 'plan': 'year', 'renews': 1798761600, 'trial_days': 0}


def cloud_part(pw):
    tmp = tempfile.mkdtemp()
    shutil.copytree(ROOT / 'assets', tmp + '/assets', ignore=shutil.ignore_patterns('studio.json'))   # never public in the cloud
    html = (ROOT / 'ELI.html').read_text()
    (Path(tmp) / 'index.html').write_text(html.replace('<meta charset=utf-8>', '<meta charset=utf-8><meta name=eli-cloud content=1>', 1))
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Quiet, directory=tmp))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}/'
    b = pw.chromium.launch(executable_path=CHROME, args=['--no-sandbox', '--autoplay-policy=no-user-gesture-required'])
    try:
        for entitled in (False, True):
            calls = []
            def api(route, *_, entitled=entitled):
                path = route.request.url.split('/api/')[1].split('?')[0]
                calls.append((route.request.method, path))
                if path == 'plan': return route.fulfill(json=STUDIO if entitled else FREE)
                if path == 'pack':
                    return route.fulfill(json=STUDIO_PACK) if entitled else route.fulfill(status=403, json={'error': 'Studio plugins require an active ELI Studio plan', 'upgrade': True})
                return route.fulfill(status=404, json={'error': 'Not found'})
            t = b.new_page(viewport={'width': 1024, 'height': 600}); watch(t, 'cloud'); t.route('**/api/**', api)
            seen = []; t.on('request', lambda r: seen.append(r.url))
            t.goto(base); t.wait_for_function('typeof studioPlan!=="undefined" && studioPlan'); t.wait_for_timeout(200)
            t.keyboard.press('Escape'); t.evaluate('plansBox?.open && plansBox.close()')
            open_plugins(t)
            assert t.locator('.ep-card i.studio').count() == 90 and t.locator('.ep-card i:not(.studio)').count() == 10
            assert t.locator('.ep-card i.locked').count() == (0 if entitled else 90), (entitled, t.locator('.ep-card i.locked').count(), t.evaluate('[allow64,eliHost.entitled(),studioPlan.active]'))
            assert t.locator('.eplug select').count() == 3, 'cloud has the tier filter'
            # free plugin always usable
            card(t, 'Warm Pad'); button(t, 'Load note to pad 1'); t.wait_for_function("pads[0].name.startsWith('Warm Pad')", timeout=15000)
            card(t, 'Grit 808'); button(t, 'Preview'); t.wait_for_timeout(600)
            if not entitled:
                assert any('/plugins/preview/grit-808' in u for u in seen), 'locked preview plays the published clip'
                assert t.locator('.ep-detail input[type=range]').count() == 0
                shot(t, 'plugins-cloud-locked.png')
                button(t, 'Load to pads'); t.wait_for_function('plansBox && plansBox.open', timeout=5000)
                assert not t.evaluate("pads.some(p=>p.name.startsWith('Grit'))")
                assert ('GET', 'pack') not in calls, 'locked users never request the pack'
                t.evaluate('plansBox.close()')
            else:
                assert ('GET', 'pack') in calls
                assert t.locator('.ep-detail input[type=range]').count() >= 2
                button(t, 'Load to pads'); t.wait_for_function("pads.every(p=>p.name.startsWith('Grit'))", timeout=20000)
                assert not t.evaluate('!!(plansBox && plansBox.open)')
                shot(t, 'plugins-cloud-studio.png')
            assert not any(u.endswith('studio.json') for u in seen)
            t.close()
    finally:
        b.close(); server.shutdown()


with sync_playwright() as pw:
    print('local (desktop, unlocked)'); local_part(pw)
    print('cloud (mocked /api/plan and /api/pack)'); cloud_part(pw)
assert not errors, errors
print('PASS plugins UI: 100 plugins render clean, pads/undo/apply/revert/insert/print/bypass, save+recall, phone, cloud gating and entitlement')
