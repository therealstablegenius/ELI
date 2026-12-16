// Deterministic test material and analysis helpers shared by
// tests/sound_math.cjs (node) and tests/sound_quality.py (browser).
(function (root) {
  "use strict";
  function rng(seed) {
    let s = seed >>> 0;
    return () => {
      s = (Math.imul(1664525, s) + 1013904223) >>> 0;
      return s / 4294967296;
    };
  }
  // Two-bar 94 BPM stereo loop: kick/snare/hat on a 16th grid over a
  // sustained detuned bass + pad so every cut point lands in live signal.
  function loop94(sampleRate = 48000, bars = 2) {
    const bpm = 94,
      step = (60 / bpm / 4) * sampleRate,
      len = Math.round(step * 16 * bars),
      L = new Float32Array(len),
      R = new Float32Array(len),
      r = rng(94);
    const kick = [0, 6, 10],
      snare = [4, 12],
      hat = [0, 2, 4, 6, 8, 10, 12, 14];
    for (let i = 0; i < len; i++) {
      const t = i / sampleRate,
        bass = 0.18 * Math.sin(2 * Math.PI * 55 * t) + 0.06 * Math.sin(2 * Math.PI * 110.7 * t + 1),
        pad = 0.05 * Math.sin(2 * Math.PI * 220 * t + 0.3);
      L[i] = bass + pad;
      R[i] = bass + 0.05 * Math.sin(2 * Math.PI * 221.3 * t + 0.9);
    }
    const hitAt = (s, fn, dur) => {
      const at = Math.round(s * step);
      for (let k = 0; k < dur * sampleRate && at + k < len; k++) {
        const [l, rr] = fn(k / sampleRate);
        L[at + k] += l;
        R[at + k] += rr;
      }
    };
    for (let b = 0; b < bars; b++) {
      for (const s of kick)
        hitAt(b * 16 + s, (t) => {
          const v = 0.7 * Math.sin(2 * Math.PI * (50 * t + 30 * (1 - Math.exp(-40 * t)))) * Math.exp(-9 * t);
          return [v, v];
        }, 0.35);
      for (const s of snare)
        hitAt(b * 16 + s, (t) => {
          const e = Math.exp(-18 * t),
            n = (r() * 2 - 1) * 0.35 * e,
            tone = 0.2 * Math.sin(2 * Math.PI * 190 * t) * e;
          return [n + tone, 0.9 * n + tone];
        }, 0.2);
      for (const s of hat)
        hitAt(b * 16 + s, (t) => {
          const n = (r() * 2 - 1) * 0.12 * Math.exp(-60 * t);
          return [n, -n];
        }, 0.06);
    }
    return { channels: [L, R], sampleRate, bpm, step, onsets: [...new Set([...kick, ...snare, ...hat])].sort((a, b) => a - b) };
  }
  // Minimal WAV reader for PCM16/24 and IEEE float32. o.chromium models
  // Chromium's decodeAudioData for 16-bit (positive /32767, negative /32768).
  function readWav(buf, opt = {}) {
    const v = new DataView(buf instanceof ArrayBuffer ? buf : buf.buffer, buf.byteOffset || 0, buf.byteLength);
    const tag = (o) => String.fromCharCode(v.getUint8(o), v.getUint8(o + 1), v.getUint8(o + 2), v.getUint8(o + 3));
    if (tag(0) !== "RIFF" || tag(8) !== "WAVE") throw Error("not WAV");
    let o = 12,
      fmt = null,
      fact = null,
      data = null;
    while (o + 8 <= v.byteLength) {
      const id = tag(o),
        size = v.getUint32(o + 4, true);
      if (id === "fmt ") fmt = { format: v.getUint16(o + 8, true), channels: v.getUint16(o + 10, true), rate: v.getUint32(o + 12, true), byteRate: v.getUint32(o + 16, true), align: v.getUint16(o + 20, true), bits: v.getUint16(o + 22, true), size };
      if (id === "fact") fact = v.getUint32(o + 8, true);
      if (id === "data") data = { at: o + 8, size };
      o += 8 + size + (size & 1);
    }
    const n = fmt.channels,
      bytes = fmt.bits / 8,
      frames = data.size / (n * bytes),
      ch = Array.from({ length: n }, () => new Float64Array(frames)),
      ints = Array.from({ length: n }, () => new Int32Array(frames));
    for (let i = 0; i < frames; i++)
      for (let c = 0; c < n; c++) {
        const at = data.at + (i * n + c) * bytes;
        if (fmt.format === 3) ch[c][i] = v.getFloat32(at, true);
        else if (fmt.bits === 16) (ints[c][i] = v.getInt16(at, true)), (ch[c][i] = opt.chromium && ints[c][i] > 0 ? Math.fround(ints[c][i] / 32767) : ints[c][i] / 32768);
        else if (fmt.bits === 24) {
          const q = v.getUint8(at) | (v.getUint8(at + 1) << 8) | (v.getInt8(at + 2) << 16);
          ints[c][i] = q;
          ch[c][i] = q / 8388608;
        }
      }
    return { fmt, fact, frames, channels: ch, ints, headerBytes: data.at };
  }
  // Power spectrum (dB re full-scale sine) with a 4-term Blackman-Harris window.
  function spectrum(x, n) {
    n = n || 1 << Math.floor(Math.log2(x.length));
    const re = new Float64Array(n),
      im = new Float64Array(n);
    let wsum = 0;
    for (let i = 0; i < n; i++) {
      const p = (2 * Math.PI * i) / (n - 1),
        w = 0.35875 - 0.48829 * Math.cos(p) + 0.14128 * Math.cos(2 * p) - 0.01168 * Math.cos(3 * p);
      re[i] = x[i] * w;
      wsum += w;
    }
    for (let i = 1, j = 0; i < n; i++) {
      let bit = n >> 1;
      for (; j & bit; bit >>= 1) j ^= bit;
      j ^= bit;
      if (i < j) [re[i], re[j]] = [re[j], re[i]];
    }
    for (let len = 2; len <= n; len <<= 1) {
      const a = (-2 * Math.PI) / len,
        wr = Math.cos(a),
        wi = Math.sin(a);
      for (let i = 0; i < n; i += len) {
        let cr = 1,
          ci = 0;
        for (let k = 0; k < len / 2; k++) {
          const ur = re[i + k],
            ui = im[i + k],
            vr = re[i + k + len / 2] * cr - im[i + k + len / 2] * ci,
            vi = re[i + k + len / 2] * ci + im[i + k + len / 2] * cr;
          re[i + k] = ur + vr;
          im[i + k] = ui + vi;
          re[i + k + len / 2] = ur - vr;
          im[i + k + len / 2] = ui - vi;
          const t = cr * wr - ci * wi;
          ci = cr * wi + ci * wr;
          cr = t;
        }
      }
    }
    const db = new Float64Array(n / 2);
    for (let k = 0; k < n / 2; k++) {
      const mag = (2 * Math.hypot(re[k], im[k])) / wsum;
      db[k] = 20 * Math.log10(mag + 1e-30);
    }
    return db;
  }
  // Harmonic spurs (2..10) vs median noise floor for a sine at f0.
  // Welch average (50% overlap) to keep the noise-floor estimate stable.
  function welch(x, n) {
    const acc = new Float64Array(n / 2);
    let count = 0;
    for (let at = 0; at + n <= x.length; at += n / 2, count++) {
      const db = spectrum(x.subarray(at, at + n), n);
      for (let k = 0; k < acc.length; k++) acc[k] += 10 ** (db[k] / 10);
    }
    return acc.map((p) => 10 * Math.log10(p / count + 1e-300));
  }
  function harmonics(x, sampleRate, f0, n = 16384) {
    const db = welch(x, n),
      N = db.length * 2,
      bin = (f) => Math.round((f * N) / sampleRate),
      peakNear = (k) => Math.max(...[-3, -2, -1, 0, 1, 2, 3].map((d) => db[k + d] ?? -300)),
      harm = [];
    for (let h = 2; h <= 10 && f0 * h < sampleRate / 2 - 200; h++) harm.push(peakNear(bin(f0 * h)));
    const mask = new Set();
    for (let h = 1; h <= 10; h++) for (let d = -8; d <= 8; d++) mask.add(bin(f0 * h) + d);
    const rest = [];
    for (let k = 10; k < db.length; k++) if (!mask.has(k)) rest.push(db[k]);
    rest.sort((a, b) => a - b);
    const floor = rest[rest.length >> 1];
    return { fundamental: peakNear(bin(f0)), worstSpur: Math.max(...harm), spurs: harm, floor, spurOverFloor: Math.max(...harm) - floor };
  }
  function rms(x) {
    let s = 0;
    for (let i = 0; i < x.length; i++) s += x[i] * x[i];
    return Math.sqrt(s / x.length);
  }
  const api = { rng, loop94, readWav, spectrum, welch, harmonics, rms };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.ELIFixture = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
