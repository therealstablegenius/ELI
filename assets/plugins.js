/* ELI Plugins: 100 built-in instruments and effects, all synthesized/processed by this file with Web Audio.
 * Original designs only: no third-party code, samples, impulse responses or plugin formats.
 * Loading this file only defines window.ELIPlugins; nothing runs until mount().
 *
 * window.ELIPlugins = { catalog, mount(container, host), unmount(), printTarget(offlineCtx) }
 *   catalog            Promise of the public catalog (assets/plugins/catalog.json) once mount() ran, else null.
 *   printTarget(c)     Synchronously builds the live master-insert chain inside offline context c and returns its
 *                      input node (its output is already connected to c.destination), or null when no insert is active
 *                      or printing is off. renderAudio() connects the beat engine to it so WAV/WebM exports match.
 *
 * Host API passed to mount(container, host). All functions are synchronous unless noted.
 *   host.ctx()                  -> AudioContext (creates/resumes the app context)
 *   host.cloud()                -> boolean, true on the Cloudflare edition (eli-cloud meta); badges also show when !entitled()
 *   host.entitled()             -> boolean, Studio unlocked (always true on the desktop edition)
 *   host.openPlans()            -> opens the Plans dialog
 *   host.say(text)              -> status line (plain text)
 *   host.asset(path)            -> URL for assets/<path> (hashed in the cloud build)
 *   host.fetchPack()            -> Promise<{plugins:{id:{engine,fixed,params}}}> Studio definitions (GET /api/pack in
 *                                  the cloud, assets/plugins/studio.json locally); rejects when not entitled
 *   host.bpm()                  -> number, project tempo
 *   host.track()                -> number, active track index
 *   host.selectedPad()          -> 0..15 on the active track
 *   host.getPadBuffer(i)        -> AudioBuffer|null, the full audio of pad i on the active track
 *   host.padInfo(i)             -> {name, start, end} (start/end are 0..1 trim points)
 *   host.checkpoint()           -> one-level undo snapshot of the active track (the app's Undo button restores it)
 *   host.setPad(i, buf, name, group?) -> puts a new sample on pad i with fresh pad defaults (like Sound lab);
 *                                  group 0 disables the default hat choke for melodic pads
 *   host.updatePad(i, buf, name, start, end) -> replaces pad i's audio keeping its mix settings
 *   host.commit()               -> sends new buffers to the engine, redraws pads, marks the project changed
 *   host.insertMaster(node|null)-> routes the beat engine output into node instead of ctx.destination (null restores)
 */
(() => {
  'use strict'
  if (window.ELIPlugins) return
  const SR = 44100, HEAD = 0.708 // -3 dBFS peak target for instruments
  const clamp = (x, a, b) => Math.min(b, Math.max(a, x))
  const NOTE = ['C', 'C#', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B']
  const SCALES = { Chromatic: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11], Major: [0, 2, 4, 5, 7, 9, 11], Minor: [0, 2, 3, 5, 7, 8, 10], Pentatonic: [0, 3, 5, 7, 10] }
  const OCT = { '808 & sub': 1, 'Synth bass': 1, Lead: 4, 'Bells & mallets': 4 }
  const hz = (m) => 440 * 2 ** ((m - 69) / 12)
  const tick = () => new Promise((r) => setTimeout(r, 0))
  function rng(seed) { let s = seed >>> 0 || 1; return () => ((s = (Math.imul(1664525, s) + 1013904223) >>> 0) / 2147483648) - 1 }

  // ---------- shared DSP helpers ----------
  const curves = new Map()
  // Static nonlinearities for WaveShaperNode (always used with oversample '4x' to control aliasing).
  function curve(kind, amt, bits) {
    const key = kind + amt.toFixed(3) + (bits || 0)
    if (curves.has(key)) return curves.get(key)
    const n = kind === 'crush' ? 8193 : 2049, a = new Float32Array(n), k = 1 + amt * 14
    for (let i = 0; i < n; i++) {
      const x = (i / (n - 1)) * 2 - 1
      a[i] = kind === 'hard' ? clamp(x * (1 + amt * 19), -1, 1)
        : kind === 'fold' ? Math.sin(x * (1 + amt * 5) * Math.PI / 2)
          : kind === 'crush' ? Math.round(x * 2 ** ((bits || 8) - 1)) / 2 ** ((bits || 8) - 1)
            : kind === 'loop' ? Math.tanh((1 + amt * 3) * x) / (1 + amt * 3)
            : kind === 'tube' ? (Math.tanh(k * (x + 0.2 * amt)) - Math.tanh(k * 0.2 * amt)) / Math.tanh(k)
              : Math.tanh(k * x) / Math.tanh(k)
    }
    // level match: RMS of a -12 dBFS sine through the curve equals its input RMS
    let si = 0, so = 0
    for (let j = 0; j < 256; j++) {
      const x = 0.25 * Math.sin((j / 256) * 2 * Math.PI), p = (x + 1) / 2 * (n - 1), i0 = Math.floor(p), y = a[i0] + (a[Math.min(n - 1, i0 + 1)] - a[i0]) * (p - i0)
      si += x * x; so += y * y
    }
    const out = { curve: a, comp: kind === 'loop' ? 1 : Math.sqrt(si / Math.max(so, 1e-9)) }
    curves.set(key, out)
    return out
  }
  function shaper(c, kind, amt, bits) {
    const s = c.createWaveShaper(), cv = curve(kind, amt, bits), g = c.createGain()
    s.curve = cv.curve; s.oversample = '4x'; g.gain.value = cv.comp; s.connect(g)
    return { input: s, output: g }
  }
  const noiseCache = new Map()
  function noise(c, secs, seed = 7, ch = 1) {
    const key = c.sampleRate + ':' + secs + ':' + seed + ':' + ch
    let data = noiseCache.get(key)
    if (!data) {
      data = []
      for (let j = 0; j < ch; j++) { const r = rng(seed + j * 101), a = new Float32Array(Math.ceil(secs * c.sampleRate)); for (let i = 0; i < a.length; i++) a[i] = r(); data.push(a) }
      noiseCache.set(key, data)
    }
    const b = c.createBuffer(ch, data[0].length, c.sampleRate)
    data.forEach((a, j) => b.copyToChannel(a, j))
    return b
  }
  function src(c, buf, loop) { const s = c.createBufferSource(); s.buffer = buf; s.loop = !!loop; return s }
  function osc(c, type, f, t0 = 0) { const o = c.createOscillator(); if (typeof type === 'string') o.type = type; else o.setPeriodicWave(type); o.frequency.value = f; o.start(t0); return o }
  function gain(c, v = 1) { const g = c.createGain(); g.gain.value = v; return g }
  function biquad(c, type, f, q = 0.7, g = 0) { const b = c.createBiquadFilter(); b.type = type; b.frequency.value = clamp(f, 10, c.sampleRate * 0.45); b.Q.value = q; b.gain.value = g; return b }
  function lfo(c, rate, depth, target, type = 'sine', t0 = 0) { const o = osc(c, type, rate, t0), g = gain(c, depth); o.connect(g).connect(target); return o }
  // attack-decay-sustain-release on an AudioParam; returns the time the envelope is effectively silent
  function adsr(p, a, d, s, r, gate, peak = 1) {
    gate = Math.max(gate, a + 0.005)
    p.setValueAtTime(0, 0); p.linearRampToValueAtTime(peak, a)
    p.setTargetAtTime(peak * s, a, Math.max(0.005, d / 3))
    p.setTargetAtTime(0, gate, Math.max(0.005, r / 3))
    return gate + r * 2
  }
  function burst(c, out, type, f, q, dur, level, t0 = 0, seed = 3, attack = 0.0008) {
    const s = src(c, noise(c, Math.max(0.05, dur * 1.6 + 0.02), seed)), b = biquad(c, type, f, q), g = gain(c, 0)
    g.gain.setValueAtTime(0, t0); g.gain.linearRampToValueAtTime(level, t0 + attack); g.gain.setTargetAtTime(0, t0 + attack, Math.max(0.001, dur / 5))
    s.connect(b).connect(g).connect(out); s.start(t0)
    return t0 + dur * 1.3
  }
  function tone(c, out, f0, f1, pt, ad, level, type = 'sine', t0 = 0) {
    const o = osc(c, type, f0, t0), g = gain(c, 0)
    o.frequency.setValueAtTime(f0, t0); if (f1 !== f0) o.frequency.exponentialRampToValueAtTime(Math.max(1, f1), t0 + Math.max(0.001, pt))
    g.gain.setValueAtTime(0, t0); g.gain.linearRampToValueAtTime(level, t0 + 0.001); g.gain.setTargetAtTime(0, t0 + 0.001, Math.max(0.002, ad / 5))
    o.connect(g).connect(out)
    return t0 + ad * 1.3
  }
  function metal(c, out, base, ad, hp, level, t0 = 0) {
    const sum = gain(c, 0.25), bp = biquad(c, 'bandpass', 10000, 0.8), h = biquad(c, 'highpass', hp, 0.7), g = gain(c, 0)
    for (const r of [1, 1.48, 1.8, 2.55, 2.63, 3.9]) osc(c, 'square', base * r, t0).connect(sum)
    g.gain.setValueAtTime(0, t0); g.gain.linearRampToValueAtTime(level, t0 + 0.0008); g.gain.setTargetAtTime(0, t0 + 0.001, Math.max(0.002, ad / 5))
    sum.connect(bp).connect(h).connect(g).connect(out)
    return t0 + ad * 1.3
  }
  // tables for the wavetable engine: harmonic amplitudes for a note at f (band-limited below 18 kHz)
  const FORMANTS = { formantA: [[700, 1], [1220, 0.6], [2600, 0.25]], formantO: [[450, 1], [800, 0.6], [2830, 0.15]], formantE: [[400, 1], [2300, 0.5], [3000, 0.3]] }
  function table(c, name, f) {
    const H = clamp(Math.floor(18000 / f), 1, 96), re = new Float32Array(H + 1), im = new Float32Array(H + 1)
    for (let n = 1; n <= H; n++) {
      let a = 0
      if (name === 'sine') a = n === 1 ? 1 : 0
      else if (name === 'tri') a = n % 2 ? (((n - 1) / 2) % 2 ? -1 : 1) / (n * n) : 0
      else if (name === 'saw') a = 1 / n
      else if (name === 'square') a = n % 2 ? 1 / n : 0
      else if (name === 'pulse12' || name === 'pulse25') { const w = name === 'pulse12' ? 0.125 : 0.25; re[n] = Math.sin(Math.PI * n * w) / n; continue }
      else if (name === 'buzz') a = 1 / Math.sqrt(n)
      else if (name === 'hollow') a = n % 2 ? 0.3 / n : 1 / n
      else if (name === 'glass') a = [1, 2, 4, 7, 11, 16].includes(n) ? 1 / Math.sqrt(n) : 0
      else if (FORMANTS[name]) { a = 0.04 / n; for (const [F, G] of FORMANTS[name]) a += G * Math.exp(-(((n * f - F) / (90 + F * 0.08)) ** 2)) }
      im[n] = a
    }
    return c.createPeriodicWave(re, im)
  }

  // ---------- instrument engines ----------
  // Each engine: len(v) -> seconds to render, build(c, v, f, out), optional stereo(v)
  const INST = {
    boom: {
      len: (v) => 0.003 + (v.hold || 0) + (v.decay || 1) * 1.4 + (v.glideTime || 0.04),
      build(c, v, f, out) {
        const o = osc(c, v.wave || 'sine', f), a = gain(c, 0), h = 0.003 + (v.hold || 0)
        o.frequency.setValueAtTime(f * 2 ** ((v.glide || 0) / 12), 0)
        o.frequency.exponentialRampToValueAtTime(f, Math.max(0.005, v.glideTime || 0.04))
        a.gain.setValueAtTime(0, 0); a.gain.linearRampToValueAtTime(1, 0.003); a.gain.setValueAtTime(1, h); a.gain.setTargetAtTime(0, h, (v.decay || 1) / 4.5)
        const sh = shaper(c, 'tanh', v.drive || 0), lp = biquad(c, 'lowpass', v.tone || 8000, 0.5)
        o.connect(a).connect(sh.input); sh.output.connect(lp).connect(out)
        if (v.click) burst(c, sh.input, 'highpass', 1800, 0.7, 0.012, v.click * 0.6)
      },
    },
    analog: {
      len: (v) => Math.max(v.len || 1, v.attack || 0) + (v.release ?? 0.2) * 2 + 0.03,
      stereo: (v) => (v.spread || 0) > 0 && (v.unison || 1) > 1,
      build(c, v, f, out) {
        const waves = v.waves || ['sawtooth'], U = v.unison || 1, det = v.detune || 0, mix = gain(c, 0.6 / Math.sqrt(U * waves.length))
        const vib = gain(c, 0); vib.gain.setValueAtTime(0, 0); vib.gain.linearRampToValueAtTime(v.vib || 0, 0.4)
        if (v.vib) lfo(c, v.vibRate || 5, 1, vib)
        for (let u = 0; u < U; u++) waves.forEach((w, j) => {
          const o = osc(c, w, f), s = U > 1 ? 2 * u / (U - 1) - 1 : 0
          o.detune.value = det * s + (j ? det * 0.31 : 0)
          vib.connect(o.detune)
          if (U > 1 && v.spread) { const p = c.createStereoPanner(); p.pan.value = v.spread * s; o.connect(p).connect(mix) } else o.connect(mix)
        })
        if (v.sub) osc(c, 'square', f / 2).connect(gain(c, v.sub * 0.35)).connect(mix)
        if (v.noise) { const ns = src(c, noise(c, 2, 11), true); ns.connect(gain(c, v.noise)).connect(mix); ns.start(0) }
        const flt = biquad(c, 'lowpass', v.cutoff || 2000, v.reso ?? 0.7), env = (v.envAmt || 0) * 1200, at = Math.max(0.002, v.attack || 0.003)
        flt.detune.setValueAtTime(0, 0); flt.detune.linearRampToValueAtTime(env, at); flt.detune.setTargetAtTime(0, at, Math.max(0.005, (v.fdecay || 0.3) / 3))
        if (v.lfoDepth) lfo(c, v.lfoRate || 2, v.lfoDepth * 1200, flt.detune)
        const amp = gain(c, 0)
        adsr(amp.gain, at, v.decay ?? 0.3, v.sustain ?? 0.8, v.release ?? 0.2, v.len || 1)
        const sh = shaper(c, 'tanh', v.drive || 0)
        mix.connect(flt).connect(sh.input); sh.output.connect(amp).connect(out)
      },
    },
    fm: {
      len: (v) => Math.max(v.len || 1, v.attack || 0) + (v.release ?? 0.3) * 2 + 0.03,
      stereo: (v) => (v.detune || 0) > 0,
      build(c, v, f, out) {
        f *= 2 ** (v.octave || 0)
        const m = osc(c, 'sine', f * (v.ratio || 1)), mg = gain(c, 0), pk = (v.index || 0) * f * (v.ratio || 1)
        mg.gain.setValueAtTime(pk, 0); mg.gain.setTargetAtTime(pk * (v.isus ?? 0.2), 0.001, Math.max(0.005, (v.idecay || 0.5) / 3))
        m.connect(mg)
        let m2g
        if (v.index2) {
          const m2 = osc(c, 'sine', f * (v.ratio2 || 2)), p2 = v.index2 * f * (v.ratio2 || 2); m2g = gain(c, 0)
          m2g.gain.setValueAtTime(p2, 0); m2g.gain.setTargetAtTime(p2 * 0.3, 0.001, Math.max(0.005, (v.idecay || 0.5) / 2))
          m2.connect(m2g)
        }
        const carriers = [[0, 0]]
        if (v.detune) carriers.splice(0, 1, [-v.detune / 2, -0.6], [v.detune / 2, 0.6])
        const sum = gain(c, 0.5 / Math.sqrt(carriers.length)), vib = gain(c, v.vib || 0)
        if (v.vib) lfo(c, v.vibRate || 5, 1, vib)
        vib.connect(m.detune)
        for (const [d, pan] of carriers) {
          const o = osc(c, 'sine', f); o.detune.value = d; mg.connect(o.frequency); m2g?.connect(o.frequency); vib.connect(o.detune)
          if (pan) { const p = c.createStereoPanner(); p.pan.value = pan; o.connect(p).connect(sum) } else o.connect(sum)
        }
        const trem = gain(c, 1 - (v.tremDepth || 0) / 2)
        if (v.trem && v.tremDepth) lfo(c, v.trem, v.tremDepth / 2, trem.gain)
        const amp = gain(c, 0), sh = shaper(c, 'tanh', v.drive || 0), lp = biquad(c, 'lowpass', v.tone || 12000, 0.5)
        adsr(amp.gain, Math.max(0.002, v.attack || 0.003), v.decay ?? 1, v.sustain ?? 0.5, v.release ?? 0.3, v.len || 1)
        sum.connect(trem).connect(sh.input); sh.output.connect(lp).connect(amp).connect(out)
      },
    },
    organ: {
      len: (v) => Math.max(v.len || 1, v.attack || 0) + (v.release ?? 0.1) * 2 + 0.03,
      build(c, v, f, out) {
        const H = [1, 3, 2, 4, 6, 8, 10, 12, 16], bars = v.bars || [8, 8, 8], re = new Float32Array(17), im = new Float32Array(17)
        bars.forEach((b, i) => { if (H[i] * f / 2 < 18000) im[H[i]] += (b / 8) * (i >= 4 ? v.bright ?? 1 : 1) })
        const o = osc(c, c.createPeriodicWave(re, im), f / 2), sum = gain(c, 0.45), vib = gain(c, v.vib || 0)
        if (v.vib) lfo(c, v.vibRate || 6, 1, vib)
        vib.connect(o.detune); o.connect(sum)
        if (v.perc) { const p = osc(c, 'sine', f * (v.percHarm || 3)), pg = gain(c, 0); pg.gain.setValueAtTime(0, 0); pg.gain.linearRampToValueAtTime(v.perc * 0.35, 0.002); pg.gain.setTargetAtTime(0, 0.002, 0.07); p.connect(pg).connect(sum) }
        if (v.click) burst(c, sum, 'bandpass', 2500, 0.8, 0.006, v.click * 0.25)
        const amp = gain(c, 0), sh = shaper(c, 'tanh', v.drive || 0)
        adsr(amp.gain, Math.max(0.003, v.attack || 0.005), 0.1, 1, v.release ?? 0.1, v.len || 1)
        sum.connect(sh.input); sh.output.connect(amp).connect(out)
      },
    },
    pluck: {
      len: (v) => clamp((v.decay || 1) * 1.25 + 0.05, 0.1, 9),
      build(c, v, f, out) {
        const n = Math.ceil(this.len(v) * c.sampleRate), y = new Float32Array(n)
        const strings = v.detune ? [f * 2 ** (-v.detune / 2400), f * 2 ** (v.detune / 2400)] : [f]
        for (const [si, fs] of strings.entries()) ks(y, fs, c.sampleRate, v, 17 + si * 31, 1 / strings.length)
        const b = c.createBuffer(1, n, c.sampleRate); b.copyToChannel(y, 0)
        const s = src(c, b); s.connect(biquad(c, 'lowpass', v.body || 8000, 0.6)).connect(out); s.start(0)
      },
    },
    wave: {
      len: (v) => Math.max(v.len || 1, v.attack || 0) + (v.release ?? 0.3) * 2 + 0.03,
      stereo: (v) => (v.unison || 1) > 1,
      build(c, v, f, out) {
        const A = table(c, v.tableA || 'saw', f), B = table(c, v.tableB || 'square', f), U = v.unison || 1, m = clamp(v.morph ?? 0.5, 0, 1)
        const sum = gain(c, 0.55 / Math.sqrt(U)), vib = gain(c, 0), ctlA = [], ctlB = []
        vib.gain.setValueAtTime(0, 0); vib.gain.linearRampToValueAtTime(v.vib || 0, 0.35)
        if (v.vib) lfo(c, v.vibRate || 5.5, 1, vib)
        for (let u = 0; u < U; u++) {
          const s = U > 1 ? 2 * u / (U - 1) - 1 : 0, p = c.createStereoPanner(), gA = gain(c, 1 - m), gB = gain(c, m)
          p.pan.value = s * 0.7; ctlA.push(gA.gain); ctlB.push(gB.gain)
          for (const [t, g] of [[A, gA], [B, gB]]) { const o = osc(c, t, f); o.detune.value = (v.detune || 0) * s; vib.connect(o.detune); o.connect(g).connect(p) }
          p.connect(sum)
        }
        if (v.mrate) { const d = Math.min(m, 1 - m, 0.5) * 0.9 + 0.05, o = osc(c, 'sine', v.mrate), dg = gain(c, d), inv = gain(c, -d); o.connect(dg); o.connect(inv); ctlB.forEach((x) => dg.connect(x)); ctlA.forEach((x) => inv.connect(x)) }
        const amp = gain(c, 0), flt = biquad(c, 'lowpass', v.cutoff || 12000, v.reso ?? 0.7)
        adsr(amp.gain, Math.max(0.002, v.attack || 0.005), v.decay ?? 0.5, v.sustain ?? 0.9, v.release ?? 0.3, v.len || 1)
        if (v.air) { const ns = src(c, noise(c, 2, 23), true); ns.connect(biquad(c, 'highpass', 2500, 0.5)).connect(gain(c, v.air * 0.5)).connect(flt); ns.start(0) }
        sum.connect(flt).connect(amp).connect(out)
      },
    },
    bell: {
      len: (v) => (v.attack || 0.002) + (v.sustain === true ? (v.decay || 3) + 1.2 : (v.decay || 2) * 1.3 + 0.05),
      build(c, v, f, out) {
        f *= 2 ** (v.octave || 0)
        const sum = gain(c, 0.3), at = v.attack || 0.002, br = 0.15 + 0.85 * (v.bright ?? 0.6), D = v.decay || 2
        for (const [r, a, dm] of v.partials || [[1, 1, 1]]) {
          for (const [df, lv] of v.beat ? [[0, 1], [v.beat * Math.sqrt(r), 0.5]] : [[0, 1]]) {
            const fr = f * r + df
            if (fr > 18000) continue
            const o = osc(c, 'sine', fr), g = gain(c, 0), pk = a * lv * br ** Math.log2(Math.max(1, r))
            g.gain.setValueAtTime(0, 0); g.gain.linearRampToValueAtTime(pk, at)
            if (v.sustain === true) { g.gain.setValueAtTime(pk, at + D); g.gain.setTargetAtTime(0, at + D, 0.35) } else g.gain.setTargetAtTime(0, at, (D * dm) / 5)
            o.connect(g).connect(sum)
          }
        }
        if (v.strike) burst(c, sum, 'bandpass', Math.min(f * 3, 9000), 1, 0.015, v.strike * 0.6)
        const trem = gain(c, 1 - (v.tremDepth || 0) / 2)
        if (v.trem && v.tremDepth) lfo(c, v.trem, v.tremDepth / 2, trem.gain)
        sum.connect(trem).connect(out)
      },
    },
    sweep: {
      len: (v) => (v.length || 1) + (v.mode === 'impact' ? 0.3 : 0.05),
      build(c, v, f, out) {
        const L = v.length || 1, R = 2 ** (v.range || 2), mode = v.mode, amp = gain(c, 0), nz = v.noise ?? 0.5, g = amp.gain
        if (mode === 'rise' || mode === 'fall') {
          const up = mode === 'rise', [a, b] = up ? [1, R] : [R, 1]
          const s = src(c, noise(c, L + 0.1, 41), false), bp = biquad(c, 'bandpass', 400 * a, v.reso || 4)
          bp.frequency.setValueAtTime(400 * a, 0); bp.frequency.exponentialRampToValueAtTime(400 * b, L)
          s.connect(bp).connect(gain(c, nz * 2)).connect(amp); s.start(0)
          const o = osc(c, 'sawtooth', f * a); o.frequency.setValueAtTime(f * a, 0); o.frequency.exponentialRampToValueAtTime(f * b, L)
          const lp = biquad(c, 'lowpass', f * a * 3, 2); lp.frequency.setValueAtTime(f * a * 3, 0); lp.frequency.exponentialRampToValueAtTime(Math.min(16000, f * b * 3), L)
          o.connect(lp).connect(gain(c, (1 - nz) * 0.5)).connect(amp)
          g.setValueAtTime(0, 0)
          if (up) { g.linearRampToValueAtTime(0.02, 0.01); g.exponentialRampToValueAtTime(1, L * 0.98); g.linearRampToValueAtTime(0, L) } else { g.linearRampToValueAtTime(1, 0.01); g.exponentialRampToValueAtTime(0.01, L); g.linearRampToValueAtTime(0, L + 0.02) }
        } else if (mode === 'impact') {
          const o = osc(c, 'sine', f * R); o.frequency.setValueAtTime(f * R, 0); o.frequency.exponentialRampToValueAtTime(Math.max(20, f / 2), 0.4)
          const og = gain(c, 0); og.gain.setValueAtTime(0, 0); og.gain.linearRampToValueAtTime(0.9, 0.003); og.gain.setTargetAtTime(0, 0.003, L / 5); o.connect(og).connect(amp)
          const s = src(c, noise(c, L + 0.4, 43)), lp = biquad(c, 'lowpass', 9000, 1), ng = gain(c, 0)
          lp.frequency.setValueAtTime(9000, 0); lp.frequency.exponentialRampToValueAtTime(150, Math.min(L, 0.8))
          ng.gain.setValueAtTime(0, 0); ng.gain.linearRampToValueAtTime(nz * 0.8, 0.002); ng.gain.setTargetAtTime(0, 0.002, L / 6)
          s.connect(lp).connect(ng).connect(amp); s.start(0)
          g.setValueAtTime(1, 0)
        } else if (mode === 'zap') {
          const o = osc(c, 'square', f * R); o.frequency.setValueAtTime(f * R, 0); o.frequency.exponentialRampToValueAtTime(f, L)
          const lp = biquad(c, 'lowpass', Math.min(16000, f * R * 4), v.reso || 2); lp.frequency.setValueAtTime(Math.min(16000, f * R * 4), 0); lp.frequency.exponentialRampToValueAtTime(f * 4, L)
          o.connect(lp).connect(gain(c, 0.5)).connect(amp)
          g.setValueAtTime(0, 0); g.linearRampToValueAtTime(1, 0.002); g.setTargetAtTime(0, 0.002, L / 3); g.setValueAtTime(g.value, L)
        } else {
          const lp = biquad(c, 'lowpass', 200, 1.5); lp.frequency.setValueAtTime(200, 0); lp.frequency.exponentialRampToValueAtTime(Math.min(16000, 200 * R), L)
          for (const [k, d] of [[1, -8], [1.5, 5], [2, 9], [1, 7]]) { const o = osc(c, 'sawtooth', f * k); o.detune.value = d; o.connect(gain(c, 0.2)).connect(lp) }
          if (nz) { const ns = src(c, noise(c, L + 0.1, 47)); ns.connect(biquad(c, 'highpass', 3000)).connect(gain(c, nz * 0.4)).connect(lp); ns.start(0) }
          lp.connect(amp)
          g.setValueAtTime(0.001, 0); g.exponentialRampToValueAtTime(1, L); g.linearRampToValueAtTime(0, L + 0.012)
        }
        amp.connect(out)
      },
    },
    drums: {
      len: (v, hit) => drumLen(v, hit),
      build(c, v, hit, out) { drumHit(c, v, hit, out) },
    },
  }
  // Karplus-Strong plucked string: noise burst into a tuned, damped delay loop (sum into y)
  function ks(y, f, sr, v, seed, level) {
    const N = sr / f, c2 = 0.05 + 0.45 * (v.damp ?? 0.5), D = N - c2, g = 0.001 ** (1 / (Math.max(0.05, v.decay || 1) * f))
    const P = Math.max(1, Math.round((v.pick ?? 0.2) * N)), L = Math.ceil(N) + 2, r = rng(seed), e = new Float32Array(L)
    let lp = 0, alpha = 0.08 + 0.92 * (v.bright ?? 0.5), mean = 0
    for (let i = 0; i < L; i++) { lp += alpha * (r() - lp); e[i] = lp }
    for (let i = L - 1; i >= P; i--) e[i] -= e[i - P]
    for (let i = 0; i < L; i++) mean += e[i] / L
    const buf = new Float32Array(y.length)
    for (let i = 0; i < y.length; i++) {
      const x = i < L ? (e[i] - mean) * 0.9 : 0, p = i - D
      let d = 0
      if (p >= 1) { const i0 = Math.floor(p), fr = p - i0, a0 = buf[i0] + (buf[i0 + 1 < i ? i0 + 1 : i0] - buf[i0]) * fr, a1 = buf[i0 - 1] + (buf[i0] - buf[i0 - 1]) * fr; d = (1 - c2) * a0 + c2 * a1 }
      buf[i] = x + g * d
      y[i] += buf[i] * level
    }
  }
  // ---------- drum synthesis ----------
  const HITS = ['Kick', 'Snare', 'Closed hat', 'Open hat', 'Clap', 'Rim', 'Low tom', 'High tom', 'Shaker', 'Crash', 'Cowbell', 'Click', 'Kick 2', 'Snare 2', 'Mid tom', 'Ride']
  const HIT_DB = [-3, -4, -10, -10, -5, -8, -4, -4, -12, -9, -9, -11, -3, -4, -4, -10]
  const KITS = {
    tight: { kf: 56, kd: 0.32, kp: 3.4, kpt: 0.03, sf: 205, sd: 0.15, sn: 0.2, hb: 330, hd: 0.045, od: 0.35, ring: 0 },
    boom: { kf: 44, kd: 1.1, kp: 2.6, kpt: 0.06, sf: 180, sd: 0.22, sn: 0.28, hb: 300, hd: 0.06, od: 0.55, ring: 0 },
    dusty: { kf: 60, kd: 0.42, kp: 2.2, kpt: 0.025, sf: 215, sd: 0.2, sn: 0.26, hb: 280, hd: 0.07, od: 0.4, ring: 0 },
    metal: { kf: 52, kd: 0.5, kp: 3.8, kpt: 0.02, sf: 240, sd: 0.22, sn: 0.3, hb: 410, hd: 0.08, od: 0.5, ring: 1 },
  }
  function drumLen(v, h) {
    const k = KITS[v.style] || KITS.tight, D = v.decay || 1
    return 0.05 + [k.kd * D * 1.5, k.sd * D * 1.4 + 0.12, k.hd * D * 1.5 + 0.02, k.od * D * 1.4, 0.4 * D, 0.12, 0.7 * D, 0.55 * D, 0.25 * D, 2 * D, 0.5 * D, 0.06, k.kd * D * 1.1, 0.5 * D, 0.6 * D, 1.6 * D][h]
  }
  function drumHit(c, v, h, out) {
    const k = KITS[v.style] || KITS.tight, T = 2 ** ((v.tune || 0) / 12), D = v.decay || 1, S = v.snap ?? 1
    const bus = gain(c, 1), sh = shaper(c, 'tanh', v.drive || 0), lp = biquad(c, 'lowpass', v.tone || 16000, 0.5)
    bus.connect(sh.input); sh.output.connect(lp).connect(out)
    const kick = (f, d, p) => { tone(c, bus, f * k.kp, f, k.kpt * p, d, 1); burst(c, bus, 'highpass', 3000, 0.7, 0.005, 0.35 * S) }
    const snare = (f, d, n, bpf) => { tone(c, bus, f * 1.6, f, 0.03, d * 0.6, 0.55); tone(c, bus, f * 2.3, f * 1.5, 0.02, d * 0.4, 0.25); burst(c, bus, bpf ? 'bandpass' : 'highpass', bpf || 1400, 0.8, n, 0.7 * S, 0, 5) }
    const tom = (f, d) => { tone(c, bus, f * 1.5, f, 0.08, d, 0.9); burst(c, bus, 'lowpass', 3000, 0.7, 0.02, 0.15 * S); if (k.ring) metal(c, bus, f * 2.1, d * 0.3, 1200, 0.15) }
    switch (h) {
      case 0: kick(k.kf * T, k.kd * D, 1); break
      case 1: snare(k.sf * T, k.sd * D * 1.4, k.sn * D, 0); if (k.ring) metal(c, bus, 520 * T, 0.12 * D, 2000, 0.25); break
      case 2: metal(c, bus, k.hb * T, k.hd * D, 7000, 0.6 * Math.max(0.3, S)); break
      case 3: metal(c, bus, k.hb * T, k.od * D, 6500, 0.55); break
      case 4: for (const t of [0, 0.011, 0.023]) burst(c, bus, 'bandpass', 1200 * T, 1.4, 0.009, 0.7 * S, t, 9 + t * 1000); burst(c, bus, 'bandpass', 1100 * T, 1.2, 0.2 * D, 0.5, 0.034, 13); break
      case 5: tone(c, bus, 1700 * T, 1650 * T, 0.01, 0.03, 0.4, 'triangle'); tone(c, bus, 480 * T, 470 * T, 0.01, 0.04, 0.4); burst(c, bus, 'highpass', 5000, 0.7, 0.004, 0.5 * S); break
      case 6: tom(95 * T, 0.5 * D); break
      case 7: tom(190 * T, 0.38 * D); break
      case 8: burst(c, bus, 'highpass', 6500, 0.7, 0.1 * D, 0.5 * S, 0, 19, 0.02); break
      case 9: metal(c, bus, k.hb * 1.12 * T, 1.5 * D, 4200, 0.45); burst(c, bus, 'highpass', 6000, 0.7, 1.2 * D, 0.25, 0, 21); break
      case 10: { const bp = biquad(c, 'bandpass', 950 * T, 2), g = gain(c, 0); for (const f of [587, 845]) osc(c, 'square', f * T).connect(bp); g.gain.setValueAtTime(0, 0); g.gain.linearRampToValueAtTime(0.6, 0.001); g.gain.setTargetAtTime(0, 0.002, 0.07 * D); bp.connect(g).connect(bus); break }
      case 11: tone(c, bus, 2600 * T, 1100 * T, 0.004, 0.015, 0.7); burst(c, bus, 'highpass', 4000, 0.7, 0.003, 0.4 * S); break
      case 12: kick(k.kf * 1.22 * T, k.kd * 0.7 * D, 0.7); burst(c, bus, 'bandpass', 1800, 1, 0.01, 0.3 * S, 0, 27); break
      case 13: snare(k.sf * 1.18 * T, k.sd * D, k.sn * 1.3 * D, 4200); break
      case 14: tom(135 * T, 0.44 * D); break
      case 15: metal(c, bus, k.hb * 1.47 * T, 1.1 * D, 5200, 0.3); tone(c, bus, 3150 * T, 3150 * T, 0, 0.8 * D, 0.12); break
    }
  }

  // ---------- effect engines (node-graph builder) ----------
  // Each returns {input, output, stop()} built in context c; env = {bpm, t0}. Wet only; buildEffect adds dry/wet.
  const irCache = new Map()
  function impulse(c, v) {
    const size = v.size || 1, pre = (v.pre || 0) / 1000, damp = v.damp ?? 0.5, sr = c.sampleRate
    const key = [sr, size, pre, damp, !!v.gate, !!v.reverse].join()
    let chans = irCache.get(key)
    if (!chans) {
      const n = Math.ceil((size + pre + (v.gate ? 0.02 : 0.05)) * sr), p = Math.floor(pre * sr)
      chans = [0, 1].map((ch) => {
        const a = new Float32Array(n), r = rng(1234 + ch * 77)
        let y = 0
        for (let i = p; i < n; i++) {
          const t = (i - p) / sr, fc = clamp(17000 * 2 ** (-damp * 5 * t / size) * (1 - 0.5 * damp), 250, 18000), al = Math.exp(-2 * Math.PI * fc / sr)
          const envl = v.gate ? (t < size ? 1 - 0.3 * t / size : Math.max(0, 1 - (t - size) / 0.01)) : Math.exp(-6.9 * t / size)
          y = (1 - al) * r() + al * y
          a[i] = y * envl * Math.min(1, t / 0.002 + 0.2)
        }
        if (v.reverse) { a.reverse(); for (let i = 0; i < 64; i++) a[n - 1 - i] *= i / 64 }
        return a
      })
      if (irCache.size > 24) irCache.clear()
      irCache.set(key, chans)
    }
    const b = c.createBuffer(2, chans[0].length, sr)
    chans.forEach((a, j) => b.copyToChannel(a, j))
    return b
  }
  function stereoIn(c) { const g = c.createGain(); g.channelCount = 2; g.channelCountMode = 'explicit'; g.channelInterpretation = 'speakers'; return g }
  const FX = {
    reverb(c, v) { const cv = c.createConvolver(); cv.normalize = true; cv.buffer = impulse(c, v); const i = stereoIn(c); i.connect(cv); return { input: i, output: cv, tail: (v.size || 1) + (v.pre || 0) / 1000 + 0.1, stereo: true } },
    delay(c, v, env, starts) {
      const t = clamp(v.ms ? v.ms / 1000 : (v.beats || 1) * 60 / env.bpm, 0.005, 2.9), fb = clamp(v.fb ?? 0.3, 0, 0.95), i = stereoIn(c), o = gain(c, 1)
      const tone = () => { const n = biquad(c, 'lowpass', v.tone || 8000, 0.5); return n }
      const tail = Math.min(8, t * (fb > 0.01 ? Math.log(0.001) / Math.log(fb) : 1) + 0.05)
      if (v.ping) {
        const mono = gain(c, 0.5); mono.channelCount = 1; mono.channelCountMode = 'explicit'
        const dl = c.createDelay(3), dr = c.createDelay(3), m = c.createChannelMerger(2), tl = tone(), fbg = gain(c, fb)
        dl.delayTime.value = t; dr.delayTime.value = t
        i.connect(mono).connect(dl); dl.connect(tl); tl.connect(m, 0, 0); tl.connect(dr); dr.connect(m, 0, 1); dr.connect(fbg).connect(dl)
        m.connect(o)
        return { input: i, output: o, tail: tail * 2, stereo: true }
      }
      const d = c.createDelay(3), tl = tone(), fbg = gain(c, fb), sh = shaper(c, 'loop', v.drive || 0)
      d.delayTime.value = t
      if (v.wow) starts.push(lfo(c, 0.7, v.wow * 0.0025, d.delayTime, 'sine', env.t0), lfo(c, 6.5, v.wow * 0.0003, d.delayTime, 'sine', env.t0))
      i.connect(d).connect(tl).connect(sh.input)
      let last = sh.output
      if (v.hp) { const h = biquad(c, 'highpass', v.hp, 0.6); last.connect(h); last = h }
      last.connect(fbg).connect(d); last.connect(o)
      return { input: i, output: o, tail, stereo: true }
    },
    mod(c, v, env, starts) {
      const i = stereoIn(c), o = gain(c, 1), V = v.voices || 1
      for (let k = 0; k < V; k++) {
        const d = c.createDelay(0.1), s = V > 1 ? 2 * k / (V - 1) - 1 : 0
        d.delayTime.value = (v.base || 10) / 1000 + (v.depth || 2) / 2000
        const lo = osc(c, 'sine', (v.rate || 0.5) * (1 + 0.23 * k), env.t0), lg = gain(c, (v.depth || 2) / 2000)
        lo.connect(lg).connect(d.delayTime); starts.push(lo)
        i.connect(d)
        if (v.fb && V === 1) d.connect(gain(c, clamp(v.fb, -0.95, 0.95))).connect(d)
        const p = c.createStereoPanner(); p.pan.value = (v.spread ?? 1) * s
        d.connect(p).connect(gain(c, V > 1 ? 1.4 / V : 1)).connect(o)
      }
      return { input: i, output: o, tail: 0.1, stereo: V > 1 }
    },
    phaser(c, v, env, starts) {
      const i = stereoIn(c), sum = gain(c, 1), fbd = c.createDelay(0.01), fbg = gain(c, clamp(v.fb || 0, 0, 0.9)), lg = gain(c, (v.depth || 2) * 600)
      const lo = osc(c, 'sine', v.rate || 0.4, env.t0); lo.connect(lg); starts.push(lo)
      let last = sum
      i.connect(sum)
      for (let k = 0; k < (v.stages || 6); k++) { const a = biquad(c, 'allpass', (v.freq || 800) * (1 + k * 0.15), 0.6); lg.connect(a.detune); last.connect(a); last = a }
      last.connect(fbd).connect(fbg).connect(sum)
      return { input: i, output: last, tail: 0.05 }
    },
    filter(c, v, env, starts) {
      const i = stereoIn(c), f = biquad(c, v.type || 'lowpass', v.freq || 1000, v.q ?? 0.7)
      if (v.lfoDepth && (v.rate || v.beats)) {
        const rate = v.sync ? env.bpm / 60 / (v.beats || 0.25) : v.rate, lo = osc(c, v.lfo || 'sine', rate, env.t0), sm = biquad(c, 'lowpass', 60, 0.5), lg = gain(c, v.lfoDepth * 600)
        lo.connect(sm).connect(lg).connect(f.detune); starts.push(lo)
        if (v.sync) f.detune.value = v.lfoDepth * 600
      }
      i.connect(f)
      if (!v.drive) return { input: i, output: f, tail: 0.05 }
      const sh = shaper(c, 'tanh', v.drive); f.connect(sh.input)
      return { input: i, output: sh.output, tail: 0.05 }
    },
    drive(c, v) {
      const i = stereoIn(c), sh = shaper(c, v.curve || 'tanh', v.amount ?? 0.4, v.bits), lp = biquad(c, 'lowpass', v.tone || 16000, 0.5), dc = biquad(c, 'highpass', 12, 0.5)
      i.connect(sh.input); sh.output.connect(dc).connect(lp)
      return { input: i, output: lp, tail: 0.02 }
    },
    lofi(c, v, env, starts) {
      const i = stereoIn(c), o = gain(c, 1), d = c.createDelay(0.05), sh = shaper(c, 'tube', v.drive || 0), lp = biquad(c, 'lowpass', v.tone || 6000, 0.6), hp = biquad(c, 'highpass', v.hp || 40, 0.6)
      d.delayTime.value = 0.012
      if (v.wow) starts.push(lfo(c, 0.55, v.wow * 0.004, d.delayTime, 'sine', env.t0), lfo(c, 7.3, v.wow * 0.0004, d.delayTime, 'sine', env.t0))
      i.connect(d).connect(sh.input); sh.output.connect(lp).connect(hp).connect(o)
      if (v.hiss) { const s = src(c, noise(c, 2, 61, 2), true); s.connect(biquad(c, 'highpass', 2500, 0.5)).connect(gain(c, v.hiss * 0.02)).connect(o); s.start(env.t0); starts.push(s) }
      if (v.crackle) { const s = src(c, crackle(c), true); s.connect(biquad(c, 'highpass', 900, 0.5)).connect(gain(c, v.crackle * 0.35)).connect(o); s.start(env.t0); starts.push(s) }
      return { input: i, output: o, tail: 0.05, stereo: true }
    },
    dyn(c, v) {
      const i = stereoIn(c), k = c.createDynamicsCompressor(), T = v.thresh ?? -18, Rt = clamp(v.ratio || 4, 1, 20), K = v.knee ?? 6, lim = v.mode === 'limit'
      k.threshold.value = T; k.ratio.value = Rt; k.knee.value = K; k.attack.value = clamp(v.attack ?? 0.01, 0, 1); k.release.value = clamp(v.release ?? 0.15, 0, 1)
      // WebAudio adds makeup = (1 / gain at 0 dBFS)^0.6; estimate that static gain and undo it
      const y = 0 <= T ? 0 : 0 < T + K ? (1 / Rt - 1) * T * T / (2 * Math.max(K, 1e-3)) : T - T / Rt
      const cancel = gain(c, 10 ** ((0.6 * Math.min(0, y)) / 20)), m = gain(c, 10 ** ((v.makeup || 0) / 20))
      if (lim) { const ceil = c.createWaveShaper(), n = 2049, a = new Float32Array(n); for (let j = 0; j < n; j++) { const x = (j / (n - 1)) * 4 - 2, ax = Math.abs(x); a[j] = Math.sign(x) * (ax < 0.8 ? ax : 0.8 + 0.165 * Math.tanh((ax - 0.8) / 0.165)) } ceil.curve = a; ceil.oversample = '4x'; const pre = gain(c, 0.5); i.connect(m).connect(k).connect(cancel).connect(pre).connect(ceil); return { input: i, output: ceil, tail: 0.05 } }
      i.connect(k).connect(cancel).connect(m)
      return { input: i, output: m, tail: 0.05 }
    },
    pump(c, v, env, starts) {
      const i = stereoIn(c), g = gain(c, 0), T = (v.beats || 1) * 60 / env.bpm, n = Math.max(2, Math.round(T * c.sampleRate)), b = c.createBuffer(1, n, c.sampleRate), a = b.getChannelData(0), cv = clamp(v.curve ?? 0.45, 0.05, 1)
      for (let j = 0; j < n; j++) { const x = j / n, att = Math.min(1, x / 0.01); a[j] = 1 - (v.depth ?? 0.7) * att * Math.max(0, 1 - x / cv) ** 2 }
      const s = src(c, b, true); s.connect(g.gain); s.start(env.t0); starts.push(s)
      i.connect(g)
      return { input: i, output: g, tail: 0.02 }
    },
    eq(c, v) {
      const i = stereoIn(c), chain = []
      if (v.hp) chain.push(biquad(c, 'highpass', v.hp, 0.7))
      chain.push(biquad(c, 'lowshelf', v.lowF || 100, 0.7, v.low || 0), biquad(c, 'peaking', v.midF || 1000, v.midQ || 0.8, v.mid || 0), biquad(c, 'highshelf', v.highF || 8000, 0.7, v.high || 0))
      chain.reduce((a, b) => (a.connect(b), b), i)
      return { input: i, output: chain[chain.length - 1], tail: 0.02 }
    },
    trem(c, v, env, starts) {
      const i = stereoIn(c), rate = v.sync ? env.bpm / 60 / (v.beats || 1) : v.rate || 5, dep = clamp(v.depth ?? 0.5, 0, 1)
      if (v.pan) { const p = c.createStereoPanner(), mono = gain(c, 1); mono.channelCount = 1; mono.channelCountMode = 'explicit'; starts.push(lfo(c, rate, dep, p.pan, 'sine', env.t0)); i.connect(mono).connect(p); return { input: i, output: p, tail: 0.02, stereo: true } }
      const g = gain(c, 1 - dep / 2), sq = clamp(v.shape || 0, 0, 1)
      starts.push(lfo(c, rate, (dep / 2) * (1 - sq), g.gain, 'sine', env.t0))
      if (sq) { const o = osc(c, 'square', rate, env.t0), sm = biquad(c, 'lowpass', 120, 0.5); o.connect(sm).connect(gain(c, (dep / 2) * sq)).connect(g.gain); starts.push(o) }
      i.connect(g)
      return { input: i, output: g, tail: 0.02 }
    },
    width(c, v) {
      const i = stereoIn(c), sp = c.createChannelSplitter(2), m = c.createChannelMerger(2), mid = gain(c, 1), side = gain(c, 1), inv = gain(c, -1)
      i.connect(sp)
      sp.connect(gain(c, 0.5), 0).connect(mid); sp.connect(gain(c, 0.5), 1).connect(mid)
      const lmh = biquad(c, 'highpass', v.lowMono || 120, 0.7), w = gain(c, v.width ?? 1)
      sp.connect(gain(c, 0.5), 0).connect(lmh); sp.connect(gain(c, -0.5), 1).connect(lmh)
      lmh.connect(w).connect(side)
      if (v.haas) { const d = c.createDelay(0.05); d.delayTime.value = 0.011; mid.connect(d).connect(biquad(c, 'highpass', Math.max(300, v.lowMono || 120), 0.7)).connect(gain(c, v.haas * 0.6)).connect(side) }
      mid.connect(m, 0, 0); mid.connect(m, 0, 1); side.connect(m, 0, 0); side.connect(inv).connect(m, 0, 1)
      return { input: i, output: m, tail: 0.02, stereo: true }
    },
  }
  function crackle(c) {
    const n = c.sampleRate * 2, b = c.createBuffer(1, n, c.sampleRate), a = b.getChannelData(0), r = rng(97)
    for (let k = 0; k < 70; k++) { const p = Math.floor((r() + 1) / 2 * (n - 40)), amp = (r() + 1) / 2 * (k % 9 ? 0.35 : 1); for (let j = 0; j < 30; j++) a[p + j] += amp * Math.exp(-j / 4) * (j % 2 ? -1 : 1) }
    return b
  }
  // Wrap an effect with equal-power dry/wet and return {input, output, stop, tail, stereo}
  function buildEffect(c, def, v, env) {
    const starts = [], fx = FX[def.engine](c, v, env, starts), input = gain(c, 1), output = gain(c, 1)
    input.connect(fx.input)
    if (v.mix !== undefined && v.mix < 1) { // equal power for decorrelated tails, linear for phase-coherent effects
      const m = clamp(v.mix, 0, 1), ep = def.engine === 'reverb' || def.engine === 'delay'
      const dry = gain(c, ep ? Math.cos(m * Math.PI / 2) : 1 - m), wet = gain(c, ep ? Math.sin(m * Math.PI / 2) : m)
      input.connect(dry).connect(output); fx.output.connect(wet).connect(output)
    } else fx.output.connect(output)
    if (v.out) output.gain.value = 10 ** (v.out / 20)
    return { input, output, tail: fx.tail || 0.05, stereo: !!fx.stereo, stop() { for (const s of starts) try { s.stop() } catch {} } }
  }

  // ---------- rendering ----------
  // micro-fades in/out and trims the tail at -80 dB so pads never click
  function finish(c, buf, target) {
    const ch = buf.numberOfChannels, data = [...Array(ch)].map((_, j) => buf.getChannelData(j))
    let peak = 0, last = 0
    for (const a of data) for (let i = 0; i < a.length; i++) { const x = Math.abs(a[i]); if (!(x < 1e9)) a[i] = 0; else if (x > peak) peak = x }
    const thr = Math.max(peak * 1e-4, 1e-7)
    for (const a of data) for (let i = a.length - 1; i > last; i--) if (Math.abs(a[i]) > thr) { last = i; break }
    const fadeOut = Math.round(0.006 * buf.sampleRate), fadeIn = Math.round(0.002 * buf.sampleRate)
    const len = Math.min(buf.length, Math.max(last + fadeOut + 1, fadeIn + fadeOut + 64)), scale = !(peak > 0) ? 1 : target > 0 ? target / peak : target < 0 && peak > -target ? -target / peak : 1 // target < 0: ceiling only
    const out = c.createBuffer(ch, len, buf.sampleRate)
    data.forEach((a, j) => {
      const b = a.slice(0, len)
      for (let i = 0; i < len; i++) b[i] *= scale
      for (let i = 0; i < fadeIn; i++) b[i] *= i / fadeIn
      for (let i = 0; i < fadeOut; i++) b[len - 1 - i] *= i / fadeOut
      out.copyToChannel(b, j)
    })
    return out
  }
  const voiceCache = new Map()
  async function renderVoice(def, v, note) {
    const key = JSON.stringify([def.engine, v, note])
    if (voiceCache.has(key)) return voiceCache.get(key)
    const eng = INST[def.engine], drum = def.engine === 'drums', secs = clamp(eng.len(v, note), 0.05, 10)
    const c = new OfflineAudioContext(eng.stereo?.(v) ? 2 : 1, Math.ceil(secs * SR), SR), out = gain(c, 1)
    out.connect(c.destination)
    eng.build(c, v, drum ? note : hz(note), out)
    const buf = finish(c, await c.startRendering(), drum ? 10 ** (HIT_DB[note] / 20) : HEAD)
    if (voiceCache.size > 240) voiceCache.delete(voiceCache.keys().next().value)
    voiceCache.set(key, buf)
    return buf
  }
  async function applyEffect(def, v, buf, bpm) {
    if (def.engine === 'resample') return resample(v, buf)
    const probe = new OfflineAudioContext(1, 128, buf.sampleRate), info = buildEffect(probe, def, v, { bpm, t0: 0 })
    info.stop()
    const ch = Math.max(buf.numberOfChannels, info.stereo ? 2 : 1), len = Math.ceil((buf.duration + info.tail) * buf.sampleRate)
    const c = new OfflineAudioContext(ch, len, buf.sampleRate), fx = buildEffect(c, def, v, { bpm, t0: 0 }), s = src(c, buf)
    s.connect(fx.input); fx.output.connect(c.destination); s.start(0)
    const r = await c.startRendering()
    return finish(c, r, 0)
  }
  async function resample(v, buf) {
    const sr = buf.sampleRate
    if (v.mode === 'stop') {
      const T = Math.min(v.time || 0.8, buf.duration), st = Math.max(0, buf.duration - T), c = new OfflineAudioContext(buf.numberOfChannels, Math.ceil((st + T) * sr), sr), s = src(c, buf)
      const n = 64, curveV = new Float32Array(n)
      for (let i = 0; i < n; i++) curveV[i] = Math.max(0.0001, (1 - i / (n - 1)) ** (v.curve || 1.5))
      s.playbackRate.setValueAtTime(1, 0); s.playbackRate.setValueCurveAtTime(curveV, st, T)
      const g = gain(c, 1); g.gain.setValueAtTime(1, st); g.gain.linearRampToValueAtTime(0.0, st + T)
      s.connect(g).connect(c.destination); s.start(0)
      return finish(c, await c.startRendering(), 0)
    }
    const rate = 2 ** ((v.semis || 0) / 12)
    let input = buf
    if (rate > 1) { // band-limit before speeding up so the resampler does not fold highs back down
      const c0 = new OfflineAudioContext(buf.numberOfChannels, buf.length, sr), s0 = src(c0, buf), a = biquad(c0, 'lowpass', (sr / 2 / rate) * 0.9, 0.7), b = biquad(c0, 'lowpass', (sr / 2 / rate) * 0.9, 0.7)
      s0.connect(a).connect(b).connect(c0.destination); s0.start(0); input = await c0.startRendering()
    }
    const c = new OfflineAudioContext(buf.numberOfChannels, Math.ceil(buf.length / rate) + 128, sr), s = src(c, input)
    s.playbackRate.value = rate; s.connect(biquad(c, 'lowpass', v.tone || 18000, 0.6)).connect(c.destination); s.start(0)
    return finish(c, await c.startRendering(), 0)
  }
  // Short audition phrase rendered to one buffer: an arpeggio for instruments, a beat for drum kits
  async function renderPhrase(def, v, root, scale) {
    const sc = SCALES[scale] || SCALES.Minor, drum = def.engine === 'drums', step = 0.2
    const events = drum ? [[0, 0], [0, 2], [0.5, 2], [1, 1], [1, 2], [1.5, 2], [1.75, 0], [2, 0], [2, 3], [2.5, 2], [3, 1], [3, 4], [3.5, 2]].map(([b, h]) => [b * 0.27, h])
      : def.engine === 'sweep' ? [[0, root]]
        : [[0, root], [step, root + sc[2 % sc.length] + (2 >= sc.length ? 12 : 0)], [step * 2, root + sc[4 % sc.length]], [step * 3, root + 12], [step * 4.5, root]]
    const bufs = await Promise.all(events.map(([, n]) => renderVoice(def, v, n)))
    const total = Math.min(4.5, Math.max(...events.map(([t], i) => t + bufs[i].duration)))
    const c = new OfflineAudioContext(2, Math.ceil(total * SR), SR)
    events.forEach(([t], i) => { const s = src(c, bufs[i]); s.connect(gain(c, drum ? 1 : 0.6)).connect(c.destination); s.start(t) })
    return finish(c, await c.startRendering(), -HEAD) // overlapping notes never exceed the instrument ceiling
  }
  let loopCache = null
  async function testLoop() { // built-in effect test signal: kick, hats, snare and a bass/chord figure
    if (loopCache) return loopCache
    const kit = { style: 'tight', tune: 0, decay: 0.9, snap: 1, drive: 0.1, tone: 18000 }, bass = { waves: ['sawtooth'], cutoff: 500, reso: 6, envAmt: 2.5, fdecay: 0.15, attack: 0.003, sustain: 0.5, release: 0.08, len: 0.22 }
    const keys = { ratio: 1, ratio2: 14, index: 1.6, index2: 0.3, idecay: 0.5, isus: 0.1, decay: 1.2, sustain: 0.2, release: 0.3, len: 0.5, tone: 6000 }
    const beat = 0.3, c = new OfflineAudioContext(2, Math.ceil(beat * 8 * SR), SR)
    const put = async (def, v, n, t, lv) => { const s = src(c, await renderVoice(def, v, n)); s.connect(gain(c, lv)).connect(c.destination); s.start(t) }
    const jobs = []
    for (let b = 0; b < 8; b++) { jobs.push(put({ engine: 'drums' }, kit, b % 4 === 2 ? 1 : b % 2 ? 2 : 0, b * beat, 0.8)); jobs.push(put({ engine: 'drums' }, kit, 2, b * beat + beat / 2, 0.6)) }
    for (const [t, n] of [[0, 36], [0.75, 36], [1.5, 39], [2.25, 34]]) jobs.push(put({ engine: 'analog' }, bass, n, t * beat * 4 / 3, 0.5))
    for (const n of [60, 63, 67]) jobs.push(put({ engine: 'fm' }, keys, n, 0, 0.25), put({ engine: 'fm' }, keys, n - 2, beat * 4, 0.25))
    await Promise.all(jobs)
    return (loopCache = finish(c, await c.startRendering(), 0.5))
  }
  // IMA ADPCM preview clips (assets/plugins/preview/<id>.bin): "ELIP", u32 rate, u32 frames, 4-bit codes
  const STEPS = [7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767]
  const IDX = [-1, -1, -1, -1, 2, 4, 6, 8]
  function adpcm(bytes, encode) {
    let pred = 0, idx = 0
    const step = (code) => { const s = STEPS[idx]; let d = s >> 3; if (code & 4) d += s; if (code & 2) d += s >> 1; if (code & 1) d += s >> 2; pred = clamp(pred + (code & 8 ? -d : d), -32768, 32767); idx = clamp(idx + IDX[code & 7], 0, 88); return pred }
    if (encode) { // Float32Array -> Uint8Array (used by tools/render_previews.py)
      const out = new Uint8Array(12 + Math.ceil(bytes.length / 2)), dv = new DataView(out.buffer)
      out.set([69, 76, 73, 80]); dv.setUint32(4, encode, true); dv.setUint32(8, bytes.length, true)
      for (let i = 0; i < bytes.length; i++) {
        const x = clamp(Math.round(bytes[i] * 32767), -32768, 32767), s = STEPS[idx]
        let diff = x - pred, code = 0
        if (diff < 0) { code = 8; diff = -diff }
        if (diff >= s) { code |= 4; diff -= s } if (diff >= s >> 1) { code |= 2; diff -= s >> 1 } if (diff >= s >> 2) code |= 1
        step(code)
        out[12 + (i >> 1)] |= i & 1 ? code << 4 : code
      }
      return out
    }
    const dv = new DataView(bytes.buffer, bytes.byteOffset), rate = dv.getUint32(4, true), n = dv.getUint32(8, true), a = new Float32Array(n)
    for (let i = 0; i < n; i++) a[i] = step((bytes[12 + (i >> 1)] >> (i & 1 ? 4 : 0)) & 15) / 32768
    return { rate, data: a }
  }

  // ---------- UI ----------
  const CSS = `.eplug{color:#eef3f4;font:14px system-ui,Arial,sans-serif;display:flex;flex-direction:column;gap:8px}
.eplug h3{margin:0;font-size:16px;letter-spacing:1px;color:#98ebdb}.eplug h3 small{display:block;font-size:11px;letter-spacing:.5px;color:#b9d7d2;font-weight:normal}
.ep-bar{display:flex;flex-wrap:wrap;gap:6px;align-items:center}.ep-bar input[type=search]{flex:1 1 160px;min-width:0}
.eplug select,.eplug input[type=search]{min-height:40px}.ep-count{font:12px monospace;color:#b9d7d2}
.ep-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:6px}
.ep-card{display:flex;flex-direction:column;align-items:flex-start;gap:2px;text-align:left;min-height:62px;padding:6px 8px!important;position:relative}
.ep-card b{color:#fff;font-size:13px;line-height:1.2}.ep-card span{font:11px system-ui;color:#b9d7d2}
.ep-card i,.ep-detail i{font-style:normal;font:bold 10px system-ui;letter-spacing:.5px;padding:1px 5px;border-radius:3px;background:#2f6b5e;color:#fff}
.ep-card i.studio,.ep-detail i.studio{background:#7b4b1c}.ep-card i.locked::before,.ep-detail i.locked::before{content:"";display:inline-block;width:6px;height:5px;border:1.5px solid #fff;border-bottom:0;border-radius:4px 4px 0 0;margin-right:3px;vertical-align:1px}
.ep-card.cur{outline:2px solid #ffb95b}
.ep-detail{background:#0b171c;border:1px solid #45616a;border-radius:6px;padding:8px;display:flex;flex-direction:column;gap:6px}
.ep-detail p{margin:0;color:#cfe5e0}.ep-knobs{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:4px 10px}
.ep-knobs label{display:flex;flex-direction:column;font:12px system-ui;color:#cfe5e0}.ep-knobs label output{color:#ffb95b;font:12px monospace}
.ep-knobs input[type=range]{min-height:30px;padding:0;width:100%;accent-color:#f3a057}
.ep-rack{display:flex;flex-direction:column;gap:4px;border:1px dashed #45616a;border-radius:6px;padding:6px}.ep-rack .ep-bar span{flex:1;min-width:110px}
.eplug [hidden]{display:none!important}.ep-note{font-size:12px;color:#b9d7d2}.eplug button[disabled]{opacity:.45;cursor:not-allowed}
@media(max-width:710px){.ep-grid{grid-template-columns:repeat(auto-fill,minmax(130px,1fr))}.ep-knobs{grid-template-columns:1fr 1fr}}`
  let state = null
  const el = (tag, props = {}, ...kids) => { const e = document.createElement(tag); for (const [k, v] of Object.entries(props)) if (k === 'text') e.textContent = v; else if (k.startsWith('on')) e[k] = v; else if (v !== false && v != null) e.setAttribute(k, v === true ? '' : v); e.append(...kids.filter(Boolean)); return e }
  const fetchJSON = async (url) => { const r = await fetch(url, { credentials: 'same-origin' }); if (!r.ok) throw Error('Could not load ' + url.split('/').pop()); return r.json() }

  const api = {
    catalog: null,
    mount(container, host) {
      if (state) api.unmount()
      const S = (state = { host, container, defs: {}, sel: null, values: {}, root: 0, oct: null, scale: 'Minor', srcSel: 'loop', rack: [], print: true, busy: false, preview: null, revert: new Map(), filters: { q: '', kind: '', cat: '', tier: '' } })
      if (!document.getElementById('eli-plugins-css')) document.head.append(el('style', { id: 'eli-plugins-css', text: CSS }))
      const cloud = !!host.cloud?.()
      S.cloud = cloud
      const root = el('div', { class: 'eplug' })
      container.replaceChildren(root)
      root.append(el('h3', { text: 'Plugins' }, el('small', { text: '100 built-in instruments and effects' })), el('div', { class: 'ep-note', text: 'Loading plugins…' }))
      S.root_el = root
      api.catalog = (async () => {
        const [cat, free] = await Promise.all([fetchJSON(host.asset('plugins/catalog.json')), fetchJSON(host.asset('plugins/free.json'))])
        Object.assign(S.defs, free.plugins)
        return cat.plugins
      })()
      api.catalog.then((list) => { if (state === S) { S.list = list; draw() } }).catch((e) => { if (state === S) { root.lastChild.textContent = e.message; host.say(e.message) } })
      return api.catalog
    },
    unmount() {
      if (!state) return
      stopPreview(); clearRack()
      state.container.replaceChildren()
      state = null
    },
    printTarget(c) {
      const S = state
      if (!S || !S.print) return null
      const live = S.rack.filter((r) => !r.bypass)
      if (!live.length) return null
      const input = gain(c, 1)
      let last = input
      for (const r of live) { const fx = buildEffect(c, r.def, r.values, { bpm: S.host.bpm(), t0: 0 }); last.connect(fx.input); last = fx.output }
      last.connect(c.destination)
      return input
    },
    // internals exposed for tests and the preview renderer (not part of the host contract)
    _internal: { renderVoice, renderPhrase, applyEffect, testLoop, adpcm, buildEffect, INST, FX, values: (id) => valuesFor(id), defs: () => state?.defs, ensureDefs: (id) => ensureDef(id) },
  }

  const tierOf = (id) => state.list.find((p) => p.id === id)?.tier
  const meta = (id) => state.list.find((p) => p.id === id)
  const locked = (id) => tierOf(id) === 'studio' && !state.host.entitled()
  async function ensureDef(id) {
    const S = state
    if (S.defs[id]) return S.defs[id]
    if (locked(id)) return null
    if (!S.packing) S.packing = S.host.fetchPack().then((p) => Object.assign(S.defs, p.plugins)).finally(() => { S.packing = null })
    try { await S.packing } catch (e) { S.host.say(e.message || 'Studio plugins unavailable'); return null }
    return S.defs[id] || null
  }
  function valuesFor(id) {
    const d = state.defs[id]
    if (!d) return null
    const v = { ...d.fixed }
    for (const p of d.params) v[p.id] = p.default
    return Object.assign(v, state.values[id])
  }
  function gate(id) {
    if (!locked(id)) return true
    if (!state.cloud) { state.host.say(meta(id).name + ' needs a Studio plan • preview is free'); return false } // e.g. hosted team server: no checkout here
    state.host.say(meta(id).name + ' is part of Studio • preview is free')
    state.host.openPlans()
    return false
  }
  // Free/Studio badges and the tier filter: always in the cloud, and on any other host whose account is not entitled
  // (hosted Community teams). The desktop app is unlocked and shows neither.
  function tiers() { return !!state.cloud || !state.host.entitled() }
  function rootNote() { const m = meta(state.sel), o = state.oct ?? OCT[m.category] ?? 3; return 12 * (o + 1) + state.root }
  const padLabel = (i) => 'pad ' + (i + 1)

  function draw() {
    const S = state, root = S.root_el, cloud = tiers()
    const cats = [...new Set(S.list.map((p) => p.category))]
    const q = el('input', { type: 'search', placeholder: 'Search plugins', 'aria-label': 'Search plugins', value: S.filters.q })
    const mk = (label, key, opts) => { const s = el('select', { 'aria-label': label }); for (const [v, t] of opts) s.append(el('option', { value: v, text: t })); s.value = S.filters[key]; s.onchange = () => { S.filters[key] = s.value; grid() }; return s }
    q.oninput = () => { S.filters.q = q.value; grid() }
    const count = el('span', { class: 'ep-count' })
    const bar = el('div', { class: 'ep-bar' }, q, mk('Kind', 'kind', [['', 'All kinds'], ['instrument', 'Instruments'], ['effect', 'Effects']]), mk('Category', 'cat', [['', 'All categories'], ...cats.map((c) => [c, c])]),
      cloud && mk('Tier', 'tier', [['', 'Free and Studio'], ['free', 'Free'], ['studio', 'Studio']]), count)
    S.detail = el('div', { class: 'ep-detail', hidden: true })
    S.rackEl = el('div', { class: 'ep-rack', hidden: true })
    S.grid = el('div', { class: 'ep-grid', role: 'list' })
    root.replaceChildren(el('h3', { text: 'Plugins' }, el('small', { text: '100 built-in instruments and effects' + (cloud ? ' • free to preview, Studio to use' : '') })), S.rackEl, S.detail, bar, S.grid)
    function grid() {
      const f = S.filters, words = f.q.toLowerCase().split(/\s+/).filter(Boolean)
      const shown = S.list.filter((p) => (!f.kind || p.kind === f.kind) && (!f.cat || p.category === f.cat) && (!f.tier || p.tier === f.tier) &&
        words.every((w) => (p.name + ' ' + p.category + ' ' + p.tags.join(' ') + ' ' + p.desc + ' ' + p.kind).toLowerCase().includes(w)))
      count.textContent = shown.length + ' / ' + S.list.length
      S.grid.replaceChildren(...shown.map((p) => {
        const b = el('button', { class: 'ep-card' + (p.id === S.sel ? ' cur' : ''), role: 'listitem', 'data-id': p.id, title: p.desc }, el('b', { text: p.name }), el('span', { text: p.category + ' • ' + (p.kind === 'effect' ? 'Effect' : 'Instrument') }), badge(p))
        b.onclick = () => open(p.id)
        return b
      }))
    }
    S.redrawGrid = grid
    grid(); drawRack()
  }
  function badge(p) {
    if (!tiers()) return null
    const lock = p.tier === 'studio' && !state.host.entitled()
    return el('i', { class: (p.tier === 'studio' ? 'studio' : '') + (lock ? ' locked' : ''), text: p.tier === 'studio' ? 'STUDIO' : 'FREE' })
  }
  async function open(id, slot) {
    const S = state
    S.sel = id; S.slot = slot || null
    S.redrawGrid()
    const m = meta(id)
    S.detail.hidden = false
    S.detail.replaceChildren(el('div', { class: 'ep-bar' }, el('b', { text: m.name }), badge(m), el('span', { class: 'ep-count', text: m.category + ' • ' + (m.kind === 'effect' ? 'Effect' : 'Instrument') })), el('p', { text: m.desc }), el('div', { class: 'ep-note', text: 'Loading…' }))
    S.detail.scrollIntoView?.({ block: 'nearest' })
    const def = await ensureDef(id)
    if (state !== S || S.sel !== id) return
    drawDetail(m, def)
  }
  function drawDetail(m, def) {
    const S = state, host = S.host, kids = [], close = el('button', { text: 'Close', onclick: () => { stopPreview(); S.sel = null; S.slot = null; S.detail.hidden = true; S.redrawGrid() } })
    kids.push(el('div', { class: 'ep-bar' }, el('b', { text: m.name }), badge(m), el('span', { class: 'ep-count', text: m.category + ' • ' + (m.kind === 'effect' ? 'Effect' : 'Instrument') + (S.slot ? ' • editing master insert' : '') }), close), el('p', { text: m.desc }))
    if (def) {
      const v = S.slot ? S.slot.values : (S.values[m.id] ||= {}), knobs = el('div', { class: 'ep-knobs' })
      for (const p of def.params) {
        const cur = v[p.id] ?? p.default, out = el('output', { text: fmt(cur, p) }), r = el('input', { type: 'range', min: p.min, max: p.max, step: p.step, value: cur, 'aria-label': p.label })
        r.oninput = () => { v[p.id] = +r.value; out.textContent = fmt(+r.value, p); if (S.slot) refreshSlot(S.slot) }
        knobs.append(el('label', {}, el('span', { text: p.label + ' ' }), out, r))
      }
      kids.push(knobs)
    } else kids.push(el('div', { class: 'ep-note', text: locked(m.id) ? 'Knobs, loading and inserts unlock with Studio. Preview plays the default settings.' : 'Definitions unavailable.' }))
    const pv = el('button', { text: 'Preview', onclick: () => preview(m, def) }), stop = el('button', { text: 'Stop', onclick: stopPreview })
    const pad = host.selectedPad()
    if (m.kind === 'instrument') {
      const drum = def?.engine === 'drums' || m.category === 'Drum kit'
      const row = el('div', { class: 'ep-bar' })
      if (!drum) {
        const rs = el('select', { 'aria-label': 'Root note' }); NOTE.forEach((n, i) => rs.append(el('option', { value: i, text: n }))); rs.value = S.root; rs.onchange = () => (S.root = +rs.value)
        const os = el('select', { 'aria-label': 'Octave' }); for (let o = 0; o <= 6; o++) os.append(el('option', { value: o, text: 'Oct ' + o })); os.value = S.oct ?? OCT[m.category] ?? 3; os.onchange = () => (S.oct = +os.value)
        const ss = el('select', { 'aria-label': 'Scale' }); for (const s of Object.keys(SCALES)) ss.append(el('option', { value: s, text: s })); ss.value = S.scale; ss.onchange = () => (S.scale = ss.value)
        row.append(rs, os, ss)
      }
      row.append(pv, stop)
      kids.push(row, el('div', { class: 'ep-bar' },
        el('button', { text: drum ? 'Load kit to pads' : 'Load to pads', onclick: () => loadPads(m) }),
        el('button', { text: drum ? 'Load ' + HITS[pad] + ' to ' + padLabel(pad) : 'Load note to ' + padLabel(pad), onclick: () => loadPad(m) })))
      kids.push(el('div', { class: 'ep-note', text: drum ? 'Fills the 16 pads of track ' + (host.track() + 1) + ' with distinct hits. Undo restores the previous pads.' : 'Fills the 16 pads of track ' + (host.track() + 1) + ' with notes of the chosen scale from the root upward. Undo restores the previous pads.' }))
    } else {
      const padOnly = def?.engine === 'resample' || m.tags.includes('pad only')
      const ss = el('select', { 'aria-label': 'Preview source' }); ss.append(el('option', { value: 'loop', text: 'Test loop' }), el('option', { value: 'pad', text: 'Selected pad' })); ss.value = S.srcSel; ss.onchange = () => (S.srcSel = ss.value)
      kids.push(el('div', { class: 'ep-bar' }, ss, pv, stop))
      const key = host.track() + ':' + pad, rev = S.revert.get(key)
      kids.push(el('div', { class: 'ep-bar' },
        el('button', { text: 'Apply to ' + padLabel(pad), onclick: () => applyPad(m) }),
        el('button', { text: 'Revert ' + padLabel(pad), disabled: !(rev && host.getPadBuffer(pad) === rev.processed), onclick: () => revertPad() }),
        S.slot ? null : el('button', { text: 'Add master insert', disabled: padOnly, title: padOnly ? 'Pad only: this effect resamples audio offline' : '', onclick: () => addInsert(m) })))
      kids.push(el('div', { class: 'ep-note', text: padOnly ? 'Pad only: renders the selected pad offline.' : 'Apply renders the selected pad offline and keeps the original for one revert. Master inserts process the beat engine live.' }))
    }
    if (def) kids.push(el('div', { class: 'ep-bar' }, el('button', { text: 'Reset knobs', onclick: () => { if (S.slot) { S.slot.values = { ...S.slot.def.fixed, ...Object.fromEntries(def.params.map((p) => [p.id, p.default])) }; refreshSlot(S.slot) } else delete S.values[m.id]; drawDetail(m, def) } })))
    S.detail.replaceChildren(...kids)
  }
  const fmt = (x, p) => (Math.abs(x) >= 100 ? Math.round(x) : +x.toFixed(p.step < 0.01 ? 3 : 2)) + (p.unit ? ' ' + p.unit : '')

  // ---------- actions ----------
  function stopPreview() { const S = state; if (!S?.preview) return; try { S.preview.s.stop() } catch {} S.preview.g.disconnect(); clearTimeout(S.preview.t); S.preview = null }
  async function preview(m, def) {
    const S = state, host = S.host
    stopPreview()
    const ctx = host.ctx(), tok = (S.ptok = (S.ptok || 0) + 1)
    let buf
    try {
      if (def) {
        const v = S.slot ? S.slot.values : valuesFor(m.id)
        if (m.kind === 'instrument') { host.say('Rendering preview…'); buf = await renderPhrase(def, v, def.engine === 'drums' ? 0 : rootNote(), S.scale) }
        else {
          const pb = host.getPadBuffer(host.selectedPad()), input = S.srcSel === 'pad' && pb ? trimForPreview(pb) : await testLoop()
          buf = await applyEffect(def, v, input, host.bpm())
        }
      } else {
        const r = await fetch(host.asset('plugins/preview/' + m.id + '.bin')); if (!r.ok) throw Error('clip not found')
        const d = adpcm(new Uint8Array(await r.arrayBuffer()))
        buf = ctx.createBuffer(1, d.data.length, d.rate); buf.copyToChannel(d.data, 0)
      }
    } catch (e) { host.say('Preview unavailable • ' + e.message); return }
    if (state !== S || tok !== S.ptok) return
    const s = ctx.createBufferSource(), g = ctx.createGain(), dur = Math.min(buf.duration, 6)
    s.buffer = buf; g.gain.value = 0.9; s.connect(g).connect(ctx.destination)
    s.start(); s.stop(ctx.currentTime + dur)
    S.preview = { s, g, t: setTimeout(stopPreview, dur * 1000 + 200) }
    host.say('Previewing ' + m.name + (def ? '' : ' • default settings'))
  }
  function trimForPreview(b) { // first 5 s of the pad
    if (b.duration <= 5) return b
    const n = Math.floor(5 * b.sampleRate), o = new AudioBuffer({ numberOfChannels: b.numberOfChannels, length: n, sampleRate: b.sampleRate })
    for (let j = 0; j < b.numberOfChannels; j++) o.copyToChannel(b.getChannelData(j).subarray(0, n), j)
    return o
  }
  async function busy(fn) {
    const S = state
    if (S.busy) return S.host.say('Plugins are busy rendering • one moment')
    S.busy = true
    try { await fn() } catch (e) { S.host.say(e.message) } finally { S.busy = false; if (state === S && S.sel) { const m = meta(S.sel); if (S.defs[S.sel] || locked(S.sel)) drawDetail(m, S.defs[S.sel] || null) } }
  }
  function loadPads(m) {
    if (!gate(m.id)) return
    return busy(async () => {
      const S = state, host = S.host, def = await ensureDef(m.id)
      if (!def) return
      const v = valuesFor(m.id), drum = def.engine === 'drums', sc = SCALES[S.scale], base = rootNote(), short = m.name.replace(/ (Kit|808|Sub)$/, '').slice(0, 10)
      const t0 = performance.now(), bufs = []
      for (let i = 0; i < 16; i++) {
        const note = drum ? i : base + sc[i % sc.length] + 12 * Math.floor(i / sc.length)
        host.say('Rendering ' + m.name + ' • ' + (i + 1) + ' / 16')
        bufs.push([await renderVoice(def, v, note), drum ? short + ' ' + HITS[i] : short + ' ' + NOTE[note % 12] + (Math.floor(note / 12) - 1)])
        await tick()
      }
      if (state !== S) return
      host.checkpoint()
      bufs.forEach(([b, n], i) => host.setPad(i, b, n.slice(0, 22), drum ? undefined : 0))
      host.commit()
      host.say(m.name + ' loaded to track ' + (host.track() + 1) + ' • ' + Math.round(performance.now() - t0) + ' ms • Undo restores')
    })
  }
  function loadPad(m) {
    if (!gate(m.id)) return
    return busy(async () => {
      const S = state, host = S.host, def = await ensureDef(m.id)
      if (!def) return
      const i = host.selectedPad(), drum = def.engine === 'drums', note = drum ? i : rootNote(), b = await renderVoice(def, valuesFor(m.id), note)
      if (state !== S) return
      host.checkpoint()
      host.setPad(i, b, (drum ? m.name.replace(/ Kit$/, '') + ' ' + HITS[i] : m.name.slice(0, 15) + ' ' + NOTE[note % 12] + (Math.floor(note / 12) - 1)).slice(0, 22), drum ? undefined : 0)
      host.commit()
      host.say(m.name + ' on ' + padLabel(i))
    })
  }
  function applyPad(m) {
    if (!gate(m.id)) return
    return busy(async () => {
      const S = state, host = S.host, def = await ensureDef(m.id)
      if (!def) return
      const i = host.selectedPad(), buf = host.getPadBuffer(i)
      if (!buf) return host.say('Pad ' + (i + 1) + ' is empty')
      const info = host.padInfo(i), t0 = performance.now(), out = await applyEffect(def, valuesFor(m.id), buf, host.bpm())
      if (state !== S) return
      const key = host.track() + ':' + i, prev = S.revert.get(key)
      const orig = prev && prev.processed === buf ? prev.orig : { buffer: buf, ...info }
      const k = buf.duration / out.duration, start = clamp(info.start * k, 0, 1), end = info.end >= 0.999 ? 1 : clamp(info.end * k, start + 0.0001, 1)
      host.checkpoint()
      host.updatePad(i, out, (orig.name.slice(0, 13) + ' • ' + m.name).slice(0, 22), start, end)
      host.commit()
      S.revert.set(key, { orig, processed: out })
      let peak = 0; for (let j = 0; j < out.numberOfChannels; j++) for (const x of out.getChannelData(j)) peak = Math.max(peak, Math.abs(x))
      host.say(m.name + ' applied to ' + padLabel(i) + ' • peak ' + (20 * Math.log10(peak || 1e-9)).toFixed(1) + ' dBFS • ' + Math.round(performance.now() - t0) + ' ms')
    })
  }
  function revertPad() {
    const S = state, host = S.host, i = host.selectedPad(), key = host.track() + ':' + i, r = S.revert.get(key)
    if (!r || host.getPadBuffer(i) !== r.processed) return host.say('Nothing to revert on ' + padLabel(i))
    host.checkpoint()
    host.updatePad(i, r.orig.buffer, r.orig.name, r.orig.start, r.orig.end)
    host.commit()
    S.revert.delete(key)
    host.say(padLabel(i) + ' reverted')
    if (S.sel) drawDetail(meta(S.sel), S.defs[S.sel] || null)
  }
  // ---------- live master rack ----------
  function rackNodes() {
    const S = state, ctx = S.host.ctx()
    if (!S.rackIn) { S.rackIn = ctx.createGain(); S.rackOut = ctx.createGain(); S.rackOut.connect(ctx.destination) }
    return ctx
  }
  function wire() {
    const S = state
    S.rackIn.disconnect()
    for (const r of S.rack) r.wrap.out.disconnect()
    let last = S.rackIn
    for (const r of S.rack) { last.connect(r.wrap.in); last = r.wrap.out }
    last.connect(S.rackOut)
    S.host.insertMaster(S.rack.length ? S.rackIn : null)
  }
  function slotGraph(ctx, r) { // effect inside a crossfading bypass shell
    const w = r.wrap || (r.wrap = { in: ctx.createGain(), out: ctx.createGain(), dry: ctx.createGain(), wet: ctx.createGain() })
    if (!r.fx) { w.in.connect(w.dry).connect(w.out); w.wet.connect(w.out) }
    const old = r.fx, t = ctx.currentTime
    r.fx = buildEffect(ctx, r.def, r.values, { bpm: state.host.bpm(), t0: t })
    const g = ctx.createGain(); g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(1, t + 0.03)
    w.in.connect(r.fx.input); r.fx.output.connect(g).connect(w.wet); r.fx.fade = g
    if (old) { old.fade.gain.setValueAtTime(1, t); old.fade.gain.linearRampToValueAtTime(0, t + 0.03); setTimeout(() => { try { w.in.disconnect(old.input) } catch {} old.fade.disconnect(); old.stop() }, 120) }
    w.dry.gain.setTargetAtTime(r.bypass ? 1 : 0, t, 0.01); w.wet.gain.setTargetAtTime(r.bypass ? 0 : 1, t, 0.01)
  }
  function refreshSlot(r) { clearTimeout(r.timer); r.timer = setTimeout(() => state && slotGraph(state.host.ctx(), r), 120) }
  async function addInsert(m) {
    if (!gate(m.id)) return
    const S = state, def = await ensureDef(m.id)
    if (!def || state !== S) return
    if (S.rack.length >= 4) return S.host.say('Up to four master inserts')
    const ctx = rackNodes(), r = { id: m.id, def, values: valuesFor(m.id), bypass: false }
    slotGraph(ctx, r); S.rack.push(r); wire(); drawRack()
    S.host.say(m.name + ' inserted on the master' + (S.print ? ' • printed into WAV/video exports' : ' • monitor only'))
  }
  function removeInsert(r) {
    const S = state
    S.rack = S.rack.filter((x) => x !== r)
    r.wrap.out.disconnect(); r.fx.stop()
    if (S.slot === r) { S.slot = null; S.detail.hidden = true; S.sel = null; S.redrawGrid() }
    wire(); drawRack()
  }
  function clearRack() {
    const S = state
    if (!S?.rack.length) return
    for (const r of S.rack) { r.fx.stop(); r.wrap.out.disconnect() }
    S.rack = []
    S.host.insertMaster(null)
    S.rackOut?.disconnect()
  }
  function drawRack() {
    const S = state, R = S.rackEl
    if (!R) return
    R.hidden = !S.rack.length
    if (!S.rack.length) return R.replaceChildren()
    const pr = el('input', { type: 'checkbox', 'aria-label': 'Print inserts into exports' }); pr.checked = S.print; pr.onchange = () => { S.print = pr.checked; drawRack() }
    R.replaceChildren(el('div', { class: 'ep-bar' }, el('b', { text: 'Master inserts' }), el('label', { class: 'ep-note' }, pr, ' Print into WAV and video exports')),
      ...S.rack.map((r) => el('div', { class: 'ep-bar' }, el('span', { text: meta(r.id).name + (r.bypass ? ' (bypassed)' : '') }),
        el('button', { text: r.bypass ? 'Enable' : 'Bypass', class: r.bypass ? '' : 'on', onclick: () => { r.bypass = !r.bypass; slotGraph(S.host.ctx(), r); drawRack() } }),
        el('button', { text: 'Edit', onclick: () => open(r.id, r) }),
        el('button', { text: 'Remove', onclick: () => removeInsert(r) }))),
      el('div', { class: 'ep-note', text: S.print ? 'Inserts process the beat engine live and are included in WAV and video exports. Vocals and previews bypass them.' : 'Monitor only: exports are rendered without the inserts.' }))
  }
  window.ELIPlugins = api
})()
