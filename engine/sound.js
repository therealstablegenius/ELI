// ELI sound helpers: pure functions, no DOM, no Web Audio objects.
// Mirrored verbatim into ELI.html (<script id=soundlib>); tests/sound_math.cjs
// checks the mirror. Works as a browser global (ELISound) and as a CommonJS
// module for node tests.
(function (root) {
  "use strict";
  // ---- deterministic PRNG and TPDF dither -------------------------------
  // mulberry32: small, fast, seedable; good enough for dither statistics.
  function rng(seed) {
    let s = seed >>> 0;
    return function () {
      s = (s + 0x6d2b79f5) >>> 0;
      let t = s;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  // Triangular PDF in LSB units, peak +/-1 LSB (sum of two uniform(-.5,.5)).
  function tpdf(r) {
    return r() - r();
  }

  // ---- unified timebase: ticks <-> samples <-> seconds <-> video frames ---
  // samples = ticks * sampleRate * 60 / (bpm * ppqn). Exact rational math via
  // BigInt; callers pick the rounding explicitly, so no remainder is dropped
  // silently. bpm may be a decimal with up to 6 places (scaled to integer).
  const SCALE = 1000000n;
  function big(x, what) {
    if (typeof x === "bigint") return x;
    if (!Number.isFinite(x)) throw RangeError("bad " + what);
    return BigInt(Math.round(x * 1e6));
  }
  function divRound(n, d, mode) {
    if (d < 0n) (n = -n), (d = -d);
    let q = n / d,
      r = n % d;
    if (r < 0n) (q -= 1n), (r += d); // floor
    if (mode === "floor") return q;
    if (mode === "ceil") return r ? q + 1n : q;
    // nearest, ties up (towards +inf), matching Math.round
    return 2n * r >= d ? q + 1n : q;
  }
  // Returns {num, den} exact samples (BigInt) for ticks.
  function ticksToSamplesExact(ticks, sampleRate, bpm, ppqn) {
    if (!Number.isInteger(ticks) || !Number.isInteger(sampleRate) || !Number.isInteger(ppqn))
      throw RangeError("ticks, sampleRate and ppqn must be integers");
    return { num: BigInt(ticks) * BigInt(sampleRate) * 60n * SCALE, den: big(bpm, "bpm") * BigInt(ppqn) };
  }
  function ticksToSamples(ticks, sampleRate, bpm, ppqn, mode = "ceil") {
    const { num, den } = ticksToSamplesExact(ticks, sampleRate, bpm, ppqn);
    return Number(divRound(num, den, mode));
  }
  function samplesToTicks(samples, sampleRate, bpm, ppqn, mode = "floor") {
    if (!Number.isInteger(samples)) throw RangeError("samples must be an integer");
    return Number(
      divRound(BigInt(samples) * big(bpm, "bpm") * BigInt(ppqn), BigInt(sampleRate) * 60n * SCALE, mode),
    );
  }
  function samplesToSeconds(samples, sampleRate) {
    return samples / sampleRate;
  }
  function secondsToSamples(seconds, sampleRate, mode = "round") {
    const x = seconds * sampleRate;
    return mode === "floor" ? Math.floor(x + 1e-9) : mode === "ceil" ? Math.ceil(x - 1e-9) : Math.round(x);
  }
  // Rational frame rates: 29.97 -> 30000/1001, 23.976 -> 24000/1001 etc.
  function fpsRational(fps) {
    if (Array.isArray(fps)) return fps;
    // NTSC aliases: exact n*1000/1001 or its 3-decimal spelling (29.97, 23.976,
    // 47.952, 59.94, 119.88); same rule as core/timebase.py.
    for (const n of [24, 30, 48, 60, 120]) {
      const x = (n * 1000) / 1001;
      if (fps === x || fps === Number(x.toFixed(3)))
        return [n * 1000, 1001];
    }
    let num = Math.round(fps * 1000),
      den = 1000,
      a = num,
      b = den;
    while (b) [a, b] = [b, a % b];
    return [num / a, den / a];
  }
  function framesToSamples(frame, sampleRate, fps, mode = "ceil") {
    const [n, d] = fpsRational(fps);
    return Number(divRound(BigInt(frame) * BigInt(sampleRate) * BigInt(d), BigInt(n), mode));
  }
  function samplesToFrames(samples, sampleRate, fps, mode = "floor") {
    const [n, d] = fpsRational(fps);
    return Number(divRound(BigInt(samples) * BigInt(n), BigInt(sampleRate) * BigInt(d), mode));
  }
  function ticksToFrames(ticks, bpm, ppqn, fps, mode = "floor") {
    const [n, d] = fpsRational(fps);
    return Number(divRound(BigInt(ticks) * 60n * SCALE * BigInt(n), big(bpm, "bpm") * BigInt(ppqn) * BigInt(d), mode));
  }

  // ---- zero-crossing snapping -------------------------------------------
  // channels: array of Float32Array (1 or 2). Returns the sample index in
  // [lo, hi] (inclusive) nearest a zero crossing within [idx-back, idx+fwd],
  // minimising combined channel magnitude, preferring rising crossings.
  // Returns idx unchanged (snapped:false) when the window has no crossing;
  // the engine's micro-fade covers that case.
  function snapZero(channels, idx, o = {}) {
    const a = channels[0],
      b = channels[1] || a,
      n = a.length,
      back = o.back ?? 0,
      fwd = o.fwd ?? 0,
      lo = Math.max(1, o.lo ?? 1, idx - back),
      hi = Math.min(n - 1, o.hi ?? n - 1, idx + fwd);
    let best = -1,
      score = Infinity;
    const mag = (j) => Math.abs(a[j]) + (b === a ? Math.abs(a[j]) : Math.abs(b[j]));
    // A candidate is any sample where either channel (or their sum) changes
    // sign; score is the combined magnitude at the closer side of the crossing.
    const cross = (c, j) => (c[j - 1] <= 0 && c[j] > 0 ? 1 : c[j - 1] >= 0 && c[j] < 0 ? -1 : c[j] === 0 ? 1 : 0);
    for (let j = lo; j <= hi; j++) {
      const mid = (a[j - 1] + b[j - 1] <= 0 && a[j] + b[j] > 0) ? 1 : (a[j - 1] + b[j - 1] >= 0 && a[j] + b[j] < 0) ? -1 : 0,
        dir = mid || cross(a, j) || cross(b, j);
      if (!dir) continue;
      let k = j;
      if (j - 1 >= lo && mag(j - 1) < mag(j)) k = j - 1;
      const s = mag(k) * (dir > 0 ? 1 : 1.25) + (Math.abs(k - idx) / (back + fwd + 1)) * 1e-6;
      if (s < score) (score = s), (best = k);
    }
    if (best < 0) return { index: idx, snapped: false, magnitude: idx < n ? mag(idx) : 0 };
    return { index: best, snapped: true, magnitude: mag(best) };
  }
  // Fraction for a sample index that the engine maps back exactly:
  // Math.floor(f * len) === idx.
  function fractionOf(idx, len) {
    if (idx <= 0) return 0;
    if (idx >= len) return 1;
    let f = idx / len;
    if (Math.floor(f * len) < idx) f = (idx + 1e-7) / len;
    if (Math.floor(f * len) > idx) f = (idx - 1e-7) / len;
    return f;
  }
  // Snap a cut at fraction x. neighbours: other cut fractions (never cross).
  // For slice starts we search further backwards than forwards so transient
  // onsets stay intact.
  function snapCut(channels, sampleRate, x, neighbours = [], o = {}) {
    const n = channels[0].length,
      idx = Math.round(x * n),
      back = Math.round(((o.backMs ?? 3) * sampleRate) / 1000),
      fwd = Math.round(((o.fwdMs ?? 0.5) * sampleRate) / 1000),
      guard = Math.max(1, Math.round(sampleRate / 1000));
    let lo = 1,
      hi = n - 1;
    for (const y of neighbours) {
      const k = Math.round(y * n);
      if (k < idx) lo = Math.max(lo, k + guard);
      else if (k > idx) hi = Math.min(hi, k - guard);
    }
    const at = o.refine ? Math.min(hi, Math.max(lo, refineOnset(channels, sampleRate, idx))) : idx,
      r = snapZero(channels, at, { back, fwd, lo, hi });
    return { ...r, fraction: r.snapped || at !== idx ? fractionOf(r.index, n) : x, original: idx, onset: at };
  }

  // Refine a 10 ms detector frame to the transient start: first 1 ms window
  // (hop 0.5 ms) in [i - 10 ms, i + 10 ms] whose differentiated level passes
  // 25% of the way from the quietest earlier window to the peak.
  function refineOnset(channels, sampleRate, idx) {
    const a = channels[0],
      b = channels[1] || a,
      w = Math.max(8, Math.round(sampleRate / 1000)),
      hop = w >> 1,
      frame = Math.round(sampleRate * 0.01),
      from = Math.max(0, idx - frame),
      to = Math.min(a.length - w, idx + frame),
      e = [];
    for (let k = from; k <= to; k += hop) {
      let s = 0;
      // first difference: emphasises the attack over sustained low end
      for (let i = Math.max(1, k); i < k + w; i++) {
        const da = a[i] - a[i - 1],
          db = b[i] - b[i - 1];
        s += da * da + db * db;
      }
      e.push(Math.sqrt(s / w));
    }
    if (e.length < 3) return idx;
    let peak = 0,
      at = 0;
    for (let k = 0; k < e.length; k++) if (e[k] > peak) (peak = e[k]), (at = k);
    const base = Math.min(...e.slice(0, Math.max(1, at))),
      gate = base + 0.25 * (peak - base);
    for (let k = 0; k <= at; k++) if (e[k] > gate) return from + Math.max(0, k - 1) * hop + hop;
    return idx;
  }
  // ---- onset detection (same algorithm as ELI's original autoCut) ---------
  // Returns candidate fractions strongest first: [[strength, fraction], ...].
  function onsets(channel, sampleRate, sensitivity, gapMs) {
    const a = channel,
      n = Math.round(sampleRate * 0.01),
      peaks = [];
    let prev = 0;
    for (let i = 0; i < a.length; i += n) {
      let energy = 0;
      for (let j = i; j < i + n && j < a.length; j++) energy += a[j] * a[j];
      const v = Math.sqrt(energy / n);
      if (
        v > sensitivity / 500 &&
        v > prev * 1.7 &&
        i >= (gapMs * sampleRate) / 1000 &&
        a.length - i >= (gapMs * sampleRate) / 1000
      )
        peaks.push([v - prev, i / a.length]);
      prev = 0.65 * prev + 0.35 * v;
    }
    return peaks.sort((x, y) => y[0] - x[0]);
  }
  // Same acceptance rules as ELI's mark(): (0.001, 0.999), <=15 cuts,
  // > 0.001 apart, and gap ms apart for detected onsets.
  function accept(cuts, x) {
    return x > 0.001 && x < 0.999 && cuts.length < 15 && cuts.every((y) => Math.abs(y - x) > 0.001);
  }
  function channelsOf(buf) {
    if (Array.isArray(buf)) return buf;
    const out = [];
    for (let j = 0; j < Math.min(2, buf.numberOfChannels); j++) out.push(buf.getChannelData(j));
    return out;
  }
  // Full auto-chop: returns {cuts, indices, snapped}. opts.snap defaults true.
  function chopBuffer(buf, sampleRate, o = {}) {
    const ch = channelsOf(buf),
      sr = sampleRate || buf.sampleRate,
      dur = ch[0].length / sr,
      gap = o.gap ?? 80,
      cuts = [];
    let snapped = 0;
    for (const [, x0] of onsets(ch[0], sr, o.sensitivity ?? 15, gap)) {
      if (!cuts.every((y) => Math.abs(y - x0) * dur >= gap / 1000)) continue;
      let x = x0;
      if (o.snap !== false) {
        const r = snapCut(ch, sr, x0, cuts, { refine: true, ...o });
        x = r.fraction;
        snapped += r.snapped;
      }
      if (accept(cuts, x)) {
        cuts.push(x);
        cuts.sort((p, q) => p - q);
      }
    }
    return { cuts, indices: cuts.map((x) => Math.floor(x * ch[0].length)), snapped };
  }

  // ---- fades for destructive edits ------------------------------------
  // In-place raised-cosine fade in at [start, start+len) / out ending at end.
  function fadeIn(data, start, len) {
    for (let i = 0; i < len && start + i < data.length; i++)
      data[start + i] *= 0.5 - 0.5 * Math.cos((Math.PI * i) / len);
  }
  function fadeOut(data, end, len) {
    for (let i = 0; i < len && end - 1 - i >= 0; i++)
      data[end - 1 - i] *= 0.5 - 0.5 * Math.cos((Math.PI * i) / len);
  }

  // ---- levels -----------------------------------------------------------
  function peakOf(channels) {
    let p = 0;
    for (const c of channels) for (let i = 0; i < c.length; i++) {
      const v = c[i] < 0 ? -c[i] : c[i];
      if (v > p) p = v;
    }
    return p;
  }
  function dbfs(x) {
    return x > 0 ? 20 * Math.log10(x) : -Infinity;
  }
  // Meter ballistics: instantaneous peak, 20 dB/s fall, clip hold until reset.
  function meterStep(m, peak, dt) {
    m = m || { level: 0, hold: 0, clip: false, holdAge: 0 };
    const fall = Math.pow(10, (-20 * dt) / 20);
    m.level = Math.max(peak, m.level * fall);
    if (peak >= m.hold || (m.holdAge += dt) > 1.5) (m.hold = peak), (m.holdAge = 0);
    if (peak >= 1) m.clip = true;
    return m;
  }

  // ---- latency calibration ----------------------------------------------
  // Cross-correlate recorded signal with a reference click train; returns the
  // lag (fractional samples, parabolic interpolation) maximising correlation,
  // searching lags in [minLag, maxLag].
  function xcorrLag(ref, rec, minLag, maxLag) {
    let best = minLag,
      bestV = -Infinity;
    const vals = new Float64Array(maxLag - minLag + 1);
    const nz = [];
    for (let i = 0; i < ref.length; i++) if (ref[i] !== 0) nz.push(i);
    for (let lag = minLag; lag <= maxLag; lag++) {
      let s = 0;
      for (const i of nz) {
        const j = i + lag;
        if (j >= 0 && j < rec.length) s += ref[i] * rec[j];
      }
      vals[lag - minLag] = s;
      if (s > bestV) (bestV = s), (best = lag);
    }
    const k = best - minLag;
    let frac = 0;
    if (k > 0 && k < vals.length - 1) {
      const y0 = vals[k - 1],
        y1 = vals[k],
        y2 = vals[k + 1],
        d = y0 - 2 * y1 + y2;
      if (d < 0) frac = (0.5 * (y0 - y2)) / d;
    }
    let energy = 0;
    for (const i of nz) energy += ref[i] * ref[i];
    return { lag: best + frac, score: bestV / (energy || 1) };
  }
  // Click train used by calibration: n clicks, spacing samples apart.
  function clickTrain(sampleRate, count, spacing) {
    const len = Math.round(sampleRate * 0.002),
      out = new Float32Array(spacing * count + len),
      r = rng(7);
    for (let c = 0; c < count; c++)
      for (let i = 0; i < len; i++)
        out[c * spacing + i] = 0.5 * (r() * 2 - 1) * (1 - i / len); // decaying noise burst
    return out;
  }

  const api = {
    rng, tpdf,
    ticksToSamplesExact, ticksToSamples, samplesToTicks, samplesToSeconds, secondsToSamples,
    fpsRational, framesToSamples, samplesToFrames, ticksToFrames,
    snapZero, fractionOf, snapCut, refineOnset, onsets, accept, chopBuffer,
    fadeIn, fadeOut, peakOf, dbfs, meterStep, xcorrLag, clickTrain,
  };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.ELISound = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
