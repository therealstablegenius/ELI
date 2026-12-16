// 480 PPQN. Swing positions are rounded to a 96 PPQN lattice.
// Standalone mirror of schema/eli.schema.json (tests/contracts.cjs).
// prettier-ignore
const LIMITS = {
  "ppqn": 480,
  "swingPPQN": 96,
  "minSwing": 50,
  "maxSwing": 75,
  "minBpm": 40,
  "maxBpm": 240,
  "pads": 16,
  "trackCounts": [
    16,
    64
  ],
  "voices": 64,
  "chokeGroups": 8,
  "minVelocity": 1,
  "maxVelocity": 127,
  "stepsPerBar": 16,
  "minBars": 1,
  "maxBars": 8,
  "patterns": 8,
  "maxChain": 32,
  "maxOffset": 90,
  "maxCuts": 15,
  "sliceMin": 0,
  "sliceMax": 1,
  "fps": 30,
  "maxClips": 64,
  "maxSource": 86400,
  "minSource": 0.01,
  "minDuration": 0.033,
  "maxDuration": 7200,
  "sourceTolerance": 0.04
};
const SLOTS = LIMITS.pads * LIMITS.trackCounts[1];
const BAR = 4 * LIMITS.ppqn;
const inRange = (n, lo, hi) => Number.isFinite(n) && n >= lo && n <= hi;
const indexOfSlot = (i) => Number.isInteger(i) && i >= 0 && i < SLOTS;
const validHit = (i, v) =>
  indexOfSlot(i) && Number.isInteger(v) && inRange(v, LIMITS.minVelocity, LIMITS.maxVelocity);
const bufferId = (id) => Number.isSafeInteger(id) && id >= 0;

// A lane is sorted before posting. Its swing is constant, so no sorting or
// per-event allocation on the render thread. Seek only on configuration changes.
function seek(events, phase, shift, span) {
  let lo = 0,
    hi = events.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (due(events[mid], shift, span) < phase) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}
function due(e, shift, span) {
  if (!Number.isFinite(e?.t)) return -1;
  return shift ? Math.min(e.t + shift, (Math.floor(e.t / span) + 1) * span - 1) : e.t;
}
class Pulse extends AudioWorkletProcessor {
  constructor() {
    super();
    this.mem = [];
    this.voices = Array.from({ length: LIMITS.voices }, () => ({ live: false }));
    this.tail = new Array(SLOTS);
    this.queue = new Array(128);
    this.pending = this.units = this.frame = 0;
    this.on = false;
    this.frames = 0;
    this.peak = 0;
    this.phase = 0;
    this.index = 0;
    this.port.onmessage = ({ data: d }) => {
      if (!d || typeof d !== "object") return;
      if (
        bufferId(d.id) &&
        Array.isArray(d.buf) &&
        inRange(d.buf.length, 1, 2) &&
        d.buf[0] instanceof Float32Array &&
        d.buf[0].length &&
        (d.buf.length === 1 ||
          (d.buf[1] instanceof Float32Array && d.buf[1].length === d.buf[0].length))
      )
        this.mem[d.id] = d.buf;
      if (d.config) {
        const c = d.config;
        if (
          !Array.isArray(c.pads) ||
          c.pads.length > SLOTS ||
          !Array.isArray(c.events) ||
          (c.offbeats != null && !Array.isArray(c.offbeats)) ||
          !Number.isInteger(c.bpm) ||
          !inRange(c.bpm, LIMITS.minBpm, LIMITS.maxBpm) ||
          !Number.isInteger(c.total) ||
          !inRange(c.total, 1, BAR * LIMITS.maxBars * LIMITS.maxChain) ||
          !inRange(c.boost ?? 1, 0, 4) ||
          !inRange(c.swing ?? 50, LIMITS.minSwing, LIMITS.maxSwing) ||
          !Number.isInteger(c.bars ?? 1) ||
          !inRange(c.bars ?? 1, 1, LIMITS.maxBars)
        )
          return;
        this.c = c;
        this.offbeats = c.offbeats ?? [];
        this.changed = true;
      }
      if (d.start) {
        this.changed = true;
        this.units = this.phase = this.index = this.odd = 0;
        this.on = true;
      }
      if (d.stop) {
        this.on = false;
        this.pending = 0;
        for (let v of this.voices) v.live = false;
      }
      if (
        Array.isArray(d.hit) &&
        validHit(d.hit[0], d.hit[1]) &&
        this.c &&
        this.pending < this.queue.length
      ) {
        const frame = d.frame ?? 0;
        if (!Number.isSafeInteger(frame) || frame < 0) return;
        // Descending sample time, FIFO for simultaneous pad hits.
        let k = this.pending++;
        while (k && this.queue[k - 1].frame <= frame) {
          this.queue[k] = this.queue[k - 1];
          k--;
        }
        this.queue[k] = { frame, i: d.hit[0], v: d.hit[1] };
      }
    };
  }
  trigger(i, vel) {
    let p = this.c.pads[i];
    if (
      !p ||
      p.mute ||
      !inRange(p.start, LIMITS.sliceMin, LIMITS.sliceMax) ||
      !inRange(p.end, LIMITS.sliceMin, LIMITS.sliceMax) ||
      p.end <= p.start ||
      !inRange(p.tune, -24, 24) ||
      !inRange(p.gain, 0, 225) ||
      !inRange(p.pan, -100, 100) ||
      !inRange(p.attack, 0, 300) ||
      !inRange(p.fade, 0, 2000) ||
      !inRange(p.cut, 60, 20000) ||
      !Number.isInteger(p.group) ||
      (p.group !== 0 &&
        Math.floor((p.group - 1) / LIMITS.chokeGroups) !== Math.floor(i / LIMITS.pads))
    )
      return;
    const high = vel > 100 && p.layer != null;
    const id = high ? p.layer : p.id;
    if (!bufferId(id) || !inRange(high ? p.layerRate : p.rate, 1, 1000000)) return;
    let b = this.mem[id];
    if (!b) return;
    let a = this.voices[0];
    for (let n = 0; n < this.voices.length; n++) {
      let v = this.voices[n];
      if (p.group && p.group === v.group && v.live) v.left = Math.min(v.left, 64);
      if (!v.live || v.left < a.left) a = v;
    }
    let len = b[0].length,
      rate = ((high ? p.layerRate : p.rate) / sampleRate) * 2 ** (p.tune / 12);
    a.live = true;
    a.group = p.group;
    a.b = b;
    a.x = p.rev ? Math.floor(p.end * len) - 1 : Math.floor(p.start * len);
    a.dx = p.rev ? -rate : rate;
    a.left = a.size = Math.max(1, Math.floor(((p.end - p.start) * len) / rate));
    a.begin = a.x;
    a.period = a.size;
    if (p.loop) a.left = a.size *= 4;
    a.l = a.r = 0;
    a.low = 1 - Math.exp((-6.283185 * p.cut) / sampleRate);
    a.g = (p.gain * vel) / 30000;
    a.pan = p.pan / 100;
    a.at = Math.max(1, (p.attack * sampleRate) / 1000);
    a.rel = Math.max(64, (p.fade * sampleRate) / 1000);
  }
  next() {
    const a = this.c.events,
      b = this.offbeats;
    const t = this.index < a.length ? due(a[this.index], 0, this.span) : Infinity;
    const u = this.odd < b.length ? due(b[this.odd], this.shift, this.span) : Infinity;
    this.takeOdd =
      u < t ||
      (u === t &&
        u !== Infinity &&
        Number.isInteger(b[this.odd]?.order) &&
        Number.isInteger(a[this.index]?.order) &&
        b[this.odd].order < a[this.index].order);
    this.tick = this.takeOdd ? u : t;
    this.deadline = this.tick * sampleRate;
  }
  // Positive offsets on the last odd step can land on the same clamped
  // tick after swing. Preserve the compiler's original track/pad order for
  // choke groups and voice stealing. At most one event per slot per step.
  dispatchTail(c) {
    let first = SLOTS,
      last = -1;
    const tick = this.tick;
    do {
      const e = this.offbeats[this.odd++];
      if (e && e.t >= 0 && e.t < c.total && validHit(e.i, e.v)) {
        this.tail[e.i] = e;
        if (e.i < first) first = e.i;
        if (e.i > last) last = e.i;
      }
      this.next();
    } while (this.takeOdd && this.tick === tick);
    for (let i = first; i <= last; i++) {
      const e = this.tail[i];
      if (!e) continue;
      this.tail[i] = undefined;
      this.trigger(e.i, e.v);
      if (c.send) this.port.postMessage(e);
    }
  }
  process(_, out) {
    const L = out[0][0],
      R = out[0][1],
      c = this.c;
    if (!c) return true;
    const frame = typeof currentFrame === "number" ? currentFrame : this.frame;
    this.frame = frame + L.length;
    const wrap = c.total * sampleRate;
    if (this.changed) {
      this.units %= wrap;
      this.phase = this.units / sampleRate;
      this.span = (c.bars ?? 1) * BAR;
      this.shift =
        (LIMITS.ppqn / LIMITS.swingPPQN) *
        Math.round((LIMITS.swingPPQN / 2) * ((c.swing ?? 50) / 100 - 0.5));
      this.index = seek(c.events, this.phase, 0, this.span);
      this.odd = seek(this.offbeats, this.phase, this.shift, this.span);
      this.changed = false;
      this.next();
    }
    for (let j = 0; j < L.length; j++) {
      while (this.pending && this.queue[this.pending - 1].frame <= frame + j) {
        const hit = this.queue[--this.pending];
        this.trigger(hit.i, hit.v);
      }
      if (this.on) {
        while (this.deadline <= this.units + sampleRate * 1e-7) {
          if (this.takeOdd && this.tick >= 0 && this.tick % this.span === this.span - 1) {
            this.dispatchTail(c);
            continue;
          }
          const e = this.takeOdd ? this.offbeats[this.odd++] : c.events[this.index++];
          this.next();
          if (!e || !inRange(e.t, 0, c.total) || e.t >= c.total) continue;
          if (
            e.i === -2 ||
            (e.i === -1 &&
              Number.isInteger(e.s ?? 0) &&
              inRange(e.s ?? 0, 0, (this.span / BAR) * LIMITS.stepsPerBar - 1) &&
              Number.isInteger(e.k ?? 0) &&
              inRange(e.k ?? 0, 0, LIMITS.patterns - 1))
          )
            this.port.postMessage(e);
          else if (validHit(e.i, e.v)) {
            this.trigger(e.i, e.v);
            if (c.send) this.port.postMessage(e);
          }
        }
        // Integer tick numerator prevents accumulated fractional-sample drift.
        this.units += c.bpm * (LIMITS.ppqn / 60);
        if (this.units >= wrap) {
          this.units -= wrap;
          this.index = this.odd = 0;
          this.next();
        }
      }
      let l = 0,
        r = 0;
      for (let k = 0; k < LIMITS.voices; k++) {
        let v = this.voices[k];
        if (!v.live) continue;
        let x = v.x | 0,
          g = v.g * Math.min(1, (v.size - v.left) / v.at, v.left / v.rel);
        v.l += v.low * ((v.b[0][x] || 0) - v.l);
        v.r += v.low * (((v.b[1] || v.b[0])[x] || 0) - v.r);
        l += g * v.l * Math.min(1, 1 - v.pan);
        r += g * v.r * Math.min(1, 1 + v.pan);
        v.x += v.dx;
        if (--v.left <= 0) v.live = false;
        else if (v.left % v.period === 0) v.x = v.begin;
      }
      L[j] = Math.tanh(l * (c.boost ?? 1));
      R[j] = Math.tanh(r * (c.boost ?? 1));
      if (c.stats) this.peak = Math.max(this.peak, Math.abs(L[j]), Math.abs(R[j]));
    }
    this.phase = this.units / sampleRate;
    if (c.stats && (this.frames += L.length) > sampleRate / 8) {
      let count = 0;
      for (let k = 0; k < LIMITS.voices; k++) if (this.voices[k].live) count++;
      this.port.postMessage({ stats: true, count, peak: this.peak });
      this.peak = this.frames = 0;
    }
    return true;
  }
}
registerProcessor("pulse53", Pulse);
