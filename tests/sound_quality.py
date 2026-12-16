"""Sound-quality browser test (Playwright + Chromium, real ELI.html).

  CHROME=/path/to/chrome python tests/sound_quality.py [url]

Without a URL it starts `python main.py --no-browser` with a temporary
ELI_HOME so the local save path is exercised. ELI_TEST_WAV=path.wav replaces
the synthesized 94 BPM loop in the auto-chop check. Prints a JSON report of
every measurement and exits non-zero on failure.
"""

import json, os, subprocess, sys, tempfile, time, base64, urllib.request
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
report = {}


def check(cond, msg):
    if not cond:
        print(json.dumps(report, indent=1))
        raise SystemExit("FAIL: " + msg)


def free_port():
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# The app treats only http://127.0.0.1:8753 as the local desktop origin. The
# server runs on a free port and Playwright proxies 8753 to it, so the test
# never collides with (or talks to) another ELI instance on 8753.
PORT = free_port()


def server():
    env = dict(os.environ, ELI_HOME=tempfile.mkdtemp())
    p = subprocess.Popen([sys.executable, "main.py", "--no-browser", "--port", str(PORT)], cwd=ROOT, env=env)
    for _ in range(100):
        try:
            urllib.request.urlopen("http://127.0.0.1:%d/" % PORT, timeout=0.2)
            return p
        except Exception:
            time.sleep(0.1)
    p.kill()
    raise SystemExit("server did not start")


url = sys.argv[1] if len(sys.argv) > 1 else None
proc = None if url else server()
url = url or "http://127.0.0.1:8753/"
fixture = open(os.path.join(ROOT, "tests/sound_fixture.js")).read()
test_wav = os.environ.get("ELI_TEST_WAV")

try:
    with sync_playwright() as p:
        b = p.chromium.launch(
            executable_path=os.getenv("CHROME", "/tmp/chromium"),
            args=[
                "--no-sandbox",
                "--use-fake-device-for-media-stream",
                "--use-fake-ui-for-media-stream",
                "--autoplay-policy=no-user-gesture-required",
            ],
        )
        t = b.new_page()
        errors = []
        t.on("pageerror", lambda e: errors.append(str(e)))
        t.on("dialog", lambda d: d.accept())
        if proc:

            def proxy(route):
                q = route.request
                h = {k: v for k, v in q.headers.items() if k.lower() not in ("host", "origin")}
                if "origin" in {k.lower() for k in q.headers}:
                    h["origin"] = "http://127.0.0.1:%d" % PORT
                route.fulfill(response=route.fetch(url=q.url.replace(":8753", ":%d" % PORT), headers=h))

            t.route("http://127.0.0.1:8753/**", proxy)
        t.goto(url)
        t.add_script_tag(content=fixture)
        t.evaluate("init()")
        t.wait_for_function("!!engine", timeout=5000)

        # (a) -60 dBFS 1 kHz sine, 16-bit with and without dither, FFT spurs.
        report["a_dither_sine"] = t.evaluate(
            """() => {
          const sr = 48000, n = 262144, a = 10 ** (-60 / 20);
          const b = new AudioBuffer({ numberOfChannels: 1, length: n, sampleRate: sr }), x = b.getChannelData(0);
          for (let i = 0; i < n; i++) x[i] = a * Math.sin(2 * Math.PI * 1000 * i / sr);
          const out = {};
          for (const [k, o] of [["plain16", { bits: 16, dither: false }], ["tpdf16", { bits: 16, dither: true }]]) {
            const w = ELIFixture.readWav(wav(b, o)), y = w.channels[0], h = ELIFixture.harmonics(y, sr, 1000);
            let e2 = 0; for (let i = 0; i < n; i++) e2 += (y[i] - x[i]) ** 2;
            out[k] = { fundamentalDb: +h.fundamental.toFixed(2), worstSpurDb: +h.worstSpur.toFixed(1), floorDbPerBin: +h.floor.toFixed(1),
                       spurOverFloorDb: +h.spurOverFloor.toFixed(1), errorRmsDbfs: +(10 * Math.log10(e2 / n)).toFixed(2), dithered: wav.dithered };
          }
          return out;
        }"""
        )
        r = report["a_dither_sine"]
        check(r["plain16"]["spurOverFloorDb"] > 30, "undithered spurs visible")
        check(r["tpdf16"]["spurOverFloorDb"] < 3, "dither removes spurs")
        check(abs(r["tpdf16"]["errorRmsDbfs"] - (-96.33)) < 0.5, "TPDF noise floor as expected")
        # 1 kHz is 1/3 bin off-centre at N=16384: ~0.4 dB Blackman-Harris scalloping
        check(abs(r["tpdf16"]["fundamentalDb"] - r["plain16"]["fundamentalDb"]) < 0.1 and abs(r["tpdf16"]["fundamentalDb"] + 60) < 0.6, "fundamental preserved")

        # (b) 24-bit and float round-trip through Chromium's own WAV decoder,
        # and the export path (exportWav) with its format/over-0 dBFS handling.
        report["b_roundtrip"] = t.evaluate(
            """async () => {
          const sr = ctx.sampleRate, n = 48000;
          const b = new AudioBuffer({ numberOfChannels: 2, length: n, sampleRate: sr });
          for (let j = 0; j < 2; j++) { const c = b.getChannelData(j); for (let i = 0; i < n; i++) c[i] = 0.8 * Math.sin(i * (j ? 0.031 : 0.017)) * Math.cos(i / 4000); }
          const res = {};
          for (const [k, o, lsb] of [["pcm16", { bits: 16 }, 32768], ["pcm24", { bits: 24 }, 8388608], ["float32", { float: true }, 0]]) {
            const d = await ctx.decodeAudioData(wav(b, o));
            let worst = 0;
            for (let j = 0; j < 2; j++) { const x = b.getChannelData(j), y = d.getChannelData(j); for (let i = 0; i < n; i++) worst = Math.max(worst, Math.abs(x[i] - y[i])); }
            res[k] = { length: d.length, channels: d.numberOfChannels, worstErr: worst, worstErrLSB: lsb ? +(worst * lsb).toFixed(3) : null, bytes: wav(b, o).byteLength };
          }
          // exportWav: a +3 dBFS float mix triggers the over handling
          const hot = new AudioBuffer({ numberOfChannels: 2, length: 4800, sampleRate: sr });
          for (let j = 0; j < 2; j++) hot.getChannelData(j).fill(0).set([1.4125, -0.5], 100);
          let saved = []; const dl = download; download = (data, name) => saved.push([data, name]);
          soundPrefs.over = "reduce"; soundPrefs.bits = 24; const reduced = ELIFixture.readWav(exportWav(hot, "hot.wav")); const lr = lastExport;
          soundPrefs.over = "keep"; soundPrefs.bits = 16; exportWav(hot, "hot16.wav"); const lk = lastExport;
          soundPrefs.bits = 32; const keptF = ELIFixture.readWav(exportWav(hot, "hotf.wav"));
          soundPrefs.over = "ask"; soundPrefs.bits = 16; download = dl;
          res.overs = { inputPeakDb: +lr.db.toFixed(2), reducedPeakDb: +(20 * Math.log10(Math.max(...reduced.channels[0].map(Math.abs)))).toFixed(2),
                        keep16Clipped: lk.clipped, floatKeepsOver: keptF.channels[0][100], formats: [reduced.fmt.bits, keptF.fmt.format] };
          return res;
        }"""
        )
        r = report["b_roundtrip"]
        check(r["float32"]["worstErr"] == 0, "float32 bit-exact")
        check(r["pcm24"]["worstErrLSB"] <= 1.5, "24-bit within 1.5 LSB")
        check(r["pcm16"]["worstErrLSB"] <= 1.5, "16-bit within 1.5 LSB")
        check(abs(r["overs"]["reducedPeakDb"] + 0.3) < 0.01, "reduce to -0.3 dBFS")
        check(r["overs"]["keep16Clipped"] == 2 and abs(r["overs"]["floatKeepsOver"] - 1.4125) < 1e-6, "over reporting")

        # (c) auto-chop the 94 BPM loop (or ELI_TEST_WAV); boundaries and slice playback.
        src = (
            "await ctx.decodeAudioData(Uint8Array.from(atob('%s'),c=>c.charCodeAt(0)).buffer)"
            % base64.b64encode(open(test_wav, "rb").read()).decode()
            if test_wav
            else "(() => { const f = ELIFixture.loop94(ctx.sampleRate, 2), b = new AudioBuffer({ numberOfChannels: 2, length: f.channels[0].length, sampleRate: ctx.sampleRate }); f.channels.forEach((c, j) => b.copyToChannel(c, j)); return b })()"
        )
        report["c_autochop"] = t.evaluate(
            """async () => {
          stop();
          const buf = %s, sr = buf.sampleRate, len = buf.length;
          const ch = [buf.getChannelData(0), buf.getChannelData(Math.min(1, buf.numberOfChannels - 1))];
          const mag = (k) => Math.abs(ch[0][k]) + Math.abs(ch[1][k]);
          const id = pool.push(buf) - 1; pads[0].id = id; selected = 0; source = id; switchTo(2);
          const run = async (snap) => {
            soundPrefs.snap = snap; autoCut(); const c = cuts.slice(); mapCuts(); syncEngine();
            const idx = c.map((x) => Math.floor(x * len));
            // render each slice alone through the app's offline engine path
            for (const l of lanes) for (const k of l || []) for (const r of k) r.fill(0);
            let steps = [];
            const n = c.length + 1, bounds = [0, ...idx, len];
            for (let k = 0; k < n; k++) {
              for (const l of lanes) for (const kk of l || []) for (const r of kk) r.fill(0);
              patterns[0][k][0] = 127;
              const seconds = (bounds[k + 1] - bounds[k]) / sr + 0.05;
              const y = (await renderAudio(seconds)).getChannelData(0);
              let first = y.findIndex((v) => v !== 0), head = 0, all = 0;
              for (let i = Math.max(1, first); i < y.length; i++) { const d = Math.abs(y[i] - y[i - 1]); all = Math.max(all, d); if (i < first + sr * 0.002) head = Math.max(head, d); }
              steps.push({ head: +head.toFixed(5), all: +all.toFixed(5), startMag: +mag(bounds[k]).toFixed(4) });
            }
            return { cuts: c, idx, steps };
          };
          const before = await run(false), after = await run(true);
          // reference: the whole source as one pad through the same path
          backup(); assign(0, id, "src"); for (const l of lanes) for (const kk of l || []) for (const r of kk) r.fill(0); patterns[0][0][0] = 127; syncEngine();
          const ref = (await renderAudio(len / sr + 0.05)).getChannelData(0); let refStep = 0;
          for (let i = 1; i < ref.length; i++) refStep = Math.max(refStep, Math.abs(ref[i] - ref[i - 1]));
          const rows = after.idx.map((s, k) => {
            const p = before.idx[k], onset = ELISound.refineOnset(ch, sr, Math.round(before.cuts[k] * len));
            let peak = 0; for (let q = onset - Math.round(sr * 0.003); q <= onset + Math.round(sr * 0.0005); q++) peak = Math.max(peak, mag(q));
            const win = []; for (let q = onset - Math.round(sr * 0.003); q <= onset + Math.round(sr * 0.0005); q++) win.push(mag(q));
            const rank = win.filter((m) => m < mag(s)).length / win.length;
            const zero = ELISound.snapZero(ch, onset, { back: Math.round(sr * 0.003), fwd: Math.round(sr * 0.0005) }).snapped;
            return { unsnapped: p, snapped: s, moveMs: +((s - p) * 1000 / sr).toFixed(2), inWindow: s >= onset - Math.round(sr * 0.003) - 1 && s <= onset + Math.round(sr * 0.0005) + 1,
                     magBefore: +mag(p).toFixed(4), magAfter: +mag(s).toFixed(4), crossingInWindow: zero, windowRank: +rank.toFixed(3), nearZero: !zero || mag(s) <= 0.25 * peak || rank <= 0.05 };
          });
          soundPrefs.snap = true;
          return { lastRender, source: %s, slices: after.idx.length + 1, rows, refMaxStep: +refStep.toFixed(5),
                   headStepBefore: Math.max(...before.steps.map((s) => s.head)), headStepAfter: Math.max(...after.steps.map((s) => s.head)),
                   maxStepBefore: Math.max(...before.steps.map((s) => s.all)), maxStepAfter: Math.max(...after.steps.map((s) => s.all)),
                   meanStartMagBefore: +(before.steps.reduce((a, s) => a + s.startMag, 0) / before.steps.length).toFixed(4),
                   meanStartMagAfter: +(after.steps.reduce((a, s) => a + s.startMag, 0) / after.steps.length).toFixed(4) };
        }"""
            % (src, json.dumps(test_wav or "synth loop94"))
        )
        r = report["c_autochop"]
        check(r["slices"] > 4, "auto-chop found slices")
        check(all(x["inWindow"] for x in r["rows"]), "every boundary within the snap window")
        check(all(x["nearZero"] for x in r["rows"]), "boundaries on near-zero samples where a crossing exists")
        check(r["maxStepAfter"] <= r["refMaxStep"] + 1e-6, "no step beyond the source's own")

        # Old projects: stored slice points are not re-snapped on load.
        report["c_stored_points"] = t.evaluate(
            """async () => { pads[1].start = 0.123456789; pads[1].end = 0.87654321; const s = snapshot(); await openProject(s); return [pads[1].start, pads[1].end]; }"""
        )
        check(report["c_stored_points"] == [0.123456789, 0.87654321], "stored points untouched")

        # (d) latency calibration through a simulated loopback, then a take on the grid.
        report["d_latency"] = t.evaluate(
            """async () => {
          stop(); const delay = 0.0123, sr = ctx.sampleRate;
          const cal = await calibrateLatency({ route: (click) => { const d = ctx.createDelay(1); d.delayTime.value = delay; click.connect(d); return d; } });
          const applied = latencyFrames(null) / sr;
          // take: engine output -> same loopback delay -> capture
          loadKit(0); bars = 1; for (const l of lanes) for (const kk of l || []) for (const r of kk) r.fill(0);
          patterns[0][0][0] = 127; patterns[0][0][8] = 127; syncEngine();
          const d = ctx.createDelay(1); d.delayTime.value = delay; engine.connect(d);
          vocals = []; await vocal({ source: d });
          await new Promise((r) => setTimeout(r, 3200));
          await vrec.stop(); engine.disconnect(d);
          const v = vocals.at(-1), y = pool[v.id].getChannelData(0), step = 60 / bpm / 4;
          // onsets of the two kicks in the take -> timeline time = ms + index/sr
          // an onset = first sample above -60 dBFS after at least 20 ms below it
          const on = []; let quiet = 0;
          for (let i = 0; i < y.length && on.length < 3; i++) { if (Math.abs(y[i]) > 1e-3) { if (quiet >= sr * 0.02) on.push(i); quiet = 0; } else quiet++; }
          const times = on.map((i) => v.ms / 1000 + i / sr);
          const errMs = times.map((tt) => { const g = Math.round(tt / (step * 8)) * step * 8; return +((tt - g) * 1000).toFixed(3); });
          const uncompMs = on.map((i) => { const tt = i / sr; const g = Math.round(tt / (step * 8)) * step * 8; return +((tt - g) * 1000).toFixed(3); });
          return { simulatedMs: delay * 1000, measuredMs: +(cal.measured * 1000).toFixed(3), offsetMs: +(cal.offset * 1000).toFixed(3),
                   model: cal.model, appliedMs: +(applied * 1000).toFixed(3), score: +cal.score.toFixed(3), take: lastTake, onsetErrMs: errMs, uncompensatedErrMs: uncompMs };
        }"""
        )
        r = report["d_latency"]
        check(abs(r["measuredMs"] - r["simulatedMs"]) < 1, "calibration within 1 ms")
        check(abs(r["appliedMs"] - r["simulatedMs"]) < 1, "applied latency within 1 ms")
        check(r["take"]["exact"], "engine reported its start frame")
        check(r["onsetErrMs"] and all(abs(e) < 1 for e in r["onsetErrMs"]), "take lands on the grid within 1 ms")

        # (e) saving while playing does not disturb the engine: capture the
        # engine output aligned on its reported start frame, once without and
        # once with an auto-save and a manual save; the audio must be identical.
        report["e_save_while_playing"] = t.evaluate(
            """async () => {
          stop(); bars = 2; for (const l of lanes) for (const kk of l || []) for (const r of kk) r.fill(0); for (const s of [0, 4, 8, 12, 16, 20, 24, 28]) patterns[0][s % 8 ? 1 : 0][s] = 100; syncEngine();
          const sr = ctx.sampleRate;
          const take = async (saving) => {
            const node = await captureNode(2), cap = startCapture(node, engine, 2);
            transportFrame = null; await start(); const t0 = performance.now(); let saveMs = [];
            await new Promise((r) => setTimeout(r, 300));
            if (saving) { let a = performance.now(); await save(true); saveMs.push(performance.now() - a); a = performance.now(); await save(); saveMs.push(performance.now() - a); }
            await new Promise((r) => setTimeout(r, Math.max(0, 2600 - (performance.now() - t0))));
            const res = await cap.stop(); const zero = transportFrame; stop();
            await new Promise((r) => setTimeout(r, 1000)); // let stopped voices ring out before the next take
            return { res, zero, saveMs, stats: { voices: voiceCount } };
          };
          await take(false); // warm-up: the first take after other tests may carry earlier voice tails
          const a = await take(false), a2 = await take(false), b = await take(true);
          const n = Math.round(sr * 2.2);
          const cmp = (p, q) => { const x = p.res.channels[0], y = q.res.channels[0], ox = p.zero - p.res.first, oy = q.zero - q.res.first; let d = 0, at = -1;
            for (let i = 0; i < n; i++) { const e = Math.abs(x[ox + i] - y[oy + i]); if (e > d) (d = e), (at = i); } return { d, at }; };
          const control = cmp(a, a2), saving = cmp(a2, b), diff = saving.d;
          let energy = 0; { const y = b.res.channels[0], oy = b.zero - b.res.first; for (let i = 0; i < n; i++) energy += y[oy + i] ** 2; }
          const ps = ctx.playoutStats ? { fallbackFramesEvents: ctx.playoutStats.fallbackFramesEvents, fallbackDuration: ctx.playoutStats.fallbackDuration } : "not exposed";
          return { comparedMs: n / sr * 1000, maxSampleDiff: diff, controlDiff: control, savingDiff: saving, signalRms: Math.sqrt(energy / n), saveMs: b.saveMs.map((m) => +m.toFixed(1)), drops: [a.res.drops, b.res.drops], msg: $("msg").textContent, playoutStats: ps, startFrames: [a.zero, b.zero] };
        }"""
        )
        r = report["e_save_while_playing"]
        check(r["startFrames"][0] is not None and r["startFrames"][1] is not None, "start frames reported")
        check(r["signalRms"] > 0.001, "engine audible in capture")
        check(r["maxSampleDiff"] == 0, "engine output identical while saving")
        check(r["drops"] == [0, 0], "no capture drops")
        check("Saved" in r["msg"], "save succeeded: " + r["msg"])

        # Meters received numbers from the engine (pre/bus/post).
        report["meters"] = t.evaluate("Object.fromEntries(Object.entries(meterState).filter(([k,v])=>v&&v.hold!==undefined).map(([k,v])=>[k,{holdDb:+ELISound.dbfs(v.hold).toFixed(1),clip:v.clip}]))")
        check(all(k in report["meters"] for k in ("pre", "bus", "post", "input")), "meters fed")
        report["session"] = t.evaluate("({sampleRate: ctx.sampleRate, baseLatency: ctx.baseLatency, outputLatency: ctx.outputLatency, exportRate: exportRate()})")
        check(not errors, "page errors: %s" % errors)
        b.close()
finally:
    if proc:
        proc.kill()

print(json.dumps(report, indent=1))
print("Sound quality OK")
