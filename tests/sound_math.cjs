// Pure-math sound tests: dither statistics, WAV writer, timebase conversions,
// zero-crossing search, auto-chop snapping, latency cross-correlation.
// Run: node tests/sound_math.cjs   (prints measurements; exits non-zero on failure)
const assert = require("node:assert/strict");
const fs = require("node:fs");
const read = (f) => fs.readFileSync(__dirname + "/../" + f, "utf8");
const S = require("../engine/sound.js");
const F = require("./sound_fixture.js");
const html = read("ELI.html");
const out = {};

// ---- mirrors --------------------------------------------------------------
assert.equal(html.match(/<script id=soundlib>\n([\s\S]*?)<\/script>/)[1], read("engine/sound.js"));
assert.equal(html.match(/<script type="text\/plain" id=capture>\n([\s\S]*?)<\/script>/)[1], read("engine/capture.js"));
assert.doesNotMatch(read("engine/sound.js"), /\b(document|window|localStorage)\.|\b(fetch|AudioContext)\b/);

// ---- wav() from ELI.html, evaluated standalone (it must stay self-contained:
// the cloud worker serialises it with toString) ---------------------------
function extract(name) {
  const i = html.indexOf("function " + name + "(");
  let depth = 0,
    j = html.indexOf("{", html.indexOf(")", i));
  for (let k = j; k < html.length; k++) {
    if (html[k] === "{") depth++;
    else if (html[k] === "}" && !--depth) return html.slice(i, k + 1);
  }
}
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const wav = new Function("clamp", extract("wav") + "\nreturn wav;")(clamp);
const buf = (chs, sampleRate = 48000) => ({ numberOfChannels: chs.length, length: chs[0].length, sampleRate, getChannelData: (j) => chs[j] });
const legacy = (x) => Math.round(clamp(x, -1, 1) * 32767); // e5f1ce8 behaviour
const scale16 = (x) => x * (x > 0 ? 32767 : 32768); // inverse of Chromium's 16-bit decoder
const chromeDecode16 = (q) => (q > 0 ? Math.fround(q / 32767) : Math.fround(q / 32768));

// ---- TPDF statistics --------------------------------------------------------
{
  const r = S.rng(1),
    n = 400000;
  let sum = 0,
    sq = 0,
    inner = 0,
    min = 9,
    max = -9;
  for (let i = 0; i < n; i++) {
    const d = S.tpdf(r);
    sum += d;
    sq += d * d;
    if (Math.abs(d) < 0.5) inner++;
    min = Math.min(min, d);
    max = Math.max(max, d);
  }
  const mean = sum / n,
    variance = sq / n - mean * mean;
  assert.ok(Math.abs(mean) < 0.003, "TPDF mean " + mean);
  assert.ok(Math.abs(variance - 1 / 6) < 0.003, "TPDF variance " + variance);
  assert.ok(Math.abs(inner / n - 0.75) < 0.005, "triangular shape");
  assert.ok(min > -1 && max < 1, "peak +/-1 LSB");
  out.tpdf = { mean: +mean.toFixed(5), variance: +variance.toFixed(5), expected: 1 / 6, pInner: +(inner / n).toFixed(4) };
  const a = S.rng(5),
    b = S.rng(5);
  for (let i = 0; i < 100; i++) assert.equal(a(), b());
}

// ---- 16-bit layout, rounding, clamping, determinism -----------------------
{
  const n = 48000,
    L = new Float32Array(n),
    R = new Float32Array(n);
  for (let i = 0; i < n; i++) (L[i] = 0.5 * Math.sin(i / 7)), (R[i] = 0.25 * Math.cos(i / 9));
  const w = F.readWav(wav(buf([L, R])));
  assert.equal(w.headerBytes, 44);
  assert.deepEqual([w.fmt.format, w.fmt.channels, w.fmt.rate, w.fmt.bits, w.fmt.align, w.fmt.byteRate, w.fmt.size], [1, 2, 48000, 16, 4, 192000, 16]);
  // error vs ideal: dither error = rounding (1/12) + TPDF (1/6) = 1/4 LSB^2, mean 0
  let e = 0,
    e2 = 0;
  for (let i = 0; i < n; i++) {
    const d = w.ints[0][i] - scale16(L[i]);
    e += d;
    e2 += d * d;
    assert.ok(Math.abs(d) <= 1.5, "error within 1.5 LSB");
  }
  out.dither16 = { meanErrLSB: +(e / n).toFixed(4), errVarLSB2: +(e2 / n).toFixed(4), expected: 0.25 };
  assert.ok(Math.abs(e / n) < 0.02 && Math.abs(e2 / n - 0.25) < 0.02);
  // deterministic with the same seed, different with another seed
  assert.deepEqual(new Uint8Array(wav(buf([L, R]))), new Uint8Array(wav(buf([L, R]))));
  assert.notDeepEqual(new Uint8Array(wav(buf([L, R]), { seed: 2 })), new Uint8Array(wav(buf([L, R]))));
  // no dither: plain round-to-nearest of x*32768
  const nd = F.readWav(wav(buf([L, R]), { dither: false }));
  for (let i = 0; i < n; i++) assert.ok(nd.ints[0][i] === Math.round(scale16(L[i])));
  // exactly-representable data (a loaded 16-bit file) is never re-dithered:
  // (a) as Chromium decodes it, (b) as a symmetric /32768 decoder does
  const first = new Uint8Array(wav(buf([L, R]), { dither: false }));
  for (const chromium of [true, false]) {
    const q = F.readWav(first.buffer, { chromium }).channels.map((c) => Float32Array.from(c)),
      again = new Uint8Array(wav(buf(q)));
    assert.equal(wav.dithered, false);
    assert.deepEqual(again, first, "re-save is bit-identical (chromium=" + chromium + ")");
  }
  // ...and re-saving is idempotent (legacy 32767 scaling lost 1 LSB per cycle on loud samples)
  let drift = 0;
  // five save/load cycles through Chromium's decoder, starting from float audio
  const loud = Float32Array.from({ length: 1000 }, (_, i) => 0.95 * Math.sin(i));
  let cur = Float32Array.from(F.readWav(wav(buf([loud])), { chromium: true }).channels[0]),
    start = cur;
  for (let k = 0; k < 5; k++) cur = Float32Array.from(F.readWav(wav(buf([cur])), { chromium: true }).channels[0]);
  for (let i = 0; i < loud.length; i++) drift = Math.max(drift, Math.abs(cur[i] - start[i]) * 32768);
  let legacyCur = loud.map((x) => chromeDecode16(legacy(x))),
    legacyStart = legacyCur;
  for (let k = 0; k < 5; k++) legacyCur = legacyCur.map((x) => chromeDecode16(legacy(x)));
  let legacyDrift = 0;
  for (let i = 0; i < loud.length; i++) legacyDrift = Math.max(legacyDrift, Math.abs(legacyCur[i] - legacyStart[i]) * 32768);
  out.resaveDriftLSB_after5 = { before: legacyDrift, after: drift };
  assert.equal(drift, 0);
  // silence stays digital silence
  const z = F.readWav(wav(buf([new Float32Array(1000)])));
  assert.ok(z.ints[0].every((x) => x === 0));
  // clamping
  const c = F.readWav(wav(buf([Float32Array.from([1.5, -1.5, 1, -1, 0.99999])]), { dither: false }));
  assert.deepEqual(Array.from(c.ints[0]), [32767, -32768, 32767, -32768, 32767]);
  assert.equal(wav.clipped, 2);
}

// ---- 24-bit and float -------------------------------------------------------
{
  const n = 20000,
    L = Float32Array.from({ length: n }, (_, i) => 0.9 * Math.sin(i / 3.3)),
    R = Float32Array.from({ length: n }, (_, i) => -0.7 * Math.sin(i / 5.1));
  const w = F.readWav(wav(buf([L, R]), { bits: 24 }));
  assert.deepEqual([w.fmt.format, w.fmt.bits, w.fmt.align, w.headerBytes], [1, 24, 6, 44]);
  let worst = 0;
  for (let i = 0; i < n; i++) worst = Math.max(worst, Math.abs(w.channels[0][i] - L[i]) * 8388608, Math.abs(w.channels[1][i] - R[i]) * 8388608);
  assert.ok(worst <= 1.5, "24-bit error " + worst);
  out.pcm24 = { worstErrLSB24: +worst.toFixed(3) };
  const neg = F.readWav(wav(buf([Float32Array.from([-1, -0.5, 0.5, 8388607 / 8388608])]), { bits: 24, dither: false }));
  assert.deepEqual(Array.from(neg.ints[0]), [-8388608, -4194304, 4194304, 8388607]);
  const f = F.readWav(wav(buf([L, R]), { float: true }));
  assert.deepEqual([f.fmt.format, f.fmt.bits, f.fmt.size, f.fact, f.headerBytes], [3, 32, 18, n, 58]);
  for (let i = 0; i < n; i++) assert.ok(f.channels[0][i] === L[i] && f.channels[1][i] === R[i]);
  const over = F.readWav(wav(buf([Float32Array.from([1.5, -2])]), { bits: 32 }));
  assert.deepEqual(Array.from(over.channels[0]), [1.5, -2]); // float keeps overs
  assert.equal(wav.clipped, 2);
}

// ---- -60 dBFS 1 kHz sine: spurs with and without dither -------------------
{
  const sr = 48000,
    n = 262144,
    a = 10 ** (-60 / 20),
    x = Float32Array.from({ length: n }, (_, i) => a * Math.sin((2 * Math.PI * 1000 * i) / sr));
  const res = {};
  for (const [k, o] of [["legacyRound32767", null], ["noDither", { dither: false }], ["tpdf", {}]]) {
    const y = o ? F.readWav(wav(buf([x]), o), { chromium: true }).channels[0] : Float64Array.from(x, (v) => chromeDecode16(legacy(v)));
    const h = F.harmonics(y, sr, 1000);
    res[k] = { worstSpur: +h.worstSpur.toFixed(1), floor: +h.floor.toFixed(1), spurOverFloor: +h.spurOverFloor.toFixed(1), noiseRmsDb: +(20 * Math.log10(F.rms(y.map((v, i) => v - x[i])))).toFixed(2) };
  }
  out.sine60 = res;
  assert.ok(res.noDither.spurOverFloor > 30, "undithered quantisation shows harmonic spurs");
  assert.ok(res.tpdf.spurOverFloor < 3, "TPDF dither leaves no spur above the noise floor");
  // expected TPDF+rounding noise: sqrt(1/4) LSB = -96.33 dBFS (re 1.0 peak)
  assert.ok(Math.abs(res.tpdf.noiseRmsDb - 20 * Math.log10(0.5 / 32768)) < 0.3);
}

// ---- timebase ----------------------------------------------------------------
{
  assert.equal(S.ticksToSamples(1920, 48000, 120, 480), 96000);
  assert.equal(S.ticksToSamples(1, 48000, 94, 480), Math.ceil((48000 * 60) / (94 * 480)));
  const ex = S.ticksToSamplesExact(1, 48000, 94, 480);
  assert.equal(Number(ex.num) / Number(ex.den), (48000 * 60) / (94 * 480));
  // long session: 12 hours at 94 BPM; exact vs naive float accumulation
  const ticks = Math.round((12 * 3600 * 94 * 480) / 60),
    exact = S.ticksToSamples(ticks, 48000, 94, 480, "floor");
  let acc = 0;
  const perStep = (48000 * 60) / (94 * 4);
  for (let i = 0; i < ticks / 120; i++) acc += perStep;
  out.longSession = { ticks, exactSamples: exact, floatAccumSamples: acc, floatDriftSamples: +(acc - exact).toFixed(6) };
  assert.equal(exact, 12 * 3600 * 48000);
  for (const t of [0, 1, 7, 479, 480, 123457, ticks])
    for (const bpm of [40, 94, 97, 240])
      for (const sr of [44100, 48000, 96000]) {
        const s = S.ticksToSamples(t, sr, bpm, 480, "floor");
        assert.ok(S.samplesToTicks(s, sr, bpm, 480, "ceil") <= t + 0 && S.samplesToTicks(S.ticksToSamples(t, sr, bpm, 480), sr, bpm, 480, "floor") >= t - 0 || t === 0);
        assert.equal(S.ticksToSamples(t, sr, bpm, 480, "ceil") - S.ticksToSamples(t, sr, bpm, 480, "floor") <= 1, true);
      }
  assert.deepEqual(S.fpsRational(29.97), [30000, 1001]);
  assert.deepEqual(S.fpsRational(23.976), [24000, 1001]);
  assert.deepEqual(S.fpsRational(59.94), [60000, 1001]);
  assert.deepEqual(S.fpsRational(29.971), [29971, 1000]);
  assert.deepEqual(S.fpsRational(23.98), [1199, 50]);
  assert.deepEqual(S.fpsRational(25), [25, 1]);
  // one hour of 29.97 = 107892.107.. frames; 30000/1001 exact
  assert.equal(S.framesToSamples(30000, 48000, 29.97), 48048000);
  assert.equal(S.samplesToFrames(48048000, 48000, 29.97), 30000);
  assert.equal(S.samplesToFrames(48048000 - 1, 48000, 29.97), 29999);
  assert.equal(S.framesToSamples(24000, 48000, 23.976), 48048000);
  const hour = 3600 * 48000;
  out.ntsc = { framesIn1h_2997: S.samplesToFrames(hour, 48000, 29.97), framesIn1h_23976: S.samplesToFrames(hour, 48000, 23.976) };
  assert.equal(out.ntsc.framesIn1h_2997, 107892);
  assert.equal(out.ntsc.framesIn1h_23976, 86313);
  // 10 h of 29.97 frames round-trip without drift
  for (const f of [0, 1, 1001, 1078921, 29.97 * 36000 | 0]) assert.equal(S.samplesToFrames(S.framesToSamples(f, 48000, 29.97), 48000, 29.97), f);
  assert.equal(S.ticksToFrames(1920, 120, 480, 30), 60);
}

// ---- zero-crossing search -----------------------------------------------------
{
  const n = 4800,
    a = Float32Array.from({ length: n }, (_, i) => 0.5 * Math.sin((2 * Math.PI * 100 * i) / 48000 + 0.3));
  // crossings near i where phase = k*pi: i = (k*pi - .3)/(2pi*100/48000)
  const r = S.snapZero([a], 1000, { back: 200, fwd: 200 });
  assert.ok(r.snapped && Math.abs(a[r.index]) < 0.004, "near-zero sample " + a[r.index]);
  assert.ok(a[r.index + 1] > a[r.index] || a[r.index] > a[r.index - 1], "rising preferred");
  // window with no crossing
  const dc = new Float32Array(1000).fill(0.3);
  assert.equal(S.snapZero([dc], 500, { back: 50, fwd: 50 }).snapped, false);
  // bounds respected
  const b = S.snapZero([a], 1000, { back: 200, fwd: 200, lo: 990, hi: 1010 });
  assert.ok(!b.snapped || (b.index >= 989 && b.index <= 1010));
  // stereo: choose min combined magnitude
  const L = Float32Array.from({ length: 200 }, (_, i) => (i - 100) / 100),
    R2 = Float32Array.from({ length: 200 }, (_, i) => (i - 103) / 100);
  const st = S.snapZero([L, R2], 100, { back: 20, fwd: 20 });
  assert.ok(st.snapped && Math.abs(L[st.index]) + Math.abs(R2[st.index]) <= 0.04);
  // fractionOf maps back exactly under the engine's Math.floor(f*len)
  const r1 = S.rng(3);
  for (let k = 0; k < 20000; k++) {
    const len = 1 + Math.floor(r1() * 5e6),
      idx = Math.floor(r1() * len);
    assert.equal(Math.floor(S.fractionOf(idx, len) * len), idx);
  }
}

// ---- auto-chop on the deterministic 94 BPM loop (or ELI_TEST_WAV) ------------
{
  const fx = F.loop94(48000, 2),
    ch = fx.channels,
    len = ch[0].length;
  const plain = S.chopBuffer(ch, 48000, { snap: false }),
    snapped = S.chopBuffer(ch, 48000),
    mag = (k) => Math.abs(ch[0][k]) + Math.abs(ch[1][k]),
    ms = (n) => (n * 1000) / 48000;
  assert.equal(snapped.cuts.length, plain.cuts.length);
  const rows = plain.indices.map((p, k) => {
    const s = snapped.indices[k],
      onset = S.refineOnset(ch, 48000, p),
      hit = Math.round(Math.round(p / fx.step) * fx.step); // true grid onset of the fixture
    let peak = 0;
    for (let q = onset - 144; q <= onset + 24; q++) peak = Math.max(peak, mag(q));
    const onZero = mag(s) <= 0.25 * peak && S.snapZero(ch, onset, { back: 144, fwd: 24 }).snapped;
    // within the snap window around the refined onset; never more than 0.5 ms into the hit
    assert.ok(s >= onset - 144 - 1 && s <= onset + 24 + 1, "inside 3 ms back / 0.5 ms forward window");
    assert.ok(s <= hit + 24, "transient onset intact");
    return { detectedMsLate: +ms(p - hit).toFixed(2), boundaryMsFromHit: +ms(s - hit).toFixed(2), magBefore: +mag(p).toFixed(4), magAfter: +mag(s).toFixed(4), zero: onZero };
  });
  const z = rows.filter((r) => r.zero);
  for (const r of z) assert.ok(r.magAfter < 0.1, "near-zero sample");
  out.chop94 = { slices: snapped.cuts.length + 1, onZeroCrossing: z.length, noCrossingInWindow: rows.length - z.length, worstDetectedLateMs: Math.max(...rows.map((r) => r.detectedMsLate)), worstSnappedLateMs: Math.max(...rows.map((r) => r.boundaryMsFromHit)), meanMagBefore: +(rows.reduce((a, r) => a + r.magBefore, 0) / rows.length).toFixed(4), meanMagAfterOnZero: +(z.reduce((a, r) => a + r.magAfter, 0) / z.length).toFixed(4), rows };
  assert.ok(z.length >= rows.length / 2);
  assert.deepEqual(S.onsets(ch[0], 48000, 15, 80).length > 0, true);
}

// ---- latency cross-correlation ------------------------------------------------
{
  const sr = 48000,
    train = S.clickTrain(sr, 4, 12000),
    r = S.rng(11);
  for (const delay of [0, 37.25, 211, 1327.5, 4800]) {
    const rec = new Float32Array(train.length + 6000);
    const whole = Math.floor(delay),
      frac = delay - whole;
    for (let i = 0; i < train.length; i++) {
      rec[i + whole] += train[i] * (1 - frac) * 0.3;
      rec[i + whole + 1] += train[i] * frac * 0.3;
    }
    for (let i = 0; i < rec.length; i++) rec[i] += (r() - 0.5) * 0.01;
    const got = S.xcorrLag(train, rec, 0, 5000);
    assert.ok(Math.abs(got.lag - delay) < 0.6, "lag " + got.lag + " vs " + delay);
  }
}

// ---- meter ballistics ---------------------------------------------------------
{
  let m = S.meterStep(null, 0.5, 0);
  m = S.meterStep(m, 1.2, 0.05);
  assert.ok(m.clip && m.hold === 1.2);
  m = S.meterStep(m, 0.1, 1);
  assert.ok(m.clip && m.level < 1.2 && m.level > 0.1);
}

console.log(JSON.stringify(out, null, 1));
console.log("Sound math OK");
