"""Render the default-settings preview clip of every Studio plugin into assets/plugins/preview/<id>.bin.

Locked users (hosted build, no Studio plan) cannot render Studio plugins because the definitions are served only by
/api/pack, so the Plugins tab plays these short clips instead. Clips are made by the same engines in assets/plugins.js:
instruments play their audition phrase, effects process the built-in test loop. Mono, 22.05 kHz, at most 3 s,
IMA ADPCM ("ELIP" header). Run after changing tools/make_plugins.mjs or the engines:

    CHROME=/path/to/chrome python tools/render_previews.py
"""
import base64, os, subprocess, sys, time
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'assets' / 'plugins' / 'preview'
PORT = 8797
JS = r'''async () => {
  const I = ELIPlugins._internal, get = async (u) => (await fetch(u)).json()
  const cat = (await get('/assets/plugins/catalog.json')).plugins, defs = (await get('/assets/plugins/studio.json')).plugins
  const OCT = { '808 & sub': 1, 'Synth bass': 1, Lead: 4, 'Bells & mallets': 4 }, RATE = 22050, MAX = 3
  const vals = (d) => { const v = { ...d.fixed }; for (const p of d.params) v[p.id] = p.default; return v }
  const loop = await I.testLoop(), out = {}
  for (const m of cat) {
    const d = defs[m.id]; if (!d) continue
    const x = m.kind === 'instrument' ? await I.renderPhrase(d, vals(d), d.engine === 'drums' ? 0 : 12 * ((OCT[m.category] ?? 3) + 1), 'Minor')
                                      : await I.applyEffect(d, vals(d), loop, 100)
    const secs = Math.min(x.duration, MAX), c = new OfflineAudioContext(1, Math.ceil(secs * RATE), RATE), s = c.createBufferSource()
    s.buffer = x; s.connect(c.destination); s.start()          // mono downmix + resample
    const y = (await c.startRendering()).getChannelData(0), n = y.length, f = Math.round(0.006 * RATE)
    for (let i = 0; i < f; i++) y[n - 1 - i] *= i / f            // fade out (clip may cut a tail at 3 s)
    const b = I.adpcm(y, RATE); let s64 = ''; for (const v of b) s64 += String.fromCharCode(v)
    out[m.id] = btoa(s64)
  }
  return out
}'''

srv = subprocess.Popen([sys.executable, '-m', 'http.server', str(PORT), '--bind', '127.0.0.1'], cwd=ROOT,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(0.6)
try:
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=os.environ.get('CHROME') or None, args=['--no-sandbox'])
        p = b.new_page()
        p.goto(f'http://127.0.0.1:{PORT}/assets/plugins/catalog.json')
        p.add_script_tag(url='/assets/plugins.js')
        clips = p.evaluate(JS)
        b.close()
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob('*.bin'):
        if old.stem not in clips: old.unlink()
    total = 0
    for k, v in clips.items():
        data = base64.b64decode(v); total += len(data)
        (OUT / f'{k}.bin').write_bytes(data)
    print(f'{len(clips)} preview clips, {total / 1024:.0f} KB in {OUT.relative_to(ROOT)}')
finally:
    srv.kill()
